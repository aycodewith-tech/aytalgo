@echo off
REM AYTalgo — Windows launcher (double-click)
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 AYTalgo.py %*
) else (
  python AYTalgo.py %*
)
pause
