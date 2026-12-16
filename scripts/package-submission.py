#!/usr/bin/env python3
"""Archive reviewed, committed source only; never package a working directory."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import zipfile


COMMON = [
    "README.md", "LICENSE", "docs/ARCHITECTURE.md", "docs/HARDWARE.md",
    "docs/RECOVERY.md", "docs/PROTOCOL.md", "docs/CI.md", "docs/STAGE7.md", "docs/STAGE8.md",
    "docs/DEMO.md", "docs/SUBMISSION.md", "docs/STATION.md", "docs/DASHBOARD.md",
]
EMBEDDED = COMMON + [
    "firmware/CMakeLists.txt", "firmware/sdkconfig", "firmware/main/CMakeLists.txt",
    "firmware/main/config.h", "firmware/main/main.c", "firmware/main/messages.h",
    "firmware/main/secrets.example.h",
    *[f"firmware/main/{name}.{ext}"
      for name in ("communication", "controller", "diagnostics", "event_buffer",
                   "hardware", "loan_manager", "proto", "sensor", "wifi_transport")
      for ext in ("c", "h")],
    "tests/test_communication.py", "tests/test_controller.py", "tests/test_diagnostics.py",
    "tests/test_recovery.c", "tests/test_event_buffer.c", "tests/test_loan_manager.c", "tests/test_proto.c",
    "tests/test_wifi_transport.py", "scripts/test-native.sh",
    "scripts/package-submission.py", ".clang-format", ".gitignore",
    ".github/workflows/firmware-ci.yml", ".github/workflows/quality.yml",
]
HOST = COMMON + [
    "host/agent.py", "host/app.py", "host/database.py", "host/measure.py",
    "host/protocol.py", "host/requirements.txt", "host/serial_client.py",
    "host/static/app.js", "host/static/index.html", "host/static/style.css",
    "host/test_recovery.py", "host/test_codec.py", "host/test_database.py", "host/test_measure.py", ".gitignore",
]


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args])


def package(root, out):
    if git(root, "status", "--porcelain", "--untracked-files=normal").strip():
        raise ValueError("working tree is not clean; commit/review the final source first")
    commit = git(root, "rev-parse", "HEAD").decode().strip()
    # Ensure an allowlisted path cannot accidentally become a symlink.
    tree = {}
    for entry in git(root, "ls-tree", "-r", "-z", commit).split(b"\0"):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        mode, kind, _ = meta.split()
        tree[name.decode()] = (mode, kind)
    for name in set(EMBEDDED + HOST):
        if name not in tree or tree[name][0] not in (b"100644", b"100755") or tree[name][1] != b"blob":
            raise ValueError(f"required regular source file missing: {name}")
    # Alert if a developer added source modules but didn't update this manifest.
    selected = set(EMBEDDED + HOST)
    candidates = {name for name in tree
                  if name.startswith(("firmware/main/", "host/", "tests/"))
                  and Path(name).suffix in {".c", ".h", ".py", ".js", ".css", ".html"}
                  and Path(name).name != "secrets.h"}
    extra = sorted(candidates - selected)
    if extra:
        raise ValueError("review and update source allowlist for: " + ", ".join(extra))
    out.mkdir(parents=True, exist_ok=False)
    manifest = {"commit": commit, "archives": {}}
    for label, paths in (("embedded", EMBEDDED), ("host", HOST)):
        path = out / f"LabDock-RT-{label}.zip"
        git(root, "archive", "--format=zip", "--prefix=LabDock-RT/",
            "-o", str(path.resolve()), commit, "--", *paths)
        with zipfile.ZipFile(path) as z:
            files = {entry.filename for entry in z.infolist() if not entry.is_dir()}
            if files != {"LabDock-RT/" + name for name in paths} or z.testzip() is not None:
                raise ValueError(f"archive validation failed: {path.name}")
        manifest["archives"][path.name] = {
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "files": len(files), "bytes": path.stat().st_size,
        }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="new output directory")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    try:
        manifest = package(root, args.out.resolve())
    except (OSError, ValueError, subprocess.CalledProcessError) as err:
        print(f"Packaging failed: {err}", file=sys.stderr)
        return 1
    print(json.dumps(manifest, indent=2))
    print("Inspect both ZIPs and add genuine measurement evidence/presentation separately.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
