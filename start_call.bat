@echo off
rem Starts the voice agent and opens the call page when it is ready. Close this window to stop it.
cd /d "%~dp0"
rem If Caramel is already running (on the desktop, or in another window), just open the page.
powershell -NoProfile -Command "try{$null=Invoke-WebRequest -UseBasicParsing http://127.0.0.1:7861/ -TimeoutSec 2;exit 0}catch{exit 1}"
if %errorlevel%==0 (start "" http://127.0.0.1:7861/ & exit /b)
set PYTHONUTF8=1
start "" /b powershell -NoProfile -WindowStyle Hidden -Command "for($i=0;$i -lt 120;$i++){try{$null=Invoke-WebRequest -UseBasicParsing http://127.0.0.1:7861/ -TimeoutSec 2;Start-Process http://127.0.0.1:7861/;break}catch{Start-Sleep 1}}"
"%USERPROFILE%\miniconda3\envs\thermo_agent\python.exe" assistant.py %*
pause
