"""Exercise fixed-name recovery kits and future cache cleanup with inert signers."""

import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

import test_installers as common

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import package_triple

ARCHIVE = "LiveContainer-triple-local.zip"
CORE = (b'#!/bin/sh\nset -eu\nprintf "%s\\n" "$@" > "$SIBOOT_TEST_ARGS"\n'
        b'mkdir -p "$TMPDIR/LiveContainer.ipa_extracted/Payload"\n'
        b'printf signed > "$TMPDIR/LiveContainer.ipa_extracted/Payload/test"\n'
        b'printf "%s\\n" "$TMPDIR" > "$SIBOOT_TEST_ARGS.tmpdir"\n'
        b'if [ "${SIBOOT_TEST_WAIT:-0}" = 1 ]; then while :; do sleep 1; done; fi\n'
        b'exit "${SIBOOT_TEST_EXIT:-0}"\n')


class TripleInstallerTests(unittest.TestCase):
    write = staticmethod(common.InstallerTests.write)
    run_script = common.InstallerTests.run_script
    assert_success = common.InstallerTests.assert_success

    @classmethod
    def setUpClass(cls):
        common.InstallerTests.setUpClass()
        cls.bash = common.InstallerTests.bash

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="triple recovery ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.package = self.root / "livecontainer"
        self.state = self.root / "state with spaces"
        self.links = self.root / "links"
        self.commands = self.root / "commands"
        for directory in (self.package, self.state / "bin", self.links, self.commands):
            directory.mkdir(parents=True)
        self.write(self.commands / "uname", '#!/bin/sh\nprintf "%s\\n" "${SIBOOT_TEST_ARCH:-aarch64}"\n')
        self.state.joinpath("rp_pairing_file.plist").write_text("preserve-pairing", encoding="utf-8")
        self.state.joinpath("certificate.p12").write_bytes(b"preserve-key")
        self.env = dict(os.environ, SIBOOT_HOME=common.shell_path(self.state),
                        SIBOOT_PACKAGE_DIR=common.shell_path(self.package),
                        SIBOOT_LINK_DIR=common.shell_path(self.links), SIBOOT_PREPARE_ONLY="1",
                        SIBOOT_RETRIES="2", SIBOOT_RETRY_DELAY="0",
                        SIBOOT_TEST_ARGS=common.shell_path(self.root / "forwarded.txt"),
                        SIBOOT_TEST_COMMANDS=common.shell_path(self.commands), TERM="dumb", NO_COLOR="1")
        self.cached_ipa = self.state / "recovery-current" / package_triple.IPA_NAME
        self.core = self.state / "recovery-current/siboot-core"
        self.launcher = self.state / "bin/siboot"
        self.local_source = package_triple.entry_script({}, "", "", local=True)
        self.write(self.package / "install-local.sh", self.local_source)
        self.set_build("20261128.81")

    def set_build(self, build):
        self.build = build
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("Payload/LiveContainer.app/build.txt", build)
        self.ipa = output.getvalue()
        self.installer = package_triple.local_installer(CORE, self.ipa, build)
        self.package.joinpath(ARCHIVE).write_bytes(self.package_zip())

    def package_zip(self, *, sums=None, installer=None):
        output = io.BytesIO()
        script = self.installer if installer is None else installer
        resources = {"install.sh": script, "assets/" + package_triple.IPA_NAME: self.ipa, "assets/siboot-aarch64": CORE}
        with zipfile.ZipFile(output, "w") as archive:
            for name, data in resources.items():
                archive.writestr("siboot-local/" + name, data)
            checksums = sums if sums is not None else "".join(common.sha(data) + "  " + name + "\n" for name, data in resources.items())
            archive.writestr("siboot-local/SHA256SUMS", checksums)
            archive.writestr("siboot-local/install-local.sh", self.local_source)
        return output.getvalue()

    def manifest(self, data):
        return {"release": "triple-recovery", "host": {"build": self.build},
                "recovery_entry_sha256": common.sha(self.local_source.encode("utf-8")),
                "package": {"name": ARCHIVE, "sha256": common.sha(data)},
                "resources": {"assets/" + package_triple.IPA_NAME: {"sha256": common.sha(self.ipa)},
                              "install.sh": {"sha256": common.sha(self.installer)},
                              "assets/siboot-aarch64": {"sha256": common.sha(CORE)}}}

    def install(self, **overrides):
        return self.run_script(self.package / "install-local.sh", overrides=overrides)

    def assert_no_temporary_work(self):
        self.assertFalse(list((self.state / "recovery-work").iterdir()))
        self.assertFalse(list(self.state.glob("recovery-stage.*")))
        self.assertFalse((self.state / "recovery.lock").exists())
        self.assertFalse((self.state / "recovery-previous").exists())

    def test_preparing_keeps_one_verified_cache_and_credentials(self):
        custom_launcher = self.state / "bin/baristore"
        custom_launcher.write_bytes(b"#!/bin/sh\necho user-maintained launcher\n")
        self.assert_success(self.install())
        self.assertEqual(custom_launcher.read_bytes(), b"#!/bin/sh\necho user-maintained launcher\n")
        self.assertEqual(self.cached_ipa.read_bytes(), self.ipa)
        self.assertEqual(self.core.read_bytes(), CORE)
        self.assertEqual((self.state / "certificate.p12").read_bytes(), b"preserve-key")
        self.assertEqual((self.state / "rp_pairing_file.plist").read_text(), "preserve-pairing")
        self.assert_no_temporary_work()

    def test_interrupted_lock_initialization_does_not_block_the_next_install(self):
        self.assert_success(self.install())
        (self.state / "recovery.lock").mkdir()
        self.assert_success(self.install())
        self.assert_no_temporary_work()
        self.assertFalse(list(self.state.glob("recovery-lock.*")))

    def test_cached_launcher_recovers_an_empty_lock(self):
        self.assert_success(self.install())
        (self.state / "recovery.lock").mkdir()
        self.assert_success(self.run_script(self.launcher, overrides={"SIBOOT_PREPARE_ONLY": "0"}))
        self.assert_no_temporary_work()
        self.assertFalse(list(self.state.glob("recovery-lock.*")))

    def test_launcher_keeps_local_ipa_and_passes_arguments(self):
        self.assert_success(self.install())
        forwarded = ["--terminal", "--certificate", "/root/my certificate.p12"]
        self.assert_success(self.run_script(self.launcher, *forwarded, overrides={"SIBOOT_PREPARE_ONLY": "0"}))
        args = self.root.joinpath("forwarded.txt").read_text(encoding="utf-8").splitlines()
        self.assertEqual(args[2], "--ipa")
        self.assertTrue(args[3].endswith("/recovery-current/" + package_triple.IPA_NAME))
        self.assertEqual(args[4:], forwarded)
        self.assert_no_temporary_work()

    def test_signing_failure_also_removes_its_extracted_workspace(self):
        result = self.install(SIBOOT_PREPARE_ONLY="0", SIBOOT_TEST_EXIT="23")
        self.assertEqual(result.returncode, 23, result.stdout + result.stderr)
        self.assertTrue(self.cached_ipa.exists())
        self.assert_no_temporary_work()

    def test_interruption_removes_temporary_signing_data(self):
        control = self.root / "interrupt.sh"
        self.write(control, '#!/bin/sh\nset -eu\nsh "$1" &\npid=$!\n'
                   'i=0\nwhile [ ! -f "$SIBOOT_TEST_ARGS.tmpdir" ] && [ "$i" -lt 80 ]; do i=$((i + 1)); sleep .1; done\n'
                   '[ -f "$SIBOOT_TEST_ARGS.tmpdir" ] || { kill "$pid"; exit 92; }\n'
                   'kill -TERM "$pid"\nstatus=0\nwait "$pid" || status=$?\n[ "$status" = 143 ]\n')
        result = self.run_script(control, common.shell_path(self.package / "install-local.sh"),
                                 overrides={"SIBOOT_PREPARE_ONLY": "0", "SIBOOT_TEST_WAIT": "1"})
        self.assert_success(result)
        self.assert_no_temporary_work()

    def test_concurrent_installs_leave_the_active_lock_and_cache_alone(self):
        control = self.root / "concurrent.sh"
        self.write(control, '#!/bin/sh\nset -eu\nsh "$1" &\npid=$!\n'
                   'i=0\nwhile [ ! -f "$SIBOOT_TEST_ARGS.tmpdir" ] && [ "$i" -lt 80 ]; do i=$((i + 1)); sleep .1; done\n'
                   '[ -f "$SIBOOT_TEST_ARGS.tmpdir" ] || { kill "$pid"; exit 92; }\n'
                   'before=$(cat "$SIBOOT_HOME/recovery.lock/pid")\n'
                   'if SIBOOT_PREPARE_ONLY=1 sh "$1"; then kill "$pid"; exit 93; fi\n'
                   '[ "$(cat "$SIBOOT_HOME/recovery.lock/pid")" = "$before" ]\n'
                   'kill -TERM "$pid"\nwait "$pid" || true\n')
        result = self.run_script(control, common.shell_path(self.package / "install-local.sh"),
                                 overrides={"SIBOOT_PREPARE_ONLY": "0", "SIBOOT_TEST_WAIT": "1"})
        self.assert_success(result)
        self.assert_no_temporary_work()

    def test_repeated_updates_replace_same_files_instead_of_growing(self):
        snapshots = []
        for build in ("20261128.81", "20261128.82", "20261128.83"):
            self.set_build(build)
            self.assert_success(self.install(SIBOOT_PREPARE_ONLY="0"))
            self.assert_no_temporary_work()
            snapshots.append({p.relative_to(self.state).as_posix(): p.stat().st_size for p in self.state.rglob("*") if p.is_file()})
        self.assertEqual(snapshots[0], snapshots[1])
        self.assertEqual(snapshots[1], snapshots[2])
        self.assertEqual(self.cached_ipa.read_bytes(), self.ipa)

    def test_corrupt_new_zip_preserves_previous_cache_and_never_runs_it(self):
        self.assert_success(self.install())
        previous = self.cached_ipa.read_bytes()
        self.set_build("20261128.82")
        damaged = self.package_zip(sums=common.sha(b"bad") + "  install.sh\n" + common.sha(self.ipa) + "  assets/" + package_triple.IPA_NAME + "\n")
        self.package.joinpath(ARCHIVE).write_bytes(damaged)
        self.assertNotEqual(self.install(SIBOOT_PREPARE_ONLY="0").returncode, 0)
        self.assertEqual(self.cached_ipa.read_bytes(), previous)
        self.assertFalse(self.root.joinpath("forwarded.txt").exists())
        self.assert_no_temporary_work()

    def test_missing_checksum_member_cannot_execute_packaged_script(self):
        self.package.joinpath(ARCHIVE).write_bytes(self.package_zip(sums=""))
        self.assertNotEqual(self.install(SIBOOT_PREPARE_ONLY="0").returncode, 0)
        self.assertFalse(self.launcher.exists())
        self.assert_no_temporary_work()

    def test_local_install_never_fetches_network_files(self):
        for name in ("curl", "wget"):
            self.write(self.commands / name, '#!/bin/sh\nprintf touched > "$SIBOOT_TEST_ARGS.network"\nexit 99\n')
        self.assert_success(self.install(SIBOOT_PREPARE_ONLY="0"))
        self.assertFalse(self.root.joinpath("forwarded.txt.network").exists())

    def test_cached_launcher_runs_after_external_kit_is_removed(self):
        self.assert_success(self.install())
        self.package.joinpath(ARCHIVE).unlink()
        self.package.joinpath("install-local.sh").unlink()
        self.assert_success(self.run_script(self.launcher))
        self.assert_no_temporary_work()

    def test_cloud_updates_zip_and_keeps_the_existing_entry_unchanged(self):
        data = self.package_zip()
        entry = self.package / "install-local.sh"
        original = entry.read_bytes() + b"\n# keep this reusable entry\n"
        entry.write_bytes(original)
        modified = entry.stat().st_mtime_ns
        self.package.joinpath(ARCHIVE).unlink()
        server = common.LocalServer({"/triple/" + ARCHIVE: [(200, data)]})
        self.addCleanup(server.close)
        cloud = package_triple.entry_script(self.manifest(data), server.url + "/triple", "", local=False)
        self.write(self.root / "cloud.sh", cloud)
        self.assert_success(self.run_script(self.root / "cloud.sh"))
        self.assert_success(self.run_script(self.root / "cloud.sh"))
        self.assertEqual(server.requests, ["/triple/" + ARCHIVE])
        self.assertEqual({p.name for p in self.package.iterdir()}, {ARCHIVE, "install-local.sh"})
        self.assertEqual(entry.read_bytes(), original)
        self.assertEqual(entry.stat().st_mtime_ns, modified)
        self.assert_no_temporary_work()

    def test_cloud_failure_preserves_complete_previous_kit(self):
        old = {p.name: p.read_bytes() for p in self.package.iterdir()}
        server = common.LocalServer({"/triple/" + ARCHIVE: [(503, b"down")]})
        self.addCleanup(server.close)
        manifest = self.manifest(b"unavailable update")
        manifest["resources"]["assets/" + package_triple.IPA_NAME]["sha256"] = common.sha(b"new IPA")
        self.write(self.root / "cloud.sh", package_triple.entry_script(manifest, server.url + "/triple", "", local=False))
        result = self.run_script(self.root / "cloud.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual({p.name: p.read_bytes() for p in self.package.iterdir()}, old)

    def test_cloud_reuses_a_live_saved_zip_with_different_zip_bytes(self):
        server_zip = self.package_zip()
        local_zip = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(server_zip)) as source, zipfile.ZipFile(local_zip, "w", zipfile.ZIP_DEFLATED) as target:
            for name in reversed(source.namelist()):
                target.writestr(name, source.read(name))
        self.assertNotEqual(common.sha(local_zip.getvalue()), common.sha(server_zip))
        self.package.joinpath(ARCHIVE).write_bytes(local_zip.getvalue())
        server = common.LocalServer({})
        self.addCleanup(server.close)
        self.write(self.root / "cloud.sh", package_triple.entry_script(self.manifest(server_zip), server.url, "", local=False))
        self.assert_success(self.run_script(self.root / "cloud.sh"))
        self.assertEqual(server.requests, [])
        self.assertEqual(self.cached_ipa.read_bytes(), self.ipa)

    def test_cloud_does_not_create_an_unmounted_folder(self):
        data = self.package_zip()
        server = common.LocalServer({})
        self.addCleanup(server.close)
        self.write(self.root / "cloud.sh", package_triple.entry_script(self.manifest(data), server.url, "", local=False))
        missing = self.root / "not mounted"
        result = self.run_script(self.root / "cloud.sh", overrides={"SIBOOT_PACKAGE_DIR": common.shell_path(missing)})
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(missing.exists())
        self.assertEqual(server.requests, [])

    def test_cloud_refuses_app_owned_lock_without_touching_it(self):
        lock = self.package / ".livecontainer-write-lock"
        lock.mkdir()
        owner = b'{"kind":"app","nonce":"active"}'
        lock.joinpath("owner.json").write_bytes(owner)
        self.write(self.root / "cloud.sh", package_triple.entry_script(self.manifest(self.package_zip()), "https://unused.invalid", "", local=False))
        self.assertNotEqual(self.run_script(self.root / "cloud.sh").returncode, 0)
        self.assertEqual(lock.joinpath("owner.json").read_bytes(), owner)


if __name__ == "__main__":
    unittest.main(verbosity=2)