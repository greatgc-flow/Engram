@echo off
setlocal DisableDelayedExpansion
set "ENGRAM_CALLER_CWD=%CD%"
if /i not "%~1"=="python" cd /d "%~dp0"

:: ============================================================================
:: Discovery Hierarchy for Engram System Directory
:: ============================================================================
set "ENGRAM_SYS_DIR_NAME="
set "SYS_PATH="

:: Tier 1: Explicit caller override via environment variable
if defined ENGRAM_SYS_DIR (
    if exist "%~dp0%ENGRAM_SYS_DIR%\core\dispatch.bat" (
        set "ENGRAM_SYS_DIR_NAME=%ENGRAM_SYS_DIR%"
        goto :sys_dir_resolved
    )
    if exist "%ENGRAM_SYS_DIR%\core\dispatch.bat" (
        set "ENGRAM_SYS_DIR_NAME=%ENGRAM_SYS_DIR%"
        rem Direct absolute override: do not prefix the portable root a second time.
        set "SYS_PATH=%ENGRAM_SYS_DIR%"
        goto :sys_dir_resolved
    )
    if exist "%~dp0%ENGRAM_SYS_DIR%\" (
        set "ENGRAM_SYS_DIR_NAME=%ENGRAM_SYS_DIR%"
        goto :sys_dir_resolved
    )
)

:: Tier 2: Zero-cost fast path for standard installations
if exist "%~dp0_sys\core\dispatch.bat" (
    set "ENGRAM_SYS_DIR_NAME=_sys"
    goto :sys_dir_resolved
)
if exist "%~dp0_sys\" (
    set "ENGRAM_SYS_DIR_NAME=_sys"
    goto :sys_dir_resolved
)

:: Tier 3: Probe immediate subdirectories for the core dispatch anchor
for /d %%D in ("%~dp0*") do (
    if exist "%%D\core\dispatch.bat" (
        set "ENGRAM_SYS_DIR_NAME=%%~nxD"
        goto :sys_dir_resolved
    )
)

:: Failure fallback: Anchor missing
echo [Error] Engram system directory not found under "%~dp0".
echo         Expected a directory containing core\dispatch.bat.
exit /b 1

:sys_dir_resolved
set "ENGRAM_SYS_DIR=%ENGRAM_SYS_DIR_NAME%"
if not defined SYS_PATH set "SYS_PATH=%~dp0%ENGRAM_SYS_DIR%"

:: ============================================================================
:: Engram Portable CLI Entrypoint
:: https://github.com/greatgc-flow/Engram
::
:: Provides unified CLI access to Engram portable runtime commands.
:: ============================================================================

:: ----------------------------------------------------------------------------
:: Route commands
:: ----------------------------------------------------------------------------
set "SUBCMD=%~1"

:: Help for any verb is a static file: print it before any setup/Python check (works on a fresh folder)
set "_HELPVERB="
for %%V in (open update python pack apps doctor isolation media menu tidy snapshots repair relocate uninstall backup restore reset version) do if /i "%SUBCMD%"=="%%V" set "_HELPVERB=%%V"
if /i "%SUBCMD%"=="rollback" set "_HELPVERB=update"
if not defined _HELPVERB goto :verb_help_done
if /i "%~2"=="-h" goto :verb_help_out
if /i "%~2"=="--help" goto :verb_help_out
if /i "%~2"=="/?" goto :verb_help_out
if /i "%~2"=="help" goto :verb_help_out
if /i "%_HELPVERB%"=="menu" goto :action_help_check
if /i "%_HELPVERB%"=="python" (
    for %%A in (list where doctor run use install update pin unpin rebind rollback-app) do if /i "%~2"=="%%A" goto :action_help_check
)
if /i "%_HELPVERB%"=="pack" (
    for %%A in (list install patch remove) do if /i "%~2"=="%%A" goto :action_help_check
)
goto :verb_help_done
:action_help_check
if /i "%~3"=="-h" goto :action_help_out
if /i "%~3"=="--help" goto :action_help_out
if /i "%~3"=="/?" goto :action_help_out
if /i "%~3"=="help" goto :action_help_out
goto :verb_help_done
:action_help_out
if not "%~4"=="" goto :usage_surplus
call :print_help_file %_HELPVERB%
exit /b 0
:verb_help_out
if not "%~3"=="" goto :usage_surplus
call :print_help_file %_HELPVERB%
exit /b 0
:verb_help_done

:: --- Interrupted environment operation gate (design section 9) ---
:: A non-terminal env-op journal means a Python/venv swap or relocation was interrupted. Only recovery,
:: read-only and help verbs may run; everything else (including the first-run bootstrap path, i.e. plain
:: `engram`) is refused.
call :journal_active
if "%_JOURNAL_ACTIVE%"=="2" if /i "%SUBCMD%"=="repair" goto :forward_command
if "%_JOURNAL_ACTIVE%"=="2" if /i not "%SUBCMD%/%~2/%~3"=="apps/environment/list" goto :journal_unreadable
if not "%_JOURNAL_ACTIVE%"=="1" goto :journal_gate_pass
for %%V in (help --help -h /? version --version -v python doctor isolation repair relocate snapshots) do if /i "%SUBCMD%"=="%%V" goto :journal_gate_pass
if /i "%SUBCMD%"=="apps" if /i "%~2"=="recover" goto :journal_gate_pass
if /i "%SUBCMD%"=="update" (
    findstr /l /c:"\"kind\":\"pack-release-apply\"" /c:"\"kind\":\"pack-release-install\"" /c:"\"kind\":\"pack-release-remove\"" "%SYS_PATH%\data\state\env-op.journal.jsonl" >nul
    if not errorlevel 1 goto :journal_gate_pass
)
goto :journal_blocked
:journal_gate_pass
if /i "%SUBCMD%"=="help" (
    if "%~2"=="" goto :show_help
    goto :help_topic
)
if /i "%SUBCMD%"=="--help" goto :show_help
if /i "%SUBCMD%"=="-h" goto :show_help
if /i "%SUBCMD%"=="/?" goto :show_help
if /i "%SUBCMD%"=="version" goto :show_version
if /i "%SUBCMD%"=="--version" goto :show_version
if /i "%SUBCMD%"=="-v" goto :show_version

:: A minimal launcher is not a full portable development environment.
if exist "%SYS_PATH%\env\python\.packs-only" (
    for %%V in (apps python pack) do if /i "%SUBCMD%"=="%%V" goto :public_verbs
    if "%_JOURNAL_ACTIVE%"=="1" if /i "%SUBCMD%"=="repair" goto :cmd_repair
    goto :packs_only
)
:public_verbs
if "%SUBCMD%"=="" goto :cmd_open
:: Public verbs; paths require explicit open PATH. No automatic migration.
if /i "%SUBCMD%"=="open" goto :cmd_open
if /i "%SUBCMD%"=="rollback" goto :cmd_update
if /i "%SUBCMD%"=="update" goto :cmd_update
if /i "%SUBCMD%"=="python" goto :cmd_python
if /i "%SUBCMD%"=="apps" goto :cmd_apps
if /i "%SUBCMD%"=="pack" goto :cmd_pack
if /i "%SUBCMD%"=="doctor" goto :cmd_doctor
if /i "%SUBCMD%"=="isolation" goto :cmd_isolation
if /i "%SUBCMD%"=="media" goto :cmd_media
if /i "%SUBCMD%"=="menu" goto :cmd_menu
if /i "%SUBCMD%"=="tidy" goto :cmd_tidy
if /i "%SUBCMD%"=="snapshots" goto :cmd_snapshots
if /i "%SUBCMD%"=="repair" goto :cmd_repair
if /i "%SUBCMD%"=="relocate" goto :cmd_relocate
if /i "%SUBCMD%"=="uninstall" goto :cmd_uninstall
if /i "%SUBCMD%"=="backup" goto :cmd_backup
if /i "%SUBCMD%"=="restore" goto :cmd_restore
if /i "%SUBCMD%"=="reset" goto :cmd_reset

if /i "%SUBCMD%"=="install" goto :retired_install
if /i "%SUBCMD%"=="setup" goto :retired_install
if /i "%SUBCMD%"=="status" goto :retired_status
if /i "%SUBCMD%"=="register" goto :retired_register
if /i "%SUBCMD%"=="unregister" goto :retired_unregister
if /i "%SUBCMD%"=="menu-cleanup" goto :retired_menu_cleanup
if /i "%SUBCMD%"=="cleanup" goto :retired_cleanup
if /i "%SUBCMD%"=="launch" goto :retired_launch
if /i "%SUBCMD%"=="start" goto :retired_launch
goto :cmd_unknown

:cmd_unknown
set "ENGRAM_UNKNOWN_VERB=%SUBCMD%"
call :say_unknown "Unknown command"
call :suggest_verb
echo Run 'engram help' for available commands.
exit /b 2

:help_topic
if not "%~3"=="" goto :usage_surplus
set "_HV_FILE="
if /i "%~2"=="rollback" set "_HV_FILE=%SYS_PATH%\core\help\update.txt"
for %%V in (help --help -h /?) do if /i "%~2"=="%%V" goto :show_help
for %%F in ("%SYS_PATH%\core\help\*.txt") do if /i "%%~nF"=="%~2" if /i not "%%~nF"=="index" set "_HV_FILE=%%~fF"
if defined _HV_FILE (
    type "%_HV_FILE%"
    exit /b 0
)
set "ENGRAM_UNKNOWN_VERB=%~2"
call :say_unknown "Unknown command"
call :suggest_verb
echo Run 'engram help' for available commands.
exit /b 2

:say_unknown
setlocal EnableDelayedExpansion
echo [Error] %~1: !ENGRAM_UNKNOWN_VERB!
endlocal
exit /b 0

:suggest_verb
if not exist "%SYS_PATH%\env\python\python.exe" exit /b 0
"%SYS_PATH%\env\python\python.exe" "%SYS_PATH%\core\cli_help.py" suggest-verb 2>nul
exit /b 0

:print_help_file
if exist "%SYS_PATH%\core\help\%~1.txt" (
    type "%SYS_PATH%\core\help\%~1.txt"
) else (
    echo Usage: engram %~1 [options]
    echo Help file missing: _sys\core\help\%~1.txt
)
exit /b 0

:packs_only
echo This folder supports apps, python and pack only. Use a separate folder for full setup.
exit /b 1

:cmd_open
if not exist "%SYS_PATH%\env\python\python.exe" (
    call :do_first_run
    if errorlevel 1 exit /b 1
)
if "%SUBCMD%"=="" goto :forward_default
goto :forward_command

:forward_default
"%SYS_PATH%\core\dispatch.bat" start

:forward_command
:: Transfer directly: CALL reparses metacharacters; %* preserves every token.
"%SYS_PATH%\core\dispatch.bat" %*

:do_first_run
echo This will set up Engram's portable Python, tools, and runtimes in "%CD%"
set "SETUP_CHOICE="
set /p "SETUP_CHOICE=Set up Engram here now? [Y/n] "
if /i "%SETUP_CHOICE%"=="n" exit /b 1
call "%SYS_PATH%\core\bootstrap.bat"
if errorlevel 1 exit /b 1
if not exist "workspace\" mkdir "workspace"
if exist "%SYS_PATH%\data\state\register.state.json" exit /b 0
set "MENU_CHOICE=y"
set /p MENU_CHOICE=Add "Open in Engram" to the Explorer right-click menu? [Y/n] 
if /i not "%MENU_CHOICE%"=="n" call "%SYS_PATH%\core\dispatch.bat" menu-enable
exit /b 0

:check_setup
if not exist "%SYS_PATH%\env\python\python.exe" (
    if exist "%SYS_PATH%\env\venv\" (
        call :managed_python_missing
        if errorlevel 2 exit /b 1
    )
    echo Engram is not set up.
    if /i "%SUBCMD%"=="apps" echo Use engram apps init for pinned Python only. No pip, tools or services.
    if /i "%SUBCMD%"=="apps" echo Review engram apps --help or use engram for full setup with runtimes and tools.
    echo Run 'engram' to initialize the environment.
    exit /b 1
)
exit /b 0

:managed_python_missing
:: Recovery verbs get a precise hint when only the managed Python is gone (venv kept).
for %%V in (repair relocate snapshots doctor isolation media) do if /i "%SUBCMD%"=="%%V" (
    echo Managed Python is missing. Run _sys\core\bootstrap.bat to restore it ^(the venv and packages are kept^), then run 'engram repair'.
    exit /b 2
)
exit /b 0

:cmd_apps
if /i "%~2"=="init" goto :apps_init
if exist "%SYS_PATH%\env\apps-python\python.exe" goto :forward_command
call :check_setup
if errorlevel 1 exit /b 1
goto :forward_command

:apps_init
if not "%~4"=="" goto :usage_surplus
if not "%~3"=="" if /i not "%~3"=="--offline" goto :usage_surplus
if exist "%SYS_PATH%\env\python\python.exe" goto :apps_ready
if exist "%SYS_PATH%\env\apps-python\python.exe" goto :apps_ready
if /i "%~3"=="--offline" goto :apps_offline
"%SYS_PATH%\core\bootstrap.bat" --apps-only
:apps_offline
"%SYS_PATH%\core\bootstrap.bat" --apps-only --offline
:apps_ready
echo App manager is ready. Run engram apps.
exit /b 0

:cmd_media
:cmd_python
:cmd_pack
:cmd_isolation
:cmd_doctor
call :check_setup
if errorlevel 1 exit /b 1
goto :forward_command

:cmd_menu
if not "%~3"=="" goto :usage_surplus
if "%~2"=="" goto :menu_valid
for %%V in (status enable disable clean) do if /i "%~2"=="%%V" goto :menu_valid
set "ENGRAM_UNKNOWN_VERB=%~2"
call :say_unknown "Unknown menu command"
set "ENGRAM_SUGGEST_FROM=status,enable,disable,clean"
call :suggest_verb
echo Run 'engram menu --help' for available commands.
exit /b 2
:menu_valid
call :check_setup
if errorlevel 1 exit /b 1
goto :forward_command

:cmd_tidy
call :check_setup
if errorlevel 1 exit /b 1
goto :forward_command

:cmd_snapshots
call :check_setup
if errorlevel 1 exit /b 1
goto :forward_command

:cmd_repair
if "%_JOURNAL_ACTIVE%"=="1" goto :forward_command
call :check_setup
if errorlevel 1 exit /b 1
goto :forward_command

:cmd_relocate
if "%_JOURNAL_ACTIVE%"=="1" goto :forward_command
call :check_setup
if errorlevel 1 exit /b 1
goto :forward_command

:cmd_update
call :check_setup
if errorlevel 1 exit /b 1
goto :forward_command

:cmd_uninstall
call :check_setup
if errorlevel 1 exit /b 1
goto :forward_command

:cmd_backup
call :check_setup
if errorlevel 1 exit /b 1
goto :forward_command

:cmd_restore
call :check_setup
if errorlevel 1 exit /b 1
goto :forward_command

:cmd_reset
call :check_setup
if errorlevel 1 exit /b 1
goto :forward_command

:: ----------------------------------------------------------------------------
:: Interrupted-operation journal helpers (design section 9)
:: ----------------------------------------------------------------------------
:journal_active
set "_JOURNAL_ACTIVE=0"
set "_LASTN="
set "_TERMN="
if not exist "%SYS_PATH%\data\state\env-op.journal.jsonl" exit /b 0
if exist "%SYS_PATH%\env\python\python.exe" (
    "%SYS_PATH%\env\python\python.exe" -I -S -B -c "import sys; open(sys.argv[1], 'rb').read()" "%SYS_PATH%\data\state\env-op.journal.jsonl" 2>nul || set "_JOURNAL_ACTIVE=2"
)
if "%_JOURNAL_ACTIVE%"=="2" exit /b 0
for /f "tokens=1 delims=:" %%N in ('findstr /n /l /c:"\"event\":\"PHASE\"" "%SYS_PATH%\data\state\env-op.journal.jsonl"') do set "_LASTN=%%N"
if not defined _LASTN exit /b 0
for /f "tokens=1 delims=:" %%N in ('findstr /n /l /c:"\"name\":\"COMMITTED\"" /c:"\"name\":\"ROLLED_BACK\"" "%SYS_PATH%\data\state\env-op.journal.jsonl"') do set "_TERMN=%%N"
if not "%_LASTN%"=="%_TERMN%" set "_JOURNAL_ACTIVE=1"
exit /b 0

:journal_unreadable
echo [Error] Failed to read journal "%SYS_PATH%\data\state\env-op.journal.jsonl". The environment state is unknown.
echo         Another program holds the file. Try again after it releases the file.
if exist "%SYS_PATH%\env\python\python.exe" "%SYS_PATH%\env\python\python.exe" -I -S -B -c "import subprocess,sys; print(subprocess.list2cmdline(['engram', *sys.argv[1:]]))" %*
exit /b 14

:journal_blocked
echo [Error] An environment operation was interrupted; its journal is still open.
findstr /l /c:"\"kind\":\"file-exchange\"" "%SYS_PATH%\data\state\env-op.journal.jsonl" >nul
if not errorlevel 1 (
    echo         Run engram repair --rollback.
    exit /b 14
)
echo         For app files use engram apps recover resume or engram apps recover rollback.
echo         For other operations use:
echo           engram repair --resume      continue where it stopped
echo           engram repair --rollback    undo it
exit /b 14

:: ----------------------------------------------------------------------------
:: Retired Verbs Handlers
:: ----------------------------------------------------------------------------
:retired_install
echo [Notice] '%SUBCMD%' is retired. Use: engram
exit /b 2

:retired_status
echo [Notice] '%SUBCMD%' is retired. Use: engram doctor
exit /b 2

:retired_register
echo [Notice] '%SUBCMD%' is retired. Use: engram menu enable
exit /b 2

:retired_unregister
echo [Notice] '%SUBCMD%' is retired. Use: engram menu disable
exit /b 2

:retired_menu_cleanup
echo [Notice] '%SUBCMD%' is retired. Use: engram menu clean
exit /b 2

:retired_cleanup
echo [Notice] '%SUBCMD%' is retired. Use: engram tidy
exit /b 2

:retired_launch
echo [Notice] '%SUBCMD%' is retired. Use: engram open
exit /b 2

:: ----------------------------------------------------------------------------
:: Info Handlers
:: ----------------------------------------------------------------------------

:get_version
set "_ENGRAM_VER=unknown"
if exist "%SYS_PATH%\core\version.json" (
    set "ENGRAM_VERSION_FILE=%SYS_PATH%\core\version.json"
    if exist "%SYS_PATH%\env\python\python.exe" (
        for /f "usebackq delims=" %%v in (`"%SYS_PATH%\env\python\python.exe" -c "import json, os, sys; sys.stdout.write(json.load(open(os.environ['ENGRAM_VERSION_FILE'], encoding='utf-8')).get('version', 'unknown'))" 2^>nul`) do (
            set "_ENGRAM_VER=%%v"
        )
    )
    if "%_ENGRAM_VER%"=="unknown" (
        for /f "usebackq delims=" %%v in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "try { (Get-Content $env:ENGRAM_VERSION_FILE -Raw | ConvertFrom-Json).version } catch { 'unknown' }" 2^>nul`) do (
            set "_ENGRAM_VER=%%v"
        )
    )
    set "ENGRAM_VERSION_FILE="
)
if "%_ENGRAM_VER%"=="" set "_ENGRAM_VER=unknown"
exit /b 0

:show_version
if not "%~2"=="" goto :usage_surplus
call :get_version
echo Engram %_ENGRAM_VER% (Portable Dev Runtime)
exit /b 0

:show_version_help
call :print_help_file version
exit /b 0

:show_open_help
call :print_help_file open
exit /b 0

:show_help
if /i "%SUBCMD%"=="help" goto :help_index_valid
if not "%~2"=="" goto :usage_surplus
:help_index_valid
call :get_version
echo ===============================================================================
echo   Engram %_ENGRAM_VER% - Portable Dev Runtime
echo   Repository: https://github.com/greatgc-flow/Engram
echo ===============================================================================
echo.
call :print_help_file index
exit /b 0

:usage_surplus
echo [Error] Surplus operands are not accepted.
echo Run 'engram help' for usage.
exit /b 2
