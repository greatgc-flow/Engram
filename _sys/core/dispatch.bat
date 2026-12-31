@echo off
setlocal DisableDelayedExpansion

:: Minimal Bootstrap environment
set "SYS_DIR=%~dp0.."
set "PY=%SYS_DIR%\env\python\python.exe"

if not exist "%SYS_DIR%\data\state\env-op.journal.jsonl" goto :check_python
if not exist "%SYS_DIR%\core\journal_runtime.bat" goto :journal_helper_missing
if /i "%~1"=="repair" goto :journal_python
if /i "%~1"=="doctor" goto :journal_python
if /i "%~1"=="start" goto :launch_with_journal
if /i "%~1"=="open" goto :launch_with_journal
if not exist "%PY%" goto :journal_python
goto :check_python

:journal_python
if /i not "%_JOURNAL_SYS%"=="%SYS_DIR%" set "_JOURNAL_PY="
if not defined _JOURNAL_PY call "%%SYS_DIR%%\core\journal_runtime.bat" select
if not defined _JOURNAL_PY goto :journal_refused
if /i "%~1"=="apps" if "%_JOURNAL_KIND%"=="apps-python" goto :apps_only
if /i "%~1"=="doctor" set "PY=%_JOURNAL_PY%"
if /i "%~1"=="doctor" goto :check_python
if /i not "%~1"=="repair" if not "%_JOURNAL_STATUS%"=="80" goto :journal_refused
if /i not "%~1"=="repair" goto :check_python
set "PY=%_JOURNAL_PY%"
if "%_JOURNAL_KIND%"=="primary" goto :check_python
echo [i] Recovering an interrupted environment operation with an alternate interpreter: %_JOURNAL_KIND% 1>&2
if not "%_JOURNAL_KIND%"=="python.new" set "ENGRAM_IN_RUNNER=1"

:: If Python is missing, only allow 'install'
:check_python
if /i "%~1"=="apps" if not exist "%PY%" if exist "%SYS_DIR%\env\apps-python\python.exe" goto :apps_only
if not exist "%PY%" (
    if /i "%~1"=="install" (
        echo [i] Bootstrapping environment...
        :: _sys/core/bootstrap.bat logic will be triggered if we just call it
        :: but we want to avoid infinite loops.
        :: For now, we'll let the root _sys/core/bootstrap.bat handle the initial bootstrap.
        exit /b 0
    )
    echo [Error] Engram is not set up. 1>&2
    echo Please run _sys/core/bootstrap.bat first. 1>&2
    exit /b 1
)

:: Execute via dispatcher.py
set "PYTHONUTF8=1"
if /i "%~1"=="apps" set "PYTHONDONTWRITEBYTECODE=1"
if /i "%~1"=="pack" set "PYTHONDONTWRITEBYTECODE=1"
if /i "%~1"=="start" goto :launch
if /i "%~1"=="open" goto :launch
"%PY%" "%SYS_DIR%\core\dispatcher.py" %*
set "_RC=%errorlevel%"
if /i "%~1"=="python" exit /b %_RC%
if /i "%~1"=="apps" exit /b %_RC%
if not "%_RC%"=="75" exit /b %_RC%

:: Exit 75 = runner handoff (python swap). The engine process ran ON env\python, so it cannot rename it: it
:: prepared a runner copy and exited. Re-run the same command line on that runner (design 6.1).
if "%ENGRAM_IN_RUNNER%"=="1" exit /b 75
if not exist "%SYS_DIR%\data\state\env-op\handoff.txt" (
    echo [Error] A runner handoff was requested but no handoff file was written. 1>&2
    exit /b 1
)
set "_REL="
set "_YES="
set /p _REL=<"%SYS_DIR%\data\state\env-op\handoff.txt"
for /f "usebackq skip=1 delims=" %%Y in ("%SYS_DIR%\data\state\env-op\handoff.txt") do set "_YES=%%Y"
del /q "%SYS_DIR%\data\state\env-op\handoff.txt" >nul 2>&1
:: The handoff names the runner RELATIVE to the sys dir (ASCII): immune to console code pages. Refuse traversal.
if not defined _REL (
    echo [Error] The runner handoff file is empty. 1>&2
    exit /b 1
)
if not "%_REL:..=%"=="%_REL%" (
    echo [Error] The runner handoff path is not allowed. 1>&2
    exit /b 1
)
set "_RUNNER=%SYS_DIR%\%_REL%"
if not exist "%_RUNNER%" (
    echo [Error] The runner interpreter named by the handoff file does not exist. 1>&2
    exit /b 1
)
set "ENGRAM_IN_RUNNER=1"
if "%_YES%"=="1" set "ENGRAM_ASSUME_YES=1"
echo [i] Continuing on the runner interpreter so the Python tree can be replaced. 1>&2
"%_RUNNER%" "%SYS_DIR%\core\dispatcher.py" %*
exit /b %errorlevel%

:launch
"%PY%" "%SYS_DIR%\core\dispatcher.py" %*
exit /b %errorlevel%

:launch_with_journal
if not exist "%PY%" goto :probe_failed_launch
set "PYTHONUTF8=1"
:: The dispatcher removes this receipt as soon as Python starts. Child exit codes are opaque.
if not defined TEMP goto :verify_before_launch
if not exist "%TEMP%\" goto :verify_before_launch
set "ENGRAM_LAUNCH_RECEIPT=%TEMP%\engram-start-%RANDOM%-%RANDOM%-%RANDOM%.tmp"
md "%ENGRAM_LAUNCH_RECEIPT%" 2>nul || goto :verify_before_launch
"%PY%" "%SYS_DIR%\core\dispatcher.py" %*
set "_RC=%errorlevel%"
if not exist "%ENGRAM_LAUNCH_RECEIPT%" exit /b %_RC%
rd "%ENGRAM_LAUNCH_RECEIPT%"
:probe_failed_launch
call "%%SYS_DIR%%\core\journal_runtime.bat" select
goto :journal_refused

:verify_before_launch
set "ENGRAM_LAUNCH_RECEIPT="
call "%%SYS_DIR%%\core\journal_runtime.bat" select
if "%_JOURNAL_KIND%/%_JOURNAL_STATUS%"=="primary/80" goto :launch

:journal_refused
call "%%SYS_DIR%%\core\journal_runtime.bat" report 1>&2
exit /b 14

:journal_helper_missing
echo [Error] "%SYS_DIR%\core\journal_runtime.bat" is missing. 1>&2
echo Unpack the same Engram release in a new folder. 1>&2
echo Restore missing journal_runtime.bat and journal_recovery.py files from its _sys\core into this installation's core folder, then retry. 1>&2
exit /b 14

:apps_only
"%SYS_DIR%\env\apps-python\python.exe" -I -S -B -X utf8 "%SYS_DIR%\core\dispatcher.py" %*
exit /b %errorlevel%
