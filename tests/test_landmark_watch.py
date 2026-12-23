"""Offline catch-up and authority boundaries for scheduled review."""
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import journey_data as j
import landmark_review as lr
import landmark_watch as watch

TODAY = date(2026, 12, 19)
PLACE = 'Example Hall </script><script>bad()</script>'
PIN = {'postcodes': ['012345'], 'point': [1.301, 103.801]}
PINS = [{'name': PLACE, 'postal': '012345', 'point': PIN['point']}]


def tag(index):
    return f'data-v2026.12.17.{index}'


def fixture(index, label):
    entry = {'id': 'MRT:' + label, 'label': label, 'operating_status': 'not_stated', 'operating_hours': [],
             'accessibility': {'status': 'not_classified'}, 'nearby_landmarks': [PLACE]}
    station = {'id': 'fixture', 'operational_status': 'active', 'exits': [entry]}
    stage1 = j.canonical({'schema_version': 1, 'publication_allowed': True, 'status': 'complete',
                          'gtfs': {'service_date': '2026-12-15'}, 'stations': [station]})
    geo = {'type': 'FeatureCollection', 'metadata': {'schema_version': 1, 'status': 'complete',
           'feature_count': 1, 'stage1_sha256': j.sha(j.compact_json_bytes(stage1))}, 'features': [
               {'properties': {'station_id': 'fixture', 'exit_id': entry['id'], 'label': label},
                'geometry': {'type': 'Point', 'coordinates': [103.8, 1.3]}}]}
    files = {'stage1-stations.json': stage1, 'stage2-exits.geojson': j.canonical(geo)}
    manifest = {'version': tag(index)[6:], 'previous': tag(index - 1)[6:] if index > 1 else None,
                'service_date': '2026-12-15', 'asset_sha256': {k: j.sha(v) for k, v in files.items()}}
    files['manifest.json'] = j.canonical(manifest)
    return files


class WatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.files = {tag(i): fixture(i, letter) for i, letter in enumerate('ABA', 1)}
        for name, data in self.files[tag(1)].items():
            (self.root / name).write_bytes(data)
        source, self.rows = lr.snapshot(self.root, j.sha(self.files[tag(1)]['manifest.json']), PINS)
        ledger = lr.Ledger()
        ledger.observe(source, self.rows, TODAY)
        self.facts = next(iter(self.rows.values()))
        d = {'action': 'approve', 'station': 'fixture', 'name': PLACE, 'pin': PIN, 'placeID': 'test-site',
             'evidence': ['fixture'], 'reviewer': 'fixture', 'reason': 'synthetic test',
             'guard': lr.guard(self.facts, ledger.head), 'reviewedOn': TODAY.isoformat(),
             'reviewBy': (TODAY + timedelta(days=1)).isoformat()}
        ledger.decide(self.rows, [d], TODAY)
        self.raw = ledger.pending

    def metadata(self, command, timeout):
        self.assertEqual(command[:4], ['gh', 'api', '--hostname', 'github.com'])
        name = command[-1].split('/')[-1]
        version = tag(3) if name == 'latest' else name
        return j.canonical({'tag_name': version, 'draft': False, 'prerelease': False, 'published_at': 'fixture',
                            'assets': [{'name': 'manifest.json', 'state': 'uploaded',
                                        'digest': 'sha256:' + j.sha(self.files[version]['manifest.json'])}]})

    def download(self, url, limit, hosts):
        prefix, version, name = url.rsplit('/', 2)
        self.assertEqual(prefix, 'https://github.com/Oculis-Navigate/SG-Rail-Data/releases/download')
        self.assertEqual(hosts, watch.HOSTS)
        return self.files[version][name], {}

    def test_catch_up_preserves_intermediate_move_without_writing(self):
        folder = self.root / 'watch'
        with patch.object(watch.subprocess, 'check_output', self.metadata), patch.object(j, 'get', self.download):
            results = watch.check(folder, self.raw, PINS, TODAY)
        self.assertEqual([r['tag'] for r in results], [tag(2), tag(3)])
        self.assertEqual([r['invalidated'] for r in results], [1, 0])
        self.assertTrue(all(r['changes']['possibleMove'] == 1 for r in results))
        summary = watch.summary(results)
        self.assertNotIn(PLACE, summary)
        self.assertNotIn(PIN['postcodes'][0], summary)
        report = json.loads((folder / (tag(3) + '.json')).read_bytes())
        self.assertEqual(report['reviews'][0]['status'], 'changed')
        self.assertIsNone(report['reviews'][0]['mapping'])
        ledger = lr.Ledger(self.raw)
        self.assertTrue(report['dryRun'])
        self.assertFalse(report['publicationCandidate'])
        self.assertEqual(next(ledger.review(self.rows, TODAY))['status'], 'identityApproved')

    def test_unchanged_tag_still_checks_expiry(self):
        pin = j.sha(self.files[tag(1)]['manifest.json'])
        with patch.object(watch, 'release', return_value=(tag(1), pin)), patch.object(j, 'get', self.download):
            row, = watch.check(self.root / 'current', self.raw, PINS, TODAY + timedelta(days=1))
        self.assertEqual(row['counts']['expired'], 1)
        self.assertFalse(row['receiptNeeded'])
        self.assertFalse(row['changes'])

    def test_bad_digests_or_unstable_latest_stop_the_check(self):
        pin = j.sha(self.files[tag(1)]['manifest.json'])
        with patch.object(j, 'get', self.download):
            with patch.object(watch, 'release', return_value=(tag(1), '0' * 64)), self.assertRaisesRegex(j.BuildError, 'digest'):
                watch.check(self.root / 'bad', self.raw, PINS, TODAY)
            with patch.object(watch, 'release', side_effect=[(tag(1), pin), (tag(2), '1' * 64)]), self.assertRaisesRegex(j.BuildError, 'latest changed'):
                watch.check(self.root / 'race', self.raw, PINS, TODAY)
            self.assertFalse((self.root / 'race').exists())
            self.files[tag(1)]['stage1-stations.json'] += b' '
            with patch.object(watch, 'release', return_value=(tag(1), pin)), self.assertRaisesRegex(j.BuildError, 'digest'):
                watch.check(self.root / 'bad-asset', self.raw, PINS, TODAY)

    def test_reject_unpublished_missing_digest_and_invalid_parent(self):
        data = json.loads(self.metadata(['gh', 'api', '--hostname', 'github.com', 'latest'], 45))
        for change in [{'draft': True}, {'prerelease': True}, {'assets': []}, {'tag_name': '../main'}]:
            with self.subTest(change=change), patch.object(watch.subprocess, 'check_output', return_value=j.canonical(dict(data, **change))), self.assertRaises(j.BuildError):
                watch.release()
        with patch.object(watch.subprocess, 'check_output') as run, self.assertRaises(j.BuildError):
            watch.release('data-v../../main')
        run.assert_not_called()
        self.files[tag(3)]['manifest.json'] = j.canonical({'version': tag(3)[6:], 'previous': tag(3)[6:]})
        with patch.object(watch.subprocess, 'check_output', self.metadata), patch.object(j, 'get', self.download), self.assertRaisesRegex(j.BuildError, 'cycle'):
            watch.check(self.root / 'cycle', self.raw, PINS, TODAY)
