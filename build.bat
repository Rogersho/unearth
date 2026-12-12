@echo off
rem Builds dist\Unearth\Unearth.exe and the installer dist\installer\Unearth-Setup-<version>.exe
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  python -m venv .venv && .venv\Scripts\python -m pip install -r requirements.txt
)
.venv\Scripts\python -m pip install -q pyinstaller || goto :fail
.venv\Scripts\python packaging\make_icon.py || goto :fail
.venv\Scripts\pyinstaller packaging\unearth.spec --noconfirm --distpath dist --workpath build\work || goto :fail
set ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe
if not exist "%ISCC%" set ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe
if not exist "%ISCC%" (
  echo Inno Setup not found. Install it with:  winget install JRSoftware.InnoSetup
  echo The app itself is ready in dist\Unearth\
  exit /b 1
)
"%ISCC%" packaging\installer.iss || goto :fail
echo.
echo Done:  dist\installer\  and  dist\Unearth\Unearth.exe
exit /b 0
:fail
echo Build failed.
exit /b 1
