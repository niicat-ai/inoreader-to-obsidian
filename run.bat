@echo off
chcp 65001 > nul
cd /d "%~dp0"

echo ========================================
echo Inoreader → Obsidian 記事自動要約
echo ========================================
echo.

REM 仮想環境があれば有効化
if exist "venv\Scripts\activate.bat" (
    call venv\Scripts\activate.bat
)

python main.py

echo.
echo ========================================
echo 処理完了
echo ========================================
pause
