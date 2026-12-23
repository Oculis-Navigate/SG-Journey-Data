"""SG-Rail routing_impact v1 projections over the two *verified* public assets.

The Rail exporter uses Stage 2 stations; Journey uses the same pins from GeoJSON,
including closed exits. No dependency on a checkout or an unverified guard file.
"""
import hashlib
import json
import re

from rail_network import STOP_FIELDS, decimal, text


def digest(value):
    # Rail canonical JSON has no terminal newline (unlike Journey manifests).
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _physical(value):
    if isinstance(value, list):
        return [_physical(v) for v in value]
    if isinstance(value, dict):
        return {k: _physical(v) for k, v in value.items() if k not in {
            'source_row', 'heading_verbatim', 'heading_source', 'sgwiki_heading_verbatim',
            'gtfs_stop_id', 'provisional', 'service_verbatim', 'evidence',
        }}
    return value


def platform_guards(station):
    sid = station['id']
    matches = station['gtfs_matches']
    stops = sorted(p for m in matches for p in m['child_stop_ids'])
    if not stops or len(stops) != len(set(stops)) or not station['platforms'] or not station['areas']:
        raise ValueError(f'{sid}: incomplete or ambiguous platform inventory')
    layout = {
        'platforms': _physical(station['platforms']), 'areas': _physical(station['areas']),
        'coverage': station['layout_coverage'], 'platform_stops': stops, 'codes': sorted(station['codes']),
        'connections': _physical(station['station_connections']),
    }
    service = {
        'bindings': sorted((m['stop_id'], sorted(m['child_stop_ids']), sorted(m['route_names']))
                           for m in matches),
        'directions': [{k: p.get(k) for k in ('level', 'label', 'line_keys', 'heading_verbatim',
                                             'gtfs_stop_id', 'heading_source')} for p in station['platforms']],
    }
    return {'layout': digest(['layout-v1', sid, layout]), 'service': digest(['service-v1', sid, service])}


def rail_guards(inventory, geo, network):
    pins = {}
    for feature in geo['features']:
        prop = feature['properties']
        key = prop['station_id'], prop['exit_id']
        if key in pins:
            raise ValueError('duplicate guard pin')
        pins[key] = feature['geometry']['coordinates']
    stations = {}
    for row in inventory['stations']:
        sid = row['id']
        if sid in stations or row['exit_inventory_status'] != 'complete' or not row['exits']:
            raise ValueError('duplicate station or incomplete exit inventory')
        guards = platform_guards(row)
        approaches = {}
        for e in row['exits']:
            eid = e['id']
            record = {k: e[k] for k in ('accessibility', 'operating_hours', 'operating_status',
                                        'status_notes', 'alternative_exits', 'destinations')}
            record.update(coordinates=pins.pop((sid, eid)), bus_stops=sorted(e['bus_stop_codes']),
                          bus_points=sorted((m['bus_stop_code'], m['lta']['Longitude'], m['lta']['Latitude'])
                                            for m in row['bus_links'] if eid in m['resolved_exit_ids']))
            approaches[eid] = digest(['access-v1', guards['layout'], eid, record])
        stations[sid] = {**guards, 'approaches': approaches}
    if not stations or pins:
        raise ValueError('unmatched rail guard inventory')
    return {'schema_version': 1, 'publication_allowed': False, 'network': network,
            'service_date': inventory['gtfs']['service_date'], 'stations': stations}


def boarding_guard(station, stops, membership):
    """Extra local guard: platform group/geometry and actual raw GTFS line/type.

    The global network gate remains mandatory. This catches reassignment even
    when the *newly reviewed* network retains the same child IDs and headings.
    """
    rows = []
    for match in station['gtfs_matches']:
        for sid in match['child_stop_ids']:
            values = [decimal(stops[sid].get(k)) if k in ('stop_lat', 'stop_lon')
                      else text(stops[sid].get(k)) for k in STOP_FIELDS]
            rows.append((sid, values, sorted(membership[sid])))
    return digest(['boarding-v1', station['id'], sorted(rows)])


def mismatch(pin, current):
    """The evidence selects its dependencies. Never fill a missing one from current data."""
    return [field for field, value in pin.items() if current.get(field) != value]


def valid_hash(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None


# Existing station-structural-v2 allowance, NOT a surveyed walking time.
# REVIEW.md, Tanah Merah branch; data-v2026.12.17.1, 15 December train feed.
# Do not refresh from a build. Recheck the two signed groups and the actual walk.
EW4 = 'tanah-merah'
EW4_EXPECTED = {
    'layout': '62f98884a3c453ccbc4741fdb5b097bb6de188143ac807c9019f38e9077e2ffc',
    'service': '0c4a8f2638f68357a0f9d78d5d751887fd975d1cf6dbe609dcb4c6d49ef3ab4f',
    'boarding': '550c37f2f75dd0772da72977129461d266b56e4fa242c64b96d27c7e039a259f',
    'signedGroups': True,
}
EW4_PAIRS = frozenset(pair for other in ('CG_A', 'CG_B')
                      for pair in (('EW4_A', other), (other, 'EW4_A')))


def binding(guards, stations):
    # Never reuse EW4's same-level shortcut if the prior can no longer be tied
    # to its physical platforms. A missing station identity cannot be scoped.
    if EW4 not in stations:
        raise ValueError('EW4 missing from Rail inventory; review station identities')
    return {'version': 'station-guards-v1', 'stationsSHA256': digest(guards['stations']),
            'ew4': stations[EW4]['transferEvidence']}


def held(binding):
    if (not isinstance(binding, dict) or set(binding) != {'version', 'stationsSHA256', 'ew4'}
            or binding['version'] != 'station-guards-v1' or not valid_hash(binding['stationsSHA256'])):
        raise ValueError('missing or invalid station timing guards')
    actual = binding['ew4']
    if (not isinstance(actual, dict) or actual.keys() != EW4_EXPECTED.keys()
            or type(actual['signedGroups']) is not bool
            or not all(valid_hash(actual[k]) for k in ('layout', 'service', 'boarding'))):
        raise ValueError('invalid EW4 transfer evidence')
    return mismatch(EW4_EXPECTED, actual)
