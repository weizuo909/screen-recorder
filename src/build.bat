@echo off
chcp 65001 >nul
setlocal EnableExtensions
set "PY=python"
cd /d "%~dp0"

rem Prefer Python deploy script (handles stamped core update safely)
"%PY%" -u "%~dp0build_deploy.py"
if errorlevel 1 goto :err
exit /b 0

:err
echo BUILD FAILED
exit /b 1
