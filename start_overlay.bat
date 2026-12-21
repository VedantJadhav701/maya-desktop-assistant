@echo off
rem Starts Caramel on your desktop, with no console window. Double-tap Ctrl to talk to it.
rem It also serves the call and podcast page. To stop it, right-click the caramel chip and choose Quit Caramel.
cd /d "%~dp0"
start "" "%USERPROFILE%\miniconda3\envs\thermo_agent\pythonw.exe" overlay.py %*
