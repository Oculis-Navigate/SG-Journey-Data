#!/usr/bin/env python3
"""Lossless compact representation of an OCOTPW03/OCOTPL02 research export.
No graph rebuild, changes to costs/access, publication or Java at use time.
"""
import argparse,collections,gzip,hashlib,json,pathlib,shutil,struct,tempfile,time

MAGIC=b'OCOTPC03';PROFILE='otp-2.9.0-default-walk-compact-v3';CELL=90000
# Byte-plane layout for fields where gzip improves; dictionaries and street
# metadata remain rows. The native reader maps this layout directly (no
# decoded row-order duplicate file or loss of precision).

def require(ok,reason):
    if not ok:raise ValueError(reason)
def sha(b):return hashlib.sha256(b).hexdigest()
def u24(n):
    require(0<=n<1<<24,'24-bit field overflow');return n.to_bytes(3,'little')
def canonical(v):return (json.dumps(v,sort_keys=True,separators=(',',':'),allow_nan=False)+'\n').encode()
def pack(source,manifest_path,output):
    require(not output.exists(),'output exists');start=time.monotonic()
    base=(source/'otp-walk.bin').read_bytes();meta=(source/'otp-link-meta.bin').read_bytes();areas=(source/'otp-areas.json').read_bytes();wire=json.loads(areas)
    require(wire['schemaVersion']==2 and wire['baseSHA256']==sha(base) and wire['metadataSHA256']==sha(meta),'source sidecar mismatch')
    raw_manifest=manifest_path.read_bytes();m=json.loads(raw_manifest);inputs=m['inputs'];require(m['publicationCandidate'] is True and m['generationID']==sha(canonical(inputs)),'source manifest')
    graph_id=sha(b''.join(bytes.fromhex(inputs[k]) for k in ('otpSHA256','osmSHA256','otpBuildConfigSHA256')))
    magic,n,e,g,t=struct.unpack_from('<8s4I',base);require(magic==b'OCOTPW03' and len(base)==24+8*n+44*e+8*g+16*t,'base envelope')
    require(struct.unpack_from('<8sII',meta)==(b'OCOTPL02',n,e) and len(meta)==16+32*n+20*e,'metadata envelope')
    eo=24+8*n;go=eo+44*e;to=go+8*g;mo=16+32*n
    vertices=bytearray();streets=bytearray();edges=bytearray();geometry=bytearray();turns=bytearray();offsets=[0]*(n+1)
    weight_ids={};weight_data=bytearray();shape_ids={};cost_ids={};cost_data=bytearray();grid=collections.defaultdict(list)
    for i,(flags,deg_in,deg_out,parent,lat,lon) in enumerate(struct.iter_unpack('<4I2d',memoryview(meta)[16:mo])):
        require(flags<=127 and parent<n and deg_in<=65535 and deg_out<=65535,'vertex metadata')
        # Exact doubles retained. E8 point values must reconstruct original.
        import math
        require(struct.unpack_from('<ii',base,24+i*8)==(math.floor(lat*1e8+0.5),math.floor((lon-103)*1e8+0.5)),'vertex precision')
        vertices.extend(struct.pack('<BHH',flags,deg_in,deg_out)+u24(parent)+struct.pack('<dd',lat,lon))
    speeds={0.0:0,1.33:1,1.33/3.0:2}
    for a,b,speed,group in struct.iter_unpack('<iidi',memoryview(meta)[mo:]):
        require(speed in speeds and -180<=a<=180 and -180<=b<=180 and -1<=group<len(wire['groups']) and group<65535,'street metadata')
        streets.extend(struct.pack('<hhBH',a,b,speeds[speed],group if group>=0 else 65535))
    for i,(a,b,mm,ms,w,flags,p,c,q,k) in enumerate(struct.iter_unpack('<4Id5I',memoryview(base)[eo:go])):
        require(a<n and b<n and flags&~23==0 and c<=65535 and k<=65535 and p+c<=g and q+k<=t and (not flags&16 or (flags&1 and ms==0 and k==0)),'edge fields');offsets[a+1]+=1
        wb=struct.pack('<d',w);wid=weight_ids.get(wb)
        if wid is None:wid=len(weight_ids);weight_ids[wb]=wid;weight_data.extend(wb)
        shape=base[go+p*8:go+(p+c)*8];rev=b''.join(shape[j:j+8] for j in range(len(shape)-8,-1,-8));canonical_shape=min(shape,rev);reverse=shape!=canonical_shape
        off=shape_ids.get(canonical_shape)
        if off is None:off=len(geometry)//8;shape_ids[canonical_shape]=off;geometry.extend(canonical_shape)
        for v in (a,b,mm,ms,wid,off,q):edges.extend(u24(v))
        edges.extend(struct.pack('<BHH',flags|(8 if reverse else 0),c,k))
        if flags&1:
            pts=list(struct.iter_unpack('<ii',shape));cells=set()
            for (y,x),(z,w) in zip(pts,pts[1:]):
                for yc in range(min(y,z)//CELL,max(y,z)//CELL+1):
                    for xc in range(min(x,w)//CELL,max(x,w)//CELL+1):cells.add((yc<<32)|xc)
            for key in cells:grid[key].append(i)
    for i in range(1,n+1):offsets[i]+=offsets[i-1]
    for target,ms,w in struct.iter_unpack('<IId',memoryview(base)[to:]):
        raw=struct.pack('<Id',ms,w);cid=cost_ids.get(raw)
        if cid is None:cid=len(cost_ids);require(cid<65536,'turn cost dictionary overflow');cost_ids[raw]=cid;cost_data.extend(raw)
        turns.extend(u24(target)+struct.pack('<H',cid))
    grid_rows=bytearray();grid_values=bytearray()
    for key,ids in sorted(grid.items()):
        grid_rows.extend(struct.pack('<QI',key,len(grid_values)//3));require(ids==sorted(set(ids)),'grid edge duplicates')
        for i in ids:grid_values.extend(u24(i))
    sections=(vertices,struct.pack('<'+'I'*(n+1),*offsets),edges,streets,geometry,turns,weight_data,cost_data,grid_rows,grid_values)
    widths=(24,4,26,7,8,5,8,12,12,3);shuffled={0,1,2,4,5,8,9}
    header=struct.pack('<8s8I',MAGIC,n,e,len(geometry)//8,t,len(weight_ids),len(cost_ids),len(grid),len(grid_values)//3)
    output.parent.mkdir(parents=True,exist_ok=True);stage=pathlib.Path(tempfile.mkdtemp(prefix='.compact-otp-',dir=output.parent))
    try:
        with (stage/'otp-compact.bin').open('wb') as f:
            f.write(header)
            for i,section in enumerate(sections):
                if i in shuffled:
                    for column in range(widths[i]):f.write(section[column::widths[i]])
                else:f.write(section)
        (stage/'otp-areas.json').write_bytes(areas)
        assets={}
        for name in ('otp-compact.bin','otp-areas.json'):
            b=(stage/name).read_bytes();assets[name]={'bytes':len(b),'sha256':sha(b),'gzipBytes':len(gzip.compress(b,compresslevel=6,mtime=0))}
        source_manifest=sha(raw_manifest);native_id=sha((PROFILE+'\n'+graph_id+'\n'+m['generationID']+'\n'+source_manifest+'\n'+assets['otp-compact.bin']['sha256']+'\n'+assets['otp-areas.json']['sha256']+'\n').encode())
        manifest={'schemaVersion':1,'experimental':True,'publicationCandidate':False,'profile':PROFILE,'sourceStreetGraphID':graph_id,'sourceGenerationID':m['generationID'],'sourceManifestSHA256':source_manifest,'nativeGraphID':native_id,'originalBaseSHA256':wire['baseSHA256'],'originalMetadataSHA256':wire['metadataSHA256'],'assets':assets,'coverage':{'vertices':n,'edges':e,'originalGeometryPoints':g,'uniqueGeometryPoints':len(geometry)//8,'turns':t,'uniqueEdgeWeights':len(weight_ids),'uniqueTurnCosts':len(cost_ids),'gridCells':len(grid),'gridReferences':len(grid_values)//3,'areaGroups':len(wire['groups'])},'sourceInputs':inputs,'attribution':['© OpenStreetMap contributors (ODbL 1.0)','BBBike Singapore','OpenTripPlanner 2.9.0 (LGPL)','LTA DataMall / SG-Rail-Data source bindings'],'limits':['Experimental fixed ordinary WALK, not universal or step-free parity.','No raw feed or private coordinate storage.']}
        (stage/'manifest.json').write_bytes(canonical(manifest));stage.rename(output)
    finally:
        if stage.exists():shutil.rmtree(stage)
    print(json.dumps({'nativeGraphID':native_id,'assets':assets,'coverage':manifest['coverage'],'seconds':round(time.monotonic()-start,3)},indent=2),flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--export',type=pathlib.Path,required=True);p.add_argument('--source-manifest',type=pathlib.Path,required=True);p.add_argument('--output',type=pathlib.Path,required=True);a=p.parse_args();pack(a.export,a.source_manifest,a.output)
