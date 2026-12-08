import Foundation

/// Immutable lazily indexed data; the compact graph does not materialize a
/// second array of every edge/turn/vertex. Safe reads retain the mapped Data.
struct OTPTable<Element:Sendable>:RandomAccessCollection,Sendable {
    let count:Int;private let element:@Sendable(Int)->Element
    init(_ values:[Element]){count=values.count;element={values[$0]}}
    init(count:Int,element:@escaping @Sendable(Int)->Element){self.count=count;self.element=element}
    var startIndex:Int{0};var endIndex:Int{count}
    subscript(index:Int)->Element{precondition(index>=0 && index<count);return element(index)}
}
struct OTPGrid:Sendable {
    let count:Int;private let find:@Sendable(UInt64)->[UInt32]?
    init(_ cells:[UInt64:[UInt32]]){count=cells.count;find={cells[$0]}}
    init(count:Int,find:@escaping @Sendable(UInt64)->[UInt32]?){self.count=count;self.find=find}
    subscript(key:UInt64)->[UInt32]?{find(key)}
}

struct OTPCompactManifest:Decodable,Sendable {
    struct Asset:Decodable,Sendable {let bytes:Int;let sha256:String;let gzipBytes:Int}
    let schemaVersion:Int;let experimental,publicationCandidate:Bool
    let profile,sourceStreetGraphID,sourceGenerationID,sourceManifestSHA256,nativeGraphID,originalBaseSHA256,originalMetadataSHA256:String
    let assets:[String:Asset]
    static func digest(_ bytes:Data)->String{BuilderSHA256.digest(bytes)}
    static func load(directory:URL)throws->(Self,Data,Data) {
        let manifest=try Data(contentsOf:directory.appendingPathComponent("manifest.json"));guard manifest.count<=128*1024 else{throw OTPExportPedestrianGraph.Failure.malformed}
        let m=try JSONDecoder().decode(Self.self,from:manifest),names=["otp-compact.bin","otp-areas.json"]
        guard m.schemaVersion==1,m.experimental,!m.publicationCandidate,m.profile=="otp-2.9.0-default-walk-compact-v3",Set(m.assets.keys)==Set(names),[m.sourceStreetGraphID,m.sourceGenerationID,m.sourceManifestSHA256,m.nativeGraphID,m.originalBaseSHA256,m.originalMetadataSHA256].allSatisfy({$0.utf8.count==64 && $0.utf8.allSatisfy{(48...57).contains($0)||(97...102).contains($0)}}) else{throw OTPExportPedestrianGraph.Failure.malformed}
        func file(_ n:String,_ limit:Int)throws->Data {
            guard let spec=m.assets[n],(1...limit).contains(spec.bytes) else{throw OTPExportPedestrianGraph.Failure.malformed}
            let url=directory.appendingPathComponent(n),attributes=try FileManager.default.attributesOfItem(atPath:url.path)
            guard (attributes[.size] as? NSNumber)?.intValue==spec.bytes else{throw OTPExportPedestrianGraph.Failure.malformed}
            let bytes=try Data(contentsOf:url,options:.mappedIfSafe);guard bytes.count==spec.bytes,digest(bytes)==spec.sha256 else{throw OTPExportPedestrianGraph.Failure.malformed};return bytes
        }
        let graph=try file(names[0],120*1024*1024),areas=try file(names[1],16*1024*1024)
        let identity=[m.profile,m.sourceStreetGraphID,m.sourceGenerationID,m.sourceManifestSHA256,m.assets[names[0]]!.sha256,m.assets[names[1]]!.sha256].joined(separator:"\n")+"\n"
        guard digest(Data(identity.utf8))==m.nativeGraphID else{throw OTPExportPedestrianGraph.Failure.malformed};return (m,graph,areas)
    }
}

/// Byte-plane layout OCOTPC03. Every dictionary entry preserves its original
/// binary64 bits; reverse geometry references reuse exact E8 coordinates.
struct OTPCompactStorage:Sendable {
    struct Section:Sendable {
        let start,count,width:Int;let shuffled:Bool
        func row(_ raw:UnsafeRawBufferPointer,_ i:Int)->Row{.init(raw:raw,start:start+(shuffled ? i:i*width),stride:shuffled ? count:1)}
    }
    struct Row {
        let raw:UnsafeRawBufferPointer,start,stride:Int
        func b(_ i:Int)->UInt8{raw[start+i*stride]}
        func u16(_ i:Int)->UInt32{UInt32(b(i))|UInt32(b(i+1))<<8}
        func u24(_ i:Int)->UInt32{u16(i)|UInt32(b(i+2))<<16}
        func u32(_ i:Int)->UInt32{u24(i)|UInt32(b(i+3))<<24}
        func u64(_ i:Int)->UInt64{UInt64(u32(i))|UInt64(u32(i+4))<<32}
        func double(_ i:Int)->Double{Double(bitPattern:u64(i))}
        func i16(_ i:Int)->Int{Int(Int16(bitPattern:UInt16(u16(i))))}
    }
    let bytes:Data
    let vertex,offset,edge,street,point,turn,weight,cost,grid,refs:Section
    init(_ bytes:Data)throws {
        guard bytes.count>=40,bytes.count<=120*1024*1024,bytes.prefix(8)==Data("OCOTPC03".utf8) else{throw OTPExportPedestrianGraph.Failure.malformed}
        let c=bytes.withUnsafeBytes{(r:UnsafeRawBufferPointer) in (0..<8).map{Int(UInt32(littleEndian:r.loadUnaligned(fromByteOffset:8+$0*4,as:UInt32.self)))}}
        let bounds=[1_000_000,2_000_000,8_000_000,6_000_000,2_000_000,65536,500_000,12_000_000]
        guard zip(c,bounds).allSatisfy({(1...$0.1).contains($0.0)}) else{throw OTPExportPedestrianGraph.Failure.malformed}
        var start=40
        func make(_ n:Int,_ w:Int,_ s:Bool)->Section{defer{start+=n*w};return .init(start:start,count:n,width:w,shuffled:s)}
        vertex=make(c[0],24,true);offset=make(c[0]+1,4,true);edge=make(c[1],26,true);street=make(c[1],7,false);point=make(c[2],8,true);turn=make(c[3],5,true);weight=make(c[4],8,false);cost=make(c[5],12,false);grid=make(c[6],12,true);refs=make(c[7],3,true)
        guard start==bytes.count else{throw OTPExportPedestrianGraph.Failure.malformed};self.bytes=bytes
        try validate()
    }
    private func validate()throws {
        try bytes.withUnsafeBytes{(raw:UnsafeRawBufferPointer) in
            var lastOffset:UInt32=0
            for i in 0..<vertex.count {
                let v=vertex.row(raw,i),o=offset.row(raw,i).u32(0),next=offset.row(raw,i+1).u32(0)
                guard v.b(0)<=127,v.u16(1)<=10000,v.u16(3)<=10000,v.u24(5)<vertex.count,(1...1.6).contains(v.double(8)),(103...104.6).contains(v.double(16)),o==lastOffset,o<=next,next<=edge.count else{throw OTPExportPedestrianGraph.Failure.malformed};lastOffset=next
                for id in Int(o)..<Int(next){guard edge.row(raw,id).u24(0)==i else{throw OTPExportPedestrianGraph.Failure.malformed}}
            }
            guard lastOffset==edge.count else{throw OTPExportPedestrianGraph.Failure.malformed}
            for i in 0..<weight.count {let w=weight.row(raw,i).double(0);guard w.isFinite,w>=0 else{throw OTPExportPedestrianGraph.Failure.malformed}}
            for i in 0..<cost.count {let r=cost.row(raw,i),w=r.double(4);guard r.u32(0)<=86_400_000,w.isFinite,w>=0 else{throw OTPExportPedestrianGraph.Failure.malformed}}
            for i in 0..<point.count {let p=point.row(raw,i);guard (100_000_000...160_000_000).contains(Int32(bitPattern:p.u32(0))),(0...160_000_000).contains(Int32(bitPattern:p.u32(4))) else{throw OTPExportPedestrianGraph.Failure.malformed}}
            var priorTurn:UInt32=0
            for i in 0..<edge.count {
                let e=edge.row(raw,i),m=street.row(raw,i),f=e.b(21),shape=e.u24(15),shapeCount=e.u16(22),t=e.u24(18),tc=e.u16(24)
                guard e.u24(0)<vertex.count,e.u24(3)<vertex.count,e.u24(12)<weight.count,shape+shapeCount<=point.count,t==priorTurn,t+tc<=turn.count,f<=31,(f&1 == 0 || shapeCount>=2),(f&16 == 0 || (f&1 != 0 && e.u24(9)==0 && tc==0 && ((vertex.row(raw,Int(e.u24(0))).b(0)|vertex.row(raw,Int(e.u24(3))).b(0))&8 != 0))),(-180...180).contains(m.i16(0)),(-180...180).contains(m.i16(2)),m.b(4)<=2,(m.b(4)>0)==(f&1 != 0),(m.u16(5) != 65535)==(f&4 != 0) else{throw OTPExportPedestrianGraph.Failure.malformed}
                if f&1 != 0 {
                    let a=vertex.row(raw,Int(e.u24(0))),b=vertex.row(raw,Int(e.u24(3)))
                    guard (f&16 != 0)==((a.b(0)|b.b(0))&8 != 0) else{throw OTPExportPedestrianGraph.Failure.malformed}
                }
                var previous:UInt32?
                for j in Int(t)..<Int(t+tc) {let row=turn.row(raw,j),target=row.u24(0);guard target<edge.count,row.u16(3)<cost.count,edge.row(raw,Int(target)).u24(0)==e.u24(3),edge.row(raw,Int(target)).b(21)&16 == 0,previous.map({$0<target}) ?? true else{throw OTPExportPedestrianGraph.Failure.malformed};previous=target}
                priorTurn=t+tc
            }
            guard priorTurn==turn.count else{throw OTPExportPedestrianGraph.Failure.malformed}
            var previousKey:UInt64?,last:UInt32=0
            for i in 0..<grid.count {
                let g=grid.row(raw,i),k=g.u64(0),a=g.u32(8),b=i+1<grid.count ? grid.row(raw,i+1).u32(8):UInt32(refs.count)
                guard previousKey.map({$0<k}) ?? true,a==last,a<b,b<=refs.count else{throw OTPExportPedestrianGraph.Failure.malformed};previousKey=k;last=b
                var previous:UInt32?
                for j in Int(a)..<Int(b){let id=refs.row(raw,j).u24(0);guard id<edge.count,edge.row(raw,Int(id)).b(21)&1 != 0,previous.map({$0<id}) ?? true else{throw OTPExportPedestrianGraph.Failure.malformed};previous=id}
            }
            guard last==refs.count else{throw OTPExportPedestrianGraph.Failure.malformed}
        }
    }
    func vertexAt(_ i:Int)->OTPExportLinkingData.Vertex {
        bytes.withUnsafeBytes{raw in let v=vertex.row(raw,i);return .init(flags:UInt32(v.b(0)),degreeIn:Int(v.u16(1)),degreeOut:Int(v.u16(3)),parent:Int(v.u24(5)),coordinate:.init(latitude:v.double(8),longitude:v.double(16)))}
    }
    func streetAt(_ i:Int)->OTPExportLinkingData.Street {
        bytes.withUnsafeBytes{raw in let v=street.row(raw,i),g=v.u16(5),s=v.b(4);return .init(inAngle:v.i16(0),outAngle:v.i16(2),speed:s==0 ? 0:s==1 ? 1.33:1.33/3,group:g==65535 ? nil:Int(g))}
    }
    func offsets()->OTPTable<Int>{.init(count:offset.count){i in bytes.withUnsafeBytes{Int(offset.row($0,i).u32(0))}}}
    func spatialGrid()->OTPGrid {
        .init(count:grid.count){key in bytes.withUnsafeBytes{raw in
            var a=0,b=grid.count;while a<b{let m=(a+b)/2;if grid.row(raw,m).u64(0)<key{a=m+1}else{b=m}}
            guard a<grid.count,grid.row(raw,a).u64(0)==key else{return nil}
            let start=Int(grid.row(raw,a).u32(8)),end=a+1<grid.count ? Int(grid.row(raw,a+1).u32(8)):refs.count
            return (start..<end).map{refs.row(raw,$0).u24(0)}
        }}
    }
}
