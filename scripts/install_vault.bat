@echo off
REM Install VeraCrypt, used for encrypted containers when recordings overflow to
REM another drive (src/syncnote/vault.py). Separate from recording on purpose, so
REM recording never triggers an install. Downloads the official signed MSI and
REM installs it silently; elevates via UAC if this window is not admin. Does nothing
REM if VeraCrypt is already present. Run this once per classroom PC during setup.
call "%~dp0_common.bat"
"%PY%" -m syncnote.vault --install
echo.
pause
