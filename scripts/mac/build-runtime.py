#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Builds the Mac runtime of PDF Remediator from the inputs pinned in scripts/mac/mac-runtime-lock.json. Runs on an Apple-silicon Mac
(the GitHub Mac in .github/workflows/mac.yml), with Xcode's command line tools and CMake.

  python3 scripts/mac/build-runtime.py OUTPUT-FOLDER [--downloads FOLDER]

OUTPUT-FOLDER must not exist yet. It receives:
  python/     python-build-standalone's CPython 3.14 with the locked wheels (one Python for the program and for OCR)
  java/       a Java runtime made with jlink from the locked Temurin JDK and its jmods
  verapdf/    veraPDF's command line, installed by its own installer, unattended
  odl/        OpenDataLoader PDF's command line
  tesseract/  tesseract, built here from source and linked statically, with its data files and the English models
  runtime-inputs.json  what went in (every input's SHA-256) and what came out (every file's SHA-256)

Every download is checked against the lock's SHA-256 before it is used; a mismatch stops the build. Nothing here signs anything:
scripts/mac/make_app.sh signs every program file afterwards.
"""
import argparse
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LOCK = json.loads((ROOT / "scripts/mac/mac-runtime-lock.json").read_text(encoding="utf-8"))
MINIMUM_MACOS = (ROOT / "scripts/mac/minimum-macos.txt").read_text().strip()
PYTHON_VERSION = LOCK["python"]["version"].rsplit(".", 1)[0]  # 3.14


class Stop(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Stop(message)


def sha(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def run(command, **options):
    print("+ " + " ".join(str(part) for part in command), flush=True)
    subprocess.run([str(part) for part in command], check=True, **options)


def fetch(item, downloads):
    """The locked file, downloaded over HTTPS into downloads (or reused from there), with the locked SHA-256."""
    target = downloads / item["filename"]
    if target.is_file() and sha(target) == item["sha256"]:
        return target
    require(item["origin"].startswith("https://"), "Not an HTTPS address: " + item["origin"])
    partial = target.with_name(target.name + ".part")
    print("Downloading " + item["origin"], flush=True)
    request = urllib.request.Request(item["origin"], headers={"User-Agent": "pdf-remediator-mac-build"})
    with urllib.request.urlopen(request, timeout=300) as response, open(partial, "wb") as output:
        shutil.copyfileobj(response, output)
    found = sha(partial)
    if found != item["sha256"]:
        partial.unlink()
        raise Stop(f"{item['filename']} has SHA-256 {found}, but the lock says {item['sha256']}. Not used.")
    partial.rename(target)
    return target


def safe_extract_tar(archive, destination):
    with tarfile.open(archive) as tar:
        tar.extractall(destination, filter="data")


def safe_extract_zip(archive, destination):
    with zipfile.ZipFile(archive) as package:
        for member in package.infolist():
            path = Path(destination, member.filename).resolve()
            require(path == Path(destination).resolve() or Path(destination).resolve() in path.parents, "Unsafe path in " + str(archive))
        package.extractall(destination)


def remove(path):
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


# ---------------------------------------------------------------------------------------------------------------- Python
def build_python(out, downloads):
    lock = LOCK["python"]
    archive = fetch(lock, downloads)
    with tempfile.TemporaryDirectory() as scratch:
        safe_extract_tar(archive, scratch)
        shutil.move(str(Path(scratch) / "python"), out / "python")
    python_root = out / "python"
    for relative in lock["removed"]:
        path = python_root / relative
        require(path.exists() or path.is_symlink(), "The Python archive has no " + relative + "; check the lock's removed list.")
        remove(path)
    python = python_root / "bin" / "python3"
    wheels = [fetch(row, downloads) for row in LOCK["wheels"]]
    environment = {**os.environ, "PIP_CONFIG_FILE": os.devnull, "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    for key in ("PYTHONPATH", "PYTHONHOME", "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "PIP_FIND_LINKS"):
        environment.pop(key, None)
    run([python, "-I", "-m", "pip", "install", "--no-deps", "--no-index", "--no-compile", "--no-cache-dir", "--only-binary=:all:",
         "--disable-pip-version-check", "--no-warn-script-location", *wheels], env=environment)
    site = python_root / "lib" / f"python{PYTHON_VERSION}" / "site-packages"
    for pattern in lock["removed_after_wheels"]:
        matches = list(python_root.glob(pattern))
        require(matches, "Nothing matches " + pattern + " to remove.")
        for path in matches:
            remove(path)
    # The wheels' command-line scripts name the build folder in their first line and are never used: only the interpreter stays.
    for path in (python_root / "bin").iterdir():
        if path.name not in ("python", "python3", f"python{PYTHON_VERSION}"):
            remove(path)
    # The program's own source sits beside the runtime (app/src); this file puts it on the Python path, also under -I.
    (site / "pdf-remediator-source.pth").write_text("../../../../../src\n", encoding="ascii")
    # Names compared in PEP 503 normal form (pdfminer.six and pdfminer-six are one package).
    installed = json.loads(subprocess.run([python, "-I", "-B", "-c",
        "import importlib.metadata as m, json, re; print(json.dumps({re.sub(r'[-_.]+', '-', d.metadata['Name']).lower(): d.version for d in m.distributions()}))"],
        check=True, capture_output=True, text=True, env=environment).stdout)
    locked = {re.sub(r"[-_.]+", "-", row["name"]).lower(): row["version"] for row in LOCK["wheels"]}
    for name, version in locked.items():
        require(installed.get(name) == version, f"{name} {version} is not installed (found {installed.get(name)}).")
    require(set(installed) == set(locked), "The runtime has packages that are not in the lock: " + ", ".join(sorted(set(installed) - set(locked))))
    print(f"Python {lock['version']} with {len(LOCK['wheels'])} locked packages.")


# ---------------------------------------------------------------------------------------------------------------- Java
def build_java(out, downloads, verapdf_tree, odl_tree):
    lock = LOCK["java"]
    work = Path(tempfile.mkdtemp(prefix="jdk-"))
    safe_extract_tar(fetch(lock["jdk"], downloads), work / "jdk")
    safe_extract_tar(fetch(lock["jmods"], downloads), work / "jmods")
    homes = [path.parent.parent for path in (work / "jdk").rglob("bin/jlink")]
    require(len(homes) == 1, "The JDK archive does not hold exactly one jlink.")
    home = homes[0]
    jmods = {path.parent for path in (work / "jmods").rglob("java.base.jmod")}
    require(len(jmods) == 1, "The jmods archive does not hold exactly one java.base.jmod.")
    jmods = jmods.pop()
    jars = sorted((verapdf_tree / "bin").glob("*.jar")) + [odl_tree / "jar/opendataloader-pdf-cli.jar"]
    needed = set()
    for jar in jars:
        # veraPDF's CLI is one merged jar that carries JAXB's own module-info.class, so jdeps would take the whole jar for the
        # module java.xml.bind and stop on its missing requirements. Read the classes from an unpacked copy without module-info.
        classes = Path(tempfile.mkdtemp(prefix="jdeps-"))
        with zipfile.ZipFile(jar) as archive:
            for member in archive.namelist():
                if member.endswith(".class") and not member.endswith("module-info.class"):
                    archive.extract(member, classes)
        answer = subprocess.run([home / "bin/jdeps", "--print-module-deps", "--ignore-missing-deps", "--multi-release", "25", classes],
                                capture_output=True, text=True)
        shutil.rmtree(classes, ignore_errors=True)
        print(f"jdeps {jar.name}: {answer.stdout.strip()} {answer.stderr.strip()[:500]}", flush=True)
        require(answer.returncode == 0, "jdeps could not read " + jar.name)
        needed.update(part for part in answer.stdout.strip().split(",") if part)
    missing = needed - set(lock["modules"])
    require(not missing, "The jars need Java modules the lock does not list: " + ", ".join(sorted(missing)))
    run([home / "bin/jlink", "--module-path", jmods, "--add-modules", ",".join(lock["modules"]), "--strip-debug", "--no-man-pages",
         "--no-header-files", "--compress=zip-6", "--output", out / "java"])
    version = subprocess.run([out / "java/bin/java", "-version"], capture_output=True, text=True)
    print(version.stderr, flush=True)
    require(version.returncode == 0 and lock["version"].split("+")[0] in version.stderr, "The jlink-built Java does not report " + lock["version"])
    return home


# ---------------------------------------------------------------------------------------------------------------- veraPDF, ODL
AUTO_INSTALL = """<?xml version="1.0" encoding="UTF-8" standalone="no"?>
<AutomatedInstallation langpack="eng">
  <com.izforge.izpack.panels.htmlhello.HTMLHelloPanel id="welcome"/>
  <com.izforge.izpack.panels.target.TargetPanel id="install_dir"><installpath>{path}</installpath></com.izforge.izpack.panels.target.TargetPanel>
  <com.izforge.izpack.panels.packs.PacksPanel id="sdk_pack_select">
    <pack index="0" name="veraPDF GUI" selected="false"/>
    <pack index="1" name="veraPDF CLI" selected="true"/>
    <pack index="2" name="veraPDF Documentation" selected="true"/>
    <pack index="3" name="veraPDF Sample Plugins" selected="false"/>
  </com.izforge.izpack.panels.packs.PacksPanel>
  <com.izforge.izpack.panels.install.InstallPanel id="install"/>
  <com.izforge.izpack.panels.finish.FinishPanel id="finish"/>
</AutomatedInstallation>
"""


def build_verapdf(out, downloads, java_home):
    lock = LOCK["verapdf"]
    work = Path(tempfile.mkdtemp(prefix="verapdf-"))
    safe_extract_zip(fetch(lock, downloads), work / "installer")
    installers = list((work / "installer").rglob("verapdf-izpack-installer-*.jar"))
    require(len(installers) == 1, "The veraPDF archive does not hold exactly one installer jar.")
    target = work / "installed"
    (work / "auto.xml").write_text(AUTO_INSTALL.format(path=target), encoding="utf-8")
    run([java_home / "bin/java", "-Djava.awt.headless=true", "-jar", installers[0], work / "auto.xml"])
    destination = out / "verapdf"
    # veraPDF writes its config folder the first time it runs. That must happen here, at build time: inside the signed app it would
    # be a write into the app. It is started the way PDF Remediator starts it (validation.py), asking only for its version.
    run([java_home / "bin/java", "-XX:+IgnoreUnrecognizedVMOptions", "--add-exports=java.base/sun.security.pkcs=ALL-UNNAMED",
         f"-Dapp.repo={target / 'bin'}", f"-Dapp.home={target}", f"-Dbasedir={target}", "-classpath",
         f"{target / 'etc'}:{target / 'bin'}/*", "org.verapdf.apps.GreenfieldCliWrapper", "--version"])
    differing = []
    for relative, expected in lock["files"].items():
        source = target / relative
        if not source.is_file() or sha(source) != expected:
            differing.append(relative)
            if source.is_file() and source.stat().st_size < 20000:
                print(f"--- {relative} as installed here (SHA-256 {sha(source)}):\n" + source.read_text(errors="replace"), flush=True)
    if differing and os.environ.get("PDFR_MAC_REPORT_LOCK_DIFFERENCES") == "1":
        print("::warning::veraPDF's installer did not install these files as locked (reported, not stopped): " + ", ".join(differing))
    else:
        require(not differing, "veraPDF's installer did not install these files as locked: " + ", ".join(differing))
    for relative in lock["files"]:
        source = target / relative
        (destination / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination / relative)
    launcher = target / "verapdf"
    require(launcher.is_file(), "veraPDF's installer wrote no verapdf launcher script.")
    found = sha(launcher)
    if lock.get("mac_launcher") is None:
        print(f"::warning::The veraPDF launcher script's SHA-256 is {found}; pin it as verapdf.mac_launcher in the lock.")
    else:
        require(found == lock["mac_launcher"], f"veraPDF's launcher script has SHA-256 {found}, not the locked {lock['mac_launcher']}.")
    shutil.copy2(launcher, destination / "verapdf")
    os.chmod(destination / "verapdf", 0o755)
    extra = sorted(str(p.relative_to(target)) for p in target.rglob("*") if p.is_file()
                   and str(p.relative_to(target)) not in lock["files"] and p.name != "verapdf")
    print("Left out of the veraPDF tree (installer records, uninstaller): " + ", ".join(extra), flush=True)


def build_odl(out, downloads):
    lock = LOCK["odl"]
    work = Path(tempfile.mkdtemp(prefix="odl-"))
    safe_extract_zip(fetch(lock, downloads), work)
    destination = out / "odl"
    for source in sorted(p for p in work.rglob("*") if p.is_file()):
        relative = source.relative_to(work).as_posix()
        if relative in lock["omit"]:
            continue
        relative = lock["rename"].get(relative, relative)
        require(lock["files"].get(relative) == sha(source), "OpenDataLoader's " + relative + " is not as locked.")
        (destination / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination / relative)
    require(sorted(p.relative_to(destination).as_posix() for p in destination.rglob("*") if p.is_file()) == sorted(lock["files"]),
            "The OpenDataLoader tree is not exactly the locked file list.")


# ---------------------------------------------------------------------------------------------------------------- Tesseract
def build_tesseract(out, downloads):
    lock = LOCK["tesseract"]
    sources = {row["name"]: fetch(row, downloads) for row in lock["sources"]}
    work = Path(tempfile.mkdtemp(prefix="tesseract-"))
    prefix = work / "prefix"
    folders = {}
    for name, archive in sources.items():
        before = set((work / "src").iterdir()) if (work / "src").exists() else set()
        (work / "src").mkdir(exist_ok=True)
        safe_extract_tar(archive, work / "src")
        made = set((work / "src").iterdir()) - before
        require(len(made) == 1, f"The {name} archive did not unpack into one folder.")
        folders[name] = made.pop()
    common = ["-G", "Ninja" if shutil.which("ninja") else "Unix Makefiles", "-DCMAKE_BUILD_TYPE=Release",
              f"-DCMAKE_INSTALL_PREFIX={prefix}", f"-DCMAKE_PREFIX_PATH={prefix}", "-DCMAKE_OSX_ARCHITECTURES=arm64",
              f"-DCMAKE_OSX_DEPLOYMENT_TARGET={MINIMUM_MACOS}", "-DCMAKE_POSITION_INDEPENDENT_CODE=ON", "-DBUILD_SHARED_LIBS=OFF",
              # Only the Mac's own libraries and the ones built here: never Homebrew's.
              "-DCMAKE_IGNORE_PREFIX_PATH=/opt/homebrew;/usr/local", "-DCMAKE_FIND_FRAMEWORK=NEVER",
              f"-DCMAKE_C_FLAGS=-ffile-prefix-map={work}=/build", f"-DCMAKE_CXX_FLAGS=-ffile-prefix-map={work}=/build"]
    options = {
        "libjpeg-turbo": ["-DENABLE_SHARED=OFF", "-DENABLE_STATIC=ON", "-DWITH_TURBOJPEG=OFF", "-DWITH_TOOLS=OFF", "-DWITH_TESTS=OFF"],
        "libpng": ["-DPNG_SHARED=OFF", "-DPNG_STATIC=ON", "-DPNG_TESTS=OFF", "-DPNG_TOOLS=OFF", "-DPNG_FRAMEWORK=OFF"],
        "libtiff": ["-Dtiff-tools=OFF", "-Dtiff-tests=OFF", "-Dtiff-contrib=OFF", "-Dtiff-docs=OFF", "-Djbig=OFF", "-Dlerc=OFF",
                    "-Dlzma=OFF", "-Dzstd=OFF", "-Dwebp=OFF", "-Dlibdeflate=OFF", "-Dcxx=OFF", "-Djpeg=ON", "-Dzlib=ON"],
        "leptonica": ["-DSW_BUILD=OFF", "-DBUILD_PROG=OFF", "-DENABLE_GIF=OFF", "-DENABLE_WEBP=OFF", "-DENABLE_OPENJPEG=OFF",
                      "-DENABLE_JPEG=ON", "-DENABLE_PNG=ON", "-DENABLE_TIFF=ON", "-DENABLE_ZLIB=ON"],
        "tesseract": ["-DSW_BUILD=OFF", "-DBUILD_TRAINING_TOOLS=OFF", "-DBUILD_TESTS=OFF", "-DDISABLE_ARCHIVE=ON", "-DDISABLE_CURL=ON",
                      "-DGRAPHICS_DISABLED=ON", "-DOPENMP_BUILD=OFF", "-DENABLE_LTO=OFF", "-DINSTALL_CONFIGS=OFF",
                      f"-DLeptonica_DIR={prefix}/lib/cmake/leptonica", f"-DCMAKE_PROJECT_tesseract_INCLUDE={work / 'leptonica-deps.cmake'}"],
    }
    # A static Leptonica's CMake package names ZLIB::ZLIB, PNG::PNG, JPEG::JPEG and TIFF::TIFF in its link interface but does not
    # define them, so tesseract's own configure (its TIFF test program, then its link) fails. Defined here, right after
    # project(tesseract), from the static libraries built above (zlib is macOS's own).
    (work / "leptonica-deps.cmake").write_text("".join(f"find_package({name} REQUIRED)\n" for name in ("ZLIB", "PNG", "JPEG", "TIFF")),
                                               encoding="ascii")
    for name in ("libjpeg-turbo", "libpng", "libtiff", "leptonica", "tesseract"):
        build = work / ("build-" + name)
        run(["cmake", "-S", folders[name], "-B", build, *common, *options[name]])
        run(["cmake", "--build", build, "--parallel", str(os.cpu_count() or 4)])
        run(["cmake", "--install", build])
    program = prefix / "bin/tesseract"
    require(program.is_file(), "The Tesseract build made no tesseract program.")
    destination = out / "tesseract"
    destination.mkdir(parents=True)
    shutil.copy2(program, destination / "tesseract")
    linked = subprocess.run(["otool", "-L", destination / "tesseract"], check=True, capture_output=True, text=True).stdout
    for line in linked.splitlines()[1:]:
        library = line.strip().split(" ")[0]
        require(library.startswith(("/usr/lib/", "/System/Library/")), "tesseract links " + library + ", which is not part of the Mac.")
    print(linked, flush=True)
    for relative, row in lock["data_files"].items():
        source = folders["tesseract"] / row["source"]
        require(source.is_file() and sha(source) == row["sha256"], "Tesseract's " + row["source"] + " is not as locked.")
        (destination / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination / relative)
    for row in lock["models"]:
        model = fetch(row, downloads)
        # The English models go in tessdata; their licence and read-me (from the same tessdata_fast commit) go in doc.
        if row["filename"].endswith(".traineddata"):
            target = destination / "tessdata" / row["filename"]
        else:
            target = destination / "doc" / ("tessdata_fast-" + row["filename"])
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(model, target)
    # The licences of what is linked into the program.
    licences = {"libjpeg-turbo": ["LICENSE.md", "README.ijg"], "libpng": ["LICENSE"], "libtiff": ["LICENSE.md"], "leptonica": ["leptonica-license.txt"]}
    for name, files in licences.items():
        for file in files:
            source = folders[name] / file
            require(source.is_file(), f"{name} has no {file}.")
            shutil.copy2(source, destination / "doc" / f"{name}-{file}")
    environment = {**os.environ, "TESSDATA_PREFIX": str(destination / "tessdata")}
    answer = subprocess.run([destination / "tesseract", "--version"], capture_output=True, text=True, env=environment)
    print(answer.stdout + answer.stderr, flush=True)
    require(answer.returncode == 0 and "tesseract " + lock["version"] in (answer.stdout + answer.stderr), "tesseract --version failed.")
    languages = subprocess.run([destination / "tesseract", "--list-langs"], capture_output=True, text=True, env=environment)
    require("eng" in languages.stdout.split() and "osd" in languages.stdout.split(), "tesseract does not list eng and osd.")


def inventory(out):
    files = {}
    for path in sorted(out.rglob("*")):
        if path.is_symlink():
            files[path.relative_to(out).as_posix()] = "link:" + os.readlink(path)
        elif path.is_file():
            files[path.relative_to(out).as_posix()] = sha(path)
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("output", type=Path)
    parser.add_argument("--downloads", type=Path, default=ROOT / "build/mac/downloads")
    parser.add_argument("--only", choices=("python", "java", "verapdf", "odl", "tesseract"), action="append",
                        help="build only these parts (for trying one part; a full runtime needs all)")
    args = parser.parse_args()
    require(sys.platform == "darwin", "This builds the Mac runtime and runs only on a Mac.")
    out = args.output.resolve()
    require(not out.exists(), str(out) + " already exists; give a new folder.")
    out.mkdir(parents=True)
    args.downloads.mkdir(parents=True, exist_ok=True)
    parts = set(args.only or ("python", "java", "verapdf", "odl", "tesseract"))
    if "odl" in parts or "java" in parts:
        build_odl(out, args.downloads)
    jdk_home = None
    if "java" in parts or "verapdf" in parts:
        # veraPDF's installer runs on the full JDK; the program gets the smaller jlink-built Java.
        work = Path(tempfile.mkdtemp(prefix="jdk-installer-"))
        safe_extract_tar(fetch(LOCK["java"]["jdk"], args.downloads), work)
        jdk_home = [path.parent.parent for path in work.rglob("bin/java") if (path.parent / "jlink").exists()][0]
        build_verapdf(out, args.downloads, jdk_home)
    if "java" in parts:
        build_java(out, args.downloads, out / "verapdf", out / "odl")
    if "python" in parts:
        build_python(out, args.downloads)
    if "tesseract" in parts:
        build_tesseract(out, args.downloads)
    record = {"schema": "mac-runtime-built-1", "lock_sha256": sha(ROOT / "scripts/mac/mac-runtime-lock.json"), "parts": sorted(parts),
              "files": inventory(out)}
    (out / "runtime-inputs.json").write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8")
    print(f"Built the Mac runtime in {out}: {len(record['files'])} files.")


if __name__ == "__main__":
    try:
        main()
    except (Stop, subprocess.CalledProcessError) as error:
        print("::error::" + str(error), file=sys.stderr)
        raise SystemExit(1)
