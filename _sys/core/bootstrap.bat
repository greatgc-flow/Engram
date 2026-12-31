@echo off
setlocal DisableDelayedExpansion
:: cd to this script's own location FIRST, then use paths relative to it
:: everywhere below (never %~dp0-prefixed). This runs before Python/SUBST
:: exist, so it's the only portability net available yet -- and %~dp0 is an
:: absolute path that can contain cmd.exe metacharacters (e.g. "&", which a
:: real portable-root folder name hit 2026-09-04: "D:\Engram&Peerhub\...").
:: A plain quoted top-level command tolerates "&" fine (this cd included),
:: but re-embedding that absolute path inside a for /f ('command') or
:: backtick command-substitution below does not -- cmd.exe re-parses that
:: inner string as a fresh command line, where an unescaped "&" becomes a
:: command separator. Relative paths never contain "&" here, so they sidestep
:: the whole class of bug rather than requiring per-callsite escaping.
::
:: CRITICAL: "cd /d %~dp0" MUST happen BEFORE "setlocal enabledelayedexpansion"!
:: If delayed expansion is enabled first, any "!" (exclamation point) in the
:: folder path is stripped/corrupted during delayed expansion parsing, causing
:: "cd /d" to fail with "The system cannot find the path specified".
if not defined ENGRAM_SYS_DIR (
    for %%I in ("%~dp0..") do set "ENGRAM_SYS_DIR=%%~nxI"
)
cd /d "%~dp0..\.."
set "SYS_DIR=%ENGRAM_SYS_DIR%"
:: ================================================================
:: %SYS_DIR%/core/bootstrap.bat  -  Portable Dev Environment Bootstrapper
::
:: Bootstraps minimal Python, then delegates to %SYS_DIR%\core\setup.py.
:: Runtime versions/URLs sourced from %SYS_DIR%\runtimes.json (no hardcoding).
:: ================================================================

:: -- Interrupted environment operation gate (design section 9) --
:: A non-terminal env-op journal means a Python swap was interrupted. Extracting a fresh Python now would
:: collide with the half-swapped tree, so refuse before anything is downloaded or created.
if not exist "%SYS_DIR%\data\state\env-op.journal.jsonl" goto :journal_clear
if not exist "%SYS_DIR%\core\journal_runtime.bat" goto :journal_helper_missing
set "_JOURNAL_STATUS=0"
call "%%SYS_DIR%%\core\journal_runtime.bat" select
if "%_JOURNAL_STATUS%"=="80" goto :journal_clear
"%SYS_DIR%\core\journal_runtime.bat" report
echo Use the same Engram release in a new folder and keep this installation for recovery.
exit /b 14
:journal_helper_missing
echo [Error] "%SYS_DIR%\core\journal_runtime.bat" is missing. 1>&2
echo Unpack the same Engram release in a new folder. 1>&2
echo Restore missing journal_runtime.bat and journal_recovery.py files from its _sys\core into this installation's core folder, then retry. 1>&2
exit /b 14
:journal_clear
setlocal enabledelayedexpansion

if /i "%~1"=="--apps-only" goto :apps_only

if exist "!SYS_DIR!\env\python\.packs-only" (
    echo Use a separate folder for full setup. This folder is for apps and packs.
    exit /b 1
)

:: -- Bootstrap default configuration --
if not exist "!SYS_DIR!\runtimes.json" copy /y "!SYS_DIR!\defaults\runtimes.json" "!SYS_DIR!\runtimes.json" >nul
if not exist "!SYS_DIR!\tool-catalog.v1.json" copy /y "!SYS_DIR!\defaults\tool-catalog.v1.json" "!SYS_DIR!\tool-catalog.v1.json" >nul

:: -- Runtime declaration validation before any network/install --
set "_RT=!SYS_DIR!\runtimes.json"
set "PY_VER="
set "PY_URL="
set "GET_PIP_URL="
set "PY_SHA256="
set "_DECL_OK="
:: Environment lookup avoids embedding a metacharacter-containing path in PowerShell code.
for /f "tokens=1,* delims==" %%K in ('powershell -NoProfile -Command "$ErrorActionPreference='Stop'; try { $p=(Get-Content -LiteralPath $env:_RT -Raw -EA Stop | ConvertFrom-Json -EA Stop).runtimes.python; if ($p.version -isnot [string] -or $p.version -notmatch '^3\.[0-9]+\.[0-9]+$') { throw 'invalid Python version' }; foreach ($u in @($p.url,$p.get_pip_url)) { if ($u -isnot [string] -or $u -notmatch '^https://[A-Za-z0-9./_?=%%+~-]+$') { throw 'invalid HTTPS URL' } }; if ($p.sha256 -and ($p.sha256 -isnot [string] -or $p.sha256 -notmatch '^[a-fA-F0-9]{64}$')) { throw 'invalid SHA-256' }; 'PY_VER='+$p.version; 'PY_URL='+$p.url; 'GET_PIP_URL='+$p.get_pip_url; 'PY_SHA256='+$p.sha256; '_DECL_OK=1' } catch { [Console]::Error.WriteLine('[Error] Invalid Python declaration in '+$env:_RT+': '+$_.Exception.Message); exit 1 }"') do set "%%K=%%L"
if not defined _DECL_OK (
    echo [Error] Invalid or missing Python declaration in !_RT!.
    exit /b 1
)

set "PY_DIR=!SYS_DIR!\env\python"
set "PY_EXE=!PY_DIR!\python.exe"

:: An existing interpreter must match the validated declaration.
if exist "!PY_EXE!" (
    set "_INSTALLED_PY_VER="
    for /f "tokens=2" %%v in ('"!PY_EXE!" --version 2^>^&1') do set "_INSTALLED_PY_VER=%%v"
    if "!_INSTALLED_PY_VER!"=="" (
        echo [Error] Could not read the installed Python version from !SYS_DIR!\env\python\python.exe.
        exit /b 1
    )
    if /i not "!_INSTALLED_PY_VER!"=="!PY_VER!" (
        echo [Error] Python consistency check failed.
        echo         Installed: !_INSTALLED_PY_VER!
        echo         Declared : !PY_VER!
        echo Use engram update --only python for a managed update.
        exit /b 1
    )
)

:: Bootstrap always installs the validated pin. --skip-update skips only this notice check.
set "_SKIP_UPDATE=0"
set "_LATEST_VER="
for %%A in (%*) do if /i "%%A"=="--skip-update" set "_SKIP_UPDATE=1"
if "!_SKIP_UPDATE!"=="0" (
    echo ^>^>^> Checking for latest stable Python...
    for /f "usebackq delims=" %%L in (`powershell -NoProfile -Command ^
        "try { $r=(Invoke-RestMethod 'https://endoflife.date/api/python.json' -TimeoutSec 8 -EA Stop); $v=($r | Where-Object { $_.eol -eq $false -or $_.eol -eq $null -or ([datetime]$_.eol -gt (Get-Date)) } | Sort-Object { [version]$_.latest } -Descending | Select-Object -First 1).latest; if ($v -match '^\d+\.\d+\.\d+$') { $v } else { '' } } catch { '' }"`) do set "_LATEST_VER=%%L"
    if defined _LATEST_VER (
        powershell -NoProfile -Command "if ([version]'!_LATEST_VER!' -gt [version]'!PY_VER!') { Write-Host '[i] Newer Python !_LATEST_VER! is available. Use engram update --check.' }"
    )
)

echo ^>^>^> Checking for Portable Python %PY_VER%...

if not exist "!PY_EXE!" (
    echo [i] Python not found. Bootstrapping Python !PY_VER!...
    if not defined PY_SHA256 echo [Warning] downloaded over HTTPS from python.org; no pinned SHA-256
    if not exist "!SYS_DIR!\data\setup-files" mkdir "!SYS_DIR!\data\setup-files"

    REM The hash uses .NET directly - not Get-FileHash - when bootstrap is started from a
    REM PowerShell 7 session the inherited PSModulePath hides the 5.1 utility module.
    REM Versioned cache with a recorded sha256 per design P9, a cached zip is reused only
    REM when its recorded hash still matches, so an offline re-bootstrap works and an
    REM unverified or tampered file is never trusted.
    set "ZIP_PATH=!SYS_DIR!\data\setup-files\python-!PY_VER!-embed-amd64.zip"
    set "SHA_PATH=!ZIP_PATH!.sha256"
    REM PowerShell single-quote escaping for the hash commands - a quote in the path would end the string.
    set "_ZIP_PS=!ZIP_PATH:'=''!"
    set "_CACHE_OK=0"
    set "_CACHED_SHA="
    set "_ACTUAL_SHA="
    if exist "!ZIP_PATH!" if exist "!SHA_PATH!" (
        for /f "usebackq delims=" %%h in ("!SHA_PATH!") do if not defined _CACHED_SHA set "_CACHED_SHA=%%h"
        for /f "usebackq delims=" %%h in (`powershell -NoProfile -Command "([System.BitConverter]::ToString([System.Security.Cryptography.SHA256]::Create().ComputeHash([System.IO.File]::ReadAllBytes((Resolve-Path -LiteralPath '!_ZIP_PS!').ProviderPath))) -replace '-','').ToLower()"`) do set "_ACTUAL_SHA=%%h"
        if defined _ACTUAL_SHA if /i "!_CACHED_SHA!"=="!_ACTUAL_SHA!" set "_CACHE_OK=1"
        REM A hash declared in runtimes.json from PY_SHA256 gates the cache as well.
        if "!_CACHE_OK!"=="1" if defined PY_SHA256 if /i not "!PY_SHA256!"=="!_ACTUAL_SHA!" set "_CACHE_OK=0"
    )

    if "!_CACHE_OK!"=="1" (
        echo [OK] Using the verified cached Python zip.
    ) else (
        echo [i] Downloading Python embeddable zip...
        REM -f: an HTTP error such as 404, 503 or a captive portal must fail instead of being saved as the zip.
        curl -fL "!PY_URL!" -o "!ZIP_PATH!"
        if errorlevel 1 (
            echo [Error] Failed to download Python.
            del /q "!ZIP_PATH!" >nul 2>&1
            del /q "!SHA_PATH!" >nul 2>&1
            if "%CI%"=="" pause
            exit /b 1
        )
        set "_ACTUAL_SHA="
        for /f "usebackq delims=" %%h in (`powershell -NoProfile -Command "([System.BitConverter]::ToString([System.Security.Cryptography.SHA256]::Create().ComputeHash([System.IO.File]::ReadAllBytes((Resolve-Path -LiteralPath '!_ZIP_PS!').ProviderPath))) -replace '-','').ToLower()"`) do set "_ACTUAL_SHA=%%h"
        if "!_ACTUAL_SHA!"=="" (
            echo [Error] Could not compute the sha256 of the downloaded Python zip.
            del /q "!ZIP_PATH!" >nul 2>&1
            exit /b 1
        )
        if defined PY_SHA256 if /i not "!PY_SHA256!"=="!_ACTUAL_SHA!" (
            echo [Error] Python zip checksum mismatch.
            echo         Expected: !PY_SHA256!
            echo         Actual  : !_ACTUAL_SHA!
            del /q "!ZIP_PATH!" >nul 2>&1
            exit /b 1
        )
    )

    echo [i] Extracting Python...
    set "_PY_DIR_NEW=0"
    if not exist "!PY_DIR!" set "_PY_DIR_NEW=1"
    REM Use Windows tar to extract the zip independently of the inherited PSModulePath.
    if exist "%SystemRoot%\System32\tar.exe" (
        if "!_PY_DIR_NEW!"=="1" mkdir "!PY_DIR!"
        "%SystemRoot%\System32\tar.exe" -xf "!ZIP_PATH!" -C "!PY_DIR!"
    ) else (
        REM Stage the zip because Windows PowerShell's ZipFile cannot overwrite existing files.
        powershell -NoProfile -Command ^
            "$ErrorActionPreference='Stop'; try {" ^
            "    Add-Type -AssemblyName System.IO.Compression.FileSystem;" ^
            "    [void][System.IO.Directory]::CreateDirectory($env:PY_DIR);" ^
            "    $stage = $env:PY_DIR + '.' + [guid]::NewGuid().ToString();" ^
            "    try {" ^
            "        [System.IO.Compression.ZipFile]::ExtractToDirectory($env:ZIP_PATH, $stage);" ^
            "        Get-ChildItem -LiteralPath $stage -Force | ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $env:PY_DIR -Recurse -Force }" ^
            "    } finally { if ([System.IO.Directory]::Exists($stage)) { [System.IO.Directory]::Delete($stage, $true) } };" ^
            "    exit 0" ^
            "} catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }"
    )
    REM A top-level exit preserves the failure status when invoked directly with cmd /c.
    if errorlevel 1 goto :python_extract_failed
    REM Record the hash only now that the zip is known to extract per design P9.
    if not "!_CACHE_OK!"=="1" >"!SHA_PATH!" echo !_ACTUAL_SHA!

    echo [i] Python archive SHA-256: !_ACTUAL_SHA!

    REM Enable pip by uncommenting import site in ._pth
    for %%f in ("!PY_DIR!\python3*._pth") do (
        powershell -NoProfile -Command "(Get-Content '%%f') -replace '#import site', 'import site' | Set-Content '%%f'"
    )

)

:: Verify the bootstrap postcondition before the Python dispatcher is invoked.
set "_INSTALLED_PY_VER="
for /f "tokens=2" %%v in ('"!PY_EXE!" --version 2^>^&1') do set "_INSTALLED_PY_VER=%%v"
if /i not "!_INSTALLED_PY_VER!"=="!PY_VER!" (
    echo [Error] Python bootstrap postcondition failed.
    echo         Installed: !_INSTALLED_PY_VER!
    echo         Declared : !PY_VER!
    exit /b 1
)

:: Retry pip even when an earlier setup already extracted python.exe.
"!PY_EXE!" -I "!SYS_DIR!\core\bootstrap_pip.py" "!GET_PIP_URL!"
if errorlevel 1 exit /b 1

echo [OK] Python is ready. Handing over to dispatcher...
call "!SYS_DIR!\core\dispatch.bat" install %* || (echo [FATAL] Setup failed. & pause & exit /b 1)

echo [OK] Setup completed successfully.
endlocal
exit /b 0

:python_extract_failed
echo [Error] Failed to extract Python.
REM Never leave a zip that cannot be extracted behind as a "verified" cache.
del /q "!ZIP_PATH!" >nul 2>&1
del /q "!SHA_PATH!" >nul 2>&1
REM Remove a half-extracted tree only if this attempt created the directory.
if "!_PY_DIR_NEW!"=="1" if exist "!PY_DIR!" rmdir /s /q "!PY_DIR!"
if "%CI%"=="" pause
exit /b 1

:apps_only
:: A separate standard-library engine never marks the normal setup complete.
set "_APPS_OFFLINE=0"
if /i "%~2"=="--offline" set "_APPS_OFFLINE=1"
echo Only the pinned embedded Python will be extracted to env\apps-python.
echo No pip, Git, editor, services or shell registration. Use engram for full setup.
if "!_APPS_OFFLINE!"=="0" echo A missing archive will be downloaded from the shipped Python URL.
set "_APPS_CONSENT="
set /p "_APPS_CONSENT=Prepare the app manager? [y/N] "
if /i not "!_APPS_CONSENT!"=="y" exit /b 1
powershell -NoProfile -NonInteractive -Command ^
    "$ErrorActionPreference='Stop';" ^
    "$root=[IO.Path]::GetFullPath($env:SYS_DIR);" ^
    "$pin=(Get-Content -Raw -LiteralPath (Join-Path $root 'defaults\runtimes.json') | ConvertFrom-Json).runtimes.python;" ^
    "if ($pin.version -notmatch '^3\.[0-9]+\.[0-9]+$' -or $pin.sha256 -notmatch '^[0-9a-f]{64}$' -or $pin.url -notlike 'https://www.python.org/*') { throw 'Missing pinned Python declaration' };" ^
    "$zip=Join-Path $root ('data\setup-files\python-'+$pin.version+'-embed-amd64.zip');" ^
    "$target=Join-Path $root 'env\apps-python'; $stage=$target+'.'+[guid]::NewGuid().ToString();" ^
    "$missing= -not (Test-Path -LiteralPath $zip -PathType Leaf);" ^
    "if ($missing -and $env:_APPS_OFFLINE -eq '1') { Write-Host ('Offline cache miss. Supply '+$zip); Write-Host 'Retry with engram apps init --offline'; exit 1 };" ^
    "$source=$zip; try {" ^
    "  if ($missing) { [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($zip)); $source=$zip+'.'+[guid]::NewGuid().ToString(); & curl.exe -fsSL $pin.url -o $source; if ($LASTEXITCODE) { throw 'Python download failed' } };" ^
    "  $sha=[BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash([IO.File]::ReadAllBytes($source))).Replace('-','');" ^
    "  if ($sha -ne $pin.sha256) {" ^
    "    if ($missing) { throw 'Python archive checksum mismatch. Download discarded.' };" ^
    "    Write-Host ('Python archive checksum mismatch. Kept '+$zip);" ^
    "    Write-Host 'Move the suspect ZIP aside and supply the verified archive.';" ^
    "    Write-Host 'Retry with engram apps init --offline'; exit 1" ^
    "  };" ^
    "  if ($missing) { [IO.File]::Move($source,$zip) };" ^
    "  Add-Type -AssemblyName System.IO.Compression.FileSystem;" ^
    "  [IO.Compression.ZipFile]::ExtractToDirectory($zip,$stage);" ^
    "  $version= & (Join-Path $stage 'python.exe') --version;" ^
    "  if ($LASTEXITCODE -or $version -ne ('Python '+$pin.version)) { throw 'Unexpected Python version' };" ^
    "  & (Join-Path $stage 'python.exe') -I -S -B -X utf8 (Join-Path $root 'core\dispatcher.py') apps list --json | Out-Null;" ^
    "  if ($LASTEXITCODE) { throw 'App catalog check failed' };" ^
    "  [IO.Directory]::Move($stage,$target)" ^
    "} finally { if ($missing -and [IO.File]::Exists($source)) { [IO.File]::Delete($source) }; if ([IO.Directory]::Exists($stage)) { [IO.Directory]::Delete($stage,$true) } }"
if errorlevel 1 exit /b 1
echo App manager is ready. Run engram apps.
exit /b 0
