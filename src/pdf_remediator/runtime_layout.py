"""Where the parts of a selected runtime live. Windows and the Mac lay them out differently; nothing else differs.

Windows: java_home/bin/java.exe and bin/server/jvm.dll; tesseract.exe; an embedded Python keeps its packages in Lib/site-packages
beside python.exe (a Windows venv: above Scripts). The Mac (and Linux): java_home/bin/java and lib/server/libjvm.dylib (libjvm.so);
tesseract; a Python keeps its packages in lib/python3.X/site-packages above bin/.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

WINDOWS = os.name == 'nt'


def program(folder, name):
    """The program called name in folder: name.exe on Windows, name elsewhere."""
    return Path(folder) / (name + '.exe' if WINDOWS else name)


def java_identity_files():
    """The files of a Java runtime whose content identifies it (the implementation digest hashes them)."""
    if WINDOWS:
        return ('bin/java.exe', 'release', 'bin/server/jvm.dll')
    return ('bin/java', 'release', 'lib/server/libjvm.dylib' if sys.platform == 'darwin' else 'lib/server/libjvm.so')


def python_site(python):
    """The site-packages folder of the Python whose program is python. The path is used as given: on the Mac a venv's bin/python3
    is a link to the base Python, and following it would leave the venv."""
    python = Path(python)
    windows_root = python.parent.parent if python.parent.name.casefold() == 'scripts' else python.parent
    if WINDOWS:
        return windows_root / 'Lib/site-packages'
    root = python.parent.parent
    found = sorted(root.glob('lib/python3.*/site-packages'), key=lambda path: [int(x) for x in path.parent.name[6:].split('.') if x.isdigit()])
    if found:
        return found[-1]
    if python.suffix.casefold() == '.exe' and (windows_root / 'Lib/site-packages').is_dir():
        return windows_root / 'Lib/site-packages'  # a Windows-laid-out runtime read from elsewhere (as the tests do)
    return root / 'lib' / f'python{sys.version_info[0]}.{sys.version_info[1]}' / 'site-packages'
