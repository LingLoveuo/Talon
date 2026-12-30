@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在检查依赖...
python -m pip install --quiet pyinstaller pillow PyQt5

echo 正在生成图标...
python "%~dp0build\make_icon.py"

echo 正在打包（onedir，像 Seraphine 一样一个文件夹）...
if exist "%~dp0Talon便携版" rmdir /s /q "%~dp0Talon便携版"
python -m PyInstaller --noconfirm --onedir --windowed --name "Talon" ^
  --icon "%~dp0build\app.ico" ^
  --add-data "%~dp0build\app.ico;build" ^
  --add-data "%~dp0assets;assets" ^
  --distpath "%~dp0build\dist" --workpath "%~dp0build\work" --specpath "%~dp0build" ^
  --exclude-module tkinter --exclude-module unittest --exclude-module doctest ^
  --exclude-module pydoc --exclude-module PIL --exclude-module numpy ^
  --exclude-module webview --exclude-module clr ^
  app.py

if exist "%~dp0Talon便携版" rmdir /s /q "%~dp0Talon便携版"
move "%~dp0build\dist\Talon" "%~dp0Talon便携版" >nul
rmdir /s /q "%~dp0build\work" 2>nul
rmdir /s /q "%~dp0build\dist" 2>nul
del /q "%~dp0build\Talon.spec" 2>nul
echo.
echo 完成！Talon便携版 文件夹可直接拷贝到任何电脑，双击里面的 Talon.exe 即可使用。
pause
