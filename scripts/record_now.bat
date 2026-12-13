@echo off
REM =====================================================================
REM  Start recording right now.
REM  Closing this window or pressing Ctrl+C finishes the file safely.
REM  A desktop shortcut to this file is handy.
REM =====================================================================
call "%~dp0_common.bat"
REM VeraCrypt install step for scripts a person runs (no-op once installed).
call "%~dp0_vault_step.bat"
call "%~dp0_say.bat" rn_start
echo.
"%PY%" -m syncnote record start %*
echo.
pause
