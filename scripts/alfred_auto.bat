@echo off
REM Alfred camera without a window: at class time only while the lecture
REM recorder is not running, and in [alfred] auto_hours. Task Scheduler starts it at log on (AlfredAuto).
REM Try it now for one minute:  alfred_auto.bat --minutes 1
call "%~dp0_common.bat"
"%PY%" -m syncnote.alfred auto %*
call "%~dp0_ts_step.bat" --unattended & call exit /b %%SN_TS_RC%%
