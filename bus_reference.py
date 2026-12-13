"""Read exactly one SG-Bus-Data LTA release. Never query individual DataMall pages."""
import datetime as dt
import hashlib
import json
import re
import time
import zlib

REPO = 'Oculis-Navigate/SG-Bus-Data'
API = f'https://api.github.com/repos/{REPO}/releases/'
ASSETS = f'https://github.com/{REPO}/releases/download/'
HOSTS = ('release-assets.githubusercontent.com', 'objects.githubusercontent.com', 'github.com')
MANIFEST = 'lta-manifest.json'
ARCHIVE = 'lta-reference-v1.json.gz'
TAG = re.compile('lta-v1-[0-9a-f]{64}')
LIMITS = {MANIFEST: 16384, ARCHIVE: 4 * 1024 * 1024}


def check(ok, reason):
    if not ok:
        raise ValueError('SG-Bus-Data: ' + reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def inflate(data, size):
    check(type(size) is int and 0 < size <= 12 * 1024 * 1024, 'expanded size')
    stream = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        raw = stream.decompress(data, size + 1)
    except zlib.error:
        raise ValueError('SG-Bus-Data: invalid gzip') from None
    check(stream.eof and not stream.unused_data and len(raw) == size, 'truncated, oversized or concatenated gzip')
    return raw


def load(fetch, pinned=None):
    """Resolve once. The tag binds the manifest, which binds both asset representations."""
    check(pinned is None or TAG.fullmatch(pinned), 'invalid pin')
    url = API + ('latest' if pinned is None else 'tags/' + pinned)
    release = json.loads(fetch(url, 512 * 1024)[0])
    tag = release['tag_name']
    check(TAG.fullmatch(tag) and (pinned is None or pinned == tag) and release['draft'] is False
          and release['prerelease'] is False, 'not a stable LTA release')
    published = dt.datetime.strptime(release['published_at'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=dt.timezone.utc).timestamp()
    check(published <= time.time() + 300, 'future publication')
    files = {a['name']: a for a in release['assets']}
    check(len(release['assets']) == 2 and set(files) == set(LIMITS), 'unexpected assets')
    base = ASSETS + tag + '/'
    for name, a in files.items():
        check(a['browser_download_url'] == base + name and type(a['size']) is int and 0 < a['size'] <= LIMITS[name],
              'asset origin or size')

    def download(name, digest):
        asset = files[name]
        check(asset['digest'] == 'sha256:' + digest, 'descriptor digest mismatch')
        data = fetch(base + name, asset['size'], HOSTS)[0]
        check(len(data) == asset['size'] and sha(data) == digest, 'asset mismatch')
        return data

    m = json.loads(download(MANIFEST, tag[7:]))
    oldest, spec = m['oldestPageAt'], m['asset']
    check(type(m['schemaVersion']) is int and m['schemaVersion'] == 1 and m['provider'] == 'lta'
          and re.fullmatch('[0-9a-f]{64}', m['sourceSHA256']), 'incorrect provider or manifest')
    check(type(oldest) in (float, int) and -5 <= time.time()-oldest <= 14*86400 and oldest <= published + 300,
          'invalid source age')
    check(spec['encoding'] == 'gzip' and spec['bytes'] == files[ARCHIVE]['size'], 'invalid compressed asset')
    raw = inflate(download(ARCHIVE, spec['sha256']), spec['uncompressedBytes'])
    check(sha(raw) == spec['uncompressedSHA256'], 'expanded digest mismatch')
    rows = json.loads(raw)
    caps = {'stops': 20000, 'services': 5000, 'calls': 100000}
    check(set(rows) == set(caps) and all(isinstance(rows[k], list) and 0 < len(rows[k]) <= n for k,n in caps.items())
          and {k: len(rows[k]) for k in caps} == m['counts'], 'record counts')
    return tag, m, rows
