# 固件构建检查（2026-10-20 19:45）

只表示能在本机工具链上编译/链接通过；**没有烧录到实物、没有在开发板上运行**。主机版 ptp1_host.exe 会被测试用例真正运行。

| 目标 | 结果 | 耗时s | 资源/产物 | 本项目代码警告 |
|---|---|---|---|---|
| 主机版固件（MSVC，可运行：C 核心 + STM32 电机固件速度/位置） | 通过 | 3.2 | ptp1_host.exe、stm32_motor_speed_host.exe、stm32_motor_pos_host.exe | 0 |
| mspm0g3507（LP-MSPM0G3507） | 通过 | 0.8 | FLASH 17216/131072 字节；SRAM 1028/32768 字节 | 0 |
| Arduino UNO（AVR） | 通过 | 4.0 | Sketch uses 10016 bytes (31%) of program storage space. Maximum is 32256 bytes.；Global variables use 716 bytes (34%) of dynamic memory, leaving 1332 bytes for local variables. Maximum is 2048 bytes. | 0 |
| ESP32 Dev Module | 通过 | 28.0 | Sketch uses 289312 bytes (22%) of program storage space. Maximum is 1310720 bytes.；Global variables use 22420 bytes (6%) of dynamic memory, leaving 305260 bytes for local variables. Maximum is 327680 bytes. | 0 |
| STM32（Cortex-M4F）：C 核心 + 通用接入层 + 电机固件 | 通过 | — | 以最小 HAL 替身编译（不链接）；电机固件另在电脑上以电机/编码器模型运行测试。真实 HAL 工程本机未编译（无 arm-none-eabi-gcc 与 HAL 库） | 0 |
| 江协 PID 套件 STM32F103C8（Keil ARMCC 5.06，firmware/jiangxie_f103_ptp1） | 通过 | 2.2 | ；".\Objects\Project.axf" - 0 Error(s), 0 Warning(s). | 0 |
