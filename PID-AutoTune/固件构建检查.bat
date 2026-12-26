@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
python toolsirmware_build.py
echo 结果见 reportsirmware_build_latest.md
pause
