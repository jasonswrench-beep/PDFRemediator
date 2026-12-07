"""Where a selected runtime's parts are, on Windows and on the Mac (pdf_remediator/runtime_layout.py), and the Mac-only pieces
of the launcher and the update check that go with the Mac app."""
import json
import os
import sys
from pathlib import Path

import pytest

from pdf_remediator import launcher, runtime_layout, updates


def test_windows_layout(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime_layout, 'WINDOWS', True)
    assert runtime_layout.program(tmp_path, 'tesseract') == tmp_path / 'tesseract.exe'
    assert runtime_layout.java_identity_files() == ('bin/java.exe', 'release', 'bin/server/jvm.dll')
    assert runtime_layout.python_site(tmp_path / 'ocr/python.exe') == tmp_path / 'ocr/Lib/site-packages'
    assert runtime_layout.python_site(tmp_path / 'venv/Scripts/python.exe') == tmp_path / 'venv/Lib/site-packages'


def test_mac_layout(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime_layout, 'WINDOWS', False)
    monkeypatch.setattr(runtime_layout.sys, 'platform', 'darwin')
    assert runtime_layout.program(tmp_path, 'tesseract') == tmp_path / 'tesseract'
    assert runtime_layout.java_identity_files() == ('bin/java', 'release', 'lib/server/libjvm.dylib')
    for version in ('3.9', '3.14'):
        (tmp_path / 'python/lib' / ('python' + version) / 'site-packages').mkdir(parents=True)
    # The newest Python's site wins (3.14 sorts after 3.9 by number, not by text).
    assert runtime_layout.python_site(tmp_path / 'python/bin/python3') == tmp_path / 'python/lib/python3.14/site-packages'


def test_mac_layout_without_a_site_folder(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime_layout, 'WINDOWS', False)
    expected = 'python%d.%d' % sys.version_info[:2]
    assert runtime_layout.python_site(tmp_path / 'bin/python3') == tmp_path / 'lib' / expected / 'site-packages'


@pytest.mark.skipif(os.name == 'nt', reason='Windows reports crashes as codes, not signals')
def test_signals_are_described_in_plain_words():
    assert launcher.describe_exit_code(-11) == 'It was stopped by an access violation (the program touched memory it may not use) (signal SIGSEGV).'
    assert 'being stopped at once' in launcher.describe_exit_code(-9)
    assert launcher.describe_exit_code(3) == 'It ended with code 3.'


def test_the_mac_app_finds_its_release_beside_its_source(monkeypatch, tmp_path):
    work = tmp_path / 'Users/Shared/PDF Remediator'
    work.mkdir(parents=True)
    app = tmp_path / 'PDF Remediator.app/Contents/Resources/app'
    (app / 'src/pdf_remediator').mkdir(parents=True)
    monkeypatch.setattr(updates, '__file__', str(app / 'src/pdf_remediator/updates.py'))
    assert updates.installed_release(work) is None
    (app / 'package-manifest.json').write_text(json.dumps({'release': '1.1.0'}), encoding='utf-8')
    assert updates.installed_release(work) == '1.1.0'
    # A manifest in the project folder itself (the Windows package) still comes first.
    (work / 'package-manifest.json').write_text(json.dumps({'release': '1.0.0'}), encoding='utf-8')
    assert updates.installed_release(work) == '1.0.0'


def test_a_settings_path_may_start_at_the_home_folder(tmp_path, monkeypatch):
    # The Mac app's settings put each account's reviews in ~/Library/Application Support/PDF Remediator.
    from pdf_remediator.config import load_config
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    monkeypatch.setenv('USERPROFILE', str(tmp_path / 'home'))
    settings = tmp_path / 'app' / 'local-runtime.toml'
    settings.parent.mkdir()
    settings.write_text('[runtime]\nproject_root = "~/Library/Application Support/PDF Remediator"\njava_home = "runtime/java"\n', encoding='utf-8')
    config = load_config(settings)
    assert config.project_root == tmp_path / 'home' / 'Library' / 'Application Support' / 'PDF Remediator'
    assert config.java_home == (tmp_path / 'app' / 'runtime' / 'java').resolve()
