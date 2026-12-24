"""One reviewed rail generation in a timetable spanning a network opening."""
import csv
import datetime as dt
import io
import re
import zipfile
from zoneinfo import ZoneInfo

from rail_network import binding_for_reference, fingerprint_archive, text


def today():
    return dt.datetime.now(ZoneInfo('Asia/Singapore')).date()


def check_window(window, day):
    if not isinstance(window, dict) or window.keys() - {'effective_from', 'effective_until_exclusive'}:
        raise ValueError('invalid rail service window')
    for key in ('effective_from', 'effective_until_exclusive'):
        if key not in window:
            continue
        value = window[key]
        if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
            raise ValueError('invalid rail ' + key)
        boundary = dt.date.fromisoformat(value)
        if key == 'effective_from' and day < boundary:
            raise ValueError(f'Rail release not effective until {value} (Asia/Singapore)')
        if key == 'effective_until_exclusive' and day >= boundary:
            raise ValueError(f'GTFS physical network changed by {value}; review the next Rail release')


def _rows(archive, name, required):
    with archive.open(name) as stream:
        reader = csv.DictReader(io.TextIOWrapper(stream, encoding='utf-8-sig', newline=''), strict=True)
        fields = reader.fieldnames or []
        if len(fields) != len(set(fields)) or not set(required) <= set(fields):
            raise ValueError('invalid GTFS header: ' + name)
        for row in reader:
            if None in row or None in row.values() or any(row[k] != text(row[k]) for k in required):
                raise ValueError('invalid GTFS row: ' + name)
            yield row


def _date(value):
    if not re.fullmatch('[0-9]{8}', value):
        raise ValueError('invalid GTFS service date')
    return dt.datetime.strptime(value, '%Y%m%d').date()


def _first_possible(archive, services):
    # Use a conservative lower bound. Weekday masks and removals can delay
    # service but must never extend the lifetime of an old network.
    starts, seen = {}, set()
    if 'calendar.txt' in archive.namelist():
        for row in _rows(archive, 'calendar.txt', ('service_id', 'start_date', 'end_date')):
            key = row['service_id']
            start = _date(row['start_date'])
            if not key or key in starts or start > _date(row['end_date']):
                raise ValueError('ambiguous GTFS calendar')
            starts[key] = start
    if 'calendar_dates.txt' in archive.namelist():
        for row in _rows(archive, 'calendar_dates.txt', ('service_id', 'date', 'exception_type')):
            key, day = row['service_id'], _date(row['date'])
            if not key or (key, day) in seen or row['exception_type'] not in ('1', '2'):
                raise ValueError('ambiguous GTFS exception')
            seen.add((key, day))
            if row['exception_type'] == '1':
                starts[key] = min(day, starts.get(key, day))
    if not services or not services <= starts.keys():
        raise ValueError('missing extension service calendar')
    return min(starts[key] for key in services)


def _project(archive, excluded):
    # Keep the source archive intact. Give OTP and station timing the very
    # same bounded view; don't leave hidden platforms in the walking graph.
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', compression=zipfile.ZIP_DEFLATED) as target:
        for name in archive.namelist():
            if name not in excluded:
                if name not in ('agency.txt', 'routes.txt', 'feed_info.txt'):
                    raise ValueError('unsupported mixed GTFS table: ' + name)
                target.writestr(name, archive.read(name))
                continue
            column, removed = excluded[name]
            with archive.open(name) as source, target.open(name, 'w') as dest:
                rows = csv.reader(io.TextIOWrapper(source, encoding='utf-8-sig', newline=''), strict=True)
                with io.TextIOWrapper(dest, encoding='utf-8', newline='') as stream:
                    writer = csv.writer(stream)
                    header = next(rows)
                    writer.writerow(header)
                    index = header.index(column)
                    writer.writerows(row for row in rows if text(row[index]) not in removed)
    return out.getvalue()


def select(raw, inventory, manifest, expected, day):
    window = {}
    if 'effective_from' in manifest:
        window['effective_from'] = manifest['effective_from']
        check_window(window, day)
        if manifest['effective_from'] != manifest['service_date']:
            raise ValueError('effective_from differs from reviewed service day')
    # This validates the complete original ZIP, including foreign keys and
    # duplicate identities, before any projection. Never infer a legacy hash.
    reviewed = inventory.get('gtfs', {}).get('source_zip_sha256')
    if expected is None or binding_for_reference(reviewed, expected, fingerprint_archive(raw)) == expected:
        return raw, window
    codes = {code for station in inventory['stations'] for match in station['gtfs_matches'] for code in match['codes']}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        stops = list(_rows(archive, 'stops.txt', ('stop_id', 'parent_station', 'location_type', 'stop_code')))
        roots = {text(s['stop_id']) for s in stops if s['location_type'] == '1' and not s['parent_station']
                 and s['stop_code'] and s['stop_code'] not in codes}
        if not codes or not roots:
            raise ValueError('GTFS physical network differs without a new station family')
        children = {text(s['stop_id']): s['parent_station'] for s in stops if s['parent_station'] in roots}
        trips = {text(t['trip_id']): t['service_id'] for t in _rows(archive, 'trips.txt', ('trip_id', 'service_id'))}
        served, services = set(), set()
        for call in _rows(archive, 'stop_times.txt', ('trip_id', 'stop_id')):
            stop = text(call['stop_id'])
            if stop in roots:
                raise ValueError('GTFS call at extension parent')
            if stop in children:
                served.add(children[stop])
                services.add(trips[text(call['trip_id'])])
        if served != roots:
            raise ValueError('undated new GTFS station family')
        window['effective_until_exclusive'] = _first_possible(archive, services).isoformat()
        check_window(window, day)
        removed = {trip for trip, service in trips.items() if service in services}
        result = _project(archive, {
            'stops.txt': ('stop_id', roots | children.keys()),
            'trips.txt': ('trip_id', removed), 'stop_times.txt': ('trip_id', removed),
            'calendar.txt': ('service_id', services), 'calendar_dates.txt': ('service_id', services),
        })
    if fingerprint_archive(result) != expected:
        raise ValueError('GTFS physical network differs even before opening')
    return result, window
