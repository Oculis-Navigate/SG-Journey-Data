"""Read public monitoring signals. Default to a dry run; never approve or publish data."""
import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path

import bus_reference as bus
import journey_data as j
import landmark_review
import landmark_watch
import native_journey_data as native
import walking_review

HOME = 'Oculis-Navigate/SG-Journey-Data'
RAIL = 'Oculis-Navigate/SG-Rail-Data'
BUS = bus.REPO
AREAS = ('Rail', 'Journey', 'LTA', 'NTU', 'NUS', 'Monitoring')
BOT = 'github-actions[bot]'
READ_ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError,
               subprocess.SubprocessError, j.BuildError)


def api(repo, path, payload=None):
    cmd = ['gh', 'api', '--hostname', 'github.com', f'repos/{repo}/{path}']
    if payload is not None:
        cmd.extend(['--method', 'POST', '--input', '-'])
    data = subprocess.run(cmd, input=json.dumps(payload).encode() if payload is not None else None,
                          capture_output=True, check=True, timeout=45)
    return json.loads(data.stdout)


@dataclass(frozen=True)
class Check:
    area: str
    repo: str
    workflow: str
    hours: int
    action: str
    scheduled_from: datetime | None = None

    @property
    def link(self):
        return f'https://github.com/{self.repo}/actions/workflows/{self.workflow}'


CHECKS = (
    Check('Rail', RAIL, 'watch-infrastructure.yml', 36, 'Review station revisions, exits and operator notices in Rail.'),
    Check('Journey', HOME, 'build-native-data.yml', 192, 'Inspect candidate qualification and ON_DEVICE_AUTO_BUILD.'),
    Check('Journey', HOME, 'review-rail-landmarks.yml', 6, 'Check the landmark ledger, Rail lineage and expiry.'),
    # Bus PR #16 added a cron to an older, previously manual-only workflow.
    Check('LTA', BUS, 'build-lta.yml', 108, 'Compare the read-only LTA acquisition with the stable catalogue.',
          scheduled_from=datetime(2026, 12, 23, 12, 20, 37, tzinfo=UTC)),
    Check('NTU', BUS, 'build-ntu.yml', 36, 'Inspect the Omnibus source and dated Grey service; compare before accepting.'),
    Check('NUS', BUS, 'check-nus-calendar.yml', 0, 'Review NUS academic dates and MOM holiday coverage.'),
    Check('Monitoring', BUS, 'watch-inbox.yml', 36, 'Restore the independent check on this inbox.'),
)


def deadline(check, now):
    if check.hours:
        return now - timedelta(hours=check.hours)
    # Quarterly on Jan/Apr/Jul/Oct 5, 01:17 UTC. Allow a day for delayed runners.
    quarter = [datetime(y, m, 5, 1, 17, tzinfo=UTC) for y in (now.year-1, now.year) for m in (1, 4, 7, 10)]
    return max(t for t in quarter if t <= now - timedelta(days=1))


def instant(value):
    stamp = datetime.fromisoformat(value)
    j.require(stamp.tzinfo, 'missing GitHub timezone')
    return stamp


def status(check, workflow, runs, now):
    if not workflow:
        return 'not installed on main'
    if workflow['state'] != 'active':
        return 'disabled'
    due = deadline(check, now)
    if not check.hours and due < instant(workflow['created_at']):
        return None  # New quarterly entry, first scheduled check not due yet.
    previous = None
    for row in sorted(runs, key=lambda r: instant(r['created_at']), reverse=True):
        j.require(row['event'] == 'schedule' and row['head_branch'] == 'main'
                  and row['workflow_id'] == workflow['id'], 'unexpected run')
        created = instant(row['created_at'])
        j.require(created <= now + timedelta(minutes=5), 'future run')
        if row['status'] == 'completed':
            previous = row
            break
        if now - created > timedelta(hours=2):
            return 'stalled for over two hours'
    if not previous and check.hours:
        # Only the first gap gets grace. An edit, manual dispatch or re-enable
        # must not reset the timer or mask an actual failed or stalled run.
        started = instant(workflow['created_at'])
        if check.scheduled_from:
            started = max(started, check.scheduled_from)
        if due < started:
            return None
    if not previous or instant(previous['created_at']) < due:
        return 'missing or overdue scheduled run'
    result = previous['conclusion']
    if result != 'success':
        if check.repo == RAIL and result == 'failure':
            # Rail intentionally returns red on review findings. Its own issue
            # is authoritative only if delivery actually ran and succeeded.
            run = int(previous['id'])
            jobs = api(RAIL, f'actions/runs/{run}/jobs')['jobs']
            if any(job['name'] == 'notify' and job['conclusion'] == 'success' for job in jobs):
                return None
        return result if result in ('failure', 'cancelled', 'timed_out', 'skipped') else 'did not succeed'
    return None


def scheduled(check, workflows, now, published=None):
    path = '.github/workflows/' + check.workflow
    entry = next((x for x in workflows if x['path'] == path), None)
    runs = []
    if entry and entry['state'] == 'active':
        limit = 40 if check.area == 'NTU' else 10
        runs = api(check.repo, f'actions/workflows/{check.workflow}/runs?branch=main&event=schedule&per_page={limit}')['workflow_runs']
    state = status(check, entry, runs, now)
    last = max((r for r in runs if r['status'] == 'completed'), key=lambda r: instant(r['created_at']), default=None)
    link = check.link + '?query=branch%3Amain+event%3Aschedule'
    if last and state not in ('stalled for over two hours', 'missing or overdue scheduled run'):
        link = f"https://github.com/{check.repo}/actions/runs/{int(last['id'])}"
    if state:
        return [f'- [{check.workflow}]({link}): **{state}**. {check.action}']
    if last is None:
        print(f'{check.workflow}: awaiting first scheduled check; not yet due.', flush=True)
        return []
    if check.workflow == 'build-native-data.yml':
        jobs = api(HOME, f"actions/runs/{int(last['id'])}/jobs")['jobs']
        job, = (x for x in jobs if x['name'] == 'Native graph and full transfer parity (read only)')
        if job['conclusion'] != 'success':
            return [f'- [Native qualification]({link}) did not run. Check ON_DEVICE_AUTO_BUILD.']
        if (published is None or instant(last['created_at']) > published) and any(
            step['name'] == 'New native candidate needs review' and step['conclusion'] == 'success'
            for step in job['steps']
        ):
            return [f'- [New native candidate]({link}): review the graph, Rail and Bus pins before manual promotion.']
    if check.area == 'NTU':
        # The other daily runs only compare the calendar. Do not lose a failed
        # full check to the next day's green calendar. First full slot after rollout.
        slots = (datetime(y, m, 4, 19, 27, tzinfo=UTC) for y in (now.year-1, now.year) for m in range(1, 13))
        start = max(t for t in slots if t <= now - timedelta(hours=12))
        if start >= instant(entry['created_at']):
            full = [r for r in runs if start <= instant(r['created_at']) < start + timedelta(hours=24)]
            if not any(r['conclusion'] == 'success' for r in full):
                return [f'- [NTU monthly source check]({check.link}) for {start:%Y-%m} is missing or failed. Verify the full snapshot, not just the calendar.']
    return []


def asset(repo, release, name, limit):
    info, = (a for a in release['assets'] if a['name'] == name and a['state'] == 'uploaded')
    tag = release['tag_name']
    raw, _ = j.get(f'https://github.com/{repo}/releases/download/{tag}/{name}', limit, landmark_watch.HOSTS)
    j.require(info['digest'] == 'sha256:' + j.sha(raw), 'unexpected asset bytes')
    return raw


def lta(now):
    release = api(BUS, 'releases/latest')
    tag = release['tag_name']
    j.require(not release['draft'] and not release['prerelease'] and bus.TAG.fullmatch(tag), 'unexpected Bus tag')
    raw = asset(BUS, release, bus.MANIFEST, bus.LIMITS[bus.MANIFEST])
    data = json.loads(raw)
    j.require(tag == 'lta-v1-' + j.sha(raw) and data['schemaVersion'] == 1 and data['provider'] == 'lta'
              and re.fullmatch('bus-routing-v1:[0-9a-f]{64}', data['busRoutingFingerprint']), 'invalid LTA manifest')
    age = now.timestamp() - data['oldestPageAt']
    j.require(-5 <= age < float('inf'), 'invalid LTA clock')
    rows = []
    if age >= 7 * 86400:
        message = '14-day freshness limit reached' if age >= 14 * 86400 else 'refresh due (7 days)'
        start = datetime.fromtimestamp(data['oldestPageAt'], j.SGT)
        rows.append(f'- [LTA catalogue](https://github.com/{BUS}/releases/tag/{tag}): **{message}**. '
                    f'Oldest page {start:%Y-%m-%d %H:%M} SGT. Qualify a fresh catalogue and compare routing fingerprints.')
    return data['busRoutingFingerprint'], rows


def current_inputs(root):
    releases = api(HOME, 'releases?per_page=100')
    latest = max((r for r in releases if r['prerelease'] and not r['draft'] and r['tag_name'].startswith('native-')),
                 key=lambda r: instant(r['published_at']))
    tag = latest['tag_name']
    j.require(re.fullmatch(r'native-[a-f0-9]{64}', tag), 'unexpected native tag')
    for name in ('manifest.json', 'source-manifest.json'):
        (root / name).write_bytes(asset(HOME, latest, name, native.MANIFEST_LIMIT))
    j.require(tag == 'native-' + native.previous_release(root)['generationID'], 'native release mismatch')
    return json.loads((root / 'source-manifest.json').read_bytes())['inputs'], instant(latest['published_at'])


def compatibility(inputs, rail, routing, day):
    rows = []
    if rail and rail != (inputs['railRelease'], inputs['railManifestSHA256']):
        rows.append(f'- Latest Rail `{rail[0]}` differs from the native graph pin. Qualify the matching graph before cutover.')
    if routing and routing != inputs['busRoutingFingerprint']:
        rows.append('- Stable LTA routing fingerprint changed. Rebuild and verify transfer parity; retain the previous compatible pair.')
    window = inputs.get('railServiceWindow', {})
    try:
        j.rail_window.check_window(window, day)
    except ValueError:
        rows.append('- **Native Rail window not valid today.** Check the effective service date and compatible generation now.')
    else:
        if 'effective_until_exclusive' in window:
            end = date.fromisoformat(window['effective_until_exclusive'])
            if end <= day + timedelta(days=7):
                rows.append(f'- **Native Rail window ends before {end} SGT.** Prepare the next reviewed Rail + Journey pair. Verify actual opening times separately.')
    return rows


def landmarks(root, day):
    results = landmark_watch.check(root, landmark_review.LEDGER.read_bytes(), landmark_review.load_pins(), day)
    counts = results[-1]['counts']
    if counts['expired'] or counts['changed'] or any(x['receiptNeeded'] for x in results):
        return [(f"- Rail landmarks through `{results[-1]['tag']}`: {counts['changed']} changed, {counts['expired']} expired. "
                 'Review the local worklist and outstanding receipts in `places/landmarks/README.md`.')]
    return []


def scan(now):
    day = now.astimezone(j.SGT).date()
    groups = {area: [] for area in AREAS}
    failed = set()

    def probe(area, label, read):
        try:
            return read()
        except READ_ERRORS as exc:
            # Do not relay source text, command output or signed URLs into issues.
            print(f'{label}: incomplete ({type(exc).__name__})', flush=True)
            groups[area].append(f'- **Incomplete: {label}.** Check access, rate limits and source validation; retry. Prior findings still need review.')
            failed.add(area)
            return None

    with tempfile.TemporaryDirectory(prefix='native-release-') as work:
        current = probe('Journey', 'native graph provenance', partial(current_inputs, Path(work)))
    for repo in (HOME, BUS, RAIL):
        entries = probe('Monitoring', repo + ' workflows', lambda repo=repo: api(repo, 'actions/workflows?per_page=100')['workflows'])
        for check in CHECKS:
            if check.repo != repo:
                continue
            if entries is None:
                groups[check.area].append(f'- Incomplete: could not verify `{check.workflow}`. Check the monitoring failure.')
                failed.add(check.area)
                continue
            inspect = partial(scheduled, check, entries, now, current[1] if current else None)
            groups[check.area].extend(probe(check.area, check.workflow, inspect) or [])
    rail = probe('Rail', 'stable Rail manifest', landmark_watch.release)
    catalogue = probe('LTA', 'stable Bus manifest', lambda: lta(now))
    if catalogue:
        groups['LTA'].extend(catalogue[1])
    if not rail or not catalogue:
        failed.add('Journey')
    with tempfile.TemporaryDirectory(prefix='maintenance-') as work:
        root = Path(work)
        if current:
            groups['Journey'].extend(probe('Journey', 'source pairing', lambda: compatibility(
                current[0], rail, catalogue[0] if catalogue else None, day)) or [])
        groups['Journey'].extend(probe('Journey', 'landmark review', lambda: landmarks(root / 'landmarks', day)) or [])
        groups['Rail'].extend(probe('Rail', 'walking evidence', lambda: walking_review.review(root, day)) or [])
    return groups, failed


def pages(path):
    for page in range(1, 21):
        items = api(HOME, f'{path}{"&" if "?" in path else "?"}per_page=100&page={page}')
        yield from items
        if len(items) < 100:
            return
    raise ValueError('inbox pagination exceeded; use a smaller queue')


def owner(area):
    key = 'BUS' if area in ('NTU', 'LTA', 'NUS') else area.upper()
    name = os.getenv(key + '_MAINTAINER') or os.getenv('DATASET_MAINTAINER')
    if not name:
        return ''
    j.require(re.fullmatch(r'(?:Oculis-Navigate/)?[A-Za-z0-9][A-Za-z0-9-]{0,99}', name), 'invalid maintainer')
    return '@' + name + ' '


def notify(area, rows, incomplete, issues, run):
    title = 'Dataset maintenance: ' + area
    prefix = '<!-- dataset-watch:' + area + ':'
    current = next((x for x in issues if x['title'] == title and 'pull_request' not in x and
                    x['user']['login'] == BOT and (x['body'] or '').startswith(prefix)), None)
    if not rows and (not current or incomplete):
        return
    if incomplete:
        rows = [*rows, '- Some checks were incomplete; do not dismiss earlier findings.']
    mention = owner(area)
    details = '\n'.join(rows)
    # The clock and ephemeral run link must never trigger a daily reminder.
    stable = re.sub(r'/actions/runs/\d+', '/actions/runs/current', details)
    state = hashlib.sha256((mention + stable).encode()).hexdigest() if rows else 'clear'
    marker = f'{prefix}{state} -->'
    if current:
        path = f"issues/{int(current['number'])}/comments"
        last = current['body']
        for comment in pages(path):
            if comment['user']['login'] == BOT and (comment['body'] or '').startswith(prefix):
                last = comment['body']
        if last.splitlines()[0] == marker:
            return
    heading = 'Review required' if rows else 'Monitored checks clear again. Verify outstanding work before closing.'
    if len(details) > 48000:
        details = details[:48000].rsplit('\n', 1)[0] + '\n- More findings in the full run summary.'
    body = (f'{marker}\n{mention}**{heading}**\n\n{details}\n\n[Run summary]({run}) · '
            f'[Procedure](https://github.com/{HOME}/blob/main/MAINTENANCE.md). No automatic approvals or releases.')
    if current:
        api(HOME, path, {'body': body})
    else:
        api(HOME, 'issues', {'title': title, 'body': body})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--notify', action='store_true', help='only on the trusted main-branch workflow')
    args = parser.parse_args()
    if args.notify:
        j.require(os.environ.get('GITHUB_ACTIONS') == 'true' and os.environ.get('GITHUB_REPOSITORY') == HOME
                  and os.environ.get('GITHUB_REF') == 'refs/heads/main'
                  and os.environ.get('GITHUB_EVENT_NAME') in ('schedule', 'workflow_dispatch'), 'not a trusted run')
    groups, failed = scan(datetime.now(UTC))
    report = '## Dataset maintenance\n' + ''.join(
        f'\n### {name}\n' + ('\n'.join(rows) or ('Incomplete' if name in failed else 'No alerts')) + '\n'
        for name, rows in groups.items())
    print(report)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as output:
            output.write(report)
    if args.notify:
        run = f"https://github.com/{HOME}/actions/runs/{int(os.environ['GITHUB_RUN_ID'])}"
        issues = list(pages('issues?state=open&creator=github-actions%5Bbot%5D'))
        for area, rows in groups.items():
            try:
                notify(area, rows, area in failed, issues, run)
            except READ_ERRORS as exc:
                print(f'Could not notify {area}: {type(exc).__name__}')
                failed.add(area)
    if failed:
        raise SystemExit('Incomplete maintenance run: ' + ', '.join(sorted(failed)))


if __name__ == '__main__':
    main()
