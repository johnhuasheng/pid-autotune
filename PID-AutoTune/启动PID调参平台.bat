@echo off
chcp 65001 >nul
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo 未找到 Python。请安装 Python 3.10 或更高版本，并勾选 Add to PATH。
  pause
  exit /b 1
)
echo 正在启动 PID-AutoTune（仅本机 127.0.0.1 可访问）……
echo 关闭方法：网页右上角“关闭服务”，或在本窗口按 Ctrl+C。
python server.py %*
pause
