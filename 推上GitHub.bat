@echo off
chcp 65001 >nul
cd /d "%~dp0"
where git >nul 2>nul || (echo 還沒安裝 Git。到 https://git-scm.com/download/win 安裝後再執行一次。& pause & exit /b 1)
if not exist .gitignore (echo 找不到 .gitignore,為了避免把金鑰推上去,先停下來。& pause & exit /b 1)
if not exist .git git init -b main
git config user.name >nul || git config user.name "kao-owner"
git config user.email >nul || git config user.email "kao-owner@users.noreply.github.com"
git add -A
git ls-files --error-unmatch .env >nul 2>nul && (echo .env 被加進版本管理了,停止。& pause & exit /b 1)
git ls-files --error-unmatch cloud.env >nul 2>nul && (echo cloud.env 被加進版本管理了,停止。& pause & exit /b 1)
git diff --cached --quiet || git commit -m "update %date% %time:~0,5%"
git remote get-url origin >nul 2>nul && goto push
echo.
echo 先到 https://github.com/new 建一個 Private 的空白儲存庫(不要勾 README)。
set "URL="
set /p URL=把儲存庫網址貼在這裡(直接按 Enter 就只存在本機):
if not defined URL goto done
git remote add origin "%URL%"
:push
git push -u origin main || echo 推送失敗,把上面的訊息截圖給我。
:done
echo.
git log --oneline -n 5
pause
