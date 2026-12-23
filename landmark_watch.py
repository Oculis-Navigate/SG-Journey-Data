"""Read-only Rail release catch-up. Generate previews, never append decisions or receipts."""
import argparse
import json
import re
import subprocess
import tempfile
from collections import Counter
from datetime import datetime
from pathlib import Path

import journey_data as j
import landmark_review as review

TAG = re.compile(r'data-v[0-9]{4}\.[0-9]{2}\.[0-9]{2}\.[0-9]+')
HOSTS = ('release-assets.githubusercontent.com', 'objects.githubusercontent.com', 'github.com')
MAX_PENDING = 32


def release(tag=None):
    """Only gh sees the API credential. Downloads use fixed public URLs, not payload URLs."""
    j.require(tag is None or TAG.fullmatch(tag), 'invalid Rail tag')
    endpoint = 'latest' if tag is None else 'tags/' + tag
    raw = subprocess.check_output(['gh', 'api', '--hostname', 'github.com',
                                   f'repos/{j.RAIL_REPO}/releases/{endpoint}'], timeout=45)
    data = json.loads(raw)
    actual = data['tag_name']
    j.require(TAG.fullmatch(actual) and (tag is None or tag == actual) and data['draft'] is False and
              data['prerelease'] is False and data['published_at'], 'expected a published stable Rail release')
    assets = [a for a in data['assets'] if a['name'] == 'manifest.json']
    j.require(len(assets) == 1 and assets[0]['state'] == 'uploaded' and
              re.fullmatch('sha256:[0-9a-f]{64}', assets[0].get('digest') or ''), 'missing Rail manifest pin')
    return actual, assets[0]['digest'][7:]


def download(root, tag, name, expected):
    url = f'https://github.com/{j.RAIL_REPO}/releases/download/{tag}/{name}'
    limit = 128 * 1024 if name == 'manifest.json' else 8 * 1024 * 1024
    raw, _ = j.get(url, limit, HOSTS)
    j.require(j.sha(raw) == expected, f'digest mismatch: {tag}/{name}')
    (root / tag / name).write_bytes(raw)
    return raw


def chain(root, anchor):
    """Follow immutable manifest parents, not release dates or a truncated releases page."""
    tag, pin = release()
    manifests = {}
    while True:
        j.require(tag not in manifests and len(manifests) <= MAX_PENDING, 'Rail history cycle or catch-up limit')
        (root / tag).mkdir()
        m = json.loads(download(root, tag, 'manifest.json', pin))
        j.require(tag == 'data-v' + m['version'], 'Rail tag/manifest mismatch')
        manifests[tag] = (pin, m)
        if tag == anchor['railRelease']:
            j.require(pin == anchor['railManifestSHA256'], 'recorded Rail release changed bytes')
            break
        j.require(m['previous'], 'latest does not descend from the recorded Rail release')
        tag, pin = release('data-v' + m['previous'])
    return list(reversed(manifests.items()))


def check(root, ledger_bytes, pins, today):
    # An interrupted or superseded run must not leave an apparently complete worklist.
    j.require(not root.exists(), 'use a new output directory')
    root.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='rail-check-', dir=root.parent) as tmp:
        pending = Path(tmp) / 'verified'
        results = replay(pending, ledger_bytes, pins, today)
        pending.rename(root)
    return results


def replay(root, ledger_bytes, pins, today):
    ledger = review.Ledger(ledger_bytes)
    j.require(ledger.source, 'record a verified starting release first')
    root.mkdir(parents=True, exist_ok=False)
    history = chain(root, ledger.source)
    before = None
    summaries = []
    for tag, (pin, manifest) in history:
        for name in ('stage1-stations.json', 'stage2-exits.geojson'):
            download(root, tag, name, manifest['asset_sha256'][name])
        src, rows = review.snapshot(root / tag, pin, pins)
        if before is None:
            before = rows
            if len(history) > 1:
                continue
        # In-memory observations are sequential. Even A → B → A invalidates an approval.
        prior_invalid = len(ledger.invalid)
        previous = ledger.head
        ledger.observe(src, rows, today)
        report = review.worklist(ledger, before, rows, today, dry_run=True)
        (root / f'{tag}.json').write_bytes(j.canonical(report))
        summaries.append({'tag': tag, 'manifest': pin, 'receiptNeeded': ledger.head != previous,
                          'changes': Counter(c['change'] for c in report['changes']),
                          'invalidated': len(ledger.invalid) - prior_invalid, 'counts': report['counts']})
        before = rows
    j.require(release() == (tag, pin), 'Rail latest changed during review; retry')
    return summaries


def summary(results):
    # Only validated tags, hashes and counts go to GitHub. Never include free-form input or coordinates.
    lines = ['## Rail landmark review · read only', '',
             '| Rail | New | Retired | Possible move | Other changes | Invalidated |',
             '|---|---:|---:|---:|---:|---:|']
    for result in results:
        c = result['changes']
        other = c['exitSetChanged'] + c['exitDetailsChanged']
        lines.append(f"| {result['tag']} | {c['added']} | {c['retired']} | {c['possibleMove']} | {other} | {result['invalidated']} |")
    counts = results[-1]['counts']
    lines += ['', (f"At latest: {counts['changed']} changed decisions, {counts['expired']} expired, "
                   f"{counts['unreviewed']} unreviewed, {counts['identityApproved']} current identity approvals.")]
    for result in results:
        if result['receiptNeeded']:
            lines += ['', f"Record `{result['tag']}` locally · manifest SHA-256 `{result['manifest']}`"]
    lines += ['', 'Run `python3 -B landmark_watch.py .work/<new-folder>` locally. See `places/landmarks/README.md`.',
              'No ledger changes, passenger data or publication.']
    return '\n'.join(lines) + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='New scratch directory for verified inputs and worklists')
    args = parser.parse_args()
    results = check(args.output, review.LEDGER.read_bytes(), review.load_pins(), datetime.now(j.SGT).date())
    text = summary(results)
    (args.output / 'summary.md').write_text(text, encoding='utf-8')
    print(text)
    counts = results[-1]['counts']
    if any(r['receiptNeeded'] for r in results) or counts['expired'] or counts['changed']:
        print('::warning::Rail landmark review pending. Inspect the run summary and record observations locally.')


if __name__ == '__main__':
    main()
