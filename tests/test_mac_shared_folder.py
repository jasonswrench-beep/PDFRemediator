"""The Mac app's shared folder for saved reviews (pdf_remediator/shared_folder.py). Runs only on a Mac: it uses the Mac's access
control lists (chmod +a, ls -le)."""
import os
import subprocess
import sys

import pytest

from pdf_remediator import shared_folder

pytestmark = pytest.mark.skipif(sys.platform != 'darwin', reason='The shared folder and its access control are Mac only')


def listing(path, folder=False):
    return subprocess.run(['/bin/ls', '-led' if folder else '-le', str(path)], capture_output=True, text=True, check=True).stdout


def test_a_new_folder_is_opened_to_every_account(tmp_path):
    folder = shared_folder.ensure(tmp_path / 'PDF Remediator')
    assert folder.stat().st_mode & 0o777 == 0o777
    text = listing(folder, folder=True)
    assert 'group:everyone allow' in text and 'file_inherit' in text and 'directory_inherit' in text
    # What is made inside inherits the entry, so other accounts can change it.
    (folder / 'output').mkdir()
    (folder / 'output' / 'state.json').write_text('{}', encoding='utf-8')
    assert 'group:everyone inherited allow' in listing(folder / 'output' / 'state.json')
    assert 'group:everyone inherited allow' in listing(folder / 'output', folder=True)


def test_making_it_again_adds_nothing(tmp_path):
    folder = shared_folder.ensure(tmp_path / 'PDF Remediator')
    before = listing(folder, folder=True)
    shared_folder.ensure(folder)
    assert listing(folder, folder=True).count('group:everyone') == before.count('group:everyone') == 1


def test_a_folder_that_cannot_be_written_is_explained(tmp_path, monkeypatch):
    folder = tmp_path / 'PDF Remediator'
    folder.mkdir()
    uid = os.getuid()
    monkeypatch.setattr(shared_folder.os, 'getuid', lambda: uid + 1)  # as if another account had made it
    monkeypatch.setattr(shared_folder.os, 'access', lambda path, mode: False)
    with pytest.raises(shared_folder.SharedFolderError, match='Get Info'):
        shared_folder.ensure(folder)
