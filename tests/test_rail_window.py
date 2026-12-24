import datetime as dt
import io
import unittest
import zipfile

import rail_window as window
from rail_network import fingerprint_archive
from station_timing import LINES


EVE = dt.date(2026, 12, 25)
OPENING = dt.date(2026, 12, 26)
INVENTORY = {'stations': [{'gtfs_matches': [{'codes': ['A']}]}]}


def feed(mixed=True):
    tables = {
        'stops.txt': 'stop_id,stop_name,stop_code,location_type,parent_station\nA,Alpha,A,1,\nA1,Alpha,A,0,A\n',
        'routes.txt': 'route_id,route_short_name,route_type\nR,TE,1\nN,TEL,1\n',
        'trips.txt': 'trip_id,route_id,service_id\nold,R,daily\n',
        'stop_times.txt': 'trip_id,stop_id,departure_time\nold,A1,24:15:00\n',
        'calendar.txt': 'service_id,start_date,end_date\ndaily,20260101,20271231\n',
        'calendar_dates.txt': 'service_id,date,exception_type\n',
    }
    if mixed:
        tables['stops.txt'] += 'B,Bravo,B,1,\nB1,Bravo,B,0,B\nE,Exit,,2,B\n'
        tables['trips.txt'] += 'new,N,future\nshort,N,future\n'
        tables['stop_times.txt'] += 'new,A1,05:45:00\nnew,B1,05:50:00\nshort,A1,09:00:00\n'
        tables['calendar.txt'] += 'future,20261226,20271231\n'
    return tables


def archive(tables):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as output:
        for name, data in tables.items():
            output.writestr(name, data)
    return buffer.getvalue()


class RailWindowTests(unittest.TestCase):
    def test_opening_te_spelling_preserves_raw_zip_and_date_gate(self):
        from unittest.mock import patch
        from rail_network import binding_for_reference as bind
        archive_id = '4597ddbe23e7c661df533f5c2c8974dc9c06ede1da0b1c1f9e07225c97bfdef0'
        expected = 'rail-network-v1:a68af7b2f488390d14b303f913c1a542975aab0ed5082a711106a8e923e6bddd'
        current = 'rail-network-v1:86c6657248a829765aebadb9957e899b470a805b769a3a912ce23c603e79ebd2'
        other = 'rail-network-v1:' + 'b' * 64
        self.assertEqual(bind(archive_id, expected, current), expected)
        for a, b, c in [('a' * 64, expected, current), (archive_id, other, current),
                        (archive_id, expected, other), (archive_id, current, expected)]:
            self.assertEqual(bind(a, b, c), c)
        manifest = {'effective_from': OPENING.isoformat(), 'service_date': OPENING.isoformat()}
        inventory = {**INVENTORY, 'gtfs': {'source_zip_sha256': archive_id}}
        raw = archive(feed(False))
        with patch.object(window, 'fingerprint_archive', return_value=current):
            with self.assertRaisesRegex(ValueError, 'not effective'):
                window.select(raw, inventory, manifest, expected, EVE)
            self.assertEqual(window.select(raw, inventory, manifest, expected, OPENING),
                             (raw, {'effective_from': OPENING.isoformat()}))
            with self.assertRaisesRegex(ValueError, 'without a new station family'):
                window.select(raw, INVENTORY, manifest, expected, OPENING)

    def setUp(self):
        self.reviewed = fingerprint_archive(archive(feed(False)))
        self.tables = feed()

    def select(self, day=EVE):
        return window.select(archive(self.tables), INVENTORY, {}, self.reviewed, day)

    def test_projection_keeps_overnight_trip_and_excludes_whole_future_services(self):
        data, period = self.select()
        self.assertEqual(period, {'effective_until_exclusive': '2026-12-26'})
        self.assertEqual(fingerprint_archive(data), self.reviewed)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for name, original in feed(False).items():
                self.assertEqual(z.read(name).decode().splitlines(), original.splitlines())
        self.assertEqual(LINES['TE'], LINES['TEL'])
        with self.assertRaisesRegex(ValueError, 'review the next'):
            self.select(OPENING)
        with self.assertRaises(ValueError):
            window.check_window(period, OPENING)  # Publication recheck.

    def test_new_release_gates_even_an_exact_physical_match(self):
        raw = archive(self.tables)
        expected = fingerprint_archive(raw)
        m = {'effective_from': '2026-12-26', 'service_date': '2026-12-26'}
        self.assertNotEqual(expected, self.reviewed)
        with self.assertRaisesRegex(ValueError, 'not effective'):
            window.select(raw, INVENTORY, m, expected, EVE)
        self.assertEqual(window.select(raw, INVENTORY, m, expected, OPENING), (raw, {'effective_from': '2026-12-26'}))
        for value in (None, '', '20261226', '2026-02-29', '2026-12-25'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                window.select(raw, INVENTORY, {**m, 'effective_from': value}, expected, OPENING)

    def test_calendar_dates_only_and_earlier_addition(self):
        del self.tables['calendar.txt']
        with self.assertRaisesRegex(ValueError, 'missing extension'):
            self.select()
        self.tables['calendar_dates.txt'] += 'daily,20261225,1\nfuture,20261226,1\n'
        self.assertEqual(self.select()[1]['effective_until_exclusive'], '2026-12-26')
        self.tables['calendar.txt'] = feed()['calendar.txt']
        self.tables['calendar_dates.txt'] += 'future,20261225,1\n'
        with self.assertRaisesRegex(ValueError, 'review the next'):
            self.select()

    def test_no_suppression_of_current_changes_or_invalid_future_rows(self):
        for name, before, after in [('stops', 'A1,Alpha', 'A1,Moved'), ('trips', 'old,R', 'old,N'),
                                    ('calendar', '20261226', '20261101'), ('calendar', '20261226', '20260230'),
                                    ('stop_times', 'new,B1', 'new,UNKNOWN'), ('stop_times', 'new,B1', 'new,A1'),
                                    ('calendar_dates', 'exception_type\n', 'exception_type\nfuture,20261225,3\n')]:
            with self.subTest(name=name, after=after), self.assertRaises(ValueError):
                self.tables = feed()
                self.tables[name + '.txt'] = self.tables[name + '.txt'].replace(before, after)
                self.select()
