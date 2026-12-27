@echo off
rem Start the sshtm desktop app.
rem Pure ASCII + CRLF: cmd.exe parses it identically under code page 936 or 65001.
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" -m sshtm.gui %*
    exit /b 0
)
pyw -3 -m sshtm.gui %*
