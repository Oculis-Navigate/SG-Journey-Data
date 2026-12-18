import datetime as dt
import io
import json
import os
import subprocess
import sys
import unittest
import urllib.error
from contextlib import ExitStack, redirect_stdout
from unittest.mock import call, patch

import bus_reference as bus
import journey_data as j
import native_journey_data as native


TOKEN = 'test-only-release-token'
PIN = 'lta-v1-' + 'a' * 64


def failure(code, headers=None, body=b''):
    return urllib.error.HTTPError(j.RAIL_LATEST, code, 'error', headers or {}, io.BytesIO(body))


def response(data=b'{}'):
    stream = io.BytesIO(data)
    stream.status, stream.headers = 200, {}
    return stream


class ReleaseLookupTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(j, '_RELEASE_TOKEN', TOKEN))
        self.opener = stack.enter_context(patch('urllib.request.build_opener'))
        self.open = self.opener.return_value.open
        self.sleep = stack.enter_context(patch('time.sleep'))
        self.log = stack.enter_context(redirect_stdout(io.StringIO()))

    def test_only_expected_metadata_requests_are_authenticated(self):
        for url in [j.RAIL_LATEST, bus.API + 'latest', bus.API + 'tags/' + PIN]:
            with self.subTest(url=url):
                self.open.return_value = response()
                j.get(url, 512, ('github.com',))
                request = self.open.call_args.args[0]
                self.assertEqual(request.get_header('Authorization'), 'Bearer ' + TOKEN)
                self.assertNotIn('Authorization', request.headers)  # not forwarded by urllib
                handler = self.opener.call_args.args[0]
                with self.assertRaisesRegex(j.BuildError, 'unexpected redirect'):
                    handler.redirect_request(request, None, 302, '', {}, 'https://github.com/other')

        for url in [j.RAIL_LATEST + '?q=1', j.RAIL_LATEST + '/extra',
                    j.RAIL_LATEST.replace('api.github.com', 'api.github.com.example.org'),
                    j.RAIL_LATEST.replace('SG-Rail-Data', 'another-repo'), bus.API + 'tags/' + PIN + '/x',
                    bus.API + 'tags/not-a-pin', bus.ASSETS + PIN + '/' + bus.ARCHIVE,
                    'https://github.com/' + j.RAIL_REPO + '/releases/download/data-v1/manifest.json',
                    'https://release-assets.githubusercontent.com/file', j.BROKER + '/rail/schedule',
                    j.OSM_URL, j.OTP_URL]:
            with self.subTest(url=url):
                self.open.return_value = response()
                j.get(url, 512)
                self.assertFalse(self.open.call_args.args[0].has_header('Authorization'))

    def test_rail_pin_checks_exact_latest_bytes_before_assets(self):
        metadata = b'{"tag_name":"data-v2026.12.26.1"}'
        assets = {'stage1-stations.json': b'one', 'stage2-exits.geojson': b'two'}
        manifest = json.dumps({'version': '2026.12.26.1', 'asset_sha256':
                               {k: j.sha(v) for k, v in assets.items()}}).encode()
        for pin in ('', '../tag', 'A'*64, '0'*63):
            with self.assertRaisesRegex(j.BuildError, 'invalid Rail'):
                j.rail_release(pin)
        self.open.assert_not_called()
        self.open.side_effect = [response(metadata), response(manifest + b'\n')]
        with self.assertRaisesRegex(j.BuildError, 'differs from pin'):
            j.rail_release(j.sha(manifest))
        self.assertEqual(self.open.call_count, 2)
        for pin in (None, j.sha(manifest)):
            self.open.side_effect = [response(metadata), response(manifest), *map(response, assets.values())]
            self.assertEqual(j.rail_release(pin), ('data-v2026.12.26.1', manifest, assets))

    def test_publication_rechecks_source_pin_latest_and_expiry_after_parity(self):
        manifest = b'{"version":"2026.12.17.1"}'
        pin = j.sha(manifest)
        inputs = {'railRelease': 'data-v2026.12.17.1', 'railManifestSHA256': pin,
                  'railServiceWindow': {'effective_until_exclusive': '2026-12-26'}}
        for wrong in (None, '', 'f'*64):
            with self.assertRaisesRegex(j.BuildError, 'requires the qualified'):
                native.check_publication_rail(inputs, wrong)
        self.open.assert_not_called()
        self.open.side_effect = [response(b'{"tag_name":"data-v2026.12.26.1"}'),
                                 response(b'{"version":"2026.12.26.1"}')]
        with self.assertRaisesRegex(j.BuildError, 'qualify'):
            native.check_publication_rail(inputs, pin)
        with patch.object(j.rail_window, 'today', side_effect=[dt.date(2026,12,25), dt.date(2026,12,26)]):
            self.open.side_effect = [response(b'{"tag_name":"data-v2026.12.17.1"}'), response(manifest)]
            native.check_publication_rail(inputs, pin)
            self.open.side_effect = [response(b'{"tag_name":"data-v2026.12.17.1"}'), response(manifest)]
            with self.assertRaisesRegex(ValueError, 'review the next'):
                native.check_publication_rail(inputs, pin)

    def test_local_build_is_anonymous_without_dedicated_token(self):
        with patch.object(j, '_RELEASE_TOKEN', ''), patch.dict(os.environ, GH_TOKEN=TOKEN, GITHUB_TOKEN=TOKEN):
            self.open.return_value = response()
            j.get(j.RAIL_LATEST, 512)
            self.assertFalse(self.open.call_args.args[0].has_header('Authorization'))

    def test_build_token_not_inherited_by_toolchain(self):
        env = dict(os.environ, JOURNEY_RELEASE_TOKEN=TOKEN)
        subprocess.run([sys.executable, '-B', '-c',
                        "import os, journey_data as j; assert j._RELEASE_TOKEN == 'test-only-release-token'; "
                        "assert 'JOURNEY_RELEASE_TOKEN' not in os.environ"], env=env, check=True)

    def test_retry_after_and_transient_failure_keep_auth_and_hide_details(self):
        self.open.side_effect = [failure(403, {'Retry-After': '4'}), failure(503), response()]
        self.assertEqual(j.get(bus.API + 'tags/' + PIN, 512)[0], b'{}')
        self.assertEqual(self.sleep.call_args_list, [call(4), call(2)])
        for request in self.open.call_args_list:
            self.assertEqual(request.args[0].get_header('Authorization'), 'Bearer ' + TOKEN)
        self.assertIn('GitHub rate limit', self.log.getvalue())
        self.assertNotIn(TOKEN, self.log.getvalue())

    def test_rate_limit_reset_and_secondary_limit(self):
        self.open.side_effect = [failure(403, {'Retry-After': '3', 'X-RateLimit-Remaining': '0',
                                               'X-RateLimit-Reset': '1009'}),
                                 failure(403, body=b'{"message":"You have exceeded a secondary rate limit."}'),
                                 response()]
        with patch('time.time', return_value=1000):
            j.get(j.RAIL_LATEST, 512)
        self.assertEqual(self.sleep.call_args_list, [call(10), call(60)])

    def test_no_retry_for_denials_excess_wait_or_invalid_data(self):
        for error, reason in [(failure(401), 'access denied'), (failure(403, body=TOKEN.encode()), 'access denied'),
                              (failure(404), 'HTTP 404'), (failure(429, {'Retry-After': '600'}), 'exceeds'),
                              (failure(503, {'Retry-After': TOKEN}), 'invalid Retry-After')]:
            with self.subTest(reason=reason):
                self.open.side_effect = error
                with self.assertRaisesRegex(j.BuildError, reason) as raised:
                    j.get(j.RAIL_LATEST, 512)
                self.assertNotIn(TOKEN, str(raised.exception))
                self.open.assert_called_once()
                self.open.reset_mock()
        self.open.side_effect = None
        self.open.return_value = response(b'too long')
        with self.assertRaisesRegex(j.BuildError, 'byte limit'):
            j.get(j.RAIL_LATEST, 2)
        self.sleep.assert_not_called()

    def test_429_without_wait_header_then_success(self):
        self.open.side_effect = [failure(429), response()]
        j.get(bus.API + 'latest', 512)
        self.sleep.assert_called_once_with(60)

    def test_retry_budget_applies_only_to_release_lookups(self):
        self.open.side_effect = TimeoutError(TOKEN)
        with self.assertRaisesRegex(j.BuildError, 'retain previous generation') as raised:
            j.get(j.RAIL_LATEST, 512)
        self.assertEqual(self.open.call_count, 3)
        self.assertEqual(self.sleep.call_args_list, [call(1), call(2)])
        self.assertNotIn(TOKEN, self.log.getvalue() + str(raised.exception))
        self.open.reset_mock()
        self.open.side_effect = failure(502)
        with self.assertRaisesRegex(j.BuildError, 'HTTP 502'):
            j.get(j.BROKER + '/rail/schedule', 512)
        self.open.assert_called_once()
