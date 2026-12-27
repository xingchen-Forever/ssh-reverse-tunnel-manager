@echo off
rem Convenience launchers for the default config in this project directory (sshtm.toml).
rem Run from cmd.exe: scripts\start.bat | scripts\status.bat | scripts\stop.bat | scripts\restart.bat
setlocal
set "HERE=%~dp0"
call "%HERE%sshtm.bat" start %*
exit /b %ERRORLEVEL%
