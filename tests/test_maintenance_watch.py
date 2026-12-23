import json
import os
import tempfile
import unittest
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import maintenance_watch as m
import walking_review as w

NOW = datetime(2026, 12, 23, 8, tzinfo=UTC)
WORKFLOW = {'state': 'active', 'id': 8, 'created_at': '2026-12-13T03:00:00Z'}
CHECK = {c.workflow: c for c in m.CHECKS}


def run(age=2, result='success', now=NOW):
    return {'event': 'schedule', 'id': 12, 'workflow_id': 8, 'head_branch': 'main',
            'created_at': (now - timedelta(hours=age)).isoformat(), 'conclusion': result,
            'status': 'completed' if result else 'in_progress'}


class ScheduleTests(unittest.TestCase):
    def test_failure_cancellation_stall_and_silent_gap(self):
        c = CHECK['build-ntu.yml']
        self.assertFalse(m.status(c, WORKFLOW, [run(), run(22, 'failure')], NOW))
        self.assertIsNone(m.status(c, WORKFLOW, [run(1, None), run(24)], NOW))
        self.assertIn('stalled', m.status(c, WORKFLOW, [run(4, None), run(24)], NOW))
        for result in ('failure', 'cancelled', 'timed_out', 'skipped'):
            self.assertEqual(m.status(c, WORKFLOW, [run(24), run(2, result)], NOW), result)
        self.assertIn('overdue', m.status(c, WORKFLOW, [run(37)], NOW))
        self.assertIn('disabled', m.status(c, dict(WORKFLOW, state='disabled_inactivity'), [], NOW))
        self.assertIn('not installed', m.status(c, None, [], NOW))
        with self.assertRaises(m.j.BuildError):
            m.status(c, WORKFLOW, [dict(run(), event='workflow_dispatch')], NOW)

    def test_new_monitors_wait_only_for_first_scheduled_run(self):
        created = dict(WORKFLOW, created_at=NOW.isoformat())
        for key in ('watch-infrastructure.yml', 'review-rail-landmarks.yml', 'watch-inbox.yml', 'build-native-data.yml'):
            c = CHECK[key]
            entry = dict(created, path='.github/workflows/' + key)
            due = NOW + timedelta(hours=c.hours)
            with self.subTest(workflow=key), patch.object(m, 'api', return_value={'workflow_runs': []}) as api:
                self.assertEqual(m.scheduled(c, [entry], due - timedelta(seconds=1)), [])
                api.assert_called_once()
                self.assertIn('overdue', m.status(c, dict(entry, updated_at=due.isoformat()), [], due))
                self.assertIn('disabled', m.status(c, dict(entry, state='disabled_manually'), [], NOW))
        c = CHECK['review-rail-landmarks.yml']
        later = NOW + timedelta(hours=4)
        self.assertEqual(m.status(c, created, [run(1, 'failure', later)], later), 'failure')
        self.assertIn('stalled', m.status(c, created, [run(3, None, later)], later))

    def test_first_lta_comparison_starts_at_schedule_rollout_not_file_creation(self):
        c = CHECK['build-lta.yml']
        start = c.scheduled_from
        self.assertIsNone(m.status(c, WORKFLOW, [], start + timedelta(hours=1)))
        self.assertIn('overdue', m.status(c, WORKFLOW, [], start + timedelta(hours=c.hours)))
        self.assertEqual(m.status(c, WORKFLOW, [run(1, 'failure', start + timedelta(hours=3))],
                                  start + timedelta(hours=3)), 'failure')

    def test_quarterly_rollover_and_first_run_grace(self):
        c = CHECK['check-nus-calendar.yml']
        self.assertIsNone(m.status(c, WORKFLOW, [], NOW))
        jan6 = datetime(2027, 1, 6, 2, tzinfo=UTC)
        self.assertTrue(m.status(c, WORKFLOW, [], jan6))
        self.assertFalse(m.status(c, WORKFLOW, [run(23, now=jan6)], jan6))
        self.assertTrue(m.status(c, WORKFLOW, [run(26, now=jan6)], jan6))

    def test_rail_red_only_suppressed_if_local_delivery_succeeded(self):
        c = CHECK['watch-infrastructure.yml']
        with patch.object(m, 'api') as api:
            for result in ('success', 'failure', 'skipped'):
                api.return_value = {'jobs': [{'name': 'notify', 'conclusion': result}]}
                self.assertEqual(bool(m.status(c, WORKFLOW, [run(result='failure')], NOW)), result != 'success')

    def test_green_calendar_does_not_acknowledge_failed_full_ntu_check(self):
        c = CHECK['build-ntu.yml']
        entry = dict(WORKFLOW, path='.github/workflows/build-ntu.yml')
        jan7 = datetime(2027, 1, 7, tzinfo=UTC)
        with patch.object(m, 'api') as api:
            for result in ('failure', 'success'):
                api.return_value = {'workflow_runs': [run(now=jan7), run(49, result, jan7)]}
                self.assertEqual(bool(m.scheduled(c, [entry], jan7)), result == 'failure')

    def test_successful_changed_candidate_and_skipped_job(self):
        c = CHECK['build-native-data.yml']
        entry = dict(WORKFLOW, path='.github/workflows/' + c.workflow)
        job = {'name': 'Native graph and full transfer parity (read only)', 'conclusion': 'success',
               'steps': [{'name': 'New native candidate needs review', 'conclusion': 'success'}]}
        with patch.object(m, 'api') as api:
            def check():
                api.side_effect = [{'workflow_runs': [run()]}, {'jobs': [job]}]
                return m.scheduled(c, [entry], NOW)
            self.assertIn('New native candidate', check()[0])
            job['steps'][0]['conclusion'] = 'skipped'
            self.assertFalse(check())
            job['conclusion'] = 'skipped'
            self.assertIn('did not run', check()[0])


class EvidenceTests(unittest.TestCase):
    def test_existing_station_filter_exact_exit_not_unrelated_videos(self):
        index = w.index()
        self.assertGreaterEqual(sum(map(len, index.values())), 77)
        old = {'layout': 'x', 'service': 'a', 'approaches': {'MRT:C': '1'}}
        new = dict(old, approaches={'MRT:C': '2'})
        rows = w.compare({'yew-tee': old, 'dhoby-ghaut': old}, {'yew-tee': new, 'dhoby-ghaut': new}, index)
        self.assertNotIn('youtube', rows[0])
        self.assertIn('xCcxQCkavq4&t=1s', rows[1])
        self.assertIn('EnmrIQxM6Eg&t=30s', rows[1])
        self.assertNotIn('NS5 → MRT:C', rows[1])
        self.assertIn('no matching', w.compare({'yew-tee': new}, {'yew-tee': dict(new, approaches={'MRT:C': '2', 'MRT:B': '3'})}, index)[0])
        self.assertIn('youtube', w.compare({'orchard': old}, {'orchard': dict(old, layout='y')}, index)[0])
        self.assertNotIn('youtube', w.compare({'orchard': old}, {'orchard': dict(old, service='y')}, index)[0])
        self.assertIn('removed', w.compare({'orchard': old}, {}, index)[0])
        self.assertEqual(w.compare({'orchard': old}, {'orchard': old}, index), [])

    def test_intermediate_exit_change_survives_reversion_and_annual_reminder(self):
        tags = [f'data-v2026.12.17.{n}' for n in (1, 2, 3)]
        manifest = {'asset_sha256': {'stage1-stations.json': 'x', 'stage2-exits.geojson': 'y'}}
        history = [(tag, ('pin', manifest)) for tag in tags]
        def station(identity):
            return {'stations': {'yew-tee': {'layout': 'z', 'service': 'a', 'approaches': {'MRT:C': identity}}}}
        with (patch.object(w.landmark_watch, 'chain', return_value=history),
              patch.object(w.landmark_watch, 'download', return_value=b'{}'),
              patch.object(w.landmark_review, 'snapshot'),
              patch.object(w.landmark_watch, 'release', return_value=(tags[-1], 'pin')),
              patch.object(w.timing_guards, 'rail_guards', side_effect=[station('a'), station('b'), station('a')])):
            rows = '\n'.join(w.review(Path('.'), w.REVIEW_BY))
            self.assertEqual(rows.count('EnmrIQxM6Eg'), 2)
            self.assertIn('Annual walking evidence', rows)
            self.assertIn(tags[1], rows)
            self.assertIn(tags[2], rows)

    def test_index_rejects_unsafe_links_and_duplicate_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'index.md'
            data = w.INDEX.read_text()
            for text in (data.replace('www.youtube.com', 'test.invalid'), data + data.splitlines()[-1]):
                p.write_text(text)
                with self.assertRaises(m.j.BuildError):
                    w.index(p)

    def test_windows_and_routing_not_bus_display_version(self):
        values = {'busRelease': 'old display', 'busRoutingFingerprint': 'x', 'railRelease': 'a',
                  'railManifestSHA256': 'pin', 'railServiceWindow': {'effective_until_exclusive': '2026-12-26'}}
        def check(day, pin='pin', bus='x'):
            return m.compatibility(values, ('a', pin), bus, date(2026, 12, day))
        self.assertFalse(check(18))
        self.assertIn('ends before', check(19)[0])
        self.assertIn('not valid', check(26)[0])
        self.assertEqual(len(check(18, pin='other', bus='y')), 2)

    def test_lta_freshness_boundaries_and_stable_tag_pin(self):
        with patch.object(m, 'api') as api, patch.object(m, 'asset') as asset:
            for age, text in [(6.99, ''), (7, 'refresh due'), (14, '14-day')]:
                asset.return_value = json.dumps({'provider': 'lta', 'schemaVersion': 1,
                    'oldestPageAt': NOW.timestamp() - age * 86400,
                    'busRoutingFingerprint': 'bus-routing-v1:' + '0' * 64}).encode()
                api.return_value = {'draft': False, 'prerelease': False, 'tag_name': 'lta-v1-' + m.j.sha(asset.return_value)}
                _, alerts = m.lta(NOW)
                self.assertEqual(bool(alerts), bool(text))
                if alerts:
                    self.assertIn(text, alerts[0])
            asset.return_value += b' '
            with self.assertRaises(m.j.BuildError):
                m.lta(NOW)

    def test_unknown_source_cannot_clear_sibling_or_block_other_probes(self):
        with (patch.object(m, 'api', side_effect=OSError('do not publish this text')),
              patch.object(m, 'landmarks', return_value=[]), patch.object(m.walking_review, 'review', return_value=[]),
              patch.object(m.landmark_watch, 'release', return_value=('r', 'h')),
              patch.object(m, 'lta', return_value=('z', ['LTA due']))):
            groups, failed = m.scan(NOW)
            self.assertIn('LTA due', groups['LTA'])
            self.assertIn('Monitoring', failed)
            self.assertIn('NTU', failed)
            self.assertNotIn('do not publish', str(groups))


class DeliveryTests(unittest.TestCase):
    @patch.dict(os.environ, {'RAIL_MAINTAINER': 'Oculis-Navigate/dataset-admins'})
    def test_create_deduplicate_update_recover_recur_without_editing_people(self):
        posts, tickets, comments = [], [], []

        def send(repo, path, data):
            self.assertEqual(repo, m.HOME)
            posts.append(path)
            obj = dict(data, user={'login': m.BOT}, number=42)
            if path == 'issues':
                tickets.append(obj)
            else:
                comments.append(obj)

        def update(text, failed=False):
            m.notify('Rail', [text] if text else [], failed, tickets, 'run')

        with patch.object(m, 'api', send), patch.object(m, 'pages', return_value=comments):
            update('')
            update('failure /actions/runs/123')
            self.assertIn('@Oculis-Navigate/dataset-admins', tickets[0]['body'])
            update('failure /actions/runs/456')
            update('', True)
            self.assertEqual(posts, ['issues'])
            update('new direction')
            comments.append({'user': {'login': 'member'}, 'body': 'ignored'})
            update('new direction')
            update('')
            update('')
            update('new direction')
            self.assertEqual(posts, ['issues'] + ['issues/42/comments'] * 3)
            tickets.clear()
            update('still outstanding')
            self.assertEqual(posts[-1], 'issues')

    def test_bad_owner_and_untrusted_dispatch_blocked(self):
        with patch.dict(os.environ, {'DATASET_MAINTAINER': 'person\n@other'}, clear=True), self.assertRaises(m.j.BuildError):
            m.owner('Rail')
        with (patch.dict(os.environ, {}, clear=True), patch('sys.argv', ['watch', '--notify']),
              patch.object(m, 'scan') as scan, self.assertRaises(m.j.BuildError)):
            m.main()
        scan.assert_not_called()
