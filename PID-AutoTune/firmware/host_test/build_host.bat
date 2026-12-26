@echo off
rem Build host test programs with MSVC:
rem   build\ptp1_host.exe               firmware/common core (simulated first-order plant)
rem   build\stm32_motor_speed_host.exe  firmware/stm32/stm32_motor_ptp1.c, speed mode, simulated motor + encoder
rem   build\stm32_motor_pos_host.exe    same file, position mode
rem Requires Visual Studio with "Desktop development with C++". Set VSDEV to your VS folder if different.
setlocal
if "%VSDEV%"=="" set "VSDEV=C:\ruan jian\Visual Studio\Community"
set "PATH=%PATH%;C:\Program Files (x86)\Microsoft Visual Studio\Installer"
call "%VSDEV%\VC\Auxiliary\Build\vcvars64.bat" >nul
if errorlevel 1 exit /b 1
cd /d "%~dp0"
if not exist build mkdir build
set "CFL=/nologo /W4 /O2 /utf-8 /D_CRT_SECURE_NO_WARNINGS /I..\common"
cl %CFL% /Fe"build\ptp1_host.exe" /Fo"build\\" ptp1_host.c ..\common\pid_ctl.c ..\common\ptp1.c
if errorlevel 1 exit /b 1
if not exist build\spd mkdir build\spd
cl %CFL% /DMOTOR_MODE=0 /Fe"build\stm32_motor_speed_host.exe" /Fo"build\spd\\" stm32_motor_host.c ..\common\pid_ctl.c ..\common\ptp1.c
if errorlevel 1 exit /b 1
if not exist build\pos mkdir build\pos
cl %CFL% /DMOTOR_MODE=1 /Fe"build\stm32_motor_pos_host.exe" /Fo"build\pos\\" stm32_motor_host.c ..\common\pid_ctl.c ..\common\ptp1.c
exit /b %errorlevel%
