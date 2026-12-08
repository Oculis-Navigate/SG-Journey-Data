import Foundation

/// Research consumer only for the exact pinned OTP 2.9.0 ordinary WALK
/// traversal export. Fixed graph + costs, edge-state Dijkstra, endpoint
/// splits. No runtime OTP, source OSM interpretation, guidance or publication.
struct OTPExportPedestrianGraph:Sendable {
    struct Result:Sendable,Equatable {
        let metres,seconds,weight,originSnapMetres,destinationSnapMetres:Double
        let geometry:[TransitCoordinate]
        let edges:Int
        var dynamicAreaEdges:Int=0
        var areaQuery:Bool=false
    }
    enum Failure:Error {case malformed,limit}
    private struct Point:Sendable {
        let lat,lon:Int32
        var coordinate:TransitCoordinate {.init(latitude:Double(lat)*1e-8,longitude:103+Double(lon)*1e-8)}
    }
    private struct Edge:Sendable {
        let from,to,mm,ms:UInt32;let weight:Double;let flags,shape,count,turn,turnCount:UInt32
        var street:Bool{flags&1 != 0};var noThru:Bool{flags&2 != 0};var area:Bool{flags&4 != 0};var reverseShape:Bool{flags&8 != 0};var linkOnly:Bool{flags&16 != 0}
    }
    private struct Turn:Sendable {let target,ms:UInt32;let weight:Double}
    private struct Snap:Sendable {
        let edge:Int,segment:Int;let fraction,offset,along,length:Double;let point:TransitCoordinate;let vertex:Int?
    }
    private struct Initial {let state:Int;let snap:Snap;let partial:Bool}
    private struct Final {let previous:Int?;let snap:Snap;let partial:Bool;let directStart:Snap?;let cost:Double}
    private struct Heap {
        struct Entry {let state:Int;let cost,priority:Double}
        var values:[Entry]=[]
        mutating func push(_ v:Entry) {
            values.append(v);var i=values.count-1
            while i>0 {let p=(i-1)/2;guard values[p].priority>v.priority else{break};values[i]=values[p];i=p};values[i]=v
        }
        mutating func pop()->Entry? {
            guard let first=values.first else{return nil};let last=values.removeLast();guard !values.isEmpty else{return first};var i=0
            while i*2+1<values.count {var c=i*2+1;if c+1<values.count,values[c+1].priority<values[c].priority{c+=1};guard values[c].priority<last.priority else{break};values[i]=values[c];i=c};values[i]=last;return first
        }
    }
    /// A bounded, graph-bound request session. Only immutable link candidates
    /// and fixed-profile directed outdoor geometry are shared; each target
    /// still gets its own OTP-style search/temporary overlay. No private pin
    /// or cache survives this session. The lock protects cache/pool ownership,
    /// not the search; a checked-out workspace is never used by two tasks.
    final class Session: @unchecked Sendable {
        struct Statistics:Sendable,Equatable {
            var requests=0,searches=0,pathHits=0,snapRequests=0,snapHits=0,workspacesCreated=0,workspacesReused=0,sharedSearches=0,sharedSolved=0
        }
        private struct Pair:Hashable {let from,to:TransitCoordinate}
        private enum Cached {case path(Result),absent
            var result:Result? {if case .path(let r)=self{return r};return nil}
        }
        private let graph:OTPExportPedestrianGraph,lock=NSLock(),cachePaths:Bool,snapLimit:Int
        private var snaps:[TransitCoordinate:[Snap]]=[:],snapRows=0,paths:[Pair:Cached]=[:],pathPoints=0,available:[SearchWorkspace]=[],stats=Statistics()
        fileprivate init(graph:OTPExportPedestrianGraph,cachePaths:Bool,snapLimit:Int) {
            self.graph=graph;self.cachePaths=cachePaths;self.snapLimit=max(0,min(8192,snapLimit))
        }
        var statistics:Statistics {lock.withLock{stats}}
        private func candidates(_ p:TransitCoordinate)->[Snap] {
            let cached=lock.withLock{()->[Snap]? in stats.snapRequests+=1;if let s=snaps[p]{stats.snapHits+=1;return s};return nil}
            if let cached{return cached}
            let found=graph.linkCandidates(p)
            lock.withLock {
                guard snaps[p]==nil,snaps.count<snapLimit,snapRows+found.count<=32768 else{return}
                snaps[p]=found;snapRows+=found.count
            }
            return found
        }
        func route(from origin:TransitCoordinate,to destination:TransitCoordinate)throws->Result? {
            try Task.checkCancellation()
            guard origin != destination else{return nil}
            let pair=Pair(from:origin,to:destination)
            let cached=lock.withLock{()->Cached? in stats.requests+=1;if let r=paths[pair]{stats.pathHits+=1;return r};return nil}
            if let cached{return cached.result}
            guard let linking=graph.linking else{throw Failure.malformed}
            let starts=candidates(origin),ends=candidates(destination)
            try Task.checkCancellation()
            let workspace=lock.withLock {()->SearchWorkspace in
                stats.searches+=1
                if let buffer=available.popLast(){stats.workspacesReused+=1;return buffer}
                stats.workspacesCreated+=1;return SearchWorkspace(vertices:graph.vertexCount)
            }
            defer {workspace.reset();lock.withLock{if available.count<4{available.append(workspace)}}}
            let result=try graph.linkedRoute(from:origin,to:destination,starts:starts,ends:ends,linking:linking,maximumSnap:30,workspace:workspace)
            try Task.checkCancellation()
            if cachePaths {lock.withLock {
                let size=result?.geometry.count ?? 0
                guard paths[pair]==nil,paths.count<1024,pathPoints+size<=50000 else{return}
                paths[pair]=result.map(Cached.path) ?? .absent;pathPoints+=size
            }}
            return result
        }
        /// Optional research shared frontier. Only sink-only target overlays
        /// are eligible: no area visibility, no changes to inferred static
        /// free-flow degrees. Unsettled/unsupported targets get the exact
        /// independent A* search. This is not a global parity guarantee.
        func experimentalSharedRoutes(from origin:TransitCoordinate,to destinations:[TransitCoordinate])throws->[Result?] {
            try Task.checkCancellation()
            guard destinations.count<=256,let linking=graph.linking else{throw Failure.limit}
            let starts=candidates(origin)
            if starts.isEmpty || starts.contains(where:{linking.streets[$0.edge].group != nil}){return try routes(from:origin,to:destinations)}
            func isolated(_ pins:[Snap])->Bool {
                !pins.isEmpty && pins.allSatisfy{p in
                    guard linking.streets[p.edge].group==nil else{return false}
                    let v=linking.vertices[p.vertex ?? Int(graph.edges[p.edge].from)]
                    return v.splitter || !v.intersection || v.hasLight || v.degreeIn>=2 || v.degreeOut>=2
                }
            }
            var eligible:[Int]=[],ends:[[Snap]]=[],result=Array<Result?>(repeating:nil,count:destinations.count)
            for (i,d) in destinations.enumerated() where d != origin {
                let pins=candidates(d);if isolated(pins){eligible.append(i);ends.append(pins)}
            }
            var settled=Set<Int>()
            if eligible.count>=2 {
                let w=lock.withLock{()->SearchWorkspace in
                    stats.sharedSearches+=1
                    if let buffer=available.popLast(){stats.workspacesReused+=1;return buffer}
                    stats.workspacesCreated+=1;return SearchWorkspace(vertices:graph.vertexCount)
                }
                defer{w.reset();lock.withLock{if available.count<4{available.append(w)}}}
                let values=try graph.linkedRoutes(from:origin,destinations:eligible.map{destinations[$0]},starts:starts,allEnds:ends,linking:linking,maximumSnap:30,workspace:w,shared:true)
                for (i,v) in zip(eligible,values) where v != nil {result[i]=v;settled.insert(i)}
                lock.withLock{stats.sharedSolved+=settled.count}
            }
            // Do not cache paths from a shared trial as independent A* results.
            // Finalist retiming must still see the selected exact provider path.
            for i in destinations.indices where !settled.contains(i){result[i]=try route(from:origin,to:destinations[i])}
            try Task.checkCancellation();return result
        }
        // Return in input order; retain target-specific dominance/heuristic.
        func routes(from origin:TransitCoordinate,to destinations:[TransitCoordinate])throws->[Result?] {
            try destinations.map{try route(from:origin,to:$0)}
        }
        func routes(from origins:[TransitCoordinate],to destination:TransitCoordinate)throws->[Result?] {
            try origins.map{try route(from:$0,to:destination)}
        }
    }
    func session(cachePaths:Bool=true,snapLimit:Int=512)->Session {.init(graph:self,cachePaths:cachePaths,snapLimit:snapLimit)}
    private let nodes:OTPTable<Point>,edges:OTPTable<Edge>,points:OTPTable<Point>,turns:OTPTable<Turn>,offsets:OTPTable<Int>
    private let grid:OTPGrid
    let compactManifest:OTPCompactManifest?
    private let linking:OTPExportLinkingData?
    private static let cell:Int32=90_000 // ~100m
    var vertexCount:Int{nodes.count};var edgeCount:Int{edges.count};var turnCount:Int{turns.count};var cellCount:Int{grid.count}
    private static func key(_ y:Int32,_ x:Int32)->UInt64{UInt64(UInt32(bitPattern:y))<<32 | UInt64(UInt32(bitPattern:x))}
    init(data:Data,linkingDirectory:URL?=nil)throws {
        guard data.count>=24,data.count<=160*1024*1024,[Data("OCOTPW02".utf8),Data("OCOTPW03".utf8)].contains(data.prefix(8)) else{throw Failure.malformed}
        let linkOnlyFormat=data.prefix(8)==Data("OCOTPW03".utf8)
        var ns:[Point]=[],es:[Edge]=[],ps:[Point]=[],ts:[Turn]=[],os:[Int]=[]
        try data.withUnsafeBytes{(raw:UnsafeRawBufferPointer) in
            func u(_ p:Int)->UInt32{UInt32(littleEndian:raw.loadUnaligned(fromByteOffset:p,as:UInt32.self))}
            func d(_ p:Int)->Double{Double(bitPattern:UInt64(littleEndian:raw.loadUnaligned(fromByteOffset:p,as:UInt64.self)))}
            let n=Int(u(8)),e=Int(u(12)),g=Int(u(16)),t=Int(u(20))
            guard (1...1_000_000).contains(n),(1...2_000_000).contains(e),(1...8_000_000).contains(g),(1...6_000_000).contains(t),data.count==24+n*8+e*44+g*8+t*16 else{throw Failure.malformed}
            var p=24;ns.reserveCapacity(n);es.reserveCapacity(e);ps.reserveCapacity(g);ts.reserveCapacity(t);os=Array(repeating:0,count:n+1)
            func point()throws->Point {let y=Int32(bitPattern:u(p)),x=Int32(bitPattern:u(p+4));p+=8;guard (100_000_000...160_000_000).contains(y),(0...160_000_000).contains(x) else{throw Failure.malformed};return .init(lat:y,lon:x)}
            for _ in 0..<n{ns.append(try point())}
            var lastFrom:UInt32=0,lastShape:UInt32=0,lastTurn:UInt32=0
            for _ in 0..<e {
                let v=Edge(from:u(p),to:u(p+4),mm:u(p+8),ms:u(p+12),weight:d(p+16),flags:u(p+24),shape:u(p+28),count:u(p+32),turn:u(p+36),turnCount:u(p+40));p+=44
                guard v.from<n,v.to<n,v.from>=lastFrom,v.mm<=100_000_000,v.ms<=86_400_000,v.weight.isFinite,v.weight>=0,v.flags & ~(linkOnlyFormat ? 23:7)==0,(!v.linkOnly || (v.street && v.ms==0 && v.turnCount==0 && linkingDirectory != nil)),v.shape==lastShape,v.turn==lastTurn,v.count<=g-Int(v.shape),v.turnCount<=t-Int(v.turn),!v.street || v.count>=2 else{throw Failure.malformed}
                es.append(v);os[Int(v.from)+1]+=1;lastFrom=v.from;lastShape=v.shape+v.count;lastTurn=v.turn+v.turnCount
            }
            guard lastShape==g,lastTurn==t else{throw Failure.malformed};for i in 1...n{os[i]+=os[i-1]}
            for _ in 0..<g{ps.append(try point())}
            for _ in 0..<t{let v=Turn(target:u(p),ms:u(p+4),weight:d(p+8));p+=16;guard v.target<e,v.ms<=86_400_000,v.weight.isFinite,v.weight>=0 else{throw Failure.malformed};ts.append(v)}
            for a in es {var previous:UInt32?;for k in Int(a.turn)..<Int(a.turn+a.turnCount){let b=ts[k];guard es[Int(b.target)].from==a.to,!es[Int(b.target)].linkOnly,previous.map({$0<b.target}) ?? true else{throw Failure.malformed};previous=b.target}}
        }
        var cells:[UInt64:[UInt32]]=[:],references=0
        for (i,e) in es.enumerated() where e.street {
            var keys=Set<UInt64>()
            for j in Int(e.shape)..<Int(e.shape+e.count-1) {
                let a=ps[j],b=ps[j+1],y1=min(a.lat,b.lat)/Self.cell,y2=max(a.lat,b.lat)/Self.cell,x1=min(a.lon,b.lon)/Self.cell,x2=max(a.lon,b.lon)/Self.cell
                for y in y1...y2{for x in x1...x2{keys.insert(Self.key(y,x))}}
            }
            references+=keys.count;guard references<=12_000_000 else{throw Failure.limit};for key in keys{cells[key,default:[]].append(UInt32(i))}
        }
        nodes=OTPTable(ns);edges=OTPTable(es);points=OTPTable(ps);turns=OTPTable(ts);offsets=OTPTable(os);grid=OTPGrid(cells);compactManifest=nil
        linking=try linkingDirectory.map{try OTPExportLinkingData.load(directory:$0,base:data,vertexCount:ns.count,edgeCount:es.count)}
        if let linking {
            guard es.indices.allSatisfy({i in let m=linking.streets[i];let e=es[i];return (m.speed>0)==e.street && (m.group != nil)==e.area && (!linkOnlyFormat || !e.street || (e.linkOnly==(linking.vertices[Int(e.from)].blocked || linking.vertices[Int(e.to)].blocked)))}),ns.indices.allSatisfy({ns[$0].coordinate.distance(to:linking.vertices[$0].coordinate)<=0.002}) else{throw Failure.malformed}
        }
    }
    init(compactDirectory:URL)throws {
        let (manifest,bytes,areas)=try OTPCompactManifest.load(directory:compactDirectory),storage=try OTPCompactStorage(bytes)
        compactManifest=manifest;linking=try OTPExportLinkingData.loadCompact(storage,areas:areas,manifest:manifest)
        nodes=OTPTable(count:storage.vertex.count){i in let c=storage.vertexAt(i).coordinate;return .init(lat:Int32((c.latitude*1e8).rounded()),lon:Int32(((c.longitude-103)*1e8).rounded()))}
        points=OTPTable(count:storage.point.count){i in storage.bytes.withUnsafeBytes{raw in let p=storage.point.row(raw,i);return .init(lat:Int32(bitPattern:p.u32(0)),lon:Int32(bitPattern:p.u32(4)))}}
        edges=OTPTable(count:storage.edge.count){i in storage.bytes.withUnsafeBytes{raw in let e=storage.edge.row(raw,i),w=storage.weight.row(raw,Int(e.u24(12)));return .init(from:e.u24(0),to:e.u24(3),mm:e.u24(6),ms:e.u24(9),weight:w.double(0),flags:UInt32(e.b(21)),shape:e.u24(15),count:e.u16(22),turn:e.u24(18),turnCount:e.u16(24))}}
        turns=OTPTable(count:storage.turn.count){i in storage.bytes.withUnsafeBytes{raw in let t=storage.turn.row(raw,i),c=storage.cost.row(raw,Int(t.u16(3)));return .init(target:t.u24(0),ms:c.u32(0),weight:c.double(4))}}
        offsets=storage.offsets();grid=storage.spatialGrid()
    }
    private func shapePoint(_ edge:Edge,_ index:Int)->Point {points[Int(edge.shape)+(edge.reverseShape ? Int(edge.count)-1-index:index)]}
    /// OTP street geometry keeps exact binary64 endpoint coordinates and
    /// integer E6 intermediate coordinates. E8 storage preserves both using
    /// the exact vertex sidecar, rather than rounding endpoints again.
    private func shapeCoordinate(_ edge:Edge,_ index:Int)->TransitCoordinate {
        if let linking,edge.street {
            if index==0{return linking.vertices[Int(edge.from)].coordinate}
            if index==Int(edge.count)-1{return linking.vertices[Int(edge.to)].coordinate}
        }
        let p=shapePoint(edge,index)
        guard linking != nil,edge.street else{return p.coordinate}
        if p.lat%100==0,p.lon%100==0{return .init(latitude:Double(p.lat/100)/1e6,longitude:Double(103_000_000+p.lon/100)/1e6)}
        return p.coordinate
    }
    /// OTP links all nearest eligible directed edges within 1mm, including
    /// link-only blocked parents. Full traversal is separately forbidden.
    private func snaps(_ origin:TransitCoordinate,maximum:Double)->[Snap] {
        guard (1.1...1.5).contains(origin.latitude),(103.5...104.2).contains(origin.longitude),maximum.isFinite,(0...1000).contains(maximum) else{return []}
        let y=Int32((origin.latitude*1e8).rounded()),x=Int32(((origin.longitude-103)*1e8).rounded()),r=Int32(ceil(maximum/110000*1e8))+2
        var candidates=Set<UInt32>()
        for a in (y-r)/Self.cell...(y+r)/Self.cell {for b in (x-r)/Self.cell...(x+r)/Self.cell{candidates.formUnion(grid[Self.key(a,b)] ?? [])}}
        let latScale=6371010*Double.pi/180,xscale=cos(origin.latitude*Double.pi/180),epsilon=linking == nil ? 0.0015:0.001
        let px=origin.longitude*xscale
        var best=Double.infinity,accepted:[Snap]=[]
        for raw in candidates {
            let id=Int(raw),e=edges[id],n=Int(e.count)
            var closest=Double.infinity,segment=0,fraction=0.0,projected=origin
            var a=shapeCoordinate(e,0)
            for j in 0..<n-1 {
                let b=shapeCoordinate(e,j+1)
                let ax=a.longitude*xscale,ay=a.latitude,bx=b.longitude*xscale,by=b.latitude,dx=bx-ax,dy=by-ay
                let q=dx*dx+dy*dy,t=q>0 ? min(1,max(0,((px-ax)*dx+(origin.latitude-ay)*dy)/q)):0
                let d=hypot(ax+dx*t-px,ay+dy*t-origin.latitude)*latScale
                if d<closest {
                    closest=d;segment=j;fraction=t
                    projected=t==0 ? a:t==1 ? b:TransitCoordinate(latitude:a.latitude+(b.latitude-a.latitude)*t,longitude:a.longitude+(b.longitude-a.longitude)*t)
                }
                a=b
            }
            guard closest<=maximum,closest<=best+epsilon else{continue}
            if closest<best{best=closest;accepted.removeAll{$0.offset>best+epsilon}}
            // Only retained nearest candidates need spherical segment lengths.
            // Preserve the exact former summation order for every split.
            var cumulative=0.0,closestAlong=0.0
            a=shapeCoordinate(e,0)
            for j in 0..<n-1 {
                let b=shapeCoordinate(e,j+1),length=Self.spherical(a,b)
                if j==segment{closestAlong=cumulative+length*fraction};cumulative+=length;a=b
            }
            // JTS normalizes an exact segment-end projection to the next
            // segment start (except the last vertex).
            if fraction==1,segment<n-2{segment+=1;fraction=0}
            var vertex:Int?,along=closestAlong
            if segment==0,(fraction<1e-8 || fraction*cumulative<0.1){vertex=Int(e.from);projected=shapeCoordinate(e,0);along=0}
            else if segment==n-2,(fraction>1-1e-8 || (1-fraction)*cumulative<0.1){vertex=Int(e.to);projected=shapeCoordinate(e,n-1);along=cumulative}
            accepted.append(.init(edge:id,segment:segment,fraction:fraction,offset:closest,along:along,length:cumulative,point:projected,vertex:vertex))
        }
        return accepted.sorted{$0.edge<$1.edge}
    }
    private static func spherical(_ a:TransitCoordinate,_ b:TransitCoordinate)->Double {
        let r=Double.pi/180,x=a.latitude*r,y=b.latitude*r,d=b.longitude*r-a.longitude*r
        let u=cos(y)*sin(d),v=cos(x)*sin(y)-sin(x)*cos(y)*cos(d)
        return 6371010*atan2(sqrt(u*u+v*v),sin(x)*sin(y)+cos(x)*cos(y)*cos(d))
    }
    private func ratio(_ s:Snap,fromStart:Bool)->Double {guard s.length>0 else{return 0};return min(1,max(0,fromStart ? s.along/s.length:1-s.along/s.length))}
    private func transition(_ previous:Int,_ next:Int)->Turn? {
        let a=edges[previous];var i=Int(a.turn),j=i+Int(a.turnCount)
        while i<j{let m=(i+j)/2;if turns[m].target<next{i=m+1}else{j=m}}
        return i<Int(a.turn+a.turnCount)&&turns[i].target==next ? turns[i]:nil
    }
    private func entered(_ state:Int,next:Int)->Int? {
        let a=edges[state/2],b=edges[next],was=state&1 != 0
        if was,b.street,!b.noThru{return nil}
        return next*2+((was || (a.street && !a.noThru && b.street && b.noThru)) ? 1:0)
    }
    private func linkCandidates(_ p:TransitCoordinate)->[Snap] {let first=snaps(p,maximum:100);return first.isEmpty ? snaps(p,maximum:1000):first}
    func route(from origin:TransitCoordinate,to destination:TransitCoordinate,maximumSnap:Double=30,otpStyle:Bool=false)throws->Result? {
        if let linking,origin != destination {
            let a=linkCandidates(origin),b=linkCandidates(destination)
            return try linkedRoute(from:origin,to:destination,starts:a,ends:b,linking:linking,maximumSnap:maximumSnap,workspace:SearchWorkspace(vertices:vertexCount))
        }
        let starts=snaps(origin,maximum:maximumSnap),ends=snaps(destination,maximum:maximumSnap)
        guard origin != destination,!starts.isEmpty,!ends.isEmpty else{return nil}
        // A coincident linked location is not a positive directed walking
        // path. Do not manufacture a loop just to return a walk.
        if starts.contains(where:{a in ends.contains{b in a.vertex != nil && a.vertex==b.vertex || a.edge==b.edge && abs(a.along-b.along)<0.00001}}){return nil}
        var endVertices:[Int:Snap]=[:],endEdges:[Int:Snap]=[:]
        for s in ends {if let v=s.vertex{endVertices[v]=s}else{endEdges[s.edge]=s}}
        var best:Final?
        for a in starts where a.vertex==nil {
            if let b=endEdges[a.edge],b.along>a.along,a.length>0 {
                let cost=Double(edges[a.edge].weight)*(b.along-a.along)/a.length
                if best.map({cost<$0.cost}) ?? true{best = .init(previous:nil,snap:b,partial:true,directStart:a,cost:cost)}
            }
        }
        var weights=Array(repeating:Double.infinity,count:edges.count*2),previous=Array(repeating:Int32(-1),count:edges.count*2),heap=Heap(),initials:[Int:Initial]=[:]
        var vertexWeights=otpStyle ? Array(repeating:Double.infinity,count:nodes.count*2):[]
        let heuristicTarget=ends.count==1 ? ends[0].point:destination
        func priority(_ state:Int,_ cost:Double)->Double {
            guard otpStyle else{return cost};let p=nodes[Int(edges[state/2].to)].coordinate,rad=Double.pi/180
            return cost+6371010*hypot((p.latitude-heuristicTarget.latitude)*rad,(p.longitude-heuristicTarget.longitude)*rad*cos((p.latitude+heuristicTarget.latitude)*rad/2))/1.33
        }
        func vertexState(_ state:Int)->Int {Int(edges[state/2].to)*2+(state&1)}
        func improve(_ state:Int,_ weight:Double)->Bool {
            guard weight<weights[state] else{return false}
            if otpStyle {let v=vertexState(state);guard weight<vertexWeights[v] else{return false};vertexWeights[v]=weight}
            weights[state]=weight;return true
        }
        func seed(_ id:Int,_ s:Snap,_ partial:Bool,_ cost:Double) {
            let state=id*2;guard improve(state,cost) else{return};initials[state] = .init(state:state,snap:s,partial:partial);heap.push(.init(state:state,cost:cost,priority:priority(state,cost)))
        }
        for s in starts {
            if let v=s.vertex {
                for id in offsets[v]..<offsets[v+1]{seed(id,s,false,Double(edges[id].weight))}
                for k in offsets[v]..<offsets[v+1] {if let b=endEdges[k]{let cost=Double(edges[k].weight)*ratio(b,fromStart:true);if best.map({cost<$0.cost}) ?? true{best = .init(previous:nil,snap:b,partial:true,directStart:s,cost:cost)}}}
            }else{seed(s.edge,s,true,Double(edges[s.edge].weight)*ratio(s,fromStart:false))}
        }
        var visits=0
        while let entry=heap.pop() {
            let state=entry.state,id=state/2,a=edges[id],cost=entry.cost
            guard cost==weights[state],!otpStyle || cost==vertexWeights[vertexState(state)] else{continue};if entry.priority >= (best?.cost ?? .infinity){break}
            visits+=1;if visits%16384==0{try Task.checkCancellation()};guard visits<=edges.count*2 else{throw Failure.limit}
            if let s=endVertices[Int(a.to)] {best = .init(previous:state,snap:s,partial:false,directStart:nil,cost:cost);break}
            for i in Int(a.turn)..<Int(a.turn+a.turnCount) {
                let t=turns[i],next=Int(t.target),b=edges[next];guard let candidate=entered(state,next:next) else{continue}
                if let s=endEdges[next] {let w=cost+Double(t.weight)+Double(b.weight)*ratio(s,fromStart:true);if best.map({w<$0.cost}) ?? true{best = .init(previous:state,snap:s,partial:true,directStart:nil,cost:w)}}
                let w=cost+Double(t.weight)+Double(b.weight)
                let p=priority(candidate,w)
                if p < (best?.cost ?? .infinity),improve(candidate,w){previous[candidate]=Int32(state);heap.push(.init(state:candidate,cost:w,priority:p))}
            }
        }
        guard let result=best else{return nil}
        var geometry:[TransitCoordinate]=[],seconds=0.0,metres=0.0,weight=0.0,used=0
        func append(_ p:TransitCoordinate){if geometry.last != p{geometry.append(p)}}
        func full(_ id:Int){let e=edges[id];for j in 0..<Int(e.count){append(shapePoint(e,j).coordinate)}}
        func prefix(_ s:Snap){let e=edges[s.edge];for j in 0...s.segment{append(shapePoint(e,j).coordinate)};append(s.point)}
        func suffix(_ s:Snap){let e=edges[s.edge];append(s.point);for j in s.segment+1..<Int(e.count){append(shapePoint(e,j).coordinate)}}
        func add(_ id:Int,_ part:Double,turn:Turn?=nil){let e=edges[id];seconds+=ceil(Double(e.ms)*part)/1000+Double(turn?.ms ?? 0)/1000;metres+=Double(e.mm)*part/1000;weight+=e.weight*part+(turn?.weight ?? 0);used+=1}
        if let start=result.directStart {
            let end=result.snap,e=edges[end.edge];if start.vertex != nil {prefix(end);add(end.edge,ratio(end,fromStart:true))}
            else{append(start.point);if start.segment<end.segment{for j in start.segment+1...end.segment{append(shapePoint(e,j).coordinate)}};append(end.point);add(end.edge,(end.along-start.along)/start.length)}
        }else if let state=result.previous {
            var path:[Int]=[],v=state;while v>=0 {guard path.count<100000 else{throw Failure.limit};path.append(v);v=Int(previous[v])};path.reverse()
            guard let first=path.first,let seed=initials[first] else{throw Failure.malformed}
            if seed.partial{suffix(seed.snap);add(first/2,ratio(seed.snap,fromStart:false))}else{full(first/2);add(first/2,1)}
            for (p,n) in zip(path,path.dropFirst()){guard let t=transition(p/2,n/2) else{throw Failure.malformed};full(n/2);add(n/2,1,turn:t)}
            if result.partial{guard let t=transition(state/2,result.snap.edge) else{throw Failure.malformed};prefix(result.snap);add(result.snap.edge,ratio(result.snap,fromStart:true),turn:t)}
        }
        guard abs(weight-result.cost)<=max(0.00001,abs(result.cost)*1e-8) else{throw Failure.malformed}
        guard let from=geometry.first,let to=geometry.last,geometry.count>=2,metres>0,seconds>0,seconds<=14400 else{return nil}
        let a=origin.distance(to:from),b=destination.distance(to:to)
        // The OTP GraphQL comparator uses precision-five encoded polylines.
        // Apply the same endpoint gate as the independent benchmark; retain
        // higher-precision exported geometry for evaluation, never fabricate a
        // connective line to the requested coordinate.
        func e5(_ p:TransitCoordinate)->TransitCoordinate{.init(latitude:floor(p.latitude*1e5)/1e5,longitude:floor(p.longitude*1e5)/1e5)}
        guard max(a,b)<=maximumSnap+0.05,max(origin.distance(to:e5(from)),destination.distance(to:e5(to)))<=maximumSnap+0.05 else{return nil}
        // OTP uses whole-second depart/arrive clocks in its API.
        return .init(metres:metres,seconds:ceil(seconds-1e-8),weight:result.cost,originSnapMetres:a,destinationSnapMetres:b,geometry:geometry,edges:used)
    }
}

// Query-scoped edges for OTP AreaGroup visibility. The static graph/turn table
// is immutable. Only actual permitted area polygons can create new geometry.
private extension OTPExportPedestrianGraph {
    struct OverlayArc {
        let from,to,mm,ms:Int;let weight:Double;let flags:UInt32;let allowed:Bool
        let inAngle,outAngle:Int;let speed:Double;let parent:Int?
        let geometry:[TransitCoordinate]
        var street:Bool{flags&1 != 0};var noThru:Bool{flags&2 != 0};var area:Bool{flags&4 != 0}
    }
    struct OverlayLabel {let vertex:Int;let last:Int?;let entered:Bool;let cost:Double;let ms,mm,previous:Int}
    /// Reset only visited states, not the entire 658k-slot table per target.
    /// Retain small buffers and drop unusually large search allocations.
    private final class SearchWorkspace {
        var labels:[OverlayLabel]=[],best:[Int32],touched:[Int]=[],heap=Heap()
        init(vertices:Int){best=Array(repeating:-1,count:(vertices+4000)*2)}
        func set(_ key:Int,_ label:Int) {
            if best[key]<0{touched.append(key)};best[key]=Int32(label)
        }
        func reset() {
            for key in touched{best[key] = -1}
            touched.removeAll(keepingCapacity:touched.capacity<65536)
            labels.removeAll(keepingCapacity:labels.capacity<65536)
            heap.values.removeAll(keepingCapacity:heap.values.capacity<65536)
        }
    }
    private func linkedRoute(from origin:TransitCoordinate,to destination:TransitCoordinate,starts:[Snap],ends:[Snap],linking:OTPExportLinkingData,maximumSnap:Double,workspace:SearchWorkspace)throws->Result? {
        try linkedRoutes(from:origin,destinations:[destination],starts:starts,allEnds:[ends],linking:linking,maximumSnap:maximumSnap,workspace:workspace,shared:false)[0]
    }
    private func linkedRoutes(from origin:TransitCoordinate,destinations:[TransitCoordinate],starts:[Snap],allEnds:[[Snap]],linking:OTPExportLinkingData,maximumSnap:Double,workspace:SearchWorkspace,shared:Bool)throws->[Result?] {
        let empty=Array<Result?>(repeating:nil,count:destinations.count)
        guard !starts.isEmpty,allEnds.allSatisfy({!$0.isEmpty}) else{return empty}
        let baseCount=edges.count,baseVertices=nodes.count
        var extraVertices:[OTPExportLinkingData.Vertex]=[],local:[OverlayArc]=[],outgoing:[Int:[Int]]=[:],incoming:[Int:[Int]]=[:]
        func vertex(_ id:Int)->OTPExportLinkingData.Vertex {id<baseVertices ? linking.vertices[id]:extraVertices[id-baseVertices]}
        func coordinate(_ id:Int)->TransitCoordinate {vertex(id).coordinate}
        func makeVertex(_ p:TransitCoordinate,intersection:Bool=true)->Int {
            let id=baseVertices+extraVertices.count
            // Empty incoming/outgoing street sets are no-through by default;
            // artificial OTP splitter vertices are always free-flowing.
            extraVertices.append(.init(flags:intersection ? (1|16|32|64):(16|32),degreeIn:0,degreeOut:0,parent:id,coordinate:p));return id
        }
        func arc(_ id:Int)->OverlayArc {
            if id>=baseCount{return local[id-baseCount]}
            let e=edges[id],m=linking.streets[id]
            return .init(from:Int(e.from),to:Int(e.to),mm:Int(e.mm),ms:Int(e.ms),weight:e.weight,flags:e.flags,allowed:!e.linkOnly,inAngle:m.inAngle,outAngle:m.outAngle,speed:m.speed,parent:id,geometry:[])
        }
        @discardableResult func add(_ edge:OverlayArc)->Int {
            let id=baseCount+local.count;local.append(edge);outgoing[edge.from,default:[]].append(id);incoming[edge.to,default:[]].append(id);return id
        }
        func isConnected(_ a:Int,_ b:Int,_ allowedStatic:[Int])->Bool {
            if a==b || allowedStatic.contains(a){return true}
            return (outgoing[a] ?? []).contains{arc($0).to==b} || (incoming[a] ?? []).contains{arc($0).from==b}
        }
        func noThrough(_ id:Int,inbound:Bool)->Bool {
            let v=vertex(id);guard inbound ? v.noThruIn:v.noThruOut else{return false}
            return ((inbound ? incoming[id]:outgoing[id]) ?? []).allSatisfy{!arc($0).street || arc($0).noThru}
        }
        func free(_ a:Int,_ b:Int) {add(.init(from:a,to:b,mm:0,ms:0,weight:1,flags:0,allowed:true,inAngle:0,outAngle:0,speed:0,parent:nil,geometry:[]))}
        func spherical(_ a:TransitCoordinate,_ b:TransitCoordinate)->Double {Self.spherical(a,b)}
        func planar(_ a:TransitCoordinate,_ b:TransitCoordinate)->Double {hypot(a.latitude-b.latitude,a.longitude-b.longitude)}
        func angle(_ a:TransitCoordinate,_ b:TransitCoordinate)->Int {
            let dy=b.latitude-a.latitude,dx=(b.longitude-a.longitude)*cos((a.latitude+b.latitude)*Double.pi/360)
            let az=abs(dx)<1e-10 && abs(dy)<1e-10 ? Double.pi:atan2(dx,dy)
            let byte=Int8(truncatingIfNeeded:Int(floor(az*128/Double.pi+0.5)))
            return Int(floor(Double(byte)*180/128+0.5))
        }
        func partialGeometry(_ s:Snap,prefix:Bool)->[TransitCoordinate] {
            let e=edges[s.edge]
            if prefix {return (0...s.segment).map{shapeCoordinate(e,$0)}+[s.point]}
            return [s.point]+(s.segment+1..<Int(e.count)).map{shapeCoordinate(e,$0)}
        }
        func partial(_ id:Int,from a:Int,to b:Int,geometry:[TransitCoordinate],sameEdgeLength:Double?=nil) {
            let parent=arc(id),distance=sameEdgeLength ?? zip(geometry,geometry.dropFirst()).reduce(0){$0+spherical($1.0,$1.1)},mm=Int(floor(distance*1000))
            guard parent.speed>0,mm>=0 else{return}
            let base=parent.mm>0 ? parent.weight*Double(mm)/Double(parent.mm):0
            add(.init(from:a,to:b,mm:mm,ms:Int(ceil(Double(mm)/parent.speed)),weight:base,flags:parent.flags,allowed:!vertex(a).blocked && !vertex(b).blocked,inAngle:parent.inAngle,outAngle:parent.outAngle,speed:parent.speed,parent:id,geometry:geometry))
        }
        let oneMetreDegrees=180/(Double.pi*6371010)
        func visibility(_ a:Int,_ b:Int,group:OTPExportLinkingData.Group,connected:[Int],force:Bool)->Bool {
            if isConnected(a,b,connected){return true}
            let x=coordinate(a),y=coordinate(b)
            if !force && (planar(x,y)<oneMetreDegrees || !OTPExportPolygon.containsShrunkLine(x,y,in:group.polygons)){return false}
            // The upstream force case only connects an interior request point
            // to its actual nearest area-edge split. No other shortcut.
            let properties=group.properties(x,y),mm=Int(floor(spherical(x,y)*1000)),allowed=properties.walkAllowed && !vertex(a).blocked && !vertex(b).blocked
            let restrictForward=noThrough(b,inbound:false),restrictReverse=noThrough(b,inbound:true)
            func connect(_ from:Int,_ to:Int,_ restriction:Bool) {
                let p=coordinate(from),q=coordinate(to),bearing=angle(p,q)
                add(.init(from:from,to:to,mm:mm,ms:Int(ceil(Double(mm)/1.33)),weight:Double(mm)/1000*properties.walkSafety/1.33*2,flags:5|(restriction ? 2:0),allowed:allowed,inAngle:bearing,outAngle:bearing,speed:1.33,parent:nil,geometry:[p,q]))
            }
            connect(a,b,restrictForward);connect(b,a,restrictReverse);return true
        }
        let source=makeVertex(origin,intersection:false),targets=destinations.map{makeVertex($0,intersection:false)},targetIndex=Dictionary(uniqueKeysWithValues:targets.enumerated().map{($0.element,$0.offset)})
        var sourceSplits:[(Snap,Int)]=[],targetSplits:[(Snap,Int)]=[]
        func link(_ pins:[Snap],_ endpoint:Int,departing:Bool) {
            let p=coordinate(endpoint);var linked=[Int](),seen=Set<Int>(),linkedAreas:[Int:Int]=[:]
            for pin in pins {
                let e=edges[pin.edge],split:Int
                if let v=pin.vertex {split=v}
                else {
                    split=makeVertex(pin.point)
                    if departing{partial(pin.edge,from:split,to:Int(e.to),geometry:partialGeometry(pin,prefix:false))}
                    else{partial(pin.edge,from:Int(e.from),to:split,geometry:partialGeometry(pin,prefix:true))}
                }
                var start=split
                if let groupID=linking.streets[pin.edge].group {
                    let group=linking.groups[groupID]
                    if let existing=linkedAreas[groupID]{start=existing}
                    else if group.contains(p),planar(p,coordinate(split))>oneMetreDegrees {
                        start=makeVertex(p);linkedAreas[groupID]=start
                    }
                    if start != split{_ = visibility(start,split,group:group,connected:[],force:true)}
                    if !group.visibility.contains(where:{$0.vertex==start}) {
                        let count=max(6,2*linking.maxAreaNodes*linking.maxAreaNodes/group.pointCount)
                        let candidates=group.visibility.count<=count ? group.visibility:Array(group.visibility.sorted{
                            let a=planar(coordinate(start),coordinate($0.vertex)),b=planar(coordinate(start),coordinate($1.vertex));return a==b ? $0.vertex<$1.vertex:a<b
                        }.prefix(count))
                        for v in candidates{_ = visibility(start,v.vertex,group:group,connected:v.connected,force:false)}
                    }
                }
                if start==split,pin.vertex==nil {if departing{sourceSplits.append((pin,split))}else{targetSplits.append((pin,split))}}
                if seen.insert(start).inserted{linked.append(start)}
            }
            for v in linked {if departing{free(endpoint,v)}else{free(v,endpoint)}}
        }
        link(starts,source,departing:true)
        var coincident=Set<Int>()
        for (index,pins) in allEnds.enumerated() {
          targetSplits.removeAll(keepingCapacity:true);link(pins,targets[index],departing:false)
          for (a,from) in sourceSplits {for (b,to) in targetSplits where a.edge==b.edge {
            if a.point==b.point{if !shared{return empty};coincident.insert(index);continue}
            guard b.along>a.along,planar(a.point,b.point)>1e-12 else{continue}
            let e=edges[a.edge];var geometry=[a.point]
            if a.segment<b.segment{for j in a.segment+1...b.segment{geometry.append(shapeCoordinate(e,j))}}
            geometry.append(b.point)
            let total=zip((0..<Int(e.count)).map{shapeCoordinate(e,$0)},(1..<Int(e.count)).map{shapeCoordinate(e,$0)}).reduce(0){$0+planar($1.0,$1.1)}
            // For a same-parent interior segment OTP scales parent length by
            // the JTS (planar) interior segment length, not a new full edge.
            let part=zip(geometry,geometry.dropFirst()).reduce(0){$0+planar($1.0,$1.1)}
            if total>0{partial(a.edge,from:from,to:to,geometry:geometry,sameEdgeLength:Double(e.mm)/1000*part/total)}
          }}
        }
        guard extraVertices.count<=4000,local.count<=30000 else{if shared{return empty};throw Failure.limit}
        func isFreeFlow(_ v:Int)->Bool {
            vertex(v).freeFlow(additionalIn:incoming[v]?.count ?? 0,additionalOut:outgoing[v]?.count ?? 0)
        }
        func turn(_ previous:Int,_ next:Int,_ a:OverlayArc,_ b:OverlayArc)->(Int,Double)? {
            let v=a.to
            if previous<baseCount,next<baseCount {
                guard let t=transition(previous,next) else{return nil}
                // Neither query endpoint touches most static intersections.
                // Their exact exported cost cannot change in this overlay.
                if outgoing[v]==nil,incoming[v]==nil{return (Int(t.ms),t.weight)}
                let n=vertex(v)
                if !(n.intersection && !n.hasLight && n.degreeIn==1 && n.degreeOut==1 && !isFreeFlow(v) && a.street && b.street){return (Int(t.ms),t.weight)}
                // Temporary links change the degree of a formerly free-flowing
                // node. Use OTP's ordinary walk intersection rule below.
            }else{
                if b.street,vertex(a.from).parent==vertex(b.to).parent,vertex(a.to).parent==vertex(b.from).parent{return nil}
                // A link-only parent has no full transition table by design.
                // A legal query partial may still join at its clear end using
                // the pinned ordinary WALK turn rule; blocked ends remain
                // disallowed by partial(), and no-thru/U-turn guards apply.
                if let p=a.parent,let q=b.parent,v<baseVertices,p != q,transition(p,q)==nil,!edges[p].linkOnly,!edges[q].linkOnly {
                    let x=arc(p),y=arc(q)
                    // A parent U-turn can be a legal terminal partial edge,
                    // but no other missing exported static transition is filled.
                    if !(vertex(x.from).parent==vertex(y.to).parent && vertex(x.to).parent==vertex(y.from).parent){return nil}
                }
            }
            guard a.street,b.street,vertex(v).intersection,!isFreeFlow(v),b.speed>0 else{return (0,0)}
            var delta=b.inAngle-a.outAngle;if delta>=180{delta-=360};if delta < -180{delta+=360}
            let seconds=Double(abs(delta))*0.05/Double(Float(b.speed))+(vertex(v).walkingLight ? 15:0)
            return (Int(ceil(seconds*1000)),2*seconds)
        }
        let targetLinks=incoming[targets[0]] ?? []
        let heuristicTarget=targetLinks.count==1 ? coordinate(arc(targetLinks[0]).from):destinations[0]
        func heuristic(_ id:Int)->Double {
            if shared{return 0}
            let p=coordinate(id),r=Double.pi/180;return 6371010*hypot((p.latitude-heuristicTarget.latitude)*r,(p.longitude-heuristicTarget.longitude)*r*cos((p.latitude+heuristicTarget.latitude)*r/2))/1.33
        }
        workspace.labels.append(.init(vertex:source,last:nil,entered:false,cost:0,ms:0,mm:0,previous:-1))
        workspace.set(source*2,0);workspace.heap.push(.init(state:0,cost:0,priority:heuristic(source)))
        var selected=Array<Int?>(repeating:nil,count:targets.count),remaining=targets.count,visits=0
        while let h=workspace.heap.pop() {
            let id=h.state,a=workspace.labels[id],v=a.vertex,key=v*2+(a.entered ? 1:0)
            guard workspace.best[key]==id else{continue}
            if let i=targetIndex[v] {if selected[i]==nil{selected[i]=id;remaining-=1};if remaining==0{break};continue}
            visits+=1;if shared,visits>10000{break};if visits%16384==0{try Task.checkCancellation()};guard workspace.labels.count<=4_000_000 else{throw Failure.limit}
            let previousArc=a.last.map(arc)
            func traverse(_ edgeID:Int,knownTurn:Turn?=nil) {
                let b=arc(edgeID);guard b.allowed,!(a.entered && b.street && !b.noThru) else{return}
                var ms=0,weight=0.0,entered=a.entered
                if let last=a.last,let old=previousArc {
                    if let t=knownTurn{ms=Int(t.ms);weight=t.weight}
                    else {guard let t=turn(last,edgeID,old,b) else{return};ms=t.0;weight=t.1}
                    if old.street,!old.noThru,b.street,b.noThru{entered=true}
                }
                let k=b.to*2+(entered ? 1:0),cost=a.cost+b.weight+weight,time=a.ms+b.ms+ms
                let old=workspace.best[k]
                guard time<=14400000,old<0 || cost<workspace.labels[Int(old)].cost else{return}
                let next=workspace.labels.count;workspace.labels.append(.init(vertex:b.to,last:edgeID,entered:entered,cost:cost,ms:time,mm:a.mm+b.mm,previous:id));workspace.set(k,next)
                workspace.heap.push(.init(state:next,cost:cost,priority:cost+heuristic(b.to)))
            }
            if v<baseVertices {
                if let last=a.last,last<baseCount,incoming[v]==nil,outgoing[v]==nil {
                    // The validated turn table is already sorted by target
                    // edge ID. Same successor order as adjacency enumeration,
                    // without probing rejected turns or binary searching.
                    let e=edges[last]
                    for k in Int(e.turn)..<Int(e.turn+e.turnCount){let t=turns[k];traverse(Int(t.target),knownTurn:t)}
                }else{for k in offsets[v]..<offsets[v+1]{traverse(k)}}
            }
            for k in outgoing[v] ?? []{traverse(k)}
        }
        return selected.enumerated().map{index,chosen in
        guard let chosen,!coincident.contains(index) else{return nil};let last=workspace.labels[chosen],destination=destinations[index]
        let usedArea=(starts+allEnds[index]).contains{linking.streets[$0.edge].group != nil}
        var path:[Int]=[],i=chosen
        while i>=0 {let label=workspace.labels[i];if let e=label.last{path.append(e)};i=label.previous};path.reverse()
        var geometry:[TransitCoordinate]=[],dynamic=0
        func append(_ p:TransitCoordinate){if geometry.last != p{geometry.append(p)}}
        for id in path {
            if id<baseCount{let e=edges[id];for j in 0..<Int(e.count){append(shapeCoordinate(e,j))}}
            else{let e=arc(id);if e.area,e.parent==nil{dynamic+=1};for p in e.geometry{append(p)}}
        }
        guard let from=geometry.first,let to=geometry.last,geometry.count>=2,last.mm>0,last.ms>0 else{return nil}
        func e5(_ p:TransitCoordinate)->TransitCoordinate{.init(latitude:floor(p.latitude*1e5)/1e5,longitude:floor(p.longitude*1e5)/1e5)}
        let a=origin.distance(to:from),b=destination.distance(to:to)
        guard max(a,b)<=maximumSnap+0.05,max(origin.distance(to:e5(from)),destination.distance(to:e5(to)))<=maximumSnap+0.05 else{return nil}
        return .init(metres:Double(last.mm)/1000,seconds:ceil(Double(last.ms)/1000),weight:last.cost,originSnapMetres:a,destinationSnapMetres:b,geometry:geometry,edges:path.count,dynamicAreaEdges:dynamic,areaQuery:usedArea)
        }
    }
}
