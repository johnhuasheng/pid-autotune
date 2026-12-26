"""离散 PID 控制器与增益形式换算。

规范形式（本软件内部唯一口径，与资料包独立评测器一致）：
    e[k]  = r[k] - y[k]
    u_raw = bias + direction * (Kp*(b*r - y) + Ki*I[k] - Kd*D[k])
    I[k]  ≈ ∫e dt                    （前向欧拉，积分乘 dt）
    D[k]  = 一阶滤波后的 dy/dt         （测量侧微分，可切换为误差侧）
    u     = clamp(rate_limit(u_raw), u_min, u_max)
Kp/Ki/Kd 均为非负幅值，direction 为 +1/-1。其他固件形式通过 convert_forms() 显式换算。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, asdict
from typing import Optional, Sequence

MODES = ("P", "PI", "PD", "PID")
ANTI_WINDUP = ("conditional", "back_calculation", "clamp", "none")


def clamp(value: float, low: float, high: float) -> float:
    return min(high, max(low, value))


@dataclass
class ControllerConfig:
    kp: float = 1.0
    ki: float = 0.0
    kd: float = 0.0
    mode: str = "PID"                       # P / PI / PD / PID：未启用的项强制为 0，且不参与搜索
    direction: int = 1                      # +1 正作用（输出增大测量增大），-1 反作用
    dt: float = 0.01                        # 控制采样周期（秒）
    output_limits: Sequence[float] = (-1e9, 1e9)
    rate_limit: Optional[float] = None      # 输出变化率限制（单位/秒），None 表示不限制
    bias: float = 0.0                       # 输出偏置/工作点前馈
    derivative_on: str = "measurement"      # measurement（无设定值冲击）/ error
    derivative_filter_tau: float = 0.02     # 微分一阶滤波时间常数（秒）
    setpoint_weight: float = 1.0            # 比例项设定值权重 b（2 自由度 PID），1 为标准
    anti_windup: str = "conditional"        # conditional / back_calculation / clamp / none
    tracking_time: Optional[float] = None   # 反算抗饱和的跟踪时间 Tt（秒），None=自动
    integral_limit: Optional[float] = None  # clamp 模式下积分项输出贡献上限（输出单位）
    error_deadband: float = 0.0             # 误差死区（|e| 小于该值视为 0），常见于竞赛固件
    deadband_zero_output: bool = False      # True：误差在死区内时直接输出 bias 且不积分（江协课程 11 的“输入死区”写法）
    form: str = "positional"                # positional 位置式 / incremental 增量式（Δu 累加，天然抗积分饱和）
    integral_separation: Optional[float] = None  # 积分分离阈值：|e| ≥ 阈值时积分清零、不累加（课程 07）
    variable_integral_k: Optional[float] = None  # 变速积分：积分增量乘 C=1/(k|e|+1)（课程 08）
    integral_state_limit: Optional[float] = None  # 误差积分 ∫e·dt 的上下限（课程 06 的积分限幅，单位 测量值·秒）
    output_offset: float = 0.0              # 输出偏移/静摩擦补偿：PID 输出为正加 offset、为负减 offset（课程 11）

    def effective_gains(self):
        kp, ki, kd = float(self.kp), float(self.ki), float(self.kd)
        mode = self.mode.upper()
        if mode not in MODES:
            raise ValueError(f"未知控制器结构 {self.mode}")
        if "I" not in mode:
            ki = 0.0
        if "D" not in mode:
            kd = 0.0
        return kp, ki, kd

    def to_dict(self):
        d = asdict(self)
        d["output_limits"] = list(self.output_limits)
        return d

    @classmethod
    def from_dict(cls, data: dict) -> "ControllerConfig":
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        cfg = cls(**known)
        cfg.output_limits = tuple(float(x) for x in cfg.output_limits)
        return cfg


def validate_controller(cfg: ControllerConfig) -> list[str]:
    """返回错误列表（空表示合法）。"""
    errors = []
    for name in ("kp", "ki", "kd", "dt", "bias", "derivative_filter_tau", "setpoint_weight", "error_deadband"):
        value = getattr(cfg, name)
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
            errors.append(f"{name} 必须是有限数值")
    if errors:
        return errors
    for name in ("kp", "ki", "kd"):
        if getattr(cfg, name) < 0:
            errors.append(f"{name} 在本约定下是非负幅值；控制方向请用 direction=-1 表示")
    if cfg.mode.upper() not in MODES:
        errors.append("mode 只能是 P/PI/PD/PID")
    if cfg.direction not in (1, -1):
        errors.append("direction 只能是 +1 或 -1")
    if cfg.dt <= 0:
        errors.append("采样周期 dt 必须为正")
    lo, hi = cfg.output_limits
    if not (math.isfinite(lo) and math.isfinite(hi)) or lo >= hi:
        errors.append("输出限幅必须为有限值且下限小于上限")
    if cfg.rate_limit is not None and (not math.isfinite(cfg.rate_limit) or cfg.rate_limit <= 0):
        errors.append("输出变化率限制必须为正数或留空")
    if cfg.derivative_on not in ("measurement", "error"):
        errors.append("derivative_on 只能是 measurement 或 error")
    if cfg.anti_windup not in ANTI_WINDUP:
        errors.append("anti_windup 取值无效")
    if cfg.derivative_filter_tau < 0:
        errors.append("微分滤波时间常数不能为负")
    if not 0 <= cfg.setpoint_weight <= 1.5:
        errors.append("设定值权重 b 建议在 0~1.5 之间")
    if cfg.error_deadband < 0:
        errors.append("误差死区不能为负")
    if cfg.form not in ("positional", "incremental"):
        errors.append("form 只能是 positional（位置式）或 incremental（增量式）")
    for name in ("integral_separation", "variable_integral_k", "integral_state_limit"):
        v = getattr(cfg, name)
        if v is not None and (not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0):
            errors.append(f"{name} 必须为正数或留空")
    if not isinstance(cfg.output_offset, (int, float)) or not math.isfinite(cfg.output_offset) or cfg.output_offset < 0:
        errors.append("输出偏移必须是非负有限数")
    return errors


class PIDController:
    """离散 PID。默认设置（conditional、测量侧微分、b=1、无速率限制）与资料包评测器逐步一致。"""

    def __init__(self, cfg: ControllerConfig):
        self.cfg = cfg
        self.kp, self.ki, self.kd = cfg.effective_gains()
        self.low, self.high = (float(x) for x in cfg.output_limits)
        self.reset()

    def reset(self, integral: float = 0.0):
        self.integral = integral
        self.previous_y = None
        self.previous_e = None
        self.derivative = 0.0
        self.previous_u = None
        self.previous_e2 = 0.0
        self.last_terms = (0.0, 0.0, 0.0)

    def set_gains(self, kp: float, ki: float, kd: float):
        """无扰切换增益：保持积分项输出贡献连续。"""
        old_ui = self.ki * self.integral
        self.kp, self.ki, self.kd = kp, ki, kd
        self.integral = old_ui / ki if ki > 0 else 0.0

    def _incremental(self, error: float):
        """增量式：Δu = Kp(e−e1) + Ki·dt·e + Kd/dt·(e−2e1+e2)，u = u_prev + direction·Δu。
        e1、e2 初值为 0（与课程 03/05 的全局变量初值一致），输出限幅后保存，天然不会积分饱和。"""
        cfg = self.cfg
        e1 = self.previous_e if self.previous_e is not None else 0.0
        e2 = self.previous_e2
        du = self.kp * (error - e1) + self.ki * cfg.dt * error + self.kd / cfg.dt * (error - 2 * e1 + e2)
        prev = self.previous_u if self.previous_u is not None else cfg.bias
        raw_u = prev + cfg.direction * du
        u = raw_u
        if cfg.rate_limit is not None and self.previous_u is not None:
            step = cfg.rate_limit * cfg.dt
            u = clamp(u, self.previous_u - step, self.previous_u + step)
        u = clamp(u, self.low, self.high)
        self.previous_e2 = e1
        self.previous_e = error
        self.previous_u = u
        return u, raw_u

    def update(self, target: float, measured: float):
        cfg = self.cfg
        dt = cfg.dt
        direction = cfg.direction
        error = target - measured
        in_deadband = cfg.error_deadband > 0 and abs(error) < cfg.error_deadband
        if in_deadband and not cfg.deadband_zero_output:
            error = 0.0
        if cfg.form == "incremental":
            if in_deadband and cfg.deadband_zero_output:
                error = 0.0
            self.previous_y = measured
            return self._incremental(error)
        # 微分（测量侧时取 dy/dt，代入公式时为 -Kd*dy/dt；误差侧时转为 -de/dt 以共用符号）
        if cfg.derivative_on == "measurement":
            raw_d = 0.0 if self.previous_y is None else (measured - self.previous_y) / dt
        else:
            raw_d = 0.0 if self.previous_e is None else -(error - self.previous_e) / dt
        tau = cfg.derivative_filter_tau
        alpha = dt / (tau + dt) if tau > 0 else 1.0
        self.derivative += alpha * (raw_d - self.derivative)
        p_error = error if cfg.setpoint_weight == 1.0 else (cfg.setpoint_weight * target - measured)
        p_term = self.kp * p_error
        d_term = -self.kd * self.derivative

        if in_deadband and cfg.deadband_zero_output:
            # 输入死区（课程 11）：直接输出 bias，不积分；误差/测量历史照常更新
            self.previous_y = measured
            self.previous_e = error
            u = clamp(cfg.bias, self.low, self.high)
            self.previous_u = u
            self.last_terms = (0.0, direction * self.ki * self.integral, 0.0)
            return u, cfg.bias

        mode = cfg.anti_windup
        if cfg.integral_separation is not None and abs(error) >= cfg.integral_separation:
            self.integral = 0.0          # 积分分离：误差大时清零且不累加
            candidate_i = 0.0
            mode = "frozen"
        else:
            gain_c = 1.0 / (cfg.variable_integral_k * abs(error) + 1.0) if cfg.variable_integral_k else 1.0
            candidate_i = self.integral + gain_c * error * dt
        if mode == "conditional":
            candidate_u = cfg.bias + direction * (p_term + self.ki * candidate_i + d_term)
            delta_u_i = direction * self.ki * (candidate_i - self.integral)
            further = (candidate_u > self.high and delta_u_i > 0) or (candidate_u < self.low and delta_u_i < 0)
            if not further:
                self.integral = candidate_i
        elif mode == "clamp":
            self.integral = candidate_i
            if cfg.integral_limit is not None and self.ki > 0:
                bound = abs(cfg.integral_limit) / self.ki
                self.integral = clamp(self.integral, -bound, bound)
        elif mode == "none":
            self.integral = candidate_i
        # back_calculation 在得到饱和输出后修正
        if cfg.integral_state_limit is not None and mode != "back_calculation":
            lim = cfg.integral_state_limit
            self.integral = clamp(self.integral, -lim, lim)

        raw_u = cfg.bias + direction * (p_term + self.ki * self.integral + d_term)
        if cfg.output_offset:
            v = raw_u - cfg.bias
            if v > 0:
                raw_u += cfg.output_offset
            elif v < 0:
                raw_u -= cfg.output_offset
        u = raw_u
        if cfg.rate_limit is not None and self.previous_u is not None:
            step = cfg.rate_limit * dt
            u = clamp(u, self.previous_u - step, self.previous_u + step)
        u = clamp(u, self.low, self.high)
        if mode == "back_calculation":
            self.integral = candidate_i
            if self.ki > 0:
                tt = cfg.tracking_time
                if tt is None or tt <= 0:
                    # 常用经验：Tt = sqrt(Ti*Td)，无 D 时取 Ti
                    ti = self.kp / self.ki if self.kp > 0 else 1.0
                    td = self.kd / self.kp if self.kp > 0 else 0.0
                    tt = math.sqrt(ti * td) if td > 0 else ti
                    tt = max(tt, dt)
                # 修正量换算到积分状态：Δ(dir*Ki*I) = (u - raw_u)*dt/Tt
                self.integral += (u - raw_u) * dt / tt / (direction * self.ki)
        self.previous_y = measured
        self.previous_e = error
        self.previous_u = u
        self.last_terms = (direction * p_term, direction * self.ki * self.integral, direction * d_term)
        return u, raw_u


def convert_forms(kp: float, ki: float, kd: float, dt: float, derivative_filter_tau: float = 0.0, direction: int = 1):
    """把规范并联增益换算成常见的其他形式，供固件/MATLAB/PLC 使用。"""
    out = {
        "parallel": {"Kp": kp, "Ki": ki, "Kd": kd, "说明": "u = Kp*e + Ki*∫e dt + Kd*de/dt（本软件规范形式，direction 另计）"},
        "direction": direction,
    }
    if kp > 0:
        ti = kp / ki if ki > 0 else math.inf
        td = kd / kp
        out["ideal_standard"] = {
            "Kc": kp, "Ti_s": ti if math.isfinite(ti) else None, "Td_s": td,
            "说明": "u = Kc*(e + 1/Ti*∫e dt + Td*de/dt)，常见于 PLC/工业调节器（Ti=∞ 表示无积分）",
        }
        # 串联（相互作用）形式：仅当 Ti >= 4Td 时存在实数解
        if ki > 0 and kd > 0 and math.isfinite(ti) and ti >= 4 * td:
            root = math.sqrt(1 - 4 * td / ti)
            kc_s = kp / 2 * (1 + root)
            ti_s = ti / 2 * (1 + root)
            td_s = ti / 2 * (1 - root)
            out["series_interacting"] = {"Kc'": kc_s, "Ti'_s": ti_s, "Td'_s": td_s,
                                         "说明": "u = Kc'(1+1/(Ti's))(1+Td's)e"}
        elif ki > 0 and kd > 0:
            out["series_interacting"] = {"说明": "Ti < 4Td，串联形式无实数解，不能换算"}
    else:
        out["ideal_standard"] = {"说明": "Kp=0 时无法换算为 Kc/Ti/Td 形式"}
    # 位置式离散预乘系数（大量 STM32/Arduino 代码的写法）
    out["discrete_positional"] = {
        "Kp": kp, "Ki_times_T": ki * dt, "Kd_div_T": kd / dt, "T_s": dt,
        "说明": "u = Kp*e[k] + (Ki*T)*Σe + (Kd/T)*(e[k]-e[k-1])；若固件把 T 预乘进参数，应填写这里的数值",
    }
    # 增量式：Δu = q0 e[k] + q1 e[k-1] + q2 e[k-2]
    a = ki * dt
    b = kd / dt
    out["discrete_incremental"] = {
        "Kp": kp, "Ki_times_T": a, "Kd_div_T": b,
        "q0": kp + a + b, "q1": -(kp + 2 * b), "q2": b,
        "说明": "Δu[k] = Kp(e[k]-e[k-1]) + Ki*T*e[k] + Kd/T(e[k]-2e[k-1]+e[k-2]) = q0e[k]+q1e[k-1]+q2e[k-2]",
    }
    n = (1.0 / derivative_filter_tau) if derivative_filter_tau > 0 else None
    out["matlab_simulink"] = {
        "P": kp, "I": ki, "D": kd, "N": n,
        "说明": "Simulink PID 模块（Parallel 形式）：P + I/s + D*N/(1+N/s)，N=1/微分滤波时间常数；Simulink 为误差侧微分，可在模块中设置设定值权重 c=0 实现测量侧微分",
    }
    return out
