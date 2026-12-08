import gzip
import json
import pathlib
import struct
import tempfile
import unittest

import journey_data as j
import native_journey_data as n
from experiments import compact_otp_export as packer


def put(path,value):path.write_bytes(j.canonical(value))

class NativeCandidateTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=pathlib.Path(self.tmp.name)
        self.source=self.root/'source';self.source.mkdir()
        self.nodes=[{'id':'bus:10001','kind':'bus','stopCode':'10001','coordinate':[1.3,103.8]}, {'id':'bus:10002','kind':'bus','stopCode':'10002','coordinate':[1.301,103.8]}]
        self.domain=n.outdoor_domain(self.nodes,500)
        payload={'nodes.json':self.nodes,'transfer-costs.json':{'schemaVersion':1,'basis':j.station_timing.BASIS,'edges':[[0,1,120,100,0.0,0.0]]},'bus-running-times.json':{'schemaVersion':1,'routes':[{'route':'X:10:1','calls':[[1,'10001'],[2,'10002']],'days':{'WD':[[60,60,'firstLast']],'SAT':[None],'SUN':[None]}}]}}
        assets={}
        for name,v in payload.items():raw=j.canonical(v);(self.source/name).write_bytes(raw);assets[name]=n.asset(raw)
        inputs={'otpSHA256':j.OTP_SHA,'osmSHA256':'a'*64,'otpBuildConfigSHA256':'b'*64,'walkingRadiusMetres':500,'sampleLimit':0,'historicalRailArchive':False,'stationTimingModel':j.station_timing.MODEL,'nativeWalkingBuilder':{'profile':n.PROFILE,'referenceOracle':'otp-isolated-serial-all-outdoor-v1','readerSHA256':'c'*64,'builderSHA256':'d'*64,'ecjSHA256':n.ECJ_SHA}}
        self.manifest={'schemaVersion':1,'generationID':j.sha(j.canonical(inputs)),'inputs':inputs,'publicationCandidate':True,'assets':assets,'coverage':{'nodes':2,'walkingPairs':2,'walkingEdges':1,'unavailableWalking':{'noPath':1},'busTiming':{'WD/firstLast':1,'SAT/unavailable':1,'SUN/unavailable':1}}}
        put(self.source/'manifest.json',self.manifest)
        self.result={'nativeGraphID':'e'*64,'checkedPairs':2,'costs':[{'from':0,'to':1,'metres':120,'seconds':100,'originSnap':0.0,'destinationSnap':0.0}]}

    def test_costs_require_directed_domain_identity_exact_snaps_and_availability(self):
        q=n.verify_costs(self.source,self.domain,self.result,'e'*64,'c'*64);self.assertEqual(q['acceptedPairs'],1);self.assertEqual(q['bothUnavailable'],1)
        for variant in ({**self.result,'checkedPairs':1},{**self.result,'nativeGraphID':'f'*64},{**self.result,'costs':[]},{**self.result,'costs':self.result['costs']*2},{**self.result,'costs':[{**self.result['costs'][0],'from':1,'to':0}]},{**self.result,'costs':[{**self.result['costs'][0],'originSnap':0.02}]},{**self.result,'costs':[{**self.result['costs'][0],'seconds':101}]}):
            with self.assertRaises(j.BuildError):n.verify_costs(self.source,self.domain,variant,'e'*64,'c'*64)

    def make_compact(self):
        # Tiny graph with 3 exact E8 points, 2 legal directed arcs, one turn.
        # Packer uses the actual OCOTPW03/OCOTPL02 layouts. No real geography
        # or native transfer result is inferred from this fixture.
        export=self.root/'export';export.mkdir();pts=[(130000000,80000000),(130010000,80000000),(130020000,80000000)]
        base=bytearray(struct.pack('<8s4I',b'OCOTPW03',3,2,4,1))
        for p in pts:base.extend(struct.pack('<ii',*p))
        for i in range(2):base.extend(struct.pack('<4Id5I',i,i+1,11119,8361,16.72,1,i*2,2,i,1-i))
        for p in (pts[0],pts[1],pts[1],pts[2]):base.extend(struct.pack('<ii',*p))
        base.extend(struct.pack('<IId',1,0,0.0));(export/'otp-walk.bin').write_bytes(base)
        meta=bytearray(struct.pack('<8s2I',b'OCOTPL02',3,2))
        for i,(a,b) in enumerate(pts):meta.extend(struct.pack('<4I2d',1,int(i>0),int(i<2),i,a/1e8,103+b/1e8))
        for _ in range(2):meta.extend(struct.pack('<iidi',0,0,1.33,-1))
        (export/'otp-link-meta.bin').write_bytes(meta)
        ring=[[1.31,103.81],[1.31,103.82],[1.32,103.82],[1.32,103.81],[1.31,103.81]];poly=[[ring]]
        put(export/'otp-areas.json',{'schemaVersion':2,'baseSHA256':j.sha(base),'metadataSHA256':j.sha(meta),'maxAreaNodes':200,'groups':[{'polygons':poly,'subareas':[{'polygons':poly,'walkAllowed':True,'walkSafety':1}], 'visibility':[],'interior':[1.315,103.815],'pointCount':5}]})
        compact=self.root/'compact';packer.pack(export,self.source/'manifest.json',compact)
        return compact

    def make_candidate(self):
        compact=self.make_compact();c=self.root/'candidate';c.mkdir()
        for name in j.ASSETS:(c/name).write_bytes((self.source/name).read_bytes())
        (c/'source-manifest.json').write_bytes((self.source/'manifest.json').read_bytes());(c/'graph-manifest.json').write_bytes((compact/'manifest.json').read_bytes())
        g=json.loads((compact/'manifest.json').read_bytes());self.result['nativeGraphID']=g['nativeGraphID'];q=n.verify_costs(self.source,self.domain,self.result,g['nativeGraphID'],'c'*64)
        assets={name:n.asset((c/name).read_bytes()) for name in j.ASSETS+('source-manifest.json','graph-manifest.json')}
        for name in n.GRAPH_FILES:
            raw=(compact/name).read_bytes();z=gzip.compress(raw,mtime=0);(c/(name+'.gz')).write_bytes(z);assets[name+'.gz']={**n.asset(z),'encoding':'gzip','uncompressedBytes':len(raw),'uncompressedSHA256':j.sha(raw)}
        m={'schemaVersion':n.SCHEMA,'format':n.FORMAT,'profile':n.PROFILE,'generationID':'','sourceGenerationID':self.manifest['generationID'],'nativeGraphID':g['nativeGraphID'],'assets':assets,'qualification':q,'coverage':self.manifest['coverage'],'publicationCandidate':True}
        self.write(c,m);return c,m

    def write(self,c,m):m['generationID']=j.sha(j.canonical(n.identity(m)));put(c/'manifest.json',m)

    def test_bound_candidate_and_raw_gzip_digest(self):
        c,m=self.make_candidate();self.assertEqual(n.validate_directory(c)[0]['generationID'],m['generationID'])
        self.assertEqual(n.previous_release(c)['sourceGenerationID'],self.manifest['generationID'])
        graph=c/'otp-compact.bin.gz';raw=graph.read_bytes();graph.write_bytes(raw[:-1])
        with self.assertRaises(j.BuildError):n.validate_directory(c)
        graph.write_bytes(raw)
        # A valid gzip and recomputed outer digest cannot substitute other
        # graph bytes, even with a new outer identity.
        altered=gzip.compress(b'wrong graph',mtime=0);graph.write_bytes(altered);m['assets'][graph.name].update(n.asset(altered));self.write(c,m)
        with self.assertRaisesRegex(j.BuildError,'decompressed graph'):n.validate_directory(c)

    def test_retagging_or_false_parity_report_rejected(self):
        c,m=self.make_candidate();m['qualification']['checkedPairs']=1;self.write(c,m)
        with self.assertRaisesRegex(j.BuildError,'parity accounting'):n.validate_directory(c)
        m['qualification']['checkedPairs']=2;self.write(c,m)
        m['nativeGraphID']='f'*64;self.write(c,m)
        with self.assertRaisesRegex(j.BuildError,'compact/source binding'):n.validate_directory(c)

    def test_reader_snapshot_digests(self):
        self.assertEqual(len(n.verify_snapshot()['sources']),4);self.assertTrue(n.is_sha(n.reader_digest()))

if __name__=='__main__':unittest.main()
