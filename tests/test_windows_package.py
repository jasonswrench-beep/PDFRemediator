"""Portable refusal/integrity contracts for the offline internal package builder."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import zipfile

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "scripts/package-windows.py"
spec = importlib.util.spec_from_file_location("windows_package", SOURCE)
package = importlib.util.module_from_spec(spec)
spec.loader.exec_module(package)
TEST_RUNTIME = {"version": "3.14.9", "abi": "cp314"}
RENAMED_COPY = "msvcp140-7c26614e1d733892c2deac7e245ce115.dll"  # pikepdf's wheel carries Microsoft's msvcp140.dll under a hashed name


@pytest.mark.parametrize("missing", sorted(package.ICON_ASSETS))
def test_build_refuses_missing_reviewed_icon_before_runtime_or_output(tmp_path, monkeypatch, missing):
    from types import SimpleNamespace
    monkeypatch.setattr(package, "os", SimpleNamespace(name="nt"))
    plan = {"schema": "windows-internal-inputs-1", "release_status": "internal-unqualified",
            "ai_enabled": False, "redistribution_cleared": False,
            "source": {"files": {name: "0" * 64 for name in package.ICON_ASSETS - {missing}}}}
    output = tmp_path / "new-build"
    with pytest.raises(package.Refusal, match="Both exact reviewed application icon assets"):
        package.build(plan, output, Path("never-executed"))
    assert not output.exists()


@pytest.mark.parametrize("name", ["other.svg", "other.ico", "pdfremediator.svg", "private.png"])
def test_source_icon_extension_does_not_allow_arbitrary_assets(name):
    files = {asset: "0" * 64 for asset in package.ICON_ASSETS}
    files["src/pdf_remediator/web_assets/" + name] = "0" * 64
    with pytest.raises(package.Refusal, match="Only application source and exact declared icon assets"):
        package.validate_source({"files": files})


@pytest.mark.parametrize("name", sorted(package.EDITOR_FONT_ASSETS))
@pytest.mark.parametrize("change", ["missing", "changed"])
def test_source_refuses_missing_or_changed_editor_font_or_notices(name, change):
    files = {asset: "0" * 64 for asset in package.ICON_ASSETS}
    files.update(package.EDITOR_FONT_ASSETS)
    if change == "missing":
        del files[name]
    else:
        files[name] = "0" * 64
    with pytest.raises(package.Refusal, match="exact OCR editor font, complete license and provenance"):
        package.validate_source({"files": files})


@pytest.mark.parametrize("name", ["another.ttf", "NotoSans-Regular.otf", "notosans-regular.ttf"])
def test_font_allowlist_does_not_admit_arbitrary_binary_fonts(name):
    files = {asset: "0" * 64 for asset in package.ICON_ASSETS}
    files.update(package.EDITOR_FONT_ASSETS)
    files["src/pdf_remediator/data/" + name] = "0" * 64
    with pytest.raises(package.Refusal, match="Only application source"):
        package.validate_source({"files": files})


def test_build_launcher_builds_offline_from_the_lock_with_the_checked_icon(tmp_path, monkeypatch):
    from types import SimpleNamespace
    icon = tmp_path / "reviewed icon.ico"
    icon.write_bytes(b"authored icon stub")
    payload = tmp_path / "payload"
    (payload / "NOTICES").mkdir(parents=True)
    calls = []
    def cargo_stub(argv, **kwargs):
        calls.append((argv, kwargs))
        target = Path(argv[argv.index("--target-dir") + 1]) / package.LAUNCHER_TARGET / "release"
        target.mkdir(parents=True)
        (target / "pdf-remediator.exe").write_bytes(b"authored program stub; never a qualified executable")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(package.subprocess, "run", cargo_stub)
    monkeypatch.setattr(package, "launcher_components", lambda cargo, env: [
        {"name": "authored-part", "version": "1.0.0", "license": "MIT", "texts": ["authored licence text"]},
        {"name": "unlicensed-part", "version": "2.0.0", "license": "MIT", "texts": []}])
    package.build_launcher(Path("declared cargo"), tmp_path / "out", icon, payload)
    argv, options = calls[0]
    assert argv[:2] == ["declared cargo", "build"] and "--locked" in argv and "--offline" in argv and "--release" in argv
    assert argv[argv.index("--target") + 1] == "x86_64-pc-windows-msvc"
    assert Path(argv[argv.index("--manifest-path") + 1]) == SOURCE.parent / "windows-launcher" / "Cargo.toml"
    env = options["env"]
    assert env["PDFR_LAUNCHER_ICON"] == str(icon) and env["PDFR_MIN_VC_RUNTIME"] == package.MS_RUNTIME_MINIMUM
    flags = env["CARGO_ENCODED_RUSTFLAGS"].split("\x1f")
    assert flags[:2] == ["-C", "target-feature=+crt-static"] and "RUSTFLAGS" not in env
    assert "CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_RUSTFLAGS" not in env, "only one set of flags, so none is silently ignored"
    remaps = [flag for flag in flags if flag.startswith("--remap-path-prefix=")]
    assert [flag.rsplit("=", 1)[1] for flag in remaps] == ["home", "rustup", "cargo", "launcher", "target"], "broadest first"
    assert (payload / "PDF Remediator.exe").read_bytes() == b"authored program stub; never a qualified executable"
    notices = (payload / "NOTICES" / package.LAUNCHER_NOTICES).read_text(encoding="utf-8")
    assert "Used by: authored-part 1.0.0\n" in notices and "authored licence text" in notices
    assert "Used by: unlicensed-part 2.0.0\n" in notices and "its manifest says MIT" in notices


def test_build_launcher_refuses_icon_changed_during_the_build(tmp_path, monkeypatch):
    from types import SimpleNamespace
    icon = tmp_path / "reviewed.ico"
    icon.write_bytes(b"authored original icon")
    def cargo_stub(*args, **kwargs):
        icon.write_bytes(b"authored replacement icon")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(package.subprocess, "run", cargo_stub)
    with pytest.raises(package.Refusal, match="icon changed during the build"):
        package.build_launcher(Path("declared cargo"), tmp_path / "out", icon, tmp_path / "payload")


def test_build_launcher_reports_a_failed_build(tmp_path, monkeypatch):
    from types import SimpleNamespace
    icon = tmp_path / "reviewed.ico"
    icon.write_bytes(b"authored icon")
    monkeypatch.setattr(package.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=101, stdout="", stderr="error[E0425]: authored failure"))
    with pytest.raises(package.Refusal, match="did not build: error\\[E0425\\]: authored failure"):
        package.build_launcher(Path("declared cargo"), tmp_path / "out", icon, tmp_path / "payload")


def wheel_metadata(archive, metadata_path, text, filename, requires_python=">=3.11"):
    from packaging.utils import parse_wheel_filename
    _, _, _, tags = parse_wheel_filename(filename)
    archive.writestr(metadata_path, text + ("Requires-Python: " + requires_python + "\n" if requires_python else ""))
    archive.writestr(metadata_path.rsplit("/", 1)[0] + "/WHEEL", "Wheel-Version: 1.0\n" +
                     "".join("Tag: " + str(tag) + "\n" for tag in sorted(tags, key=str)))


@pytest.mark.parametrize("name", ["../file", "/root", "C:/root", "a\\b", "a//b", "a/./b", "a/../b",
    "file.", "folder /x", "AUX.txt", "con", "lpt9.dat", "x:n", "a?b", "a*b", "a|b", 'a"b', "a<b", "a>b", "a\nb", ""])
def test_windows_unsafe_names_refused(name):
    with pytest.raises(package.Refusal):
        package.safe_name(name)


@pytest.mark.parametrize("name", ["runtime/python/python.exe", "src/pdf_remediator/web_assets/app.js", "NOTICES/LICENSE.txt"])
def test_windows_relative_names_accepted(name):
    assert package.safe_name(name) == name


@pytest.mark.parametrize("names", [["a", "A"], ["a", "a"], ["folder/a", "folder/A"]])
def test_archive_conflicting_members_refused(tmp_path, names):
    path = tmp_path / "input.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for name in names:
            archive.writestr(name, b"data")
    with zipfile.ZipFile(path) as archive, pytest.raises(package.Refusal, match="colliding"):
        list(package.entries(archive))


def test_archive_link_refused_before_extraction(tmp_path):
    path = tmp_path / "link.zip"
    entry = zipfile.ZipInfo("linked")
    entry.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(entry, "../outside")
    with zipfile.ZipFile(path) as archive, pytest.raises(package.Refusal, match="Nonregular"):
        list(package.entries(archive))


def test_archive_byte_budget_refused(tmp_path, monkeypatch):
    path = tmp_path / "large.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("data", b"12345")
    monkeypatch.setattr(package, "MAX_BYTES", 4)
    with zipfile.ZipFile(path) as archive, pytest.raises(package.Refusal, match="byte limit"):
        list(package.entries(archive))


def test_archive_path_failure_writes_nothing(tmp_path):
    path = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("safe.txt", "safe")
        archive.writestr("../outside.txt", "bad")
    target = tmp_path / "new"
    with pytest.raises(package.Refusal):
        package.extract_checked(path, target, set())
    assert not target.exists()
    assert not (tmp_path / "outside.txt").exists()


def test_repeated_archive_cannot_replace_prior_file(tmp_path):
    path = tmp_path / "valid.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("keep.txt", "original")
    target, occupied = tmp_path / "new", set()
    package.extract_checked(path, target, occupied)
    with pytest.raises(package.Refusal, match="collide"):
        package.extract_checked(path, target, occupied)
    assert (target / "keep.txt").read_text() == "original"


def test_explicit_native_map_never_copies_unlisted_local_data(tmp_path):
    source = tmp_path / "vendor"
    source.mkdir()
    (source / "java.exe").write_bytes(b"vendor")
    (source / "private.log").write_bytes(b"private")
    target = tmp_path / "new"
    package.copy_map({"root": str(source), "origin": "declared synthetic vendor", "files": {
        "java.exe": package.sha(source / "java.exe")}}, target)
    assert package.snapshot(target) == {"java.exe": hashlib.sha256(b"vendor").hexdigest()}
    assert (source / "private.log").read_bytes() == b"private"


def test_changed_native_file_refused_without_copy(tmp_path):
    source = tmp_path / "vendor"
    source.mkdir()
    (source / "tool").write_bytes(b"changed")
    target = tmp_path / "new"
    with pytest.raises(package.Refusal, match="changed"):
        package.copy_map({"root": str(source), "origin": "synthetic", "files": {"tool": "0" * 64}}, target)
    assert not target.exists()


def test_explicit_map_cannot_escape_root(tmp_path):
    outside = tmp_path / "keep.txt"
    outside.write_bytes(b"original")
    with pytest.raises(package.Refusal):
        package.copy_map({"root": str(tmp_path / "vendor"), "origin": "synthetic", "files": {
            "../keep.txt": package.sha(outside)}}, tmp_path / "new")
    assert outside.read_bytes() == b"original"


def test_reviewed_download_hash_required(tmp_path):
    file = tmp_path / "archive.zip"
    file.write_bytes(b"changed")
    with pytest.raises(package.Refusal, match="hash mismatch"):
        package.checked_file({"path": str(file), "sha256": "0" * 64, "origin": "https://example.invalid"})


def test_download_origin_required(tmp_path):
    file = tmp_path / "archive.zip"
    file.write_bytes(b"archive")
    with pytest.raises(package.Refusal, match="origin"):
        package.checked_file({"path": str(file), "sha256": package.sha(file)})


@pytest.mark.parametrize("filename", ["pillow-12.3.0-cp312-cp312-win_amd64.whl",
                                      "pillow-12.3.0-cp314-cp314t-win_amd64.whl",
                                      "pillow-12.3.0-cp314-cp314-manylinux_2_28_x86_64.whl"])
def test_nonportable_wheel_tag_refused(tmp_path, filename):
    file = tmp_path / filename
    with zipfile.ZipFile(file, "w") as archive:
        wheel_metadata(archive, "pillow-12.3.0.dist-info/METADATA", "Name: pillow\nVersion: 12.3.0\n", file.name)
    with pytest.raises(package.Refusal, match="runtime"):
        package.inspect_wheel(file, {"name": "pillow", "version": "12.3.0"}, TEST_RUNTIME)


def test_wheel_metadata_must_match_reviewed_filename(tmp_path):
    file = tmp_path / "packaging-26.3-py3-none-any.whl"
    with zipfile.ZipFile(file, "w") as archive:
        wheel_metadata(archive, "packaging-26.3.dist-info/METADATA", "Name: packaging\nVersion: 1.0\n", file.name)
    with pytest.raises(package.Refusal, match="metadata"):
        package.inspect_wheel(file, {"name": "packaging", "version": "26.3"}, TEST_RUNTIME)


def test_wheel_unsupported_relocation_refused(tmp_path):
    file = tmp_path / "packaging-26.3-py3-none-any.whl"
    with zipfile.ZipFile(file, "w") as archive:
        wheel_metadata(archive, "packaging-26.3.dist-info/METADATA", "Name: packaging\nVersion: 26.3\n", file.name)
        archive.writestr("packaging-26.3.data/scripts/unexpected.exe", "data")
    with pytest.raises(package.Refusal, match="relocation"):
        package.inspect_wheel(file, {"name": "packaging", "version": "26.3"}, TEST_RUNTIME)


def test_valid_wheel_metadata_and_tag(tmp_path):
    file = tmp_path / "packaging-26.3-py3-none-any.whl"
    with zipfile.ZipFile(file, "w") as archive:
        wheel_metadata(archive, "packaging-26.3.dist-info/METADATA", "Name: packaging\nVersion: 26.3\n", file.name)
    assert package.inspect_wheel(file, {"name": "packaging", "version": "26.3"}, TEST_RUNTIME) == []


def test_wheel_documentation_relocation_keeps_vendor_bytes(tmp_path):
    file = tmp_path / "fonttools-4.67.0-cp314-cp314-win_amd64.whl"
    with zipfile.ZipFile(file, "w") as archive:
        wheel_metadata(archive, "fonttools-4.67.0.dist-info/METADATA", "Name: fonttools\nVersion: 4.67.0\n", file.name)
        archive.writestr("fontTools/__init__.py", "# vendor")
        archive.writestr("fonttools-4.67.0.data/data/share/man/man1/ttx.1", b"unchanged vendor manual")
    package.inspect_wheel(file, {"name": "fonttools", "version": "4.67.0"}, TEST_RUNTIME)
    root = tmp_path / "python"
    moved = package.extract_wheel(file, root, set())
    assert (root / "share/man/man1/ttx.1").read_bytes() == b"unchanged vendor manual"
    assert (root / "Lib/site-packages/fontTools/__init__.py").read_text() == "# vendor"
    assert moved == [{"wheel_member": "fonttools-4.67.0.data/data/share/man/man1/ttx.1", "installed_path": "share/man/man1/ttx.1"}]


def test_wheel_relocation_cannot_replace_another_component(tmp_path):
    file = tmp_path / "collision.whl"
    with zipfile.ZipFile(file, "w") as archive:
        archive.writestr("demo.data/data/python.exe", b"replacement")
    root = tmp_path / "python"
    root.mkdir()
    (root / "python.exe").write_bytes(b"original")
    with pytest.raises(package.Refusal, match="collide"):
        package.extract_wheel(file, root, {(root / "python.exe").absolute().as_posix().casefold()})
    assert (root / "python.exe").read_bytes() == b"original"


@pytest.mark.parametrize("requires_python", [None, ">=3.15", "<3.14"])
def test_wheel_requires_python_must_include_exact_runtime(tmp_path, requires_python):
    file = tmp_path / "packaging-26.3-py3-none-any.whl"
    with zipfile.ZipFile(file, "w") as archive:
        wheel_metadata(archive, "packaging-26.3.dist-info/METADATA", "Name: packaging\nVersion: 26.3\n",
                       file.name, requires_python)
    with pytest.raises(package.Refusal, match="Requires-Python"):
        package.inspect_wheel(file, {"name": "packaging", "version": "26.3"}, TEST_RUNTIME)


@pytest.mark.parametrize("format_text", [None, "Wheel-Version: 2.0\nTag: py3-none-any\n",
                                         "Wheel-Version: 1.0\nTag: cp313-cp313-win_amd64\n"])
def test_wheel_format_metadata_must_match_filename(tmp_path, format_text):
    file = tmp_path / "packaging-26.3-py3-none-any.whl"
    with zipfile.ZipFile(file, "w") as archive:
        archive.writestr("packaging-26.3.dist-info/METADATA", "Name: packaging\nVersion: 26.3\nRequires-Python: >=3.11\n")
        if format_text:
            archive.writestr("packaging-26.3.dist-info/WHEEL", format_text)
    with pytest.raises(package.Refusal, match="format"):
        package.inspect_wheel(file, {"name": "packaging", "version": "26.3"}, TEST_RUNTIME)


def test_wheel_markers_use_packaged_windows_runtime_and_no_extras(tmp_path):
    file = tmp_path / "demo-1.0-py3-none-any.whl"
    metadata = ('Name: demo\nVersion: 1.0\nRequires-Dist: win-only>=2; sys_platform == "win32"\n'
                'Requires-Dist: current-only; python_full_version == "3.14.9"\n'
                'Requires-Dist: ignored; sys_platform == "linux"\n'
                'Requires-Dist: optional; extra == "test"\n')
    with zipfile.ZipFile(file, "w") as archive:
        wheel_metadata(archive, "demo-1.0.dist-info/METADATA", metadata, file.name)
    assert [str(req) for req in package.inspect_wheel(file, {"name": "demo", "version": "1.0"}, TEST_RUNTIME)] == [
        'win-only>=2; sys_platform == "win32"', 'current-only; python_full_version == "3.14.9"']


@pytest.mark.parametrize("requirement", ["missing>=1", "child>=2", "child[optional]>=1",
                                         "child @ https://example.invalid/child.whl"])
def test_active_dependency_requires_complete_exact_closure(requirement):
    from packaging.requirements import Requirement
    lock = {"direct_dependencies": ["root"], "wheels": [{"name": "root", "version": "1"}, {"name": "child", "version": "1"}]}
    with pytest.raises(package.Refusal, match="dependenc"):
        package.check_dependency_closure(lock, {"root": [Requirement(requirement)], "child": []})


def test_transitive_dependency_closure_accepts_exact_satisfied_graph():
    from packaging.requirements import Requirement
    lock = {"direct_dependencies": ["root"], "wheels": [{"name": "root", "version": "1"}, {"name": "child", "version": "1"},
                                                        {"name": "leaf", "version": "3"}]}
    package.check_dependency_closure(lock, {"root": [Requirement("child>=1")], "child": [Requirement("leaf==3")], "leaf": []})


def test_unnecessary_transitive_wheel_is_refused():
    lock = {"direct_dependencies": ["root"], "wheels": [{"name": "root", "version": "1"}, {"name": "unused", "version": "1"}]}
    with pytest.raises(package.Refusal, match="unreachable"):
        package.check_dependency_closure(lock, {"root": [], "unused": []})


def test_runtime_lock_matches_exact_project_core_dependencies():
    import tomllib
    from packaging.requirements import Requirement
    from packaging.specifiers import SpecifierSet
    from packaging.utils import canonicalize_name
    lock, digest, raw = package.load_runtime_lock()
    project = tomllib.loads((SOURCE.parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
    direct = {canonicalize_name(req.name): str(req.specifier) for req in map(Requirement, project["project"]["dependencies"])}
    locked = {item["name"]: "==" + item["version"] for item in lock["wheels"] if item["name"] in lock["direct_dependencies"]}
    assert direct == locked
    assert lock["python"]["version"] in SpecifierSet(project["project"]["requires-python"])
    assert digest == hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize("field,value", [("abi", "cp314t"), ("threading", "free-threaded"), ("architecture", "win32"),
                                         ("filename", "python-3.11.9-embed-amd64.zip"), ("origin", "https://example.invalid/python.zip"),
                                         ("sha256", "invalid")])
def test_inconsistent_runtime_lock_is_refused(tmp_path, monkeypatch, field, value):
    lock = json.loads(package.RUNTIME_LOCK.read_text(encoding="utf-8"))
    lock["python"][field] = value
    file = tmp_path / "lock.json"
    file.write_text(json.dumps(lock), encoding="utf-8")
    monkeypatch.setattr(package, "RUNTIME_LOCK", file)
    with pytest.raises(package.Refusal, match="lock"):
        package.load_runtime_lock()


def test_duplicate_runtime_lock_wheel_is_refused(tmp_path, monkeypatch):
    lock = json.loads(package.RUNTIME_LOCK.read_text(encoding="utf-8"))
    lock["wheels"].append(lock["wheels"][0])
    file = tmp_path / "lock.json"
    file.write_text(json.dumps(lock), encoding="utf-8")
    monkeypatch.setattr(package, "RUNTIME_LOCK", file)
    with pytest.raises(package.Refusal, match="duplicated"):
        package.load_runtime_lock()


def test_plan_cannot_choose_a_different_runtime_lock():
    with pytest.raises(package.Refusal, match="bind"):
        package.prepare_runtime_inputs({"runtime_lock_sha256": "0" * 64})


@pytest.mark.parametrize("field,value", [("version", "3.11.9"), ("origin", "https://example.invalid/other.zip"), ("sha256", "0" * 64)])
def test_local_plan_cannot_redefine_reviewed_input(tmp_path, field, value):
    file = tmp_path / "selected.zip"
    file.write_bytes(b"declared synthetic input")
    item = {"path": str(file), "version": "3.14.9", "origin": "https://www.python.org/selected.zip", "sha256": package.sha(file)}
    locked = {key: item[key] for key in ("version", "origin", "sha256")}
    locked["filename"] = file.name
    locked[field] = value
    with pytest.raises(package.Refusal, match="exact runtime lock"):
        package.check_locked_input(item, locked)


def recorded_wheel(tmp_path, name, version, requirements=(), members=None):
    import base64
    import csv
    import io
    filename = name.replace("-", "_") + "-" + version + "-py3-none-any.whl"
    path = tmp_path / filename
    root = name.replace("-", "_") + "-" + version + ".dist-info"
    data = {root + "/METADATA": ("Name: " + name + "\nVersion: " + version + "\nRequires-Python: >=3.11\n" +
            "".join("Requires-Dist: " + item + "\n" for item in requirements)).encode(),
            root + "/WHEEL": b"Wheel-Version: 1.0\nTag: py3-none-any\n", **(members or {})}
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    for member, raw in data.items():
        writer.writerow([member, "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).rstrip(b"=").decode(), str(len(raw))])
    writer.writerow([root + "/RECORD", "", ""])
    data[root + "/RECORD"] = output.getvalue().encode()
    with zipfile.ZipFile(path, "w") as archive:
        for member, raw in data.items():
            archive.writestr(member, raw)
    return {"name": name, "version": version, "filename": filename, "path": str(path),
            "origin": "https://files.pythonhosted.org/packages/synthetic/" + filename, "sha256": package.sha(path)}


def synthetic_ocr_plan(tmp_path, monkeypatch, extra_native=None, omit=()):
    """Authored bytes test assembly without running supplier/native code."""
    python = tmp_path / "python-3.14.9-embed-amd64.zip"
    with zipfile.ZipFile(python, "w") as archive:
        for name in ("python.exe", "python314.dll", "python314.zip", "python314._pth", "vcruntime140.dll", "vcruntime140_1.dll"):
            archive.writestr(name, b"synthetic factory bytes")
    runtime = {"version": "3.14.9", "abi": "cp314", "filename": python.name, "origin": "https://www.python.org/synthetic/" + python.name,
               "sha256": package.sha(python)}
    wheels = [recorded_wheel(tmp_path, "ocrmypdf", "17.13.0", ["child[pdfa]>=1"]),
              recorded_wheel(tmp_path, "child", "1", ['leaf>=1; extra == "pdfa"']),
              recorded_wheel(tmp_path, "leaf", "1", members={
                  "leaf/_core.pyd": b"MZ\0head\0" + RENAMED_COPY.encode() + b"\0VCRUNTIME140.dll\0", "leaf.libs/" + RENAMED_COPY: b"microsoft copy"})]
    native = tmp_path / "native"
    native.mkdir()
    for name in ("tesseract.exe", "doc/LICENSE", "tessdata/pdf.ttf"):
        path = native / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(("synthetic " + name).encode())
    for name, data in (extra_native or {}).items():
        path = native / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    model_root = tmp_path / "models"
    model_root.mkdir()
    models = []
    for name in ("eng.traineddata", "osd.traineddata", "LICENSE", "README.md"):
        path = model_root / name
        path.write_bytes(("synthetic " + name).encode())
        models.append({"path": str(path), "filename": name, "version": "test", "origin": "synthetic immutable model/" + name, "sha256": package.sha(path)})
    lock = {"python": runtime, "direct_dependencies": ["ocrmypdf"], "wheels": wheels,
            "native": {"origin": "synthetic native archive", "files": package.snapshot(native), **({"omit": sorted(omit)} if omit else {})},
            "models": models}
    raw = json.dumps(lock, sort_keys=True).encode()
    digest = hashlib.sha256(raw).hexdigest()
    monkeypatch.setattr(package, "load_ocr_lock", lambda: (lock, digest, raw))
    plan = {"ocr_enabled": True, "ocr": {"runtime_lock_sha256": digest, "python": dict(runtime, path=str(python)),
            "wheels": wheels, "tesseract": {"root": str(native), **lock["native"]}, "models": models}}
    return plan, lock, raw


def test_exact_optional_ocr_lock_has_separate_maintained_runtime_and_english_models():
    lock, digest, raw = package.load_ocr_lock()
    assert digest == hashlib.sha256(raw).hexdigest()
    assert len(lock["wheels"]) == 31
    assert lock["python"] == package.load_runtime_lock()[0]["python"]
    assert lock["enabled_languages"] == ["eng"]
    assert {row["filename"] for row in lock["models"]} == {"eng.traineddata", "osd.traineddata", "LICENSE", "README.md"}
    assert len(lock["native"]["files"]) == 138
    assert "tesseract-uninstall.exe" not in lock["native"]["files"]


# --- the Tesseract files that are left out ---------------------------------------------------------------------

# The 33 libraries that tesseract.exe needs (found by following library names through the real files; see docs/LICENCE-REVIEW.md).
TESSERACT_NEEDED_LIBRARIES = {
    "libarchive-13.dll", "libb2-1.dll", "libbrotlicommon.dll", "libbrotlidec.dll", "libbz2-1.dll", "libcurl-4.dll", "libdeflate.dll",
    "libexpat-1.dll", "libgcc_s_seh-1.dll", "libgif-7.dll", "libiconv-2.dll", "libidn2-0.dll", "libintl-8.dll", "libjbig-0.dll",
    "libjpeg-8.dll", "libleptonica-6.dll", "liblerc.dll", "liblz4.dll", "liblzma-5.dll", "libopenjp2-7.dll", "libpng16-16.dll",
    "libpsl-5.dll", "libsharpyuv-0.dll", "libssh2-1.dll", "libstdc++-6.dll", "libtesseract-5.dll", "libtiff-6.dll",
    "libunistring-5.dll", "libwebp-7.dll", "libwebpmux-3.dll", "libwinpthread-1.dll", "libzstd.dll", "zlib1.dll"}


def test_real_lock_leaves_out_only_files_tesseract_exe_does_not_need():
    lock = package.load_ocr_lock()[0]
    files, omit = lock["native"]["files"], set(lock["native"]["omit"])
    kept = set(files) - omit
    assert len(files) == 138 and len(omit) == 67 and len(kept) == 71
    assert package.NATIVE_ALWAYS_KEPT <= kept
    kept_libraries = {name for name in kept if name.lower().endswith(".dll")}
    assert {name.lower() for name in kept_libraries} == {name.lower() for name in TESSERACT_NEEDED_LIBRARIES}
    assert "libjbig-0.dll" in kept, "tesseract.exe loads it through libtiff, so it stays and needs its notice"
    assert not any(name.endswith(".exe") and name != "tesseract.exe" for name in kept)
    assert not any(name.startswith("$PLUGINSDIR/") or name.endswith(".jar") for name in kept)
    assert "tessdata/pdf.ttf" in kept
    assert any(name.startswith("tessdata/configs/") for name in kept), "the hocr, pdf, txt and tsv configs are used"


@pytest.mark.parametrize("change", ["required-file", "unknown-file", "unsorted", "duplicate", "not-a-list"])
def test_inconsistent_omission_list_is_refused(tmp_path, monkeypatch, change):
    lock = json.loads(package.OCR_RUNTIME_LOCK.read_text(encoding="utf-8"))
    omit = list(lock["native"]["omit"])
    lock["native"]["omit"] = {"required-file": sorted([*omit, "tesseract.exe"]), "unknown-file": sorted([*omit, "not-in-the-lock.dll"]),
                              "unsorted": omit[::-1], "duplicate": sorted([*omit, omit[0]]), "not-a-list": "tesseract.1.html"}[change]
    file = tmp_path / "lock.json"
    file.write_text(json.dumps(lock), encoding="utf-8")
    monkeypatch.setattr(package, "OCR_RUNTIME_LOCK", file)
    with pytest.raises(package.Refusal, match="omission"):
        package.load_ocr_lock()


def factory_with_libraries(tmp_path, programs):
    root = tmp_path / "factory"
    root.mkdir()
    for name, data in programs.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return {"root": str(root), "origin": "synthetic factory", "files": package.snapshot(root)}


def test_library_names_are_followed_through_other_libraries_in_any_letter_case(tmp_path):
    factory = factory_with_libraries(tmp_path, {
        "tesseract.exe": b"MZ imports LibKeep.DLL", "libkeep.dll": b"MZ imports libdeep.dll", "libdeep.dll": b"MZ",
        "libgone.dll": b"MZ", "text2image.exe": b"MZ imports libgone.dll", "$PLUGINSDIR/System.dll": b"MZ", "doc/LICENSE": b"licence"})
    view = package.tesseract_runtime_view(factory, ["libgone.dll", "text2image.exe", "$PLUGINSDIR/System.dll"])
    assert sorted(view["files"]) == ["doc/LICENSE", "libdeep.dll", "libkeep.dll", "tesseract.exe"]
    assert view["root"] == factory["root"] and len(factory["files"]) == 7, "the locked map itself is not changed"
    assert sorted(package.tesseract_runtime_view(factory, [])["files"]) == sorted(factory["files"])


@pytest.mark.parametrize("omitted", [["libkeep.dll"], ["libdeep.dll"], ["libkeep.dll", "libdeep.dll"]])
def test_omitting_a_library_that_tesseract_exe_needs_is_refused(tmp_path, omitted):
    factory = factory_with_libraries(tmp_path, {"tesseract.exe": b"MZ libkeep.dll", "libkeep.dll": b"MZ libdeep.dll", "libdeep.dll": b"MZ"})
    with pytest.raises(package.Refusal, match="needs a library"):
        package.tesseract_runtime_view(factory, omitted)


def test_a_reference_in_other_letter_case_still_counts_as_needed(tmp_path):
    factory = factory_with_libraries(tmp_path, {"tesseract.exe": b"MZ LIBKEEP.DLL", "libkeep.dll": b"MZ"})
    with pytest.raises(package.Refusal, match="needs a library"):
        package.tesseract_runtime_view(factory, ["libkeep.dll"])


@pytest.mark.parametrize("omitted", [["tesseract.exe"], ["nothing-like-this.dll"], ["doc/LICENSE"]])
def test_the_view_refuses_to_omit_required_or_unknown_files(tmp_path, omitted):
    factory = factory_with_libraries(tmp_path, {"tesseract.exe": b"MZ", "doc/LICENSE": b"licence"})
    with pytest.raises(package.Refusal, match="omission"):
        package.tesseract_runtime_view(factory, omitted)


def test_assembly_packages_only_the_kept_tesseract_files(tmp_path, monkeypatch):
    extra = {"tesseract.exe": b"MZ refers to libkeep.dll", "libkeep.dll": b"MZ", "libgone.dll": b"MZ", "text2image.exe": b"MZ libgone.dll",
             "$PLUGINSDIR/System.dll": b"MZ", "tessdata/ScrollView.jar": b"PK"}
    plan, lock, raw = synthetic_ocr_plan(tmp_path, monkeypatch, extra_native=extra,
                                         omit=["libgone.dll", "text2image.exe", "$PLUGINSDIR/System.dll", "tessdata/ScrollView.jar"])
    prepared = package.prepare_ocr_inputs(plan)
    payload = tmp_path / "payload"
    payload.mkdir()
    package.assemble_ocr_runtime(prepared, payload, set())
    packaged = package.snapshot(payload / "runtime/tesseract")
    assert set(packaged) == {"tesseract.exe", "libkeep.dll", "doc/LICENSE", "tessdata/pdf.ttf",
                             "tessdata/eng.traineddata", "tessdata/osd.traineddata", "tessdata/LICENSE", "tessdata/README.md"}
    assert (payload / "ocr-runtime-baseline.json").read_bytes() == raw


def test_assembly_refuses_when_the_omission_list_would_remove_a_needed_library(tmp_path, monkeypatch):
    plan, lock, raw = synthetic_ocr_plan(tmp_path, monkeypatch, extra_native={"tesseract.exe": b"MZ refers to libkeep.dll", "libkeep.dll": b"MZ"},
                                         omit=["libkeep.dll"])
    prepared = package.prepare_ocr_inputs(plan)
    payload = tmp_path / "payload"
    payload.mkdir()
    with pytest.raises(package.Refusal, match="needs a library"):
        package.assemble_ocr_runtime(prepared, payload, set())
    assert not (payload / "runtime/tesseract/tesseract.exe").exists(), "nothing of Tesseract is copied before the check passes"


def test_legacy_off_plan_has_no_optional_inputs():
    assert package.prepare_ocr_inputs({"ocr_enabled": False}) is None


@pytest.mark.parametrize("plan", [{}, {"ocr_enabled": 0}, {"ocr_enabled": "false"}, {"ocr_enabled": False, "ocr": {}},
                                  {"ocr_enabled": True}, {"ocr_enabled": True, "ocr": {"root": "arbitrary"}}])
def test_optional_ocr_inputs_fail_closed(plan):
    with pytest.raises(package.Refusal):
        package.prepare_ocr_inputs(plan)


def test_optional_ocr_preflight_resolves_real_metadata_extras_and_exact_inputs(tmp_path, monkeypatch):
    plan, lock, raw = synthetic_ocr_plan(tmp_path, monkeypatch)
    prepared = package.prepare_ocr_inputs(plan)
    assert prepared["active_extras"] == {"child": ["pdfa"]}
    assert len(prepared["wheels"]) == 3 and prepared["raw"] == raw


@pytest.mark.parametrize("change", ["lock", "wheel-missing", "wheel-extra", "model-fra", "model-bytes", "factory-map", "factory-extra", "factory-bytes"])
def test_optional_ocr_forged_or_incomplete_inputs_refused(tmp_path, monkeypatch, change):
    plan, lock, raw = synthetic_ocr_plan(tmp_path, monkeypatch)
    ocr = plan["ocr"]
    if change == "lock":
        ocr["runtime_lock_sha256"] = "0" * 64
    elif change == "wheel-missing":
        ocr["wheels"] = ocr["wheels"][:-1]
    elif change == "wheel-extra":
        ocr["wheels"] = [*ocr["wheels"], ocr["wheels"][0]]
    elif change == "model-fra":
        ocr["models"] = [*ocr["models"], dict(ocr["models"][0], path=str(tmp_path / "fra.traineddata"))]
    elif change == "model-bytes":
        Path(ocr["models"][0]["path"]).write_bytes(b"changed")
    elif change == "factory-map":
        ocr["tesseract"]["files"] = {"tesseract.exe": "0" * 64}
    elif change == "factory-extra":
        (Path(ocr["tesseract"]["root"]) / "private.log").write_bytes(b"do not package")
    else:
        (Path(ocr["tesseract"]["root"]) / "tesseract.exe").write_bytes(b"changed")
    with pytest.raises(package.Refusal):
        package.prepare_ocr_inputs(plan)
    assert not (tmp_path / "output").exists()


def test_optional_ocr_extra_dependency_is_mandatory_and_url_dependency_refused():
    from packaging.requirements import Requirement
    lock = {"python": TEST_RUNTIME, "direct_dependencies": ["root"], "wheels": [{"name": "root", "version": "1"}, {"name": "child", "version": "1"}]}
    for dependencies in ({"root": [Requirement("child[pdfa]")], "child": [Requirement('missing; extra == "pdfa"')]},
                         {"root": [Requirement("child @ https://example.invalid/child.whl")], "child": []}):
        with pytest.raises(package.Refusal, match="closure"):
            package.check_ocr_dependency_closure(lock, dependencies)


@pytest.mark.parametrize("member", ["pdfminer_six-20260107.data/scripts/dumppdf.py", "pdfminer_six-20260107.data/scripts/pdf2txt.py"])
def test_exact_pdfminer_scripts_are_preserved_inert_and_never_global(tmp_path, member):
    row = recorded_wheel(tmp_path, "pdfminer-six", "20260107", members={member: b"#!/vendor/python\n# unchanged"})
    path, root = Path(row["path"]), tmp_path / "private-ocr"
    package.inspect_wheel(path, row, TEST_RUNTIME, all_requirements=True)
    moved = package.extract_wheel(path, root, set(), ocr_scripts=True)
    assert (root / "Scripts" / Path(member).name).read_bytes() == b"#!/vendor/python\n# unchanged"
    assert moved == [{"wheel_member": member, "installed_path": "Scripts/" + Path(member).name}]
    with pytest.raises(package.Refusal, match="relocation"):
        package.inspect_wheel(path, row, TEST_RUNTIME)


@pytest.mark.parametrize("member", ["pdfminer_six-20260107.data/scripts/unexpected.exe", "pdfminer_six-20260107.data/scripts/other.py"])
def test_optional_ocr_does_not_allow_arbitrary_script_relocations(tmp_path, member):
    row = recorded_wheel(tmp_path, "pdfminer-six", "20260107", members={member: b"unreviewed"})
    with pytest.raises(package.Refusal, match="relocation"):
        package.inspect_wheel(Path(row["path"]), row, TEST_RUNTIME, all_requirements=True)
    with pytest.raises(package.Refusal, match="relocation"):
        package.extract_wheel(Path(row["path"]), tmp_path / "output", set(), ocr_scripts=True)


def test_optional_ocr_record_detects_changed_vendor_member(tmp_path):
    row = recorded_wheel(tmp_path, "example", "1", members={"example.py": b"original"})
    path = Path(row["path"])
    with zipfile.ZipFile(path) as archive:
        data = {name: archive.read(name) for name in archive.namelist()}
    data["example.py"] = b"modified"
    with zipfile.ZipFile(path, "w") as archive:
        for name, raw in data.items():
            archive.writestr(name, raw)
    with pytest.raises(package.Refusal, match="RECORD hash"):
        package.inspect_wheel(path, row, TEST_RUNTIME, all_requirements=True)


@pytest.mark.parametrize("ocr_enabled", [False, True])
def test_built_payload_config_and_compiled_installer_bind_optional_ocr_policy(tmp_path, monkeypatch, ocr_enabled):
    import tomllib
    plan, ocr_lock, ocr_raw = synthetic_ocr_plan(tmp_path, monkeypatch)
    if not ocr_enabled:
        plan = {"ocr_enabled": False}
    plan.update(schema="windows-internal-inputs-1", release_status="internal-unqualified", ai_enabled=False, redistribution_cleared=False)
    core = {"python": ocr_lock["python"], "wheels": []}
    core_raw = json.dumps(core, sort_keys=True).encode()
    core_sha = hashlib.sha256(core_raw).hexdigest()
    monkeypatch.setattr(package, "prepare_runtime_inputs", lambda _: (core, core_sha, core_raw, tmp_path / core["python"]["filename"], []))
    # The synthetic Java, OpenDataLoader and veraPDF trees below stand in for the locked ones.
    monkeypatch.setattr(package, "load_native_lock", lambda: (
        {name: {"files": plan["native"][name]["files"], "version": "authored " + name} for name in package.NATIVE_TOOLS}, "0" * 64))
    from types import SimpleNamespace
    monkeypatch.setattr(package, "os", SimpleNamespace(name="nt"))
    # The synthetic source is not a git checkout; the commit check has its own tests (see "building only from a committed tree").
    monkeypatch.setattr(package, "committed_source", lambda source, signing: ("c" * 40, None))
    compiled_icons, launcher_builds, checked_payloads = [], [], []
    def build_launcher_stub(cargo, output, icon, payload):
        compiled_icons.append((Path(icon), package.sha(icon)))
        launcher_builds.append((Path(cargo), Path(output)))
        (payload / "PDF Remediator.exe").write_bytes(b"authored program stub; never a qualified executable")
        (payload / "NOTICES" / package.LAUNCHER_NOTICES).write_text("authored notices stub", encoding="utf-8")
    monkeypatch.setattr(package, "build_launcher", build_launcher_stub)
    nsis_scripts = []
    def makensis_stub(makensis, script):
        nsis_scripts.append((Path(makensis), Path(script)))
        (Path(script).parent / package.INSTALLER_NAME).write_bytes(b"authored NSIS stub; never a qualified executable")
    monkeypatch.setattr(package, "run_makensis", makensis_stub)
    real_payload_check = package.check_no_microsoft_runtime
    monkeypatch.setattr(package, "check_no_microsoft_runtime", lambda payload: (checked_payloads.append(Path(payload)), real_payload_check(payload)))
    plan["native"] = {}
    for group, names in {"java": ["bin/java.exe", "legal/LICENSE", "bin/msvcp140.dll", "bin/ucrtbase.dll", "bin/api-ms-win-core-file-l1-1-0.dll"],
                         "odl": ["jar/opendataloader-pdf-cli.jar", "LICENSE", "NOTICE"],
                         "verapdf": ["verapdf.bat", "bin/cli-1.30.3.jar"]}.items():
        root = tmp_path / group
        for name in names:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"synthetic native")
        plan["native"][group] = {"root": str(root), "origin": "authored " + group, "files": package.snapshot(root)}
    source = tmp_path / "source"
    (source / "src/pdf_remediator").mkdir(parents=True)
    (source / "src/pdf_remediator/__init__.py").write_bytes(b"# authored app")
    for name in package.ICON_ASSETS:
        asset = source / name
        asset.parent.mkdir(parents=True, exist_ok=True)
        asset.write_bytes(("authored asset, not a qualified icon: " + name).encode())
    for name, digest in package.EDITOR_FONT_ASSETS.items():
        asset = source / name
        asset.parent.mkdir(parents=True, exist_ok=True)
        asset.write_bytes((SOURCE.parents[1] / name).read_bytes())
        assert package.sha(asset) == digest
    plan["source"] = {"root": str(source), "origin": "authored source", "files": package.snapshot(source)}
    notices = tmp_path / "notices"
    notices.mkdir()
    (notices / "LICENSE").write_bytes(b"authored notice")
    plan["notices"] = {"root": str(notices), "origin": "authored notices", "files": package.snapshot(notices)}
    output = tmp_path / "new-build"
    plan_file = b'{"stand-in": "the plan file as it was on disk"}\r\n'
    result = package.build(plan, output, Path("declared-cargo"), makensis=Path("declared-makensis"), plan_raw=plan_file)
    payload = output / "payload"
    config = tomllib.loads((payload / "local-runtime.toml").read_text())["runtime"]
    manifest = json.loads((payload / "package-manifest.json").read_text())
    # Which commit it was built from, and the plan file used: in the manifest and the summary, and beside the build, not in the payload.
    assert manifest["source_commit"] == result["source_commit"] == "c" * 40 and result["source_tag"] is None
    assert (output / "build-plan.json").read_bytes() == plan_file and result["build_plan_file_sha256"] == hashlib.sha256(plan_file).hexdigest()
    assert result["build_plan_copy"] == "build-plan.json" and not (payload / "build-plan.json").exists()
    assert json.loads((output / "build-summary.json").read_text())["source_commit"] == "c" * 40
    assert result["makers_signatures_kept_not_validating_now"] == [] and result["foreign_signatures_replaced"] == []
    bound = (output / "installer-bound.nsi").read_text(encoding="utf-8")
    assert config["ocr_mode"] == "off" and manifest["ai_enabled"] is False
    # Check for updates: the switch an IT department can set, and the exact release the button compares with the published ones.
    assert config["update_check"] == "manual" and manifest["release"] == package.RELEASE
    assert package.RELEASE.startswith(package.APP_VERSION + "-") or package.RELEASE == package.APP_VERSION
    from pdf_remediator.config import load_config
    assert load_config(payload / "local-runtime.toml").update_check == "manual", "the packaged settings load as they are"
    assert result["ocr_enabled"] is manifest["ocr_enabled"] is ocr_enabled
    assert nsis_scripts == [(Path("declared-makensis"), output / "installer-bound.nsi")]
    assert result["status"] == "built" and result["installer"] == str(output / package.INSTALLER_NAME)
    assert result["installer_sha256"] == package.sha(output / package.INSTALLER_NAME)
    settings = dict(re.findall(r'^!define ([A-Z]+) "(.*)"$', bound, re.MULTILINE))
    assert settings["PRODUCTNAME"] == "PDF Remediator" and settings["VERSION"] == package.APP_VERSION
    assert settings["VERSIONWITHBUILD"] == package.APP_VERSION + ".0" and settings["MINVC"] == package.MS_RUNTIME_MINIMUM
    assert Path(settings["PAYLOAD"]) == payload.resolve() and Path(settings["OUTFILE"]) == (output / package.INSTALLER_NAME).resolve()
    assert Path(settings["ICONFILE"]) == (payload / package.ICON_ICO).resolve()
    assert Path(settings["LICENSEFILE"]) == (payload / "NOTICES/LICENSE").resolve()
    assert "!define UNINSTALLERSIGNCOMMAND" not in bound, "an unsigned build has no signing step"
    assert bound.endswith((SOURCE.parent / "windows-installer.nsi").read_text(encoding="utf-8"))
    assert (output / "windows-vc-runtime.nsh").read_text(encoding="utf-8") == (SOURCE.parent / "windows-vc-runtime.nsh").read_text(encoding="utf-8")
    assert not (output / "payload-parts.nsh").exists(), "removal reads the installed copy's own manifest, not a list built in"
    assert manifest["product"] == "PDF Remediator", "the installer finds an installed copy by this line"
    assert manifest["native_lock_sha256"] == "0" * 64 and manifest["native_versions"]["java"] == "authored java"
    manifest_text = (payload / "package-manifest.json").read_text(encoding="utf-8")
    assert '  "product": "PDF Remediator",\n' in manifest_text
    # The layout REMOVE_PROGRAM reads: the "files" block, one "    \"name\": \"64 hex\"" line per file, closed by "  },".
    block = manifest_text[manifest_text.index('  "files": {\n') + len('  "files": {\n'):manifest_text.index("\n  },\n")].split("\n")
    assert len(block) == len(manifest["files"]) and all(re.fullmatch(r'    "[^"]+": "[0-9a-f]{64}",?', line) for line in block)
    assert "output" not in [item.name for item in payload.iterdir()]
    assert compiled_icons == [(payload / package.ICON_ICO, plan["source"]["files"][package.ICON_ICO])]
    assert all(manifest["files"][name] == plan["source"]["files"][name] == package.sha(payload / name)
               for name in package.ICON_ASSETS)
    assert all(manifest["files"][name] == plan["source"]["files"][name] == digest == package.sha(payload / name)
               for name, digest in package.EDITOR_FONT_ASSETS.items())
    assert manifest["version"] == package.APP_VERSION
    assert (payload / "PDF Remediator.exe").read_bytes() == b"authored program stub; never a qualified executable"
    assert manifest["files"]["NOTICES/" + package.LAUNCHER_NOTICES] == package.sha(payload / "NOTICES" / package.LAUNCHER_NOTICES)
    start_here = (payload / "START-HERE.txt").read_text(encoding="utf-8")
    assert start_here == package.start_here(ocr_enabled, False)
    assert "opens in its own window" in start_here and "Closing that window stops the program" in start_here
    for word in ("edge", "chrome", "browser", "web page", "tab", "tabs"):
        assert not re.search(r"" + word + r"", start_here.lower()), word
    assert (payload / "launch_portable.py").read_text(encoding="utf-8") == package.LAUNCH_PORTABLE
    assert package.FREETYPE_CREDIT in start_here
    assert package.FREETYPE_CREDIT.startswith("Portions of this software are copyright © 2026 The FreeType Project (www.freetype.org). All rights reserved.\n")
    assert "based in part on the work of the FreeType Team" in start_here
    assert launcher_builds == [(Path("declared-cargo"), output)]
    assert checked_payloads == [payload], "the finished payload is checked for Microsoft runtime files before it is listed"
    microsoft = manifest["microsoft_runtime"]
    assert microsoft["minimum_version"] == package.MS_RUNTIME_MINIMUM
    expected = ["runtime/java/bin/api-ms-win-core-file-l1-1-0.dll", "runtime/java/bin/msvcp140.dll", "runtime/java/bin/ucrtbase.dll",
                "runtime/python/vcruntime140.dll", "runtime/python/vcruntime140_1.dll"]
    if ocr_enabled:
        expected += ["runtime/ocr/Lib/site-packages/leaf.libs/" + RENAMED_COPY, "runtime/ocr/vcruntime140.dll", "runtime/ocr/vcruntime140_1.dll"]
    assert microsoft["left_out"] == sorted(expected)
    assert not any(package.is_microsoft_runtime(name) for name in manifest["files"])
    assert not any(package.is_microsoft_runtime(path.name) for path in payload.rglob("*"))
    assert (payload / "runtime/java/bin/java.exe").is_file() and (payload / "runtime/java/legal/LICENSE").is_file()
    if ocr_enabled:
        core = (payload / "runtime/ocr/Lib/site-packages/leaf/_core.pyd").read_bytes()
        assert core == b"MZ\0head\0msvcp140.dll" + b"\0" * (len(RENAMED_COPY) - len("msvcp140.dll")) + b"\0VCRUNTIME140.dll\0"
        assert [row["file"] for row in microsoft["redirected_imports"]] == ["runtime/ocr/Lib/site-packages/leaf/_core.pyd"]
    else:
        assert microsoft["redirected_imports"] == []
    assert (payload / "runtime-baseline.json").read_bytes() == core_raw
    if ocr_enabled:
        assert config["ocr_python"] == "runtime/ocr/python.exe" and config["tesseract_dir"] == "runtime/tesseract"
        assert (payload / "ocr-runtime-baseline.json").read_bytes() == ocr_raw
        assert manifest["ocr_runtime_lock_sha256"] == hashlib.sha256(ocr_raw).hexdigest()
        assert (payload / "runtime/ocr/python314._pth").read_text() == "python314.zip\n.\nLib/site-packages\n"
        assert "../../src" not in (payload / "runtime/ocr/python314._pth").read_text()
        assert (payload / "runtime/tesseract/tessdata/eng.traineddata").is_file()
        assert not (payload / "runtime/tesseract/tessdata/fra.traineddata").exists()
    else:
        assert config["ocr_python"] == "runtime/not-included/python.exe"
        assert manifest["ocr_runtime_lock_sha256"] == ""
        assert not (payload / "ocr-runtime-baseline.json").exists() and not (payload / "runtime/ocr").exists()


# --- Microsoft's runtime files are left out and the installer checks for Microsoft's own copy -------------------

@pytest.mark.parametrize("name,expected", [
    ("vcruntime140.dll", True), ("runtime/python/VCRUNTIME140_1.dll", True), ("msvcp140.dll", True), ("msvcp140_1.dll", True),
    ("msvcp140_atomic_wait.dll", True), ("Lib/site-packages/pikepdf.libs/" + RENAMED_COPY, True), ("concrt140.dll", True),
    ("vcomp140.dll", True), ("ucrtbase.dll", True), ("bin/api-ms-win-crt-heap-l1-1-0.dll", True), ("bin/ext-ms-win-ntuser-window-l1-1-0.dll", True),
    ("python314.dll", False), ("libssl-3.dll", False), ("qpdf30-14efc7eef6c9cae2095b94960308fa11.dll", False), ("vcruntime140.dll.txt", False),
    ("msvcp140-not-a-hash.dll", False), ("legal/microsoft-visual-cpp-runtime.txt", False), ("msvcrt.dll", False), ("libstdc++-6.dll", False)])
def test_microsoft_runtime_file_names(name, expected):
    assert package.is_microsoft_runtime(name) is expected


def test_minimum_runtime_version_is_not_older_than_the_copies_that_used_to_be_carried():
    # Python 3.14.9 and pikepdf 10.17.0 each carried 14.51.36247.0; a program built with those tools can fail on an older runtime.
    assert tuple(int(part) for part in package.MS_RUNTIME_MINIMUM.split(".")) >= (14, 51, 36247, 0)


def test_python_archive_leaves_microsoft_runtime_out_and_lists_it(tmp_path):
    path = tmp_path / "embed.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for name in ("python.exe", "python314.dll", "vcruntime140.dll", "VCRUNTIME140_1.dll"):
            archive.writestr(name, b"data")
    target, left_out = tmp_path / "new", []
    package.extract_checked(path, target, set(), left_out)
    assert sorted(item.name for item in target.iterdir()) == ["python.exe", "python314.dll"]
    assert sorted(left_out) == ["VCRUNTIME140_1.dll", "vcruntime140.dll"]
    everything = tmp_path / "everything"
    package.extract_checked(path, everything, set())
    assert len(list(everything.iterdir())) == 4, "without a left_out list nothing is skipped"


def test_wheel_leaves_the_renamed_microsoft_copy_out_but_keeps_its_notice(tmp_path):
    file = tmp_path / "pikepdf-1.0-cp314-cp314-win_amd64.whl"
    notice = "pikepdf-1.0.dist-info/licenses/third-party-licenses/microsoft-visual-cpp-runtime.txt"
    with zipfile.ZipFile(file, "w") as archive:
        archive.writestr("pikepdf/_core.pyd", b"MZ core")
        archive.writestr("pikepdf.libs/" + RENAMED_COPY, b"microsoft copy")
        archive.writestr("pikepdf.libs/qpdf30-14efc7eef6c9cae2095b94960308fa11.dll", b"MZ qpdf")
        archive.writestr(notice, b"notice text")
    root, left_out = tmp_path / "python", []
    package.extract_wheel(file, root, set(), left_out=left_out)
    site = root / "Lib/site-packages"
    assert left_out == ["Lib/site-packages/pikepdf.libs/" + RENAMED_COPY]
    assert not (site / "pikepdf.libs" / RENAMED_COPY).exists()
    assert (site / "pikepdf.libs/qpdf30-14efc7eef6c9cae2095b94960308fa11.dll").is_file() and (site / "pikepdf/_core.pyd").is_file()
    assert (site / notice).read_bytes() == b"notice text"


def test_native_map_leaves_microsoft_runtime_out_without_reading_it(tmp_path):
    source = tmp_path / "vendor"
    (source / "bin").mkdir(parents=True)
    (source / "bin/java.exe").write_bytes(b"java")
    (source / "bin/vcruntime140.dll").write_bytes(b"microsoft")
    files = {"bin/java.exe": package.sha(source / "bin/java.exe"), "bin/vcruntime140.dll": "0" * 64,
             "bin/api-ms-win-core-file-l1-1-0.dll": "0" * 64}  # wrong digests and a missing file: never read
    item = {"root": str(source), "origin": "synthetic vendor", "files": files}
    target, left_out = tmp_path / "new", []
    package.copy_map(item, target, left_out)
    assert package.snapshot(target) == {"bin/java.exe": hashlib.sha256(b"java").hexdigest()}
    assert sorted(left_out) == ["bin/api-ms-win-core-file-l1-1-0.dll", "bin/vcruntime140.dll"]
    with pytest.raises(package.Refusal):
        package.copy_map(item, tmp_path / "other")


def tree_with_renamed_references(tmp_path, **changes):
    root = tmp_path / "python"
    site = root / "Lib/site-packages"
    files = {"pikepdf/_core.pyd": b"MZ\0head\0" + RENAMED_COPY.encode() + b"\0VCRUNTIME140.dll\0tail",
             "pikepdf.libs/qpdf30-14efc7eef6c9cae2095b94960308fa11.dll": b"MZ\0" + RENAMED_COPY.encode() + b"\0KERNEL32.dll\0",
             "PIL/_imaging.pyd": b"MZ\0VCRUNTIME140.dll\0", "pikepdf/notes.txt": b"mentions " + RENAMED_COPY.encode() + b" in text"}
    files.update(changes)
    for name, data in files.items():
        (site / name).parent.mkdir(parents=True, exist_ok=True)
        (site / name).write_bytes(data)
    return root, files


@pytest.mark.parametrize("spelling", [str.lower, str.upper])
def test_renamed_copy_imports_are_pointed_at_the_system_library(tmp_path, spelling):
    old = spelling(RENAMED_COPY).encode()
    root, files = tree_with_renamed_references(tmp_path, **{"pikepdf/_core.pyd": b"MZ\0head\0" + old + b"\0VCRUNTIME140.dll\0tail"})
    site = root / "Lib/site-packages"
    changes = package.redirect_renamed_runtime(root, ["Lib/site-packages/pikepdf.libs/" + RENAMED_COPY])
    padding = b"\0" * (len(RENAMED_COPY) - len("msvcp140.dll"))
    assert (site / "pikepdf/_core.pyd").read_bytes() == b"MZ\0head\0msvcp140.dll" + padding + b"\0VCRUNTIME140.dll\0tail"
    assert (site / "pikepdf.libs/qpdf30-14efc7eef6c9cae2095b94960308fa11.dll").read_bytes() == b"MZ\0msvcp140.dll" + padding + b"\0KERNEL32.dll\0"
    assert (site / "PIL/_imaging.pyd").read_bytes() == files["PIL/_imaging.pyd"], "files that do not refer to it are untouched"
    assert (site / "pikepdf/notes.txt").read_bytes() == files["pikepdf/notes.txt"], "only programs are changed, never text files"
    assert sorted(change["file"] for change in changes) == ["Lib/site-packages/pikepdf.libs/qpdf30-14efc7eef6c9cae2095b94960308fa11.dll",
                                                            "Lib/site-packages/pikepdf/_core.pyd"]
    assert all(change["now"] == "msvcp140.dll" and change["sha256_before"] != change["sha256_after"] for change in changes)


@pytest.mark.parametrize("data", [b"MZ\0" + RENAMED_COPY.encode() + b"\0" + RENAMED_COPY.encode() + b"\0",
                                  b"MZ\0" + RENAMED_COPY.encode() + b"x\0"])
def test_unexpected_layout_around_the_renamed_copy_is_refused(tmp_path, data):
    root, files = tree_with_renamed_references(tmp_path, **{"pikepdf/_core.pyd": data})
    with pytest.raises(package.Refusal, match="Unexpected layout"):
        package.redirect_renamed_runtime(root, ["Lib/site-packages/pikepdf.libs/" + RENAMED_COPY])


@pytest.mark.parametrize("left_out", [[], ["vcruntime140.dll"], ["Lib/site-packages/leaf.libs/msvcp140-not-a-hash.dll"]])
def test_nothing_is_redirected_unless_a_renamed_copy_was_left_out(tmp_path, left_out):
    root, files = tree_with_renamed_references(tmp_path)
    assert package.redirect_renamed_runtime(root, left_out) == []
    assert (root / "Lib/site-packages/pikepdf/_core.pyd").read_bytes() == files["pikepdf/_core.pyd"]


def test_payload_check_accepts_programs_that_need_only_the_files_the_installer_checks(tmp_path):
    (tmp_path / "a.dll").write_bytes(b"MZ\0VCRUNTIME140.dll\0VCRUNTIME140_1.dll\0MSVCP140.dll\0")
    (tmp_path / "notes.txt").write_bytes(b"msvcp140_1.dll is only named in a text file, " + RENAMED_COPY.encode())
    package.check_no_microsoft_runtime(tmp_path)


@pytest.mark.parametrize("name", ["vcruntime140.dll", "bin/msvcp140.dll", "bin/ucrtbase.dll", "a/api-ms-win-core-file-l1-1-0.dll",
                                  "Lib/pikepdf.libs/" + RENAMED_COPY])
def test_payload_check_refuses_a_microsoft_runtime_file(tmp_path, name):
    (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / name).write_bytes(b"MZ")
    with pytest.raises(package.Refusal, match="must not enter the package"):
        package.check_no_microsoft_runtime(tmp_path)


@pytest.mark.parametrize("needed", [b"msvcp140_1.dll", b"concrt140.dll", b"VCOMP140.DLL", b"vcruntime140_threads.dll"])
def test_payload_check_refuses_a_program_needing_a_runtime_file_the_installer_does_not_check(tmp_path, needed):
    (tmp_path / "tool.exe").write_bytes(b"MZ\0VCRUNTIME140.dll\0" + needed + b"\0")
    with pytest.raises(package.Refusal, match="does not check for"):
        package.check_no_microsoft_runtime(tmp_path)


def test_payload_check_refuses_a_program_still_loading_a_renamed_copy(tmp_path):
    (tmp_path / "_core.pyd").write_bytes(b"MZ\0" + RENAMED_COPY.encode() + b"\0")
    with pytest.raises(package.Refusal, match="renamed copy"):
        package.check_no_microsoft_runtime(tmp_path)


def test_installer_and_launcher_check_for_the_runtime_before_anything_else():
    scripts = SOURCE.parent
    installer = (scripts / "windows-installer.nsi").read_text(encoding="utf-8")
    launcher = launcher_source()
    nsis_check = (scripts / "windows-vc-runtime.nsh").read_text(encoding="utf-8")
    assert installer.index("Call CheckVcRuntime") < installer.index('File /r "${PAYLOAD}\\*"')
    run = launcher[launcher.index("fn run() -> i32"):]
    assert run.index("vc_runtime_problem()") < run.index("python.is_file()") < run.index('run_python(&root, &python, "--no-open"')
    assert 'env!("PDFR_MIN_VC_RUNTIME")' in launcher
    files = {name.lower() for name in package.MS_RUNTIME_SYSTEM_FILES}
    check = launcher[launcher.index("fn vc_runtime_problem()"):launcher.index("fn keep_end(")]
    assert files == set(re.findall(r'"([a-z0-9_]+\.dll)"', check)) - {"ucrtbase.dll"}
    assert files == set(re.findall(r'VC_FILE "([a-z0-9_]+\.dll)"', nsis_check))
    page = re.search(r'VC_RUNTIME_PAGE: &str = "([^"]+)"', launcher).group(1)
    assert f'!define VCPAGE "{page}"' in installer
    assert "${DisableX64FSRedirection}" in nsis_check and "${EnableX64FSRedirection}" in nsis_check


# Words a person must not meet in the installer or START-HERE.txt: it is a normal installer, like the other suite apps'.
NOT_SHOWN = ("trial", "early test", "test version", "beta", "internal", "unqualified", "not ready to share", "do not share", "lawyer")


def installer_code():
    """windows-installer.nsi without its comment lines: what NSIS uses, including every text the person sees."""
    text = (SOURCE.parent / "windows-installer.nsi").read_text(encoding="utf-8")
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(";"))


def shown_installer_code():
    """installer_code() without the manifest's schema name, an identifier the installer compares and never shows."""
    return installer_code().replace("windows-internal-package-1", "")


def test_installer_is_a_standard_setup_like_the_other_suite_apps():
    code = installer_code()
    for word in NOT_SHOWN:
        assert word not in shown_installer_code().lower(), word
    pages = re.findall(r"!insertmacro (MUI_(?:UN)?PAGE_[A-Z]+)", code)
    assert pages == ["MUI_PAGE_WELCOME", "MUI_PAGE_LICENSE", "MUI_PAGE_DIRECTORY", "MUI_PAGE_INSTFILES", "MUI_PAGE_FINISH",
                     "MUI_UNPAGE_CONFIRM", "MUI_UNPAGE_INSTFILES"]
    assert 'InstallDir "$LOCALAPPDATA\\${PRODUCTNAME}"' in code and "RequestExecutionLevel user" in code
    assert 'InstallDirRegKey HKCU "${PRODUCTKEY}" ""' in code and 'WriteRegStr HKCU "${PRODUCTKEY}" "" "$INSTDIR"' in code
    assert 'MUI_FINISHPAGE_SHOWREADME_TEXT "Create desktop shortcut"' in code and "!define MUI_FINISHPAGE_RUN\n" in code
    for value in ("DisplayName", "DisplayIcon", "DisplayVersion", "Publisher", "InstallLocation", "UninstallString", "QuietUninstallString"):
        assert f'WriteRegStr HKCU "${{UNINSTKEY}}" "{value}"' in code, value
    assert 'WriteRegDWORD HKCU "${UNINSTKEY}" "EstimatedSize"' in code
    assert '!define UNINSTKEY "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\${PRODUCTNAME}"' in code
    assert 'WriteUninstaller "$INSTDIR\\uninstall.exe"' in code
    assert 'CreateShortcut "$SMPROGRAMS\\${PRODUCTNAME}.lnk"' in code and 'CreateShortcut "$DESKTOP\\${PRODUCTNAME}.lnk"' in code
    assert '!insertmacro DELETE_OUR_SHORTCUT "$SMPROGRAMS\\${PRODUCTNAME}.lnk"' in code
    assert '!insertmacro DELETE_OUR_SHORTCUT "$DESKTOP\\${PRODUCTNAME}.lnk"' in code
    assert 'Delete "$SMPROGRAMS' not in code and 'Delete "$DESKTOP' not in code, "a shortcut to another copy is never deleted by name alone"
    assert 'DeleteRegKey HKCU "${UNINSTKEY}"' in code and 'DeleteRegKey HKCU "${PRODUCTKEY}"' in code
    assert "Also delete my saved reviews and settings" in code
    # The saved reviews go only when that box is ticked, and the install folder itself only when it is empty.
    assert code.count('RMDir /r "$INSTDIR\\output"') == 1
    at = code.index('RMDir /r "$INSTDIR\\output"')
    assert code.rindex("${If} $DeleteDataState = 1", 0, at) > code.rindex("Section Uninstall", 0, at)
    assert 'RMDir "$INSTDIR"' in code and 'RMDir /r "$INSTDIR"' not in code
    # The program's own files are removed only from a folder that holds an installed copy: the program, its marker, and a manifest
    # that names it.
    begin = code.index("!macro IS_OUR_INSTALLATION")
    check = code[begin:code.index("!macroend", begin)]
    for name in ("package-manifest.json", "${MAINBINARY}", ".installation-complete.json"):
        assert '${FileExists} "$INSTDIR\\' + name + '"' in check, name
    assert '"product": "${PRODUCTNAME}"' in check
    begin = code.index("!macro REMOVE_PROGRAM")
    removal = code[begin:code.index("!macroend", begin)]
    begin = code.index("!macro REMOVE_EMPTY_FOLDERS")
    folders = code[begin:code.index("!macroend", begin)]
    macro = removal + folders
    assert "${If} $R8 = 1" in macro and 'FileOpen $R7 "$INSTDIR\\package-manifest.json" r' in macro and """'  "files": {'""" in macro
    assert 'Delete "$INSTDIR\\$R1"' in removal and 'RMDir "$INSTDIR\\$R1"' in folders and "RMDir /r \"$INSTDIR\\$R1\\__pycache__\"" in folders
    # Fast enough for a visible setup: no detail line per file, and each folder is tried once, when the list leaves it.
    assert removal.index("SetDetailsPrint none") < removal.index('Delete "$INSTDIR\\$R1"') < removal.index("SetDetailsPrint both")
    assert removal.count("Call ${UN}RemoveEmptyFolders") == 2 and "${If} $5 != $6" in removal
    assert '!insertmacro REMOVE_PROGRAM ""' in code[code.index("Section Install"):code.index("Section Uninstall")]
    assert '!insertmacro REMOVE_PROGRAM "un."' in code[code.index("Section Uninstall"):]
    assert "RMDir /r" not in macro.replace('RMDir /r "$INSTDIR\\$R1\\__pycache__"', "").replace('RMDir /r "$INSTDIR\\__pycache__"', ""), \
        "a whole folder is only ever removed when it is the program's Python cache"
    assert "ExecWait" not in code, "no second program is started to remove files"
    uninstall_section = code[code.index("Section Uninstall"):]
    assert uninstall_section.index("Call un.IsOurInstallation") < uninstall_section.index("!insertmacro REMOVE_PROGRAM")
    install_section = code[code.index("Section Install"):code.index("SectionEnd", code.index("Section Install"))]
    assert install_section.index("Call IsOurInstallation") < install_section.index('File /r "${PAYLOAD}\\*"')
    # A silent setup checks the folder too.
    on_init = code[code.index("Function .onInit"):code.index("FunctionEnd", code.index("Function .onInit"))]
    assert "${If} ${Silent}" in on_init and "Call ValidateInstallFolder" in on_init and "Quit" in on_init
    assert 'RMDir /r "$INSTDIR\\tmp"' in uninstall_section, "OCR's old temporary folder goes on uninstall"
    # tmp and output go only from an installed copy ($R8 = 1): an uninstall.exe copied into another folder leaves that folder's own alone.
    guard = uninstall_section.index("${If} $R8 = 1", uninstall_section.index("!insertmacro REMOVE_PROGRAM"))
    assert guard < uninstall_section.index('RMDir /r "$INSTDIR\\tmp"') < uninstall_section.index('RMDir /r "$INSTDIR\\output"') < \
        uninstall_section.index('RMDir "$INSTDIR"\n'), "the removals of tmp and output sit inside the installed-copy check"
    # The program opens only a complete installation: the marker it looks for is written after the files.
    assert code.index('File /r "${PAYLOAD}\\*"') < code.index('FileOpen $0 "$INSTDIR\\.installation-complete.json" w')
    assert '".installation-complete.json"' in launcher_source()


def test_start_text_says_where_the_program_is_and_how_to_update_and_remove_it():
    for ocr_included in (True, False):
        for signed in (True, False):
            text = package.start_here(ocr_included, signed)
            for word in NOT_SHOWN:
                assert word not in text.lower(), word
            assert text.startswith("PDF Remediator " + package.APP_VERSION + " for Windows\n\n")
            assert "C:\\Users\\(your name)\\AppData\\Local\\PDF Remediator" in text and "no administrator rights are needed" in text
            assert "Settings > Apps > Installed apps > PDF Remediator > Uninstall" in text
            assert '"Also delete my saved reviews and settings"' in text and "Also delete my saved reviews and settings" in installer_code()
            assert "It replaces the program files and keeps your saved reviews." in text and "Nothing is downloaded later" in text
            assert "click\nCheck for updates at the bottom of the window" in text and "it sends\nnothing about you or your documents" in text
            assert "are never sent over the internet" in text
            assert "such as the free Ollama. No AI model comes with PDF Remediator." in text
            assert ("English OCR is included. It stays off until you choose it" in text) is ocr_included
            assert ("OCR (reading scanned pages): not included in this copy." in text) is (not ocr_included)
            assert ("Its program files are digitally signed" in text) is signed
            assert ("Its program files are not digitally signed." in text) is (not signed)
            assert text.endswith(package.FREETYPE_CREDIT) and package.MS_RUNTIME_MINIMUM in text
            assert all(len(line) <= 130 for line in text.splitlines())


def test_app_version_matches_the_project_version():
    import tomllib
    project = tomllib.loads((SOURCE.parents[1] / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert package.APP_VERSION == project["version"]


def test_native_tools_lock_names_each_tool_and_every_file():
    lock, digest = package.load_native_lock()
    assert re.fullmatch(r"[0-9a-f]{64}", digest)
    assert lock["java"]["origin"].startswith("https://github.com/adoptium/temurin25-binaries/releases/download/")
    assert lock["odl"]["version"] == "2.5.13" and lock["verapdf"]["version"] == "1.30.3"
    for name in package.NATIVE_TOOLS:
        assert lock[name]["files"] and all(re.fullmatch(r"[0-9a-f]{64}", value) for value in lock[name]["files"].values())


def test_build_refuses_a_java_or_tool_tree_that_is_not_the_locked_one():
    lock, _ = package.load_native_lock()
    plan = {"native": {name: {"files": dict(lock[name]["files"])} for name in package.NATIVE_TOOLS}}
    package.check_native_inputs(plan, lock)
    for name, changed in (("java", "bin/java.exe"), ("odl", "jar/opendataloader-pdf-cli.jar"), ("verapdf", "verapdf.bat")):
        altered = {key: {"files": dict(value["files"])} for key, value in plan["native"].items()}
        altered[name]["files"][changed] = "0" * 64
        with pytest.raises(package.Refusal, match="The " + name + " files are not the ones"):
            package.check_native_inputs({"native": altered}, lock)
    extra = {key: {"files": dict(value["files"])} for key, value in plan["native"].items()}
    extra["java"]["files"]["bin/added.dll"] = "0" * 64
    with pytest.raises(package.Refusal, match="java files"):
        package.check_native_inputs({"native": extra}, lock)


def test_payload_names_are_ones_the_installer_can_remove_safely(tmp_path):
    (tmp_path / "src/pdf_remediator").mkdir(parents=True)
    (tmp_path / "src/pdf_remediator/__init__.py").write_text("x")
    (tmp_path / "PDF Remediator.exe").write_bytes(b"MZ")
    package.check_payload_names(tmp_path)
    for name in ("output", "Output", "uninstall.exe", ".installation-complete.json"):
        (tmp_path / name).mkdir()
        with pytest.raises(package.Refusal, match="cannot hold"):
            package.check_payload_names(tmp_path)
        (tmp_path / name).rmdir()
    for bad, reason in (("café.txt", "plain ASCII"), ("a..b.txt", "safely"), ("x" * 151, "too long")):
        (tmp_path / bad).write_text("x")
        with pytest.raises(package.Refusal, match=reason):
            package.check_payload_names(tmp_path)
        (tmp_path / bad).unlink()


def test_nsis_values_keep_dollar_signs_and_refuse_quotes():
    assert package.nsis_value(r"C:\Users\a$b\PDF Remediator") == r"C:\Users\a$$b\PDF Remediator"
    for bad in ('a"b', "a`b", "a\nb"):
        with pytest.raises(package.Refusal):
            package.nsis_value(bad)


def test_signed_build_signs_the_uninstaller_with_the_same_script():
    import sys
    signer = object.__new__(package.ArtifactSigner)
    command = signer.uninstaller_command()
    assert command.startswith(f'"{sys.executable}" "') and command.endswith('" --description "PDF Remediator" "%1"')
    assert '"' + str((SOURCE.parent / "sign_windows.py").resolve()) + '"' in command


def launcher_source():
    return (SOURCE.parent / "windows-launcher" / "src" / "main.rs").read_text(encoding="utf-8")


def makensis_path():
    try:
        return package.find_makensis()
    except package.Refusal:
        return None


TEST_PRODUCT = "PDF Remediator Test Build"  # never the real name, so a check cannot touch a real installation, its Apps entry or shortcuts


def registry_value(name, key=None):
    import winreg
    key = key or "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\" + TEST_PRODUCT
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as opened:
            return winreg.QueryValueEx(opened, name)[0]
    except FileNotFoundError:
        return None


def remove_test_registry_keys():
    import winreg
    for key in ("Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\" + TEST_PRODUCT, "Software\\" + TEST_PRODUCT):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
        except FileNotFoundError:
            pass


def build_small_setup(build, extra=None, earlier_manifest=False):
    """A small installer made from the real script under the test product name, and its payload. Its manifest has the real layout
    (written as package-windows.py writes it), listing every payload file; an earlier installer's manifest had no product line."""
    payload = build / "payload"
    files = {"PDF Remediator.exe": b"MZ authored stand-in",
             "local-runtime.toml": b"[runtime]\n", "src/pdf_remediator/__init__.py": b"# authored", "runtime/python/README.txt": b"authored",
             "runtime/python/python.exe": b"MZ authored stand-in for the program's Python",
             "runtime/python/Lib/padding.bin": b"\0" * 400_000,  # most of the size is in subfolders, as in the real payload
             "NOTICES/LICENSE": (SOURCE.parents[1] / "LICENSE").read_bytes()}
    files.update(extra or {})
    for name, data in files.items():
        (payload / name).parent.mkdir(parents=True, exist_ok=True)
        (payload / name).write_bytes(data)
    metadata = {"schema": "windows-internal-package-1", "version": package.APP_VERSION, "files": package.snapshot(payload)}
    if not earlier_manifest:
        metadata["product"] = TEST_PRODUCT
    package.write_new(payload / "package-manifest.json", json.dumps(metadata, indent=2, sort_keys=True) + "\n")
    setup = build / "Test-Setup.exe"
    package.write_installer_script(build, payload, setup, SOURCE.parents[1] / package.ICON_ICO, payload / "NOTICES/LICENSE",
                                   product_name=TEST_PRODUCT)
    package.run_makensis(makensis_path(), build / "installer-bound.nsi")
    return setup, payload


@pytest.fixture
def small_setup(tmp_path):
    remove_test_registry_keys()
    try:
        yield build_small_setup(tmp_path / "build")
    finally:
        remove_test_registry_keys()


@pytest.fixture
def short_root():
    """A short folder for test installations: setup refuses folders longer than 100 characters, and pytest's own are longer."""
    import os
    import shutil
    import tempfile
    root = Path(tempfile.mkdtemp(prefix="pdfr-", dir=os.environ["TEMP"]))
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


def run_setup(setup, folder):
    import os
    import subprocess
    # /S silent, /NS no shortcuts (as in the other suite installers), /D= the folder. NSIS wants /D= last and without quotes even when
    # the folder has spaces, so the command line is given as it is: a quoted /D= would be ignored and the default folder used.
    try:
        return subprocess.run(f'"{setup}" /S /NS /D={folder}', timeout=120, check=False).returncode
    finally:
        assert not (Path(os.environ["LOCALAPPDATA"]) / TEST_PRODUCT).exists(), "the check installed into the default folder"


def uninstall(folder, delete_data=False):
    import subprocess
    # Run in place (_?=): NSIS's usual way, copying the uninstaller to a temporary folder and starting that copy, is what Settings > Apps
    # does, but an antivirus can stop an unsigned test build doing it. In place, it waits and gives its exit code; it cannot delete
    # itself, so the check removes uninstall.exe afterwards.
    switches = "/S /DELETEDATA" if delete_data else "/S"
    assert subprocess.run(f'"{folder / "uninstall.exe"}" {switches} _?={folder}', timeout=120, check=False).returncode == 0
    # The uninstaller has exited, but another program can still hold uninstall.exe open for some seconds, so deleting it fails with
    # "Access is denied" (WinError 5). Measured on the owner's PC (2026-11-24): with all processors busy the first delete failed in
    # 12 of 40 tries, the lock lasting 5 to 13 seconds, and in 9 of the 12 no uninstall.exe process was running; most likely the
    # antivirus checking a new unsigned program. Idle, it failed in 1 of 80. So the delete is retried for up to 60 seconds.
    import time
    deadline = time.monotonic() + 60
    while True:
        try:
            (folder / "uninstall.exe").unlink()
            break
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.5)
    if folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()


def installed_files(folder):
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


@pytest.mark.skipif(makensis_path() is None, reason="needs NSIS (makensis.exe)")
def test_setup_installs_lists_itself_in_apps_updates_and_uninstalls_keeping_saved_reviews(small_setup, tmp_path, short_root):
    setup, payload = small_setup
    folder = short_root / "Programs" / TEST_PRODUCT
    assert run_setup(setup, folder) == 0
    expected = sorted(installed_files(payload) + [".installation-complete.json", "uninstall.exe"])
    assert installed_files(folder) == expected
    assert all((folder / name).read_bytes() == (payload / name).read_bytes() for name in installed_files(payload))
    assert json.loads((folder / ".installation-complete.json").read_text())["status"] == "installed"
    assert registry_value("DisplayName") == TEST_PRODUCT and registry_value("DisplayVersion") == package.APP_VERSION
    assert registry_value("Publisher") == package.PUBLISHER and registry_value("URLInfoAbout") == package.HOMEPAGE
    assert registry_value("UninstallString") == f'"{folder}\\uninstall.exe"'
    assert registry_value("QuietUninstallString") == f'"{folder}\\uninstall.exe" /S'
    assert registry_value("InstallLocation") == f'"{folder}"' and registry_value("DisplayIcon") == f'"{folder}\\PDF Remediator.exe"'
    assert registry_value("NoModify") == 1 and registry_value("NoRepair") == 1
    payload_kb = sum((payload / name).stat().st_size for name in installed_files(payload)) // 1024
    assert payload_kb >= 400 and registry_value("EstimatedSize") >= payload_kb, "the size counts the files in subfolders too"
    assert registry_value("", "Software\\" + TEST_PRODUCT) == str(folder)

    # Updating: saved reviews stay, and the program's files are the new version's.
    saved = folder / "output/review-app/reviews/one.json"
    saved.parent.mkdir(parents=True)
    saved.write_text('{"saved": true}')
    assert run_setup(setup, folder) == 0
    assert saved.read_text() == '{"saved": true}'
    assert installed_files(folder) == sorted(expected + ["output/review-app/reviews/one.json"])

    # Uninstalling without ticking the box: everything of the program goes, with the cache its Python writes and OCR's old temporary
    # folder; the saved reviews and the folder holding them stay.
    (folder / "src/pdf_remediator/__pycache__").mkdir()
    (folder / "src/pdf_remediator/__pycache__/__init__.cpython-314.pyc").write_bytes(b"authored cache stand-in")
    (folder / "tmp/ocr/abc123def456").mkdir(parents=True)
    (folder / "tmp/ocr/abc123def456/page-1.png").write_bytes(b"authored page image stand-in")
    uninstall(folder)
    assert installed_files(folder) == ["output/review-app/reviews/one.json"]
    assert sorted(p.name for p in folder.iterdir()) == ["output"]
    assert registry_value("DisplayName") is None and registry_value("", "Software\\" + TEST_PRODUCT) is None


@pytest.mark.skipif(makensis_path() is None, reason="needs NSIS (makensis.exe)")
def test_update_removes_exactly_the_older_versions_files_and_keeps_the_persons_own(tmp_path, short_root):
    remove_test_registry_keys()
    try:
        old_setup, _ = build_small_setup(tmp_path / "old", extra={"src/pdf_remediator/old_module.py": b"# only in the older version"})
        new_setup, new_payload = build_small_setup(tmp_path / "new")
        folder = short_root / "Programs" / TEST_PRODUCT
        assert run_setup(old_setup, folder) == 0
        own = folder / "src/notes-the-person-wrote.txt"
        own.write_text("mine")
        assert run_setup(new_setup, folder) == 0
        assert not (folder / "src/pdf_remediator/old_module.py").exists(), "the older version's own uninstaller removed its files"
        assert own.read_text() == "mine", "a file the person put in a program folder is not the program's to delete"
        assert sorted(set(installed_files(folder)) - {own.relative_to(folder).as_posix()}) == sorted(
            installed_files(new_payload) + [".installation-complete.json", "uninstall.exe"])
        assert registry_value("DisplayName") == TEST_PRODUCT, "the Apps entry is there again after the update"
        uninstall(folder)
        assert installed_files(folder) == ["src/notes-the-person-wrote.txt"], "the person's file and its folder stay"
    finally:
        remove_test_registry_keys()


@pytest.mark.skipif(makensis_path() is None, reason="needs NSIS (makensis.exe)")
def test_uninstall_with_delete_data_leaves_nothing(small_setup, tmp_path, short_root):
    setup, _ = small_setup
    folder = short_root / "Programs" / TEST_PRODUCT
    assert run_setup(setup, folder) == 0
    (folder / "output/review-app/tmp/ocr/abc123def456").mkdir(parents=True)
    (folder / "output/review-app/tmp/ocr/abc123def456/page-1.png").write_bytes(b"authored page image stand-in")
    (folder / "output/review-app/reviews").mkdir(parents=True)
    (folder / "output/review-app/reviews/one.json").write_text("{}")
    (folder / "tmp/ocr/0123456789ab").mkdir(parents=True)
    (folder / "src/pdf_remediator/__pycache__").mkdir()
    (folder / "src/pdf_remediator/__pycache__/__init__.cpython-314.pyc").write_bytes(b"authored cache stand-in")
    uninstall(folder, delete_data=True)
    assert not folder.exists(), "with the box ticked (or /DELETEDATA) nothing of the program or the person's work is left"


@pytest.mark.skipif(makensis_path() is None, reason="needs NSIS (makensis.exe)")
def test_an_uninstaller_copied_into_an_unrelated_folder_removes_neither_its_tmp_nor_its_output(small_setup, short_root):
    """An uninstall.exe run in a folder that is not an installed copy (it has no manifest naming the program) must not remove that
    folder's own tmp or output, with or without /DELETEDATA. A normal uninstall of an installed copy removes them (tests above)."""
    import shutil
    import subprocess
    setup, _ = small_setup
    installed = short_root / "Programs" / TEST_PRODUCT
    assert run_setup(setup, installed) == 0
    other = short_root / "Someone Else's Program"
    files = {"tmp/scratch.txt": "theirs", "tmp/ocr/abc/page-1.png": "theirs", "output/results/one.json": "{}", "output/keep.txt": "theirs",
             "notes.txt": "theirs"}
    for name, data in files.items():
        (other / name).parent.mkdir(parents=True, exist_ok=True)
        (other / name).write_text(data)
    shutil.copyfile(installed / "uninstall.exe", other / "uninstall.exe")

    def theirs():
        return {name: (other / name).read_bytes() for name in installed_files(other) if name != "uninstall.exe"}

    before = theirs()
    assert sorted(before) == sorted(files)
    for switches in ("/S", "/S /DELETEDATA"):
        # In place (_?=), as uninstall() does: it waits and gives its exit code.
        assert subprocess.run(f'"{other / "uninstall.exe"}" {switches} _?={other}', timeout=120, check=False).returncode == 0
        assert theirs() == before, switches + ": nothing of that folder's own was removed"
        assert (other / "tmp").is_dir() and (other / "output").is_dir()


@pytest.mark.skipif(makensis_path() is None, reason="needs NSIS (makensis.exe)")
@pytest.mark.parametrize("contents", ["dummy manifest and src", "all three files but an unnamed manifest", "someone else's files"])
def test_silent_setup_refuses_a_folder_that_is_not_an_installed_copy(small_setup, tmp_path, contents, short_root):
    setup, _ = small_setup
    folder = short_root / "Someone Else's Program"
    files = {"dummy manifest and src": {"package-manifest.json": "{}", "src/theirs.py": "# not ours"},
             "all three files but an unnamed manifest": {"package-manifest.json": '{\n  "files": {\n    "src/theirs.py": "' + "0" * 64 + '"\n  }\n}\n',
                                                         "PDF Remediator.exe": "theirs", ".installation-complete.json": "{}",
                                                         "src/theirs.py": "# not ours"},
             "someone else's files": {"runtime/theirs.dll": "x", "NOTICES/theirs.txt": "x"}}[contents]
    for name, data in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(data)
    before = {name: (folder / name).read_bytes() for name in installed_files(folder)}
    assert run_setup(setup, folder) == 2, "silent setup gives up (exit code 2) on a folder that already has other files"
    assert {name: (folder / name).read_bytes() for name in installed_files(folder)} == before, "nothing in it was changed"
    assert registry_value("DisplayName") is None


@pytest.mark.skipif(makensis_path() is None, reason="needs NSIS (makensis.exe)")
def test_silent_setup_refuses_a_folder_longer_than_100_characters(small_setup, short_root):
    setup, _ = small_setup
    folder = short_root / ("Programs-" + "x" * 100)
    assert len(str(folder)) > 100
    assert run_setup(setup, folder) == 2 and not folder.exists()


@pytest.mark.skipif(makensis_path() is None, reason="needs NSIS (makensis.exe)")
def test_setup_updates_a_copy_made_by_an_earlier_installer(tmp_path, short_root):
    """Copies installed by the earlier versions of this installer have no product line in their manifest; the schema line names them."""
    remove_test_registry_keys()
    try:
        old_setup, _ = build_small_setup(tmp_path / "old", earlier_manifest=True)
        new_setup, new_payload = build_small_setup(tmp_path / "new")
        folder = short_root / "Programs" / TEST_PRODUCT
        assert run_setup(old_setup, folder) == 0
        assert run_setup(new_setup, folder) == 0
        assert (folder / "package-manifest.json").read_bytes() == (new_payload / "package-manifest.json").read_bytes()
        uninstall(folder)
        assert not folder.exists()
    finally:
        remove_test_registry_keys()


@pytest.mark.skipif(makensis_path() is None, reason="needs NSIS (makensis.exe)")
def test_setup_stops_while_the_program_is_open_and_changes_nothing(small_setup, tmp_path, short_root):
    import os
    import shutil
    import subprocess
    setup, payload = small_setup
    folder = short_root / "Programs" / TEST_PRODUCT
    assert run_setup(setup, folder) == 0
    # A stand-in for the program's own Python, kept running (Windows' ping waiting 30 times).
    stand_in = folder / "runtime/python/python.exe"
    shutil.copyfile(Path(os.environ["WINDIR"]) / "System32/PING.EXE", stand_in)
    running = subprocess.Popen([str(stand_in), "-n", "30", "127.0.0.1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        before = {name: (folder / name).read_bytes() for name in installed_files(folder)}
        assert run_setup(setup, folder) == 2, "silent setup gives up (exit code 2) instead of replacing files in use"
        assert {name: (folder / name).read_bytes() for name in installed_files(folder)} == before
    finally:
        running.kill()
        running.wait(timeout=30)
    assert run_setup(setup, folder) == 0, "once it is closed, the update goes ahead"
    assert stand_in.read_bytes() == (payload / "runtime/python/python.exe").read_bytes(), "the program's own file is back"
    uninstall(folder)
    assert not folder.exists(), "with no saved reviews, nothing is left"


@pytest.mark.skipif(makensis_path() is None, reason="needs NSIS (makensis.exe)")
def test_uninstaller_deletes_only_shortcuts_that_start_its_own_copy(tmp_path):
    """The uninstaller's shortcut step (DELETE_OUR_SHORTCUT in windows-installer.nsi), built into a tiny program that makes its own
    shortcuts in a temporary folder: one to this copy's program, one to another copy (an older installation in another folder)."""
    import subprocess
    template = (SOURCE.parent / "windows-installer.nsi").read_text(encoding="utf-8")
    begin = template.index("!define /ifndef STGM_READ 0")
    macro = template[begin:template.index("!macroend", begin) + len("!macroend")]
    (tmp_path / "probe.nsi").write_text(
        'Unicode true\nRequestExecutionLevel user\nSilentInstall silent\nOutFile "probe.exe"\n'
        '!include LogicLib.nsh\n!include "Win\\COM.nsh"\n!define MAINBINARY "PDF Remediator.exe"\n' + macro + '\n'
        'Section\n  StrCpy $INSTDIR "$EXEDIR\\This Copy"\n  CreateDirectory "$INSTDIR"\n'
        '  CreateShortcut "$EXEDIR\\ours.lnk" "$INSTDIR\\${MAINBINARY}"\n'
        '  CreateShortcut "$EXEDIR\\other.lnk" "$EXEDIR\\Other Copy\\${MAINBINARY}"\n'
        '  !insertmacro DELETE_OUR_SHORTCUT "$EXEDIR\\ours.lnk"\n  !insertmacro DELETE_OUR_SHORTCUT "$EXEDIR\\other.lnk"\n'
        '  !insertmacro DELETE_OUR_SHORTCUT "$EXEDIR\\missing.lnk"\nSectionEnd\n', encoding="utf-8")
    package.run_makensis(makensis_path(), tmp_path / "probe.nsi")
    assert subprocess.run([str(tmp_path / "probe.exe")], timeout=60, check=False).returncode == 0
    assert not (tmp_path / "ours.lnk").exists(), "the shortcut to this copy is removed"
    assert (tmp_path / "other.lnk").is_file(), "a shortcut to another copy stays"


@pytest.mark.skipif(makensis_path() is None, reason="needs NSIS (makensis.exe)")
def test_setup_runtime_check_reads_the_64_bit_system_folder(tmp_path):
    """The check setup runs (windows-vc-runtime.nsh), built into a tiny program that writes down what it found."""
    import os
    import subprocess
    check = (SOURCE.parent / "windows-vc-runtime.nsh").read_text(encoding="utf-8")

    def found(minimum):
        folder = tmp_path / minimum.replace(".", "-")
        folder.mkdir()
        (folder / "windows-vc-runtime.nsh").write_text(check, encoding="utf-8")
        (folder / "probe.nsi").write_text(
            'Unicode true\nRequestExecutionLevel user\nSilentInstall silent\nOutFile "probe.exe"\n'
            '!include LogicLib.nsh\n!include WordFunc.nsh\n!include x64.nsh\n'
            f'!define MINVC "{minimum}"\n!include "windows-vc-runtime.nsh"\n'
            'Section\n  Call CheckVcRuntime\n  FileOpen $0 "$EXEDIR\\found.txt" w\n  FileWrite $0 "[$R9]"\n  FileClose $0\nSectionEnd\n',
            encoding="utf-8")
        package.run_makensis(makensis_path(), folder / "probe.nsi")
        assert subprocess.run([str(folder / "probe.exe")], timeout=60, check=False).returncode == 0
        return (folder / "found.txt").read_text(encoding="utf-8")

    system = Path(os.environ["WINDIR"]) / "System32"
    if not all((system / name).is_file() for name in package.MS_RUNTIME_SYSTEM_FILES):
        assert "is missing." in found("1.0.0.0")
        return
    assert found("1.0.0.0") == "[]"
    version = subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                              "$v=[Diagnostics.FileVersionInfo]::GetVersionInfo('%s'); '{0}.{1}.{2}.{3}' -f "
                              "$v.FileMajorPart,$v.FileMinorPart,$v.FileBuildPart,$v.FilePrivatePart" % (system / "vcruntime140.dll")],
                             capture_output=True, text=True, timeout=60).stdout.strip()
    assert found("99.0.0.0") == f"[vcruntime140.dll is version {version}, which is older than 99.0.0.0.]"


def test_program_window_passes_the_arguments_that_launch_portable_understands():
    launcher = launcher_source()
    run = launcher[launcher.index("fn run() -> i32"):]
    assert '"--no-open"' in run and '"--stop"' in run
    assert '"--no-open"' in package.LAUNCH_PORTABLE and '"--stop"' in package.LAUNCH_PORTABLE
    assert run.index("vc_runtime_problem()") < run.index("wry::webview_version()") < run.index('run_python(&root, &python, "--no-open"')
    # One program per installation owns the window; a second start only brings that window forward.
    assert run.index("CreateMutexW(") < run.index("ERROR_ALREADY_EXISTS") < run.index('run_python(&root, &python, "--no-open"')
    assert run.index('run_python(&root, &python, "--no-open"') < run.index("WebViewBuilder::") < run.rindex('run_python(&root, &python, "--stop"')
    # The window and the service end together, whichever ends first.
    assert "OpenProcess(PROCESS_SYNCHRONIZE" in run and "WaitForSingleObject(" in run and "Note::ServiceEnded" in run
    # The page is shown inside the program; nothing starts a browser for it.
    for word in ("msedge", "chrome.exe", "--app=", "--user-data-dir", "webbrowser"):
        assert word not in launcher, word
    assert "with_navigation_handler" in run and "with_new_window_req_handler" in run and "with_download_started_handler" in run
    # Only the program's own pages and the blob: files they make are shown; any other kind of address is refused, not let through.
    assert "fn is_own_address" in launcher and 'format!("blob:{origin}/")' in launcher
    assert '!address.starts_with("http")' not in launcher and 'address.starts_with("blob:")' not in launcher


def launcher_build_folder():
    import tempfile
    return Path(tempfile.gettempdir()) / "pdfr-launcher-check-build"


def cargo_path():
    try:
        return package.find_cargo()
    except package.Refusal:
        return None


@pytest.mark.skipif(cargo_path() is None, reason="needs Rust's cargo")
def test_program_window_builds_and_needs_only_windows_own_libraries(tmp_path):
    import struct
    payload = tmp_path / "payload"
    (payload / "NOTICES").mkdir(parents=True)
    build = launcher_build_folder()
    build.mkdir(exist_ok=True)
    package.build_launcher(cargo_path(), build, SOURCE.parents[1] / package.ICON_ICO, payload)
    data = (payload / "PDF Remediator.exe").read_bytes()
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    assert data[pe:pe + 4] == b"PE\0\0" and struct.unpack_from("<H", data, pe + 24)[0] == 0x20B, "a 64-bit Windows program"
    assert struct.unpack_from("<H", data, pe + 24 + 68)[0] == 2, "a windowed program, so no console window opens with it"
    sections = [struct.unpack_from("<8sIIII", data, pe + 24 + struct.unpack_from("<H", data, pe + 20)[0] + i * 40)
                for i in range(struct.unpack_from("<H", data, pe + 6)[0])]
    def at(rva):
        for _, size, address, raw_size, raw in sections:
            if address <= rva < address + max(size, raw_size):
                return rva - address + raw
        raise ValueError(rva)
    imports, entry = [], at(struct.unpack_from("<I", data, pe + 24 + 112 + 8)[0])
    while any(struct.unpack_from("<5I", data, entry)):
        start = at(struct.unpack_from("<5I", data, entry)[3])
        imports.append(data[start:data.index(b"\0", start)].decode().lower())
        entry += 20
    # It can tell the person about a missing Visual C++ Redistributable only if it does not need one itself.
    # (api-ms-win-core-* names are parts of Windows itself; api-ms-win-crt-* would mean the separately installed C runtime.)
    assert not [name for name in imports if name.startswith(("vcruntime", "msvcp", "ucrtbase", "api-ms-win-crt-"))], imports
    assert "webview2loader.dll" not in imports, "the WebView2 loader is built in, so no extra file has to travel with the program"
    assert b"P\0D\0F\0 \0R\0e\0m\0e\0d\0i\0a\0t\0o\0r\0" in data, "its version details name the program"
    # The build computer's account folder (and so its user name) is not in the program: Rust's source paths are remapped.
    import os
    home = str(Path(os.environ["USERPROFILE"]))
    for form in {home, home.replace("\\", "/")}:
        for encoding in ("utf-8", "utf-16-le"):
            assert form.lower().encode(encoding) not in data.lower(), (form, encoding)
    assert b"registry\\src\\index.crates.io" in data, "the remapped source paths are still there, just without the account folder"
    notices =(payload / "NOTICES" / package.LAUNCHER_NOTICES).read_text(encoding="utf-8")
    for name in ("tao", "wry", "windows", "webview2-com-sys"):
        assert re.search(r"^" + re.escape(name) + r" +\d", notices, re.MULTILINE), name
    assert "embed-resource" not in notices, "a build-time helper is not part of the program"


@pytest.mark.parametrize("arguments,name,opens", [([], "launch", True), (["--no-open"], "launch", False), (["--stop"], "stop", None)])
def test_launch_portable_runs_the_launcher_functions_with_the_arguments_the_program_passes(tmp_path, monkeypatch, arguments, name, opens):
    import runpy
    import sys
    from pdf_remediator import launcher
    calls = []
    monkeypatch.setattr(launcher, "launch", lambda **kwargs: calls.append(("launch", kwargs)))
    monkeypatch.setattr(launcher, "stop", lambda **kwargs: calls.append(("stop", kwargs)))
    script = tmp_path / "launch_portable.py"
    script.write_text(package.LAUNCH_PORTABLE)
    monkeypatch.setattr(sys, "argv", [str(script), *arguments])
    runpy.run_path(str(script), run_name="__main__")
    (kind, kwargs), = calls
    root = tmp_path.resolve()
    assert kind == name and kwargs["data_dir"] == root / "output/review-app"
    if name == "launch":
        assert kwargs["open_browser"] is opens and kwargs["config_path"] == root / "local-runtime.toml"


# Signing. A program's makers' signature that Windows no longer reports as Valid (an expired maker certificate shows as UnknownError)
# is kept only for the files named in package.MAKERS_SIGNATURES_KEPT. Replacing it made the Tesseract program return no output on
# 1 to 3 percent of launches in alpha 8 and alpha 9, which broke scanned-page OCR. Every other program must end up validly signed.

class FakeSigning:
    """Stands in for scripts/sign_windows.py: a table of file name -> signature info; sign_one makes the file ours and valid."""

    class SignError(Exception):
        pass

    def __init__(self, table, publisher="Jason Wrench"):
        import importlib.util as util
        spec_ = util.spec_from_file_location("sign_windows_real", SOURCE.parent / "sign_windows.py")
        self.real = util.module_from_spec(spec_)
        spec_.loader.exec_module(self.real)
        self.table, self.publisher, self.signed_files, self.METADATA = dict(table), publisher, [], None

    def signatures(self, paths):
        return [{"path": str(p), **self.table.get(Path(p).name, {"status": "NotSigned", "signer": None, "timestamped": False})} for p in paths]

    def problem(self, info, publisher=None):
        return self.real.problem(info, publisher)

    def find_signtool(self):
        return "signtool"

    def find_dlib(self):
        return "dlib"

    def write_metadata(self):
        return "metadata"

    def sign_one(self, path, signtool, dlib, metadata, description=None, publisher=None):
        self.signed_files.append(Path(path).name)
        self.table[Path(path).name] = {"status": "Valid", "signer": self.publisher, "timestamped": True}
        return "signed and timestamped"


TESSERACT = "runtime/tesseract/tesseract.exe"
LIBTESSERACT = "runtime/tesseract/libtesseract-5.dll"
STAND_IN = b"MZ"  # what payload_with writes
MAKER = {"status": "UnknownError", "signer": "Universität Mannheim", "timestamped": True}
FINE = {"status": "Valid", "signer": "Python Software Foundation", "timestamped": True}
# The list as the tests use it: the real two paths and signer, with the hash of the stand-in files.
KEPT_FOR_TESTS = tuple({"path": path, "sha256": hashlib.sha256(STAND_IN).hexdigest(), "signer": MAKER["signer"]} for path in (TESSERACT, LIBTESSERACT))


def fake_signer(table, publisher="Jason Wrench", leave_unsigned=(), kept=KEPT_FOR_TESTS):
    fake = FakeSigning(table, publisher)
    if leave_unsigned:
        original = fake.sign_one

        def sign_one(path, *args, **kwargs):
            if Path(path).name in leave_unsigned:
                fake.signed_files.append(Path(path).name)
                return "tried"
            return original(path, *args, **kwargs)
        fake.sign_one = sign_one
    signer = object.__new__(package.ArtifactSigner)
    signer.sw, signer.publisher, signer.signed, signer.makers_kept, signer.foreign_replaced = fake, publisher, 0, [], []
    signer.KEPT = kept
    return signer, fake


def payload_with(tmp_path, names):
    payload = tmp_path / "payload"
    for name in names:
        target = payload / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(STAND_IN)
    return payload


def test_the_real_list_names_the_locked_tesseract_files_and_their_makers():
    files = package.load_ocr_lock()[0]["native"]["files"]
    assert [entry["path"] for entry in package.MAKERS_SIGNATURES_KEPT] == [TESSERACT, LIBTESSERACT]
    for entry in package.MAKERS_SIGNATURES_KEPT:
        assert files[entry["path"].rsplit("/", 1)[1]] == entry["sha256"], "the list and scripts/windows-ocr-runtime-lock.json name the same file"
        assert entry["signer"] == "Universität Mannheim"
    assert package.ArtifactSigner.KEPT is package.MAKERS_SIGNATURES_KEPT


def test_a_listed_makers_signature_that_no_longer_validates_is_kept_not_replaced(tmp_path):
    payload = payload_with(tmp_path, [TESSERACT, LIBTESSERACT, "runtime/tesseract/libleptonica.dll", "runtime/python/python.exe", "notes.txt"])
    signer, fake = fake_signer({"tesseract.exe": MAKER, "libtesseract-5.dll": MAKER, "python.exe": FINE})
    signer.sign_programs(payload, tmp_path)
    assert fake.signed_files == ["libleptonica.dll"]  # only the unsigned program; neither listed file, no non-program file
    assert signer.signed == 1
    assert signer.makers_kept == [LIBTESSERACT, TESSERACT] and signer.foreign_replaced == []
    assert fake.table["tesseract.exe"] == MAKER and fake.table["python.exe"] == FINE


def test_valid_signatures_of_other_makers_are_not_listed_as_kept_and_are_not_touched(tmp_path):
    payload = payload_with(tmp_path, ["a.exe", "b.dll"])
    signer, fake = fake_signer({"a.exe": FINE})
    signer.sign_programs(payload, tmp_path)
    assert fake.signed_files == ["b.dll"] and signer.makers_kept == [] and signer.foreign_replaced == []


def test_a_listed_file_with_a_valid_makers_signature_is_left_alone_and_not_reported_as_kept(tmp_path):
    payload = payload_with(tmp_path, [TESSERACT])
    signer, fake = fake_signer({"tesseract.exe": {**MAKER, "status": "Valid"}})
    signer.sign_programs(payload, tmp_path)
    assert fake.signed_files == [] and signer.makers_kept == []


@pytest.mark.parametrize("status", ["HashMismatch", "NotSigned"])
def test_an_unlisted_file_changed_after_its_makers_signed_it_or_never_signed_is_signed_by_us(tmp_path, status):
    payload = payload_with(tmp_path, ["changed.exe"])
    signer, fake = fake_signer({"changed.exe": {"status": status, "signer": "Somebody" if status == "HashMismatch" else None, "timestamped": False}})
    signer.sign_programs(payload, tmp_path)
    assert fake.signed_files == ["changed.exe"] and signer.makers_kept == []
    assert signer.foreign_replaced == ([{"path": "changed.exe", "status": "HashMismatch", "signer": "Somebody"}] if status == "HashMismatch" else [])


def test_a_signature_of_ours_that_does_not_validate_is_replaced_and_is_not_called_foreign(tmp_path):
    payload = payload_with(tmp_path, ["ours.exe"])
    signer, fake = fake_signer({"ours.exe": {"status": "UnknownError", "signer": "Jason Wrench", "timestamped": False}})
    signer.sign_programs(payload, tmp_path)
    assert fake.signed_files == ["ours.exe"] and signer.makers_kept == [] and signer.foreign_replaced == []


@pytest.mark.parametrize("publisher", ["Jason Wrench", None])
def test_an_unlisted_file_with_someone_elses_signature_that_does_not_validate_is_signed_by_us_and_reported(tmp_path, publisher):
    payload = payload_with(tmp_path, ["runtime/other/maker.exe"])
    signer, fake = fake_signer({"maker.exe": MAKER}, publisher=publisher)
    fake.publisher = "Jason Wrench"  # what a real signature would show after signing
    signer.sign_programs(payload, tmp_path)
    assert fake.signed_files == ["maker.exe"] and signer.makers_kept == []
    assert signer.foreign_replaced == [{"path": "runtime/other/maker.exe", "status": "UnknownError", "signer": "Universität Mannheim"}]


def test_the_list_is_by_path_not_by_name(tmp_path):
    payload = payload_with(tmp_path, ["elsewhere/tesseract.exe"])
    signer, fake = fake_signer({"tesseract.exe": MAKER})
    signer.sign_programs(payload, tmp_path)
    assert fake.signed_files == ["tesseract.exe"] and signer.makers_kept == []


def test_an_unlisted_file_whose_signature_stays_invalid_stops_the_build_and_the_listed_files_stay_as_they_are(tmp_path):
    payload = payload_with(tmp_path, [TESSERACT, "runtime/odd.exe"])
    odd = {"status": "NotTrusted", "signer": "Somebody Else", "timestamped": True}
    signer, fake = fake_signer({"tesseract.exe": MAKER, "odd.exe": odd}, leave_unsigned={"odd.exe"})
    with pytest.raises(package.Refusal, match="still not signed and timestamped: odd.exe"):
        signer.sign_programs(payload, tmp_path)
    assert fake.signed_files == ["odd.exe"], "the listed file was not signed"
    assert fake.table["tesseract.exe"] == MAKER and fake.table["odd.exe"] == odd


def test_the_check_after_signing_still_refuses_a_program_that_stays_unsigned(tmp_path):
    payload = payload_with(tmp_path, ["stuck.exe", TESSERACT])
    signer, fake = fake_signer({"tesseract.exe": MAKER}, leave_unsigned={"stuck.exe"})
    with pytest.raises(package.Refusal, match="still not signed and timestamped: stuck.exe"):
        signer.sign_programs(payload, tmp_path)


def test_a_listed_file_that_is_not_the_locked_file_stops_the_build_before_anything_is_signed(tmp_path):
    payload = payload_with(tmp_path, [TESSERACT, "runtime/other.dll"])
    (payload / TESSERACT).write_bytes(b"MZ another build of the program")
    signer, fake = fake_signer({"tesseract.exe": MAKER})
    with pytest.raises(package.Refusal, match="is not the file whose makers' signature the build keeps"):
        signer.sign_programs(payload, tmp_path)
    assert fake.signed_files == []


@pytest.mark.parametrize("info", [{"status": "NotSigned", "signer": None, "timestamped": False},
                                  {"status": "UnknownError", "signer": "Somebody Else", "timestamped": True},
                                  {"status": "HashMismatch", "signer": "Universität Mannheim", "timestamped": True}])
def test_a_listed_file_without_the_makers_signature_stops_the_build_before_anything_is_signed(tmp_path, info):
    payload = payload_with(tmp_path, [TESSERACT, "runtime/other.dll"])
    signer, fake = fake_signer({"tesseract.exe": info})
    with pytest.raises(package.Refusal, match="does not carry the signature of"):
        signer.sign_programs(payload, tmp_path)
    assert fake.signed_files == []


# --- building only from a committed tree, and recording which commit -------------------------------------------

OWNER = {"GIT_AUTHOR_NAME": "jasonswrench-beep", "GIT_AUTHOR_EMAIL": "324576087+jasonswrench-beep@users.noreply.github.com",
         "GIT_COMMITTER_NAME": "jasonswrench-beep", "GIT_COMMITTER_EMAIL": "324576087+jasonswrench-beep@users.noreply.github.com"}
PLAN_FILES = sorted({*package.ICON_ASSETS, *package.EDITOR_FONT_ASSETS, "src/pdf_remediator/a.py"})


def git(repo, *args):
    import subprocess
    done = subprocess.run(["git", "-c", "commit.gpgsign=false", "-C", str(repo), *args], capture_output=True, text=True, env={**os.environ, **OWNER})
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.fixture
def clean_repo(tmp_path, monkeypatch):
    """A throwaway repository standing in for this one: every program file of the plan tracked, one ignored file, nothing modified."""
    repo = tmp_path / "repo"
    for name in PLAN_FILES:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("x\n")
    (repo / ".gitignore").write_text("ignored.txt\n")
    git(repo, "init", "-q")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "first")
    monkeypatch.setattr(package, "REPO_ROOT", repo.resolve())
    return repo


def source_of(repo):
    files = {name: "0" * 64 for name in PLAN_FILES}
    files.update(package.EDITOR_FONT_ASSETS)  # validate_source wants these exact hashes; the commit check does not read hashes
    return {"root": str(repo), "origin": "test", "files": files}


def plan_of(repo):
    return {"schema": "windows-internal-inputs-1", "release_status": "internal-unqualified", "ai_enabled": False,
            "redistribution_cleared": False, "source": source_of(repo)}


def test_the_commit_of_a_clean_tree_is_named(clean_repo):
    commit, tag = package.committed_source(source_of(clean_repo), signing=False)
    assert commit == git(clean_repo, "rev-parse", "HEAD") and re.fullmatch(r"[0-9a-f]{40}", commit) and tag is None


def test_a_modified_program_file_refuses_the_build(clean_repo):
    (clean_repo / "src/pdf_remediator/a.py").write_text("changed\n")
    with pytest.raises(package.Refusal, match="uncommitted changes"):
        package.committed_source(source_of(clean_repo), signing=False)


def test_a_new_file_that_git_does_not_ignore_refuses_the_build_and_an_ignored_one_does_not(clean_repo):
    (clean_repo / "ignored.txt").write_text("x")
    assert package.committed_source(source_of(clean_repo), signing=False)[0]
    (clean_repo / "new.txt").write_text("x")
    with pytest.raises(package.Refusal, match="uncommitted changes"):
        package.committed_source(source_of(clean_repo), signing=False)


def test_a_program_file_that_git_does_not_track_refuses_the_build(clean_repo):
    source = source_of(clean_repo)
    source["files"]["src/pdf_remediator/not_in_the_commit.py"] = "0" * 64
    with pytest.raises(package.Refusal, match="not in the commit.*not_in_the_commit.py"):
        package.committed_source(source, signing=False)


def test_program_files_from_another_folder_refuse_the_build(clean_repo, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(package.Refusal, match="repository this script is in"):
        package.committed_source({"root": str(other), "files": {}}, signing=False)


def test_a_signed_build_needs_the_release_tag_on_the_commit(clean_repo):
    with pytest.raises(package.Refusal) as refused:
        package.committed_source(source_of(clean_repo), signing=True)
    assert f"tagged v{package.RELEASE}" in str(refused.value) and "no tag" in str(refused.value)
    git(clean_repo, "tag", "v9.9.9-other")
    with pytest.raises(package.Refusal, match="carries v9.9.9-other"):
        package.committed_source(source_of(clean_repo), signing=True)
    git(clean_repo, "tag", "-a", "v" + package.RELEASE, "-m", "release")
    commit, tag = package.committed_source(source_of(clean_repo), signing=True)
    assert tag == "v" + package.RELEASE and commit == git(clean_repo, "rev-parse", "HEAD")


@pytest.mark.skipif(os.name != "nt", reason="the builder runs on a Windows build computer")
def test_building_with_one_modified_file_refuses_before_any_work(clean_repo, tmp_path, monkeypatch):
    (clean_repo / "src/pdf_remediator/a.py").write_text("changed\n")
    monkeypatch.setattr(package, "prepare_runtime_inputs", lambda plan: pytest.fail("work began on a modified tree"))
    output = tmp_path / "new-build"
    with pytest.raises(package.Refusal, match="uncommitted changes"):
        package.build(plan_of(clean_repo), output, Path("never-executed"))
    assert not output.exists()


@pytest.mark.skipif(os.name != "nt", reason="the builder runs on a Windows build computer")
def test_building_from_a_clean_tree_goes_ahead_after_the_commit_is_checked(clean_repo, tmp_path, monkeypatch):
    class Began(Exception):
        pass

    def begin(plan):
        raise Began

    monkeypatch.setattr(package, "prepare_runtime_inputs", begin)
    with pytest.raises(Began):
        package.build(plan_of(clean_repo), tmp_path / "new-build", Path("never-executed"))


def test_the_plan_file_is_copied_exactly_into_the_build_folder(tmp_path):
    raw = b'{"schema": "windows-internal-inputs-1"}\r\n'
    assert package.keep_plan_copy(tmp_path, raw) == hashlib.sha256(raw).hexdigest()
    assert (tmp_path / "build-plan.json").read_bytes() == raw
    with pytest.raises(FileExistsError):
        package.keep_plan_copy(tmp_path, raw)
    assert package.keep_plan_copy(tmp_path / "nothing-there", None) is None and not (tmp_path / "nothing-there").exists()


def test_the_build_checks_the_commit_first_and_records_it_with_the_plan_and_the_signing_results():
    source = SOURCE.read_text(encoding="utf-8")
    body = source[source.index("def build("):source.index("def main(")]
    assert body.index("committed_source(source, sign)") < body.index("prepare_runtime_inputs(plan)") < body.index("output.mkdir(")
    assert body.index("keep_plan_copy(output, plan_raw)") < body.index('payload = output / "payload"')
    assert body.count('"source_commit": commit') == 2, "the manifest and the build summary both name the commit"
    for text in ('"source_tag": tag', '"build_plan_file_sha256": plan_file_sha',
                 '"makers_signatures_kept_not_validating_now": signer.makers_kept if signer else []',
                 '"foreign_signatures_replaced": signer.foreign_replaced if signer else []', "signer.sign_programs(payload, output)"):
        assert text in body, text
    assert "plan_raw=raw" in source[source.index("def main("):]
