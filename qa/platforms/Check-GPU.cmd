@echo off
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%~dp0Test-LocaluneGPU.ps1" -RunInference
set "result=%ERRORLEVEL%"
pause
exit /b %result%
