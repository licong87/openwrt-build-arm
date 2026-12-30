import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import PublishFirmware as release


class ReleaseTests(unittest.TestCase):
    def test_retry(self):
        state = dict(id=1, tag_name='test', draft=True, assets=[])
        uploads = []
        expected = {'a': (1, 'sha256:a'), 'b': (2, 'sha256:b')}

        def fake(*args):
            if args[:2] == ('release', 'upload'):
                name = Path(args[3]).name
                uploads.append(name)
                if uploads == ['a', 'b']:
                    raise subprocess.CalledProcessError(1, 'gh')
                size, digest = expected[name]
                state['assets'].append(dict(name=name, size=size, digest=digest, state='uploaded'))
            elif 'PATCH' in args:
                self.assertEqual(release.missing(state, expected), [])
                state['draft'] = False
            elif '?' in args[1]:
                return json.dumps([state])
            return json.dumps(state)

        with patch.dict(os.environ, GITHUB_REPOSITORY='owner/repo'), patch.object(
                release, 'gh', fake), patch.object(release.time, 'sleep'):
            release.publish(Path('.'), 'test', expected)
        self.assertEqual(uploads, ['a', 'b', 'b'])
        self.assertFalse(state['draft'])

    def test_corruption(self):
        asset = dict(name='a', size=1, digest='wrong', state='uploaded')
        for key, value in [('digest', 'wrong'), ('size', 2), ('state', 'starter')]:
            bad = dict(asset, digest='right')
            bad[key] = value
            self.assertEqual(release.missing({'assets': [bad]}, {'a': (1, 'right')}), ['a'])
