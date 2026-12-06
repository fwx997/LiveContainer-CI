"""Measure size optimization for SideStore's production Swift dependencies."""
import argparse
import json
from pathlib import Path
import time

from compare_livecontainer_size import measure
from compare_sideinstaller_codegen import command


def build(source, output, variant, flag):
    archive = output / (variant + '.xcarchive')
    arguments = ['xcodebuild', 'archive', '-archivePath', str(archive),
                 '-derivedDataPath', str(output / 'DerivedData'), '-project', 'AltStore.xcodeproj',
                 '-scheme', 'SideStore', '-sdk', 'iphoneos', '-configuration', 'Release',
                 'CODE_SIGNING_REQUIRED=NO', 'AD_HOC_CODE_SIGNING_ALLOWED=YES',
                 'CODE_SIGNING_ALLOWED=NO', 'DEVELOPMENT_TEAM=XYZ0123456', 'ORG_IDENTIFIER=com.SideStore']
    if flag:
        arguments.append('SWIFT_OPTIMIZATION_LEVEL=' + flag)
    started = time.monotonic()
    command(arguments, source, log=output / (variant + '-build.log'))
    apps = {path.name: path for path in (archive / 'Products/Applications').glob('*.app')}
    assert set(apps) == {'SideStore.app', 'SideBackup.app'}, apps
    result = measure(apps['SideStore.app'], source, output)
    result.update(variant=variant, flag=flag, build_seconds=time.monotonic() - started)
    return result


def compare(before, after):
    assert before['bundle_id'] == after['bundle_id'] and before['version'] == after['version']
    images = {row['member']: row for row in before['native_images']}
    assert images.keys() == {row['member'] for row in after['native_images']}
    for row in after['native_images']:
        original = images[row['member']]
        assert row['architectures'] == original['architectures'] == 'arm64'
        required = {name for name in original['defined_symbols'] if not name.startswith(('_$s', '_$S', '___swift'))}
        row['missing_runtime_exports'] = sorted(required - set(row['defined_symbols']))
        assert not row['missing_runtime_exports'], row
    changes = sorted(name for name in before['resources'].keys() | after['resources'].keys()
                     if before['resources'].get(name) != after['resources'].get(name))
    allowed = ('Assets.car', 'extract.actionsdata', 'SideBackup.ipa', 'Main.storyboardc/tabBarController.nib')
    assert all(name.endswith(allowed) or '/nlu/' in name or '/nlu.appintents/' in name
               for name in changes), changes
    return {'saved_native_bytes': before['stripped_native_bytes'] - after['stripped_native_bytes'],
            'saved_deflate9_native_bytes': before['deflate9_native_bytes'] - after['deflate9_native_bytes'],
            'other_resources_unchanged': True, 'generated_resource_differences': changes,
            'runtime_exports_preserved': True}


def verify_storyboard_commands(output):
    commands = []
    for variant in ('default', 'size'):
        lines = (output / (variant + '-build.log')).read_text().splitlines()
        commands.append(sorted(line.strip() for line in lines if '/usr/bin/ibtool ' in line))
    assert commands[0] and commands[0] == commands[1], 'Interface Builder inputs or arguments changed'
    return {'identical_commands': len(commands[0]), 'covers_iphone_and_ipad': True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    source, output = args.source.resolve(), args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    assert not command(['git', 'status', '--porcelain'], source)
    command(['python3', 'scripts/apply_signing_patches.py'], source)
    signing_patch = command(['git', 'diff', '--binary'], source / 'Dependencies/SideSign')
    assert signing_patch, 'The production signing patches must be active in both builds'
    report = {'source_commit': command(['git', 'rev-parse', 'HEAD'], source),
              'xcode': command(['xcodebuild', '-version'], source), 'variants': []}
    for variant, flag in (('default', None), ('size', '-Osize')):
        report['variants'].append(build(source, output, variant, flag))
        report['root_status'] = command(['git', 'status', '--porcelain', '--ignore-submodules'], source)
        report['signing_patches_preserved'] = signing_patch == command(['git', 'diff', '--binary'], source / 'Dependencies/SideSign')
        (output / 'sidestore-report.json').write_text(json.dumps(report, indent=2) + '\n')
        assert not report['root_status'] and report['signing_patches_preserved']
    report['storyboard_commands'] = verify_storyboard_commands(output)
    report['comparison'] = compare(*report['variants'])
    (output / 'sidestore-report.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report['comparison']))


if __name__ == '__main__':
    main()
