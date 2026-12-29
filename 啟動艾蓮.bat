@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist cloud.env (
  copy cloud.env.example cloud.env >nul
  echo 第一次使用:在記事本填好艾蓮的權杖和金鑰,存檔後關掉記事本。
  start /wait notepad cloud.env
)
set ENV_FILE=cloud.env
set BOT_PROFILE=ellen
set CLOUD_MODE=1
set DATA_SUBDIR=data/ellen
set PYTHONUTF8=1
echo 艾蓮啟動中。關掉這個視窗她就下線。
python main.py
pause
