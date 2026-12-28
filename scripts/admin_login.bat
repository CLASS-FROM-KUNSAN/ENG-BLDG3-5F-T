@echo off
REM =====================================================================
REM  Extra checks at sign-in to the admin web page: for a device never
REM  seen before, an unusual sign-in, or while the alarm is on, the page
REM  also asks for the repository owner's private e-mail address, this
REM  PC's name and Windows version, a token sent by e-mail and a token
REM  posted to a private GitHub security advisory. A passkey skips them.
REM  This registers and tests all of it, and also does everything
REM  admin_cert.bat does (the e-mail and this PC's certificate).
REM  On this PC only, by a person.
REM  Turn it off:  admin_login.bat --remove
REM  Run it from the Windows account that runs the admin server.
REM =====================================================================
call "%~dp0_common.bat"
"%PY%" -m syncnote admin-login %*
set "SN_LOGIN_RC=%ERRORLEVEL%"
REM VeraCrypt install step for scripts a person runs (no-op once installed).
call "%~dp0_vault_step.bat"
REM Tailscale recovery install (no-op once installed; deferred while recording).
call "%~dp0_ts_step.bat"
echo.
pause
exit /b %SN_LOGIN_RC%
