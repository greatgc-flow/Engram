@echo off
:: Call with delayed expansion disabled. The selected interpreter stays in the caller's local scope.
set "_JOURNAL_SYS=%~dp0.."
if "%~1"=="report" goto :report
set "_JOURNAL_PY="
set "_JOURNAL_KIND="
set "_JOURNAL_STATUS=0"
call :try "%%_JOURNAL_SYS%%\env\python\python.exe" primary
if defined _JOURNAL_PY exit /b 0
pushd "%_JOURNAL_SYS%" || exit /b 14
if exist "data\temp\env-op\" (
    for /f "delims=" %%D in ('dir /b /ad /o-d data\temp\env-op 2^>nul') do call :try "data\temp\env-op\%%D\runner\python.exe" runner
)
if not defined _JOURNAL_PY if exist "data\backups\env\python\" (
    for /f "delims=" %%D in ('dir /b /ad /o-d data\backups\env\python 2^>nul') do call :try "data\backups\env\python\%%D\payload\python.exe" backup
)
call :try "env\python.new\python.exe" python.new
call :try "env\apps-python\python.exe" apps-python
popd
exit /b 0

:try
if defined _JOURNAL_PY exit /b 0
if not exist "%~1" exit /b 0
"%~1" -I -S -B "%_JOURNAL_SYS%\core\env_ops.py" "%_JOURNAL_SYS%\." >nul 2>&1
if errorlevel 87 exit /b 0
if not errorlevel 80 exit /b 0
set "_JOURNAL_STATUS=%errorlevel%"
set "_JOURNAL_KIND=%~2"
set "_JOURNAL_PY=%~f1"
exit /b 0

:report
for %%I in ("%_JOURNAL_SYS%\data\state\env-op.journal.jsonl") do set "_JOURNAL_FILE=%%~fI"
for %%I in ("%_JOURNAL_SYS%\core\dispatch.bat") do set "_JOURNAL_DISPATCH=%%~fI"
if "%_JOURNAL_STATUS%"=="0" goto :no_python
if "%_JOURNAL_STATUS%"=="80" goto :ended_without_primary
if "%_JOURNAL_STATUS%"=="82" goto :locked
if "%_JOURNAL_STATUS%"=="83" goto :damaged
if "%_JOURNAL_STATUS%"=="84" goto :invalid
echo [Error] An environment operation was interrupted. Its journal is at "%_JOURNAL_FILE%".
if "%_JOURNAL_STATUS%"=="85" (
    echo Run "%_JOURNAL_DISPATCH%" repair --resume.
    exit /b 14
)
echo Run "%_JOURNAL_DISPATCH%" repair --rollback.
if "%_JOURNAL_STATUS%"=="81" echo To continue the operation instead, run "%_JOURNAL_DISPATCH%" repair --resume.
exit /b 14

:locked
echo [Error] Cannot read "%_JOURNAL_FILE%". The environment state is unknown.
echo Close the other program holding the journal and retry the command you just ran.
exit /b 14

:damaged
echo [Error] "%_JOURNAL_FILE%" has no valid phase. The environment state is unknown.
echo Run "%_JOURNAL_DISPATCH%" repair --archive-journal to inspect recovery options.
exit /b 14

:invalid
echo [Error] "%_JOURNAL_FILE%" has invalid records.
echo Restore the verified journal for this operation from backup, then retry.
exit /b 14

:no_python
echo [Error] No usable Python interpreter can verify "%_JOURNAL_FILE%". The environment state is unknown.
echo The journal may belong to an interrupted operation.
goto :fresh_install

:ended_without_primary
echo [Error] The environment operation ended, but the managed Python could not start.
echo To inspect the original installation using a working Python, follow the steps below.

:fresh_install
echo Unpack the same release in a new folder. If needed, run its _sys\core\bootstrap.bat to set up Python.
echo From the new folder, run:
for %%I in ("%_JOURNAL_SYS%\core\dispatcher.py") do echo "_sys\env\python\python.exe" -B -X utf8 "%%~fI" repair --inspect-journal
exit /b 14
