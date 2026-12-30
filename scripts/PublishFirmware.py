"""Stage a release and retry only missing or invalid assets before publishing."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time


def gh(*args):
    return subprocess.check_output(['gh', *args], text=True)


def manifest(folder):
    checks = folder / 'sha256sums'
    expected = {}
    for line in checks.read_text().splitlines():
        digest, name = line.split('  ./', 1)
        if Path(name).name != name or name in expected:
            raise ValueError('Invalid checksum entry')
        expected[name] = digest
    if not expected or set(expected) != {p.name for p in folder.iterdir()
                                         if p.is_file() and p != checks}:
        raise ValueError('Incomplete local checksum list')
    subprocess.run(['sha256sum', '-c', '--quiet', 'sha256sums'], cwd=folder, check=True)
    expected[checks.name] = hashlib.sha256(checks.read_bytes()).hexdigest()
    return {name: ((folder / name).stat().st_size, 'sha256:' + digest)
            for name, digest in expected.items()}


def missing(release, expected):
    actual = {a['name']: (a['size'], a.get('digest')) for a in release['assets']
              if a['state'] == 'uploaded'}
    if any(a['name'] not in expected for a in release['assets']):
        raise ValueError('Unexpected release asset')
    return [name for name, value in expected.items() if actual.get(name) != value]


def publish(folder, tag, expected):
    repo = 'repos/' + os.environ['GITHUB_REPOSITORY'] + '/releases'
    for attempt in range(5):
        try:
            # List includes drafts, also after an ambiguous create timeout.
            releases = json.loads(gh('api', repo + '?per_page=100'))
            release = next((r for r in releases if r['tag_name'] == tag), None)
            if release is None:
                release = json.loads(gh('api', repo, '-f', 'tag_name=' + tag,
                                        '-f', 'name=' + tag, '-F', 'draft=true',
                                        '-f', 'target_commitish=' + os.environ['GITHUB_SHA'],
                                        '-f', 'body=' + os.environ['NOTES']))
            endpoint = repo + '/' + str(release['id'])
            current = json.loads(gh('api', endpoint))
            pending = missing(current, expected)
            if current['draft']:
                for name in pending:
                    print('Uploading', name, flush=True)
                    gh('release', 'upload', tag, str(folder / name), '--clobber')
                pending = missing(json.loads(gh('api', endpoint)), expected)
                if not pending:
                    gh('api', '-X', 'PATCH', endpoint, '-F', 'draft=false')
            final = json.loads(gh('api', endpoint))
            pending = missing(final, expected)
            if not final['draft'] and not pending:
                print('Verified published release', tag, len(expected), 'assets')
                return
            raise RuntimeError(f'Incomplete release: {pending}')
        except (subprocess.CalledProcessError, json.JSONDecodeError, RuntimeError) as exc:
            if attempt == 4:
                raise
            print(f'::warning::Release attempt {attempt + 1} failed ({type(exc).__name__}), retrying')
            time.sleep(15 * 2**attempt)


if __name__ == '__main__':
    directory = Path(os.environ['FIRMWARE'])
    publish(directory, os.environ['TAG'], manifest(directory))
