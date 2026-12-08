#!/usr/bin/env python3
"""Refresh/check the qualified Swift reader snapshot from the mobile repo.
CI builds this checked-in snapshot without cloning a private app repository.
Only imports and the platform SHA boundary differ from the mobile reader.
"""
import argparse,hashlib,json,pathlib

ROOT=pathlib.Path(__file__).resolve().parent
SOURCES=('OTPCompactGraphStorage.swift','OTPExportAreaGeometry.swift','OTPExportPedestrianGraph.swift')

def digest(b):return hashlib.sha256(b).hexdigest()

def snapshot(app):
    result={};provenance={}
    for name in SOURCES:
        path='Tools/Research/'+name;b=(app/path).read_bytes();s=b.decode('utf-8').replace('import OculisCore\n','').replace('import CryptoKit\n','')
        for argument in ('bytes','data'):
            s=s.replace('SHA256.hash(data:'+argument+').map{String(format:"%02x",$0)}.joined()','BuilderSHA256.digest('+argument+')')
        if 'SHA256.hash(' in s:raise ValueError('unrecognised hashing boundary')
        result[name]=s.encode();provenance[name]={'source':path,'sourceSHA256':digest(b),'snapshotSHA256':digest(result[name])}
    source='Packages/OculisCore/Sources/OculisCore/TransitSpatial.swift';b=(app/source).read_bytes();marker=b'public struct TransitLocationFix:'
    if b.count(marker)!=1:raise ValueError('coordinate source changed')
    result['TransitCoordinate.swift']=b.split(marker,1)[0];provenance['TransitCoordinate.swift']={'source':source,'sourceSHA256':digest(b),'snapshotSHA256':digest(result['TransitCoordinate.swift'])}
    result['reader-snapshot.json']=(json.dumps({'schemaVersion':1,'sources':provenance},sort_keys=True,separators=(',',':'))+'\n').encode()
    return result

def verify_snapshot():
    m=json.loads((ROOT/'reader-snapshot.json').read_bytes());assert m['schemaVersion']==1 and set(m['sources'])==set(SOURCES+('TransitCoordinate.swift',))
    for name,row in m['sources'].items():
        if digest((ROOT/name).read_bytes())!=row['snapshotSHA256']:raise ValueError('reader snapshot drift: '+name)
    return m

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--app',type=pathlib.Path);p.add_argument('--check',action='store_true');a=p.parse_args()
    if not a.app:
        verify_snapshot();print('Checked recorded Swift reader snapshot');raise SystemExit(0)
    for name,b in snapshot(a.app).items():
        path=ROOT/name
        if a.check:
            if not path.is_file() or path.read_bytes()!=b:raise SystemExit('Snapshot differs: '+name)
        else:path.write_bytes(b)
    verify_snapshot();print('Swift reader snapshot verified')
