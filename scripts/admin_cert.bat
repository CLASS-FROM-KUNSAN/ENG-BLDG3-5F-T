@echo off
REM =====================================================================
REM  Register an e-mail address and issue this PC's certificate, so that
REM  the settings that only this PC may change can also be changed on the
REM  admin web page. The web asks for all three: the code sent by e-mail,
REM  the certificate file (locked with a passphrase) and the
REM  authenticator app code.
REM  On this PC only, by a person. Needs the authenticator app first.
REM  Undo it:  admin_cert.bat --remove
REM  Run it from the Windows account that runs the admin server.
REM =====================================================================
call "%~dp0_common.bat"
"%PY%" -m syncnote admin-cert %*
set "SN_CERT_RC=%ERRORLEVEL%"
REM VeraCrypt install step for scripts a person runs (no-op once installed).
call "%~dp0_vault_step.bat"
REM Tailscale recovery install (no-op once installed; deferred while recording).
call "%~dp0_ts_step.bat"
echo.
pause
exit /b %SN_CERT_RC%
