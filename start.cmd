@echo off
chcp 65001 >nul
title PhotoLooks
set PYTHONUTF8=1
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto run
echo First run: installing packages. This can take a few minutes.
uv sync --no-dev
if errorlevel 1 goto failed
:run
".venv\Scripts\python.exe" -m photolooks.cli serve
pause
exit /b
:failed
echo Install failed. Please install uv first: https://docs.astral.sh/uv/
pause
exit /b 1
