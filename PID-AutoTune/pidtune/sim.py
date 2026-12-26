"""闭环仿真引擎（单环 / 串级）。

时序与资料包评测器一致：在采样时刻 t 读取测量 → 控制器计算 → 记录 → 输出经滞后队列
作用于下一段 RK4 积分 → 检查状态越界。未使用扩展字段时与评测器逐点一致（有单元测试）。
"""
from __future__ import annotations

import copy
import math
import random
from collections import deque
from typing import Optional, Sequence

from .controller import ControllerConfig, PIDController, validate_controller
from .metrics import compute_metrics
from .plants import Plant

MAX_SAMPLES = 400_000


def controller_config_from_case(case: dict, gains: Optional[Sequence[float]] = None, loop: str = "outer") -> ControllerConfig:
    """按案例约定构造控制器配置；loop='inner' 时使用串级内环配置。"""
    if loop == "inner":
        inner = dict(case["cascade"]["inner"])
        cfg = ControllerConfig.from_dict(inner)
        cfg.dt = case["dt"]
        if gains is not None:
            cfg.kp, cfg.ki, cfg.kd = (float(x) for x in gains)
        return cfg
    extra = dict(case.get("controller") or {})
    g = list(gains) if gains is not None else list(case.get("baseline_gains", [1, 0, 0]))
    every = int(case["cascade"].get("outer_every", 1)) if case.get("cascade") and loop == "outer" else 1
    cfg = ControllerConfig(
        kp=float(g[0]), ki=float(g[1]), kd=float(g[2]),
        mode=extra.get("mode", "PID"),
        direction=int(case.get("direction", 1)),
        dt=case["dt"] * every,
        output_limits=tuple(float(x) for x in case["output_limits"]),
        rate_limit=extra.get("rate_limit"),
        bias=float(case.get("bias", 0) or 0),
        derivative_on=extra.get("derivative_on", "measurement"),
        derivative_filter_tau=float(case.get("derivative_filter_tau_s", extra.get("derivative_filter_tau", 0.02))),
        setpoint_weight=float(extra.get("setpoint_weight", 1.0)),
        anti_windup=extra.get("anti_windup", "conditional"),
        tracking_time=extra.get("tracking_time"),
        integral_limit=extra.get("integral_limit"),
        error_deadband=float(extra.get("error_deadband", 0.0)),
        deadband_zero_output=bool(extra.get("deadband_zero_output", False)),
        form=extra.get("form", "positional"),
        integral_separation=extra.get("integral_separation"),
        variable_integral_k=extra.get("variable_integral_k"),
        integral_state_limit=extra.get("integral_state_limit"),
        output_offset=float(extra.get("output_offset", 0.0) or 0.0),
    )
    return cfg


def setpoint_function(case: dict):
    """返回 t -> 设定值。默认是评测器的单次阶跃；setpoint_profile 支持多段阶跃/斜坡。"""
    profile = case.get("setpoint_profile")
    y0 = case["initial_y"]
    if not profile:
        step_time, target = case["step_time"], case["target"]
        return lambda t: y0 if t < step_time else target
    points = sorted(profile, key=lambda p: p["t"])

    def f(t):
        value = y0
        for pt in points:
            if t < pt["t"]:
                break
            ramp = float(pt.get("ramp_s", 0) or 0)
            if ramp > 0 and t < pt["t"] + ramp:
                return value + (pt["value"] - value) * (t - pt["t"]) / ramp
            value = pt["value"]
        return value
    return f


def disturbance_function(case: dict):
    legacy = case.get("disturbance") or {}
    items = list(case.get("disturbances") or [])

    def f(t):
        d = legacy.get("value", 0) if t >= legacy.get("at_s", float("inf")) else 0
        for it in items:
            if t < it["t"]:
                continue
            until = it.get("until")
            if until is not None and t >= until:
                continue
            kind = it.get("kind", "step")
            if kind == "sine":
                d += it["value"] * math.sin(2 * math.pi * it.get("freq_hz", 1.0) * (t - it["t"]))
            else:
                d += it["value"]
        return d
    return f


def event_boundaries(case: dict) -> list:
    """分段指标用的事件时刻：设定值变化、扰动开始、对象参数变化。"""
    events = []
    if case.get("setpoint_profile"):
        prev = case["initial_y"]
        for pt in sorted(case["setpoint_profile"], key=lambda p: p["t"]):
            if pt["value"] != prev:
                events.append({"t": pt["t"], "type": "setpoint", "from": prev, "to": pt["value"], "ramp_s": pt.get("ramp_s", 0)})
            prev = pt["value"]
    else:
        events.append({"t": case["step_time"], "type": "setpoint", "from": case["initial_y"], "to": case["target"], "ramp_s": 0})
    legacy = case.get("disturbance")
    if legacy and "at_s" in legacy:
        events.append({"t": legacy["at_s"], "type": "disturbance", "value": legacy.get("value", 0)})
    for it in case.get("disturbances") or []:
        events.append({"t": it["t"], "type": "disturbance", "value": it["value"], "kind": it.get("kind", "step")})
        if it.get("until") is not None:
            events.append({"t": it["until"], "type": "disturbance", "value": -it["value"], "kind": "release"})
    for ev in case.get("plant_events") or []:
        events.append({"t": ev["t"], "type": "plant_change", "set": ev.get("set", {})})
    events.sort(key=lambda e: e["t"])
    return events


class Sensor:
    """测量链：真实值 → 测量滞后 → 采样保持（如相机帧率）→ 噪声 → 量化。"""

    def __init__(self, dt, noise_std=0.0, quantization=0.0, delay_s=0.0, hold_s=0.0, rng=None, offset=0.0):
        self.noise_std = noise_std
        self.q = quantization
        self.delay_n = int(round(delay_s / dt)) if delay_s else 0
        self.hold_n = max(1, int(round(hold_s / dt))) if hold_s else 1
        self.buffer = deque()
        self.held = None
        self.k = 0
        self.rng = rng
        self.offset = offset

    def read(self, y_true):
        # 为与评测器的随机数序列一致：每个采样都调用一次 gauss
        noise = self.rng.gauss(0, self.noise_std)
        y = y_true
        if self.delay_n:
            self.buffer.append(y_true)
            if len(self.buffer) > self.delay_n:
                y = self.buffer.popleft()
            else:
                y = self.buffer[0]
        if self.hold_n > 1:
            if self.k % self.hold_n == 0 or self.held is None:
                self.held = y + noise
            meas = self.held
        else:
            meas = y + noise
        self.k += 1
        meas += self.offset
        if self.q:
            meas = round(meas / self.q) * self.q
        return meas


def validate_case(case: dict) -> list:
    errors = []
    for key in ("dt", "duration_s", "initial_y", "output_limits", "plant"):
        if key not in case:
            errors.append(f"缺少字段 {key}")
    if errors:
        return errors
    dt = case["dt"]
    if not (isinstance(dt, (int, float)) and math.isfinite(dt) and dt > 0):
        errors.append("dt 必须为正的有限数")
        return errors
    n = round(case["duration_s"] / dt)
    if n <= 2:
        errors.append("实验时长太短")
    if n > MAX_SAMPLES:
        errors.append(f"采样点过多（{n}），请增大 dt 或缩短时长（上限 {MAX_SAMPLES}）")
    delay = case["plant"].get("delay_s", 0) or 0
    if delay and abs(round(delay / dt) * dt - delay) > 1e-8:
        errors.append("输入滞后必须是 dt 的整数倍")
    try:
        Plant(case["plant"])
    except Exception as exc:  # noqa: BLE001
        errors.append(f"对象参数错误：{exc}")
    if not case.get("setpoint_profile") and ("step_time" not in case or "target" not in case):
        errors.append("需要 step_time 与 target，或提供 setpoint_profile")
    if case.get("direction", 1) not in (1, -1):
        errors.append("direction 只能为 +1/-1")
    sl = case.get("state_limits")
    if sl and sl[0] >= sl[1]:
        errors.append("状态安全范围下限必须小于上限")
    try:
        errors.extend(validate_controller(controller_config_from_case(case)))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"控制器配置错误：{exc}")
    if case.get("cascade"):
        try:
            errors.extend("内环：" + e for e in validate_controller(controller_config_from_case(case, loop="inner")))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"内环配置错误：{exc}")
        p = Plant(case["plant"])
        if case["cascade"].get("inner_signal") not in p.outputs(p.initial_state(case["initial_y"])):
            errors.append("串级内环测量信号不在对象输出中")
    return errors


def inner_loop_case(case: dict) -> dict:
    """由串级案例生成“只测内环”的实验：外环断开，内环做阶跃测试。"""
    c = copy.deepcopy(case)
    casc = c.pop("cascade")
    test = casc.get("inner_test", {})
    inner = casc["inner"]
    c["id"] = case.get("id", "case") + "-inner"
    c["name"] = (case.get("name", "") + "（内环测试）")
    c["signal"] = casc["inner_signal"]
    if casc.get("inner_scale", 1.0) != 1.0:
        c["signal_scale"] = casc["inner_scale"]
    c["direction"] = inner.get("direction", 1)
    c["output_limits"] = inner["output_limits"]
    c["bias"] = inner.get("bias", 0)
    c["derivative_filter_tau_s"] = inner.get("derivative_filter_tau", 0.02)
    c["controller"] = {k: inner[k] for k in ("mode", "rate_limit", "derivative_on", "anti_windup", "setpoint_weight", "form",
                                             "integral_separation", "variable_integral_k", "integral_state_limit", "output_offset",
                                             "error_deadband", "deadband_zero_output") if k in inner}
    c["initial_y"] = test.get("initial", 0.0)
    c["target"] = test.get("target", 1.0)
    c["step_time"] = test.get("step_time", case.get("step_time", 0.1))
    c["duration_s"] = test.get("duration_s", case["duration_s"])
    c["state_limits"] = test.get("state_limits", c.get("state_limits"))
    c["baseline_gains"] = [inner.get("kp", 1), inner.get("ki", 0), inner.get("kd", 0)]
    c.pop("setpoint_profile", None)
    c.pop("task", None)
    c["settling_band_fraction"] = test.get("settling_band_fraction", case.get("settling_band_fraction", 0.02))
    c.pop("settling_band_abs", None)
    if "initial_state" in test:
        c["initial_state"] = test["initial_state"]
    elif "initial_state" in c:
        c.pop("initial_state")
    c["units"] = {"y": casc.get("inner_unit", ""), "u": (case.get("units") or {}).get("u", "") if isinstance(case.get("units"), dict) else ""}
    c["inner_loop_of"] = case.get("id")
    return c


def simulate(case: dict, gains: Optional[Sequence[float]] = None, seed: int = 0,
             controller: Optional[ControllerConfig] = None, inner_gains: Optional[Sequence[float]] = None,
             cancel=None, record_every: int = 1):
    """运行一次闭环实验，返回 (result, trace)。trace 为逐采样字典列表。"""
    dt = case["dt"]
    plant = Plant(case["plant"])
    signal = case.get("signal") or plant.primary_signal()
    sig_scale = case.get("signal_scale")  # 测量换算（如 计数/秒 → 计数/40ms），默认不缩放
    state = plant.initial_state(case["initial_y"], case.get("initial_state"))
    delay_s = case["plant"].get("delay_s", 0) or 0
    delay_n = round(delay_s / dt)
    if abs(delay_n * dt - delay_s) > 1e-8:
        raise ValueError("输入滞后必须是 dt 的整数倍")
    cascade = case.get("cascade")
    cfg = controller or controller_config_from_case(case, gains)
    outer = PIDController(cfg)
    inner = None
    every = 1
    if cascade:
        icfg = controller_config_from_case(case, inner_gains, loop="inner")
        inner = PIDController(icfg)
        every = max(1, int(cascade.get("outer_every", 1)))
        u_initial = case.get("u_initial", icfg.bias)
    else:
        u_initial = case.get("u_initial", 0)
    delay = deque([u_initial] * delay_n)
    rng = random.Random(seed)
    sensor_cfg = case.get("sensor") or {}
    sensor = Sensor(dt, case.get("measurement_noise_std", 0), sensor_cfg.get("quantization", 0),
                    sensor_cfg.get("delay_s", 0), sensor_cfg.get("hold_s", 0), rng, sensor_cfg.get("offset", 0))
    inner_rng = random.Random(seed + 7919)
    inner_sensor = None
    if cascade:
        inner_sensor = Sensor(dt, cascade.get("inner_noise_std", 0), cascade.get("inner_quantization", 0), 0, 0, inner_rng)
    sp_fn = setpoint_function(case)
    d_fn = disturbance_function(case)
    plant_events = sorted(case.get("plant_events") or [], key=lambda e: e["t"])
    ev_idx = 0
    lo_s, hi_s = case.get("state_limits") or (-math.inf, math.inf)
    trace, status, reason = [], "completed", None
    inner_sp = None
    outer_u = outer_raw = None
    n_total = round(case["duration_s"] / dt)
    if n_total > MAX_SAMPLES:
        raise ValueError("采样点过多")
    u = u_initial
    for i in range(n_total):
        if cancel is not None and i % 2000 == 0 and cancel():
            status, reason = "cancelled", "user_cancelled"
            break
        t = round(i * dt, 10)
        while ev_idx < len(plant_events) and t >= plant_events[ev_idx]["t"]:
            plant.p.update(plant_events[ev_idx].get("set", {}))
            plant._prepare()
            ev_idx += 1
        outs = plant.outputs(state)
        y = outs[signal] if sig_scale is None else outs[signal] * sig_scale
        target = sp_fn(t)
        measured = sensor.read(y)
        if not math.isfinite(measured) or not lo_s <= y <= hi_s:
            status, reason = "aborted", "state_limit_or_nonfinite_measurement"
            break
        rec = {"timestamp_s": t, "setpoint": target, "measurement_y": measured, "plant_y_true": y}
        if cascade:
            yi = outs[cascade["inner_signal"]] * cascade.get("inner_scale", 1.0)
            mi = inner_sensor.read(yi)
            if i % every == 0:
                outer_u, outer_raw = outer.update(target, measured)
                inner_sp = outer_u
            u, raw_u = inner.update(inner_sp, mi)
            rec.update({"inner_setpoint": inner_sp, "inner_measurement": mi, "outer_output": outer_u,
                        "outer_saturated": int(abs(outer_raw - outer_u) > 1e-12)})
        else:
            u, raw_u = outer.update(target, measured)
        if not math.isfinite(u) or not math.isfinite(raw_u):
            status, reason = "aborted", "nonfinite_controller_output"
            break
        dist = d_fn(t)
        rec.update({"output_u": u, "raw_output_u": raw_u, "saturated": int(abs(raw_u - u) > 1e-12), "disturbance": dist})
        if record_every == 1 or i % record_every == 0:
            trace.append(rec)
        applied = u
        if delay_n:
            delay.append(u)
            applied = delay.popleft()
        try:
            next_state = plant.step(state, applied, dt, dist)
        except (OverflowError, ValueError, ZeroDivisionError):
            status, reason = "aborted", "plant_numeric_error"
            break
        if any(not math.isfinite(x) for x in next_state):
            status, reason = "aborted", "predicted_state_limit_or_nonfinite_state"
            break
        y_next = plant.outputs(next_state)[signal] if sig_scale is None else plant.outputs(next_state)[signal] * sig_scale
        if not lo_s <= y_next <= hi_s:
            status, reason = "aborted", "predicted_state_limit_or_nonfinite_state"
            break
        state = next_state
    used = [cfg.kp, cfg.ki, cfg.kd]
    result = {
        "case_id": case.get("id"), "status": status, "stop_reason": reason,
        "gains": used, "inner_gains": [inner.kp, inner.ki, inner.kd] if inner else None,
        "seed": seed, "signal": signal,
        "metrics": compute_metrics(trace, case),
        "final_state": list(state), "final_u": u,
        "evaluation_signal": "plant_y_true（仿真真值，仅仿真可用）",
    }
    return result, trace
