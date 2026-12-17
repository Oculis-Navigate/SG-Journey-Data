import datetime as dt
import io
import json
import pathlib
import tempfile
import unittest
import zipfile
from unittest.mock import patch

import journey_data as j


def call(seq, code, km, first, last):
    row = {"Operator":"X", "ServiceNo":"10", "Direction":1, "StopSequence":seq,"BusStopCode":code,"Distance":km}
    for day in ("WD","SAT","SUN"):
        row[day+"_FirstBus"],row[day+"_LastBus"]=first,last
    return row


def encode_polyline(points):
    out=[];prev=[0,0]
    for point in points:
        for i,x in enumerate(point):
            val=round(x*100000);delta=val-prev[i];prev[i]=val
            n=~(delta<<1) if delta<0 else delta<<1
            while n>=32:out.append(chr((n&31|32)+63));n>>=5
            out.append(chr(n+63))
    return ''.join(out)


class Tests(unittest.TestCase):
    def test_zero_negative_midnight_and_gap(self):
        a,b,c,d=[call(i+1,str(10001+i),km,f,l) for i,(km,f,l) in enumerate([(0,"0500","2300"),(.2,"0501","2302"),(.4,"0501","2302"),(.6,"0503","2304")])]
        self.assertEqual(j.running([a,b,c,d],0,3,"WD",[]),[210,60,"firstLast"])
        self.assertEqual(j.running([a,b,c,d],1,2,"WD",[])[2],"neighbouringInterval")
        self.assertEqual(j.clocks([call(1,"10001",0,"0500","2400"),call(2,"10002",.2,"0500","0001")],"WD"),[60])
        self.assertIsNone(j.running([call(1,"10001",0,"0502","2302"),call(2,"10002",.2,"0500","2300")],0,1,"WD",[]))
        self.assertIsNone(j.running([a,c],0,1,"WD",[12,15,20]))
        self.assertEqual(j.running([call(1,"10001",0,"0502","2300"),call(2,"10002",.2,"0500","2301")],0,1,"WD",[])[2],"singleClock")

    def test_bus_snapshot_stable_and_no_missing_day_or_gap_invention(self):
        stops=[{"BusStopCode":s,"Description":s,"Latitude":1.3,"Longitude":103.8} for s in ("10001","10002")]
        service={"Operator":"X","ServiceNo":"10","Direction":1}
        calls=[call(1,"10001",0,"0500","2300"),call(2,"10002",.5,"0503","2303"),call(4,"10001",.6,"0504","2304")]
        calls[0]["SAT_FirstBus"]="-"
        a,g,p=j.bus_snapshot(stops,calls,[service]);b,_,_=j.bus_snapshot(stops[::-1],calls[::-1],[service]);self.assertEqual(j.sha(j.canonical(a)),j.sha(j.canonical(b)))
        prior,counts=j.bus_priors(g,p);route=prior["routes"][0]
        self.assertEqual(route["calls"],[[1,"10001"],[2,"10002"],[4,"10001"]]);self.assertEqual(route["days"]["WD"][0][0],180)
        self.assertIsNone(route["days"]["WD"][1]);self.assertIsNone(route["days"]["SAT"][0]);self.assertEqual(counts["WD/unavailable"],1)
        with self.assertRaises(j.BuildError):j.bus_snapshot(stops,calls+[calls[0]],[service])

    def test_bus_routing_fingerprint_matches_native_projection(self):
        stops=[{"BusStopCode":"10001","Latitude":1.3,"Longitude":103.8},{"BusStopCode":"10002","Latitude":1.301,"Longitude":103.8}]
        rows=[call(1,"10001",0,"0500","2300"),call(2,"10002",.5,"0502","2302")]
        profiles=[{"Operator":"X","ServiceNo":"10","Direction":1,"OriginCode":"10001","DestinationCode":"10002","AM_Offpeak_Freq":"2-4"}]
        bus={"stops":stops,"calls":rows,"services":profiles}
        expected="bus-routing-v1:a6c8cd28794f2dfa07e549e5f08124156b42568c30e54b1a3046b7c12715b3cc"
        self.assertEqual(j.bus_routing_fingerprint(bus),expected)
        stops.reverse();rows.reverse();stops[0]["Description"]="Display rename"
        self.assertEqual(j.bus_routing_fingerprint(bus),expected)
        profiles[0]["AM_Offpeak_Freq"]="3-5"
        self.assertNotEqual(j.bus_routing_fingerprint(bus),expected)

    def test_directed_pair_domain(self):
        nodes=[{"id":"bus:a","kind":"bus","coordinate":[1.3,103.8]}, {"id":"bus:b","kind":"bus","coordinate":[1.301,103.8]},
               {"id":"entrance:s/A","kind":"entrance","station":"s","coordinate":[1.302,103.8]},
               {"id":"platform:s/1","kind":"platform","station":"s","coordinate":[1.302,103.8]},
               {"id":"platform:s/2","kind":"platform","station":"s","coordinate":[1.302,103.8]},
               {"id":"bus:far","kind":"bus","coordinate":[1.32,103.8]}]
        pairs=set(j.pairs(nodes,500));self.assertIn((0,1),pairs);self.assertIn((1,0),pairs);self.assertIn((0,2),pairs);self.assertNotIn((0,3),pairs)
        self.assertIn((2,3),pairs);self.assertIn((3,4),pairs);self.assertNotIn((0,5),pairs);self.assertNotIn((0,0),pairs)
        # Independently enumerate the finite directed domain (no grid).
        expected={(i,k) for i,a in enumerate(nodes) for k,b in enumerate(nodes) if i!=k and (
            ("platform" in (a["kind"],b["kind"]) and a.get("station") is not None and a.get("station")==b.get("station")) or
            ("bus" in (a["kind"],b["kind"]) and "platform" not in (a["kind"],b["kind"]) and j.metres(a["coordinate"],b["coordinate"])<=500))}
        self.assertEqual(pairs,expected)
        self.assertEqual(len(j.candidate_pairs(nodes,500,3)),3)

    def test_walk_decode_checks_actual_id_geometry_and_positive_duration(self):
        a={"kind":"entrance","coordinate":[1.3,103.8]};b={"kind":"platform","stopID":"X_A","coordinate":[1.301,103.8]}
        when=dt.datetime(2026,12,2,9,tzinfo=j.SGT);start=int(when.timestamp()*1000)
        leg={"mode":"WALK","distance":120.1,"duration":140.4,"startTime":start,"endTime":start+140400,
             "from":{"lat":1.3,"lon":103.8,"stop":None},"to":{"lat":1.301,"lon":103.8,"stop":{"gtfsId":"1:X_A"}},"legGeometry":{"points":encode_polyline([a["coordinate"],b["coordinate"]])}}
        payload={"data":{"planConnection":{"edges":[{"node":{"legs":[leg]}}]}}}
        self.assertEqual(j.decode_walk(payload,a,b,when,500),([121,141,0.0,0.0],None))
        leg["to"]["stop"]["gtfsId"]="1:X_B";self.assertEqual(j.decode_walk(payload,a,b,when,500),(None,"endpointMismatch"))
        leg["duration"]=0;self.assertEqual(j.decode_walk(payload,a,b,when,500),(None,"invalidPath"))
        with self.assertRaises(j.BuildError):j.decode_walk({"errors":[{}]},a,b,when,500)

    def test_rail_exact_archive_and_entrance_lineage(self):
        buffer=io.BytesIO()
        with zipfile.ZipFile(buffer,"w") as z:
            z.writestr("stops.txt","stop_id,stop_name,location_type,stop_lat,stop_lon\nA_A,A,0,1.3,103.8\n")
            z.writestr("routes.txt","route_id,route_short_name,route_type\nR,NS,1\n")
            z.writestr("trips.txt","trip_id,route_id\nT,R\n")
            z.writestr("stop_times.txt","trip_id,stop_id\nT,A_A\n")
        gtfs=buffer.getvalue()
        raw=j.canonical({"schema_version":1,"publication_allowed":True,"status":"complete","gtfs":{"service_date":"2026-12-02","source_zip_sha256":j.sha(gtfs)},"stations":[{"id":"alpha","exits":[{"id":"A","label":"A","operating_status":"not_stated","operating_hours":[]}],"gtfs_matches":[{"child_stop_ids":["A_A"]}]}]})
        geo=j.canonical({"type":"FeatureCollection","metadata":{"schema_version":1,"status":"complete","stage1_sha256":j.sha(j.compact_json_bytes(raw)),"feature_count":1},"features":[{"properties":{"station_id":"alpha","exit_id":"A","label":"A"},"geometry":{"type":"Point","coordinates":[103.8,1.3]}}]})
        assets={"stage1-stations.json":raw,"stage2-exits.geojson":geo};manifest=j.canonical({"service_date":"2026-12-02"})
        nodes,_=j.rail_nodes(manifest,assets,gtfs);self.assertEqual(len(nodes),2)
        with self.assertRaisesRegex(j.BuildError,"physical network"):j.rail_nodes(manifest,assets,gtfs+b"new")
        # Add a manifest-bound fingerprint for forward compatibility. Same
        # physical network in a differently packaged timetable is accepted.
        inventory=json.loads(raw);inventory["gtfs"]["network_fingerprint"]=j.fingerprint_archive(gtfs)
        compatible_raw=j.canonical(inventory);compatible_geo=json.loads(geo);compatible_geo["metadata"]["stage1_sha256"]=j.sha(j.compact_json_bytes(compatible_raw))
        self.assertEqual(j.rail_nodes(manifest,{"stage1-stations.json":compatible_raw,"stage2-exits.geojson":j.canonical(compatible_geo)},gtfs+b"new")[0],nodes)
        broken=json.loads(geo);broken["metadata"]["stage1_sha256"]="bad"
        with self.assertRaisesRegex(j.BuildError,"lineage"):j.rail_nodes(manifest,{**assets,"stage2-exits.geojson":j.canonical(broken)},gtfs)

    def test_otp_startup_uses_query_not_log_and_reports_failures(self):
        class Process:
            def __init__(self, code=None): self.code = code
            def poll(self): return self.code
        with tempfile.TemporaryDirectory() as d:
            log=pathlib.Path(d)/"otp.log";log.write_text("building street graph\n")
            elapsed=[0];calls=[]
            def probe(port, ids):
                calls.append((port,ids));return len(calls)==3
            def sleep(seconds):elapsed[0]+=seconds
            j.wait_for_otp(Process(),log,19121,{"1:A"},60,probe=probe,clock=lambda:elapsed[0],sleep=sleep)
            self.assertEqual(len(calls),3);self.assertEqual(elapsed[0],10)
            with patch("builtins.print") as printed:
                with self.assertRaisesRegex(j.BuildError,"code 17"):
                    j.wait_for_otp(Process(17),log,19121,{"1:A"},60,probe=probe,clock=lambda:elapsed[0],sleep=sleep)
                self.assertIn("building street graph",str(printed.call_args_list))
            with patch("builtins.print") as printed:
                with self.assertRaisesRegex(j.BuildError,"within 60s"):
                    j.wait_for_otp(Process(),log,19121,{"1:A"},60,probe=lambda *_:False,clock=lambda:elapsed[0],sleep=sleep)
                self.assertIn("building street graph",str(printed.call_args_list))
            log.write_bytes(b"x"*20000+b"last line")
            self.assertLessEqual(len(j.log_tail(log).encode()),16384);self.assertTrue(j.log_tail(log).endswith("last line"))
    def test_otp_readiness_checks_boarding_ids(self):
        class Response:
            def __init__(self,payload):self.payload=j.canonical(payload)
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def read(self,limit):return self.payload
        with patch("urllib.request.urlopen",return_value=Response({"data":{"stops":[{"gtfsId":"1:A"}]}})):
            self.assertTrue(j.otp_ready(19121,{"1:A"}))
            with self.assertRaisesRegex(j.BuildError,"expected boarding IDs missing"):j.otp_ready(19121,{"1:B"})
        with patch("urllib.request.urlopen",side_effect=OSError("not ready")):
            self.assertFalse(j.otp_ready(19121,{"1:A"}))

    def test_validate_ew4_concourse_minimum_and_cross_platform_control(self):
        with tempfile.TemporaryDirectory() as d:
            path=pathlib.Path(d)
            nodes=[dict(id='platform:tanah-merah/'+stop,kind='platform',station='tanah-merah',
                        stopID=stop,coordinate=[1.3,103.8]) for stop in ['CG_A','CG_B','EW4_A','EW4_B']]
            inputs=dict(walkingRadiusMetres=500,sampleLimit=0,historicalRailArchive=True,stationTimingModel=j.station_timing.MODEL)
            edges=[]
            for a,b in j.pairs(nodes,500):
                separate={a,b} in ({0,2},{1,2})
                edges.append([a,b,36,150 if separate else 60,None,None,
                              dict(kind='transfer',floorTransitions=2 if separate else 0,
                                   spreadSeconds=50 if separate else 60,horizontalSeparationMetres=0)])
            def validate():
                assets={}
                for name,value in [('nodes.json',nodes),('bus-running-times.json',dict(schemaVersion=1,routes=[])),
                                   ('transfer-costs.json',dict(schemaVersion=1,basis=j.station_timing.BASIS,edges=edges))]:
                    raw=j.canonical(value);(path/name).write_bytes(raw);assets[name]=dict(bytes=len(raw),sha256=j.sha(raw))
                coverage=dict(nodes=4,walkingPairs=12,walkingEdges=12,unavailableWalking={},busTiming={},stationTiming={'transfer':12})
                manifest=dict(schemaVersion=1,inputs=inputs,generationID=j.sha(j.canonical(inputs)),
                              publicationCandidate=False,assets=assets,coverage=coverage)
                (path/'manifest.json').write_bytes(j.canonical(manifest))
                j.validate_directory(path)
            validate()
            row=next(e for e in edges if e[:2]==[0,2])
            row[3]=120
            with self.assertRaisesRegex(j.BuildError,'formula mismatch'):validate()
            row[3]=150;row[6]['floorTransitions']=0
            with self.assertRaisesRegex(j.BuildError,'EW4 concourse'):validate()
            row[6]['floorTransitions']=2
            next(e for e in edges if e[:2]==[3,0])[3]=150
            with self.assertRaisesRegex(j.BuildError,'formula mismatch'):validate()

    def test_manifest_hash_coverage_and_candidate_gate(self):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d);inputs={"walkingRadiusMetres":500,"sampleLimit":1,"historicalRailArchive":True,"stationTimingModel":j.station_timing.MODEL}
            nodes=[{"id":"bus:10001","kind":"bus","stopCode":"10001","coordinate":[1.3,103.8]}, {"id":"bus:10002","kind":"bus","stopCode":"10002","coordinate":[1.301,103.8]}]
            bus={"schemaVersion":1,"routes":[{"route":"X:10:1","calls":[[1,"10001"],[2,"10002"]],"days":{"WD":[[60,60,"firstLast"]],"SAT":[None],"SUN":[None]}}]}
            payload={"nodes.json":nodes,"transfer-costs.json":{"schemaVersion":1,"basis":j.station_timing.BASIS,"edges":[[0,1,120,120,0,0]]},"bus-running-times.json":bus}
            files={}
            for k,v in payload.items():raw=j.canonical(v);(p/k).write_bytes(raw);files[k]={"bytes":len(raw),"sha256":j.sha(raw)}
            m={"schemaVersion":1,"inputs":inputs,"generationID":j.sha(j.canonical(inputs)),"publicationCandidate":False,"assets":files,"coverage":{"nodes":2,"walkingPairs":1,"walkingEdges":1,"unavailableWalking":{},"busTiming":{"WD/firstLast":1,"SAT/unavailable":1,"SUN/unavailable":1}}}
            def write_manifest(): (p/"manifest.json").write_bytes(j.canonical(m))
            write_manifest();self.assertEqual(j.validate_directory(p)["publicationCandidate"],False)
            # Same two valid identities, but the reverse edge was not sampled.
            transfer=p/"transfer-costs.json";original=transfer.read_bytes()
            reversed_edge=j.canonical({"schemaVersion":1,"basis":j.station_timing.BASIS,"edges":[[1,0,120,120,0,0]]})
            transfer.write_bytes(reversed_edge);files[transfer.name]={"bytes":len(reversed_edge),"sha256":j.sha(reversed_edge)};write_manifest()
            with self.assertRaisesRegex(j.BuildError,"outside directed candidate domain"):j.validate_directory(p)
            transfer.write_bytes(original);files[transfer.name]={"bytes":len(original),"sha256":j.sha(original)};write_manifest()
            bad=dict(m,publicationCandidate=True);(p/"manifest.json").write_bytes(j.canonical(bad))
            with self.assertRaisesRegex(j.BuildError,"publication provenance"):j.validate_directory(p)
            # A truncated full candidate cannot relabel its sample as exhaustive.
            inputs.update(sampleLimit=0,historicalRailArchive=False)
            m.update(generationID=j.sha(j.canonical(inputs)),publicationCandidate=True)
            write_manifest()
            with self.assertRaisesRegex(j.BuildError,"edge count mismatch"):j.validate_directory(p)
            m["coverage"].update(walkingPairs=2,unavailableWalking={"noPath":1},nodeKinds={"bus":2},walkingByDirection={"bus->bus":{"candidates":2,"accepted":1}},busRoutePatterns=1)
            write_manifest();self.assertTrue(j.validate_directory(p)["publicationCandidate"])
            report=j.review_directory(p)
            self.assertEqual(report["walkingByDirection"],m["coverage"]["walkingByDirection"])
            self.assertEqual(report["nodesWithoutWalkingConnections"],{"bus":{"noIncoming":1,"noOutgoing":1}})
            self.assertEqual(report["busByDay"]["WD"]["medianSeconds"],60)
            self.assertEqual(report["busByDay"]["SAT"]["supported"],0)
            prior=p/"previous.json";prior.write_bytes(j.canonical(m))
            self.assertIn("previousCoverage",j.review_directory(p,prior))
            old=json.loads(prior.read_bytes());old["coverage"]["walkingByDirection"]["bus->bus"]["accepted"]=2
            prior.write_bytes(j.canonical(old))
            with self.assertRaisesRegex(j.BuildError,"bus->bus walks"):j.review_directory(p,prior)
            m["coverage"]["unavailableWalking"]={"noPath":2,"invalidPath":-1};write_manifest()
            with self.assertRaisesRegex(j.BuildError,"invalid walking failure counts"):j.validate_directory(p)
            m["coverage"]["unavailableWalking"]={"noPath":1};m["coverage"]["walkingByDirection"]["bus->bus"]["accepted"]=0;write_manifest()
            with self.assertRaisesRegex(j.BuildError,"directional walking coverage mismatch"):j.validate_directory(p)
            m["coverage"]["walkingByDirection"]["bus->bus"]["accepted"]=1;write_manifest();(p/"nodes.json").write_bytes(b"[]")
            with self.assertRaises(j.BuildError):j.validate_directory(p)


if __name__ == "__main__":unittest.main()
