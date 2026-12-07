"""The Mac app's folder for this account's saved reviews: ~/Library/Application Support/PDF Remediator, readable only by this account.

The program itself is inside the signed app and is never written to, so the reviews live here instead (on Windows they are in the
output folder of the installed copy). Each account on a Mac has its own folder; nothing is shared between accounts, so no other account
can read the PDFs, the reviews or the address and key of this account's running service. Nothing here runs on Windows.

The folder is refused (never changed) when it is a link or is not this account's own folder, so that nothing can make the program open
some other folder to view.
"""
from __future__ import annotations

import os
from pathlib import Path
import stat

DATA = Path.home() / 'Library' / 'Application Support' / 'PDF Remediator'


class PrivateFolderError(RuntimeError):
    pass


def ensure(folder=None):
    """Makes the folder (mode 700) if it is missing, and returns it. An existing folder must be a real folder owned by this account; it
    is then made private again if anything opened it up. Anything else is refused and left as it is."""
    folder = Path(folder) if folder is not None else DATA
    folder.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.mkdir(folder, 0o700)
    except FileExistsError:
        pass
    info = os.lstat(folder)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise PrivateFolderError(f'{folder} is not a folder (it is a link or a file), so PDF Remediator will not use it. Move it away '
                                 'and open PDF Remediator again.')
    if info.st_uid != os.getuid():
        raise PrivateFolderError(f'{folder} belongs to another account, so PDF Remediator will not use it. Move it away and open '
                                 'PDF Remediator again.')
    if stat.S_IMODE(info.st_mode) != 0o700:
        os.chmod(folder, 0o700)
    return folder
