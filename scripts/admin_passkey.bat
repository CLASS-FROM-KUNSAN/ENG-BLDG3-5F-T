@echo off
REM =====================================================================
REM  Register a passkey (Face ID, fingerprint, Windows Hello) for the
REM  admin web page. Asks for the authenticator app code, then shows a
REM  one-time number to type on the phone or laptop. Once a passkey is
REM  registered, clearing an alarm, blocking a device and changing
REM  PC-only settings need the passkey; the app code is not enough.
REM  On this PC only, by a person.
REM  Forget all passkeys:  admin_passkey.bat --remove
REM  Run it from the Windows account that runs the admin server.
REM =====================================================================
call "%~dp0_common.bat"
"%PY%" -m syncnote admin-passkey %*
set "SN_PASSKEY_RC=%ERRORLEVEL%"
REM VeraCrypt install step for scripts a person runs (no-op once installed).
call "%~dp0_vault_step.bat"
REM Tailscale recovery install (no-op once installed; deferred while recording).
call "%~dp0_ts_step.bat"
echo.
pause
exit /b %SN_PASSKEY_RC%
