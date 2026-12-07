#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Checks a built "PDF Remediator.app" on a Mac (the GitHub Mac in .github/workflows/mac.yml):
#   1. the bundled Python starts from inside the app, loads every native package, and runs ctypes callbacks, PDFium and pikepdf
#      under the app's own signature (for a signed app: the hardened runtime with no Python entitlement);
#   2. the bundled Java, veraPDF and OpenDataLoader start (the program's own doctor), and tesseract reads English from a picture;
#   3. a real check of a small PDF (tagging with OpenDataLoader, validation with veraPDF) and an OCR of a scanned page finish;
#   4. the local service starts from launch_portable.py as the window starts it, answers on 127.0.0.1, and stops; this account's
#      folder ~/Library/Application Support/PDF Remediator is made private (700, its session file 600), and where sudo works another
#      account really cannot read it;
#   5. none of that added, removed or changed any file inside the app, and its signature still verifies.
#
#   scripts/mac/check-app.sh APP [--signed]
#
# With --signed it also requires the app's java to carry the hardened runtime, and shows that it runs compiled code without any
# entitlement (step 4b, which runs in both modes).
set -euo pipefail

APP="$(cd "$1" && pwd)"
SIGNED="${2:-}"
A="$APP/Contents/Resources/app"
PY="$A/runtime/python/bin/python3"
JAVA="$A/runtime/java/bin/java"
TESS="$A/runtime/tesseract"
DATA="$HOME/Library/Application Support/PDF Remediator"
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
session="$DATA/output/review-app/.private-session.json"
url="$("$PY" -B -s -c "import json,sys; print(json.load(open(sys.argv[1]))['url'])" "$session")"
pid="$("$PY" -B -s -c "import json,sys; print(json.load(open(sys.argv[1]))['pid'])" "$session")"
port="$(printf '%s' "$url" | sed -n 's#^http://127.0.0.1:\([0-9]*\)/\#.*#\1#p')"
token="${url#*#}"
curl -fsS -o /dev/null -w "page: HTTP %{http_code}\n" "http://127.0.0.1:$port/"
curl -fsS -H "X-Review-Token: $token" "http://127.0.0.1:$port/api/dashboard" | head -c 600; echo
ls -ld "$DATA" "$DATA/output/review-app"; ls -l "$session"
[ -d "$DATA" ] && [ ! -L "$DATA" ] || { echo "::error::$DATA is not a real folder."; exit 1; }
[ "$(stat -f %Lp "$DATA")" = 700 ] || { echo "::error::$DATA is not private to this account (mode $(stat -f %Lp "$DATA"))."; exit 1; }
[ "$(stat -f %Lp "$session")" = 600 ] || { echo "::error::The session file is not private (mode $(stat -f %Lp "$session"))."; exit 1; }
[ "$(stat -f %Su "$DATA")" = "$(id -un)" ] || { echo "::error::$DATA does not belong to this account."; exit 1; }
if sudo -n true 2>/dev/null; then
  other="pdfrcheck$RANDOM"
  sudo sysadminctl -addUser "$other" -password "$(uuidgen)" >/dev/null 2>&1 || true
  if id "$other" >/dev/null 2>&1; then
    if sudo -u "$other" /bin/ls "$DATA" >/dev/null 2>&1 || sudo -u "$other" /bin/cat "$session" >/dev/null 2>&1; then
      sudo sysadminctl -deleteUser "$other" >/dev/null 2>&1 || true
      echo "::error::Another account could read this account's reviews or its session file."; exit 1
    fi
    sudo sysadminctl -deleteUser "$other" >/dev/null 2>&1 || true
    echo "Another account could not read this account's reviews or its session file."
  fi
fi
"$PY" -B -s -X utf8 "$A/launch_portable.py" --stop
for _ in $(seq 1 50); do kill -0 "$pid" 2>/dev/null || break; sleep 0.2; done
if kill -0 "$pid" 2>/dev/null; then echo "::error::The service did not stop."; exit 1; fi
echo "The service started, answered and stopped."

step "4b. Java runs compiled code with no entitlement"
# The app's java has no entitlement (no allow-jit). In a signed app it runs under the hardened runtime; this is the test that it can
# still compile and run code: a whole veraPDF validation with every method compiled (-Xcomp), which must reach veraPDF's verdict.
codesign -d --entitlements - "$JAVA" 2>&1 | tail -2 || true
codesign -dv "$JAVA" 2>&1 | grep -E 'flags=|Runtime Version' || true
if [ "$SIGNED" = "--signed" ]; then
  codesign -dv "$JAVA" 2>&1 | grep -q 'flags=.*runtime' || { echo "::error::The app's java is not signed with the hardened runtime."; exit 1; }
fi
V="$A/runtime/verapdf"
set +e
"$JAVA" -Xcomp -XX:-TieredCompilation -Dapp.home="$V" -Dbasedir="$V" -classpath "$V/etc:$V/bin/*"   org.verapdf.apps.GreenfieldCliWrapper --format text "$WORK/made.pdf" > "$WORK/compiled.txt" 2>&1
set -e
tail -3 "$WORK/compiled.txt"
grep -Eq "^(PASS|FAIL) .*made\.pdf" "$WORK/compiled.txt" || { echo "::error::java with every method compiled did not finish a veraPDF validation."; exit 1; }
echo "java compiled and ran veraPDF to its verdict with no entitlement."

step "5. Nothing inside the app changed"
snapshot > "$WORK/after.txt"
if ! diff "$WORK/before.txt" "$WORK/after.txt"; then
  echo "::error::Running the app's parts changed files inside the app (lines above: < before, > after)."
  exit 1
fi
codesign --verify --deep --strict "$APP"
echo "No file inside the app was added, removed or changed, and its signature verifies."
