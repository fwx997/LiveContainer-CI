"""Compare native SideInstaller codegen without changing its checked-out sources."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import time
import zipfile
import zlib

from size_feature_experiment import expected_ffi, feature_experiment, verify_ffi_surface


def command(arguments, root, *, environment=None, log=None):
    if log is None:
        return subprocess.check_output(arguments, cwd=root, env=environment, text=True).strip()
    with log.open('w') as stream:
        subprocess.run(arguments, cwd=root, env=environment, stdout=stream, stderr=subprocess.STDOUT,
                       check=True, timeout=2700)


def deflate(data):
    compressor = zlib.compressobj(9, zlib.DEFLATED, -15)
    packed = compressor.compress(data) + compressor.flush()
    assert zlib.decompress(packed, -15) == data
    return len(packed)


def measure(ipa, output, source):
    buffer = io.BytesIO()
    images = []
    with zipfile.ZipFile(ipa) as archive, zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as packed:
        assert archive.testzip() is None
        metadata = plistlib.loads(archive.read('Payload/SideInstaller.app/Info.plist'))
        for item in archive.infolist():
            data = archive.read(item)
            packed.writestr(item, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
            if data[:4] not in (b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe'):
                continue
            path = output / ('image-' + str(len(images)))
            path.write_bytes(data)
            symbols = command(['xcrun', 'nm', '-gjU', str(path)], source).splitlines()
            ffi = sorted(name for name in symbols if name.startswith(('_si_', '_sideinstaller_')))
            images.append({'member': item.filename, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
                           'deflate9_bytes': deflate(data), 'ffi_symbols': ffi,
                           'defined_symbols': sorted(symbols),
                           'architectures': command(['lipo', '-archs', str(path)], source)})
            path.unlink()
    data = buffer.getvalue()
    return {'ipa_bytes': ipa.stat().st_size, 'ipa_sha256': hashlib.sha256(ipa.read_bytes()).hexdigest(),
            'deflate9_ipa_bytes': len(data), 'nested_deflate9_ipa_bytes': deflate(data), 'native_images': images,
            'bundle_id': metadata['CFBundleIdentifier'], 'version': metadata['CFBundleShortVersionString']}


def build(source, output, variant, units):
    project = source / 'SideInstaller.xcodeproj'
    assert not project.exists(), 'Expected an isolated source checkout without a generated Xcode project'
    log = output / f'{variant}-build.log'
    ipa = output / f'SideInstaller-{variant}.ipa'
    environment = dict(os.environ, CARGO_PROFILE_RELEASE_CODEGEN_UNITS=str(units),
                       INCLUDE_BOOTSTRAP='0', REBUILD_RUST='1', VERSION='2.4.1',
                       BUILD_NUMBER='20261206.117', OUTPUT=str(ipa), PYTHONDONTWRITEBYTECODE='1')
    started = time.monotonic()
    try:
        command(['bash', 'scripts/build-ipa.sh'], source, environment=environment, log=log)
        result = measure(ipa, output, source)
        result.update(variant=variant, codegen_units=units, build_seconds=time.monotonic() - started)
        return result
    finally:
        if project.exists():
            assert project.parent == source and project.name == 'SideInstaller.xcodeproj'
            assert not project.is_symlink()
            shutil.rmtree(project)


def cargo_evidence(source, output, variant):
    for name, arguments in {
        'cargo-features.txt': ['cargo', 'tree', '--manifest-path', 'rust-core/Cargo.toml', '--locked',
                               '--target', 'aarch64-apple-ios', '-e', 'features'],
        'cargo-metadata.json': ['cargo', 'metadata', '--manifest-path', 'rust-core/Cargo.toml', '--locked',
                                '--filter-platform', 'aarch64-apple-ios', '--format-version', '1'],
    }.items():
        (output / f'{variant}-{name}').write_text(command(arguments, source) + '\n')


def compare(source, before, after):
    before_images = {row['member']: row for row in before['native_images']}
    after_images = {row['member']: row for row in after['native_images']}
    assert before_images.keys() == after_images.keys()
    for name, image in before_images.items():
        candidate = after_images[name]
        assert image['ffi_symbols'] == candidate['ffi_symbols'], name
        assert image['architectures'] == candidate['architectures'] == 'arm64'
        if image['ffi_symbols']:
            expectation = expected_ffi(source, image['defined_symbols'])
            candidate['ffi_surface_check'] = verify_ffi_surface(expectation, candidate['defined_symbols'])
    assert any(image['ffi_symbols'] for image in before_images.values()), 'Missing public FFI symbol check'
    assert before['bundle_id'] == after['bundle_id'] and before['version'] == after['version']
    return {'variant': after['variant'],
            'saved_native_bytes': sum(row['bytes'] for row in before_images.values()) - sum(row['bytes'] for row in after_images.values()),
            'saved_deflate9_ipa_bytes': before['deflate9_ipa_bytes'] - after['deflate9_ipa_bytes'],
            'saved_nested_deflate9_bytes': before['nested_deflate9_ipa_bytes'] - after['nested_deflate9_ipa_bytes']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--variants', default='cgu16,cgu1,cgu1+ffi,cgu1+ffi+tokio')
    args = parser.parse_args()
    source, output = args.source.resolve(), args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    assert not command(['git', 'status', '--porcelain'], source)
    manifest = (source / 'rust-core/Cargo.toml').read_text()
    assert re.search(r'\[profile.release\]\s+opt-level = 3\s+lto = "thin"\s*$', manifest)
    report = {'source_commit': command(['git', 'rev-parse', 'HEAD'], source),
              'rustc': command(['rustc', '--version', '--verbose'], source),
              'xcode': command(['xcodebuild', '-version'], source),
              'profile': {'optimization': 3, 'lto': 'thin', 'panic': 'unwind'}, 'variants': []}
    variants = args.variants.split(',')
    assert len(variants) >= 2 and len(variants) == len(set(variants))
    assert set(variants) <= {'cgu16', 'cgu1', 'cgu1+ffi', 'cgu1+ffi+tokio', 'cgu1+ffi+tokio+swift'}
    for variant in variants:
        units = 16 if variant == 'cgu16' else 1
        experiment = {}
        try:
            with feature_experiment(source, variant, report=experiment):
                result = build(source, output, variant, units)
                cargo_evidence(source, output, variant)
        finally:
            (output / f'{variant}-source-changes.json').write_text(json.dumps(experiment, indent=2) + '\n')
        report['variants'].append(result)
        report['comparisons'] = [compare(source, report['variants'][0], row) for row in report['variants'][1:]]
        report['source_status'] = command(['git', 'status', '--porcelain'], source)
        report['source_tree_unchanged'] = not bool(report['source_status'])
        (output / 'codegen-report.json').write_text(json.dumps(report, indent=2) + '\n')
        assert report['source_tree_unchanged'], report['source_status']
    report['native_ffi_and_architectures_preserved'] = True
    (output / 'codegen-report.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report['comparisons']))


if __name__ == '__main__':
    main()
