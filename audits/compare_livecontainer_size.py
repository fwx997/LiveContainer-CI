"""Measure the production LiveContainer archive with Swift's size optimization."""
import argparse
import hashlib
import json
from pathlib import Path
import plistlib
import shutil
import time

from compare_sideinstaller_codegen import command, deflate


CONFIGURED_FILES = ['LiveContainer.xcodeproj/project.pbxproj', 'LiveContainer/Info.plist']
MACHO_MAGICS = {b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe'}


def measure(app, source, output):
    images, resources = [], {}
    for path in sorted(app.rglob('*')):
        if not path.is_file() or path.is_symlink():
            continue
        data = path.read_bytes()
        name = path.relative_to(app).as_posix()
        if data[:4] not in MACHO_MAGICS:
            if '_CodeSignature/' not in name:
                resources[name] = hashlib.sha256(data).hexdigest()
            if name.endswith('extract.actionsdata'):
                metadata = json.loads(data)
                (output / (app.parents[2].stem + '-' + name.replace('/', '_') + '.json')).write_text(
                    json.dumps(metadata, sort_keys=True, indent=2) + '\n')
            continue
        copied = output / ('image-' + str(len(images)))
        shutil.copy2(path, copied)
        symbols = command(['xcrun', 'nm', '-gjU', str(copied)], source).splitlines()
        command(['xcrun', 'strip', '-x', str(copied)], source)
        stripped = copied.read_bytes()
        images.append({'member': name, 'archive_bytes': len(data), 'stripped_bytes': len(stripped),
                       'deflate9_bytes': deflate(stripped),
                       'sha256': hashlib.sha256(stripped).hexdigest(),
                       'architectures': command(['lipo', '-archs', str(copied)], source),
                       'defined_symbols': sorted(symbols)})
        copied.unlink()
    metadata = plistlib.loads((app / 'Info.plist').read_bytes())
    return {'native_images': images, 'resources': resources,
            'bundle_id': metadata['CFBundleIdentifier'],
            'version': metadata['CFBundleShortVersionString'],
            'stripped_native_bytes': sum(row['stripped_bytes'] for row in images),
            'deflate9_native_bytes': sum(row['deflate9_bytes'] for row in images)}


def build(source, output, variant, flag):
    archive = output / (variant + '.xcarchive')
    arguments = ['xcodebuild', 'archive', '-archivePath', str(archive),
                 '-derivedDataPath', str(output / 'DerivedData'), '-scheme', 'LiveContainer',
                 '-project', 'LiveContainer.xcodeproj', '-sdk', 'iphoneos', '-arch', 'arm64',
                 '-configuration', 'Release']
    if flag:
        arguments.append('SWIFT_OPTIMIZATION_LEVEL=' + flag)
    started = time.monotonic()
    command(arguments, source, log=output / (variant + '-build.log'))
    apps = list((archive / 'Products/Applications').glob('*.app'))
    assert len(apps) == 1, apps
    result = measure(apps[0], source, output)
    result.update(variant=variant, flag=flag, build_seconds=time.monotonic() - started)
    return result


def compare(before, after):
    assert before['bundle_id'] == after['bundle_id'] and before['version'] == after['version']
    images = {row['member']: row for row in before['native_images']}
    assert images.keys() == {row['member'] for row in after['native_images']}
    for row in after['native_images']:
        original = images[row['member']]
        assert row['architectures'] == original['architectures'] == 'arm64'
        # Preserve exported C/Objective-C runtime entry points. Swift optimizer
        # helper symbols may differ; record all of them for review.
        required = {name for name in original['defined_symbols'] if not name.startswith(('_$s', '_$S', '___swift'))}
        row['missing_runtime_exports'] = sorted(required - set(row['defined_symbols']))
        assert not row['missing_runtime_exports'], row
    changes = sorted(name for name in before['resources'].keys() | after['resources'].keys()
                     if before['resources'].get(name) != after['resources'].get(name))
    # actool and the App Intents extractor contain per-build identifiers. The
    # source tree is restored and checked separately; record their raw changes
    # rather than treating generated catalog bytes as product source changes.
    allowed = ('Assets.car', 'extract.actionsdata')
    assert all(name.endswith(allowed) or '/nlu/' in name or '/nlu.appintents/' in name
               for name in changes), changes
    return {'saved_native_bytes': before['stripped_native_bytes'] - after['stripped_native_bytes'],
            'saved_deflate9_native_bytes': before['deflate9_native_bytes'] - after['deflate9_native_bytes'],
            'other_resources_unchanged': True, 'generated_resource_differences': changes,
            'runtime_exports_preserved': True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    source, output = args.source.resolve(), args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    assert not command(['git', 'status', '--porcelain'], source)
    originals = {source / name: (source / name).read_bytes() for name in CONFIGURED_FILES}
    report = {'source_commit': command(['git', 'rev-parse', 'HEAD'], source),
              'xcode': command(['xcodebuild', '-version'], source), 'variants': []}
    try:
        command(['python3', '.github/configure_combined_build.py', '--build-number', '20261206.117',
                 '--package-revision', 'native-size-comparison'], source)
        for variant, flag in (('default', None), ('size', '-Osize')):
            report['variants'].append(build(source, output, variant, flag))
            (output / 'livecontainer-report.json').write_text(json.dumps(report, indent=2) + '\n')
        report['comparison'] = compare(*report['variants'])
    finally:
        for path, data in originals.items():
            path.write_bytes(data)
        report['source_status'] = command(['git', 'status', '--porcelain'], source)
        report['source_tree_unchanged'] = not bool(report['source_status'])
        (output / 'livecontainer-report.json').write_text(json.dumps(report, indent=2) + '\n')
    assert report['source_tree_unchanged'], report['source_status']
    print(json.dumps(report['comparison']))


if __name__ == '__main__':
    main()
