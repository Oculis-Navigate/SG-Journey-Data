"""Shared structural indoor timing priors from reviewed rail layout and GTFS.

No claim of a connected indoor geometry, measured duration, precise exit floor,
paid-area map or step-free route. The reviewed EW4 concourse minimum is a
planning allowance, not a measurement. Never infer access across tracks from pins.
"""
import collections
import csv
import io
import math
import re
import zipfile

MODEL = {"version": "station-structural-v2", "horizontalDecimetresPerSecond": 12,
         "minimumHorizontalMetres": 36, "secondsPerFloor": 30,
         "orientationSeconds": 30, "unpaidGateSeconds": 30,
         "separateIslandMinimumSeconds": 150}
BASIS = "directed-otp-outdoor-and-structural-station-v1"
LINES = {"NS":"NSL", "EW":"EWL", "CG":"EWL", "CC":"CCL", "NE":"NEL", "DT":"DTL", "TE":"TEL", "TEL":"TEL", "BP":"BPLRT", "SK":"SKLRT", "PG":"PGLRT"}
NAMES = {"NSL": ("nsl", "northsouthline"), "EWL": ("ewl", "eastwestline"), "CCL": ("ccl", "circleline"), "NEL": ("nel", "northeastline"), "DTL": ("dtl", "downtownline"), "TEL": ("tel", "thomsoneastcoastline"), "BPLRT": ("bplrt", "bukitpanjanglrt"), "SKLRT": ("sklrt", "sengkanglrt"), "PGLRT": ("pglrt", "punggollrt")}


def mentioned_lines(text):
    words=text.lower();compact=re.sub(r"[^a-z]","",words)
    result={line for line,names in NAMES.items() if re.search(r"\b"+names[0]+r"\b",words) or names[1] in compact}
    if re.search(r"\bnsewl\b",words):result.update(("NSL","EWL"))
    return result


def level(value):
    # L1 is street convention, B1 is one down. P/M are symbolic, not guessed
    # absolute floors. Identical symbolic levels may still have zero vertical cost.
    m = re.fullmatch(r"([LB])([1-9][0-9]?)", value)
    if not m:return None
    return int(m[2])-1 if m[1]=="L" else -int(m[2])


def transitions(a,b):
    if a==b:return 0
    x,y=level(a),level(b)
    return abs(x-y) if x is not None and y is not None else 1


def concourses(station,line,platform):
    rows=[a for a in station.get("areas",[]) if "concourse" in a.get("kinds",[])]
    exact=[a["level"] for a in rows if line in mentioned_lines(a["area_verbatim"])]
    shared=[a["level"] for a in rows if not mentioned_lines(a["area_verbatim"])]
    values=exact or shared
    return sorted(set(values),key=lambda x:(transitions(platform,x),x))


def boarding_options(station,row,lines):
    labels=[x.strip() for x in row.get("platform_code", "").split("/") if x.strip()]
    out=[]
    for line in sorted(lines):
        for label in labels:
            candidates=[p for p in station.get("platforms",[]) if p["label"]==label]
            matches=[p for p in candidates if line in p["line_keys"] or ("NSEWL" in p["line_keys"] and line in ("NSL","EWL"))]
            # E.g. Bayfront uses unique labels and empty line lists. Actual
            # GTFS trip membership, not a guessed direction, determines line.
            if not matches and len(candidates)==1 and not candidates[0]["line_keys"]:matches=candidates
            if len(matches)!=1:return []
            p=matches[0];cs=concourses(station,line,p["level"])
            if not cs:return []
            out.append((line,p["level"],cs[0]))
    return sorted(set(out))


def separate_island_pairs(station,stops):
    """EW4 A ↔ airport D/E goes via L1. Same-level GTFS pins cannot show that.

    Use the signed groups, not a stop suffix or a station-wide time penalty.
    See REVIEW.md, Tanah Merah branch. Do not infer a particular D/E face.
    """
    if station['id'] != 'tanah-merah' or 'EW4' not in station.get('codes',[]):
        return set()
    platforms=[p for p in station['platforms'] if p['line_keys']==['EWL'] and p['level']=='L2']
    if ({p['label'] for p in platforms if p.get('source_group_label')=='D/E'} != {'D','E'}
            or not any(p['label']=='A' and not p.get('source_group_label') for p in platforms)
            or concourses(station,'EWL','L2') != ['L1']):
        return set()
    groups={sid:stops[sid].get('platform_code','').replace(' ','')
            for m in station['gtfs_matches'] if m['stop_id']=='EW4' for sid in m['child_stop_ids']}
    return {(a,b) for a in groups for b in groups if {groups[a],groups[b]}=={'A','D/E'}}


def facts(inventory,gtfs):
    stations={s["id"]:s for s in inventory["stations"]}
    with zipfile.ZipFile(io.BytesIO(gtfs)) as z:
        def rows(name):
            return csv.DictReader(io.TextIOWrapper(z.open(name),encoding="utf-8-sig"))
        routes={r["route_id"]:LINES[r["route_short_name"]] for r in rows("routes.txt")}
        trips={r["trip_id"]:routes[r["route_id"]] for r in rows("trips.txt")}
        members=collections.defaultdict(set)
        for r in rows("stop_times.txt"):members[r["stop_id"]].add(trips[r["trip_id"]])
        stops={r["stop_id"]:r for r in rows("stops.txt")}
    options={}
    for sid,s in stations.items():
        pairs=separate_island_pairs(s,stops)
        if pairs:
            stations[sid]={**s,'separate_island_pairs':pairs}
        for m in s["gtfs_matches"]:
            for stop in m["child_stop_ids"]:
                options[stop]=boarding_options(s,stops[stop],members[stop])
    return stations,options


def distance(a,b):
    x,y=map(math.radians,a);u,v=map(math.radians,b)
    k=math.sin((u-x)/2)**2+math.cos(x)*math.cos(u)*math.sin((v-y)/2)**2
    return 12742000*math.asin(min(1,math.sqrt(k)))


def entrance_transitions(station,platform,concourse):
    street=[a["level"] for a in station.get("areas",[]) if "street_level" in a.get("kinds",[])]
    # Exits lack individual floor bindings. Use a known street level if
    # supplied, otherwise infer at most one additional level toward street.
    if street:extra=min(transitions(concourse,l) for l in street)
    elif level(concourse)==0:extra=0
    else:extra=1
    return transitions(platform,concourse)+extra


def transfer_transitions(station,a,b,coincident):
    line,p,c=a;other,q,d=b
    matching=[r for r in station.get("areas",[]) if line!=other and {line,other}<=mentioned_lines(r["area_verbatim"]) and set(r.get("kinds",[]))&{"transfer_connection","unpaid_link","linkbridge"}]
    unpaid=any("unpaid_link" in r["kinds"] for r in matching)
    # For coincident same-level boarding points a short *estimated* transfer
    # is reasonable; absence of island geometry is not evidence of adjacency.
    # The spread below retains the alternative via concourse.
    if coincident and p==q and not unpaid and not matching:
        return 0, "transfer", True
    if matching:
        candidates=[]
        for r in matching:
            if unpaid and "unpaid_link" not in r["kinds"]:continue
            link=r["level"]
            left=transitions(p,c)+transitions(c,link);right=transitions(q,d)+transitions(d,link)
            # Respect statements explicitly connecting a platform, not every
            # linkway as a trip back to its public concourse. Require uniquely
            # scoped sides; ambiguous/grouped prose keeps via-concourse prior.
            sides=re.split(r"\band\b|&",r["area_verbatim"],flags=re.I)
            if not unpaid and len(sides)==2:
                def scoped(side,line,platform):
                    # A single explicit platform suffix (e.g. Stevens A/B)
                    # uses that row's level, not the other directional link.
                    text=side.lower();named=re.search(r"\bplatform\s+[a-z0-9]\b",text)
                    return mentioned_lines(side)=={line} and "platform" in text and "concourse" not in text and (named is None or platform==link)
                if any(scoped(side,line,p) for side in sides):left=transitions(p,link)
                if any(scoped(side,other,q) for side in sides):right=transitions(q,link)
            candidates.append(left+right)
        floors=min(candidates)
    else:floors=transitions(p,c)+transitions(c,d)+transitions(d,q)
    return floors, "unpaidTransfer" if unpaid else "transfer", False


def reviewed_island_edge(a, b):
    # The packaged nodes omit platform labels. Pin the exact reviewed IDs for
    # validation only; the generator independently checks the signed groups.
    return (a.get('station') == b.get('station') == 'tanah-merah'
            and a['kind'] == b['kind'] == 'platform'
            and {a['stopID'], b['stopID']} in ({'EW4_A', 'CG_A'}, {'EW4_A', 'CG_B'}))


def duration_seconds(metres, floors, kind, separate):
    seconds = (math.ceil(metres * 10 / MODEL['horizontalDecimetresPerSecond'])
               + floors * MODEL['secondsPerFloor'] + MODEL['orientationSeconds'])
    if kind == 'unpaidTransfer':
        seconds += MODEL['unpaidGateSeconds']
    return max(seconds, MODEL['separateIslandMinimumSeconds']) if separate else seconds


def estimate(a,b,stations,options):
    """Return six-column cost suffix + typed estimate, or unavailable."""
    if a.get("station")!=b.get("station") or a.get("station") not in stations:return None
    s=stations[a["station"]];pa=a["kind"]=="platform";pb=b["kind"]=="platform"
    if not (pa or pb):return None
    x=options.get(a.get("stopID"),[]) if pa else [None]
    y=options.get(b.get("stopID"),[]) if pb else [None]
    if not x or not y:return None
    horizontal=distance(a["coordinate"],b["coordinate"])
    metres=max(MODEL["minimumHorizontalMetres"],math.ceil(horizontal))
    scenarios=[]
    separate=pa and pb and (a['stopID'],b['stopID']) in s.get('separate_island_pairs',())
    for u in x:
        for v in y:
            if pa and pb: floors,kind,short=transfer_transitions(s,u,v,horizontal<1 and not separate)
            else:
                _,p,c=u if pa else v;floors=entrance_transitions(s,p,c);kind="egress" if pa else "access";short=False
            seconds=duration_seconds(metres, floors, kind, separate)
            scenarios.append((seconds,floors,kind,short))
    # Use the slower plausible structural variant; do not choose the fastest
    # direction-specific floor when the published platform group is ambiguous.
    seconds,floors,kind,short=max(scenarios,key=lambda x:(x[0],x[2]=="unpaidTransfer",x[1]))
    spread=max(60 if short else 30,seconds//3,seconds-min(x[0] for x in scenarios))
    return [metres,seconds,None,None,{"kind":kind,"floorTransitions":floors,"spreadSeconds":spread,"horizontalSeparationMetres":round(horizontal,2)}]
