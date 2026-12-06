"""Isolated feature trials with source restoration and linked API checks."""
from contextlib import contextmanager
import hashlib
import re
import subprocess
import tomllib


FFI_FEATURES = [
    'aws-lc', 'afc', 'amfi', 'core_device_proxy', 'crashreportcopymobile',
    'cryptexd', 'debug_proxy', 'dvt', 'heartbeat', 'house_arrest',
    'installation_proxy', 'location_simulation', 'misagent',
    'mobile_image_mounter', 'pair', 'remote_pairing', 'rsd', 'tcp',
    'tunnel_tcp_stack', 'usbmuxd', 'xpc',
]
TOKIO_FEATURES = ['rt-multi-thread', 'net', 'macros', 'fs', 'sync', 'time', 'io-util']
TRIAL_FILES = ['rust-core/Cargo.toml', 'rust-core/vendor/idevice-ffi/Cargo.toml', 'project.yml']
GENERATED_FILES = [
    'rust-core/Cargo.lock', 'rust-core/vendor/idevice-ffi/Cargo.lock',
    'rust-core/vendor/idevice-ffi/idevice.h', 'rust-core/vendor/cpp/include/idevice.h',
]


def replace_once(path, before, after):
    text = path.read_text()
    assert text.count(before) == 1, str(path)
    path.write_text(text.replace(before, after))


def edit_features(source, variant):
    if '+swift' in variant:
        replace_once(source / 'project.yml', 'settings:\n  base:\n',
                     'settings:\n  configs:\n    Release:\n      SWIFT_OPTIMIZATION_LEVEL: "-Osize"\n  base:\n')
    if '+ffi' not in variant:
        return
    replace_once(source / TRIAL_FILES[0], '  "full",\n  "aws-lc",',
                 '\n'.join('  "' + name + '",' for name in FFI_FEATURES))
    replace_once(source / TRIAL_FILES[1], 'usbmuxd = ["idevice/usbmuxd"]',
                 'usbmuxd = ["idevice/usbmuxd", "dep:futures"]')
    if '+tokio' in variant:
        features = ', '.join('"' + name + '"' for name in TOKIO_FEATURES)
        replace_once(source / TRIAL_FILES[1], 'tokio = { version = "1.44.1", features = ["full"] }',
                     'tokio = { version = "1.44.1", features = [' + features + '] }')


def lock_versions(data):
    return {(row['name'], row['version'], row.get('source'))
            for row in tomllib.loads(data.decode())['package']}


@contextmanager
def feature_experiment(source, variant, report):
    paths = [source / name for name in TRIAL_FILES + GENERATED_FILES]
    originals = {path: path.read_bytes() for path in paths}
    report.update(variant=variant, changes=[], restored=False)
    try:
        edit_features(source, variant)
        yield
    finally:
        report['status_before_restore'] = subprocess.check_output(
            ['git', 'status', '--porcelain'], cwd=source, text=True)
        report['diff_before_restore'] = subprocess.check_output(
            ['git', 'diff', '--stat'], cwd=source, text=True)
        for path, before in originals.items():
            after = path.read_bytes()
            if after == before:
                continue
            item = {'path': path.relative_to(source).as_posix(),
                    'before_sha256': hashlib.sha256(before).hexdigest(),
                    'after_sha256': hashlib.sha256(after).hexdigest()}
            if path.name == 'Cargo.lock':
                item['new_package_versions'] = sorted(lock_versions(after) - lock_versions(before), key=str)
            report['changes'].append(item)
            path.write_bytes(before)
        report['restored'] = all(path.read_bytes() == data for path, data in originals.items())
        assert report['restored']
        assert all(not row.get('new_package_versions') for row in report['changes']), report['changes']


def expected_ffi(source, baseline_symbols):
    declarations = set()
    for path in (source / 'rust-core/vendor/idevice-ffi/src').rglob('*.rs'):
        declarations.update(re.findall(r'pub\s+(?:unsafe\s+)?extern\s+"C"\s+fn\s+(\w+)', path.read_text()))
    baseline = {name.removeprefix('_') for name in baseline_symbols}
    referenced = set()
    for path in (source / 'ios-app').rglob('*.swift'):
        text = re.sub(r'/\*.*?\*/|//[^\n]*', '', path.read_text(), flags=re.S)
        referenced.update(re.findall(r'\b([A-Za-z_]\w*)\s*\(', text))
    required = declarations & referenced & baseline
    assert len(required) >= 85, len(required)
    return sorted(required)


def verify_ffi_surface(expectation, candidate_symbols):
    actual = {name.removeprefix('_') for name in candidate_symbols}
    missing = sorted(set(expectation) - actual)
    assert not missing, missing
    return {'required_count': len(expectation), 'missing': missing}
