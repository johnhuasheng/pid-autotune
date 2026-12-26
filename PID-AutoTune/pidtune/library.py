"""模板库：评测器 12 个基准案例 + 工程/生活/科研场景模板 + 竞赛赛题模板 + 场景目录映射。

所有模板都是简化仿真模型（status 字段标明），参考初值 baseline_gains 是本软件仿真搜索得到的
可运行初值，不是最优解，也不能直接下发到真实设备。
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BENCH_CASES = ROOT / "vendor_benchmark" / "cases.json"
SCENARIO_FILE = ROOT / "data_ref" / "应用场景.json"

STATUS_SIM = "仅仿真模板（已实现，未经实物验证）"
STATUS_BENCH = "独立评测器基准案例（合成模型）"
STATUS_HW = "已实物验证（江协套件 STM32F103 + 12V 编码器电机，PTP-1 固件，2026-10-23）"


def _base(**kw):
    c = {"direction": 1, "minimum_hold_s": 0.5, "settling_band_fraction": 0.02, "derivative_filter_tau_s": 0.02,
         "state_limits": [-1e6, 1e6], "real_data": False, "category": "engineering", "status": STATUS_SIM}
    c.update(kw)
    return c


JX_SPEED_PLANT = {"kind": "first_order", "gain": 2.1, "tau": 0.062, "deadband": 5.5}
JX_POS_PLANT = {"kind": "position", "gain": 52.5, "mass": 0.062, "damping": 1.0, "deadband": 5.5}
JX_KIT = {"name": "江协 PID 套件", "T": 0.04, "knob_full_scale": 2.0, "project_root": "自学pid/我的工程"}
JX_CTL = {"anti_windup": "none", "derivative_on": "error"}  # 课程代码：只做输出限幅，误差微分不滤波
JX_NOTE = ("对象参数：增益 2.1 计数/(40ms·%)、死区 5.5% 由 12V 供电下 COM7 只读数据与 OLED 读数的 5 个稳态点拟合（与课程 11 的输出偏移 6 吻合；仅用 ST-Link 3.3V 供电时转速会低很多）；时间常数 0.062s 由 2026-10-23 实物开环阶跃（0→30% PWM，稳态 51.2 计数/40ms，验证拟合度 98%）测得，"
           "换负载/电源后请重新辨识。增益按本软件并联连续形式填写，原工程写法见工作台“原工程写法”一行与代码导出。")


def _jx(id, name, lesson, project, speed=True, ctl=None, gains=(0.43, 5.5, 0.0), mode="PID", desc="", **kw):
    c = dict(JX_CTL)
    c["mode"] = mode
    c.update(ctl or {})
    base = dict(id=id, name=name, domain="自学·江协 PID 套件", scenario_ids=["SC014"] if speed else ["SC017"], category="teaching",
                dt=0.04, duration_s=4.0 if speed else 5.0, step_time=0.4, initial_y=0.0, target=50.0 if speed else 408.0,
                output_limits=[-100, 100], state_limits=[-200, 200] if speed else [-4000, 4000], baseline_gains=list(gains),
                derivative_filter_tau_s=0.0, plant=dict(JX_SPEED_PLANT if speed else JX_POS_PLANT), sensor={"quantization": 1.0},
                settling_band_abs=2.0,  # 编码器只有整数计数：±1 计数的量化跳动不应判为“未稳定”，稳定带至少 2 个计数
                controller=c, kit=dict(JX_KIT, lesson=lesson, project=project),
                units={"y": "编码器计数/40ms" if speed else "编码器计数（408≈1圈）", "u": "PWM %", "t": "s"},
                description=f"复现你的课程 {lesson}（{project}）。{desc}" + JX_NOTE)
    base.update(kw)
    return _base(**base)


KIT_TEMPLATES = [
    _jx("JX02", "江协·定速（位置式）", "02", "2-PID基础-位置式与增量式/02-位置式PID定速控制", desc="Out=Kp·e+Ki·ΣE+Kd·Δe，输出限幅 ±100。"),
    _jx("JX03", "江协·定速（增量式）", "03", "2-PID基础-位置式与增量式/03-增量式PID定速控制", ctl={"form": "incremental"},
        desc="Out += Kp·Δe + Ki·e + Kd·Δ²e，输出限幅后保存，天然不积分饱和。"),
    _jx("JX04", "江协·定位置（位置式）", "04", "2-PID基础-位置式与增量式/04-位置式PID定位置控制", speed=False, mode="PD",
        gains=(0.4, 0.0, 0.016), desc="位置 = 编码器计数累加，目标 408（一圈）。"),
    _jx("JX05", "江协·定位置（增量式）", "05", "2-PID基础-位置式与增量式/05-增量式PID定位置控制", speed=False,
        gains=(0.4, 2.5, 0.016), ctl={"form": "incremental"},
        desc="增量式写法的定位置。注意：增量式只用 PD 时，输出一旦限幅就会“丢掉”位置信息，最终停不到目标——这是增量式的固有现象，需要积分项补回。"),
    _jx("JX06", "江协·定速-积分限幅（COM7 当前程序）", "06", "3-PID算法改进/06-位置式PID定速控制-积分限幅",
        ctl={"integral_state_limit": 20.0}, disturbances=[{"t": 2.5, "value": -20.0, "until": 3.2}], duration_s=5.0,
        desc="误差积分 ΣE 限制在 ±500（= ∫e·dt ±20）。2.5~3.2s 模拟课程里按键“电机故障”式的大扰动，看积分限幅的作用。"),
    _jx("JX07", "江协·定位置-积分分离", "07", "3-PID算法改进/07-位置式PID定位置控制-积分分离", speed=False,
        gains=(0.4, 2.5, 0.016), ctl={"integral_separation": 50.0}, desc="|e|≥50 计数时积分清零且不累加，减少大阶跃的超调。"),
    _jx("JX08", "江协·定位置-变速积分", "08", "3-PID算法改进/08-位置式PID定位置控制-变速积分", speed=False,
        gains=(0.4, 2.5, 0.016), ctl={"variable_integral_k": 0.2}, desc="积分增量乘 C=1/(0.2|e|+1)，比积分分离更平滑。"),
    _jx("JX09", "江协·定位置-微分先行", "09", "3-PID算法改进/09-位置式PID定位置控制-微分先行", speed=False,
        gains=(0.4, 0.0, 0.016), mode="PD", ctl={"derivative_on": "measurement"}, desc="微分作用在实际值上，目标突变时不冲击。"),
    _jx("JX10", "江协·定位置-不完全微分（带噪声）", "10", "3-PID算法改进/10-位置式PID定位置控制-不完全微分", speed=False,
        gains=(0.4, 0.0, 0.016), mode="PD", derivative_filter_tau_s=0.36, measurement_noise_std=11.8,
        desc="DifOut=(1−a)·Kd·Δe+a·DifOut，a=0.9 等价于微分滤波时间常数 0.36s；课程里加了 ±20 的均匀噪声，这里用标准差 11.8 的高斯噪声近似。"),
    _jx("JX11", "江协·定位置-输出偏移+输入死区", "11", "3-PID算法改进/11-位置式PID定位置控制-输出偏移-输入死区", speed=False,
        gains=(0.4, 0.0, 0.016), mode="PD", ctl={"error_deadband": 5.0, "deadband_zero_output": True, "output_offset": 6.0},
        desc="|e|<5 直接输出 0 不积分；输出为正加 6、为负减 6，克服小 PWM 转不动。"),
    _jx("JX13", "江协·双环（外环位置→内环速度）", "13", "4-双环PID/13-双环PID定速定位置控制-代码封装", speed=False,
        gains=(0.3, 0.0, 0.016), mode="PD", output_limits=[-20, 20], state_limits=[-4000, 4000],
        cascade={"inner_signal": "y_dot", "inner_scale": 0.04, "outer_every": 1, "inner_quantization": 1.0,
                 "inner": {"kp": 0.3, "ki": 7.5, "kd": 0.0, "mode": "PI", "direction": 1, "output_limits": [-100, 100],
                           "derivative_filter_tau": 0.0, "anti_windup": "none", "derivative_on": "error"},
                 "inner_test": {"initial": 0.0, "target": 20.0, "step_time": 0.2, "duration_s": 3.0, "state_limits": [-200, 200]},
                 "inner_unit": "计数/40ms"},
        desc="外环位置（课程默认 Kp0.3 Kd0.4）输出速度目标（±20 计数/40ms），内环速度（Kp0.3 Ki0.3）输出 PWM；两环都是 40ms。"),
    _jx("JXFW", "江协套件·PTP-1 固件实物定速（已实物验证）", "02", "firmware/jiangxie_f103_ptp1（本软件提供的 PTP-1 固件）",
        gains=(0.1351, 3.818, 0.0), mode="PI", ctl={"anti_windup": "conditional", "derivative_on": "measurement"},
        step_time=0.5, status=STATUS_HW,
        desc="与 firmware/jiangxie_f103_ptp1 的算法一致（条件积分抗饱和、微分作用于测量）。2026-10-24 实物对比（目标 50/80 各 2 次）："
             "初值为“平滑”版 Kp 0.1351、Ki 3.818（原工程写法 Ki 0.153），设备在环整定、目标=输出平滑（含稳态纹波），"
             "0.36s 到 90%、0.44~0.56s 稳定、超调 1 计数、稳态 PWM 抖动 ±0.12~0.18%。"
             "“快速”版 Kp 0.1461、Ki 9.48（原工程 Ki 0.379）：0.12s 到 90%，但超调 2~4 计数、PWM 抖动约大一倍。"
             "课程经验值 Kp 0.2、Ki 0.1（原工程写法）同样平稳，只是约 0.9s 才稳定；Ki 降到 0.02 则 5s 内达不到目标。"
             "三组参数稳态转速都在目标 ±1 计数内跳动——这是编码器整数计数的量化，不是不稳定。"
             "仿真对小 Kp 参数的超调预测（约 9%）比实物偏大，实物结果以实测为准。"),
]

EXTRA_TEMPLATES = [
    # ------------------------------------------------------------ 生活 / 工作 / 科研
    _base(id="HT01", name="恒温箱/鱼缸加热（°C，含传感滞后）", domain="生活", scenario_ids=["SC001", "SC011", "SC004"],
          dt=0.5, duration_s=2400.0, step_time=10.0, initial_y=25.0, target=60.0, output_limits=[0, 100],
          state_limits=[-20, 120], baseline_gains=[8.0, 0.05, 0.0],
          plant={"kind": "first_order", "gain": 0.5, "tau": 300.0, "offset": 25.0, "delay_s": 10.0},
          measurement_noise_std=0.05, sensor={"quantization": 0.0625},
          units={"y": "°C", "u": "% 加热功率", "t": "s"},
          description="一阶惯性 + 10s 滞后，只能加热（0~100%），DS18B20 式 0.0625°C 量化与噪声。温控常要求无超调。",
          recommended_objective="no_overshoot"),
    _base(id="HT02", name="水浴/工艺加热（二阶+滞后，加冷水扰动）", domain="食品制作/工作设备", scenario_ids=["SC003", "SC022", "SC005"],
          dt=1.0, duration_s=3600.0, step_time=10.0, initial_y=20.0, target=65.0, output_limits=[0, 100],
          state_limits=[-20, 120], baseline_gains=[2.0, 0.01, 0.0],
          plant={"kind": "sopdt", "gain": 0.8, "tau1": 300.0, "tau2": 40.0, "delay_s": 15.0, "offset": 20.0},
          disturbances=[{"t": 2200.0, "value": -25.0}], measurement_noise_std=0.05,
          units={"y": "°C", "u": "% 加热功率", "t": "s"},
          description="慢过程 + 15s 滞后；2200s 时加入冷水（负向扰动），单独统计扰动恢复。", recommended_objective="disturbance"),
    _base(id="FAN01", name="散热风扇控温（反作用）", domain="生活/电子", scenario_ids=["SC002"],
          dt=0.1, duration_s=200.0, step_time=2.0, initial_y=70.0, target=50.0, output_limits=[0, 100], direction=-1,
          state_limits=[0, 120], baseline_gains=[2.0, 0.1, 0.0],
          plant={"kind": "first_order", "gain": -0.35, "tau": 25.0, "offset": 70.0, "delay_s": 1.0},
          measurement_noise_std=0.1, units={"y": "°C", "u": "% 风扇转速", "t": "s"},
          description="风扇转速越高温度越低（direction=-1），设定值为负向阶跃。"),
    _base(id="ROOM01", name="房间/温室温度（大惯性，室外降温扰动）", domain="楼宇/农业", scenario_ids=["SC012", "SC008"],
          dt=5.0, duration_s=14400.0, step_time=60.0, initial_y=18.0, target=22.0, output_limits=[0, 100],
          state_limits=[-30, 60], baseline_gains=[10.0, 0.01, 0.0],
          plant={"kind": "sopdt", "gain": 0.12, "tau1": 1800.0, "tau2": 300.0, "delay_s": 60.0, "offset": 18.0},
          disturbances=[{"t": 7200.0, "value": -2.5}], measurement_noise_std=0.05, sensor={"quantization": 0.1},
          units={"y": "°C", "u": "% 供暖功率", "t": "s"}, description="分钟到小时级的慢过程，温度传感器 0.1°C 分辨率。"),
    _base(id="LUX01", name="恒照度 LED 台灯（环境光扰动，2021 K 题）", domain="生活/竞赛", scenario_ids=["SC007"], category="competition",
          dt=0.001, duration_s=3.0, step_time=0.2, initial_y=50.0, target=600.0, output_limits=[0, 100],
          state_limits=[0, 3000], baseline_gains=[0.05, 5.0, 0.0],
          plant={"kind": "first_order", "gain": 12.0, "tau": 0.02, "offset": 50.0},
          disturbances=[{"t": 1.5, "value": 200.0}], measurement_noise_std=3.0,
          units={"y": "lux", "u": "% PWM 占空比", "t": "s"},
          competition={"year": 2021, "code": "K", "title": "照度稳定可调 LED 台灯", "file": "01_全国赛真题/2021/K_照度稳定可调LED台灯.pdf",
                       "requirement": "用另一灯板作环境干扰光源时照度保持稳定；数显跳变不大于 10"},
          task={"title": "干扰光下照度稳定", "source": "2021 K 题 发挥(2) 的仿真近似",
                "checks": [{"type": "completed", "label": "实验完整"},
                           {"type": "reach_and_hold", "label": "0.5s 内进入 ±10 lux 并保持 0.5s", "t_from": 0.2, "target": 600, "band_abs": 10, "deadline_s": 0.5, "hold_s": 0.5},
                           {"type": "max_abs_error_after", "label": "干扰光加入 0.3s 后误差 ≤ 10 lux", "t_from": 1.8, "limit": 10}]},
          description="LED 驱动 + 光敏检测，一阶 20ms；1.5s 加入 +200 lux 环境光。"),
    _base(id="MOT01", name="直流电机调速（rpm，编码器量化，负载扰动）", domain="工作设备/竞赛", scenario_ids=["SC014", "SC016", "SC015"],
          dt=0.001, duration_s=1.0, step_time=0.05, initial_y=0.0, target=1500.0, output_limits=[-12, 12],
          state_limits=[-6000, 6000], baseline_gains=[0.01, 0.2, 0.0],
          plant={"kind": "dc_motor", "R": 2.0, "L": 0.002, "Ke": 0.05, "Kt": 0.05, "J": 2e-5, "b": 1e-5, "output": "speed"},
          disturbances=[{"t": 0.6, "value": 0.01}], sensor={"quantization": 5.0},
          units={"y": "rpm", "u": "V 电枢电压", "t": "s"},
          description="1kHz 速度环，编码器 5rpm 量化；0.6s 加 0.01N·m 负载。适用智能车/送药小车/输送带速度环。",
          competition={"year": 2021, "code": "F", "title": "智能送药小车（速度环）", "file": "01_全国赛真题/2021/F_智能送药小车.pdf",
                       "requirement": "小车运动基础：左右轮速度闭环"}),
    _base(id="MOT02", name="电机位置伺服（串级：位置环→速度环）", domain="工作设备/机器人", scenario_ids=["SC017", "SC025", "SC029"],
          dt=0.001, duration_s=1.5, step_time=0.05, initial_y=0.0, target=90.0, output_limits=[-2000, 2000],
          state_limits=[-720, 720], baseline_gains=[20.0, 0.0, 0.0],
          plant={"kind": "dc_motor", "R": 2.0, "L": 0.002, "Ke": 0.05, "Kt": 0.05, "J": 2e-5, "b": 1e-5, "output": "position"},
          sensor={"quantization": 0.1}, controller={"mode": "P"},
          cascade={"inner_signal": "speed_rpm", "outer_every": 5,
                   "inner": {"kp": 0.01, "ki": 0.2, "kd": 0.0, "mode": "PI", "direction": 1, "output_limits": [-12, 12],
                             "derivative_filter_tau": 0.002},
                   "inner_test": {"initial": 0.0, "target": 1000.0, "step_time": 0.02, "duration_s": 0.4, "state_limits": [-6000, 6000]},
                   "inner_unit": "rpm", "inner_quantization": 5.0},
          units={"y": "°", "u": "V（内环输出）", "t": "s"},
          description="外环 200Hz（位置 P）输出速度设定值，内环 1kHz（速度 PI）输出电压。先整定内环再整定外环。"),
    _base(id="BUCK01", name="Buck 稳压（电压环，负载突变）", domain="电子电源/竞赛", scenario_ids=["SC024", "SC023"], category="competition",
          dt=2e-5, duration_s=0.02, step_time=0.0005, initial_y=0.0, target=5.0, output_limits=[0, 0.95],
          state_limits=[-1, 20], baseline_gains=[0.02, 60.0, 0.0], derivative_filter_tau_s=2e-5,
          plant={"kind": "buck", "Vin": 12.0, "L": 1e-4, "C": 2.2e-4, "R": 5.0, "rL": 0.05, "output": "voltage"},
          plant_events=[{"t": 0.012, "set": {"R": 2.5}}], measurement_noise_std=0.005,
          units={"y": "V", "u": "占空比", "t": "s"},
          competition={"year": 2015, "code": "A", "title": "双向 DC-DC 变换器 / 2016 降压型稳压电源", "file": "01_全国赛真题/2015/A_双向DC-DC变换器.pdf",
                       "requirement": "输出电压/电流稳定、负载调整率"},
          task={"title": "负载突变下稳压", "source": "电源类赛题共性要求的仿真近似",
                "checks": [{"type": "completed", "label": "实验完整"},
                           {"type": "reach_and_hold", "label": "5ms 内进入 5V±1% 并保持 2ms", "t_from": 0.0005, "target": 5.0, "band_abs": 0.05, "deadline_s": 0.005, "hold_s": 0.002},
                           {"type": "max_abs_error_after", "label": "负载突变 3ms 后误差 ≤ 0.05V", "t_from": 0.015, "limit": 0.05}]},
          description="50kHz 平均模型，LC 欠阻尼；12ms 负载由 5Ω 突变为 2.5Ω。未包含开关纹波和 PWM 量化。"),
    _base(id="TF01", name="自定义传递函数 1/(10s+1)（MATLAB 视频同款）", domain="教学科研", scenario_ids=["SC030"], category="teaching",
          dt=0.01, duration_s=60.0, step_time=1.0, initial_y=0.0, target=1.0, output_limits=[-10, 10],
          state_limits=[-10, 10], baseline_gains=[1.0, 0.1, 0.0],
          plant={"kind": "transfer_function", "expr": "1/(10s+1)"}, units={"y": "", "u": "", "t": "s"},
          description="可在“对象参数”中改写成任意严格真分式传递函数，例如 2/((5s+1)(s+1))。"),
    _base(id="TF02", name="非最小相位对象 (-2s+1)/((5s+1)(s+1))", domain="教学科研", scenario_ids=["SC030"], category="teaching",
          dt=0.01, duration_s=60.0, step_time=1.0, initial_y=0.0, target=1.0, output_limits=[-5, 5],
          state_limits=[-10, 10], baseline_gains=[0.5, 0.1, 0.0],
          plant={"kind": "transfer_function", "expr": "(-2s+1)/((5s+1)(s+1))"}, units={"y": "", "u": "", "t": "s"},
          description="阶跃响应先反向再正向（反向响应），增益过大会失稳。"),
    _base(id="INT01", name="储罐液位（积分对象，排水扰动）", domain="工作设备", scenario_ids=["SC006", "SC021"],
          dt=0.1, duration_s=300.0, step_time=5.0, initial_y=0.5, target=1.2, output_limits=[0, 0.05],
          state_limits=[0, 3], baseline_gains=[0.1, 0.001, 0.0],
          plant={"kind": "integrator", "gain": 1.0, "leak": 0.0},
          disturbances=[{"t": 150.0, "value": -0.01}], measurement_noise_std=0.002,
          units={"y": "m", "u": "m/s 等效进水", "t": "s"},
          description="纯积分液位（无自平衡），150s 时出现排水扰动；积分对象需要积分项才能消除恒定扰动误差。"),
    _base(id="MOT03", name="电赛减速电机调速（STM32 固件同参数，编码器 1320 计数/圈）", domain="竞赛/工作设备", scenario_ids=["SC014", "SC015"],
          category="competition", dt=0.01, duration_s=3.0, step_time=0.5, initial_y=0.0, target=200.0, output_limits=[-12, 12],
          state_limits=[-600, 600], baseline_gains=[0.02, 0.2, 0.0],
          plant={"kind": "dc_motor", "R": 2.5, "L": 0.0015, "Ke": 0.344, "Kt": 0.344, "J": 2.37e-3, "b": 2e-3, "deadband": 0.8,
                 "output": "speed"},
          sensor={"quantization": 60.0 / (1320 * 0.01)}, disturbances=[{"t": 2.0, "value": 0.15}],
          units={"y": "rpm（输出轴）", "u": "V 等效电压（PWM×电源电压）", "t": "s"},
          competition={"year": 2021, "code": "F", "title": "智能送药小车/循迹小车的轮速环", "file": "01_全国赛真题/2021/F_智能送药小车.pdf",
                       "requirement": "两轮速度闭环是循迹、转向、定点停车的基础"},
          description="12V 编码器减速电机（如 JGB37-520 1:30，11 线霍尔×4×30=1320 计数/圈）+ TB6612 类 H 桥，10ms 控制周期测速（量化 4.55rpm），"
                      "0.8V 等效死区（静摩擦+驱动压降），2s 时加 0.15N·m 负载。与 firmware/stm32/stm32_motor_ptp1.c 默认配置一致，"
                      "可用“设备接入 → 主机版 STM32 电机固件”预演，接实物后先做设备开环辨识再整定。参数为典型量级，实物请以辨识结果为准。"),
    _base(id="MOT04", name="电赛减速电机定位（位置环，STM32 固件同参数）", domain="竞赛/工作设备", scenario_ids=["SC017", "SC025"],
          category="competition", dt=0.01, duration_s=3.0, step_time=0.5, initial_y=0.0, target=360.0, output_limits=[-12, 12],
          state_limits=[-3600, 3600], baseline_gains=[0.05, 0.0, 0.002], controller={"mode": "PD"},
          plant={"kind": "dc_motor", "R": 2.5, "L": 0.0015, "Ke": 0.344, "Kt": 0.344, "J": 2.37e-3, "b": 2e-3, "deadband": 0.8,
                 "output": "position"},
          sensor={"quantization": 360.0 / 1320}, units={"y": "度（输出轴）", "u": "V 等效电压", "t": "s"},
          task={"title": "转一圈定位", "source": "定点停车/云台定位类任务的仿真近似",
                "checks": [{"type": "completed", "label": "实验完整"},
                           {"type": "reach_and_hold", "label": "1.5s 内到达 360°±2° 并保持 0.5s", "t_from": 0.5, "target": 360, "band_abs": 2.0,
                            "deadline_s": 1.5, "hold_s": 0.5},
                           {"type": "max_overshoot", "label": "超调 ≤ 5%", "limit": 0.05}]},
          description="与 MOT03 同一电机，位置单环（PD 为主，死区会造成静差，可加少量积分或死区补偿）。编码器分辨率 0.27°。"),
    _base(id="HWSIM", name="板载仿真对象（固件内置，用于先验证实物串口链路）", domain="设备接入", scenario_ids=[], category="engineering",
          dt=0.01, duration_s=6.0, step_time=1.0, initial_y=0.0, target=50.0, output_limits=[0, 255],
          state_limits=[-10, 150], baseline_gains=[1.0, 0.5, 0.0],
          plant={"kind": "first_order", "gain": 100.0 / 255.0, "tau": 0.5},
          units={"y": "固件内置对象输出", "u": "PWM 0~255", "t": "s"},
          description="与 firmware/ 下 Arduino、MSPM0 固件 USE_SIM_PLANT=1 时内置的对象完全相同（一阶 K=100/255、τ=0.5s、dt=10ms、输出 0~255）。"
                      "第一次接开发板时载入本模板：设备实验曲线应与这里的仿真曲线基本重合，用来确认串口、时序、写参数和读回都正确，且不需要接任何执行器。"),
    # ------------------------------------------------------------ 竞赛
    _base(id="C15I", name="风板角度控制（2015 I 题）", domain="竞赛", scenario_ids=[], category="competition",
          dt=0.01, duration_s=20.0, step_time=0.5, initial_y=0.0, target=120.0, output_limits=[0, 100],
          state_limits=[-30, 200], baseline_gains=[1.0, 0.5, 0.2],
          plant={"kind": "fan_board", "m": 0.05, "Lc": 0.10, "Lf": 0.15, "J": 6.7e-4, "b": 0.01, "kf": 0.006, "fan_tau": 0.12},
          measurement_noise_std=0.1, sensor={"quantization": 0.1}, derivative_filter_tau_s=0.05,
          units={"y": "° 风板角度", "u": "% 风机 PWM", "t": "s"},
          competition={"year": 2015, "code": "I", "title": "风板控制装置", "file": "01_全国赛真题/2015/I_风板控制装置.pdf",
                       "requirement": "45°~135° 预置角度；过渡过程 ≤10s，误差 ≤5°，停留 5s"},
          task={"title": "到达预置角度并停留", "source": "2015 I 题 基本要求(1)",
                "checks": [{"type": "completed", "label": "实验完整"},
                           {"type": "reach_and_hold", "label": "10s 内到达 120°±5° 并停留 5s", "t_from": 0.5, "target": 120, "band_abs": 5, "deadline_s": 10, "hold_s": 5}]},
          description="风机推力（一阶 0.12s）驱动铰接风板；超过 90° 后重力力矩随角度减小，开环趋于不稳定，是该题难点。"),
    _base(id="C15I-L", name="风板角度控制·加挂 10g 重物（2015 I 题发挥）", domain="竞赛", scenario_ids=[], category="competition",
          dt=0.01, duration_s=25.0, step_time=0.5, initial_y=0.0, target=100.0, output_limits=[0, 100],
          state_limits=[-30, 200], baseline_gains=[1.0, 0.5, 0.2],
          plant={"kind": "fan_board", "m": 0.06, "Lc": 0.12, "Lf": 0.15, "J": 1.0e-3, "b": 0.012, "kf": 0.006, "fan_tau": 0.12},
          plant_events=[{"t": 12.0, "set": {"b": 0.008}}], measurement_noise_std=0.15, sensor={"quantization": 0.1}, derivative_filter_tau_s=0.05,
          units={"y": "°", "u": "% 风机 PWM", "t": "s"},
          competition={"year": 2015, "code": "I", "title": "风板控制装置（发挥）", "file": "01_全国赛真题/2015/I_风板控制装置.pdf",
                       "requirement": "挂 10g 重物后过渡 ≤15s，误差 ≤5°"},
          task={"title": "负载变化下到达预置角度", "source": "2015 I 题 发挥(1)",
                "checks": [{"type": "completed", "label": "实验完整"},
                           {"type": "reach_and_hold", "label": "15s 内到达 100°±5° 并停留 5s", "t_from": 0.5, "target": 100, "band_abs": 5, "deadline_s": 15, "hold_s": 5}]},
          description="重物使质量、质心和惯量增大（摆动的重物用阻尼变化近似），检验参数对负载变化的鲁棒性。"),
    _base(id="C15B", name="风力摆制动到静止（2015 B 题 基本(4)）", domain="竞赛", scenario_ids=[], category="competition",
          dt=0.005, duration_s=8.0, step_time=0.0, initial_y=40.0, target=0.0, output_limits=[-100, 100],
          state_limits=[-90, 90], baseline_gains=[1.0, 0.0, 0.5], initial_state=[0.6981317, 0.0, 0.0],
          plant={"kind": "fan_board", "m": 0.4, "Lc": 0.65, "Lf": 0.65, "J": 0.169, "b": 0.01, "kf": 0.015, "fan_tau": 0.15, "bidirectional": 1},
          measurement_noise_std=0.1, controller={"mode": "PD"},
          units={"y": "° 摆角", "u": "% 对置风机差动推力", "t": "s"},
          competition={"year": 2015, "code": "B", "title": "风力摆控制系统", "file": "01_全国赛真题/2015/B_风力摆控制系统.pdf",
                       "requirement": "拉起 30°~45° 放开，5s 内制动到静止"},
          task={"title": "5s 内制动", "source": "2015 B 题 基本要求(4)",
                "checks": [{"type": "completed", "label": "实验完整"},
                           {"type": "reach_and_hold", "label": "5s 内摆角进入 ±2° 并保持 1s（“静止”的仿真口径）", "t_from": 0.0, "target": 0, "band_abs": 2, "deadline_s": 5, "hold_s": 1}]},
          description="单轴摆，两只对置风机提供正负推力；初始摆角 40°，设定值 0。"),
    _base(id="C17B", name="滚球定位（2017 B / 2015 J / 2026 H 题，单轴）", domain="竞赛", scenario_ids=["SC032"], category="competition",
          dt=0.01, duration_s=20.0, step_time=0.5, initial_y=-20.0, target=0.0, output_limits=[-15, 15],
          state_limits=[-32.5, 32.5], baseline_gains=[0.5, 0.0, 0.4], controller={"mode": "PD"},
          plant={"kind": "ball_beam", "servo_tau": 0.05, "friction": 0.1},
          sensor={"delay_s": 0.03, "hold_s": 0.03, "quantization": 0.1}, measurement_noise_std=0.05,
          units={"y": "cm 小球位置", "u": "° 平板倾角指令", "t": "s"},
          competition={"year": 2017, "code": "B", "title": "滚球控制系统", "file": "01_全国赛真题/2017/B_滚球控制系统.pdf",
                       "requirement": "15s 内从区域 1 进入区域 5，停留不少于 2s（区域直径 3cm）"},
          task={"title": "区域间移动并停留", "source": "2017 B 题 基本要求(2)，单轴分解近似",
                "checks": [{"type": "completed", "label": "小球未滚出平板"},
                           {"type": "reach_and_hold", "label": "15s 内进入目标区域（±1.5cm）并停留 2s", "t_from": 0.5, "target": 0, "band_abs": 1.5, "deadline_s": 15, "hold_s": 2}]},
          description="舵机驱动平板倾角（一阶 50ms），摄像头 33ms 帧周期 + 30ms 延迟、0.1cm 像素量化。二维平板可按两个独立轴各用一套参数。"),
    _base(id="C26H", name="车载平衡滚球 ±5cm 往返（2026 H 题 要求3）", domain="竞赛", scenario_ids=["SC032"], category="competition",
          dt=0.01, duration_s=8.0, step_time=0.2, initial_y=0.0, target=5.0, output_limits=[-15, 15],
          state_limits=[-25, 25], baseline_gains=[0.8, 0.0, 0.5], controller={"mode": "PD"},
          setpoint_profile=[{"t": 0.2, "value": 5.0}, {"t": 2.2, "value": -5.0}],
          plant={"kind": "ball_beam", "servo_tau": 0.05, "friction": 0.15},
          sensor={"delay_s": 0.03, "hold_s": 0.03, "quantization": 0.1}, measurement_noise_std=0.05,
          units={"y": "cm 钢球位置", "u": "° 摆杆角度指令", "t": "s"},
          competition={"year": 2026, "code": "H", "title": "车载平衡滚球运动控制系统", "file": "02_赛区赛与联赛补充/2026/H题_车载平衡滚球运动控制系统.pdf",
                       "requirement": "从 O 到 +5cm 折返再到 -5cm 稳定，运行时间 ≤5s，±5cm 处最大误差 ≤1cm"},
          task={"title": "±5cm 往返", "source": "2026 H 题 要求3",
                "checks": [{"type": "completed", "label": "钢球未滚出摆杆"},
                           {"type": "reach_and_hold", "label": "到达 +5cm±1cm（2s 内）", "t_from": 0.2, "target": 5, "band_abs": 1, "deadline_s": 2.0, "hold_s": 0.2},
                           {"type": "reach_and_hold", "label": "5s 内稳定在 -5cm±1cm（保持 1s）", "t_from": 2.2, "target": -5, "band_abs": 1, "deadline_s": 3.0, "hold_s": 1.0},
                           {"type": "max_abs_error_after", "label": "-5cm 处稳定后最大误差 ≤1cm", "t_from": 5.2, "limit": 1.0}]},
          description="设定值剖面模拟“到达后折返”；行驶中车体加速度扰动可在“扰动”里增加。"),
    _base(id="C24F", name="磁悬浮高度控制（2024 F 题，吸引式简化）", domain="竞赛/教学", scenario_ids=["SC033"], category="competition",
          dt=0.0005, duration_s=4.0, step_time=1.0, initial_y=10.0, target=8.0, output_limits=[0, 24], direction=-1,
          state_limits=[1.0, 25.0], baseline_gains=[2.0, 2.0, 0.05], bias=5.0, derivative_filter_tau_s=0.002,
          plant={"kind": "maglev", "m": 0.02, "km": 7.848e-5, "R": 10.0, "L": 0.1},
          plant_events=[{"t": 2.5, "set": {"m": 0.04}}], measurement_noise_std=0.01, u_initial=5.0,
          units={"y": "mm 气隙", "u": "V 线圈电压", "t": "s"},
          competition={"year": 2024, "code": "F", "title": "磁悬浮实验装置", "file": "02_赛区赛与联赛补充/2024/F题_磁悬浮实验装置.pdf",
                       "requirement": "稳定悬浮 ≥10s；加载 20g 后仍稳定；可数字设定高度，精度 0.2cm"},
          task={"title": "设定高度 + 加载", "source": "2024 F 题 要求(2)(3)(4) 的仿真近似",
                "checks": [{"type": "completed", "label": "未掉落/未吸死"},
                           {"type": "reach_and_hold", "label": "1s 内到达新高度 ±0.2mm 并保持 0.5s", "t_from": 1.0, "target": 8.0, "band_abs": 0.2, "deadline_s": 1.0, "hold_s": 0.5},
                           {"type": "max_abs_error_after", "label": "加载（质量×2）1s 后误差 ≤0.2mm", "t_from": 3.5, "limit": 0.2}]},
          description="经典吸引式电磁铁-钢球模型，开环不稳定；电压增大→电流增大→气隙减小，所以 direction=-1。与该题“底座线圈+悬浮盘”结构不同，仅用于练习不稳定对象的整定流程。"),
    _base(id="C23E", name="云台追踪：阶跃对准 + 匀速跟踪（2023 E / 2025 E 题）", domain="竞赛/机器人", scenario_ids=["SC026", "SC025"], category="competition",
          dt=0.002, duration_s=6.0, step_time=0.1, initial_y=0.0, target=10.0, output_limits=[-1, 1],
          state_limits=[-90, 90], baseline_gains=[0.2, 0.05, 0.02],
          setpoint_profile=[{"t": 0.1, "value": 10.0}, {"t": 3.0, "value": 20.0, "ramp_s": 3.0}],
          plant={"kind": "position", "gain": 1.0, "mass": 0.005, "damping": 0.02},
          sensor={"delay_s": 0.05, "hold_s": 0.034, "quantization": 0.05}, measurement_noise_std=0.03,
          units={"y": "° 云台角", "u": "归一化力矩", "t": "s"},
          competition={"year": 2023, "code": "E", "title": "运动目标控制与自动追踪系统", "file": "01_全国赛真题/2023/E_运动目标控制与自动追踪系统.pdf",
                       "requirement": "2s 内追踪成功（光斑距离 ≤3cm），此后跟踪误差 >3cm 即失败"},
          task={"title": "2s 内追上并持续跟踪", "source": "2023 E 题 发挥(1)(2)（约 1m 距离：3cm≈1.7°）",
                "checks": [{"type": "completed", "label": "实验完整"},
                           {"type": "reach_and_hold", "label": "2s 内误差 ≤1.7° 并保持 0.5s", "t_from": 0.1, "target": 10, "band_abs": 1.7, "deadline_s": 2.0, "hold_s": 0.5},
                           {"type": "max_abs_error_after", "label": "匀速移动目标阶段跟踪误差 ≤1.7°", "t_from": 3.3, "limit": 1.7}]},
          description="视觉测量：30fps 采样保持 + 50ms 处理延迟 + 0.05° 像素量化；3~6s 目标匀速移动（斜坡）。"),
    _base(id="C21F", name="循迹小车横向偏差（2021 F / 2025 E / 2024 H 题）", domain="竞赛/机器人", scenario_ids=["SC027", "SC028"], category="competition",
          dt=0.005, duration_s=8.0, step_time=0.0, initial_y=3.0, target=0.0, output_limits=[-4, 4],
          state_limits=[-15, 15], baseline_gains=[0.3, 0.0, 0.05], controller={"mode": "PD"},
          plant={"kind": "line_follow", "v": 0.5, "turn_tau": 0.08},
          disturbances=[{"t": 4.0, "value": 1.0}], sensor={"quantization": 0.5}, measurement_noise_std=0.1,
          units={"y": "cm 横向偏差", "u": "rad/s 转向角速度指令", "t": "s"},
          competition={"year": 2021, "code": "F", "title": "智能送药小车 / 自行瞄准装置寻迹", "file": "01_全国赛真题/2021/F_智能送药小车.pdf",
                       "requirement": "沿黑线行驶，投影不得脱离轨迹线（线宽约 1.8cm）"},
          task={"title": "不脱线", "source": "循迹类赛题共性要求的仿真近似",
                "checks": [{"type": "completed", "label": "未冲出赛道"},
                           {"type": "reach_and_hold", "label": "1.5s 内回到线中心 ±1cm", "t_from": 0.0, "target": 0, "band_abs": 1.0, "deadline_s": 1.5, "hold_s": 0.5},
                           {"type": "stay_within", "label": "进入弯道后偏差保持在 ±2.5cm", "t_from": 4.0, "low": -2.5, "high": 2.5}]},
          description="车速 0.5m/s，差速转向一阶 80ms；灰度传感器阵列 0.5cm 分辨率；4s 进入半径 0.5m 的弯道（航向扰动 1rad/s）。PD 有稳态偏差时可开启积分。"),
    _base(id="C17C", name="四旋翼单轴姿态（串级：角度→角速度）", domain="竞赛/飞行器", scenario_ids=["SC034"], category="competition",
          dt=0.002, duration_s=3.0, step_time=0.2, initial_y=0.0, target=20.0, output_limits=[-400, 400],
          state_limits=[-90, 90], baseline_gains=[5.0, 0.0, 0.0], controller={"mode": "P"},
          plant={"kind": "quad_attitude", "J": 0.01, "motor_tau": 0.03},
          disturbances=[{"t": 1.8, "value": 0.05, "until": 2.3}], measurement_noise_std=0.05,
          cascade={"inner_signal": "rate_dps", "outer_every": 2, "inner_noise_std": 0.5,
                   "inner": {"kp": 0.003, "ki": 0.01, "kd": 0.00005, "mode": "PID", "direction": 1, "output_limits": [-0.5, 0.5],
                             "derivative_filter_tau": 0.005},
                   "inner_test": {"initial": 0.0, "target": 100.0, "step_time": 0.05, "duration_s": 0.6, "state_limits": [-2000, 2000]},
                   "inner_unit": "°/s"},
          units={"y": "° 横滚角", "u": "N·m（内环输出）", "t": "s"},
          competition={"year": 2017, "code": "C", "title": "四旋翼自主飞行器 / 2026 D 题陆空协同", "file": "01_全国赛真题/2017/C_四旋翼自主飞行器探测跟踪系统.pdf",
                       "requirement": "稳定悬停与姿态控制是基础"},
          description="角速度内环 500Hz（PID），角度外环 250Hz（P）。与 PX4 等飞控的多层结构同类，但只有单轴刚体。"),
    _base(id="BAL01", name="平衡车直立环（倒立摆，开环不稳定）", domain="教学科研/竞赛", scenario_ids=["SC031"], category="competition",
          dt=0.005, duration_s=4.0, step_time=0.0, initial_y=5.0, target=0.0, output_limits=[-10, 10], direction=-1,
          state_limits=[-30, 30], baseline_gains=[1.0, 0.0, 0.1], controller={"mode": "PD"},
          plant={"kind": "inverted_pendulum", "l": 0.2, "b": 0.05, "motor_tau": 0.03},
          disturbances=[{"t": 2.0, "value": 3.0, "until": 2.1}], measurement_noise_std=0.1,
          units={"y": "° 车身倾角", "u": "m/s² 轮子加速度", "t": "s"},
          task={"title": "直立并抗推", "source": "平衡车常见验收（仿真口径）",
                "checks": [{"type": "completed", "label": "未倒下（|θ|<30°）"},
                           {"type": "reach_and_hold", "label": "1s 内回到 ±1° 并保持", "t_from": 0.0, "target": 0, "band_abs": 1.0, "deadline_s": 1.0, "hold_s": 0.5},
                           {"type": "max_abs_error_after", "label": "受推 1s 后误差 ≤1°", "t_from": 3.1, "limit": 1.0}]},
          description="初始倾角 5°；2.0~2.1s 施加推力扰动。加速度增大使车身后仰，所以 direction=-1。"),
    _base(id="BAL02", name="平衡车速度环+直立环（串级）", domain="教学科研/竞赛", scenario_ids=["SC031"], category="competition",
          dt=0.005, duration_s=10.0, step_time=0.5, initial_y=0.0, target=0.3, output_limits=[-8, 8], signal="speed_mps",
          state_limits=[-3, 3], baseline_gains=[10.0, 2.0, 0.0], controller={"mode": "PI"},
          plant={"kind": "inverted_pendulum", "l": 0.2, "b": 0.05, "motor_tau": 0.03},
          cascade={"inner_signal": "angle_deg", "outer_every": 4,
                   "inner": {"kp": 1.0, "ki": 0.0, "kd": 0.1, "mode": "PD", "direction": -1, "output_limits": [-10, 10],
                             "derivative_filter_tau": 0.01},
                   "inner_test": {"initial": 3.0, "target": 0.0, "step_time": 0.0, "duration_s": 2.0, "state_limits": [-30, 30],
                                  "initial_state": [0.0523599, 0.0, 0.0, 0.0]},
                   "inner_unit": "°"},
          units={"y": "m/s 车速", "u": "m/s²（内环输出）", "t": "s"},
          description="外环（速度 PI，50Hz）输出倾角设定值，内环（直立 PD，200Hz）输出轮子加速度。速度响应带有反向（非最小相位）特性。"),
    _base(id="AIR01", name="风管悬浮球高度（2023 I 题气垫/风机悬浮类）", domain="竞赛/教学", scenario_ids=[], category="competition",
          dt=0.005, duration_s=15.0, step_time=0.5, initial_y=0.0, target=30.0, output_limits=[0, 100],
          state_limits=[-1, 61], baseline_gains=[1.0, 0.5, 0.5],
          plant={"kind": "air_levitation", "m": 0.0027, "cd": 6.6e-4, "Kv": 0.1, "fan_tau": 0.3, "tube_m": 0.6},
          measurement_noise_std=0.2, sensor={"quantization": 0.1},
          setpoint_profile=[{"t": 0.5, "value": 30.0}, {"t": 8.0, "value": 45.0}],
          units={"y": "cm 高度", "u": "% 风机 PWM", "t": "s"},
          competition={"year": 2023, "code": "I", "title": "气垫悬浮车（风机升力控制）", "file": "01_全国赛真题/2023/I_气垫悬浮车.pdf",
                       "requirement": "缓慢升起并悬停"},
          task={"title": "悬停与换高度", "source": "风机悬浮类任务的仿真近似",
                "checks": [{"type": "completed", "label": "实验完整"},
                           {"type": "reach_and_hold", "label": "6s 内悬停在 30cm±1cm 2s", "t_from": 0.5, "target": 30, "band_abs": 1.0, "deadline_s": 6, "hold_s": 2},
                           {"type": "reach_and_hold", "label": "换到 45cm 后 5s 内稳定 ±1cm", "t_from": 8.0, "target": 45, "band_abs": 1.0, "deadline_s": 5, "hold_s": 1.5}]},
          description="风速一阶 0.3s，气动力与相对风速平方成正比；球在管底时不能下穿。"),
]


def benchmark_templates():
    data = json.loads(BENCH_CASES.read_text(encoding="utf-8"))
    out = []
    mapping = {"T01": ["SC001", "SC011"], "T02": ["SC003", "SC022"], "M01": ["SC014", "SC016"], "M02": ["SC015"],
               "P01": ["SC017", "SC025"], "P02": ["SC018"], "L01": ["SC006"], "F01": ["SC010", "SC020"], "R01": ["SC002"],
               "S01": ["SC030"], "N01": ["SC026"], "V01": ["SC036"]}
    for c in data["cases"]:
        t = copy.deepcopy(c)
        t.update({"category": "benchmark", "status": STATUS_BENCH, "domain": "独立基准",
                  "scenario_ids": mapping.get(c["id"], []), "units": {"y": "归一化", "u": "归一化", "t": "s"},
                  "description": "来自资料包独立评测器 cases.json（只读副本）。参考 PID 是比较候选，不是最优答案。"})
        out.append(t)
    return out


def all_templates():
    return benchmark_templates() + copy.deepcopy(EXTRA_TEMPLATES) + copy.deepcopy(KIT_TEMPLATES)


def get_template(tid: str) -> dict:
    for t in all_templates():
        if t["id"] == tid:
            return t
    raise KeyError(f"未知模板 {tid}")


def template_summary(t: dict) -> dict:
    return {k: t.get(k) for k in ("id", "name", "domain", "category", "status", "scenario_ids", "description",
                                    "competition", "units", "recommended_objective", "kit")} | {
        "plant_kind": t["plant"]["kind"], "cascade": bool(t.get("cascade")), "has_task": bool(t.get("task"))}


EXTRA_SCENARIOS = [
    {"id": "SC037", "domain": "竞赛", "name": "风板/风力摆角度控制", "controlled_variable": "角度", "actuator_command": "风机 PWM",
     "challenges": "推力一阶滞后、过 90° 后开环不稳定", "templates": ["C15I", "C15I-L", "C15B"]},
    {"id": "SC038", "domain": "竞赛", "name": "云台视觉追踪/瞄准", "controlled_variable": "角度", "actuator_command": "电机力矩/舵机",
     "challenges": "相机帧率、处理延迟、像素量化", "templates": ["C23E"]},
    {"id": "SC039", "domain": "竞赛/教学", "name": "风管悬浮球/风机升力悬停", "controlled_variable": "高度", "actuator_command": "风机 PWM",
     "challenges": "气动非线性、风机滞后", "templates": ["AIR01"]},
    {"id": "SC040", "domain": "教学科研", "name": "自定义传递函数（MATLAB 模型迁移）", "controlled_variable": "任意", "actuator_command": "任意",
     "challenges": "高阶、非最小相位、滞后", "templates": ["TF01", "TF02"]},
    {"id": "SC041", "domain": "电子电源", "name": "照度/亮度闭环", "controlled_variable": "照度", "actuator_command": "PWM",
     "challenges": "环境光扰动、噪声", "templates": ["LUX01"]},
]


def scenario_catalog():
    data = json.loads(SCENARIO_FILE.read_text(encoding="utf-8"))
    templates = all_templates()
    by_sc = {}
    for t in templates:
        for sid in t.get("scenario_ids") or []:
            by_sc.setdefault(sid, []).append(t["id"])
    out = []
    for e in data["entries"]:
        tids = by_sc.get(e["id"], [])
        out.append({"id": e["id"], "domain": e["domain"], "name": e["name"], "controlled_variable": e["controlled_variable"],
                    "actuator_command": e["actuator_command"], "challenges": e["challenges"], "templates": tids,
                    "status": "有仿真模板（简化模型，未经设备验证）" if tids else "规划/待建模（未实现）",
                    "real_device_validated": False})
    for e in EXTRA_SCENARIOS:
        out.append(dict(e, status="有仿真模板（简化模型，未经设备验证）", real_device_validated=False))
    return out
