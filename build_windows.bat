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
python -m pytest -q
if errorlevel 1 goto fail
python -m PyInstaller --clean --noconfirm --onefile --windowed --name PiShock-Intiface-Bridge --collect-submodules pishock_bridge --collect-submodules websockets --collect-submodules bleak --collect-submodules winrt --collect-all soundfile --add-data "pishock_bridge\play\worker.py;pishock_bridge\play" --add-data "pishock_bridge\play\cues;pishock_bridge\play\cues" --add-data "pishock_bridge\session\templates;pishock_bridge\session\templates" main.py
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
