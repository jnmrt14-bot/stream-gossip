@echo off
rem Runs scripts\clip.ps1 without changing the PowerShell execution policy.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\clip.ps1" %*
exit /b %ERRORLEVEL%
