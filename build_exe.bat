@echo off
:: ============================================================
::  build_exe.bat  —  Packages rssi_logger.py into a Windows
::  standalone .exe using PyInstaller.
::
::  Requirements:
::    pip install pyinstaller pyserial folium
:: ============================================================

echo.
echo  ========================================
echo    RSSI Logger  —  EXE Build Script
echo  ========================================
echo.

:: Check Python
python --version >NUL 2>&1
IF %ERRORLEVEL% NEQ 0 (
    echo  [ERROR] Python not found in PATH. Install Python 3.9+ first.
    pause & exit /b 1
)

:: Install deps
echo  [1/3] Installing dependencies...
pip install pyserial folium pyinstaller --quiet

:: Build
echo  [2/3] Building EXE (this takes ~60 seconds)...
pyinstaller ^
    --onefile ^
    --windowed ^
    --name "RSSI_Logger" ^
    --icon NONE ^
    --add-data "rssi_logger.py;." ^
    rssi_logger.py

IF %ERRORLEVEL% NEQ 0 (
    echo  [ERROR] Build failed. See output above.
    pause & exit /b 1
)

echo  [3/3] Done!
echo.
echo  Your EXE is at:  dist\RSSI_Logger.exe
echo.
pause
