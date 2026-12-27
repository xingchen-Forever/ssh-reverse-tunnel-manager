@echo off
call "%~dp0sshtm.bat" status %*
exit /b %ERRORLEVEL%
