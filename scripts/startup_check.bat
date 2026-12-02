@echo off
rem MetaTest startup self-check (double-click friendly).
rem Exit codes: 0 passed, 3 test failures, 2 environment problem.
setlocal
chcp 65001 >nul
cd /d "%~dp0.."

set "PY="
if exist "D:\Python\python.exe" set "PY=D:\Python\python.exe"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  where py >nul 2>nul && set "PY=py -3"
)
if not defined PY (
  echo [precheck] No Python interpreter found. Install Python 3.10+ first.
  pause
  exit /b 2
)

%PY% "scripts\startup_check.py" %*
set "RC=%ERRORLEVEL%"
echo.
if "%RC%"=="0" (echo [precheck] PASSED) else (echo [precheck] NOT PASSED ^(exit %RC%^))
if "%~1"=="" pause
exit /b %RC%
