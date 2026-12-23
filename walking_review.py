"""Index public evidence, not durations. Compare all stable Rail transitions since review."""
import json
import re
from datetime import date
from pathlib import Path

import journey_data as j
import landmark_review
import landmark_watch
import timing_guards

# Independent of landmark receipts. Advance only in a reviewed evidence PR.
ANCHOR = {'railRelease': 'data-v2026.12.17.1',
          'railManifestSHA256': 'a8bc2b3069000117bd52cf9aa83f830c120bba75897e78fcc8e3102a7c07b477'}
REVIEW_BY = date(2027, 12, 23)
INDEX = Path(__file__).with_name('walking-evidence.md')
LINK = 'https://github.com/Oculis-Navigate/SG-Journey-Data/blob/main/walking-evidence.md'
END = r'(?:[A-Z]{2,4}[0-9]{0,2}|(?:MRT|LRT|SHARED):[A-Z0-9]+)'
ROW = re.compile(rf'- `({END})` → `({END})` · \[watch\]\((https://www\.youtube\.com/watch\?v=([\w-]{{11}})&t=\d{{1,5}}s)\)', re.ASCII)


def index(path=INDEX):
    _, data = path.read_text().split('<!-- walks -->')
    by_station, seen, station = {}, set(), None
    for line in data.splitlines():
        if not line:
            continue
        if re.fullmatch(r'## [a-z0-9-]+', line):
            station = line[3:]
            j.require(station not in by_station, 'duplicate walking section')
            by_station[station] = []
            continue
        match = ROW.fullmatch(line)
        j.require(station and match, 'invalid evidence entry')
        a, b, link, video = match.groups()
        j.require(a != b and (':' not in a or ':' not in b) and (station, a, b, video) not in seen,
                  'duplicate or ambiguous evidence')
        seen.add((station, a, b, video))
        by_station[station].append((a, b, link))
    j.require(by_station and all(by_station.values()), 'empty evidence section')
    return by_station


def compare(before, after, clips):
    """Exit-only drift must not invalidate unrelated transfers; never infer a reverse video."""
    changes, bindings = [], []
    for sid in sorted(before.keys() | after.keys()):
        old, new = before.get(sid), after.get(sid)
        if old == new:
            continue
        j.require(re.fullmatch('[a-z0-9-]+', sid), 'invalid station key')
        layout = not old or not new or old['layout'] != new['layout']
        if old and new and old['service'] != new['service']:
            bindings.append(sid)
        left, right = (item['approaches'] if item else {} for item in (old, new))
        exits = {x for x in left.keys() | right.keys() if left.get(x) != right.get(x)}
        if not layout and not exits:
            continue
        j.require(all(re.fullmatch(r'[A-Za-z0-9:._ /-]{1,48}', x) for x in exits), 'invalid exit key')
        scope = ('new station' if not old else 'station removed' if not new else
                 'platform/layout change' if layout else 'exits ' + ', '.join(sorted(exits)))
        refs = [f'[{a} → {b}]({url})' for a, b, url in clips.get(sid, []) if layout or a in exits or b in exits]
        evidence = ', '.join(refs) or 'no matching clips; obtain evidence if needed'
        changes.append(f'- `{sid}`: {scope}. Check both directions. {evidence}.')
    if bindings:
        changes.append(f'- Recheck service/heading bindings at {len(bindings)} stations (not automatic retiming): '
                       + ', '.join(bindings) + '.')
    return changes


def review(root, today):
    clips = index()
    rows = []
    if today >= REVIEW_BY:
        rows.append(f'- [Annual walking evidence check]({LINK}) due {REVIEW_BY}. Check availability and relevance.')
    history = landmark_watch.chain(root, ANCHOR)
    if len(history) == 1:
        return rows
    previous = None
    for tag, (pin, manifest) in history:
        assets = [json.loads(landmark_watch.download(root, tag, name, manifest['asset_sha256'][name]))
                  for name in ('stage1-stations.json', 'stage2-exits.geojson')]
        landmark_review.snapshot(root / tag, pin, {})  # Require publication status and coordinate lineage.
        current = timing_guards.rail_guards(*assets, network=None)['stations']
        if previous is not None:
            changes = compare(previous, current, clips)
            if changes:
                rows.extend([f'**{tag}** · verify physical changes before replacing observations.', *changes])
        previous = current
    j.require(landmark_watch.release() == (tag, pin), 'Rail latest changed during walking review')
    return rows
