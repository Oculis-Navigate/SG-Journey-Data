import Foundation

/// Standalone build-time runner of the same qualified Swift reader. No app
/// credentials, private endpoints or transit-provider dependencies. Python
/// checks the complete directed domain against isolated OTP reference rows.
@main struct VerifyTransfers {
    private struct Node:Decodable {let kind:String;let coordinate:[Double]}
    private struct Request:Decodable {let radius:Int;let pairs:[[Int]]}
    struct Cost:Codable,Equatable,Sendable {let from,to,metres,seconds:Int;let originSnap,destinationSnap:Double}
    private struct Result:Codable {let nativeGraphID:String;let checkedPairs:Int;let costs:[Cost]}
    enum Failure:Error {case invalidInput}
    // Same ordinary WALK decoder gates as the native provider: round OTP API
    // distance to centimetres, then ceil for the transfer table; floor E5
    // polyline coordinates, reject degenerate geometry/endpoint mismatch.
    static func cost(_ result:OTPExportPedestrianGraph.Result?,from:Int,to:Int,origin:TransitCoordinate,destination:TransitCoordinate,radius:Int)->Cost? {
        guard let r=result,r.metres.isFinite,r.seconds.isFinite,r.metres>0,r.metres<=100_000,r.seconds>0,r.seconds<=86400 else{return nil}
        let metres=(r.metres*100).rounded()/100
        guard metres>0,metres<=Double(radius) else{return nil}
        var previous:(Int,Int)?,first:TransitCoordinate?,last:TransitCoordinate?,count=0,encodedBytes=0,y=0,x=0,distinct=false
        func size(_ delta:Int)->Int {var n=delta<0 ? ~(delta<<1):delta<<1,s=1;while n>=32{n>>=5;s+=1};return s}
        for p in r.geometry {
            guard p.isValid else{return nil}
            let a=Int(floor(p.latitude*1e5)),b=Int(floor(p.longitude*1e5))
            if let previous,previous.0==a,previous.1==b{continue}
            let q=TransitCoordinate(latitude:Double(a)/1e5,longitude:Double(b)/1e5)
            encodedBytes+=size(a-y)+size(b-x);y=a;x=b;previous=(a,b);count+=1
            if first==nil{first=q}else if q != first{distinct=true};last=q
            guard count<=10_000,encodedBytes<=100_000 else{return nil}
        }
        guard count>=2,distinct,encodedBytes>=4,let first,let last else{return nil}
        let a=origin.distance(to:first),b=destination.distance(to:last)
        guard a<=30,b<=30 else{return nil}
        return .init(from:from,to:to,metres:Int(ceil(metres)),seconds:Int(ceil(r.seconds)),originSnap:a,destinationSnap:b)
    }
    static func main()async throws {
        let args=CommandLine.arguments
        if args.count==2,args[1]=="--self-test" {
            guard BuilderSHA256.digest(Data("abc".utf8))=="ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",BuilderSHA256.digest(Data())=="e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855" else{throw Failure.invalidInput}
            let a=TransitCoordinate(latitude:1.3,longitude:103.8),b=TransitCoordinate(latitude:1.301,longitude:103.8)
            let r=OTPExportPedestrianGraph.Result(metres:111.123,seconds:90,weight:100,originSnapMetres:0,destinationSnapMetres:0,geometry:[a,b],edges:1)
            guard let c=cost(r,from:0,to:1,origin:a,destination:b,radius:500),c.metres==112,c.seconds==90,c.originSnap<2,c.destinationSnap<2,cost(r,from:0,to:1,origin:a,destination:b,radius:100)==nil,cost(r,from:0,to:1,origin:b,destination:a,radius:500)==nil else{throw Failure.invalidInput}
            print("Portable hash and accepted-cost normalization checks passed");return
        }
        if args.count==3,args[1]=="--validate" {
            let graph=try OTPExportPedestrianGraph(compactDirectory:URL(fileURLWithPath:args[2]));print("Validated compact graph",graph.compactManifest!.nativeGraphID);return
        }
        guard args.count==5 else{throw Failure.invalidInput}
        let graph=try OTPExportPedestrianGraph(compactDirectory:URL(fileURLWithPath:args[1]))
        guard let manifest=graph.compactManifest else{throw Failure.invalidInput}
        let decoder=JSONDecoder(),nodes=try decoder.decode([Node].self,from:Data(contentsOf:URL(fileURLWithPath:args[2]))),request=try decoder.decode(Request.self,from:Data(contentsOf:URL(fileURLWithPath:args[3])))
        guard (1...20_000).contains(nodes.count),[300,500,800,1000].contains(request.radius),(1...1_000_000).contains(request.pairs.count),nodes.allSatisfy({$0.coordinate.count==2 && (1...2).contains($0.coordinate[0]) && (103...105).contains($0.coordinate[1])}) else{throw Failure.invalidInput}
        var prior = -1
        for p in request.pairs {
            guard p.count==2,nodes.indices.contains(p[0]),nodes.indices.contains(p[1]),p[0] != p[1],nodes[p[0]].kind != "platform",nodes[p[1]].kind != "platform" else{throw Failure.invalidInput}
            let key=p[0]*nodes.count+p[1];guard key>prior else{throw Failure.invalidInput};prior=key
        }
        let points=nodes.map{TransitCoordinate(latitude:$0.coordinate[0],longitude:$0.coordinate[1])},session=graph.session(cachePaths:false,snapLimit:8192),start=ProcessInfo.processInfo.systemUptime
        let pairs=request.pairs,radius=request.radius;var costs:[Cost]=[]
        for begin in stride(from:0,to:pairs.count,by:1024) {
            try await withThrowingTaskGroup(of:[Cost].self){group in
                for chunk in stride(from:begin,to:min(begin+1024,pairs.count),by:256) {
                    let range=chunk..<min(chunk+256,pairs.count)
                    group.addTask {
                        var result:[Cost]=[]
                        for i in range {
                            try Task.checkCancellation();let a=pairs[i][0],b=pairs[i][1]
                            if let row=cost(try session.route(from:points[a],to:points[b]),from:a,to:b,origin:points[a],destination:points[b],radius:radius){result.append(row)}
                        };return result
                    }
                }
                for try await rows in group{costs+=rows}
            }
            if begin%10240==0{print("Swift verified",min(begin+1024,pairs.count),"/",pairs.count);fflush(nil)}
        }
        let output=Result(nativeGraphID:manifest.nativeGraphID,checkedPairs:pairs.count,costs:costs.sorted{($0.from,$0.to)<($1.from,$1.to)})
        let encoder=JSONEncoder();encoder.outputFormatting=[.sortedKeys];try encoder.encode(output).write(to:URL(fileURLWithPath:args[4]),options:.atomic)
        print("Swift native transfer result",pairs.count,"checked",costs.count,"accepted",ProcessInfo.processInfo.systemUptime-start,"seconds")
    }
}
