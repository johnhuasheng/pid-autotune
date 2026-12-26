# PID-AutoTune 本地 PID 仿真 · 自动整定 · 实验管理平台

一个在 Windows 本地运行的中文 PID 调参工具：选对象/赛题模板 → 手调或一键自动整定 → 用未参与搜索的工况验证 → 导出到单片机/PLC/MATLAB。
仅依赖 Python 3.10+ 标准库（连接真实串口时可选 `pyserial`），界面在浏览器中打开，服务只监听 `127.0.0.1`。

> 所有模板都是**简化仿真模型**。仿真里调好的参数是起点，不能不经验证直接下发到真实设备。没有实物测试记录的功能一律标注“仅仿真/未验证”。

## 启动与关闭

- 双击 `启动PID调参平台.bat`（会自动打开浏览器 http://127.0.0.1:8765/）。
- 或命令行：`python server.py`（`--port 9000` 换端口，`--no-browser` 不自动开浏览器）。
- 关闭：网页右上角“关闭服务”，或在命令行窗口按 `Ctrl+C`。
- 测试：双击 `运行测试.bat`（78 项，含直接运行固件 C 代码、STM32 电机固件、以及与江协课程代码逐步比对的用例）；验收：双击 `运行验收.bat`（用资料包独立评测器复核，报告写入 `reports/`）。
- 固件构建检查：`python tools/firmware_build.py`（MSVC 主机版、MSPM0 SysConfig+TI Clang、arduino-cli UNO/ESP32、STM32 核心），结果写入 `reports/firmware_build_latest.md`。

## 能做什么

| 页面 | 功能 |
|---|---|
| 场景与赛题 | 50 个模板（含 11 个对应江协 PID 课程的 JX 模板 + 1 个已实物验证的 PTP-1 固件模板 JXFW）：12 个独立基准、11 个工程/生活/教学模板、12 个竞赛赛题模板（含赛题判据）；资料包 36 个场景 + 5 个新增场景的实现状态 |
| 调参工作台 | 改对象参数、实验设置、控制器约定（结构/方向/限幅/变化率/抗饱和/微分位置/设定值权重/误差死区）、多段目标/扰动/参数突变/传感器（延迟、帧率、量化）；对数滑块手调，改参自动重算；曲线、指标、分段指标、诊断建议、赛题判据逐项打勾；串级双环 |
| 自动整定 | 7 种目标（均衡/快速/无超调/平滑/抗扰/IAE/赛题判据优先），硬约束与目标分开设置，预算/时间上限/随时停止，参数锁定，鲁棒多工况，三种信息模式（黑箱/允许辨识实验/白箱）；先内后外整定串级 |
| 鲁棒性/频域 | 种子 0/17/42、时间常数 ±20%、增益 ±15%、噪声加大、额外滞后的固定验证集；线性化后的增益裕度、相位裕度、Ms 与伯德图 |
| 辨识实验 | 在对象上真实运行继电反馈（偏置自适应）或开环阶跃，得到 Ku/Pu 或 FOPDT/积分模型，给出 ZN、Cohen-Coon、CHR、AMIGO、SIMC、IMC、Tyreus-Luyben 等规则参数并一键试用 |
| 数据分析 CSV | 导入设备记录（兼容原项目 `timestamp_ms,setpoint,input,pwm` 格式）：检查缺失/非数值/倒序/重复/间隔异常（不插值），计算指标并诊断；有输入列时辨识 FOPDT/SOPDT/IPDT（保留 30% 做验证），给出建议并可在辨识模型上继续仿真 |
| **一键全自动整定** | 接任何 PTP-1 设备（电机、温控、风扇、液位……），**不需要模板、不需要初值**：只填执行器输出范围和测量安全范围。自动完成静止观测（周期/噪声/量化）→ 自适应开环阶跃（稳定或接近安全边界即停）→ 辨识一阶+滞后或积分模型 → 生成实验配置、用模型挑保守初值和规则种子 → 设备在环整定（默认平稳优先）→ 复测验证 → 写入并读回核对。反作用对象、单向执行器的积分对象、开环不稳定对象会明确拒绝并说明原因 |
| 设备接入 | PTP-1 串口协议（写入→ACK→GET 读回校验）；兼容 llm-pid-tuner 参考固件；只读监视；协议自检；虚拟设备 / 主机版 C 固件 / 真实串口三种连接；设备阶跃实验（可叠加仿真对比）和设备在环整定；真实设备需安全确认与有限安全范围 |
| 固件 | `firmware/`：同一份 C 核心（控制器 + 协议）+ Arduino UNO/ESP32、LP-MSPM0G3507、STM32 HAL 接入层；默认板载仿真对象，先验证链路再接实物；见 `docs/实物接入指南.md` |
| 代码导出 | C（STM32 等）、Arduino（含协议）、Python、MATLAB/Simulink；并联/标准 Kc·Ti·Td/串联/预乘采样周期/增量式/Simulink P·I·D·N 换算表 |
| 实验记录 | 每次实验独立编号，保存配置、参数、曲线、指标、种子、软件与算法版本；勾选对比（提示是否同一配置口径）；导出 JSON/CSV |
| AI 协作 | 给 Claude Code / Codex 的提示词、命令行和 MCP 配置；可选的模型 API（需自备密钥，未验证） |

## 控制约定（全软件统一）

```
u = bias + direction·( Kp·(b·r − y) + Ki·∫e dt − Kd·dy/dt(滤波) )，再经变化率限制与输出限幅
```
Kp/Ki/Kd 为非负幅值，方向只由 `direction`（+1/−1）表示；积分乘 dt、条件积分抗饱和、测量侧微分 + 一阶滤波。
与资料包独立评测器的实现逐点一致（12 个案例 × 3 组参数 × 3 个种子，全部采样点差值为 0，见测试）。

## 与参考项目（llm-pid-tuner）相比

| 方面 | llm-pid-tuner | PID-AutoTune |
|---|---|---|
| 调参核心 | 依赖大模型逐轮建议，离线时用规则兜底 | 本地约束优先搜索（规则初值 → 拉丁超立方 → Nelder–Mead 重启），不需要任何 API；AI 作为可选协作者 |
| 被控对象 | 一个热系统仿真 + Simulink | 16 种对象（含不稳定、非最小相位、积分、非线性、串级）+ 自定义传递函数 |
| 场景 | 温控/电机为主 | 生活、工业、楼宇、电源、机器人、飞行器、教学、12 个电赛题模板（带赛题判据） |
| 评价 | 平均误差/超调/稳态误差 | 评测器同口径指标 + 分段（多目标/扰动/参数突变）+ 赛题判据 + 频域裕度 + 固定验证集 |
| 辨识 | ZN 阶跃 | 继电反馈（偏置自适应）、阶跃、任意激励 CSV 的 FOPDT/SOPDT/IPDT 拟合（带验证段） |
| 可追溯 | CSV/JSON 导出 | 每次实验编号、配置哈希、种子、版本、整定全历史、同口径对比 |
| AI 接入 | 填 API 地址 | CLI + MCP（Claude Code/Codex 直接用）+ 可选 API；所有候选经本地校验 |

## 命令行与 MCP

见 `AGENTS.md`。常用：
```
python pidtune_cli.py templates
python pidtune_cli.py trial --template C17B --gains 0.18,0,0.17
python pidtune_cli.py autotune --template C26H --budget 60 --objective task
python pidtune_cli.py robustness --template C26H --gains 1.43,0,0.53
python pidtune_cli.py benchmark-acceptance
claude mcp add pidtune -- python "<本目录>\mcp_server.py"
```

## 目录

```
server.py            本地网页服务（127.0.0.1）
pidtune_cli.py       命令行（JSON 输出）
mcp_server.py        MCP 服务器（stdio）
pidtune/             内核：controller plants sim metrics identify optimizer robust tasks library csvdata codegen device matlab_adapter ai_assist storage service
web/                 界面（无外部依赖，可离线）
tests/               单元/集成测试
tools/acceptance.py  验收脚本（调用资料包独立评测器）
vendor_benchmark/    资料包评测器的只读副本（含原始 SHA256）
firmware/            固件：common（C 核心）、arduino、mspm0、stm32、host_test（主机版固件）；pid_*_example.* 为代码导出示例
data/                运行时实验记录（可删除）
reports/             验收报告
docs/                开发与验收报告
```

许可说明：本项目代码为独立编写，未复制 llm-pid-tuner（MIT）的源码，仅参考其功能思路；竞赛原题版权归原发布者。
