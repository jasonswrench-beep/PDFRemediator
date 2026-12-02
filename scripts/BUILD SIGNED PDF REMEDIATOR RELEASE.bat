@echo off
rem Builds the signed release of PDF Remediator from its tagged commit, in a clean checkout of that tag of its own
rem (C:\Dev\PDFRemediator-release-build), so nothing another session has left uncommitted in C:\Dev\PDFRemediator can get into
rem the setup. The setup is code-signed and timestamped, with its SHA-256 beside it, in a new folder C:\Dev\PDFR-build-VERSION-TIME.
rem It sets its own tool PATH, checks everything first, asks only for the update key's password (hidden, and checked against the key
rem at once, so a wrong one shows before any signature is spent), signs in to Azure (you sign in, in the browser that opens), makes the
rem input plan, builds and signs, checks the result, signs out of Azure, and says at the end whether it worked.
rem It publishes nothing, pushes nothing and tags nothing. The release it builds is the one named in the tag line below.
rem
rem To test everything except the password, the sign-in and the build, start it from a command window with the word CHECK after the name.
rem The PowerShell part is below the marker line at the end of this file.
setlocal
set "PDFR_RELEASE_BAT=%~f0"
set "PDFR_RELEASE_ARG=%~1"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -Command "$t = [IO.File]::ReadAllText($env:PDFR_RELEASE_BAT); $i = $t.LastIndexOf('#PS' + '-START'); & ([scriptblock]::Create($t.Substring($i))); exit $LASTEXITCODE"
set "PDFR_RC=%ERRORLEVEL%"
echo.
if not defined PDFR_RELEASE_NO_PAUSE pause
exit /b %PDFR_RC%

#PS-START
# 'Continue', not 'Stop': in Windows PowerShell a program writing to its error channel (git, az, cargo) would otherwise end the
# script. Every check below stops it on purpose, with a reason, instead.
$ErrorActionPreference = 'Continue'
$Host.UI.RawUI.WindowTitle = 'Build signed PDF Remediator release'

$tag    = 'v1.0.0'                                # the release this file builds; change it, and nothing else, for the next release
$repo   = 'C:\Dev\PDFRemediator'                  # where the tags are made
$work   = 'C:\Dev\PDFRemediator-release-build'    # the clean checkout of the tag the build is made in (kept between releases, for Cargo's cache)
$inputs = 'C:\Dev\PDFR-build-inputs'              # the locked downloads and the Tesseract tree; nothing here is in git
$hub    = 'C:\Dev\OpenStage-Hub'                  # the hub's folder: its key check asks for the update key's password
$buildPython = Join-Path $repo '.venvs\app\Scripts\python.exe'   # the repository's own Python (it has the "packaging" module the builder needs)

$checkOnly = ($env:PDFR_RELEASE_ARG -eq 'CHECK')
if ($checkOnly -and $env:PDFR_RELEASE_TAG) { $tag = $env:PDFR_RELEASE_TAG }   # for testing the file against an older tag; only with CHECK

function Show-Result([bool]$ok, [string]$why) {
    Write-Host ''
    if ($ok -and $checkOnly) {
        Write-Host '==============================================================' -ForegroundColor Green
        Write-Host '  CHECK PASSED: everything is ready. Nothing was built.' -ForegroundColor Green
        Write-Host '==============================================================' -ForegroundColor Green
    } elseif ($ok) {
        Write-Host '==============================================================' -ForegroundColor Green
        Write-Host '  IT WORKED: the signed release was built.' -ForegroundColor Green
        Write-Host '==============================================================' -ForegroundColor Green
    } else {
        Write-Host '==============================================================' -ForegroundColor Red
        Write-Host '  IT DID NOT WORK: nothing was released.' -ForegroundColor Red
        Write-Host "  Why: $why" -ForegroundColor Red
        Write-Host '==============================================================' -ForegroundColor Red
    }
}

# The tools' folders, put first on this window's PATH, by full path. A double-clicked file can start without the user part of the
# PATH (Windows drops it when it is very long), so cargo, git and az would be missing; these are where they live here.
$toolDirs = @(
    "$env:USERPROFILE\.cargo\bin",
    "$env:LOCALAPPDATA\Programs\Python\Python311",
    "$env:LOCALAPPDATA\Programs\Python\Python311\Scripts",
    "$env:LOCALAPPDATA\tauri\NSIS",
    "$env:ProgramFiles\nodejs",
    "$env:ProgramFiles\Git\cmd",
    "$env:ProgramFiles\Microsoft SDKs\Azure\CLI2\wbin",
    "$env:ProgramFiles\dotnet",
    "${env:ProgramFiles(x86)}\NSIS",
    "$env:SystemRoot\System32\WindowsPowerShell\v1.0",
    "$env:SystemRoot\System32",
    "$env:SystemRoot"
) | Where-Object { $_ -and (Test-Path $_) }
$env:Path = (($toolDirs + ($env:Path -split ';')) | Where-Object { $_ } | Select-Object -Unique) -join ';'
# The signing settings a double-clicked window may also miss, read from Windows' own store for this account.
foreach ($name in 'OPENSTAGE_SIGN_ENDPOINT', 'OPENSTAGE_SIGN_ACCOUNT', 'OPENSTAGE_SIGN_PROFILE', 'OPENSTAGE_SIGN_PUBLISHER', 'OPENSTAGE_SIGN_DLIB', 'OPENSTAGE_SIGNTOOL') {
    if (-not [Environment]::GetEnvironmentVariable($name)) {
        $v = [Environment]::GetEnvironmentVariable($name, 'User'); if (-not $v) { $v = [Environment]::GetEnvironmentVariable($name, 'Machine') }
        if ($v) { [Environment]::SetEnvironmentVariable($name, $v) }
    }
}
if (-not $env:OPENSTAGE_SIGN_PUBLISHER) { $env:OPENSTAGE_SIGN_PUBLISHER = 'Jason Wrench' }   # the name the signature must show
$env:PYTHONDONTWRITEBYTECODE = '1'   # nothing is written into the checkout while it builds
Remove-Item Env:OPENSTAGE_SIGN_DRY_RUN -ErrorAction SilentlyContinue   # a release is really signed, never a rehearsal

$started = Get-Date
$stamp = $started.ToString('yyyyMMdd-HHmmss')
$exitCode = 1
$signedIn = $false
$checkPlan = $null
$log = Join-Path $env:TEMP ('pdf-remediator-release-' + $stamp + '.log')
try { Start-Transcript -Path $log -Force | Out-Null } catch { $log = $null }

function Sign-Out {
    # The signing sign-in is only for this build: signed out as soon as the signing is over, so no other program on this computer can sign as the publisher.
    if ($script:signedIn) {
        & az logout 2>$null | Out-Null
        $script:signedIn = $false
        Write-Host 'Signed out of Azure.'
    }
}

try {
    Write-Host ('PDF Remediator, signed release build' + $(if ($checkOnly) { ' (CHECK ONLY: nothing is asked, signed in, built or signed)' } else { '' })) -ForegroundColor Cyan
    Write-Host ''

    # Everything is checked before anything is asked, so a missing piece shows at once.
    $problems = @()
    foreach ($p in 'git', 'node', 'cargo', 'az', 'dotnet') {
        if (-not (Get-Command $p -ErrorAction SilentlyContinue)) { $problems += "$p was not found (looked in: $($toolDirs -join ', '))" }
    }
    if (-not (Test-Path $buildPython)) { $problems += "the repository's Python is not at $buildPython" }
    $nsis = @((Get-Command makensis -ErrorAction SilentlyContinue).Source, "$env:LOCALAPPDATA\tauri\NSIS\makensis.exe", "${env:ProgramFiles(x86)}\NSIS\makensis.exe", "$env:ProgramFiles\NSIS\makensis.exe") | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
    if (-not $nsis) { $problems += "NSIS (makensis.exe) was not found; the installer cannot be made" }
    if (-not (Test-Path (Join-Path $repo '.git'))) { $problems += "$repo is not a git checkout" }
    if (-not (Test-Path (Join-Path $hub 'tools\make-hub-key.mjs'))) { $problems += "the hub's key check is not at $hub\tools\make-hub-key.mjs" }
    foreach ($name in 'OPENSTAGE_SIGN_ENDPOINT', 'OPENSTAGE_SIGN_ACCOUNT', 'OPENSTAGE_SIGN_PROFILE') {
        if (-not [Environment]::GetEnvironmentVariable($name)) { $problems += "$name is not set in Windows (the signing account's settings)" }
    }
    if ($problems) { throw ($problems -join '; ') }
    foreach ($p in 'git', 'node', 'cargo', 'az', 'dotnet') { Write-Host ("  {0,-9}{1}" -f $p, (Get-Command $p).Source) }
    Write-Host ("  {0,-9}{1}" -f 'python', $buildPython)
    Write-Host ("  {0,-9}{1}" -f 'makensis', $nsis)
    Write-Host ''

    # The tag to build and its commit: the checkout below must be at exactly that commit.
    if ($checkOnly -and $env:PDFR_RELEASE_TAG) { $tagPattern = '^v\d+\.\d+\.\d+(-[a-z]+\.\d+)?$' } else { $tagPattern = '^v\d+\.\d+\.\d+$' }
    if ($tag -notmatch $tagPattern) { throw "the tag named in this file ($tag) is not a release like v1.0.0" }
    $version = $tag.Substring(1)
    $baseVersion = $version.Split('-')[0]
    $tagCommit = "$(& git -C $repo rev-parse "refs/tags/$tag^{commit}" 2>$null)".Trim()
    if ($tagCommit -notmatch '^[0-9a-f]{40}$') { throw "the tag $tag does not exist in $repo (it is made, on the release commit, before this is run)" }
    Write-Host "PDF Remediator $version, from the tag $tag (commit $($tagCommit.Substring(0, 7)))" -ForegroundColor Cyan

    # The clean checkout of that tag, made here or reused from the last release (then it must have nothing uncommitted in it).
    $null = & git -C $repo worktree prune
    $registered = @(& git -C $repo worktree list --porcelain | Where-Object { $_ -like 'worktree *' } | ForEach-Object { ($_ -replace '^worktree ', '').Replace('/', '\') })
    if (-not (Test-Path $work)) {
        Write-Host "Making a clean checkout of $tag in $work ..."
        & git -C $repo worktree add --detach $work $tag
        if ($LASTEXITCODE) { throw "git could not make the checkout of $tag in $work" }
    } else {
        if ($registered -notcontains $work) { throw "$work exists but is not a checkout of this repository; move it away and run this again" }
        $dirty = @(& git -C $work status --porcelain --untracked-files=all)
        if ($dirty.Count) { throw "the build checkout $work has $($dirty.Count) changed or untracked files (first: $($dirty[0])); nothing was thrown away, look at it or remove it with: git -C $repo worktree remove --force $work" }
        & git -C $work checkout --detach --quiet $tag
        if ($LASTEXITCODE) { throw "git could not move the build checkout to $tag" }
    }
    $head = "$(& git -C $work rev-parse HEAD)".Trim()
    $carried = @(& git -C $work tag --points-at HEAD)
    $dirty = @(& git -C $work status --porcelain --untracked-files=all)
    $problems = @()
    if ($head -ne $tagCommit) { $problems += "the checkout is at $($head.Substring(0, 7)), not at the tagged commit $($tagCommit.Substring(0, 7))" }
    if ($carried -notcontains $tag) { $problems += "the checked-out commit is not tagged $tag (it carries: $(if ($carried) { $carried -join ', ' } else { 'no tag' }))" }
    if ($dirty.Count) { $problems += "the checkout has $($dirty.Count) uncommitted or untracked files" }
    if ($problems) { throw ($problems -join '; ') }
    $described = "$(& git -C $work describe --tags --exact-match HEAD 2>$null)".Trim()
    if ($described -ne $tag) { throw "git describe says '$described' for the checkout, not $tag" }
    Write-Host "  Checkout: $work at $tag ($($head.Substring(0, 7))), nothing uncommitted. git describe says: $described"

    # One version in every place that holds it, and the release notes, all as they are in the tagged commit.
    function Read-First([string]$path, [string]$pattern) {
        $full = Join-Path $work $path
        if (-not (Test-Path $full)) { return "(missing: $path)" }
        return [regex]::Match([IO.File]::ReadAllText($full), $pattern).Groups[1].Value
    }
    $found = [ordered]@{
        'pyproject.toml'                         = Read-First 'pyproject.toml' '(?ms)^\[project\]\s.*?^version\s*=\s*"([^"]+)"'
        'src\pdf_remediator\__init__.py'         = Read-First 'src\pdf_remediator\__init__.py' '(?m)^__version__ = "([^"]+)"'
        'package-windows.py APP_VERSION'         = Read-First 'scripts\package-windows.py' '(?m)^APP_VERSION = "([^"]+)"'
        'Cargo.toml (program window)'            = Read-First 'scripts\windows-launcher\Cargo.toml' '(?ms)^\[package\]\s.*?^version\s*=\s*"([^"]+)"'
        'Cargo.lock (program window)'            = Read-First 'scripts\windows-launcher\Cargo.lock' '(?m)^name = "pdf-remediator-launcher"\r?\nversion = "([^"]+)"'
        'app.manifest (program window)'          = (Read-First 'scripts\windows-launcher\app.manifest' 'name="PDFRemediator\.Program" version="([^"]+)"') -replace '\.0$', ''
    }
    $bad = @($found.GetEnumerator() | Where-Object { $_.Value -ne $baseVersion } | ForEach-Object { "$($_.Key) says '$($_.Value)'" })
    $releaseString = Read-First 'scripts\package-windows.py' '(?m)^RELEASE = "([^"]+)"'
    if ($releaseString -ne $version) { $bad += "package-windows.py RELEASE says '$releaseString'" }
    if ($bad) { throw "the version is not $version everywhere in the tagged commit: $($bad -join '; ')" }
    $notes = Join-Path $work "docs\release-notes\$version.md"
    if (-not (Test-Path $notes)) { throw "the release notes docs\release-notes\$version.md are not in the tagged commit" }
    Write-Host "  Version $version is the same in all seven places. Notes: docs\release-notes\$version.md"
    Write-Host ''

    Write-Host 'Is everything for signing here? (the signing account, signtool, the signing library, .NET)'
    & $buildPython (Join-Path $work 'scripts\sign_windows.py') --ready
    if ($LASTEXITCODE) { throw 'signing is not ready on this computer; the lines above say what is missing' }
    Write-Host ''

    # Where the inputs the plan needs come from: the Tesseract tree is in the inputs folder; OpenDataLoader, veraPDF and the OCR models
    # are taken from the last build's payload or, failing that, from an installed copy. The plan maker checks every file against the locks.
    $runtimeRoots = @('C:\Dev\PDFR-build-alpha10\payload\runtime', (Join-Path $env:LOCALAPPDATA 'PDF Remediator\runtime'))
    $runtimeRoot = $runtimeRoots | Where-Object { (Test-Path (Join-Path $_ 'odl')) -and (Test-Path (Join-Path $_ 'verapdf')) -and (Test-Path (Join-Path $_ 'tesseract\tessdata\eng.traineddata')) } | Select-Object -First 1
    $tessFactory = Join-Path $inputs 'tesseract-factory'
    $problems = @()
    if (-not $runtimeRoot) { $problems += "no folder with OpenDataLoader, veraPDF and the OCR models was found (looked in: $($runtimeRoots -join '; '))" }
    if (-not (Test-Path (Join-Path $tessFactory 'tesseract.exe'))) { $problems += "the Tesseract tree is not at $tessFactory" }
    if (-not (Test-Path (Join-Path $inputs 'downloads'))) { $problems += "the downloads folder is not at $inputs\downloads" }
    if ($problems) { throw ($problems -join '; ') }
    $planArgs = @('--work', $inputs, '--tesseract-source', $tessFactory,
                  '--models-source', (Join-Path $runtimeRoot 'tesseract\tessdata'),
                  '--odl-source', (Join-Path $runtimeRoot 'odl'), '--verapdf-source', (Join-Path $runtimeRoot 'verapdf'))

    # The input plan is made from the checkout, so that its pinned source hashes are the tagged commit's own files. The plan maker
    # downloads nothing that is already here and keeps a file only if its SHA-256 is the lock's; a mismatch stops it.
    $plan = Join-Path $inputs ($(if ($checkOnly) { 'plan-check-' } else { "plan-$tag-" }) + $stamp + '.json')
    if ($checkOnly) { $checkPlan = $plan }
    Write-Host 'Making the input plan (nothing is downloaded that is already here)...' -ForegroundColor Cyan
    & $buildPython (Join-Path $work 'scripts\make-windows-plan.py') @planArgs --plan $plan
    if ($LASTEXITCODE -or -not (Test-Path $plan)) { throw 'the input plan could not be made; the messages above say why' }
    Write-Host "  Plan: $plan"
    Write-Host ''

    # The one question. The build does not use the update key; the hub's catalog is signed with it once the release is published, and a
    # wrong password found only then would cost a build. The password is asked for by the hub's own hidden prompt in a small Node program
    # (this window never holds it), and checked the way the catalog's signing checks it: it must open the key file, and that key must be
    # one the hub trusts. Any other answer, or none, stops this.
    Write-Host 'The update key. The build does not use it; the hub catalog is signed with it after the release is published.' -ForegroundColor Cyan
    if (-not $checkOnly) { Write-Host 'Its password is checked now, so a wrong one shows before the build and not at the end.' }
    $check = Join-Path $env:TEMP ('pdfr-update-key-check-' + [guid]::NewGuid().ToString('N') + '.mjs')
    $js = @'
import { existsSync, readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
process.exitCode = 1;
const tools = process.argv[2];
const load = (name) => import(pathToFileURL(tools + "\\" + name).href);
const { askSecret } = await load("prompt.mjs");
const { publicOf } = await load("catalog-lib.mjs");
const { trustedKeys } = await load("catalog-floor.mjs");
const { keyFile } = await load("make-hub-key.mjs");
const { loadBrand } = await load("brand.mjs");
const { brand } = loadBrand("openstage");
const file = keyFile("openstage");
if (!existsSync(file)) {
  console.log("There is no update key at " + file + ".");
} else if (process.env.PDFR_KEY_CHECK_ONLY === "1") {
  console.log("The update key is at " + file + ". (CHECK ONLY: its password is not asked.)");
  process.exitCode = 0;
} else {
  const password = await askSecret("The update key's password: ");
  let key = "";
  try { key = publicOf(readFileSync(file, "utf8"), password); } catch { console.log("That password does not open the update key."); }
  if (key && !trustedKeys(brand).includes(key)) {
    console.log("That key opens, but it is not one the hub trusts.");
  } else if (key) {
    console.log("The password opens the update key, and the hub trusts that key.");
    process.exitCode = 0;
  }
}
'@
    [IO.File]::WriteAllText($check, $js, (New-Object Text.UTF8Encoding($false)))
    if ($checkOnly) { $env:PDFR_KEY_CHECK_ONLY = '1' } else { Remove-Item Env:PDFR_KEY_CHECK_ONLY -ErrorAction SilentlyContinue }
    try { & node $check "$hub\tools"; $keyExit = $LASTEXITCODE } finally { Remove-Item $check -ErrorAction SilentlyContinue; Remove-Item Env:PDFR_KEY_CHECK_ONLY -ErrorAction SilentlyContinue }
    if ($keyExit) { throw 'the update key password was not accepted, or the key could not be read; the message above says which' }
    Write-Host ''

    if ($checkOnly) {
        Write-Host 'CHECK ONLY: stopping here. Not done on purpose: the password, the Azure sign-in, the build and the signing.'
        Show-Result $true ''
        $exitCode = 0
        throw 'CHECK-DONE'
    }

    Write-Host 'Signing in to Azure for code signing (a browser window opens; you sign in there)...'
    & az login --output none
    if ($LASTEXITCODE) { throw 'az login did not finish' }
    $signedIn = $true
    Write-Host ''

    # The build folder is always new (the builder refuses an existing one), and outside the repository.
    $out = "C:\Dev\PDFR-build-$version-$stamp"
    if (Test-Path $out) { throw "$out already exists" }
    Write-Host "Building and signing into $out." -ForegroundColor Cyan
    Write-Host 'The first build in a new checkout compiles the program window (a few hundred Rust crates) and takes a while; about a hundred files are signed. The window shows each step.'
    Write-Host ''
    & $buildPython (Join-Path $work 'scripts\package-windows.py') --inputs $plan --output $out --sign
    $buildCode = $LASTEXITCODE
    Sign-Out
    if ($buildCode) { throw 'the build stopped; the messages above say why' }

    # What was built must be this build's, from the tagged commit, and signed. Checked here, apart from the build program's own checks.
    $setup = Join-Path $out 'PDF-Remediator-Setup.exe'
    $summaryFile = Join-Path $out 'build-summary.json'
    $missing = @($setup, $summaryFile, (Join-Path $out 'payload\PDF Remediator.exe')) | Where-Object { -not (Test-Path $_) -or (Get-Item $_).LastWriteTime -lt $started }
    if ($missing) { throw "the build said it finished, but these files are missing or old: $($missing -join ', ')" }
    $headAfter = "$(& git -C $work rev-parse HEAD)".Trim()
    $dirtyAfter = @(& git -C $work status --porcelain --untracked-files=all)
    if ($headAfter -ne $head -or $dirtyAfter.Count) { throw "the build changed the checkout ($($dirtyAfter.Count) files git sees), so the setup is not exactly the tagged commit; nothing was kept" }
    $summary = Get-Content $summaryFile -Raw | ConvertFrom-Json
    $digest = (Get-FileHash -Algorithm SHA256 $setup).Hash.ToLower()
    $wrong = @()
    if ($summary.status -ne 'built') { $wrong += "the build summary says status '$($summary.status)'" }
    if (-not $summary.publisher_authenticated) { $wrong += 'the build summary does not say the publisher was authenticated' }
    if ($summary.source_commit -ne $tagCommit) { $wrong += "the build summary names commit $($summary.source_commit), not $tagCommit" }
    if ($summary.source_tag -ne $tag) { $wrong += "the build summary names tag '$($summary.source_tag)', not $tag" }
    if ($summary.installer_sha256 -ne $digest) { $wrong += "the installer's SHA-256 ($digest) is not the build summary's ($($summary.installer_sha256))" }
    $kept = @($summary.makers_signatures_kept_not_validating_now | Sort-Object)
    if (($kept -join '|') -ne 'runtime/tesseract/libtesseract-5.dll|runtime/tesseract/tesseract.exe') { $wrong += "the files that kept their makers' signature are not exactly the two Tesseract files (they are: $($kept -join ', '))" }
    if (@($summary.foreign_signatures_replaced).Count) { $wrong += "someone else's signature was signed over on: $(@($summary.foreign_signatures_replaced) -join ', ')" }
    if ($wrong) { throw ($wrong -join '; ') }
    $sig = Get-AuthenticodeSignature $setup
    if ($sig.Status -ne 'Valid') { throw "the setup's code signature is $($sig.Status)" }
    if (-not $sig.TimeStamperCertificate) { throw "the setup's code signature has no timestamp" }
    if ($sig.SignerCertificate.Subject -notmatch [regex]::Escape($env:OPENSTAGE_SIGN_PUBLISHER)) { throw "the setup is signed by $($sig.SignerCertificate.Subject), not by $($env:OPENSTAGE_SIGN_PUBLISHER)" }
    & $buildPython (Join-Path $work 'scripts\sign_windows.py') --check $setup (Join-Path $out 'payload\PDF Remediator.exe')
    if ($LASTEXITCODE) { throw 'the signature check of the setup and the program failed; the lines above say which' }
    [IO.File]::WriteAllText("$setup.sha256.txt", "$digest *PDF-Remediator-Setup.exe`n", (New-Object Text.UTF8Encoding($false)))

    Show-Result $true ''
    Write-Host "  $setup"
    Write-Host ("  {0:N0} bytes, SHA-256 {1}" -f (Get-Item $setup).Length, $digest)
    Write-Host "  Signed by $($sig.SignerCertificate.Subject), timestamped. $($summary.signed_program_files) program files signed. Built from $tag ($($head.Substring(0, 7))) in $work."
    Write-Host '  The two Tesseract files keep their makers'' signature on purpose (Windows shows it as not valid).'
    Write-Host "  The release notes are in the tagged commit: docs\release-notes\$version.md. Nothing was published or pushed."
    if ($log) { Write-Host "  What this window said: $log" }
    Write-Host '  Tell Claude "Build is done".'
    $exitCode = 0
} catch {
    if ($_.Exception.Message -ne 'CHECK-DONE') {
        $exitCode = 1
        Show-Result $false $_.Exception.Message
        if ($log) { Write-Host "  What this window said: $log" -ForegroundColor Red }
    }
} finally {
    Sign-Out
    if ($checkPlan -and (Test-Path $checkPlan)) { Remove-Item $checkPlan -ErrorAction SilentlyContinue }
    try { Stop-Transcript | Out-Null } catch { }
}
exit $exitCode
