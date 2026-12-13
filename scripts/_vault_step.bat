@echo off
REM =====================================================================
REM  VeraCrypt install step for EVERY script a person runs by hand
REM  (user decision 2026-12-13). "call" it right after _common.bat.
REM  It opens the REAL VeraCrypt setup wizard and drives it with Windows
REM  UI Automation (python -m syncnote.vault --install ->
REM  scripts\vault_wizard_install.ps1). No msiexec /qn.
REM  - Instant no-op when VeraCrypt is already installed.
REM  - Never fails the calling script (UAC declined -> it just goes on).
REM  - Once per console session (SN_VAULT_TRIED), so nested scripts
REM    (setup.bat -> install_ffmpeg.bat) do not ask twice.
REM  - SN_VAULT_SKIP=1 turns it off.
REM  NOT for Task Scheduler scripts: nobody is there to approve UAC.
REM =====================================================================
if exist "%ProgramFiles%\VeraCrypt\VeraCrypt.exe" goto :sn_reaper
if defined ProgramW6432 if exist "%ProgramW6432%\VeraCrypt\VeraCrypt.exe" goto :sn_reaper
if "%SN_VAULT_SKIP%"=="1" exit /b 0
if defined SN_VAULT_TRIED exit /b 0
set "SN_VAULT_TRIED=1"
if not defined PY exit /b 0
if /i "%PY%"=="%~dp0_no_python.bat" exit /b 0
echo.
call "%~dp0_say.bat" vault_install
"%PY%" -m syncnote.vault --install
REM 3 = a live recording/stream holds the capture lock: deferred, not failed.
if errorlevel 3 (
    call "%~dp0_say.bat" vault_install_deferred
) else if errorlevel 1 (
    call "%~dp0_say.bat" vault_install_failed
)
echo.
exit /b 0

:sn_reaper
REM VeraCrypt is installed. Make sure the SYSTEM task that kills orphaned
REM VeraCrypt error dialogs exists (scriptsault_reaper_task.ps1). VeraCrypt
REM memory protection stops normal users from killing them. One query when
REM present; registers once (UAC) when missing. Never fails the caller.
schtasks /query /tn "\Sync Note\VaultReaper" >nul 2>&1
if not errorlevel 1 exit /b 0
if "%SN_VAULT_SKIP%"=="1" exit /b 0
if defined SN_REAPER_TRIED exit /b 0
set "SN_REAPER_TRIED=1"
if not defined SN_PS set "SN_PS=powershell"
call "%~dp0_say.bat" vault_reaper
"%SN_PS%" -NoProfile -ExecutionPolicy Bypass -File "%~dp0vault_reaper_task.ps1"
exit /b 0
