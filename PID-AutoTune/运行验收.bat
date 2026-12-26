@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
python toolscceptance.py
echo 报告已写入 reportscceptance_latest.md
pause
