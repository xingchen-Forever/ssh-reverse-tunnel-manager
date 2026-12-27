@echo off
call "%~dp0sshtm.bat" restart %*
exit /b %ERRORLEVEL%
