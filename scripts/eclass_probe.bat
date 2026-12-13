@echo off
REM Run this when the eClass page layout changed and collecting fails.
REM A browser window opens; results go to <data>\state\probe.
call "%~dp0_common.bat"
REM VeraCrypt install step for scripts a person runs (no-op once installed).
call "%~dp0_vault_step.bat"
"%PY%" -m syncnote eclass probe --no-headless %*
echo.
pause
