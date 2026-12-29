@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo [1/2] 更新系統的 Python 套件
python -m pip install -U -r requirements.txt
if exist .venv\Scripts\python.exe (
  echo [2/2] 更新 .venv 套件
  .venv\Scripts\python.exe -m pip install -U -r requirements.txt
)
echo.
echo 完成。上面如果有紅色錯誤請截圖。
pause
