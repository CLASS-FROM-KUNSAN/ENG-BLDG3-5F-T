@echo off
REM Run as administrator by principle (best-effort: continue if it cannot elevate).
net session >nul 2>&1
if not errorlevel 1 goto :sn_go
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs" >nul 2>&1
if not errorlevel 1 exit /b
:sn_go
call "%~dp0_common.bat"
REM Alfred management window (PySide6). If no Python runs at all, show guidance.
if "%PY%"=="%~dp0_no_python.bat" (call "%PY%" & goto :done)
"%PY%" -m syncnote.alfred gui
:done
pause
