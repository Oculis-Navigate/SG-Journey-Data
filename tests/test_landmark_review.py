"""Synthetic identity decisions only. Never write the project's observation ledger."""
import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import journey_data as j
import landmark_review as lr

TODAY = date(2026, 12, 19)
KEY = ('east', 'Example Hall')
PINS = [{'name': KEY[1], 'point': [1.301, 103.801], 'postal': '012345'},
        {'name': KEY[1], 'point': [1.302, 103.802], 'postal': '123456'}]


def sample(exit_id='MRT:A', pins=PINS):
    stations, coords = [], {}
    for station, label in [('east', exit_id), ('west', 'SHARED:A')]:
        stations.append({'id': station, 'operational_status': 'active', 'exits': [
            {'id': label, 'destinations': [], 'nearby_landmarks': [KEY[1]], 'operating_hours': [],
             'operating_status': 'not_stated', 'accessibility': {'status': 'not_classified'}}]})
        coords[station, label] = [1.3, 103.8]
    return lr.inventory(stations, coords, pins)


def receipt(rows, revision=1):
    tag = 'data-v2026.12.17.'
    return {'railRelease': tag + str(revision), 'parent': tag + str(revision - 1),
            'railManifestSHA256': lr.digest(revision), 'inventorySHA256': lr.digest(list(rows.values()))}


def decision(rows, ledger, key=KEY):
    return {'station': key[0], 'name': key[1], 'action': 'approve', 'guard': lr.guard(rows[key], ledger.head),
            'reviewedOn': TODAY.isoformat(), 'reviewBy': (TODAY + timedelta(days=180)).isoformat(),
            'reviewer': 'test-fixture', 'reason': 'synthetic branch selection', 'evidence': ['fixture:example'],
            'placeID': 'test-hall', 'pin': rows[key]['pins'][1]}


def states(ledger, rows, today=TODAY):
    return {lr.scope(row): row for row in ledger.review(rows, today)}


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.rows = sample()
        self.log = lr.Ledger()
        self.log.observe(receipt(self.rows), self.rows, TODAY)

    def test_same_named_move_within_station_and_back_never_restores_approval(self):
        other = ('west', KEY[1])
        self.log.decide(self.rows, [decision(self.rows, self.log, k) for k in (KEY, other)], TODAY)
        moved = sample('MRT:B')
        diff, = lr.differences(self.rows, moved)
        self.assertEqual((diff['change'], diff['before'][0]['exit'], diff['after'][0]['exit']),
                         ('possibleMove', 'MRT:A', 'MRT:B'))
        self.log.observe(receipt(moved, 2), moved, TODAY)
        replay = lr.Ledger(self.log.pending)
        now = states(replay, moved)
        self.assertEqual(now[KEY]['status'], 'changed')
        self.assertIsNone(now[KEY]['mapping'])
        self.assertEqual(now[other]['status'], 'identityApproved')
        replay.observe(receipt(self.rows, 3), self.rows, TODAY)
        self.assertEqual(states(replay, self.rows)[KEY]['status'], 'changed')
        replay.decide(self.rows, [decision(self.rows, replay)], TODAY)
        self.assertEqual(states(replay, self.rows)[KEY]['status'], 'identityApproved')

    def test_ambiguous_choice_carries_without_relying_on_provider_order_and_expires(self):
        d = decision(self.rows, self.log)
        self.log.decide(self.rows, [d], TODAY)
        same = sample(pins=PINS[::-1])
        self.log.observe(receipt(same, 2), same, TODAY)
        replay = lr.Ledger(self.log.pending)

        def at(n):
            return states(replay, same, TODAY + timedelta(days=n))[KEY]

        self.assertEqual(at(179)['mapping']['pin'], d['pin'])
        self.assertEqual(at(180)['status'], 'expired')
        self.assertIsNone(at(180)['mapping'])
        self.assertEqual(at(180)['lastRecord']['decision'], d)

    def test_role_scopes_status_coordinates_and_competing_pin_invalidate(self):
        self.log.decide(self.rows, [decision(self.rows, self.log)], TODAY)
        for field, value in [('role', 'direct'), ('exit', 'LRT:A'), ('access', 'not_accessible'),
                             ('status', lr.CLOSED), ('hours', [{'opens': '10:00'}]), ('coordinate', [1.32, 103.8])]:
            with self.subTest(field=field):
                rows = copy.deepcopy(self.rows)
                rows[KEY]['links'][0][field] = value
                self.assertIsNone(states(self.log, rows)[KEY]['mapping'])
        changed = sample(pins=[PINS[1], dict(PINS[0], point=[1.304, 103.81])])
        # A change to the *other* possible address matters even on the same Rail tag.
        self.log.observe(receipt(changed), changed, TODAY)
        self.assertEqual(states(self.log, changed)[KEY]['status'], 'changed')

    def test_new_exit_and_rename_or_removal(self):
        self.log.decide(self.rows, [decision(self.rows, self.log)], TODAY)
        rows = copy.deepcopy(self.rows)
        rows[KEY]['links'].append(dict(rows[KEY]['links'][0], exit='MRT:B'))
        self.assertEqual(next(lr.differences(self.rows, rows))['change'], 'exitSetChanged')
        self.assertIsNone(states(self.log, rows)[KEY]['mapping'])
        changed = ('east', 'Example Hall 2')
        rows[changed] = dict(rows.pop(KEY), name=changed[1])
        self.log.observe(receipt(rows, 2), rows, TODAY)
        self.assertEqual(states(self.log, rows)[KEY]['status'], 'retired')
        self.assertEqual(states(self.log, rows)[changed]['status'], 'unreviewed')
        self.log.observe(receipt(self.rows, 3), self.rows, TODAY)
        self.assertIsNone(states(self.log, self.rows)[KEY]['mapping'])

    def test_explicit_pin_evidence_scope_and_guard_required(self):
        good = decision(self.rows, self.log)
        for change in [{'reviewer': ' '}, {'evidence': []}, {'guard': 'stale'}, {'reason': ''},
                       {'reviewBy': (TODAY + timedelta(days=181)).isoformat()}, {'station': 'missing'},
                       {'pin': {'postal': '000000', 'point': [1.3, 103.85]}}]:
            with self.subTest(change=change), self.assertRaises(j.BuildError):
                self.log.decide(self.rows, [dict(good, **change)], TODAY)
        with self.assertRaises(j.BuildError):
            self.log.decide(self.rows, [good, good], TODAY)
        self.assertFalse(self.log.latest)
        self.log.decide(self.rows, [good], TODAY)
        with self.assertRaisesRegex(j.BuildError, 'stale'):
            self.log.decide(self.rows, [good], TODAY)
        for action in ['defer', 'exclude']:
            d = decision(self.rows, self.log)
            del d['pin'], d['placeID']
            self.log.decide(self.rows, [dict(d, action=action)], TODAY)
            self.assertIsNone(states(self.log, self.rows)[KEY]['mapping'])

    def test_coincident_addresses_and_postcode_only_refresh_keep_identity(self):
        other = dict(PINS[0], postal='001234')
        rows = sample(pins=[PINS[0], other])
        self.log.observe(receipt(rows), rows, TODAY)
        pin, = rows[KEY]['pins']
        self.assertEqual(pin, {'point': PINS[0]['point'], 'postcodes': ['001234', '012345']})
        self.assertEqual(lr.review_limit(rows[KEY]), 365)
        d = dict(decision(self.rows, self.log), guard=lr.guard(rows[KEY], self.log.head), pin=pin)
        with self.assertRaisesRegex(j.BuildError, 'exact destination'):
            self.log.decide(rows, [dict(d, pin=dict(pin, postcodes=['012345']))], TODAY)
        self.log.decide(rows, [d], TODAY)
        updated = sample(pins=[dict(other, postal=None)])
        self.log.observe(receipt(updated), updated, TODAY)
        replay = lr.Ledger(self.log.pending)
        result = states(replay, updated)[KEY]
        self.assertEqual(result['mapping']['pin'], dict(pin, postcodes=[]))
        self.assertEqual(result['lastRecord']['decision'], d)
        with self.assertRaisesRegex(j.BuildError, 'stale'):
            replay.decide(updated, [d], TODAY)
        # Even a very close but distinct stored point is a different candidate.
        changed = sample(pins=[other, dict(PINS[0], point=[1.3010001, 103.801])])
        self.assertEqual(len(changed[KEY]['pins']), 2)
        self.assertIsNone(states(replay, changed)[KEY]['mapping'])
        self.assertIsNone(states(replay, sample(pins=[]))[KEY]['mapping'])

    def test_id_binds_point_not_postcodes_or_other_titles(self):
        rows = copy.deepcopy(self.rows)
        west = ('west', 'Other title')
        rows[west] = dict(rows.pop(('west', KEY[1])), name=west[1])
        rows[west]['pins'][1]['postcodes'] = ['999999']
        self.log.observe(receipt(rows), rows, TODAY)
        self.log.decide(rows, [decision(rows, self.log, k) for k in [KEY, west]], TODAY)
        self.assertEqual(states(self.log, rows)[west]['status'], 'identityApproved')
        with self.assertRaises(j.BuildError):
            lr.addresses([PINS[0], PINS[0]])
        with self.assertRaises(j.BuildError):
            lr.addresses([dict(PINS[0], postal='12345')])

    def test_single_address_is_not_automatic_and_still_has_a_deadline(self):
        rows = sample(pins=PINS[:1])
        self.log.observe(receipt(rows), rows, TODAY)
        self.assertIsNone(states(self.log, rows)[KEY]['mapping'])
        d = dict(decision(self.rows, self.log), guard=lr.guard(rows[KEY], self.log.head),
                 pin=rows[KEY]['pins'][0], reviewBy=(TODAY + timedelta(days=365)).isoformat())
        self.log.decide(rows, [d], TODAY)
        self.assertEqual(states(self.log, rows, TODAY + timedelta(days=365))[KEY]['status'], 'expired')

    def test_remote_branch_remains_visible_but_cannot_be_approved(self):
        rows = sample(pins=[PINS[0], dict(PINS[1], point=[1.42, 103.89])])
        self.log.observe(receipt(rows), rows, TODAY)
        far = next(p for p in rows[KEY]['pins'] if '123456' in p['postcodes'])
        d = decision(rows, self.log)
        with self.assertRaisesRegex(j.BuildError, 'outside'):
            self.log.decide(rows, [dict(d, pin=far)], TODAY)
        near = next(p for p in rows[KEY]['pins'] if p != far)
        self.log.decide(rows, [dict(d, pin=near)], TODAY)
        self.assertEqual(lr.review_limit(rows[KEY]), 180)
        other = dict(rows[KEY]['links'][0], coordinate=far['point'], exit='MRT:B')
        rows[KEY]['links'].append(other)
        self.assertFalse(lr.local_pin(rows[KEY], near))
        other['status'] = lr.CLOSED
        self.assertTrue(lr.local_pin(rows[KEY], near))

    def test_closed_only_and_conflicting_site_ids_cannot_be_approved(self):
        rows = copy.deepcopy(self.rows)
        rows[KEY]['links'][0]['status'] = lr.CLOSED
        self.log.observe(receipt(rows, 2), rows, TODAY)
        with self.assertRaisesRegex(j.BuildError, 'no active'):
            self.log.decide(rows, [decision(rows, self.log)], TODAY)
        self.log.observe(receipt(self.rows, 3), self.rows, TODAY)
        second = decision(self.rows, self.log, ('west', KEY[1]))
        with self.assertRaisesRegex(j.BuildError, 'conflicting place'):
            self.log.decide(self.rows, [decision(self.rows, self.log), dict(second, pin=self.rows[KEY]['pins'][0])], TODAY)

    def test_replay_integrity_release_gaps_and_concurrent_updates(self):
        with self.assertRaisesRegex(j.BuildError, 'intervening'):
            self.log.observe(receipt(self.rows, 3), self.rows, TODAY)
        with self.assertRaisesRegex(j.BuildError, 'changed bytes'):
            self.log.observe(dict(receipt(self.rows), railManifestSHA256='a' * 64), self.rows, TODAY)
        self.log.decide(self.rows, [decision(self.rows, self.log)], TODAY)
        with self.assertRaisesRegex(j.BuildError, 'broken'):
            lr.Ledger(self.log.pending.replace(b'test-fixture', b'altered'))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'ledger.jsonl'
            self.log.save(path)
            with self.assertRaisesRegex(j.BuildError, 'concurrently'):
                self.log.save(path)
            replay = lr.Ledger(path.read_bytes())
            replay.observe(receipt(self.rows), self.rows, TODAY)
            self.assertFalse(replay.pending)

    def test_cli_preview_record_decide_and_compare(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger = root / 'ledger.jsonl'
            ledger.touch()
            today = datetime.now(j.SGT).date()

            def run(version, label, name, *flags):
                rows = sample(label)
                sources = [(receipt(rows, version), rows)]
                if version > 1:
                    flags = [*flags, '--previous-rail', 'previous']
                    sources.append((receipt(self.rows), self.rows))
                output = root / name
                args = ['review', 'rail', str(output), '--manifest-sha256', sources[0][0]['railManifestSHA256'],
                        '--ledger', str(ledger), *flags]
                with patch('sys.argv', args), patch.object(lr, 'snapshot', side_effect=sources), redirect_stdout(io.StringIO()):
                    lr.main()
                return json.loads(output.read_bytes())

            self.assertTrue(run(1, 'MRT:A', 'preview')['dryRun'])
            self.assertEqual(ledger.read_bytes(), b'')
            initial = run(1, 'MRT:A', 'initial', '--record')
            d = dict(decision(self.rows, self.log), guard=initial['reviews'][0]['guard'],
                     reviewedOn=today.isoformat(), reviewBy=(today + timedelta(days=120)).isoformat())
            batch = root / 'decisions.json'
            batch.write_bytes(j.canonical([d]))
            result = run(1, 'MRT:A', 'applied', '--record', '--decisions', str(batch))
            self.assertEqual(result['reviews'][0]['mapping']['pin'], d['pin'])
            result = run(2, 'MRT:B', 'moved', '--record')
            self.assertEqual(result['changes'][0]['change'], 'possibleMove')
            self.assertIsNone(result['reviews'][0]['mapping'])
            self.assertEqual(len(lr.Ledger(ledger.read_bytes()).invalid), 1)

    def test_repository_ledger_replays(self):
        log = lr.Ledger(lr.LEDGER.read_bytes())
        self.assertTrue(log.source)
        self.assertTrue(lr.native.is_sha(log.head))

    def test_offline_rail_pin_and_lineage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            station = {'id': 'east', 'operational_status': 'active', 'exits': [
                {'id': 'MRT:A', 'label': 'A', 'operating_status': 'not_stated', 'operating_hours': [],
                 'accessibility': {'status': 'not_classified'}, 'nearby_landmarks': [KEY[1]]}]}
            raw = j.canonical({'schema_version': 1, 'publication_allowed': True, 'status': 'complete',
                               'gtfs': {'service_date': '2026-12-15'}, 'stations': [station]})
            (root / 'stage1-stations.json').write_bytes(raw)
            coords = root / 'stage2-exits.geojson'
            geo = {'type': 'FeatureCollection', 'metadata': {'schema_version': 1, 'status': 'complete',
                   'feature_count': 1, 'stage1_sha256': j.sha(j.compact_json_bytes(raw))}, 'features': [
                       {'properties': {'station_id': 'east', 'exit_id': 'MRT:A', 'label': 'A'},
                        'geometry': {'type': 'Point', 'coordinates': [103.8, 1.3]}}]}

            def pin():
                coords.write_bytes(j.canonical(geo))
                m = {'version': '2026.12.17.1', 'previous': None, 'service_date': '2026-12-15',
                     'asset_sha256': {'stage1-stations.json': j.sha(raw), coords.name: j.sha(coords.read_bytes())}}
                (root / 'manifest.json').write_bytes(j.canonical(m))
                return lr.digest(m)

            sha = pin()
            _, rows = lr.snapshot(root, sha, PINS)
            self.assertEqual(rows[KEY], self.rows[KEY])
            coords.write_bytes(b'{}')
            with self.assertRaisesRegex(j.BuildError, 'coordinate digest'):
                lr.snapshot(root, sha, PINS)
            geo['metadata']['stage1_sha256'] = 'f' * 64
            with self.assertRaisesRegex(j.BuildError, 'lineage'):
                lr.snapshot(root, pin(), PINS)
