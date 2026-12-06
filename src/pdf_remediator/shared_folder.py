"""The Mac app's folder for saved reviews: /Users/Shared/PDF Remediator, which every account on the Mac can use.

The program itself is inside the signed app and is never written to, so the reviews live here instead (on Windows they are in the
output folder of the installed copy). A folder made in /Users/Shared belongs to the account that made it, and the files made in it
would not be writable by the other accounts. So when this program makes the folder it also lets everyone on the Mac read and change
it, and gives it an access-control entry that every file and folder made inside it inherits: whichever account makes a review, the
others can open, change and delete it. Nothing here runs on Windows.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess

SHARED = Path('/Users/Shared/PDF Remediator')
# Everyone on this Mac may list, read, add, change and delete in the folder; file_inherit and directory_inherit pass the same entry
# on to everything made inside it later. (On a file, list, add_file, search and add_subdirectory mean read, write, execute and append.)
ACL_ENTRY = ('group:everyone allow list,add_file,search,add_subdirectory,delete,delete_child,readattr,writeattr,readextattr,'
             'writeextattr,readsecurity,file_inherit,directory_inherit')


class SharedFolderError(RuntimeError):
    pass


def _has_entry(folder):
    listed = subprocess.run(['/bin/ls', '-led', str(folder)], capture_output=True, text=True, timeout=30)
    text = listed.stdout.lower()
    return listed.returncode == 0 and 'group:everyone allow' in text and 'file_inherit' in text and 'directory_inherit' in text


def ensure(folder=SHARED):
    """Makes the folder if it is missing and, when this account made it (owns it), opens it to every account on the Mac. A folder
    made by another account is used as it is; it must be writable here, or the reviews cannot be saved."""
    folder = Path(folder)
    folder.mkdir(exist_ok=True)
    if folder.stat().st_uid == os.getuid():
        if folder.stat().st_mode & 0o777 != 0o777:
            os.chmod(folder, 0o777)
        if not _has_entry(folder):
            added = subprocess.run(['/bin/chmod', '+a', ACL_ENTRY, str(folder)], capture_output=True, text=True, timeout=30)
            if added.returncode != 0:
                raise SharedFolderError('PDF Remediator could not let the other accounts on this Mac use ' + str(folder) + ': ' +
                                        (added.stderr.strip() or 'chmod failed'))
    if not os.access(folder, os.W_OK | os.X_OK):
        raise SharedFolderError('PDF Remediator cannot save reviews in ' + str(folder) + ', which another account on this Mac made '
                                'without letting this account write to it. An administrator can fix this in the Finder: select the '
                                'folder, choose File > Get Info, and under Sharing & Permissions give everyone Read & Write.')
    return folder
