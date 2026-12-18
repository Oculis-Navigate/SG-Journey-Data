#!/usr/bin/env python3
"""Build a distinct offline Journey release candidate with an exhaustive Swift gate.
OTP is build-time only. No publication, credentials or passenger data in this tool.
"""
from __future__ import annotations

import argparse
import collections
import gzip
import json
import math
import pathlib
import re
import shutil
import subprocess
import tempfile
import zipfile

import journey_data as j
from experiments import compact_otp_export as packer
from native_walk.sync_reader import verify_snapshot

ROOT=pathlib.Path(__file__).resolve().parent
FORMAT='oculis-native-journey-v1'
SCHEMA=2
PROFILE=packer.PROFILE
ECJ_VERSION='3.44.0'
ECJ_URL=f'https://repo.maven.apache.org/maven2/org/eclipse/jdt/ecj/{ECJ_VERSION}/ecj-{ECJ_VERSION}.jar'
ECJ_SHA='14c46ddc2e511c46c998da728f6a80f13a689c920f3832402f7ad150f6a6188d'
GRAPH_FILES=('otp-compact.bin','otp-areas.json')
GRAPH_LIMITS={'otp-compact.bin':120*1024*1024,'otp-areas.json':16*1024*1024}
ASSETS=j.ASSETS+('source-manifest.json','graph-manifest.json')+tuple(n+'.gz' for n in GRAPH_FILES)
MANIFEST_LIMIT=128*1024


def read_file(path,limit):
    j.require(path.is_file() and not path.is_symlink() and 0<path.stat().st_size<=limit,'missing/oversize '+path.name)
    raw=path.read_bytes();j.require(0<len(raw)<=limit,'file size '+path.name);return raw


def is_sha(s):return isinstance(s,str) and re.fullmatch(r'[0-9a-f]{64}',s) is not None

def asset(raw):return {'bytes':len(raw),'sha256':j.sha(raw)}

def check_asset(path,spec,limit):
    raw=read_file(path,limit);j.require(type(spec['bytes']) is int and spec['bytes']==len(raw) and spec['sha256']==j.sha(raw),'asset digest/size '+path.name);return raw

def identity(m):
    return {'format':FORMAT,'sourceGenerationID':m['sourceGenerationID'],'nativeGraphID':m['nativeGraphID'],'assets':m['assets'],'qualification':m['qualification']}

def manifest_header(path):
    m=json.loads(read_file(path,MANIFEST_LIMIT))
    j.require(m['schemaVersion']==SCHEMA and m['format']==FORMAT and m['profile']==PROFILE and m['publicationCandidate'] is True and set(m['assets'])==set(ASSETS),'native candidate schema')
    j.require(all(is_sha(m[k]) for k in ('generationID','sourceGenerationID','nativeGraphID')) and m['generationID']==j.sha(j.canonical(identity(m))),'native generation identity')
    return m

def source_binding(m,source,graph):
    s=json.loads(source);g=json.loads(graph);inputs=s['inputs']
    j.require(s['schemaVersion']==j.SCHEMA and s['publicationCandidate'] is True and not inputs['sampleLimit'] and inputs['historicalRailArchive'] is False and s['generationID']==m['sourceGenerationID']==j.sha(j.canonical(inputs)), 'source generation')
    j.require(g['schemaVersion']==1 and g['profile']==PROFILE and g['experimental'] is True and g['publicationCandidate'] is False and g['nativeGraphID']==m['nativeGraphID'] and g['sourceGenerationID']==s['generationID'] and g['sourceManifestSHA256']==j.sha(source) and set(g['assets'])==set(GRAPH_FILES) and g['sourceInputs']==inputs,'compact/source binding')
    builder=inputs['nativeWalkingBuilder'];j.require(builder['profile']==PROFILE and builder['referenceOracle']=='otp-isolated-serial-all-outdoor-v1' and is_sha(builder['readerSHA256']) and is_sha(builder['builderSHA256']) and builder['ecjSHA256']==ECJ_SHA,'native builder provenance')
    sid=j.sha(b''.join(bytes.fromhex(inputs[k]) for k in ('otpSHA256','osmSHA256','otpBuildConfigSHA256')))
    j.require(g['sourceStreetGraphID']==sid and inputs['otpSHA256']==j.OTP_SHA,'unsupported source graph')
    values=[PROFILE,sid,s['generationID'],j.sha(source),g['assets'][GRAPH_FILES[0]]['sha256'],g['assets'][GRAPH_FILES[1]]['sha256']]
    j.require(j.sha(('\n'.join(values)+'\n').encode())==g['nativeGraphID'],'native graph identity')
    j.require(m['coverage']==s['coverage'] and m['qualification']['readerSHA256']==builder['readerSHA256'],'native coverage/provenance')
    for name in j.ASSETS:j.require(m['assets'][name]==s['assets'][name],'cost asset/source binding')
    for name in GRAPH_FILES:
        spec=m['assets'][name+'.gz'];raw_spec=g['assets'][name]
        j.require(spec['encoding']=='gzip' and spec['uncompressedBytes']==raw_spec['bytes'] and spec['uncompressedSHA256']==raw_spec['sha256'] and 0<raw_spec['bytes']<=GRAPH_LIMITS[name] and is_sha(raw_spec['sha256']),'graph asset/source binding')
    return s,g

def outdoor_domain(nodes,radius):
    return sorted((a,b) for a,b in j.candidate_pairs(nodes,radius) if nodes[a]['kind']!='platform' and nodes[b]['kind']!='platform')

def expected_costs(path):
    return {(r[0],r[1]):r[2:] for r in json.loads((path/'transfer-costs.json').read_bytes())['edges'] if len(r)==6}

def verify_costs(path,domain,result,graph_id,reader_sha):
    """Exact accepted integer costs and cm snaps; absent rows must agree too."""
    expected=expected_costs(path);allowed=set(domain)
    j.require(result['nativeGraphID']==graph_id and type(result['checkedPairs']) is int and result['checkedPairs']==len(domain)==len(allowed) and expected.keys()<=allowed,'native verifier domain/identity')
    actual={}
    for r in result['costs']:
        a,b=r['from'],r['to'];n,s=r['metres'],r['seconds'];x,y=r['originSnap'],r['destinationSnap']
        j.require(type(a) is int and type(b) is int and (a,b) in allowed and (a,b) not in actual and type(n) is int and type(s) is int and 0<n<=100000 and 0<s<=86400 and all(type(v) in (int,float) and math.isfinite(v) and 0<=v<=30 for v in (x,y)),'invalid native cost')
        actual[a,b]=[n,s,round(x,2),round(y,2)]
    differences=[k for k in sorted(expected.keys()|actual.keys()) if expected.get(k)!=actual.get(k)]
    if differences:
        detail=[{'pair':k,'otp':expected.get(k),'swift':actual.get(k)} for k in differences[:12]]
        raise j.BuildError(f'{len(differences)} Swift/serial OTP transfer differences; retain previous generation: {json.dumps(detail)}')
    return {'method':'all-directed-outdoor-serial-otp-vs-swift-v1','readerSHA256':reader_sha,'checkedPairs':len(domain),'acceptedPairs':len(actual),'bothUnavailable':len(domain)-len(actual),'exactCostAndSnapPairs':len(actual),'availabilityDisagreements':0,'costOrSnapDisagreements':0}

def qualification_matches(path,m,s):
    nodes=json.loads(read_file(path/'nodes.json',32*1024*1024));domain=outdoor_domain(nodes,s['inputs']['walkingRadiusMetres']);costs=expected_costs(path);q=m['qualification']
    j.require(costs.keys()<=set(domain) and q=={'method':'all-directed-outdoor-serial-otp-vs-swift-v1','readerSHA256':s['inputs']['nativeWalkingBuilder']['readerSHA256'],'checkedPairs':len(domain),'acceptedPairs':len(costs),'bothUnavailable':len(domain)-len(costs),'exactCostAndSnapPairs':len(costs),'availabilityDisagreements':0,'costOrSnapDisagreements':0} and len(costs)>0,'native parity accounting')

def unpack_graph(path,work,m,g):
    compact=work/'compact';compact.mkdir()
    shutil.copyfile(path/'graph-manifest.json',compact/'manifest.json')
    for name in GRAPH_FILES:
        spec=m['assets'][name+'.gz'];compressed=path/(name+'.gz');check_asset(compressed,spec,GRAPH_LIMITS[name]+1024*1024)
        with gzip.open(compressed,'rb') as src,(compact/name).open('wb') as dest:
            raw=src.read(spec['uncompressedBytes']+1)
            j.require(len(raw)==spec['uncompressedBytes'] and j.sha(raw)==spec['uncompressedSHA256'],'decompressed graph digest/size '+name);dest.write(raw)
    return compact

def validate_directory(path, *, reader=None, previous=None, replay=False):
    m=manifest_header(path/'manifest.json');j.require({p.name for p in path.iterdir()}==set(ASSETS)|{'manifest.json'},'unexpected native assets')
    source=check_asset(path/'source-manifest.json',m['assets']['source-manifest.json'],MANIFEST_LIMIT);graph=check_asset(path/'graph-manifest.json',m['assets']['graph-manifest.json'],MANIFEST_LIMIT)
    s,g=source_binding(m,source,graph)
    if replay:  # --for-publication must recheck even if a build spanned midnight.
        j.rail_window.check_window(s['inputs'].get('railServiceWindow', {}), j.rail_window.today())
    for name in j.ASSETS:check_asset(path/name,m['assets'][name],32*1024*1024)
    with tempfile.TemporaryDirectory(prefix='sg-native-validate-') as tmp:
        work=pathlib.Path(tmp);costs=work/'costs';costs.mkdir();(costs/'manifest.json').write_bytes(source)
        for name in j.ASSETS:shutil.copyfile(path/name,costs/name)
        j.validate_directory(costs);qualification_matches(costs,m,s)
        report=j.review_directory(costs, previous/'source-manifest.json' if previous else None)
        compact=unpack_graph(path,work,m,g)
        if reader is not None:
            if replay:
                j.require(m['qualification']['readerSHA256']==reader_digest(),'candidate uses a different Swift reader')
                domain=outdoor_domain(json.loads((costs/'nodes.json').read_bytes()),s['inputs']['walkingRadiusMetres'])
                request=work/'pairs.json';request.write_bytes(j.canonical({'radius':s['inputs']['walkingRadiusMetres'],'pairs':domain}));result=work/'native-costs.json'
                subprocess.run([str(reader),str(compact),str(costs/'nodes.json'),str(request),str(result)],check=True,timeout=600)
                j.require(verify_costs(costs,domain,json.loads(read_file(result,32*1024*1024)),m['nativeGraphID'],reader_digest())==m['qualification'],'parity replay differs')
            else:subprocess.run([str(reader),'--validate',str(compact)],check=True,timeout=120)
        else:j.require(not replay,'Swift reader required for parity replay')
    return m,report

def check_publication_rail(inputs, expected_sha):
    """Recheck after parity replay, before creating an immutable native tag."""
    j.require(expected_sha and inputs['railManifestSHA256'] == expected_sha,
              'native publication requires the qualified Rail manifest SHA256')
    tag, _ = j.latest_rail_manifest(expected_sha)
    j.require(inputs['railRelease'] == tag, 'native candidate no longer matches latest Rail')
    j.rail_window.check_window(inputs.get('railServiceWindow', {}), j.rail_window.today())


def previous_release(path):
    if path is None:return None
    m=manifest_header(path/'manifest.json');raw=check_asset(path/'source-manifest.json',m['assets']['source-manifest.json'],MANIFEST_LIMIT);s=json.loads(raw)
    j.require(s['schemaVersion']==j.SCHEMA and s['publicationCandidate'] is True and s['generationID']==m['sourceGenerationID']==j.sha(j.canonical(s['inputs'])) and m['coverage']==s['coverage'],'previous native release provenance')
    return m

def reader_sources():
    verify_snapshot();folder=ROOT/'native_walk'
    return [folder/name for name in ('BuilderSHA256.swift','TransitCoordinate.swift','OTPCompactGraphStorage.swift','OTPExportAreaGeometry.swift','OTPExportPedestrianGraph.swift','VerifyTransfers.swift')]

def reader_digest():
    paths=reader_sources()+[ROOT/'native_walk'/name for name in ('reader-snapshot.json','COpenSSL/shim.h','COpenSSL/module.modulemap')]
    return j.sha(j.canonical({str(p.relative_to(ROOT)):j.sha(p.read_bytes()) for p in paths}))

def compile_reader(work,swiftc):
    path=work/'verify-transfers';subprocess.run([swiftc,'-O','-parse-as-library','-I',str(ROOT/'native_walk/COpenSSL'),*map(str,reader_sources()),'-o',str(path)],check=True,timeout=180)
    subprocess.run([str(path),'--self-test'],check=True,timeout=30);return path

def tool_version(command):
    raw=subprocess.check_output(command,stderr=subprocess.STDOUT,timeout=30).decode('utf-8').strip();j.require(0<len(raw)<=4096,'unexpected toolchain version');return raw

class NativePipeline:
    def __init__(self,args):
        self.args=args;self.previous=previous_release(args.previous_manifest);self.previous_source_generation=self.previous['sourceGenerationID'] if self.previous else None
        self.identity={'profile':PROFILE,'referenceOracle':'otp-isolated-serial-all-outdoor-v1','readerSHA256':reader_digest(),'builderSHA256':j.sha(j.canonical({name:j.sha((ROOT/name).read_bytes()) for name in ('native_journey_data.py','experiments/ExportOtpWalk.java','experiments/compact_otp_export.py')})),'ecjSHA256':ECJ_SHA,'swiftCompiler':tool_version([args.swiftc,'--version']),'javaRuntime':tool_version([args.java,'-version'])}
        j.require(re.search(r'version "25(?:\.|"|\+)',self.identity['javaRuntime']) is not None,'Java 25 runtime required')
    def finalize(self,work,source,output):
        # The Java server is already stopped. Read the same saved graph; no
        # second source acquisition or OSM interpretation can drift the costs.
        reader=compile_reader(work,self.args.swiftc)
        ecj=j.get(ECJ_URL,10*1024*1024)[0];j.require(j.sha(ecj)==ECJ_SHA,'ECJ digest mismatch');(work/'ecj.jar').write_bytes(ecj)
        classes=work/'classes';classes.mkdir()
        subprocess.run([self.args.java,'-jar',str(work/'ecj.jar'),'-25','-proc:none','-cp',str(work/'otp.jar'),'-d',str(classes),str(ROOT/'experiments/ExportOtpWalk.java')],check=True,timeout=120)
        export=work/'export';subprocess.run([self.args.java,'-XX:ActiveProcessorCount=4','-Xmx5G','-cp',str(classes)+':'+str(work/'otp.jar'),'ExportOtpWalk',str(work/'graph/graph.obj'),str(export)],check=True,timeout=180)
        compact=work/'compact';packer.pack(export,source/'manifest.json',compact)
        s=j.validate_directory(source);g=json.loads((compact/'manifest.json').read_bytes());nodes=json.loads((source/'nodes.json').read_bytes());radius=s['inputs']['walkingRadiusMetres'];domain=outdoor_domain(nodes,radius)
        request=work/'verify-pairs.json';request.write_bytes(j.canonical({'radius':radius,'pairs':domain}));result=work/'swift-costs.json'
        subprocess.run([str(reader),str(compact),str(source/'nodes.json'),str(request),str(result)],check=True,timeout=600)
        q=verify_costs(source,domain,json.loads(read_file(result,32*1024*1024)),g['nativeGraphID'],self.identity['readerSHA256'])
        # Publish only the qualified exact transfer values: serial OTP and
        # independently native-derived values agree for every accepted row.
        stage=pathlib.Path(tempfile.mkdtemp(prefix='.native-journey-',dir=output.parent))
        try:
            for name in j.ASSETS:shutil.copyfile(source/name,stage/name)
            shutil.copyfile(source/'manifest.json',stage/'source-manifest.json');shutil.copyfile(compact/'manifest.json',stage/'graph-manifest.json')
            assets={name:asset((stage/name).read_bytes()) for name in j.ASSETS+('source-manifest.json','graph-manifest.json')}
            for name in GRAPH_FILES:
                raw=read_file(compact/name,GRAPH_LIMITS[name]);compressed=gzip.compress(raw,compresslevel=6,mtime=0);dest=name+'.gz';(stage/dest).write_bytes(compressed)
                assets[dest]={**asset(compressed),'encoding':'gzip','uncompressedBytes':len(raw),'uncompressedSHA256':j.sha(raw)}
            m={'schemaVersion':SCHEMA,'format':FORMAT,'profile':PROFILE,'sourceGenerationID':s['generationID'],'nativeGraphID':g['nativeGraphID'],'assets':assets,'qualification':q,'coverage':s['coverage'],'publicationCandidate':True,'createdAt':s['createdAt'],'attribution':s['attribution'],'sourceLinks':s['sourceLinks'],'licenceNotices':{**s['licenceNotices'],'otp-compact.bin.gz':'Contains derived OpenStreetMap geometry and walking graph under ODbL 1.0; OTP 2.9.0 build-time code (LGPL), build method in this repository.','otp-areas.json.gz':'Derived OSM polygon/visibility data; ODbL 1.0.'},'limits':s['limits']+['Fixed ordinary WALK; not verified step-free or physical accessibility.','Independent Swift exact cost/snap comparison of full current public outdoor transfer domain; not mathematical parity for arbitrary coordinates.','Native distribution contract distinct from legacy data releases; ordinary app consumer must support this version.']}
            m['generationID']=j.sha(j.canonical(identity(m)));(stage/'manifest.json').write_bytes(j.canonical(m))
            _,review=validate_directory(stage,reader=reader,previous=self.args.previous_manifest)
            j.require(not output.exists(),'output appeared during build');stage.rename(output)
            print(json.dumps({'nativeCandidate':m['generationID'],'qualification':q,'coverageReview':review,'assetBytes':sum(x['bytes'] for x in assets.values())},indent=2,sort_keys=True),flush=True)
        finally:
            if stage.exists():shutil.rmtree(stage)

def main():
    p=argparse.ArgumentParser(description=__doc__);subs=p.add_subparsers(dest='command',required=True)
    b=subs.add_parser('build');b.add_argument('--output',type=pathlib.Path,required=True);b.add_argument('--previous-manifest',type=pathlib.Path,help='Directory with previous native manifest.json and source-manifest.json');b.add_argument('--java',default='java');b.add_argument('--swiftc',default='swiftc');b.add_argument('--port',type=int,default=19121);b.add_argument('--startup-timeout',type=int,default=600);b.add_argument('--radius',type=int,default=500,choices=(300,500,800,1000));b.set_defaults(sample_pairs=0,rail_archive=None,osm=None,otp_jar=None)
    v=subs.add_parser('validate');v.add_argument('directory',type=pathlib.Path);v.add_argument('--previous-manifest',type=pathlib.Path);v.add_argument('--swiftc',default='swiftc');v.add_argument('--for-publication',action='store_true')
    b.add_argument('--bus-tag',help='Pin an SG-Bus-Data lta-v1-<manifest SHA256> release; default: resolve the latest stable release once')
    b.add_argument('--rail-manifest-sha256',help='Require this exact latest SG-Rail-Data manifest before building')
    c=subs.add_parser('check-reader');c.add_argument('--swiftc',default='swiftc')
    a=p.parse_args()
    try:
        if a.command=='build':
            j.require(1024<=a.port<=65535 and 60<=a.startup_timeout<=900,'invalid build bounds');j.build(a,native=NativePipeline(a))
        else:
            with tempfile.TemporaryDirectory(prefix='sg-native-reader-') as tmp:
                reader=compile_reader(pathlib.Path(tmp),a.swiftc)
                if a.command=='validate':
                    if a.previous_manifest:previous_release(a.previous_manifest)
                    m,report=validate_directory(a.directory,reader=reader,previous=a.previous_manifest,replay=a.for_publication);print(json.dumps({'generationID':m['generationID'],'qualification':m['qualification'],'coverageReview':report},indent=2,sort_keys=True))
    except (j.BuildError,OSError,ValueError,KeyError,TypeError,zipfile.BadZipFile,subprocess.SubprocessError) as e:p.exit(1,f'Native build stopped: {e}\n')
if __name__=='__main__':main()
