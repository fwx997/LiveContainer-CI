"""Exercise three-app delivery from CI transport through the final verifier."""

from pathlib import Path
import hashlib
import json
import plistlib
import struct
import sys
import unittest
from unittest.mock import patch
from urllib.parse import quote
import zipfile


SIBOOT = Path(__file__).resolve().parents[1]
WORKSPACE = SIBOOT.parents[1]
sys.path.insert(0, str(SIBOOT))
sys.path.insert(0, str(WORKSPACE / "LC-upstream-20261121/.github/tests"))

import package_triple
import verify_triple
import test_three_app_packaging as lc_fixtures


def bootstrap_fixture():
    marker = b"\0siboot " + package_triple.CORE_VERSION.encode() + b"\0--certificate\0"
    ident = b"\x7fELF\x02\x01\x01" + b"\0" * 9
    header = struct.pack("<16sHHIQQQIHHHHHH", ident, 2, 183, 1, 0, 64, 0, 0, 64, 56, 1, 0, 0, 0)
    size = len(header) + 56 + len(marker)
    segment = struct.pack("<IIQQQQQQ", 1, 5, 0, 0, 0, size, size, 4096)
    return header + segment + marker


def replace_zip_member(path, target, replacement):
    with zipfile.ZipFile(path) as archive:
        members = [(item, archive.read(item.filename)) for item in archive.infolist()]
    with zipfile.ZipFile(path, "w") as archive:
        for item, data in members:
            archive.writestr(item, replacement if item.filename == target else data)


class TripleDeliveryTests(unittest.TestCase):
    commit = "1234567890abcdef1234567890abcdef12345678"
    config = {"primary": "https://example.com/private", "secondary": "https://mirror.example.com/private"}

    def setUp(self):
        # Reuse the real embedding fixture, including the converter boundary;
        # prepare() and verify() below are the production delivery functions.
        self.fixture = lc_fixtures.ThreeAppPackagingTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root
        self.fixture.update = self.config["primary"] + "/triple/LiveContainer-triple-local.zip"
        self.fixture.embed_installer()
        self.binary = bootstrap_fixture()
        info_path = self.fixture.host / "Info.plist"
        info = plistlib.loads(info_path.read_bytes())
        info["LCRecoveryBootstrapSHA256"] = package_triple.sha(self.binary)
        info_path.write_bytes(plistlib.dumps(info))
        self.combined = self.fixture.package()
        self.transport = self.root / "SideInstaller-transport.ipa"
        self.write_transport(self.commit)
        self.sequence = 0
        self.configuration = patch.object(package_triple.legacy, "configuration", return_value=self.config)
        self.configuration.start()
        self.addCleanup(self.configuration.stop)

    def write_transport(self, commit):
        prefix = package_triple.BOOTSTRAP_PREFIX
        lock = (SIBOOT / "source/SideInstaller/bootstrap/Cargo.lock").read_bytes()
        with zipfile.ZipFile(self.fixture.installer) as source, zipfile.ZipFile(self.transport, "w") as archive:
            for item in source.infolist():
                if item.filename.startswith(prefix):
                    continue
                archive.writestr(item, source.read(item.filename))
            archive.writestr(prefix + "source-commit.txt", commit + "\n")
            archive.writestr(prefix + "siboot-aarch64", self.binary)
            archive.writestr(prefix + "SHA256SUMS", package_triple.sha(self.binary) + "  CertificateReuseBuild/siboot-aarch64\n")
            archive.writestr(prefix + "bootstrap-Cargo.lock", lock)

    def prepare(self, commit=None, ci_run=45179666979, **kwargs):
        self.sequence += 1
        output = self.root / f"delivery-{self.sequence}"
        manifest = package_triple.prepare(self.combined, self.transport, self.fixture.sidestore,
                                         commit or self.commit, output, ci_run=ci_run, **kwargs)
        return output, manifest

    def assert_installer_record(self, output, manifest):
        outer = json.loads((output / "manifest.json").read_bytes())
        with zipfile.ZipFile(output / manifest["package"]["name"]) as archive:
            inner = json.loads(archive.read("siboot-local/manifest.json"))
        self.assertEqual(outer["installer_build"], manifest["installer_build"])
        self.assertEqual(inner["installer_build"], manifest["installer_build"])

    def test_combined_actions_repository_is_recorded_in_both_manifests(self):
        output, manifest = self.prepare(actions_repository="fwx997/LiveContainer-CI")
        self.assert_installer_record(output, manifest)
        installer = manifest["installer_build"]
        self.assertEqual(installer["repository"], "fwx997/LiveContainer-CI")
        self.assertEqual(installer["actions_run"], manifest["build_run"])
        self.assertNotIn("application_actions_run", installer)
        self.assertEqual(installer["source_repository"], "fwx997/SideInstaller")

    def test_combined_actions_host_reuse_preserves_original_bootstrap_run(self):
        output, manifest = self.prepare(actions_repository="fwx997/LiveContainer-CI", bootstrap_run=123)
        self.assert_installer_record(output, manifest)
        installer = manifest["installer_build"]
        self.assertEqual(installer["repository"], "fwx997/LiveContainer-CI")
        self.assertEqual(installer["actions_run"], 123)
        self.assertEqual(installer["application_actions_run"], manifest["build_run"])
        self.assertEqual(installer["source_commit"], self.commit)
        self.assertEqual((output / "siboot-aarch64").read_bytes(), self.binary)

    def test_actions_repository_rejects_other_repositories(self):
        with self.assertRaisesRegex(ValueError, "Actions repository"):
            self.prepare(actions_repository="fwx997/SideStore")

    def test_actions_repository_rejects_codemagic_run(self):
        with self.assertRaisesRegex(ValueError, "Actions repository"):
            self.prepare(actions_repository="fwx997/LiveContainer-CI", ci_run="a" * 24)

    def test_prepare_builds_one_install_package_with_matching_source_and_hashes(self):
        output, manifest = self.prepare()
        result = verify_triple.verify(output)
        self.assertEqual(result["build"], self.fixture.host_info["CFBundleVersion"])
        self.assertEqual(result["bootstrap"], package_triple.CORE_VERSION)
        self.assertEqual(manifest["source_commit"], self.commit)
        self.assertEqual(manifest["installer_build"]["repository"], "fwx997/SideStore")
        self.assertFalse(manifest["ios_install_tested"])

        source = json.loads((output / "source.json").read_text(encoding="utf-8"))["apps"][0]
        version = source["versions"][0]
        self.assertEqual(source["buildVersion"], self.fixture.host_info["CFBundleVersion"])
        self.assertEqual(version["buildVersion"], source["buildVersion"])
        self.assertEqual(version["version"], source["version"])
        self.assertEqual(version["downloadURL"], self.fixture.update)
        self.assertEqual(version["sha256"], manifest["package"]["sha256"])
        self.assertEqual(manifest["source_sha256"], package_triple.sha((output / "source.json").read_bytes()))

        local = (output / "install-local.sh").read_text(encoding="utf-8")
        self.assertEqual(manifest["package"]["name"], "LiveContainer-triple-local.zip")
        self.assertIn('archive="$folder/LiveContainer-triple-local.zip"', local)
        self.assertNotIn(source["buildVersion"], local)
        with zipfile.ZipFile(output / manifest["package"]["name"]) as archive:
            installer = archive.read("siboot-local/install.sh").decode()
            payload = archive.read("siboot-local/assets/" + package_triple.IPA_NAME)
            self.assertEqual(payload, self.combined.read_bytes())
            self.assertIn("siboot-local/assets/siboot-aarch64", archive.namelist())
            entry = archive.read("siboot-local/install-local.sh")
            with zipfile.ZipFile(self.combined) as app:
                self.assertEqual(entry, app.read("Payload/LiveContainer.app/Recovery/install-local.sh"))
            self.assertEqual(entry.decode().rstrip("\n"), local)
            self.assertEqual(manifest["recovery_entry_sha256"], package_triple.sha(entry))
            self.assertIn('"$core" --home "$state" --ipa "$ipa" "$@"', installer)
            self.assertIn('ipa="$cache/LiveContainer+SideStore+SideInstaller.ipa"', installer)
            self.assertIn('export TMPDIR="$work"', installer)
            self.assertNotIn("SideInstaller-2.1.1-reuse.1.ipa", installer)
            self.assertNotIn("siboot-core-0.20.1-reuse.1", installer)
            self.assertNotIn("\r", installer)
        with zipfile.ZipFile(output / "SideInstaller-source.ipa") as standalone:
            self.assertTrue(all(item.startswith("Payload/") for item in standalone.namelist()))

    def test_network_assistant_is_identical_in_application_archive_and_public_download(self):
        output, manifest = self.prepare()
        name = package_triple.NETWORK_HELPER
        data = (output / name).read_bytes()
        self.assertTrue(data.startswith(b"AEA1"))
        self.assertEqual(manifest["network_assistant"]["sha256"], hashlib.sha256(data).hexdigest())
        with zipfile.ZipFile(output / manifest["package"]["name"]) as archive:
            self.assertEqual(archive.read("siboot-local/network/" + name), data)
        with zipfile.ZipFile(output / package_triple.IPA_NAME) as archive:
            self.assertEqual(archive.read("Payload/LiveContainer.app/Recovery/" + name), data)
        from promote_triple import public_files, verify_files
        self.assertIn(name, public_files(manifest))
        verify_files(output)
        (output / name).write_bytes(data + b"changed")
        with self.assertRaisesRegex(ValueError, "assistant|checksum"):
            verify_triple.verify(output)
        with self.assertRaisesRegex(ValueError, "checksum"):
            verify_files(output)

    def test_separately_verified_bootstrap_records_both_sources(self):
        data = self.binary + b"another build"
        with zipfile.ZipFile(self.combined) as archive:
            info, = [n for n in archive.namelist() if n.endswith(".app/Info.plist")]
            plist = plistlib.loads(archive.read(info))
        plist["LCRecoveryBootstrapSHA256"] = package_triple.sha(data)
        replace_zip_member(self.combined, info, plistlib.dumps(plist))
        external = {"source_commit": "b" * 40, "binary": data, "sha256": package_triple.sha(data)}
        path, result = self.prepare(bootstrap_run=123, external_bootstrap=external)
        self.assertEqual(result["source_commit"], self.commit)
        self.assertEqual(result["installer_build"]["source_commit"], external["source_commit"])
        self.assertEqual(result["installer_build"]["repository"], "fwx997/SideInstaller")
        self.assertEqual(result["installer_build"]["actions_run"], 123)
        self.assertEqual(result["installer_build"]["application_actions_run"], result["build_run"])
        self.assertEqual((path / "siboot-aarch64").read_bytes(), data)
        verify_triple.verify(path)
        for name in ("manifest.json", "source.json", "install.sh", "install-local.sh", "README.zh-CN.md"):
            raw = (path / name).read_bytes()
            self.assertEqual(raw, raw.rstrip())

    def test_external_bootstrap_requires_run_commit_digest_and_pinned_ipa(self):
        external = {"source_commit": "c" * 40, "binary": self.binary, "sha256": package_triple.sha(self.binary)}
        with self.assertRaisesRegex(ValueError, "external bootstrap"):
            self.prepare(external_bootstrap=external)
        for field, value in (("source_commit", "abc"), ("sha256", "a" * 64), ("binary", self.binary + b"x")):
            with self.assertRaisesRegex(ValueError, "external bootstrap"):
                self.prepare(bootstrap_run=123, external_bootstrap={**external, field: value})
        data = self.binary + b"unmatched"
        with self.assertRaisesRegex(ValueError, "external recovery core"):
            self.prepare(bootstrap_run=123, external_bootstrap=dict(external, binary=data, sha256=package_triple.sha(data)))

    def test_transport_from_another_ci_commit_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "source commit"):
            self.prepare(commit="f" * 40)

    def test_mirror_downloads_from_its_own_origin_with_identical_install_packages(self):
        icon = (WORKSPACE / "LC-upstream-20261121/Resources/DefaultIcon.png").read_bytes()
        with zipfile.ZipFile(self.combined, "a") as archive:
            archive.writestr("Payload/LiveContainer.app/" + package_triple.ICON_NAME, icon)
        output, manifest = self.prepare()
        mirror = self.root / "overseas"
        base_url = "https://overseas.example.com/private/triple"
        mirrored = package_triple.prepare_mirror(output, mirror, base_url)
        self.assertEqual(verify_triple.verify(mirror), verify_triple.verify(output))
        self.assertEqual(mirrored["package"], manifest["package"])
        for name in (package_triple.IPA_NAME, manifest["package"]["name"], "install-local.sh"):
            self.assertEqual((mirror / name).read_bytes(), (output / name).read_bytes())
        source = json.loads((mirror / "source.json").read_text(encoding="utf-8"))["apps"][0]
        self.assertEqual(source["downloadURL"], base_url + "/LiveContainer-triple-local.zip")
        self.assertEqual(source["versions"][0]["downloadURL"], source["downloadURL"])
        self.assertEqual(mirrored["distribution"]["default_update_url"], self.fixture.update)
        icon_hash = hashlib.sha256(icon).hexdigest()
        self.assertEqual(manifest["icon_sha256"], icon_hash)
        for directory, origin in ((output, self.config["primary"] + "/triple"), (mirror, base_url)):
            app = json.loads((directory / "source.json").read_text(encoding="utf-8"))["apps"][0]
            self.assertEqual(app["iconURL"], f"{origin}/{package_triple.ICON_NAME}?v={icon_hash[:16]}")
            self.assertEqual((directory / package_triple.ICON_NAME).read_bytes(), icon)
        script = (mirror / "install.sh").read_text(encoding="utf-8")
        self.assertIn(base_url, script)
        self.assertNotIn(self.config["primary"], script)
        (mirror / package_triple.ICON_NAME).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            verify_triple.verify(mirror)

    def test_mirror_manifest_cannot_change_the_installed_default(self):
        output, _ = self.prepare()
        mirror = self.root / "overseas"
        manifest = package_triple.prepare_mirror(output, mirror, "https://overseas.example.com/triple")
        manifest["distribution"]["default_source_url"] = "https://wrong.example.com/source.json"
        (mirror / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "default update source"):
            verify_triple.verify(mirror)

    def test_tampered_bootstrap_is_rejected_before_package_creation(self):
        replace_zip_member(self.transport, package_triple.BOOTSTRAP_PREFIX + "siboot-aarch64", self.binary + b"changed")
        with self.assertRaisesRegex(ValueError, "bootstrap checksum"):
            self.prepare()

    def test_verifier_rejects_tampering_of_every_delivered_hash_target(self):
        output, manifest = self.prepare()
        names = ["install.sh", "install-local.sh", "source.json", package_triple.IPA_NAME,
                 "siboot-aarch64", manifest["package"]["name"]]
        for name in names:
            with self.subTest(name=name):
                path = output / name
                original = path.read_bytes()
                path.write_bytes(original + b"changed")
                with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                    verify_triple.verify(output)
                path.write_bytes(original)

    def test_final_compression_cannot_change_a_single_entry_newline(self):
        def change_entry(path):
            name = "siboot-local/install-local.sh"
            with zipfile.ZipFile(path) as archive:
                entry = archive.read(name)
            changed = entry[:-1] if entry.endswith(b"\n") else entry + b"\n"
            replace_zip_member(path, name, changed)

        with self.assertRaisesRegex(ValueError, "install-local.sh differs byte-for-byte"):
            self.prepare(compress_archive=change_entry)

    def test_rehashed_installer_must_still_match_the_ipa_template(self):
        output, manifest = self.prepare()
        path = output / manifest["package"]["name"]
        with zipfile.ZipFile(path) as archive:
            script = archive.read("siboot-local/install.sh") + b"\n"
        replace_zip_member(path, "siboot-local/install.sh", script)
        resources = manifest["resources"]
        resources["install.sh"] = {"sha256": package_triple.sha(script), "bytes": len(script)}
        sums = "".join(f"{spec['sha256']}  {name}\n" for name, spec in resources.items())
        replace_zip_member(path, "siboot-local/SHA256SUMS", sums.encode())
        manifest["package"].update(sha256=package_triple.sha(path.read_bytes()), bytes=path.stat().st_size)
        package_triple.write_metadata(output / "manifest.json", manifest)
        with self.assertRaisesRegex(ValueError, "rendered IPA template"):
            verify_triple.verify(output)

    def test_cloud_must_pin_archived_entry_even_when_outer_hash_is_updated(self):
        output, manifest = self.prepare()
        cloud = output / "install.sh"
        original = cloud.read_bytes()
        cloud.write_bytes(original.replace(manifest["recovery_entry_sha256"].encode(), b"0" * 64))
        manifest["installer_sha256"] = package_triple.sha(cloud.read_bytes())
        package_triple.write_metadata(output / "manifest.json", manifest)
        with self.assertRaisesRegex(ValueError, "pin the archived recovery entry"):
            verify_triple.verify(output)

    def test_internal_zip_corruption_is_rejected_even_with_updated_outer_hash(self):
        output, manifest = self.prepare()
        archive = output / manifest["package"]["name"]
        replace_zip_member(archive, "siboot-local/assets/" + package_triple.IPA_NAME, b"wrong IPA")
        manifest["package"]["sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
        manifest["package"]["bytes"] = archive.stat().st_size
        (output / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Incorrect local package resource"):
            verify_triple.verify(output)

    def test_missing_companion_framework_is_rejected_before_delivery(self):
        executable = self.fixture.host / "Frameworks/SideInstallerApp.framework/SideInstaller"
        executable.unlink()
        self.combined = self.fixture.package()
        with self.assertRaisesRegex(ValueError, "IPA is missing.*SideInstaller"):
            self.prepare()

    def test_rehashed_source_with_wrong_build_is_still_rejected(self):
        output, manifest = self.prepare()
        source_path = output / "source.json"
        source = json.loads(source_path.read_text(encoding="utf-8"))
        source["apps"][0]["buildVersion"] = "1"
        source_path.write_text(json.dumps(source), encoding="utf-8")
        manifest["source_sha256"] = package_triple.sha(source_path.read_bytes())
        (output / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "different versions"):
            verify_triple.verify(output)

    def test_manifest_cannot_advertise_another_build_than_the_actual_ipa(self):
        output, manifest = self.prepare()
        manifest["host"]["build"] = "99999999.1"
        (output / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "manifest and IPA report different versions"):
            verify_triple.verify(output)

    def test_manifest_cannot_change_the_complete_zip_size(self):
        output, manifest = self.prepare()
        manifest["package"]["bytes"] += 1
        (output / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "ZIP size differs"):
            verify_triple.verify(output)


if __name__ == "__main__":
    unittest.main()