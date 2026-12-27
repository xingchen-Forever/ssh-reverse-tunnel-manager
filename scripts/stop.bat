@echo off
call "%~dp0sshtm.bat" stop %*
exit /b %ERRORLEVEL%
