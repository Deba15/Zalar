@echo off
rem Zalar exe build: dist\Zalar\ mappa (Zalar.exe, zalar-cli.exe, ZalarShell.dll, msix\) + dist\Zalar-<verzio>-win64.zip
rem Kell hozza: Python (requirements.txt), Rust (rustup, x86_64-pc-windows-gnu)
cd /d "%~dp0.."
set PATH=%USERPROFILE%\.cargo\bin;%PATH%
python -m pip install --user -r requirements.txt pyinstaller || goto :error
python build\make_icon.py || goto :error
pushd shellext
cargo build --release || (popd & goto :error)
popd
if exist dist rmdir /s /q dist
python -m PyInstaller build\zalar.spec --workpath build\_work --distpath dist -y || goto :error
python build\finish.py || goto :error
rem Telepítő (Inno Setup 6): dist\ZalarSetup-<verzio>.exe
for /f %%v in ('python -c "import zalar;print(zalar.__version__)"') do set VER=%%v
set ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe
if not exist "%ISCC%" set ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe
if not exist "%ISCC%" (echo Inno Setup 6 nem talalhato, a telepito kimarad & exit /b 0)
set THUMB=
if exist build\_work\cert_thumb.txt set /p THUMB=<build\_work\cert_thumb.txt
"%ISCC%" /Q /DMyAppVersion=%VER% /DCertThumb=%THUMB% build\installer\zalar.iss || goto :error
echo Kesz: dist\ZalarSetup-%VER%.exe
exit /b 0
:error
echo BUILD HIBA
exit /b 1
