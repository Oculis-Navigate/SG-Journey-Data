"""Oculis rail-network-v1: physical stop identities and used stop/line membership.

The exact timetable ZIP hash remains independent. This format intentionally
ignores trip IDs, headways, stop order/times and calendars, but not geometry,
platform identity or line association. See docs/rail-network-fingerprint.md.
"""
import csv
import hashlib
import io
import re
import zipfile

ALGORITHM = "rail-network-v1"
STOP_FIELDS = ("stop_id", "stop_code", "stop_name", "parent_station", "location_type",
               "platform_code", "stop_lat", "stop_lon", "wheelchair_boarding", "level_id")
# One-time legacy migration; populate only from an exact previously reviewed ZIP.
LEGACY_BINDINGS = {
    "7a4f56076869e1c71d4019d34b23cec90fe0137d1a729967c66bfc8c18793d7f":
        "rail-network-v1:db607f634ad5447175c4dd1d216db2c71e54bf7d80191868e23e5ece3e3b98b2",
}


def binding_for_reference(reviewed_zip, expected, observed):
    """Bind the verified TE label correction only; never rewrite a raw v1 hash."""
    # 24 Dec: identical 1,233 stops, with all and only 58 TEL memberships
    # spelled TE (54 already also had TE). No other stop/line/type changes.
    if (reviewed_zip == '4597ddbe23e7c661df533f5c2c8974dc9c06ede1da0b1c1f9e07225c97bfdef0'
            and expected == 'rail-network-v1:a68af7b2f488390d14b303f913c1a542975aab0ed5082a711106a8e923e6bddd'
            and observed == 'rail-network-v1:86c6657248a829765aebadb9957e899b470a805b769a3a912ce23c603e79ebd2'):
        return expected
    return observed


def fingerprint_valid(value):
    return isinstance(value, str) and re.fullmatch(ALGORITHM + r":[0-9a-f]{64}", value) is not None


def text(value):
    return (value or "").strip(" \t\r\n")


def decimal(value):
    """Canonical decimal spelling, not approximate coordinate rounding."""
    value = text(value)
    if not value:
        return ""
    if not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", value) or len(value) > 64:
        raise ValueError("invalid topology coordinate spelling")
    sign = "-" if value.startswith("-") else ""
    whole, _, frac = value.lstrip("+-").partition(".")
    whole, frac = whole.lstrip("0") or "0", frac.rstrip("0")
    if whole == "0" and not frac:
        sign = ""
    return sign + whole + ("." + frac if frac else "")


def record(kind, fields):
    result = bytearray(kind.encode("ascii"))
    for value in fields:
        raw = value.encode("utf-8")
        result.extend(str(len(raw)).encode("ascii") + b":" + raw)
    return bytes(result) + b"\n"


def fingerprint_tables(stops, routes, trips, calls):
    def unique(rows, key):
        result = {}
        for row in rows:
            value = text(row.get(key))
            if not value or value in result:
                raise ValueError("duplicate or missing topology identity")
            result[value] = row
        return result

    by_stop = unique(stops, "stop_id")
    by_route = unique(routes, "route_id")
    by_trip = unique(trips, "trip_id")
    if not by_stop or not by_route or not by_trip:
        raise ValueError("empty topology")
    route_lines = {k: (text(r.get("route_short_name")), text(r.get("route_type"))) for k, r in by_route.items()}
    if any(not line or not kind for line, kind in route_lines.values()):
        raise ValueError("missing route line/type")
    trip_lines = {}
    for k, row in by_trip.items():
        route = text(row.get("route_id"))
        if route not in route_lines:
            raise ValueError("unknown topology route")
        trip_lines[k] = route_lines[route]
    members = set()
    for row in calls:
        stop, trip = text(row.get("stop_id")), text(row.get("trip_id"))
        if stop not in by_stop or trip not in trip_lines:
            raise ValueError("unknown topology stop/trip")
        members.add((stop, *trip_lines[trip]))
    if not members:
        raise ValueError("empty stop/line membership")
    physical = []
    for row in by_stop.values():
        values = [decimal(row.get(k)) if k in ("stop_lat", "stop_lon") else text(row.get(k)) for k in STOP_FIELDS]
        physical.append(record("S", values))
    member_records = [record("M", fields) for fields in members]
    digest = hashlib.sha256((ALGORITHM + "\n").encode("ascii"))
    for row in sorted(physical):
        digest.update(row)
    for row in sorted(member_records):
        digest.update(row)
    return f"{ALGORITHM}:{digest.hexdigest()}"


def fingerprint_archive(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = archive.infolist()
        if len(members) > 32 or len({m.filename for m in members}) != len(members) or sum(m.file_size for m in members) > 128 * 1024 * 1024:
            raise ValueError("GTFS archive limits")
        def rows(name, required):
            with archive.open(name) as stream:
                reader = csv.DictReader(io.TextIOWrapper(stream, encoding="utf-8-sig", newline=""))
                if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames) or not set(required) <= set(reader.fieldnames):
                    raise ValueError("invalid topology CSV header")
                for row in reader:
                    if None in row or any(v is None for v in row.values()):
                        raise ValueError("invalid topology CSV row")
                    yield row
        return fingerprint_tables(rows("stops.txt", ("stop_id", "stop_name")),
                                  rows("routes.txt", ("route_id", "route_short_name", "route_type")),
                                  rows("trips.txt", ("trip_id", "route_id")),
                                  rows("stop_times.txt", ("stop_id", "trip_id")))
