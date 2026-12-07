#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Checks a built "PDF Remediator.app" on a Mac (the GitHub Mac in .github/workflows/mac.yml):
#   1. the bundled Python starts from inside the app, loads every native package, and runs ctypes callbacks, PDFium and pikepdf
#      under the app's own signature (for a signed app: the hardened runtime with no Python entitlement);
#   2. the bundled Java, veraPDF and OpenDataLoader start (the program's own doctor), and tesseract reads English from a picture;
#   3. a real check of a small PDF (tagging with OpenDataLoader, validation with veraPDF) and an OCR of a scanned page finish;
#   4. the local service starts from launch_portable.py as the window starts it, answers on 127.0.0.1, and stops; the shared folder
#      /Users/Shared/PDF Remediator is made with the entry that lets every account use it (and, where sudo works, another account
#      really can add, change and delete there);
#   5. none of that added, removed or changed any file inside the app, and its signature still verifies.
#
#   scripts/mac/check-app.sh APP [--signed]
#
# With --signed (a signed app, and APPLE_SIGNING_IDENTITY set) it also shows why Java needs allow-jit: it signs a copy of java
# without that entitlement and records that the copy cannot start.
set -euo pipefail

APP="$(cd "$1" && pwd)"
SIGNED="${2:-}"
A="$APP/Contents/Resources/app"
PY="$A/runtime/python/bin/python3"
JAVA="$A/runtime/java/bin/java"
TESS="$A/runtime/tesseract"
SHARED="/Users/Shared/PDF Remediator"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
step() { echo; echo "== $*"; }

# The same environment the program window gives Python.
export PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 PYTHONUTF8=1
unset PYTHONHOME PYTHONPATH PYTHONSTARTUP PYTHONPYCACHEPREFIX || true

snapshot() { (cd "$APP" && find . -print0 | sort -z | xargs -0 stat -f '%N|%z|%m|%p') ; }
snapshot > "$WORK/before.txt"
echo "$(wc -l < "$WORK/before.txt" | tr -d ' ') entries in the app before the checks."

step "1. Python from inside the app"
"$PY" -B -s -X utf8 - "$WORK" <<'PY'
import ctypes, importlib, sys
from pathlib import Path
print(sys.version)
print("executable:", sys.executable)
assert sys.dont_write_bytecode, "Python would write compiled files"
for name in ("pdf_remediator", "pikepdf", "pypdfium2", "pypdfium2_raw", "PIL.Image", "PIL._imaging", "lxml.etree", "yaml", "psutil",
             "fontTools.ttLib", "ocrmypdf", "img2pdf", "pdfminer", "cryptography.hazmat.bindings._rust", "_cffi_backend", "pydantic_core",
             "rpds", "uharfbuzz", "charset_normalizer", "fpdf", "ssl", "sqlite3", "lzma", "bz2", "zlib", "_ctypes", "pyexpat"):
    module = importlib.import_module(name)
    print("imported", name, getattr(module, "__version__", ""))
# ctypes callbacks: the hardened runtime refuses writable-then-executable memory without an entitlement; Python's libffi uses
# static trampolines on Apple silicon, which this proves.
callback_type = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int))
def compare(a, b):
    return a[0] - b[0]
numbers = (ctypes.c_int * 5)(5, 1, 4, 2, 3)
libc = ctypes.CDLL(None)
libc.qsort(numbers, 5, ctypes.sizeof(ctypes.c_int), callback_type(compare))
assert list(numbers) == [1, 2, 3, 4, 5], list(numbers)
print("ctypes callback through qsort: sorted", list(numbers))
# A small PDF made with fpdf2, read with pikepdf, drawn and read back with PDFium (which takes ctypes callbacks for file access).
import fpdf, pikepdf, pypdfium2
work = Path(sys.argv[1])
document = fpdf.FPDF()
document.add_page()
document.set_font("helvetica", size=24)
document.cell(text="Accessible documents for everyone")
document.output(str(work / "made.pdf"))
with pikepdf.open(work / "made.pdf") as pdf:
    assert len(pdf.pages) == 1
pdf = pypdfium2.PdfDocument(str(work / "made.pdf"))
page = pdf[0]
text = page.get_textpage().get_text_range()
picture = page.render(scale=2).to_pil()
assert "Accessible documents" in text, text
print("PDFium drew a page of", picture.size, "and read:", text.strip())
PY

step "2a. Java from inside the app"
"$JAVA" -version
step "2b. tesseract from inside the app"
TESSDATA_PREFIX="$TESS/tessdata" "$TESS/tesseract" --version
TESSDATA_PREFIX="$TESS/tessdata" "$TESS/tesseract" --list-langs
"$PY" -B -s -X utf8 - "$WORK" "$A/src/pdf_remediator/data/NotoSans-Regular.ttf" <<'PY'
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
work, font = Path(sys.argv[1]), ImageFont.truetype(sys.argv[2], 56)
picture = Image.new("L", (1700, 400), 255)
ImageDraw.Draw(picture).text((60, 120), "Scanned pages become searchable text", font=font, fill=0)
picture.save(work / "scan.png", dpi=(300, 300))
picture.convert("RGB").save(work / "scan.pdf", resolution=300)
PY
TESSDATA_PREFIX="$TESS/tessdata" "$TESS/tesseract" "$WORK/scan.png" "$WORK/scan" -l eng
cat "$WORK/scan.txt"
grep -qi "searchable" "$WORK/scan.txt" || { echo "::error::tesseract did not read the test picture."; exit 1; }

step "2c. The program's own doctor (Java, veraPDF, OpenDataLoader, ocrmypdf, tesseract)"
(cd "$A" && "$PY" -B -s -X utf8 -m pdf_remediator doctor --config local-runtime.toml --json) > "$WORK/doctor.json"
"$PY" -B -s - "$WORK/doctor.json" <<'PY'
import json, sys
report = json.load(open(sys.argv[1]))
for name, tool in report["tools"].items():
    print(f"{name}: {tool['status']}", tool.get("version", ""), (tool.get("output") or "").strip().splitlines()[:1])
print("capabilities:", report["capabilities"])
problems = [name for name, tool in report["tools"].items() if tool["status"] != "available"]
problems += [name for name, ok in report["capabilities"].items() if not ok]
if report["status"] != "ready" or problems:
    print(json.dumps(report, indent=1)[:20000])
    raise SystemExit("::error::The doctor found the app not ready: " + ", ".join(problems))
PY

step "3a. A real check of a small PDF (OpenDataLoader tagging, veraPDF validation)"
set +e
(cd "$WORK" && "$PY" -B -s -X utf8 -m pdf_remediator check made.pdf --config "$A/local-runtime.toml" -o "$WORK/checked" --json) > "$WORK/check.json"
code=$?
set -e
echo "check ended with code $code (0: passed, 2: needs a person's review, 1: failed)"
"$PY" -B -s -c "import json,sys; r=json.load(open(sys.argv[1])); print(json.dumps(r, indent=1)[:4000])" "$WORK/check.json" || cat "$WORK/check.json"
[ "$code" = 0 ] || [ "$code" = 2 ] || { echo "::error::The check of a small PDF failed."; exit 1; }

step "3b. OCR of a scanned page"
set +e
(cd "$WORK" && "$PY" -B -s -X utf8 -m pdf_remediator check scan.pdf --ocr textless --config "$A/local-runtime.toml" -o "$WORK/ocr" --json) > "$WORK/ocr.json"
code=$?
set -e
echo "OCR check ended with code $code"
"$PY" -B -s -c "import json,sys; r=json.load(open(sys.argv[1])); print(json.dumps(r, indent=1)[:4000])" "$WORK/ocr.json" || cat "$WORK/ocr.json"
[ "$code" = 0 ] || [ "$code" = 2 ] || { echo "::error::The OCR check of a scanned page failed."; exit 1; }

step "4. The local service, started as the program window starts it"
"$PY" -B -s -X utf8 "$A/launch_portable.py" --no-open
session="$SHARED/output/review-app/.private-session.json"
url="$("$PY" -B -s -c "import json,sys; print(json.load(open(sys.argv[1]))['url'])" "$session")"
pid="$("$PY" -B -s -c "import json,sys; print(json.load(open(sys.argv[1]))['pid'])" "$session")"
port="$(printf '%s' "$url" | sed -n 's#^http://127.0.0.1:\([0-9]*\)/\#.*#\1#p')"
token="${url#*#}"
curl -fsS -o /dev/null -w "page: HTTP %{http_code}\n" "http://127.0.0.1:$port/"
curl -fsS -H "X-Review-Token: $token" "http://127.0.0.1:$port/api/dashboard" | head -c 600; echo
ls -led "$SHARED"
ls -le "$SHARED/output/review-app" | head -8
ls -led "$SHARED" | grep -q "group:everyone allow" || { echo "::error::The shared folder lacks the entry for every account."; exit 1; }
ls -le "$session" | grep -q "group:everyone inherited allow" || { echo "::error::Files in the shared folder do not inherit the entry."; exit 1; }
if sudo -n true 2>/dev/null; then
  other="pdfrcheck$RANDOM"
  sudo sysadminctl -addUser "$other" -password "$(uuidgen)" >/dev/null 2>&1 || true
  if id "$other" >/dev/null 2>&1; then
    folder="$SHARED/output/review-app"
    echo "made by this account" > "$folder/made-here.txt"
    sudo -u "$other" /bin/sh -c "set -e; cd '$folder'; echo made-by-another-account > other-account.txt; echo changed >> made-here.txt; mkdir other-folder; echo x > other-folder/file.txt; rm made-here.txt"       || { echo "::error::Another account could not add, change or delete in the shared folder."; exit 1; }
    echo "after another account:" && ls -le "$folder" | grep -A2 -E "other-" | head -12
    rm -rf "$folder/other-account.txt" "$folder/other-folder" || { echo "::error::This account cannot delete what another account made there."; exit 1; }
    sudo sysadminctl -deleteUser "$other" >/dev/null 2>&1 || true
    echo "Another account could add, change and delete in the shared folder, and this one could delete what it made."
  fi
fi
"$PY" -B -s -X utf8 "$A/launch_portable.py" --stop
for _ in $(seq 1 50); do kill -0 "$pid" 2>/dev/null || break; sleep 0.2; done
if kill -0 "$pid" 2>/dev/null; then echo "::error::The service did not stop."; exit 1; fi
echo "The service started, answered and stopped."

if [ "$SIGNED" = "--signed" ]; then
  step "Why Java needs allow-jit: a copy of java signed without it"
  ditto "$A/runtime/java" "$WORK/java-without-jit"
  codesign --force --options runtime --timestamp=none -s "$APPLE_SIGNING_IDENTITY" "$WORK/java-without-jit/bin/java"
  codesign -dv "$WORK/java-without-jit/bin/java" 2>&1 | grep -E '^(flags|Runtime Version)' || true
  codesign -d --entitlements - "$WORK/java-without-jit/bin/java" 2>&1 | tail -3 || true
  # java -version alone may never compile anything, so the test is a real veraPDF validation with every method compiled
  # (-Xcomp), once with the app's own java (allow-jit) and once with the copy (none).
  V="$A/runtime/verapdf"
  validate() { "$1" -Xcomp -XX:-TieredCompilation -Dapp.home="$V" -Dbasedir="$V" -classpath "$V/etc:$V/bin/*" \
                 org.verapdf.apps.GreenfieldCliWrapper --format text "$WORK/made.pdf"; }
  validate "$JAVA" > "$WORK/jit.txt" 2>&1 || true
  echo "With allow-jit (the app's java):"; tail -3 "$WORK/jit.txt"
  if validate "$WORK/java-without-jit/bin/java" > "$WORK/nojit.txt" 2>&1 && grep -q "PDF" "$WORK/nojit.txt"; then
    echo "::warning::java validated a PDF with every method compiled, signed with the hardened runtime and without allow-jit: the entitlement is not shown to be needed."
    tail -3 "$WORK/nojit.txt"
  else
    echo "As expected, java signed with the hardened runtime but without allow-jit cannot run compiled code:"; head -8 "$WORK/nojit.txt"
  fi
fi

step "5. Nothing inside the app changed"
snapshot > "$WORK/after.txt"
if ! diff "$WORK/before.txt" "$WORK/after.txt"; then
  echo "::error::Running the app's parts changed files inside the app (lines above: < before, > after)."
  exit 1
fi
codesign --verify --deep --strict "$APP"
echo "No file inside the app was added, removed or changed, and its signature verifies."
