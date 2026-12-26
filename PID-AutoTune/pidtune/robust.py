"""鲁棒性：参数摄动工况、噪声种子复测、频域裕度（线性化 + 连续近似）。"""
from __future__ import annotations

import copy
import math
from typing import List, Optional, Sequence

from .plants import Plant, frequency_response
from .sim import simulate

# 每类对象中“时间尺度/惯性”类参数与“增益”类参数（用于 ±20% / ±15% 摄动）
TIME_PARAMS = {
    "first_order": ["tau"], "second_order": [], "position": ["mass"], "tank": ["area"], "sopdt": ["tau1", "tau2"],
    "integrator": [], "transfer_function": [], "dc_motor": ["J"], "buck": ["C"], "maglev": ["m"],
    "ball_beam": ["servo_tau"], "fan_board": ["J", "fan_tau"], "inverted_pendulum": ["motor_tau"],
    "line_follow": ["turn_tau"], "quad_attitude": ["J"], "air_levitation": ["fan_tau"],
}
INVERSE_TIME_PARAMS = {"second_order": ["wn"]}


def make_variant(case: dict, name: str, time_scale: float = 1.0, gain_scale: float = 1.0,
                 noise_scale: float = 1.0, extra_noise: float = 0.0, extra_delay_steps: int = 0) -> dict:
    c = copy.deepcopy(case)
    kind = c["plant"]["kind"]
    p = c["plant"]
    for key in TIME_PARAMS.get(kind, []):
        if key in p:
            p[key] = p[key] * time_scale
    for key in INVERSE_TIME_PARAMS.get(kind, []):
        if key in p:
            p[key] = p[key] / time_scale
    if kind == "transfer_function" and time_scale != 1.0:
        p["time_scale"] = time_scale  # 记录；传递函数时间缩放通过 input_scale 外无法直接表达，见下
    if gain_scale != 1.0:
        p["input_scale"] = p.get("input_scale", 1.0) * gain_scale
    std = c.get("measurement_noise_std", 0) * noise_scale + extra_noise
    if std:
        c["measurement_noise_std"] = std
    if extra_delay_steps:
        p["delay_s"] = (p.get("delay_s", 0) or 0) + extra_delay_steps * c["dt"]
    c["variant"] = {"name": name, "time_scale": time_scale, "gain_scale": gain_scale,
                    "noise_scale": noise_scale, "extra_noise": extra_noise, "extra_delay_steps": extra_delay_steps}
    return c


def search_scenarios(case: dict, level: str = "nominal") -> List[dict]:
    """搜索阶段使用的工况集合（参与优化）。"""
    sc = [dict(case=case, seed=0, name="标称")]
    if level == "robust":
        sc += [
            dict(case=make_variant(case, "时间常数+15%", time_scale=1.15), seed=0, name="时间常数+15%"),
            dict(case=make_variant(case, "增益+10%", gain_scale=1.10), seed=0, name="增益+10%"),
            dict(case=make_variant(case, "增益-10%/时间常数-15%", time_scale=0.85, gain_scale=0.9), seed=0, name="增益-10%/时间常数-15%"),
        ]
        if case.get("measurement_noise_std"):
            sc.append(dict(case=case, seed=5, name="噪声种子5"))
    return sc


def validation_scenarios(case: dict) -> List[dict]:
    """预先固定、不参与搜索的验证集合（按验收文档：种子 0/17/42、时间常数 ±20%、增益 ±15%、噪声加大）。"""
    out = []
    for seed in (0, 17, 42):
        out.append(dict(case=case, seed=seed, name=f"标称·种子{seed}"))
    for ts in (0.8, 1.2):
        out.append(dict(case=make_variant(case, f"时间常数{(ts-1)*100:+.0f}%", time_scale=ts), seed=0, name=f"时间常数{(ts-1)*100:+.0f}%"))
    for gs in (0.85, 1.15):
        out.append(dict(case=make_variant(case, f"增益{(gs-1)*100:+.0f}%", gain_scale=gs), seed=0, name=f"增益{(gs-1)*100:+.0f}%"))
    base = case.get("measurement_noise_std", 0)
    amp = abs(case.get("target", 1) - case.get("initial_y", 0)) or 1
    out.append(dict(case=make_variant(case, "噪声加大", noise_scale=2.0, extra_noise=0 if base else 0.005 * amp), seed=17,
                    name="噪声标准差加大"))
    out.append(dict(case=make_variant(case, "额外滞后2步", extra_delay_steps=2), seed=0, name="额外滞后2个采样"))
    return out


def run_scenarios(case_gains: Sequence[float], scenarios: List[dict], inner_gains=None, cancel=None) -> List[dict]:
    rows = []
    for sc in scenarios:
        res, trace = simulate(sc["case"], case_gains, sc["seed"], inner_gains=inner_gains, cancel=cancel)
        m = res["metrics"]
        rows.append({
            "name": sc["name"], "seed": sc["seed"], "status": res["status"], "stop_reason": res["stop_reason"],
            "iae": m.get("iae"), "normalized_mean_abs_error": m.get("normalized_mean_abs_error"),
            "overshoot_fraction": m.get("overshoot_fraction"), "settling_time_s": m.get("settling_time_s"),
            "tail_mean_abs_error": m.get("tail_mean_abs_error"), "saturation_fraction": m.get("saturation_fraction"),
            "variant": sc["case"].get("variant"),
        })
    return rows


# ------------------------------------------------------------- 频域裕度
def controller_frequency(kp, ki, kd, tau_f, w, derivative_on="measurement"):
    s = 1j * w
    return kp + (ki / s if ki else 0) + (kd * s / (tau_f * s + 1) if kd else 0)


def loop_margins(case: dict, gains: Sequence[float], operating_state=None, operating_u=None):
    """线性化后计算增益裕度/相位裕度/最大灵敏度 Ms。

    近似说明：对象在工作点数值线性化；控制器按连续形式；采样保持以 dt/2 等效滞后计入。
    串级案例不计算（需先闭合内环）。开环不稳定对象的 GM/PM 需结合奈奎斯特判据解读，Ms 仍有参考意义。
    """
    if case.get("cascade"):
        return {"available": False, "reason": "串级结构需按内外环分别分析，暂不提供整体裕度"}
    plant = Plant(case["plant"])
    signal = case.get("signal") or plant.primary_signal()
    if operating_state is None:
        operating_state = plant.initial_state(case.get("target", case["initial_y"]), case.get("initial_state"))
        operating_u = case.get("bias", 0) or 0
    A, B, C = plant.linearize(tuple(operating_state), operating_u, signal)
    kp, ki, kd = gains
    mode = (case.get("controller") or {}).get("mode", "PID").upper()
    if "I" not in mode:
        ki = 0
    if "D" not in mode:
        kd = 0
    tau_f = case.get("derivative_filter_tau_s", 0.02)
    dt = case["dt"]
    sensor = case.get("sensor") or {}
    delay = (case["plant"].get("delay_s", 0) or 0) + (sensor.get("delay_s", 0) or 0) + dt / 2 + (sensor.get("hold_s", 0) or 0) / 2
    direction = case.get("direction", 1)
    # 开环极点不稳定性粗判：A 的特征值实部（用幂迭代代价大，这里用 Gershgorin 不精确；改为检查开环仿真不可行）
    w_hi = math.pi / dt
    w_lo = 1e-4 * w_hi if w_hi > 0 else 1e-4
    n = 700
    ws = [w_lo * (w_hi / w_lo) ** (i / (n - 1)) for i in range(n)]
    pts = []
    prev_phase = None
    for w in ws:
        P = frequency_response(A, B, C, w, delay)
        L = direction * controller_frequency(kp, ki, kd, tau_f, w) * P
        if L != L:  # NaN
            continue
        mag = abs(L)
        ph = math.degrees(math.atan2(L.imag, L.real))
        if prev_phase is not None:
            while ph - prev_phase > 180:
                ph -= 360
            while ph - prev_phase < -180:
                ph += 360
        prev_phase = ph
        pts.append((w, mag, ph, abs(1 / (1 + L)) if abs(1 + L) > 1e-12 else math.inf))
    if len(pts) < 10:
        return {"available": False, "reason": "频率响应计算失败"}
    ms = max(p[3] for p in pts)
    pm = gm = wc = w180 = None
    for a, b in zip(pts, pts[1:]):
        if pm is None and (a[1] - 1) * (b[1] - 1) <= 0 and a[1] != b[1]:
            f = (1 - a[1]) / (b[1] - a[1])
            ph = a[2] + f * (b[2] - a[2])
            wc = a[0] + f * (b[0] - a[0])
            pm = 180 + ph
            pm = (pm + 180) % 360 - 180
        # 相位穿越 -180 + k*360
        ka = math.floor((a[2] + 180) / 360)
        kb = math.floor((b[2] + 180) / 360)
        if gm is None and ka != kb:
            target = 360 * max(ka, kb) - 180
            f = (target - a[2]) / (b[2] - a[2]) if b[2] != a[2] else 0
            mag = a[1] + f * (b[1] - a[1])
            w180 = a[0] + f * (b[0] - a[0])
            gm = 20 * math.log10(1 / mag) if mag > 0 else math.inf
    w_ref = max(wc or 0, w180 or 0)
    w_show = 30 * w_ref if w_ref > 0 else pts[-1][0]
    shown = [p for p in pts if p[0] <= w_show] or pts
    step = max(1, len(shown) // 150)
    bode = [{"w": p[0], "mag_db": 20 * math.log10(max(p[1], 1e-300)), "phase_deg": p[2]} for p in shown[::step]]
    return {
        "available": True, "gain_margin_db": gm, "phase_margin_deg": pm, "crossover_rad_s": wc,
        "phase_crossover_rad_s": w180, "max_sensitivity_Ms": ms,
        "equivalent_delay_s": delay, "bode": bode,
        "note": "数值线性化 + 连续控制器近似（采样保持按 dt/2 滞后计入）；Ms<1.4 很稳健，1.4~2 一般，>2 裕度偏小",
    }


def margins_at_steady_state(case: dict, gains: Sequence[float]):
    """先跑一次标称仿真，若稳定则在终态线性化（适合非线性对象的工作点）。"""
    res, trace = simulate(case, gains, 0)
    if res["status"] == "completed" and trace:
        try:
            return loop_margins(case, gains, res["final_state"], res["final_u"])
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "reason": f"线性化失败：{exc}"}
    try:
        return loop_margins(case, gains)
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": f"线性化失败：{exc}"}


def ultimate_from_model(case: dict) -> Optional[dict]:
    """白箱：由线性化对象的相位 -180° 穿越点求 Ku/Pu（等效于理想继电实验）。"""
    plant = Plant(case["plant"])
    signal = case.get("signal") or plant.primary_signal()
    state = plant.initial_state(case.get("target", case["initial_y"]), case.get("initial_state"))
    A, B, C = plant.linearize(state, case.get("bias", 0) or 0, signal)
    dt = case["dt"]
    delay = (case["plant"].get("delay_s", 0) or 0) + dt / 2
    w_hi = math.pi / dt
    prev = None
    for i in range(1500):
        w = 1e-4 * w_hi * (1e4) ** (i / 1499)
        P = case.get("direction", 1) * frequency_response(A, B, C, w, delay)
        if P != P:
            continue
        ph = math.degrees(math.atan2(P.imag, P.real))
        if prev is not None:
            while ph - prev[1] > 180:
                ph -= 360
            while ph - prev[1] < -180:
                ph += 360
            if prev[1] > -180 >= ph:
                mag = abs(P)
                if mag > 0:
                    return {"Ku": 1 / mag, "Pu": 2 * math.pi / w, "source": "线性化模型相位穿越"}
        prev = (w, ph)
    return None
