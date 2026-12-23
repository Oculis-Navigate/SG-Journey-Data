"""Review scoped Rail → address mappings. No door, route or release authorisation."""
import argparse
import json
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

import journey_data as j
import native_journey_data as native

PLACES = Path(__file__).resolve().parent / 'places'
PINS = PLACES / 'rail-landmark-pins.json'
LEDGER = PLACES / 'landmarks' / 'ledger.jsonl'
CLOSED = 'source_reported_closed'
ADDRESS_RADIUS = 1000  # Screen against every linked active exit. Not a walking allowance.


def digest(value):
    return j.sha(j.canonical(value))


def rail_inventory(root, inputs):
    """Use the exact approved Stage 1 behind this Journey generation, not latest."""
    raw = native.read_file(root / 'manifest.json', native.MANIFEST_LIMIT)
    manifest = json.loads(raw)
    j.require(j.sha(raw) == inputs['railManifestSHA256'] and
              'data-v' + manifest['version'] == inputs['railRelease'], 'different Rail release')
    name = 'stage1-stations.json'
    data = native.read_file(root / name, 8 * 1024 * 1024)
    j.require(j.sha(data) == manifest['asset_sha256'][name], 'Rail inventory digest')
    inventory = json.loads(data)
    j.require(inventory['schema_version'] == 1 and inventory['status'] == 'complete' and
              inventory['publication_allowed'] is True and
              inventory['gtfs']['service_date'] == manifest['service_date'], 'unapproved Rail inventory')
    return inventory['stations'], j.sha(data)


def addresses(pins):
    """One candidate per literal title and stored point. Never cluster by proximity."""
    grouped = defaultdict(lambda: defaultdict(set))
    for p in pins:
        lat, lon = j.coord(*p['point'])
        postal = p['postal']
        j.require(p['name'].strip() and (postal is None or re.fullmatch('[0-9]{6}', postal)) and
                  1.1 <= lat <= 1.5 and 103.5 <= lon <= 104.2, 'invalid address evidence')
        evidence = grouped[p['name']][lat, lon]
        j.require(postal not in evidence, 'duplicate address evidence')
        evidence.add(postal)
    return {name: [{'point': list(point), 'postcodes': sorted(codes - {None})}
                   for point, codes in sorted(options.items())] for name, options in grouped.items()}


def inventory(stations, coordinates, pins):
    """One decision covers all roles and scoped exits of one literal label at ONE station."""
    candidates = addresses(pins)
    links, seen = defaultdict(list), set()
    for station in stations:
        for e in station['exits']:
            key = station['id'], e['id']
            j.require(key not in seen and key in coordinates, 'duplicate or missing Rail exit')
            seen.add(key)
            for field, role in [('destinations', 'direct'), ('nearby_landmarks', 'nearby')]:
                for name in e.get(field, []):
                    links[station['id'], name].append({
                        'exit': e['id'], 'role': role, 'coordinate': coordinates[key],
                        'stationStatus': station['operational_status'], 'status': e['operating_status'],
                        'hours': e['operating_hours'], 'access': e['accessibility']['status']})
    j.require(seen == coordinates.keys(), 'unknown Rail exit')
    return {key: {'station': key[0], 'name': key[1],
                  'links': sorted(group, key=lambda x: (x['exit'], x['role'])),
                  'pins': candidates.get(key[1], [])} for key, group in sorted(links.items())}


def snapshot(root, manifest_sha, pins):
    raw = native.read_file(root / 'manifest.json', native.MANIFEST_LIMIT)
    m = json.loads(raw)
    j.require(j.sha(raw) == manifest_sha and re.fullmatch(r'\d{4}\.\d{2}\.\d{2}\.\d+', m['version']),
              'unexpected Rail manifest')
    source = {'railRelease': 'data-v' + m['version'], 'railManifestSHA256': manifest_sha,
              'parent': 'data-v' + m['previous'] if m['previous'] else None}
    stations, stage1_sha = rail_inventory(root, source)
    stage1 = native.read_file(root / 'stage1-stations.json', 8 * 1024 * 1024)
    j.require(j.sha(stage1) == stage1_sha, 'inventory changed during review')
    name = 'stage2-exits.geojson'
    data = native.read_file(root / name, 8 * 1024 * 1024)
    j.require(j.sha(data) == m['asset_sha256'][name], 'Rail coordinate digest')
    geo = json.loads(data)
    meta = geo['metadata']
    j.require(geo['type'] == 'FeatureCollection' and meta['schema_version'] == 1 and meta['status'] == 'complete'
              and meta['feature_count'] == len(geo['features']) and
              meta['stage1_sha256'] == j.sha(j.compact_json_bytes(stage1)),
              'Rail coordinate lineage')
    labels = {(s['id'], e['id']): e['label'] for s in stations for e in s['exits']}
    coords = {}
    for feature in geo['features']:
        p = feature['properties']
        key = p['station_id'], p['exit_id']
        j.require(key not in coords and labels.get(key) == p['label'] and feature['geometry']['type'] == 'Point',
                  'invalid Rail coordinate')
        lon, lat = feature['geometry']['coordinates']
        coords[key] = j.coord(lat, lon)
    rows = inventory(stations, coords, pins)
    source['inventorySHA256'] = digest(list(rows.values()))
    return source, rows


def differences(before, after):
    """Compare exact links, never infer that a new spelling denotes the old place."""
    for key in sorted(before.keys() | after.keys()):
        old, new = before.get(key, {}), after.get(key, {})
        a, b = old.get('links', []), new.get('links', [])
        if a == b:
            continue
        prior, current = ({x['exit'] for x in group} for group in (a, b))
        if not a or not b:
            change = 'added' if b else 'retired'
        elif prior - current and current - prior:
            change = 'possibleMove'
        elif prior != current:
            change = 'exitSetChanged'
        else:
            change = 'exitDetailsChanged'
        yield {'station': key[0], 'name': key[1], 'change': change, 'before': a, 'after': b}


def scope(row):
    return row['station'], row['name']


def guard(facts, head):
    # Binds a human submission to one worklist. Carry-forward compares facts, NOT this head.
    return digest({'facts': facts, 'ledgerHead': head})


def identity_facts(facts):
    # Guards include all evidence. Only metadata at unchanged points may refresh without reapproval.
    if facts is None:
        return None
    return {**facts, 'pins': [p['point'] for p in facts['pins']]}


def review_limit(facts):
    return 180 if len(facts['pins']) > 1 else 365


def active_exits(facts):
    return [x['coordinate'] for x in facts['links'] if x['stationStatus'] == 'active' and x['status'] != CLOSED]


def local_pin(facts, pin):
    exits = active_exits(facts)
    return bool(exits) and all(j.metres(pin['point'], point) <= ADDRESS_RADIUS for point in exits)


def validate_decision(d, facts, head, today):
    required = {'station', 'name', 'action', 'guard', 'reviewer', 'reviewedOn', 'reviewBy', 'reason', 'evidence'}
    approve = d['action'] == 'approve'
    j.require(d['action'] in ('approve', 'defer', 'exclude') and
              set(d) == (required | {'placeID', 'pin'} if approve else required), 'invalid decision fields')
    j.require(scope(d) == scope(facts) and d['guard'] == guard(facts, head), 'stale decision guard')
    j.require(isinstance(d['evidence'], list) and d['evidence'] and
              all(isinstance(s, str) and s.strip() for s in [d['reviewer'], d['reason'], *d['evidence']]),
              'reviewer, rationale and evidence required')
    reviewed, due = date.fromisoformat(d['reviewedOn']), date.fromisoformat(d['reviewBy'])
    limit = review_limit(facts)
    j.require(reviewed <= today < due <= reviewed + timedelta(days=limit), 'invalid or expired review period')
    if approve:
        j.require(re.fullmatch('[a-z0-9]+(?:-[a-z0-9]+)*', d['placeID']) and
                  facts['pins'].count(d['pin']) == 1, 'select one exact destination point with its evidence')
        j.require(active_exits(facts), 'no active Rail association')
        j.require(local_pin(facts, d['pin']), 'address outside the 1 km association screen')


class Ledger:
    """Immutable observation receipts and explicit decisions. No synthetic sign-offs."""
    def __init__(self, raw=b''):
        self.original = raw
        self.pending = b''
        self.head = self.source = self.last_date = None
        self.latest = {}
        self.invalid = set()
        for line in raw.splitlines(keepends=True):
            event = json.loads(line)
            j.require(line == j.canonical(event), 'noncanonical landmark ledger record')
            expected = event.pop('sha256', None)
            j.require(event['previous'] == self.head and expected == digest(event), 'broken landmark ledger chain')
            self.apply(event)

    def apply(self, event):
        when = date.fromisoformat(event['date'])
        j.require(not self.last_date or when >= self.last_date, 'landmark ledger date went backwards')
        observation = event['type'] == 'observe'
        payload = {'source', 'invalidated'} if observation else {'decisions'}
        j.require(set(event) == {'type', 'date', 'previous'} | payload, 'invalid ledger fields')
        if observation:
            src = event['source']
            j.require(native.is_sha(src['inventorySHA256']) and native.is_sha(src['railManifestSHA256']),
                      'invalid observation')
            self.check_successor(src)
            active = {record['id'] for record in self.latest.values()} - self.invalid
            j.require(event['invalidated'] == sorted(set(event['invalidated'])) and
                      set(event['invalidated']) <= active, 'unknown or duplicate invalidation')
            self.invalid.update(event['invalidated'])
            self.source = src
        else:
            j.require(event['type'] == 'decide' and self.source and event['decisions'], 'invalid decision batch')
            updates = {}
            for item in event['decisions']:
                d, facts = item['decision'], item['facts']
                validate_decision(d, facts, self.head, when)
                key = scope(d)
                j.require(key not in updates, 'duplicate decision scope')
                updates[key] = {'id': digest(item), 'decision': d, 'facts': facts}
            places = {}
            for item in {**self.latest, **updates}.values():
                d = item['decision']
                if (item['id'] not in self.invalid and d['action'] == 'approve' and
                        when < date.fromisoformat(d['reviewBy'])):
                    point = d['pin']['point']
                    j.require(places.setdefault(d['placeID'], point) == point, 'conflicting place ID')
            self.latest.update(updates)
        self.head = digest(event)
        self.last_date = when

    def append(self, today, **fields):
        event = {'previous': self.head, 'date': today.isoformat(), **fields}
        self.apply(event)
        self.pending += j.canonical({**event, 'sha256': self.head})

    def check_successor(self, src):
        if self.source:
            if src['railRelease'] == self.source['railRelease']:
                j.require(src['railManifestSHA256'] == self.source['railManifestSHA256'], 'Rail tag changed bytes')
            else:
                j.require(src['parent'] == self.source['railRelease'], 'replay intervening Rail releases in order')

    def observe(self, src, rows, today):
        self.check_successor(src)
        j.require(digest(list(rows.values())) == src['inventorySHA256'], 'inventory changed')
        if self.source != src:
            # A → B → A must not silently restore the first A approval.
            invalidated = sorted(item['id'] for key, item in self.latest.items()
                                 if item['id'] not in self.invalid and
                                 identity_facts(item['facts']) != identity_facts(rows.get(key)))
            self.append(today, type='observe', source=src, invalidated=invalidated)

    def decide(self, rows, decisions, today):
        j.require(self.source and self.source['inventorySHA256'] == digest(list(rows.values())), 'stale inventory')
        j.require(isinstance(decisions, list) and all(scope(d) in rows for d in decisions),
                  'decision for absent association')
        self.append(today, type='decide', decisions=[{'decision': d, 'facts': rows[scope(d)]} for d in decisions])

    def review(self, rows, today):
        j.require(not self.last_date or today >= self.last_date, 'future ledger date')
        for key in sorted(rows.keys() | self.latest.keys()):
            old = self.latest.get(key)
            facts = rows.get(key)
            if not facts:
                status = 'retired'
            elif not old:
                status = 'unreviewed'
            elif old['id'] in self.invalid or identity_facts(old['facts']) != identity_facts(facts):
                status = 'changed'
            elif today >= date.fromisoformat(old['decision']['reviewBy']):
                status = 'expired'
            else:
                status = {'approve': 'identityApproved', 'defer': 'deferred', 'exclude': 'excluded'}[old['decision']['action']]
            mapping = None
            if status == 'identityApproved':
                decision = old['decision']
                pin = next(p for p in facts['pins'] if p['point'] == decision['pin']['point'])
                mapping = {'placeID': decision['placeID'], 'pin': pin}
            yield {'station': key[0], 'name': key[1], 'status': status, 'facts': facts, 'mapping': mapping,
                   'guard': guard(facts, self.head) if facts else None, 'lastRecord': old}

    def save(self, path):
        import fcntl
        with path.open('a+b') as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            stream.seek(0)
            j.require(stream.read() == self.original, 'ledger changed concurrently; rebuild review')
            stream.write(self.pending)
            stream.flush()


def shadow_status(root, manifest_sha, pins):
    """Revalidate locally on every shadow build. Never append or select an endpoint here."""
    ledger = Ledger(LEDGER.read_bytes())
    src, rows = snapshot(root, manifest_sha, pins)
    today = datetime.now(j.SGT).date()
    recorded = ledger.source == src
    ledger.observe(src, rows, today)
    return {'asOf': today.isoformat(), 'observationRecorded': recorded,
            'counts': Counter(r['status'] for r in ledger.review(rows, today))}, rows


def pin_source(raw):
    evidence = json.loads(raw)
    j.require(evidence['schemaVersion'] == 1 and evidence['attribution'], 'invalid pin source')
    held = evidence.get('heldSearches', {})
    j.require(not any(pin['name'] in held for pin in evidence['exactTitleMatches']),
              'incomplete search overlaps eligible addresses')
    for name, search in held.items():
        j.require(name.strip() and search['reason'].strip(), 'missing reason for held search')
        for item in search['observations']:
            j.coord(*item['point'])
            j.require(item['postal'] is None or re.fullmatch('[0-9]{6}', item['postal']), 'invalid held postcode')
    return evidence


def load_pins():
    return pin_source(PINS.read_bytes())['exactTitleMatches']


def worklist(ledger, before, rows, today, *, dry_run):
    reviews = list(ledger.review(rows, today))
    return {'publicationCandidate': False, 'asOf': today.isoformat(), 'source': ledger.source,
            'ledgerHead': ledger.head, 'dryRun': dry_run, 'changes': list(differences(before, rows)),
            'counts': Counter(x['status'] for x in reviews), 'reviews': reviews}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('rail', type=Path, help='Verified Rail release directory')
    parser.add_argument('output', type=Path, help='New local worklist JSON')
    parser.add_argument('--manifest-sha256', required=True, help='Independent Rail manifest pin')
    parser.add_argument('--previous-rail', type=Path, help='Last recorded Rail directory when advancing')
    parser.add_argument('--ledger', type=Path, default=LEDGER)
    parser.add_argument('--decisions', type=Path, help='Explicit human-authored JSON array')
    parser.add_argument('--record', action='store_true', help='Append receipts or supplied decisions; default dry run')
    args = parser.parse_args()
    today = datetime.now(j.SGT).date()
    ledger = Ledger(args.ledger.read_bytes())
    pins = load_pins()
    src, rows = snapshot(args.rail, args.manifest_sha256, pins)
    before = rows
    if not ledger.source:
        before = {}
    elif src['railRelease'] != ledger.source['railRelease']:
        ledger.check_successor(src)
        j.require(args.previous_rail, 'provide --previous-rail for the Rail diff')
        _, before = snapshot(args.previous_rail, ledger.source['railManifestSHA256'], pins)
    if args.decisions:
        j.require(ledger.source == src, 'record the observation before submitting decisions')
        ledger.decide(rows, json.loads(args.decisions.read_bytes()), today)
    else:
        ledger.observe(src, rows, today)
    report = worklist(ledger, before, rows, today, dry_run=not args.record)
    with args.output.open('xb') as output:
        if args.record:
            ledger.save(args.ledger)
        output.write(j.canonical(report))
    print(report['counts'], Counter(x['change'] for x in report['changes']))


if __name__ == '__main__':
    main()
