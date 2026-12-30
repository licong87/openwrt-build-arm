#!/usr/bin/env python3
"""Stable, explainable cache keys for OpenWrt build tools and Rust archives."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

# Keep ABI, compiler and build switches; exclude application/theme selections.
RELEVANT = re.compile(
    r'^(TARGET_|ARCH(?:_|$)|CPU_|FPU|SOFT_FLOAT|HAS_FPU|HAS_.*ABI|'
    r'USE_|GCC|BINUTILS|LIBC|MUSL|GLIBC|UCLIBC|TOOLCHAIN|EXTERNAL_TOOLCHAIN|'
    r'NATIVE_TOOLCHAIN|EXTRA_|PKG_|CCACHE|RUST_|DEBUG|ENABLE_LTO|'
    r'SSP|FORTIFY|BUILD_NLS|BUILD_SUFFIX|SDK|REPRODUCIBLE|LINUX_|KERNEL_HEADERS)')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def config_values(source):
    values = {}
    for line in (source / '.config').read_text().splitlines():
        match = re.fullmatch(r'CONFIG_([A-Za-z0-9_]+)=(.*)', line)
        if match and RELEVANT.match(match[1]):
            values[match[1]] = match[2]
    if not values.get('TARGET_BOARD') or not values.get('TARGET_SUBTARGET'):
        raise ValueError('Run make defconfig before computing cache fingerprints')
    return dict(sorted(values.items()))


def rust_makefile(source):
    native = source / 'tools/rust/Makefile'
    return native if native.is_file() else source / 'feeds/packages/lang/rust/Makefile'


def tree_hash(root, paths, exclude=()):
    h = hashlib.sha256()
    files = set()
    for relative in paths:
        path = root / relative
        if path.is_dir():
            # Tracked files only: generated stamps/metadata must not change keys.
            names = subprocess.check_output(
                ['git', '-C', str(root), 'ls-files', '-z', '--', relative])
            files.update(root / os.fsdecode(p) for p in names.split(b'\0') if p)
        elif path.is_file():
            files.add(path)
    files.difference_update(root / name for name in exclude)
    if not files:
        raise ValueError(f'No build rules found: {paths}')
    for path in sorted(files):
        h.update(str(path.relative_to(root)).encode() + b'\0' + path.read_bytes() + b'\0')
    return h.hexdigest()


def fingerprints(source):
    config = config_values(source)
    environment = {name: os.environ.get(name, '') for name in
                   ('ImageOS', 'RUNNER_ARCH', 'REPO_URL', 'REPO_BRANCH', 'TARGET')}
    environment['host_cc'] = subprocess.check_output(
        ['gcc', '-dumpfullversion', '-dumpversion'], text=True).strip()
    environment['libc'] = os.confstr('CS_GNU_LIBC_VERSION') if os.name == 'posix' and hasattr(os, 'confstr') and 'CS_GNU_LIBC_VERSION' in os.confstr_names else ''
    board = config['TARGET_BOARD'].strip('"')
    subtarget = config['TARGET_SUBTARGET'].strip('"')
    components = {
        'environment': sha(json.dumps(environment, sort_keys=True).encode()),
        'target_config': sha(json.dumps(config, sort_keys=True).encode()),
        'build_rules': tree_hash(source, ['rules.mk', 'include'], (
            'include/image.mk', 'include/image-commands.mk', 'include/package-pack.mk')),
        'tools': tree_hash(source, ['tools']),
        'toolchain': tree_hash(source, ['toolchain']),
        'target_rules': tree_hash(source, [f'target/linux/{board}/Makefile',
                                          f'target/linux/{board}/{subtarget}/target.mk']),
    }
    toolchain = sha(json.dumps(components, sort_keys=True).encode())
    makefile = rust_makefile(source)
    rust = dict(components)
    enabled = makefile.is_file()
    if makefile == source / 'tools/rust/Makefile':
        enabled = config.get('USE_RUST_BUILD') == 'y'
        rust['rust_package'] = 'tools/rust'  # already hashed in tools
    elif enabled:
        rust['rust_package'] = tree_hash(source / 'feeds/packages', ['lang/rust'])
    if not enabled:
        print('Rust archive cache disabled: no supported source build')
    rust['rust_cache_logic'] = sha(Path(__file__).with_name('RustToolchainCache.py').read_bytes())
    rust['compatibility'] = sha(Path(__file__).with_name('BuildCompatibility.py').read_bytes())
    # The algorithm is versioned; diagnostic-only changes do not invalidate caches.
    return {
        'schema': 2, 'config': config, 'environment': environment,
        'components': components, 'rust_components': rust,
        'toolchain_key': 'toolchain-v2-' + toolchain,
        'rust_key': 'rust-dist-v2-' + sha(json.dumps(rust, sort_keys=True).encode()) if enabled else '',
    }


if __name__ == '__main__':
    report = fingerprints(Path('openwrt'))
    Path('cache-fingerprints.json').write_text(json.dumps(report, indent=2, sort_keys=True) + '\n')
    print(json.dumps(report, indent=2, sort_keys=True))
    with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
        out.write(f"toolchain_key={report['toolchain_key']}\nrust_key={report['rust_key']}\n")
    with open(os.environ['GITHUB_ENV'], 'a') as out:
        out.write(f"RUST_CACHE_KEY={report['rust_key']}\n")
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as out:
            out.write('### Build cache fingerprints\n```json\n' + json.dumps(report, indent=2, sort_keys=True) + '\n```\n')
