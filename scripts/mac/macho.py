#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Lists the Mach-O files (programs and libraries) under a folder, deepest first, so they can be signed from the inside out.

  python3 scripts/mac/macho.py FOLDER

A file is found by its first bytes, not by its name: many programs have no extension. Links are skipped (their target is listed).
A Java class file starts with the same 0xCAFEBABE as a universal Mach-O; the two are told apart by the next number (the count of
architectures in a Mach-O, at most a few; the class-file version in Java, 45 or more).
"""
import struct
import sys
from pathlib import Path

THIN = {b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xfe\xed\xfa\xce"}


def is_macho(path):
    try:
        with open(path, "rb") as stream:
            head = stream.read(8)
    except OSError:
        return False
    if head[:4] in THIN:
        return True
    if head[:4] in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf") and len(head) == 8:
        return 0 < struct.unpack(">I", head[4:])[0] < 30
    return False


def main():
    root = Path(sys.argv[1])
    found = [p for p in root.rglob("*") if p.is_file() and not p.is_symlink() and is_macho(p)]
    found.sort(key=lambda p: (-len(p.relative_to(root).parts), str(p)))
    for path in found:
        print(path)


if __name__ == "__main__":
    main()
