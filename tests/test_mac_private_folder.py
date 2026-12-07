"""The Mac app's private folder for saved reviews (pdf_remediator/private_folder.py). Runs only on a Mac."""
import os
import stat
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != 'darwin', reason='The private review folder is the Mac version\'s')

from pdf_remediator import private_folder


def mode(path):
    return stat.S_IMODE(os.lstat(path).st_mode)


def test_the_folder_is_made_for_this_account_only(tmp_path):
    folder = private_folder.ensure(tmp_path / 'Application Support' / 'PDF Remediator')
    assert folder.is_dir() and mode(folder) == 0o700 and os.lstat(folder).st_uid == os.getuid()


def test_a_folder_opened_up_is_made_private_again(tmp_path):
    folder = tmp_path / 'PDF Remediator'
    folder.mkdir()
    os.chmod(folder, 0o777)
    private_folder.ensure(folder)
    assert mode(folder) == 0o700
    private_folder.ensure(folder)  # a second time changes nothing
    assert mode(folder) == 0o700


def test_a_planted_link_is_refused_and_its_target_left_untouched(tmp_path):
    target = tmp_path / 'someone-elses-folder'
    target.mkdir()
    os.chmod(target, 0o755)
    link = tmp_path / 'PDF Remediator'
    link.symlink_to(target)
    with pytest.raises(private_folder.PrivateFolderError, match='link'):
        private_folder.ensure(link)
    assert mode(target) == 0o755 and list(target.iterdir()) == []


def test_a_file_in_its_place_is_refused(tmp_path):
    (tmp_path / 'PDF Remediator').write_text('not a folder')
    with pytest.raises(private_folder.PrivateFolderError):
        private_folder.ensure(tmp_path / 'PDF Remediator')


def test_a_folder_of_another_account_is_refused_and_left_as_it_is(tmp_path, monkeypatch):
    folder = tmp_path / 'PDF Remediator'
    folder.mkdir()
    os.chmod(folder, 0o755)
    uid = os.getuid()
    monkeypatch.setattr(private_folder.os, 'getuid', lambda: uid + 1)  # as if another account had made it
    with pytest.raises(private_folder.PrivateFolderError, match='another account'):
        private_folder.ensure(folder)
    assert mode(folder) == 0o755
