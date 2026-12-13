@echo off
call "%~dp0_common.bat"
REM VeraCrypt install step for scripts a person runs (no-op once installed).
call "%~dp0_vault_step.bat"
"%PY%" -m syncnote record schedule --show
echo.
pause
