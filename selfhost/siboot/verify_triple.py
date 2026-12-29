"""Verify the complete local three-app package before delivery or deployment."""

import argparse
import hashlib
import io
import json
from pathlib import Path
import plistlib
from urllib.parse import quote
import zipfile

from package_triple import CORE_VERSION, ICON_NAME, IPA_NAME, NETWORK_HELPER, checked_distribution_base, source_icon_url, verify_bootstrap


def read_once(archive, name):
    if archive.namelist().count(name) != 1:
        raise ValueError("Missing or duplicate recovery member: " + name)
    return archive.read(name)


def verify_recovery(archive, root, manifest):
    """Mirror LCRecoveryUnpackPackage against the actual final ZIP and its nested IPA."""
    prefix = "siboot-local/"
    app = "Payload/LiveContainer.app/"
    ipa_name = "assets/" + IPA_NAME
    if set(manifest["resources"]) != {"install.sh", ipa_name, "assets/siboot-aarch64"}:
        raise ValueError("Unexpected recovery checksum targets")
    ipa = read_once(archive, prefix + ipa_name)
    with zipfile.ZipFile(io.BytesIO(ipa)) as nested:
        info = plistlib.loads(read_once(nested, app + "Info.plist"))
        template = read_once(nested, app + "Recovery/install.sh")
        entry = read_once(nested, app + "Recovery/install-local.sh")
    if not entry or read_once(archive, prefix + "install-local.sh") != entry:
        raise ValueError("Recovery install-local.sh differs byte-for-byte from the embedded IPA")
    if (root / "install-local.sh").read_bytes() != entry.rstrip(b"\n"):
        raise ValueError("Standalone recovery entry differs from the embedded script")
    core = read_once(archive, prefix + "assets/siboot-aarch64")
    core_hash = hashlib.sha256(core).hexdigest()
    if info.get("LCRecoveryFormatVersion") != 2 or core_hash != info.get("LCRecoveryBootstrapSHA256"):
        raise ValueError("Recovery format or installer pin differs from the embedded IPA")
    installer = template.decode("utf-8").replace("__BUILD__", info["CFBundleVersion"])
    installer = installer.replace("__IPA_SHA256__", hashlib.sha256(ipa).hexdigest())
    installer = installer.replace("__CORE_SHA256__", core_hash)
    if read_once(archive, prefix + "install.sh") != installer.encode("utf-8"):
        raise ValueError("Recovery install.sh differs from the rendered IPA template")
    expected = "".join(f"{item['sha256']}  {name}\n" for name, item in manifest["resources"].items())
    if read_once(archive, prefix + "SHA256SUMS") != expected.encode("utf-8"):
        raise ValueError("The recovery checksums differ from the verified resources")
    digest = hashlib.sha256(entry).hexdigest()
    cloud = (root / "install.sh").read_text(encoding="utf-8").splitlines()
    if manifest.get("recovery_entry_sha256") != digest or f"ENTRY_EXPECTED='{digest}'" not in cloud:
        raise ValueError("Cloud installer does not pin the archived recovery entry")
    if f"EXPECTED='{manifest['package']['sha256']}'" not in cloud:
        raise ValueError("Cloud installer does not pin the final recovery ZIP")


def verify(root):
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("kind") != "livecontainer-sidestore-sideinstaller":
        raise ValueError("Not a three-app manifest")
    files = {
        manifest["package"]["name"]: manifest["package"]["sha256"],
        "install.sh": manifest["installer_sha256"],
        "install-local.sh": manifest["local_entry_sha256"],
        "source.json": manifest["source_sha256"],
        IPA_NAME: manifest["resources"]["assets/" + IPA_NAME]["sha256"],
        "siboot-aarch64": manifest.get("bootstrap_sha256") or manifest["resources"]["assets/siboot-aarch64"]["sha256"],
    }
    if "icon_sha256" in manifest:
        files[ICON_NAME] = manifest["icon_sha256"]
    helper = manifest.get("network_assistant")
    if helper is not None:
        files[NETWORK_HELPER] = helper["sha256"]
        payload = (root / NETWORK_HELPER).read_bytes()
        if len(payload) != helper["bytes"] or not payload.startswith(b"AEA1") or helper["protocol"] != "lc-network-v1":
            raise ValueError("The signed network assistant metadata changed")
    for name, expected in files.items():
        path = (root / name).resolve()
        if not path.is_relative_to(root.resolve()) or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError("Three-app package checksum mismatch: " + name)
    if (root / manifest["package"]["name"]).stat().st_size != manifest["package"]["bytes"]:
        raise ValueError("The local ZIP size differs from its manifest")
    verify_bootstrap((root / "siboot-aarch64").read_bytes())
    pin = manifest["installer_build"]
    if pin["version"] != CORE_VERSION or pin["sha256"] != files["siboot-aarch64"]:
        raise ValueError("The siboot build record disagrees with the recovery executable")
    with zipfile.ZipFile(root / manifest["package"]["name"]) as archive:
        if archive.testzip():
            raise ValueError("The three-app package has a corrupt ZIP member")
        for name, expected in manifest["resources"].items():
            data = archive.read("siboot-local/" + name)
            if len(data) != expected["bytes"] or hashlib.sha256(data).hexdigest() != expected["sha256"]:
                raise ValueError("Incorrect local package resource: " + name)
            if name.endswith(".sh") and b"\r" in data:
                raise ValueError("Incompatible shell line endings: " + name)
        if manifest.get("recovery_format") != 2:
            raise ValueError("Expected the complete recovery ZIP format")
        verify_recovery(archive, root, manifest)
        if helper is not None and archive.read("siboot-local/network/" + NETWORK_HELPER) != payload:
            raise ValueError("The network assistant differs inside the ZIP")
        if "ashell" in manifest:
            for label, spec in manifest["ashell"]["files"].items():
                name = label if label == "__main__.py" else "siboot-local/" + label
                data = archive.read(name)
                if len(data) != spec["bytes"] or hashlib.sha256(data).hexdigest() != spec["sha256"]:
                    raise ValueError("The a-Shell compatibility resource changed: " + label)
            if manifest["ashell"]["engine"] != manifest["ashell"]["files"]["ashell/siboot.zip"]:
                raise ValueError("The a-Shell engine record differs from its resource hash")
    with zipfile.ZipFile(root / IPA_NAME) as archive:
        info = plistlib.loads(archive.read("Payload/LiveContainer.app/Info.plist"))
        helper_path = "Payload/LiveContainer.app/Recovery/" + NETWORK_HELPER
        if (helper_path in archive.namelist()) != (helper is not None):
            raise ValueError("The network assistant manifest is incomplete")
        if helper is not None and archive.read(helper_path) != payload:
            raise ValueError("The network assistant differs inside the IPA")
        if manifest.get("recovery_format") == 2:
            if "Payload/LiveContainer.app/Recovery/siboot-aarch64" in archive.namelist():
                raise ValueError("The IPA must not contain the recovery installer binary")
            if info.get("LCRecoveryBootstrapSHA256") != manifest["resources"]["assets/siboot-aarch64"]["sha256"]:
                raise ValueError("The external recovery installer differs from the IPA's pinned hash")
        if info.get("LCEmbeddedApps") != ["SideStore", "SideInstaller"]:
            raise ValueError("The IPA is not a three-app build")
        icon_path = "Payload/LiveContainer.app/" + ICON_NAME
        icon = archive.read(icon_path) if icon_path in archive.namelist() else None
        if icon is not None and not (icon.startswith(b"\x89PNG\r\n\x1a\n") and icon[12:16] == b"IHDR"):
            raise ValueError("The source icon must be a standard PNG")
        if (hashlib.sha256(icon).hexdigest() if icon is not None else None) != manifest.get("icon_sha256"):
            raise ValueError("The source icon differs from the archived application")
    host = manifest.get("host", {})
    if (host.get("version"), host.get("build")) != (info["CFBundleShortVersionString"], info["CFBundleVersion"]):
        raise ValueError("The manifest and IPA report different versions")
    if not info.get("LCRecoveryPackageRevision") or manifest.get("package_revision") != info["LCRecoveryPackageRevision"]:
        raise ValueError("The manifest and IPA report different recovery package identities")
    source = json.loads((root / "source.json").read_text(encoding="utf-8"))["apps"][0]
    distribution = manifest.get("distribution")
    expected_download = info["LCCombinedUpdateURL"]
    if distribution is not None:
        base_url = checked_distribution_base(distribution["base_url"])
        if "icon_sha256" in manifest and source.get("iconURL") != source_icon_url(base_url, manifest):
            raise ValueError("The source's icon URL differs from its distribution address")
        expected_download = base_url + "/" + manifest["package"]["name"]
        if (distribution["default_update_url"] != info["LCCombinedUpdateURL"]
                or distribution["default_source_url"] != info["LCCombinedSourceURL"]):
            raise ValueError("The manifest changed the IPA's default update source")
    if source["downloadURL"] != expected_download:
        raise ValueError("The source's ZIP URL differs from its distribution address")
    if (source["version"], source["buildVersion"]) != (info["CFBundleShortVersionString"], info["CFBundleVersion"]):
        raise ValueError("The source and IPA report different versions")
    versions = source.get("versions", [])
    if len(versions) != 1:
        raise ValueError("The combined source must declare its exact build")
    version = versions[0]
    expected = manifest["package"]
    if any(version.get(key) != source[key] for key in ("version", "buildVersion", "downloadURL")):
        raise ValueError("The source version entry disagrees with the IPA")
    if version.get("sha256") != expected["sha256"] or version.get("size") != expected["bytes"]:
        raise ValueError("The source version entry disagrees with the ZIP checksum or size")
    return {"build": info["CFBundleVersion"], "bootstrap": CORE_VERSION, "verified_files": len(files)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.directory), indent=2))