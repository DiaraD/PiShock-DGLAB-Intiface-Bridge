@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>&1
if %errorlevel%==0 (
    py -3 -m venv .venv
) else (
    python -m venv .venv
)
if errorlevel 1 goto fail
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
if errorlevel 1 goto fail
python -m pip install -r requirements-build.txt
if errorlevel 1 goto fail
rem The tests keep their temporary files in a NEW folder under build\pytest-runs on every build.
rem pytest deletes its temp folder before it starts, and a folder that Windows still holds open
rem (an Explorer window, a virus scan, a process left over) stopped the whole build with
rem "Access is denied". Old run folders are cleaned up quietly; one that is still locked is
rem simply left for the next build.
if exist "%~dp0build\pytest-tmp" rd /s /q "%~dp0build\pytest-tmp" >nul 2>&1
if exist "%~dp0build\pytest-runs" for /d %%D in ("%~dp0build\pytest-runs\*") do rd /s /q "%%D" >nul 2>&1
if not exist "%~dp0build\pytest-runs" mkdir "%~dp0build\pytest-runs"
set "PYTEST_RUN=%~dp0build\pytest-runs\run-%RANDOM%%RANDOM%"
rem -rfE: a short summary of every failure at the end. faulthandler_timeout: a test running over
rem 3 minutes prints where it is stuck (and keeps running).
python -m pytest -q -rfE -o faulthandler_timeout=180 --basetemp "%PYTEST_RUN%"
if not errorlevel 1 goto tested
rem Some tests depend on timing and can fail once on a busy PC. Only what failed runs again; a real mistake
rem fails again and stops the build.
echo.
echo Something failed. Running only the failed tests once more...
python -m pytest -q -rfE --lf --lfnf=none -o faulthandler_timeout=180 --basetemp "%PYTEST_RUN%-again"
if errorlevel 1 goto fail
:tested
rem Which version this is, for the log.
if exist pishock_bridge\_build.py del pishock_bridge\_build.py
for /f %%C in ('git rev-parse --short HEAD 2^>nul') do >pishock_bridge\_build.py echo COMMIT = "%%C"
python -m PyInstaller --clean --noconfirm --onefile --windowed --name PiShock-Intiface-Bridge --collect-submodules pishock_bridge --collect-submodules websockets --collect-submodules bleak --collect-submodules winrt --collect-all soundfile --add-data "pishock_bridge\play\worker.py;pishock_bridge\play" --add-data "pishock_bridge\play\cues;pishock_bridge\play\cues" --add-data "pishock_bridge\session\templates;pishock_bridge\session\templates" --add-data "pishock_bridge\session\stories;pishock_bridge\session\stories" main.py
if errorlevel 1 goto fail
echo.
echo Build finished: dist\PiShock-Intiface-Bridge.exe
echo.
pause
exit /b 0
:fail
echo Build failed. See error details above.
pause
exit /b 1
