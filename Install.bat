@echo off
title Solar Scorecard for EG4 - install
if not exist "%~dp0installer\install.ps1" (
  echo.
  echo Windows is running this from inside the ZIP file.
  echo Close this window, right-click the ZIP, choose "Extract All", then run Install.bat from the new folder.
  echo.
  pause
  exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0installer\install.ps1" %*
if errorlevel 1 (
  echo.
  echo The install did not finish. The message above says why. Running Install.bat again is safe.
  pause
)
