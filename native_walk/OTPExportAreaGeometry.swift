import Foundation

/// Exact polygon data exported from OTP AreaGroup. Coordinates use the
/// upstream geographic planar geometry, not a newly inferred walkable area.
struct OTPExportPolygon:Sendable {
    enum Location:Int {case outside,boundary,inside}
    let rings:[[TransitCoordinate]]
    private static let epsilon=1e-12
    init(_ raw:[[[Double]]])throws {
        guard !raw.isEmpty,raw.count<=1024 else{throw OTPExportPedestrianGraph.Failure.malformed}
        rings=try raw.map{ring in
            guard (4...10000).contains(ring.count),ring.first==ring.last else{throw OTPExportPedestrianGraph.Failure.malformed}
            return try ring.map(Self.coordinate)
        }
    }
    static func coordinate(_ raw:[Double])throws->TransitCoordinate {
        guard raw.count==2,(1.0...1.6).contains(raw[0]),(103...104.6).contains(raw[1]) else{throw OTPExportPedestrianGraph.Failure.malformed}
        return .init(latitude:raw[0],longitude:raw[1])
    }
    private static func ringLocation(_ p:TransitCoordinate,_ ring:[TransitCoordinate])->Location {
        var inside=false
        for (a,b) in zip(ring,ring.dropFirst()) {
            let ax=a.longitude-p.longitude,ay=a.latitude-p.latitude,bx=b.longitude-p.longitude,by=b.latitude-p.latitude,dx=bx-ax,dy=by-ay
            let length=hypot(dx,dy)
            if length>0,abs(ax*dy-ay*dx)<=epsilon*length,(-ax*dx-ay*dy)>=(-epsilon*length),(-ax*dx-ay*dy)<=length*length+epsilon*length{return .boundary}
            if (ay>0) != (by>0),ax+(bx-ax)*(-ay)/(by-ay)>0{inside.toggle()}
        }
        return inside ? .inside:.outside
    }
    func location(_ point:TransitCoordinate)->Location {
        let outer=Self.ringLocation(point,rings[0]);guard outer == .inside else{return outer}
        for ring in rings.dropFirst(){switch Self.ringLocation(point,ring){case .inside:return .outside;case .boundary:return .boundary;case .outside:break}}
        return .inside
    }
    private func breakpoints(_ a:TransitCoordinate,_ b:TransitCoordinate)->[Double] {
        let dx=b.longitude-a.longitude,dy=b.latitude-a.latitude,q=dx*dx+dy*dy
        guard q>0 else{return [0,1]};var result=[0.0,1.0]
        func append(_ t:Double){if (-1e-10...1.0000000001).contains(t){result.append(min(1,max(0,t)))}}
        for ring in rings {for (c,d) in zip(ring,ring.dropFirst()) {
            let x=c.longitude-a.longitude,y=c.latitude-a.latitude,ex=d.longitude-c.longitude,ey=d.latitude-c.latitude
            let cross=dx*ey-dy*ex
            // Include collinear overlap endpoints as breaks too. Only classify
            // a segment after subdividing every boundary intersection.
            if abs(cross)<=Self.epsilon*sqrt(q)*max(1e-10,hypot(ex,ey)) {
                if abs(x*dy-y*dx)<=Self.epsilon*sqrt(q){append((x*dx+y*dy)/q);append(((x+ex)*dx+(y+ey)*dy)/q)}
            }else{
                let t=(x*ey-y*ex)/cross,u=(x*dy-y*dx)/cross
                if (-1e-10...1.0000000001).contains(u){append(t)}
            }
        }}
        return result
    }
    private static func at(_ a:TransitCoordinate,_ b:TransitCoordinate,_ f:Double)->TransitCoordinate {.init(latitude:a.latitude+(b.latitude-a.latitude)*f,longitude:a.longitude+(b.longitude-a.longitude)*f)}
    private static func unionLocation(_ p:TransitCoordinate,_ polygons:[Self])->Location {
        var boundary=false;for polygon in polygons {switch polygon.location(p){case .inside:return .inside;case .boundary:boundary=true;case .outside:break}};return boundary ? .boundary:.outside
    }
    private static func intervals(_ a:TransitCoordinate,_ b:TransitCoordinate,_ polygons:[Self])->[Double] {
        let values=polygons.flatMap{$0.breakpoints(a,b)}.sorted();var result:[Double]=[]
        for x in values where result.last.map({x-$0>1e-10}) ?? true{result.append(x)}
        return result
    }
    /// OTP JTS Polygon.contains(shrunkLine): endpoints shrink by 0.0001 of
    /// line length. No accepted segment can cross a boundary into a hole or
    /// exterior; a purely boundary-following line isn't an interior link.
    static func containsShrunkLine(_ a:TransitCoordinate,_ b:TransitCoordinate,in polygons:[Self])->Bool {
        let start=at(a,b,0.0001),end=at(a,b,0.9999),t=intervals(start,end,polygons)
        guard unionLocation(start,polygons) != .outside,unionLocation(end,polygons) != .outside else{return false}
        var hasInterior=false
        for (x,y) in zip(t,t.dropFirst()) {switch unionLocation(at(start,end,(x+y)/2),polygons){case .outside:return false;case .inside:hasInterior=true;case .boundary:break}}
        return hasInterior
    }
    /// JTS polygon.intersection(line).getLength() in geographic degrees,
    /// used solely to select the same ordered Area cost/permission record.
    static func intersectionLength(_ a:TransitCoordinate,_ b:TransitCoordinate,in polygons:[Self])->Double {
        let t=intervals(a,b,polygons);var share=0.0
        for (x,y) in zip(t,t.dropFirst()) where unionLocation(at(a,b,(x+y)/2),polygons) != .outside{share+=y-x}
        return share*hypot(a.latitude-b.latitude,a.longitude-b.longitude)
    }
}

struct OTPExportLinkingData:Sendable {
    struct Vertex:Sendable {
        let flags:UInt32;let degreeIn,degreeOut,parent:Int;let coordinate:TransitCoordinate
        var intersection:Bool{flags&1 != 0};var hasLight:Bool{flags&6 != 0};var walkingLight:Bool{flags&4 != 0};var blocked:Bool{flags&8 != 0}
        var noThruIn:Bool{flags&16 != 0};var noThruOut:Bool{flags&32 != 0};var splitter:Bool{flags&64 != 0}
        func freeFlow(additionalIn:Int=0,additionalOut:Int=0)->Bool {splitter || (intersection && !hasLight && degreeIn+additionalIn==1 && degreeOut+additionalOut==1)}
    }
    struct Street:Sendable {let inAngle,outAngle:Int;let speed:Double;let group:Int?}
    struct Visibility:Decodable,Sendable {let vertex:Int;let connected:[Int]}
    struct SourceArea:Sendable {let polygons:[OTPExportPolygon];let walkAllowed:Bool;let walkSafety:Double}
    struct Group:Sendable {
        let polygons:[OTPExportPolygon];let subareas:[SourceArea];let visibility:[Visibility];let interior:TransitCoordinate;let pointCount:Int
        func properties(_ a:TransitCoordinate,_ b:TransitCoordinate)->SourceArea {
            if subareas.count==1{return subareas[0]}
            return subareas.first{OTPExportPolygon.intersectionLength(a,b,in:$0.polygons)>0.000001} ?? subareas[0]
        }
        func contains(_ p:TransitCoordinate)->Bool {polygons.contains{$0.location(p) == .inside}}
    }
    private struct Wire:Decodable {
        struct Area:Decodable {
            struct Subarea:Decodable {let polygons:[[[[Double]]]];let walkAllowed:Bool;let walkSafety:Double}
            let polygons:[[[[Double]]]];let subareas:[Subarea];let visibility:[Visibility];let interior:[Double];let pointCount:Int
        }
        let schemaVersion,maxAreaNodes:Int;let baseSHA256,metadataSHA256:String;let groups:[Area]
    }
    let vertices:OTPTable<Vertex>,streets:OTPTable<Street>,groups:[Group],maxAreaNodes:Int
    static func load(directory:URL,base:Data,vertexCount:Int,edgeCount:Int)throws->Self {
        func digest(_ data:Data)->String{BuilderSHA256.digest(data)}
        let meta=try Data(contentsOf:directory.appendingPathComponent("otp-link-meta.bin"),options:.mappedIfSafe),json=try Data(contentsOf:directory.appendingPathComponent("otp-areas.json"),options:.mappedIfSafe)
        guard meta.count<=64*1024*1024,json.count<=16*1024*1024 else{throw OTPExportPedestrianGraph.Failure.limit}
        let wire=try JSONDecoder().decode(Wire.self,from:json)
        guard wire.schemaVersion==2,wire.baseSHA256==digest(base),wire.metadataSHA256==digest(meta),(6...2000).contains(wire.maxAreaNodes),(1...2000).contains(wire.groups.count) else{throw OTPExportPedestrianGraph.Failure.malformed}
        var nodes:[Vertex]=[],streets:[Street]=[]
        try meta.withUnsafeBytes{(raw:UnsafeRawBufferPointer) in
            func u(_ p:Int)->UInt32{UInt32(littleEndian:raw.loadUnaligned(fromByteOffset:p,as:UInt32.self))}
            func i(_ p:Int)->Int{Int(Int32(bitPattern:u(p)))}
            func d(_ p:Int)->Double{Double(bitPattern:UInt64(littleEndian:raw.loadUnaligned(fromByteOffset:p,as:UInt64.self)))}
            guard meta.count==16+vertexCount*32+edgeCount*20,meta.prefix(8)==Data("OCOTPL02".utf8),u(8)==vertexCount,u(12)==edgeCount else{throw OTPExportPedestrianGraph.Failure.malformed}
            var p=16;nodes.reserveCapacity(vertexCount);streets.reserveCapacity(edgeCount)
            for _ in 0..<vertexCount {
                let flags=u(p),degreeIn=i(p+4),degreeOut=i(p+8),parent=i(p+12),point=try OTPExportPolygon.coordinate([d(p+16),d(p+24)]);p+=32
                guard flags<=127,(0...10000).contains(degreeIn),(0...10000).contains(degreeOut),(0..<vertexCount).contains(parent) else{throw OTPExportPedestrianGraph.Failure.malformed}
                nodes.append(.init(flags:flags,degreeIn:degreeIn,degreeOut:degreeOut,parent:parent,coordinate:point))
            }
            for _ in 0..<edgeCount {
                let a=i(p),b=i(p+4),speed=d(p+8),group=i(p+16);p+=20
                guard (-180...180).contains(a),(-180...180).contains(b),(0...5).contains(speed),group == -1 || (0..<wire.groups.count).contains(group) else{throw OTPExportPedestrianGraph.Failure.malformed}
                streets.append(.init(inAngle:a,outAngle:b,speed:speed,group:group<0 ? nil:group))
            }
        }
        return try make(wire:wire,vertices:OTPTable(nodes),streets:OTPTable(streets),vertexCount:vertexCount)
    }
    static func loadCompact(_ storage:OTPCompactStorage,areas:Data,manifest:OTPCompactManifest)throws->Self {
        let wire=try JSONDecoder().decode(Wire.self,from:areas)
        guard wire.schemaVersion==2,wire.baseSHA256==manifest.originalBaseSHA256,wire.metadataSHA256==manifest.originalMetadataSHA256,(6...2000).contains(wire.maxAreaNodes),(1...2000).contains(wire.groups.count) else{throw OTPExportPedestrianGraph.Failure.malformed}
        let vertices=OTPTable(count:storage.vertex.count){storage.vertexAt($0)},streets=OTPTable(count:storage.street.count){storage.streetAt($0)}
        guard streets.allSatisfy({$0.group.map{wire.groups.indices.contains($0)} ?? true}) else{throw OTPExportPedestrianGraph.Failure.malformed}
        return try make(wire:wire,vertices:vertices,streets:streets,vertexCount:vertices.count)
    }
    private static func make(wire:Wire,vertices:OTPTable<Vertex>,streets:OTPTable<Street>,vertexCount:Int)throws->Self {
        let groups=try wire.groups.map{g->Group in
            guard (4...20000).contains(g.pointCount),(1...100).contains(g.subareas.count),g.visibility.count<=2000,Set(g.visibility.map(\.vertex)).count==g.visibility.count,g.visibility.allSatisfy({(0..<vertexCount).contains($0.vertex)&&$0.connected.count<=10000&&$0.connected.allSatisfy{(0..<vertexCount).contains($0)}}) else{throw OTPExportPedestrianGraph.Failure.malformed}
            let polygons=try g.polygons.map(OTPExportPolygon.init),subareas=try g.subareas.map{s->SourceArea in
                guard s.walkSafety.isFinite,s.walkSafety>0,s.walkSafety<1000 else{throw OTPExportPedestrianGraph.Failure.malformed};return .init(polygons:try s.polygons.map(OTPExportPolygon.init),walkAllowed:s.walkAllowed,walkSafety:s.walkSafety)
            }
            guard !polygons.isEmpty,polygons.flatMap(\.rings).reduce(0,{$0+$1.count})==g.pointCount,subareas.allSatisfy({!$0.polygons.isEmpty}) else{throw OTPExportPedestrianGraph.Failure.malformed}
            return .init(polygons:polygons,subareas:subareas,visibility:g.visibility,interior:try OTPExportPolygon.coordinate(g.interior),pointCount:g.pointCount)
        }
        return .init(vertices:vertices,streets:streets,groups:groups,maxAreaNodes:wire.maxAreaNodes)
    }
}
