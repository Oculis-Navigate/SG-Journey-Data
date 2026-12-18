import datetime as dt
import gzip
import io
import json
import pathlib
import tempfile
import time
import types
import unittest
import zipfile
from contextlib import ExitStack, redirect_stdout
from unittest.mock import patch

import bus_reference as br
import journey_data as j


class BusConsumerTests(unittest.TestCase):
    def setUp(self):
        stop = dict(BusStopCode='01012', Description='Stop', RoadName='Road', Latitude=1.3, Longitude=103.8)
        profile = dict(ServiceNo='1', Operator='SBS', Direction=1)
        call = dict(**profile, BusStopCode='01012', StopSequence=1, Distance=0, WD_FirstBus='0800')
        self.rows = dict(stops=[stop], calls=[call], services=[profile])
        self.requests = []
        self.prepare()

    def prepare(self, overrides=None, extra=b''):
        raw = j.canonical(self.rows)
        archive = gzip.compress(raw, mtime=0) + extra
        self.meta = dict(schemaVersion=1, provider='lta', sourceSHA256='b'*64, oldestPageAt=time.time()-500,
                         counts={k: len(v) for k,v in self.rows.items()},
                         busRoutingFingerprint='bus-routing-v1:8f8fa8905820aaab893be0cb43d5c98a45304ab557da2a4790b73dea8dce8261',
                         asset=dict(bytes=len(archive), sha256=j.sha(archive), encoding='gzip',
                                    uncompressedBytes=len(raw), uncompressedSHA256=j.sha(raw)))
        self.meta.update(overrides or {})
        manifest = j.canonical(self.meta)
        self.tag = 'lta-v1-' + j.sha(manifest)
        self.assets = {br.MANIFEST: manifest, br.ARCHIVE: archive}
        self.release = dict(tag_name=self.tag, draft=False, prerelease=False,
                            published_at=dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                            assets=[dict(name=k, size=len(v), digest='sha256:'+j.sha(v),
                                         browser_download_url=br.ASSETS+self.tag+'/'+k) for k,v in self.assets.items()])

    def fetch(self, url, limit, redirects=()):
        self.requests.append(url)
        if url in [br.API+'latest', br.API+'tags/'+self.tag]:
            return j.canonical(self.release), {}
        self.assertEqual(redirects, br.HOSTS)
        self.assertTrue(url.startswith(br.ASSETS+self.tag+'/'))
        return self.assets[url.split('/')[-1]], {}

    def test_three_requests_no_broker_and_exact_pin(self):
        for pin in [None, self.tag]:
            self.requests.clear()
            with patch.object(j, 'get', self.fetch):
                tag, manifest, bus, _, _ = j.bus_release(pin)
            self.assertEqual((tag,manifest,bus), (self.tag,self.meta,self.rows))
            self.assertEqual(len(self.requests), 3)
            self.assertEqual(self.requests[0], br.API+('tags/'+pin if pin else 'latest'))
        with self.assertRaises(ValueError):
            br.load(self.fetch, '../latest')

    def test_display_refresh_skips_graph_but_changed_hours_require_new_graph(self):
        # Stop at the OTP boundary. No Java, LTA endpoint or native graph is needed here.
        with ExitStack() as stack:
            root = pathlib.Path(stack.enter_context(tempfile.TemporaryDirectory()))
            args = types.SimpleNamespace(output=root/'new', sample_pairs=0, rail_archive=None, bus_tag=None,
                                         osm=root/'osm', radius=500, previous_manifest=None, otp_jar=None)
            args.osm.write_bytes(b'osm')
            gtfs = io.BytesIO()
            with zipfile.ZipFile(gtfs, 'w'):
                pass
            class GraphNeeded(Exception):
                pass
            def source(url, *rest):
                if url == j.OTP_URL:
                    raise GraphNeeded
                if url == j.BROKER+'/rail/schedule':
                    return gtfs.getvalue(), {}
                return self.fetch(url, *rest)
            stack.enter_context(patch.object(j, 'get', source))
            stack.enter_context(patch.object(j, 'rail_release', return_value=('data-v1', b'{}', {'stage1-stations.json': b'{}'})))
            stack.enter_context(patch.object(j, 'prepare_rail', return_value=(gtfs.getvalue(), [], '2026-12-12', {})))
            stack.enter_context(patch.object(j.station_timing, 'facts', return_value=({}, {})))
            stack.enter_context(patch.object(j, 'fingerprint_archive', return_value='network'))
            stack.enter_context(redirect_stdout(io.StringIO()))
            generations = []
            def canonical(value):
                raw = br_canonical(value)
                if isinstance(value, dict) and 'nativeWalkingBuilder' in value:
                    generations.append(j.sha(raw))
                return raw
            br_canonical = j.canonical
            stack.enter_context(patch.object(j, 'canonical', canonical))
            native = types.SimpleNamespace(identity={'reader': 1}, previous_source_generation=None)
            with self.assertRaises(GraphNeeded):
                j.build(args, native=native)
            native.previous_source_generation = generations[-1]
            self.rows['stops'][0]['Description'] = 'Renamed'
            self.prepare({'sourceSHA256': 'd'*64})
            j.build(args, native=native)
            self.assertEqual(generations[-1], native.previous_source_generation)
            self.rows['calls'][0]['WD_FirstBus'] = '0900'
            self.prepare({'busRoutingFingerprint': j.bus_routing_fingerprint(self.rows)})
            with self.assertRaises(GraphNeeded):
                j.build(args, native=native)
            self.assertNotEqual(generations[-1], native.previous_source_generation)
            self.assertFalse(args.output.exists())

    def test_no_untrusted_or_wrong_provider_downloads(self):
        for changes in [dict(tag_name='nus-v1-'+'a'*64), dict(prerelease=True), dict(draft=True),
                        dict(published_at='2099-01-01T00:00:00Z'), dict(assets=[])]:
            self.prepare()
            self.release.update(changes)
            with self.assertRaises(ValueError):
                br.load(self.fetch)
        self.prepare()
        self.release['assets'][0]['browser_download_url'] = 'https://other.invalid/file'
        with self.assertRaises(ValueError):
            br.load(self.fetch)
        self.assertTrue(all(url == br.API+'latest' for url in self.requests))

    def test_verify_age_digests_and_single_bounded_gzip(self):
        for change in [dict(oldestPageAt=time.time()-15*86400), dict(oldestPageAt=time.time()+30), dict(provider='nus'),
                       dict(counts={}), dict(asset=dict(self.meta['asset'], uncompressedBytes=1)),
                       dict(asset=dict(self.meta['asset'], uncompressedSHA256='a'*64))]:
            self.prepare(change)
            with self.assertRaises(ValueError):
                br.load(self.fetch)
        for key in [br.MANIFEST, br.ARCHIVE]:
            self.prepare()
            self.assets[key] = self.assets[key][:-1] + b'!'
            with self.assertRaises(ValueError):
                br.load(self.fetch)
        self.prepare(extra=gzip.compress(b'other'))
        with self.assertRaises(ValueError):
            br.load(self.fetch)

    def test_routing_fingerprint_recomputed_independently(self):
        first = self.tag
        self.rows['stops'][0]['Description'] = 'New name'
        self.prepare()
        with patch.object(j, 'get', self.fetch):
            renamed, _, _, _, _ = j.bus_release()
            self.assertNotEqual(first, renamed)
            self.rows['calls'][0]['WD_FirstBus'] = '0900'
            self.prepare()
            with self.assertRaisesRegex(j.BuildError, 'routing fingerprint'):
                j.bus_release()
