#!/usr/bin/env python3
"""Build source-bound, *modelled* public Journey preprocessing data. No passenger data."""
from __future__ import annotations

import argparse
import collections
import concurrent.futures
import csv
import datetime as dt
import hashlib
import http.client
import io
import json
import math
import os
import pathlib
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import rail_window
from rail_network import binding_for_reference, fingerprint_archive, fingerprint_valid, LEGACY_BINDINGS
import station_timing
import bus_reference

BROKER = "https://oculis-bus.oculis-dev.workers.dev"
RAIL_REPO = "Oculis-Navigate/SG-Rail-Data"
RAIL_LATEST = f"https://api.github.com/repos/{RAIL_REPO}/releases/latest"
# Consume the build-only variable before the native CLI starts Java or Swift.
# Never pick up a developer's ambient gh credentials.
_RELEASE_TOKEN = os.environ.pop('JOURNEY_RELEASE_TOKEN', '')
OSM_URL = "https://download.bbbike.org/osm/bbbike/Singapore/Singapore.osm.pbf"
# OTP 2.8.x can stall expanding turn restrictions (upstream #6896, fixed by #6908).
OTP_VERSION = "2.9.0"
OTP_URL = f"https://repo.maven.apache.org/maven2/org/opentripplanner/otp-shaded/{OTP_VERSION}/otp-shaded-{OTP_VERSION}.jar"
OTP_SHA = "6bcd699f9a5d3f4f1ef213aa9a629ac2e808fb771fef3ba137df6c8e56f6b9ff"
CONFIG = {"gtfsDefaults": {"blockBasedInterlining": False}}
SCHEMA = 1
SGT = dt.timezone(dt.timedelta(hours=8))
ASSETS = ("nodes.json", "transfer-costs.json", "bus-running-times.json")


class BuildError(Exception):
    pass


def require(ok, message):
    if not ok:
        raise BuildError(message)


def canonical(obj):
    return (json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


class PublicRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, allowed):
        self.allowed = allowed

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urllib.parse.urlsplit(newurl)
        require(u.scheme == "https" and u.hostname in self.allowed and not u.username and not u.password and u.port in (None, 443), "unexpected redirect origin")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def is_release_lookup(url):
    if url in (RAIL_LATEST, bus_reference.API + 'latest'):
        return True
    prefix = bus_reference.API + 'tags/'
    return url.startswith(prefix) and bus_reference.TAG.fullmatch(url[len(prefix):]) is not None


def release_http_error(error, backoff):
    """Return a safe diagnostic and retry delay. Never log response bodies or headers."""
    code, headers = error.code, error.headers or {}
    retry = headers.get('Retry-After')
    exhausted = headers.get('X-RateLimit-Remaining') == '0'
    limited = code == 429 or (code == 403 and (retry is not None or exhausted))
    if code == 403 and not limited:
        # GitHub can report a limit without a Retry-After header.
        try:
            message = error.read(4096).lower()
            limited = b'secondary rate limit' in message or b'api rate limit exceeded' in message
        except (OSError, http.client.HTTPException):
            pass
    if limited:
        reason = 'GitHub rate limit'
    elif code in (408, 500, 502, 503, 504):
        reason = 'transient GitHub API error'
    elif code in (401, 403):
        return 'GitHub access denied; check token permissions or policy', None
    else:
        return 'GitHub release lookup failed', None
    # Honour both GitHub limits when present. Without either, wait at least
    # a minute for secondary throttling rather than immediately retrying.
    waits = []
    if retry is not None:
        if not re.fullmatch(r'[0-9]{1,12}', retry):
            return reason + '; invalid Retry-After', None
        waits.append(int(retry))
    reset = headers.get('X-RateLimit-Reset', '')
    if exhausted and re.fullmatch(r'[0-9]{1,12}', reset):
        waits.append(int(reset) - int(time.time()) + 1)
    return reason, max(1, max(waits, default=60 if limited else backoff))


def get(url, limit, redirects=()):
    u = urllib.parse.urlsplit(url)
    require(u.scheme == "https" and not u.username and not u.password and u.port in (None, 443), "invalid public source URL")
    lookup = is_release_lookup(url)
    opener = urllib.request.build_opener(PublicRedirect(set() if lookup else set(redirects)))
    source = f'source {u.hostname}{u.path}'
    if lookup:
        source += ' (authenticated)' if _RELEASE_TOKEN else ' (anonymous)'
    attempts = 3 if lookup else 1
    for attempt in range(attempts):
        req = urllib.request.Request(url, headers={"User-Agent": "SG-Journey-Data/1.0 (Oculis public transit build)"})
        if lookup and _RELEASE_TOKEN:
            req.add_unredirected_header('Authorization', 'Bearer ' + _RELEASE_TOKEN)
        delay = 2 ** attempt
        try:
            with opener.open(req, timeout=45) as response:
                require(response.status == 200, "non-success source response")
                raw = response.read(limit + 1)
                require(len(raw) <= limit, "source byte limit exceeded")
                return raw, response.headers
        except urllib.error.HTTPError as error:
            with error:
                failure = f'HTTP {error.code}'
                if lookup:
                    reason, delay = release_http_error(error, delay)
                    failure += ': ' + reason
        except (OSError, http.client.HTTPException):
            failure = 'unavailable'
        if delay is not None and delay > 60:
            failure += f'; requested wait {delay}s exceeds 60s budget'
            delay = None
        if delay is None or attempt + 1 == attempts:
            raise BuildError(f'{source}: {failure}; retain previous generation')
        print(f'{source}: {failure}; retrying in {delay}s ({attempt + 2}/{attempts})', flush=True)
        time.sleep(delay)


def bus_release(pinned=None):
    tag, manifest, rows = bus_reference.load(get, pinned)
    bus, grouped, profiles = bus_snapshot(rows['stops'], rows['calls'], rows['services'])
    require(bus_routing_fingerprint(bus) == manifest['busRoutingFingerprint'], 'Bus release routing fingerprint mismatch')
    return tag, manifest, bus, grouped, profiles


def stopcode(code):
    return isinstance(code, str) and bool(re.fullmatch(r"[0-9]{5}", code))


def routekey(row):
    op, svc, direction = row.get("Operator"), row.get("ServiceNo"), row.get("Direction")
    require(all(isinstance(v,str) and re.fullmatch(r"[A-Za-z0-9]{1,20}",v) for v in (op,svc)) and type(direction) is int and direction in (1,2), "invalid route identity")
    return f"{op}:{svc}:{direction}"


def coord(lat, lon):
    require(type(lat) in (int,float) and type(lon) in (int,float) and 1 <= lat < 2 and 103 <= lon < 105, "invalid Singapore coordinate")
    return [lat,lon]


def bus_snapshot(stops, calls, services):
    """Stable semantic source digest (distinct from native cache download identity)."""
    seen = set()
    for s in stops:
        require(stopcode(s.get("BusStopCode")) and s["BusStopCode"] not in seen and isinstance(s.get("Description"),str) and s["Description"], "duplicate/invalid Bus stop")
        seen.add(s["BusStopCode"])
        coord(s.get("Latitude"),s.get("Longitude"))
    profile = {}
    for p in services:
        key = routekey(p)
        require(key not in profile, "duplicate Bus profile")
        profile[key] = p
    grouped = collections.defaultdict(list)
    identities = set()
    for c in calls:
        key,seq,stop = routekey(c),c.get("StopSequence"),c.get("BusStopCode")
        require(key in profile and stop in seen and type(seq) is int and 1 <= seq <= 1000 and (key,seq) not in identities, "invalid Bus call/foreign key")
        identities.add((key,seq)); grouped[key].append(c)
        value=c.get("Distance")
        require(value is None or (type(value) in (int,float) and math.isfinite(value) and 0 <= value <= 1000), "invalid cumulative distance")
    require(stops and grouped and profile, "empty Bus reference")
    data = {"stops":sorted(stops,key=lambda s:s["BusStopCode"]),"calls":sorted(calls,key=lambda c:(routekey(c),c["StopSequence"])),"services":sorted(services,key=routekey)}
    for rows in grouped.values(): rows.sort(key=lambda c:c["StopSequence"])
    return data, grouped, profile


def bus_routing_fingerprint(bus):
    """Cross-language, routing-relevant identity (not fetch time or display text).

    Length-prefixed UTF-8 fields; numbers are IEEE-754 binary64 big-endian hex.
    Missing/empty hours and frequency both mean unavailable in native routing.
    """
    algorithm = "bus-routing-v1"
    def record(kind, fields):
        values = [(v or "").encode("utf-8") for v in fields]
        return kind.encode() + b"".join(str(len(v)).encode()+b":"+v for v in values)+b"\n"
    def number(value):return "" if value is None else struct.pack(">d",float(value) or 0.0).hex()
    stops = [record("S",[s["BusStopCode"],number(s["Latitude"]),number(s["Longitude"])]) for s in bus["stops"]]
    calls = [record("C",[routekey(c),str(c["StopSequence"]),c["BusStopCode"],number(c.get("Distance"))]+[c.get(day+"_"+part) for day in ("WD","SAT","SUN") for part in ("FirstBus","LastBus")]) for c in bus["calls"]]
    profiles = [record("P",[routekey(p)]+[p.get(k) for k in ("OriginCode","DestinationCode","AM_Peak_Freq","AM_Offpeak_Freq","PM_Peak_Freq","PM_Offpeak_Freq")]) for p in bus["services"]]
    digest=hashlib.sha256((algorithm+"\n").encode())
    for group in (stops,calls,profiles):
        for row in sorted(group):digest.update(row)
    return algorithm+":"+digest.hexdigest()


def minute(text):
    if text == "2400": return 1440
    if not isinstance(text,str) or not re.fullmatch(r"[0-9]{4}",text): return None
    h,m = int(text[:2]),int(text[2:])
    if h>=24 or m>=60: return None
    n=h*60+m
    return n+(1440 if n<240 else 0)


def window(call,day):
    a,b=(minute(call.get(day+"_"+x)) for x in ("FirstBus","LastBus"))
    return (a,b) if a is not None and b is not None and a<=b else None


def distance(calls):
    ds=[c.get("Distance") for c in calls]
    if len(ds)<2 or any(d is None for d in ds) or ds[-1]<=ds[0]:return None
    if any(a["StopSequence"]+1!=b["StopSequence"] or x>y for a,b,x,y in zip(calls,calls[1:],ds,ds[1:])):return None
    return ds[-1]-ds[0]


def clocks(calls, day):
    km=distance(calls)
    if km is None:return []
    out=[]
    for column in ("FirstBus","LastBus"):
        values=[minute(c.get(day+"_"+column)) for c in calls]
        if any(v is None for v in values) or any(a>b for a,b in zip(values,values[1:])):continue
        seconds=(values[-1]-values[0])*60
        if 0<seconds<=10800 and 1<=km*3600/seconds<=90:out.append(seconds)
    return out


def running(rows,i,j,day,speeds):
    km=distance(rows[i:j+1])
    if km is None:return None
    values=clocks(rows[i:j+1],day)
    if values:
        sec=sum(values)//len(values)
        return [sec,max(60,(max(values)-min(values))//2,sec//(2 if len(values)==1 else 4)),"firstLast" if len(values)==2 else "singleClock"]
    for expansion in range(1,5):
        for left in range(max(0,i-expansion),i+1):
            right=j+expansion-(i-left)
            if right>=len(rows):continue
            block=rows[left:right+1]; full=distance(block); times=clocks(block,day)
            if full is not None and full>=km and times:
                sec=max(1,math.floor(sum(times)/len(times)*km/full+0.5))
                return [sec,max(60,sec//2),"neighbouringInterval"]
    if len(speeds)<3:return None
    sec=max(1,math.floor(km*3600/speeds[len(speeds)//2]+0.5))
    return [sec,max(120,sec//2),"routeSpeed"] if sec<=10800 else None


def bus_priors(grouped, profiles):
    """Adjacent route-call priors by day. Missing operating windows remain missing.

    Same formulas as the reviewed J4 baseline, but an additive adjacent model is
    not equivalent to an arbitrary endpoint estimate; final route retiming is required.
    """
    routes=[];counts=collections.Counter()
    for key,rows in sorted(grouped.items()):
        require(key in profiles,"missing service profile");edges=[]
        for day in ("WD","SAT","SUN"):
            speeds=[]
            for a,b in zip(rows,rows[1:]):
                km=distance([a,b]); values=clocks([a,b],day)
                if km is not None and km>=0.1 and values:speeds.append(km*3600*len(values)/sum(values))
            speeds.sort();timings=[]
            for i,c in enumerate(rows[:-1]):
                estimate=running(rows,i,i+1,day,speeds) if window(c,day) and window(rows[i+1],day) else None
                timings.append(estimate);counts[day+"/"+(estimate[2] if estimate else "unavailable")]+=1
            edges.append(timings)
        routes.append({"route":key,"calls":[[c["StopSequence"],c["BusStopCode"]] for c in rows],"days":dict(zip(("WD","SAT","SUN"),edges))})
    return {"schemaVersion":SCHEMA,"basis":"modelled-adjacent-running-time-not-schedule","routes":routes},dict(counts)


def compact_json_bytes(raw):
    # SG-Rail-Data canonical lineage strips only insignificant JSON whitespace.
    return re.sub(rb'"(?:[^"\\]|\\.)*"|[ \t\r\n]+',lambda m:m[0] if m[0].startswith(b'"') else b'',raw)


def rail_asset(tag, name, limit):
    url = f'https://github.com/{RAIL_REPO}/releases/download/{tag}/{name}'
    hosts = ('release-assets.githubusercontent.com', 'objects.githubusercontent.com', 'github.com')
    return get(url, limit, hosts)[0]


def latest_rail_manifest(expected_sha=None):
    # A pin asserts what latest must still be; it never selects a stale tag.
    if expected_sha is not None:
        require(isinstance(expected_sha, str) and re.fullmatch('[0-9a-f]{64}', expected_sha),
                'invalid Rail manifest SHA256')
    data,_=get(RAIL_LATEST,512*1024)
    release=json.loads(data);tag=release.get("tag_name","")
    require(re.fullmatch(r"data-v[0-9]{4}\.[0-9]{2}\.[0-9]{2}\.[0-9]+",tag) and not release.get("draft") and not release.get("prerelease"),"unapproved rail release")
    manifest_raw = rail_asset(tag, 'manifest.json', 128*1024)
    require(tag == 'data-v' + json.loads(manifest_raw)['version'], 'rail release version mismatch')
    require(expected_sha is None or sha(manifest_raw)==expected_sha,
            'latest Rail manifest differs from pin; qualify the current release again')
    return tag, manifest_raw


def rail_release(expected_sha=None):
    tag, manifest_raw = latest_rail_manifest(expected_sha)
    manifest=json.loads(manifest_raw)
    assets={}
    for name in ("stage1-stations.json","stage2-exits.geojson"):
        raw = rail_asset(tag, name, 8*1024*1024)
        require(sha(raw)==manifest["asset_sha256"][name],"rail asset digest mismatch")
        assets[name]=raw
    return tag,manifest_raw,assets


def prepare_rail(manifest_raw, assets, archive, day):
    inventory = json.loads(assets['stage1-stations.json'])
    source = inventory['gtfs']
    expected = source.get('network_fingerprint') or LEGACY_BINDINGS.get(source.get('source_zip_sha256'))
    gtfs, window = rail_window.select(archive, inventory, json.loads(manifest_raw), expected, day)
    nodes, service_date = rail_nodes(manifest_raw, assets, gtfs)
    return gtfs, nodes, service_date, window


def rail_nodes(manifest_raw, assets, gtfs):
    manifest=json.loads(manifest_raw);raw=assets["stage1-stations.json"];inventory=json.loads(raw);geo=json.loads(assets["stage2-exits.geojson"])
    require(inventory.get("schema_version")==1 and inventory.get("publication_allowed") is True and inventory.get("status")=="complete" and inventory["gtfs"]["service_date"]==manifest["service_date"],"rail inventory not approved")
    reviewed_sha = inventory["gtfs"].get("source_zip_sha256")
    legacy = LEGACY_BINDINGS.get(reviewed_sha)
    expected = inventory["gtfs"].get("network_fingerprint") or legacy
    network = binding_for_reference(reviewed_sha, expected, fingerprint_archive(gtfs))
    require(expected is None or (fingerprint_valid(expected) and (legacy is None or legacy==expected)),"invalid reviewed network fingerprint")
    require(network==expected if expected is not None else reviewed_sha==sha(gtfs),"GTFS physical network differs from reviewed SG-Rail-Data aliases; retain last compatible generation")
    meta=geo["metadata"]
    require(geo["type"]=="FeatureCollection" and meta["schema_version"]==1 and meta["status"]=="complete" and meta["stage1_sha256"]==sha(compact_json_bytes(raw)) and meta["feature_count"]==len(geo["features"]),"station/entrance lineage mismatch")
    exits={};aliases={}
    for station in inventory["stations"]:
        sid=station["id"]
        for e in station["exits"]:
            key=(sid,e["id"]);require(key not in exits,"duplicate exit");exits[key]=e
        for m in station["gtfs_matches"]:
            for stop in m["child_stop_ids"]:
                require(aliases.get(stop,sid)==sid,"ambiguous GTFS boarding identity");aliases[stop]=sid
    nodes=[];seen=set()
    for f in geo["features"]:
        p=f["properties"];key=(p["station_id"],p["exit_id"]);require(key in exits and key not in seen and exits[key]["label"]==p["label"] and f["geometry"]["type"]=="Point","invalid entrance join")
        seen.add(key);e=exits[key];lon,lat=f["geometry"]["coordinates"]
        if e["operating_status"]!="source_reported_closed":
            nodes.append({"id":f"entrance:{key[0]}/{key[1]}","kind":"entrance","station":key[0],"exit":key[1],"coordinate":coord(lat,lon),"hours":e["operating_hours"]})
    require(seen==set(exits),"incomplete entrance generation")
    with zipfile.ZipFile(io.BytesIO(gtfs)) as z:
        require(len(z.infolist())<=32 and sum(f.file_size for f in z.infolist())<=128*1024*1024,"GTFS archive limit")
        with z.open("stops.txt") as f:
            rows=list(csv.DictReader(io.TextIOWrapper(f,encoding="utf-8-sig")))
    used=set()
    for s in rows:
        if s.get("location_type")!="0" or s["stop_id"] not in aliases:continue
        sid=aliases[s["stop_id"]];require(s["stop_id"] not in used,"duplicate GTFS stop");used.add(s["stop_id"])
        nodes.append({"id":f"platform:{sid}/{s['stop_id']}","kind":"platform","station":sid,"stopID":s["stop_id"],"coordinate":coord(float(s["stop_lat"]),float(s["stop_lon"]))})
    require(used==set(aliases),"published boarding joins missing from GTFS")
    return nodes,manifest["service_date"]


def metres(a,b):
    # Haversine bound, not a walk estimate.
    x,y=map(math.radians,a);u,v=map(math.radians,b)
    k=math.sin((u-x)/2)**2+math.cos(x)*math.cos(u)*math.sin((v-y)/2)**2
    return 12742000*math.asin(min(1,math.sqrt(k)))


def pairs(nodes,radius):
    # Grid only rejects geographically impossible outdoor pairs. Rail paths
    # must go through named entrance identities; no bus->platform shortcut.
    cells=collections.defaultdict(list);station=collections.defaultdict(list)
    step=radius/120000
    def cell(n):return tuple(math.floor(v/step) for v in n["coordinate"])
    for i,n in enumerate(nodes):
        if n["kind"]!="platform":cells[cell(n)].append(i)
        if n.get("station"):station[n["station"]].append(i)
    for i,n in enumerate(nodes):
        if n["kind"]!="platform":
            x,y=cell(n)
            for dx in range(-2,3):
                for dy in range(-2,3):
                    for j in cells.get((x+dx,y+dy),[]):
                        m=nodes[j]
                        if i!=j and (n["kind"]=="bus" or m["kind"]=="bus") and metres(n["coordinate"],m["coordinate"])<=radius:yield i,j
        for j in station.get(n.get("station"),[]):
            if i!=j and (n["kind"]=="platform" or nodes[j]["kind"]=="platform"):yield i,j


def candidate_pairs(nodes, radius, sample_limit=0):
    candidates = list(pairs(nodes, radius))
    require(len(candidates) == len(set(candidates)), "duplicate transfer pair")
    if sample_limit:
        total = len(candidates)
        count = min(total, sample_limit)
        candidates = [candidates[i * total // count] for i in range(count)]
    return candidates


def walking_coverage(nodes, domain, edges):
    def kind(a,b):return nodes[a]["kind"]+"->"+nodes[b]["kind"]
    opportunities=collections.Counter(kind(a,b) for a,b in domain)
    available=collections.Counter(kind(a,b) for a,b,*_ in edges)
    return {k:{"candidates":v,"accepted":available[k]} for k,v in sorted(opportunities.items())}


Q="""query($a:PlanLabeledLocationInput!,$b:PlanLabeledLocationInput!,$d:PlanDateTimeInput!){planConnection(origin:$a,destination:$b,dateTime:$d,modes:{directOnly:true,direct:[WALK]},first:1){routingErrors{code} edges{node{legs{mode distance duration startTime endTime from{lat lon stop{gtfsId}} to{lat lon stop{gtfsId}} legGeometry{points}}}}}}"""


def polyline(text):
    require(isinstance(text,str) and 4<=len(text)<=100000,"invalid geometry")
    index=0;previous=[0,0];points=[]
    while index<len(text):
        for i in range(2):
            value=0;shift=0
            while True:
                require(index<len(text) and shift<=25,"invalid geometry")
                byte=ord(text[index])-63;index+=1;require(0<=byte<=63,"invalid geometry")
                value|=(byte&31)<<shift
                if byte<32:break
                shift+=5
            previous[i]+=~(value>>1) if value&1 else value>>1
        p=coord(previous[0]/1e5,previous[1]/1e5);points.append(p);require(len(points)<=10000,"geometry limit")
    require(len(points)>=2 and any(p!=points[0] for p in points),"degenerate geometry")
    return points


def decode_walk(result, a, b, when, radius):
    require(not result.get("errors") and isinstance((result.get("data") or {}).get("planConnection"),dict),"OTP query failed")
    plan=result["data"]["planConnection"];edges=plan.get("edges")
    require(isinstance(edges,list) and len(edges)<=1,"OTP result shape")
    if not edges:return None,"noPath"
    try:
        legs=edges[0]["node"]["legs"]
        require(len(legs)==1 and legs[0]["mode"]=="WALK","unsupportedShape")
        l=legs[0];d,s=l["distance"],l["duration"]
        require(math.isfinite(d) and math.isfinite(s) and 0<d<=100000 and 0<s<=86400 and abs((l["endTime"]-l["startTime"])/1000-s)<=1 and abs(l["startTime"]/1000-when.timestamp())<=1,"invalidPath")
        for end,n in ((l["from"],a),(l["to"],b)):
            require(metres(coord(end["lat"],end["lon"]),n["coordinate"])<=30,"endpointMismatch")
            require((end.get("stop") or {}).get("gtfsId")== ("1:"+n["stopID"] if n["kind"]=="platform" else None),"endpointMismatch")
        points=polyline(l["legGeometry"]["points"]);snap_a=metres(a["coordinate"],points[0]);snap_b=metres(b["coordinate"],points[-1])
        require(snap_a<=30 and snap_b<=30,"endpointMismatch")
        if "bus" in (a["kind"],b["kind"]) and d>radius:return None,"overWalkingRadius"
        return [math.ceil(d),math.ceil(s),round(snap_a,2),round(snap_b,2)],None
    except (BuildError, KeyError, TypeError, ValueError) as e:
        reason=str(e) if isinstance(e,BuildError) and str(e) in ("unsupportedShape","invalidPath","endpointMismatch") else "invalidPath"
        return None,reason


def query_walk(port, a,b,when,radius,connection=None):
    def loc(n):
        lat,lon=n["coordinate"]
        return {"location": {"stopLocation":{"stopLocationId":"1:"+n["stopID"]}} if n["kind"]=="platform" else {"coordinate":{"latitude":lat,"longitude":lon}}}
    payload=canonical({"query":Q,"variables":{"a":loc(a),"b":loc(b),"d":{"earliestDeparture":when.isoformat()}}})
    headers={"Content-Type":"application/json","User-Agent":"SG-Journey-Data/1.0"}
    if connection is None:
        req=urllib.request.Request(f"http://127.0.0.1:{port}/otp/gtfs/v1",data=payload,headers=headers)
        with urllib.request.urlopen(req,timeout=30) as f:raw=f.read(2*1024*1024+1)
    else:
        connection.request("POST","/otp/gtfs/v1",body=payload,headers=headers)
        response=connection.getresponse();require(response.status==200,"OTP query failed");raw=response.read(2*1024*1024+1)
    require(len(raw)<=2*1024*1024,"OTP response limit")
    return decode_walk(json.loads(raw),a,b,when,radius)


def otp_ready(port, expected_stops):
    """Probe the actual graph, not a logger's startup message."""
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/otp/gtfs/v1",
        data=canonical({"query": "query { stops { gtfsId } }"}),
        headers={"Content-Type": "application/json", "User-Agent": "SG-Journey-Data/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            raw = response.read(512 * 1024 + 1)
    except (OSError, urllib.error.URLError):
        return False  # server has not started accepting queries yet
    require(len(raw) <= 512 * 1024, "OTP readiness response too large")
    result = json.loads(raw)
    require(not result.get("errors") and isinstance((result.get("data") or {}).get("stops"), list),
            "OTP readiness GraphQL response was invalid")
    actual = {row.get("gtfsId") for row in result["data"]["stops"]}
    require(expected_stops <= actual, f"OTP ready but {len(expected_stops - actual)} expected boarding IDs missing")
    return True


def log_tail(path, maximum_bytes=16 * 1024):
    """Bounded diagnostic text; only the local public-source OTP build log."""
    with path.open("rb") as stream:
        stream.seek(0, 2)
        stream.seek(max(0, stream.tell() - maximum_bytes))
        return stream.read(maximum_bytes).decode("utf-8", errors="replace").strip()


def wait_for_otp(process, logfile, port, expected_stops, timeout_seconds,
                 *, probe=otp_ready, clock=time.monotonic, sleep=time.sleep):
    start = clock(); last_report = 0
    try:
        while True:
            elapsed = clock() - start
            code = process.poll()
            require(code is None, f"OTP exited during startup (code {code}, {elapsed:.0f}s)")
            require(elapsed < timeout_seconds, f"OTP did not become ready within {timeout_seconds}s")
            if probe(port, expected_stops):
                print(f"OTP graph ready after {clock() - start:.1f}s ({len(expected_stops)} expected boarding IDs)", flush=True)
                return
            if elapsed - last_report >= 60:
                print(f"Waiting for OTP: {elapsed:.0f}s; last build output:\n{log_tail(logfile, 2048)}", flush=True)
                last_report = elapsed
            sleep(min(5, max(0, timeout_seconds - (clock() - start))))
    except Exception:
        print("OTP startup diagnostic (last 16 KiB):\n" + (log_tail(logfile) or "(no output)"), flush=True)
        raise


def validate_directory(path):
    m=json.loads((path/"manifest.json").read_bytes());require(m["schemaVersion"]==SCHEMA,"schema mismatch")
    require(set(m["assets"])==set(ASSETS),"asset names")
    for name,meta in m["assets"].items():
        file=path/name;require(file.stat().st_size==meta["bytes"] and 0<meta["bytes"]<=32*1024*1024,"asset size")
        raw=file.read_bytes(); require(sha(raw)==meta["sha256"],"asset digest mismatch")
    nodes=json.loads((path/"nodes.json").read_bytes());require(0<len(nodes)<=20000 and len({n["id"] for n in nodes})==len(nodes)==m["coverage"]["nodes"],"duplicate/missing node")
    bus=set()
    for n in nodes:
        coord(*n["coordinate"])
        if n["kind"]=="bus": require(stopcode(n["stopCode"]) and n["id"]=="bus:"+n["stopCode"],"bus node identity");bus.add(n["stopCode"])
        elif n["kind"]=="platform": require(n["id"]=="platform:"+n["station"]+"/"+n["stopID"],"platform node identity")
        elif n["kind"]=="entrance": require(n["id"]=="entrance:"+n["station"]+"/"+n["exit"],"entrance node identity")
        else:raise BuildError("unknown node kind")
    x=json.loads((path/"transfer-costs.json").read_bytes());require(x["schemaVersion"]==SCHEMA,"transfer schema");seen=set()
    radius=m["inputs"]["walkingRadiusMetres"];require(radius in (300,500,800,1000),"walking radius")
    sample_limit=m["inputs"]["sampleLimit"]
    require(type(sample_limit) is int and sample_limit>=0 and type(m["inputs"]["historicalRailArchive"]) is bool,"invalid sample provenance")
    require([n["id"] for n in nodes]==sorted(n["id"] for n in nodes),"noncanonical node order")
    domain=set(candidate_pairs(nodes,radius,sample_limit))
    require(x.get("basis")==station_timing.BASIS and m["inputs"].get("stationTimingModel")==station_timing.MODEL,"unsupported station timing model")
    station_counts=collections.Counter()
    for row in x["edges"]:
        require(len(row) in (6,7),"bad transfer row length")
        a,b,d,s,sa,sb=row[:6]
        require(type(a) is int and type(b) is int and 0<=a<len(nodes) and 0<=b<len(nodes) and a!=b and (a,b) not in seen and type(d) is int and type(s) is int and 0<d<=100000 and 0<s<=86400,"bad transfer row")
        require((a,b) in domain,"transfer outside directed candidate domain")
        u,v=nodes[a],nodes[b]
        if "platform" in (u["kind"],v["kind"]):
            require(len(row)==7 and sa is None and sb is None,"indoor estimate cannot claim street-path snaps")
            info=row[6];kind=info["kind"];floors=info["floorTransitions"];spread=info["spreadSeconds"];horizontal=info["horizontalSeparationMetres"]
            allowed={"access"} if u["kind"]=="entrance" else {"egress"} if v["kind"]=="entrance" else {"transfer","unpaidTransfer"}
            require(kind in allowed and type(floors) is int and 0<=floors<=30 and type(spread) is int and 30<=spread<=86400 and type(horizontal) in (int,float) and abs(horizontal-metres(u["coordinate"],v["coordinate"]))<=.02,"invalid station estimate")
            separate=station_timing.reviewed_island_edge(u,v)
            require(not separate or (kind=='transfer' and floors==2),"invalid EW4 concourse transfer")
            require(d==max(station_timing.MODEL["minimumHorizontalMetres"],math.ceil(metres(u["coordinate"],v["coordinate"])))
                    and s==station_timing.duration_seconds(d,floors,kind,separate),"station timing formula mismatch")
            station_counts[kind]+=1
        else:require(len(row)==6 and d<=radius and type(sa) in (int,float) and type(sb) in (int,float) and 0<=sa<=30 and 0<=sb<=30,"invalid outdoor walking radius/snaps")
        seen.add((a,b))
    coverage=m["coverage"]
    unavailable=coverage["unavailableWalking"]
    require(set(unavailable)<={"noPath","endpointMismatch","invalidPath","unsupportedShape","overWalkingRadius","stationTimingUnavailable"} and all(type(n) is int and n>=0 for n in unavailable.values()),"invalid walking failure counts")
    require(0<len(seen)==coverage["walkingEdges"] and len(seen)+sum(unavailable.values())==coverage["walkingPairs"]==len(domain),"edge count mismatch")
    require(dict(station_counts)==coverage.get("stationTiming",{}),"station timing coverage mismatch")
    if "walkingByDirection" in coverage:
        require(coverage["walkingByDirection"]==walking_coverage(nodes,domain,x["edges"]),"directional walking coverage mismatch")
    if "nodeKinds" in coverage:
        require(coverage["nodeKinds"]==dict(collections.Counter(n["kind"] for n in nodes)),"node kind coverage mismatch")
    priors=json.loads((path/"bus-running-times.json").read_bytes());require(priors["schemaVersion"]==SCHEMA,"bus timing schema");routes=set();counts=collections.Counter()
    for r in priors["routes"]:
        require(isinstance(r["route"],str) and re.fullmatch(r"[A-Za-z0-9]{1,20}:[A-Za-z0-9]{1,20}:[12]",r["route"]) and r["route"] not in routes and len(r["calls"])>0 and set(r["days"])=={"WD","SAT","SUN"},"invalid timing route")
        routes.add(r["route"]);calls=r["calls"]
        require(all(type(seq) is int and 1<=seq<=1000 and stop in bus for seq,stop in calls) and all(a[0]<b[0] for a,b in zip(calls,calls[1:])),"invalid timing call")
        for day,rows in r["days"].items():
            require(len(rows)==len(calls)-1,"timing row count")
            for i,row in enumerate(rows):
                if row is None:counts[day+"/unavailable"]+=1;continue
                sec,spread,basis=row;require(calls[i][0]+1==calls[i+1][0] and type(sec) is int and 0<sec<=10800 and type(spread) is int and spread>0 and basis in ("firstLast","singleClock","neighbouringInterval","routeSpeed"),"invalid timing edge")
                counts[day+"/"+basis]+=1
    require(dict(counts)==coverage["busTiming"],"timing coverage mismatch")
    if "busRoutePatterns" in coverage:require(len(routes)==coverage["busRoutePatterns"],"bus route coverage mismatch")
    require(m["generationID"]==sha(canonical(m["inputs"])),"generation identity mismatch")
    require(m["publicationCandidate"]==(not m["inputs"]["sampleLimit"] and not m["inputs"]["historicalRailArchive"]),"publication provenance mismatch")
    return m


def review_directory(path, previous_manifest=None):
    """Summarize model coverage, not accessibility or legal approval."""
    m = validate_directory(path)
    nodes = json.loads((path/"nodes.json").read_bytes())
    edges = json.loads((path/"transfer-costs.json").read_bytes())["edges"]
    routes = json.loads((path/"bus-running-times.json").read_bytes())["routes"]
    domain = candidate_pairs(nodes,m["inputs"]["walkingRadiusMetres"],m["inputs"]["sampleLimit"])
    incoming={b for a,b,*_ in edges};outgoing={a for a,b,*_ in edges}
    def pct(values,p):
        x=sorted(values)
        return x[math.ceil(len(x)*p)-1] if x else None
    counts=collections.Counter(n["kind"] for n in nodes)
    walking=walking_coverage(nodes,domain,edges)
    missing={k:{"noIncoming":sum(i not in incoming for i,n in enumerate(nodes) if n["kind"]==k),"noOutgoing":sum(i not in outgoing for i,n in enumerate(nodes) if n["kind"]==k)} for k in sorted(counts)}
    bus={}
    for day in ("WD","SAT","SUN"):
        rows=[r for route in routes for r in route["days"][day]]
        durations=[r[0] for r in rows if r is not None]
        bus[day]={"segments":len(rows),"supported":len(durations),"medianSeconds":pct(durations,.5),"p95Seconds":pct(durations,.95),"maxSeconds":max(durations,default=None),"routesWithoutSupportedSegments":sum(not any(r is not None for r in route["days"][day]) for route in routes)}
    report={"generationID":m["generationID"],"nodeKinds":dict(counts),"walkingByDirection":walking,"nodesWithoutWalkingConnections":missing,"busRoutePatterns":len(routes),"busByDay":bus,"stationTiming":m["coverage"].get("stationTiming",{})}
    if previous_manifest is not None and m["publicationCandidate"]:
        previous=json.loads(previous_manifest.read_bytes())
        require(previous["schemaVersion"]==SCHEMA and previous["publicationCandidate"] is True and previous["inputs"]["walkingRadiusMetres"]==m["inputs"]["walkingRadiusMetres"],"previous generation not comparable; review required")
        old=previous["coverage"];new=m["coverage"]
        def day_supported(c,day):return sum(v for k,v in c["busTiming"].items() if k.startswith(day+"/") and k!=day+"/unavailable")
        # A coarse anomaly tripwire, not a target for forcing more paths.
        comparisons={k:(old[k],new[k]) for k in ("nodes","walkingPairs","walkingEdges")}
        comparisons.update({day+" supported bus segments":(day_supported(old,day),bus[day]["supported"]) for day in bus})
        comparisons.update({k+" nodes":(v,counts[k]) for k,v in old.get("nodeKinds",{}).items()})
        comparisons.update({k+" walks":(v["accepted"],walking.get(k,{}).get("accepted",0)) for k,v in old.get("walkingByDirection",{}).items()})
        if "busRoutePatterns" in old:comparisons["bus route patterns"]=(old["busRoutePatterns"],len(routes))
        report["previousCoverage"]={k:{"previous":a,"current":b} for k,(a,b) in comparisons.items()}
        require(all(b*10>=a*9 for a,b in comparisons.values()),"coverage dropped by more than 10%: "+", ".join(k for k,(a,b) in comparisons.items() if b*10<a*9)+"; review required, retain previous generation")
    return report


def build(args, *, native=None):
    require(not args.output.exists(),"output already exists; never overwrite a generation")
    if native is not None:require(not args.sample_pairs and args.rail_archive is None,"native candidate requires complete current sources")
    tag,manifest_raw,rail_assets=rail_release(getattr(args, 'rail_manifest_sha256', None))
    print('Verified SG-Rail-Data:', tag, sha(manifest_raw), flush=True)
    if args.rail_archive:
        gtfs=args.rail_archive.read_bytes()
    else:gtfs,_=get(BROKER+"/rail/schedule",16*1024*1024)
    # Fail cheaply on incompatible train inputs before acquiring the Bus pack/graph.
    rail_schedule_sha = sha(gtfs)  # Provenance is always the unmodified LTA ZIP.
    gtfs,rail,service_date,window = prepare_rail(manifest_raw,rail_assets,gtfs,rail_window.today())
    if window:
        print('Rail service window (Asia/Singapore):', window, flush=True)
    station_facts,boarding_options=station_timing.facts(json.loads(rail_assets["stage1-stations.json"]),gtfs)
    rail_source = json.loads(rail_assets['stage1-stations.json']).get('gtfs', {})
    observed = fingerprint_archive(gtfs)
    rail_network = binding_for_reference(rail_source.get('source_zip_sha256'), rail_source.get('network_fingerprint'), observed)
    if observed != rail_network:
        print('Verified TE label correction:', observed, 'bound to', rail_network, flush=True)
    # Geometry is stable across schedules. Use a reference noon within the
    # acquired feed's validity for any required graph build.
    with zipfile.ZipFile(io.BytesIO(gtfs)) as z:
        if "feed_info.txt" in z.namelist():
            info = next(csv.DictReader(io.TextIOWrapper(z.open("feed_info.txt"),encoding="utf-8-sig")))
            start = info.get("feed_start_date", "")
            if start: service_date = max(service_date, dt.datetime.strptime(start,"%Y%m%d").date().isoformat())
    rail_window.check_window(window, dt.date.fromisoformat(service_date))
    bus_tag, bus_meta, bus, grouped, profiles = bus_release(args.bus_tag)
    print('Verified SG-Bus-Data:', bus_tag, bus_meta['busRoutingFingerprint'], flush=True)
    buses=[{"id":"bus:"+s["BusStopCode"],"kind":"bus","stopCode":s["BusStopCode"],"coordinate":coord(s["Latitude"],s["Longitude"])} for s in bus["stops"]]
    nodes=sorted(buses+rail,key=lambda n:n["id"])
    priors,timing_counts=bus_priors(grouped,profiles)
    print(f"Inputs: {len(buses)} Bus stops, {len(grouped)} route patterns, {len(rail)} rail nodes",flush=True)
    with tempfile.TemporaryDirectory(prefix="sg-journey-build-") as name:
        work=pathlib.Path(name);graph=work/"graph";graph.mkdir()
        osm=args.osm.read_bytes() if args.osm else get(OSM_URL,100*1024*1024)[0]
        inputs={"builderSHA256":sha(pathlib.Path(__file__).read_bytes()+pathlib.Path(__file__).with_name("rail_network.py").read_bytes()+pathlib.Path(rail_window.__file__).read_bytes()+pathlib.Path(__file__).with_name("station_timing.py").read_bytes()+pathlib.Path(bus_reference.__file__).read_bytes()),"railRelease":tag,"railManifestSHA256":sha(manifest_raw),"railNetworkFingerprint":rail_network,"osmSHA256":sha(osm),"otpSHA256":OTP_SHA,"otpBuildConfigSHA256":sha(canonical(CONFIG)),"walkingRadiusMetres":args.radius,"sampleLimit":args.sample_pairs,"historicalRailArchive":args.rail_archive is not None}
        # The graph depends on routing facts, not a renamed stop or reacquisition.
        # Exact release provenance is still hashed into the source manifest below.
        inputs["busRoutingFingerprint"] = bus_meta['busRoutingFingerprint']
        if window:
            inputs['railServiceWindow'] = window
        inputs["stationTimingModel"]=station_timing.MODEL
        if native is not None:inputs["nativeWalkingBuilder"]=native.identity
        generation=sha(canonical(inputs))
        previous=(native.previous_source_generation if native is not None else json.loads(args.previous_manifest.read_bytes()).get("generationID") if args.previous_manifest else None)
        if previous==generation:
            print("UNCHANGED: no new generation",flush=True);return
        jar=args.otp_jar.read_bytes() if args.otp_jar else get(OTP_URL,200*1024*1024)[0]
        require(sha(jar)==OTP_SHA,"OTP JAR digest mismatch")
        (work/"otp.jar").write_bytes(jar);(graph/"singapore.osm.pbf").write_bytes(osm);(graph/"rail.gtfs.zip").write_bytes(gtfs);(graph/"build-config.json").write_bytes(canonical(CONFIG))
        del jar,osm,gtfs
        # Refuse an occupied port rather than accidentally querying another graph.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reservation:
            reservation.bind(("127.0.0.1", args.port))
        expected_stops = {"1:" + n["stopID"] for n in nodes if n["kind"] == "platform"}
        require(expected_stops, "no reviewed boarding stops to verify")
        logfile=work/"otp.log"
        with logfile.open("wb") as log:
            process=subprocess.Popen([args.java,"-XX:ActiveProcessorCount=4","-Xmx4G","-jar",str(work/"otp.jar"),"--build","--save","--serve","--bindAddress","127.0.0.1","--port",str(args.port),str(graph)],stdout=log,stderr=subprocess.STDOUT)
            try:
                wait_for_otp(process, logfile, args.port, expected_stops, args.startup_timeout)
                when=dt.datetime.fromisoformat(service_date+"T12:00:00+08:00")
                candidates=candidate_pairs(nodes,args.radius,args.sample_pairs)
                print(f"Walking: {len(candidates)} directed candidate pairs",flush=True)
                accepted=[];failures=collections.Counter()
                def solve(pair,connection=None):
                    i,j=pair;a,b=nodes[i],nodes[j]
                    if "platform" in (a["kind"],b["kind"]):
                        row=station_timing.estimate(a,b,station_facts,boarding_options)
                        return i,j,row,None if row is not None else "stationTimingUnavailable"
                    return i,j,*query_walk(args.port,a,b,when,args.radius,connection)
                def collect(rows):
                    for index,(i,j,row,reason) in enumerate(rows,1):
                        if row is None:failures[reason]+=1
                        else:accepted.append([i,j,*row])
                        if index%10000==0:print(f"Resolved {index}/{len(candidates)}",flush=True)
                if native is None:
                    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:collect(pool.map(solve,candidates))
                else:
                    # OTP request-local area links can affect turn costs when
                    # requests overlap. The exact native parity oracle must be
                    # isolated, serial, and from the SAME saved graph.
                    connection=http.client.HTTPConnection("127.0.0.1",args.port,timeout=30)
                    try:collect(solve(pair,connection) for pair in candidates)
                    finally:connection.close()
                    accepted.sort(key=lambda row:(row[0],row[1]))
                require(accepted,"no usable walking costs")
            finally:
                process.terminate()
                try:process.wait(timeout=20)
                except subprocess.TimeoutExpired:process.kill();process.wait()
        # Output only compact derived artifacts; raw source/JAR/graph discarded.
        args.output.parent.mkdir(parents=True,exist_ok=True)
        staging=pathlib.Path(tempfile.mkdtemp(prefix=".journey-publish-",dir=args.output.parent))
        try:
            payloads={"nodes.json":nodes,"transfer-costs.json":{"schemaVersion":SCHEMA,"basis":station_timing.BASIS,"edges":accepted},"bus-running-times.json":priors}
            files={}
            for file,payload in payloads.items():
                raw=canonical(payload);(staging/file).write_bytes(raw);files[file]={"sha256":sha(raw),"bytes":len(raw)}
            m={"schemaVersion":SCHEMA,"generationID":generation,"inputs":inputs,"buildRailScheduleSHA256":rail_schedule_sha,"walkDate":service_date,"assets":files,"coverage":{"nodes":len(nodes),"walkingPairs":len(candidates),"walkingEdges":len(accepted),"unavailableWalking":dict(failures),"busTiming":timing_counts},"busRelease":bus_tag,"busSourceSHA256":bus_meta['sourceSHA256'],"oldestBusPageAt":dt.datetime.fromtimestamp(bus_meta['oldestPageAt'],dt.timezone.utc).isoformat(),"createdAt":dt.datetime.now(dt.timezone.utc).isoformat(),"publicationCandidate":not args.sample_pairs and not args.rail_archive,"attribution":["LTA DataMall","SG-Bus-Data","SG-Rail-Data","© OpenStreetMap contributors (ODbL)","BBBike extract",f"OpenTripPlanner {OTP_VERSION}"],"limits":["Modelled timing; not actual vehicle schedules or physical accessibility.","Directed outdoor transfer radius is a search bound.","Indoor costs are structural estimates from platform/concourse levels and horizontal separation, not routed indoor geometry, surveyed distance or verified accessibility. Coincident same-level transfers use a positive estimated allowance, not confirmed cross-platform links.","Retiming, opening hours and live operations must be checked at use."]}
            m["coverage"].update({"nodeKinds":dict(collections.Counter(n["kind"] for n in nodes)),"walkingByDirection":walking_coverage(nodes,candidates,accepted),"busRoutePatterns":len(grouped),"stationTiming":dict(collections.Counter(r[6]["kind"] for r in accepted if len(r)==7))})
            m["sourceLinks"]={"SG-Bus-Data": f"https://github.com/{bus_reference.REPO}/releases/tag/{bus_tag}", "LTA DataMall": "https://datamall.lta.gov.sg/content/datamall/en/dynamic-data.html", "Singapore Open Data Licence": "https://data.gov.sg/open-data-licence", "LTA API terms": "https://datamall.lta.gov.sg/content/datamall/en/api-terms-of-service.html", "SG-Rail-Data": f"https://github.com/{RAIL_REPO}/releases/tag/{tag}", "SgWiki rail source": "https://sgwiki.miraheze.org/", "OneMap data licence": "https://www.onemap.gov.sg/legal/opendatalicence.html", "OpenStreetMap": "https://www.openstreetmap.org/copyright", "Open Database License": "https://opendatacommons.org/licenses/odbl/1-0/", "BBBike Singapore": OSM_URL}
            m["licenceNotices"]={"transfer-costs.json":"Contains information from OpenStreetMap contributors, available under the Open Database Licence (ODbL) 1.0; public machine-readable walking-cost data and build method. See sourceLinks.","nodes.json":"Public LTA DataMall and SG-Rail-Data identities/coordinates; source licence and attribution apply, including OneMap/SgWiki upstream sources.","bus-running-times.json":"Contains derived information from LTA DataMall Bus Routes, Bus Stops and Bus Services, available under Singapore Open Data Licence 1.0. See oldestBusPageAt, createdAt and sourceLinks. Estimates, not LTA timetables."}
            (staging/"manifest.json").write_bytes(canonical(m));validate_directory(staging)
            if native is None:staging.rename(args.output)
            else:native.finalize(work,staging,args.output)
            print(f"Built source {generation[:12]}: {len(accepted)} paths, {dict(failures)}, {sum(x['bytes'] for x in files.values())} bytes",flush=True)
        finally:
            if staging.exists():shutil.rmtree(staging)


def main():
    ap=argparse.ArgumentParser(description=__doc__);sub=ap.add_subparsers(dest="command",required=True)
    b=sub.add_parser("build");b.add_argument("--output",type=pathlib.Path,required=True);b.add_argument("--previous-manifest",type=pathlib.Path);b.add_argument("--rail-archive",type=pathlib.Path,help="Explicit compatible historical input, never publishable");b.add_argument("--osm",type=pathlib.Path);b.add_argument("--otp-jar",type=pathlib.Path);b.add_argument("--java",default="java");b.add_argument("--radius",type=int,default=500,choices=(300,500,800,1000));b.add_argument("--port",type=int,default=19121);b.add_argument("--startup-timeout",type=int,default=600,help="Maximum seconds for OTP graph startup");b.add_argument("--sample-pairs",type=int,default=0,help="Deterministic research sample; never publishable")
    b.add_argument('--bus-tag',help='Pin an SG-Bus-Data lta-v1-<manifest SHA256> release; default: resolve the latest stable release once')
    v=sub.add_parser("validate");v.add_argument("directory",type=pathlib.Path);v.add_argument("--for-publication",action="store_true")
    r=sub.add_parser("review");r.add_argument("directory",type=pathlib.Path);r.add_argument("--previous-manifest",type=pathlib.Path)
    args=ap.parse_args()
    try:
        if args.command=="build":require(args.sample_pairs>=0 and 1024<=args.port<=65535 and 60<=args.startup_timeout<=900,"invalid build bounds");build(args)
        elif args.command=="review":print(json.dumps(review_directory(args.directory,args.previous_manifest),indent=2,sort_keys=True))
        else:
            m=validate_directory(args.directory)
            if args.for_publication:
                require(m["publicationCandidate"],"sample/historical input cannot publish")
                rail_window.check_window(m['inputs'].get('railServiceWindow', {}), rail_window.today())
            print("Valid generation",m["generationID"])
    except (BuildError, OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as e:
        ap.exit(1,f"Build stopped: {e}\n")

if __name__=="__main__":main()
