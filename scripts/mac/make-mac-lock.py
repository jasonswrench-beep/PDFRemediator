#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Writes the wheel part of scripts/mac/mac-runtime-lock.json: the Apple-silicon wheels of exactly the packages and versions the
Windows locks pin, with the SHA-256 that PyPI publishes for each file.

  python scripts/mac/make-mac-lock.py            write the wheels into the lock (the other parts of the lock are kept as they are)
  python scripts/mac/make-mac-lock.py --check    only check that the lock's wheels are what this script would choose

On the Mac there is one Python for the program and for OCR (on Windows they are two), so the wheels are the union of
scripts/windows-runtime-lock.json and scripts/windows-ocr-runtime-lock.json. The two Windows locks name the same version wherever they
share a package, and this script stops if they ever disagree. It reads PyPI's JSON index over HTTPS and downloads no wheel; the Mac
build (scripts/mac/build-runtime.sh) downloads each wheel and refuses one whose SHA-256 differs from the lock.

Which file is chosen for a package: a wheel for CPython 3.14 (cp314, or a stable-ABI abi3 wheel, or a pure py3 wheel) that runs on
Apple silicon (arm64 or universal2) on macOS 13 or older, preferring the most specific build (cp314 over abi3 over py3-none, arm64
over universal2).
"""
import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LOCK = ROOT / "scripts" / "mac" / "mac-runtime-lock.json"
WINDOWS_LOCKS = (ROOT / "scripts" / "windows-runtime-lock.json", ROOT / "scripts" / "windows-ocr-runtime-lock.json")
MINIMUM_MACOS = tuple(int(p) for p in (ROOT / "scripts" / "mac" / "minimum-macos.txt").read_text().strip().split("."))
PYTHON_TAG = "cp314"
WHEEL = re.compile(r"^(?P<name>.+?)-(?P<version>[^-]+)(-\d[^-]*)?-(?P<py>[^-]+)-(?P<abi>[^-]+)-(?P<plat>[^-]+)\.whl$")


def wanted():
    pins = {}
    for path in WINDOWS_LOCKS:
        for row in json.loads(path.read_text(encoding="utf-8"))["wheels"]:
            name = row["name"].lower()
            if pins.setdefault(name, row["version"]) != row["version"]:
                raise SystemExit(f"The Windows locks disagree on {name}: {pins[name]} and {row['version']}.")
    return dict(sorted(pins.items()))


def score(filename):
    """A sort key (higher is better), or None when the file cannot run in the Mac runtime."""
    match = WHEEL.match(filename)
    if not match:
        return None
    pythons, abis, platforms = match["py"].split("."), match["abi"].split("."), match["plat"].split(".")
    if PYTHON_TAG in pythons and PYTHON_TAG in abis:
        kind = 3
    elif "abi3" in abis and any(re.fullmatch(r"cp3(\d+)", p) and int(p[3:]) <= 14 for p in pythons):
        kind = 2
    elif "none" in abis and any(p in ("py3", "py2", PYTHON_TAG) for p in pythons):
        kind = 1
    else:
        return None
    best = None
    for platform in platforms:
        if platform == "any":
            best = max(best or (0, 0), (0, 0))
            continue
        found = re.fullmatch(r"macosx_(\d+)_(\d+)_(arm64|universal2)", platform)
        if not found or (int(found[1]), int(found[2])) > MINIMUM_MACOS:
            continue
        best = max(best or (0, 0), (2 if found[3] == "arm64" else 1, 0))
    if best is None:
        return None
    return (kind, best[0])


def choose(name, version):
    with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=60) as response:
        files = json.load(response)["urls"]
    scored = [(score(f["filename"]), f) for f in files if f["packagetype"] == "bdist_wheel"]
    scored = [(s, f) for s, f in scored if s is not None]
    if not scored:
        raise SystemExit(f"PyPI has no Apple-silicon wheel for CPython 3.14 of {name} {version}.")
    scored.sort(key=lambda item: item[0], reverse=True)
    chosen = scored[0][1]
    return {"name": name, "version": version, "filename": chosen["filename"], "origin": chosen["url"],
            "sha256": chosen["digests"]["sha256"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    wheels = [choose(name, version) for name, version in wanted().items()]
    lock = json.loads(LOCK.read_text(encoding="utf-8"))
    if args.check:
        if lock.get("wheels") != wheels:
            print("The lock's wheels differ from what PyPI offers now; run this script without --check.", file=sys.stderr)
            return 1
        print(f"The lock's {len(wheels)} wheels are current.")
        return 0
    lock["wheels"] = wheels
    LOCK.write_text(json.dumps(lock, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    for row in wheels:
        print(row["filename"])
    print(f"Wrote {len(wheels)} wheels into {LOCK.relative_to(ROOT)}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
