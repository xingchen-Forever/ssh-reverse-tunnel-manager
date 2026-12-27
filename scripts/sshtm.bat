@echo off
rem sshtm wrapper for Windows cmd.exe.
rem Usage: scripts\sshtm.bat status      (all arguments are passed through)
setlocal
set "ROOT=%~dp0.."
if exist "%ROOT%\.venv\Scripts\sshtm.exe" (
  "%ROOT%\.venv\Scripts\sshtm.exe" %*
) else (
  py -3 -m sshtm %*
)
exit /b %ERRORLEVEL%
