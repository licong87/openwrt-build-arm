"""Regression checks for safe cache reuse across ordinary firmware updates."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
from CacheFingerprint import fingerprints


class FingerprintTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.source = Path(self.tmp.name) / 'openwrt'
        self.source.mkdir()
        subprocess.run(['git', 'init', '-q', str(self.source)], check=True)
        self.config = ('CONFIG_TARGET_BOARD="x86"\nCONFIG_TARGET_SUBTARGET="64"\n'
                       'CONFIG_CPU_TYPE="generic"\nCONFIG_USE_MUSL=y\n'
                       'CONFIG_GCC_VERSION="14.3.0"\nCONFIG_CCACHE=y\n'
                       'CONFIG_PACKAGE_luci=y\n# CONFIG_PACKAGE_example is not set\n')
        (self.source / '.config').write_text(self.config)
        for name in ['rules.mk', 'include/host-build.mk', 'tools/Makefile',
                     'toolchain/gcc/Makefile', 'target/linux/x86/Makefile',
                     'target/linux/x86/64/target.mk']:
            self.write(name, 'test build rule\n')
        self.git('add', '.')
        feed = self.source / 'feeds/packages'
        feed.mkdir(parents=True)
        subprocess.run(['git', 'init', '-q', str(feed)], check=True)
        self.write('feeds/packages/lang/rust/Makefile', 'PKG_VERSION:=1.96.0\n')
        subprocess.run(['git', '-C', str(feed), 'add', '.'], check=True)
        env = patch.dict(os.environ, ImageOS='ubuntu22', RUNNER_ARCH='X64',
                         REPO_URL='https://example.test/openwrt', REPO_BRANCH='test',
                         TARGET='x86-test')
        env.start()
        self.addCleanup(env.stop)
        self.base = fingerprints(self.source)

    def write(self, name, text):
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def git(self, *args):
        subprocess.run(['git', '-C', str(self.source), *args], check=True,
                       stdout=subprocess.DEVNULL)

    def test_packaging_only(self):
        for name in ['image.mk', 'image-commands.mk', 'package-pack.mk']:
            self.write('include/' + name, 'packaging change')
        self.git('add', 'include')
        self.assertEqual(self.base, fingerprints(self.source))

    def test_native_rust(self):
        (self.source / 'feeds/packages/lang/rust/Makefile').unlink()
        self.assertFalse(fingerprints(self.source)['rust_key'])
        self.write('tools/rust/Makefile', 'native')
        self.git('add', 'tools')
        self.assertFalse(fingerprints(self.source)['rust_key'])
        self.write('.config', self.config + 'CONFIG_USE_RUST_BUILD=y\n')
        self.assertTrue(fingerprints(self.source)['rust_key'])

    def test_application_changes_do_not_invalidate(self):
        self.write('.config', self.config + 'CONFIG_PACKAGE_example=y\n'
                   'CONFIG_LUCI_LANG_en=y\nCONFIG_NIKKI_EXTRA_FEATURE=y\n')
        self.assertEqual(self.base, fingerprints(self.source))

    def test_generated_files_and_unrelated_source_ignored(self):
        self.write('include/generated.stamp', 'new timestamp')
        self.write('package/example/Makefile', 'new package')
        self.git('add', 'package')
        self.assertEqual(self.base, fingerprints(self.source))

    def test_toolchain_changes_invalidate_both(self):
        for name in ['toolchain/gcc/Makefile', 'include/host-build.mk', 'tools/Makefile']:
            self.write(name, 'changed compiler rule')
            result = fingerprints(self.source)
            self.assertNotEqual(self.base['toolchain_key'], result['toolchain_key'])
            self.assertNotEqual(self.base['rust_key'], result['rust_key'])
            self.write(name, 'test build rule\n')

    def test_rust_changes_only_invalidate_rust(self):
        self.write('feeds/packages/lang/rust/Makefile', 'PKG_VERSION:=1.97.0\n')
        result = fingerprints(self.source)
        self.assertEqual(self.base['toolchain_key'], result['toolchain_key'])
        self.assertNotEqual(self.base['rust_key'], result['rust_key'])

    def test_abi_changes_invalidate(self):
        self.write('.config', self.config.replace('generic', 'different-cpu'))
        self.assertNotEqual(self.base['rust_key'], fingerprints(self.source)['rust_key'])

    def test_disabled_flags_and_new_inactive_symbols_are_stable(self):
        self.write('.config', self.config + '# CONFIG_TARGET_NEW_PLATFORM is not set\n')
        self.assertEqual(self.base, fingerprints(self.source))
        self.write('.config', self.config.replace('CONFIG_USE_MUSL=y', '# CONFIG_USE_MUSL is not set'))
        self.assertNotEqual(self.base['rust_key'], fingerprints(self.source)['rust_key'])

    def test_target_and_host_partition(self):
        with patch.dict(os.environ, TARGET='arm-test'):
            self.assertNotEqual(self.base['rust_key'], fingerprints(self.source)['rust_key'])
        with patch.dict(os.environ, RUNNER_ARCH='ARM64'):
            self.assertNotEqual(self.base['rust_key'], fingerprints(self.source)['rust_key'])


if __name__ == '__main__':
    unittest.main()
