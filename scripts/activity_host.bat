@echo off
REM =====================================================================
REM  Native-messaging host launcher, started by the browser extension.
REM  stdout carries protocol frames only: print NOTHING (so it does not call
REM  _common.bat, which switches the code page). Registered by
REM  scripts\register_host.ps1.
REM =====================================================================
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PYTHONDONTWRITEBYTECODE=1"
set "REPO=%~dp0.."
set "PYTHONPATH=%REPO%\src"
if exist "%REPO%\config.toml" set "SYNCNOTE_CONFIG=%REPO%\config.toml"
REM Execution policy check like every other script (_common.bat), but silent
REM and with stdin closed: stdin/stdout carry the browser protocol.
REM PSModulePath emptied for the call only (see _common.bat).
set "SN_PSMP=%PSModulePath%"
set "PSModulePath="
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%~dp0exec_policy.ps1" <nul >nul 2>&1
set "PSModulePath=%SN_PSMP%"
set "SN_PSMP="
REM Python only via _find_python.bat (prints nothing). Rule: docs/SETUP.md
call "%~dp0_find_python.bat"
REM Self-heal a broken venv SILENTLY (stdout carries the native-messaging protocol):
REM same condition as _common.bat SN_HEAL, but all output to nul. Without this the
REM activity host alone never recovers when the system Python was removed.
set "SN_HEAL="
if exist "%REPO%\.venv\Scripts\python.exe" set "SN_HEAL=1"
if exist "%REPO%\.python\python\python.exe" set "SN_HEAL=1"
if exist "%LOCALAPPDATA%\sync-note\runtime\.venv\Scripts\python.exe" set "SN_HEAL=1"
if exist "%LOCALAPPDATA%\sync-note\runtime\.python\python\python.exe" set "SN_HEAL=1"
if exist "%REPO%\config.toml" set "SN_HEAL=1"
if defined SN_HEAL if /i not "%PY%"=="%REPO%\.venv\Scripts\python.exe" if /i not "%PY%"=="%LOCALAPPDATA%\sync-note\runtime\.venv\Scripts\python.exe" (
    "%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0repair_env.ps1" -Repo "%REPO%" <nul >nul 2>&1
    call "%~dp0_find_python.bat"
)
set "SN_HEAL="
if not defined PY exit /b 9009
"%PY%" -m syncnote.activity.native_host
