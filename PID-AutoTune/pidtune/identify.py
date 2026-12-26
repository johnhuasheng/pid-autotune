"""辨识实验与经典整定规则。

- 开环阶跃实验、继电反馈实验（Åström–Hägglund）在对象上真实运行并记录数据；
- 从数据拟合 FOPDT / SOPDT / IPDT 模型（任意已知输入激励，最小二乘 + Nelder–Mead）；
- 经典规则：ZN、Cohen-Coon、CHR、AMIGO、SIMC、IMC/λ、Tyreus-Luyben 等。
所有规则结果只作为搜索初值或建议，必须经仿真/实验验证。
"""
from __future__ import annotations

import math
import random
from typing import Callable, Dict, List, Optional, Sequence

from .plants import Plant


# ------------------------------------------------------------- 通用 Nelder–Mead
def nelder_mead(f: Callable[[List[float]], float], x0: Sequence[float], step=0.3, max_evals=200,
                tol=1e-7, lower=None, upper=None, should_stop: Callable[[], bool] = None):
    n = len(x0)

    def clip(x):
        if lower is None:
            return list(x)
        return [min(max(v, lo), hi) for v, lo, hi in zip(x, lower, upper)]

    pts = [clip(x0)]
    for i in range(n):
        x = list(x0)
        x[i] += step if not isinstance(step, (list, tuple)) else step[i]
        pts.append(clip(x))
    vals = [f(p) for p in pts]
    evals = n + 1
    while evals < max_evals:
        if should_stop and should_stop():
            break
        order = sorted(range(n + 1), key=lambda i: vals[i])
        pts = [pts[i] for i in order]
        vals = [vals[i] for i in order]
        if abs(vals[-1] - vals[0]) <= tol * (abs(vals[0]) + tol) and \
                max(max(abs(a - b) for a, b in zip(p, pts[0])) for p in pts[1:]) < 1e-4:
            break
        centroid = [sum(p[i] for p in pts[:-1]) / n for i in range(n)]
        xr = clip([c + (c - w) for c, w in zip(centroid, pts[-1])])
        fr = f(xr); evals += 1
        if fr < vals[0]:
            xe = clip([c + 2 * (c - w) for c, w in zip(centroid, pts[-1])])
            fe = f(xe); evals += 1
            if fe < fr:
                pts[-1], vals[-1] = xe, fe
            else:
                pts[-1], vals[-1] = xr, fr
        elif fr < vals[-2]:
            pts[-1], vals[-1] = xr, fr
        else:
            xc = clip([c + 0.5 * (w - c) for c, w in zip(centroid, pts[-1])])
            fc = f(xc); evals += 1
            if fc < vals[-1]:
                pts[-1], vals[-1] = xc, fc
            else:
                for i in range(1, n + 1):
                    pts[i] = clip([b + 0.5 * (p - b) for b, p in zip(pts[0], pts[i])])
                    vals[i] = f(pts[i]); evals += 1
    best = min(range(len(vals)), key=lambda i: vals[i])
    return pts[best], vals[best], evals


# ------------------------------------------------------------- 在对象上运行开环/继电实验
def _open_loop_run(case: dict, input_law: Callable, duration: float, seed: int = 0, signal: Optional[str] = None):
    dt = case["dt"]
    plant = Plant(case["plant"])
    signal = signal or case.get("signal") or plant.primary_signal()
    state = plant.initial_state(case["initial_y"], case.get("initial_state"))
    delay_n = round((case["plant"].get("delay_s", 0) or 0) / dt)
    from collections import deque
    u0 = case.get("u_initial", case.get("bias", 0) or 0)
    q = deque([u0] * delay_n)
    rng = random.Random(seed)
    noise = case.get("measurement_noise_std", 0)
    lo_s, hi_s = case.get("state_limits") or (-math.inf, math.inf)
    t_list, u_list, y_list, ym_list = [], [], [], []
    status, reason = "completed", None
    for i in range(int(round(duration / dt))):
        t = i * dt
        y = plant.outputs(state)[signal]
        ym = y + rng.gauss(0, noise)
        if not math.isfinite(y) or not lo_s <= y <= hi_s:
            status, reason = "aborted", "state_limit"
            break
        u = input_law(t, ym)
        t_list.append(t); u_list.append(u); y_list.append(y); ym_list.append(ym)
        applied = u
        if delay_n:
            q.append(u); applied = q.popleft()
        state = plant.step(state, applied, dt, 0.0)
        if any(not math.isfinite(x) for x in state):
            status, reason = "aborted", "nonfinite"
            break
    return {"t": t_list, "u": u_list, "y": y_list, "y_measured": ym_list, "status": status, "stop_reason": reason, "signal": signal}


def step_test(case: dict, step_fraction: float = 0.2, duration: Optional[float] = None, seed: int = 0):
    """开环阶跃实验：在偏置附近给输入一个阶跃，记录响应。不稳定/积分对象可能越界中止。"""
    lo, hi = case["output_limits"]
    u0 = min(max(case.get("u_initial", case.get("bias", 0) or 0), lo), hi)
    du = step_fraction * (hi - lo)
    if u0 + du > hi:
        du = -du
    duration = duration or case["duration_s"]
    t_step = min(1.0, duration * 0.05)
    run = _open_loop_run(case, lambda t, y: u0 if t < t_step else u0 + du, duration, seed)
    run.update({"kind": "step_test", "u0": u0, "du": du, "t_step": t_step})
    return run


def relay_test(case: dict, amplitude_fraction: float = 0.9, hysteresis: Optional[float] = None,
               duration: Optional[float] = None, seed: int = 0, max_cycles: int = 8):
    """继电反馈实验（带偏置自适应）：u = u0 ± h，按误差符号切换，测极限增益 Ku 与振荡周期 Pu。

    黑箱下不知道维持设定值所需的输入，所以继电幅值取 amplitude_fraction×量程（默认 90%，保证跨过平衡点），
    从第 2 个完整周期起把 u0 更新为上一周期的平均输入，使振荡趋于对称；继电电平超出量程时被限幅，
    分析时按实际高低电平计算等效幅值，只用最后几个周期。实物上请按安全情况减小幅值。闭环进行，适合实物（幅值与安全范围应由用户确认）。
    """
    lo, hi = case["output_limits"]
    span = hi - lo
    direction = case.get("direction", 1)
    sp = case["target"] if "target" in case else case["initial_y"]
    noise = case.get("measurement_noise_std", 0)
    eps = hysteresis if hysteresis is not None else max(3 * noise, 1e-6 * max(abs(sp), 1))
    h_target = amplitude_fraction * span / 2
    st = {"s": 1, "u0": (lo + hi) / 2, "h": h_target, "switch_t": [], "sum_u": 0.0, "n_u": 0, "last_switch_k": None, "k": 0,
          "adapt": []}

    def law(t, y):
        e = sp - y
        prev = st["s"]
        if e > eps:
            st["s"] = 1
        elif e < -eps:
            st["s"] = -1
        if st["s"] != prev:
            st["switch_t"].append(t)
            # 每两个切换为一个完整周期：更新偏置与幅值
            if len(st["switch_t"]) % 2 == 1 and st["n_u"] > 0:
                if len(st["switch_t"]) >= 5:  # 跳过起始过渡周期
                    st["u0"] = min(max(st["sum_u"] / st["n_u"], lo), hi)
                    st["adapt"].append({"t": t, "u0": st["u0"]})
                st["sum_u"], st["n_u"] = 0.0, 0
        u = min(max(st["u0"] + direction * st["s"] * st["h"], lo), hi)
        st["sum_u"] += u
        st["n_u"] += 1
        return u

    duration = duration or case["duration_s"]
    run = _open_loop_run(case, law, duration, seed)
    run.update({"kind": "relay_test", "u0": st["u0"], "h": st["h"], "hysteresis": eps, "setpoint": sp, "bias_adaptation": st["adapt"]})
    u = run["u"]; y = run["y"]; t = run["t"]
    sw = st["switch_t"]
    run["analysis"] = None
    if len(sw) >= 8:
        last = sw[-5:]
        periods = [last[i + 2] - last[i] for i in range(len(last) - 2)]
        pu = sum(periods) / len(periods)
        seg = [yy for tt, yy in zip(t, y) if tt >= last[0]]
        useg = [uu for tt, uu in zip(t, u) if tt >= last[0]]
        a = (max(seg) - min(seg)) / 2
        h = (max(useg) - min(useg)) / 2
        if a > 0 and pu > 0:
            core = math.sqrt(max(a * a - eps * eps, (a * 0.05) ** 2))
            ku = 4 * h / (math.pi * core)
            run["analysis"] = {"Ku": ku, "Pu": pu, "amplitude": a, "relay_h": h, "relay_u0": st["u0"], "cycles": len(sw) // 2,
                               "note": "继电描述函数近似（偏置自适应后取最后几个周期），Ku/Pu 为估计值"}
    return run


# ------------------------------------------------------------- 模型拟合
def _simulate_model(model: str, params: Sequence[float], t: List[float], u: List[float], u0: float, y0: float):
    """离散化（前向欧拉，按数据时间步）的 FOPDT/SOPDT/IPDT 响应。"""
    n = len(t)
    if model == "fopdt":
        K, tau, theta = params
        x = 0.0; out = []
        for i in range(n):
            out.append(y0 + x)
            if i + 1 < n:
                h = t[i + 1] - t[i]
                td = t[i] - theta
                ui = _interp(t, u, td, u0) - u0
                x += h * (K * ui - x) / tau
        return out
    if model == "sopdt":
        K, tau1, tau2, theta = params
        x1 = x2 = 0.0; out = []
        for i in range(n):
            out.append(y0 + x2)
            if i + 1 < n:
                h = t[i + 1] - t[i]
                ui = _interp(t, u, t[i] - theta, u0) - u0
                # 半隐式提高稳定性
                x1 = (x1 + h * K * ui / tau1) / (1 + h / tau1)
                x2 = (x2 + h * x1 / tau2) / (1 + h / tau2)
        return out
    if model == "ipdt":
        Kv, theta = params
        x = 0.0; out = []
        for i in range(n):
            out.append(y0 + x)
            if i + 1 < n:
                h = t[i + 1] - t[i]
                x += h * Kv * (_interp(t, u, t[i] - theta, u0) - u0)
        return out
    raise ValueError(model)


def _interp(t, v, x, default):
    if x < t[0]:
        return default
    lo, hi = 0, len(t) - 1
    if x >= t[hi]:
        return v[hi]
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if t[mid] <= x:
            lo = mid
        else:
            hi = mid
    return v[lo]  # 零阶保持


def fit_model(t: List[float], u: List[float], y: List[float], model: str = "fopdt", validation_fraction: float = 0.3):
    """用已知输入 u 和输出 y 拟合模型；返回参数、拟合度（训练/验证）与说明。"""
    if len(t) < 20:
        raise ValueError("数据点太少（<20），无法可靠辨识")
    n = len(t)
    split = int(n * (1 - validation_fraction)) if validation_fraction > 0 else n
    u0, y0 = u[0], y[0]
    du_total = max(u) - min(u)
    if du_total <= 0:
        raise ValueError("输入没有变化（u 恒定），数据不含激励，无法辨识对象")
    span = t[-1] - t[0]
    dy = y[-1] - y0
    k_guess = dy / ((sum(u[-max(1, n // 10):]) / max(1, n // 10)) - u0 or du_total)
    tt, uu, yy = t[:split], u[:split], y[:split]
    dt_med = sorted(t[i + 1] - t[i] for i in range(n - 1))[(n - 1) // 2]

    if model == "fopdt":
        x0 = [math.copysign(math.log10(abs(k_guess) + 1e-9), 1), math.log10(span / 5), math.log10(max(span / 50, dt_med))]
        sign = 1 if k_guess >= 0 else -1

        def unpack(x):
            return [sign * 10 ** x[0], 10 ** x[1], max(10 ** x[2] - dt_med, 0.0)]
    elif model == "sopdt":
        sign = 1 if k_guess >= 0 else -1
        x0 = [math.log10(abs(k_guess) + 1e-9), math.log10(span / 6), math.log10(span / 30), math.log10(max(span / 50, dt_med))]

        def unpack(x):
            return [sign * 10 ** x[0], 10 ** x[1], 10 ** x[2], max(10 ** x[3] - dt_med, 0.0)]
    elif model == "ipdt":
        slope = (y[-1] - y[n // 2]) / max(t[-1] - t[n // 2], 1e-9)
        kv = slope / ((sum(u[n // 2:]) / len(u[n // 2:]) - u0) or du_total)
        sign = 1 if kv >= 0 else -1
        x0 = [math.log10(abs(kv) + 1e-12), math.log10(max(span / 50, dt_med))]

        def unpack(x):
            return [sign * 10 ** x[0], max(10 ** x[1] - dt_med, 0.0)]
    else:
        raise ValueError("model 只能是 fopdt / sopdt / ipdt")

    def sse(x):
        try:
            pred = _simulate_model(model, unpack(x), tt, uu, u0, y0)
        except (OverflowError, ZeroDivisionError):
            return 1e300
        s = 0.0
        for a, b in zip(pred, yy):
            d = a - b
            s += d * d
            if s > 1e300:
                return 1e300
        return s

    best_x, best_f = x0, sse(x0)
    for restart in range(3):
        x, fval, _ = nelder_mead(sse, best_x, step=0.5 / (restart + 1), max_evals=400)
        if fval < best_f:
            best_x, best_f = x, fval
    params = unpack(best_x)
    pred = _simulate_model(model, params, t, u, u0, y0)

    # NRMSE 拟合度：分母用整段数据的标准差（验证段常常是平稳段，用它自身的方差会让拟合度失去意义）
    mean_all = sum(y) / n
    std_all = math.sqrt(sum((z - mean_all) ** 2 for z in y) / n) or 1e-12

    def fit_pct(a, b):
        rms = math.sqrt(sum((x - z) ** 2 for x, z in zip(a, b)) / len(b))
        return 100 * (1 - rms / std_all)

    train_fit = fit_pct(pred[:split], y[:split])
    val_fit = fit_pct(pred[split:], y[split:]) if split < n - 5 else None
    names = {"fopdt": ["K", "tau", "theta"], "sopdt": ["K", "tau1", "tau2", "theta"], "ipdt": ["Kv", "theta"]}[model]
    return {
        "model": model, "params": dict(zip(names, params)),
        "fit_train_percent": train_fit, "fit_validation_percent": val_fit,
        "prediction": pred, "u0": u0, "y0": y0,
        "note": "拟合度 = 100×(1 − 残差均方根/整段数据标准差)，100% 为完全吻合；验证段为未参与拟合的后 {:.0f}% 数据".format(validation_fraction * 100),
    }


def fopdt_from_step_run(run: dict) -> Optional[dict]:
    """从阶跃实验数据拟合 FOPDT（若响应持续上升则改用 IPDT）。"""
    if run["status"] != "completed" or len(run["t"]) < 20:
        return None
    y = run["y_measured"]
    n = len(y)
    tail = y[int(n * 0.85):]
    mid = y[int(n * 0.6):int(n * 0.75)]
    slope_tail = (sum(tail) / len(tail) - sum(mid) / len(mid))
    total = y[-1] - y[0]
    if total != 0 and abs(slope_tail) > 0.15 * abs(total):
        return fit_model(run["t"], run["u"], y, "ipdt", validation_fraction=0.0)
    return fit_model(run["t"], run["u"], y, "fopdt", validation_fraction=0.0)


# ------------------------------------------------------------- 整定规则
def _ideal_to_parallel(kc, ti, td):
    ki = kc / ti if ti and math.isfinite(ti) and ti > 0 else 0.0
    return [kc, ki, kc * td]


def rules_from_fopdt(K: float, tau: float, theta: float, dt: float = 0.0) -> List[dict]:
    """FOPDT 规则集合。θ 加上半个采样周期（零阶保持等效滞后）。"""
    k = abs(K)
    if k <= 0 or tau <= 0:
        return []
    th = max(theta + dt / 2, 1e-6)
    out = []

    def add(name, kind, kc, ti, td=0.0, note=""):
        if kc > 0 and math.isfinite(kc):
            g = _ideal_to_parallel(kc, ti, td)
            if kind == "PI":
                g[2] = 0.0
            if kind == "P":
                g = [kc, 0.0, 0.0]
            if kind == "PD":
                g[1] = 0.0
            out.append({"rule": name, "structure": kind, "gains": g, "note": note})

    r = th / tau
    # 保守规则放在最前：首次在实物上试用时推荐（闭环时间常数不快于开环）
    lam_c = max(tau, 3 * th)
    add("IMC 保守（λ=max(τ,3θ)，首次上实物推荐）", "PI", tau / (k * (lam_c + th)), tau, 0.0, "闭环大约与开环一样快，余量大")
    add("SIMC 稳健(τc=max(τ/2,2θ))", "PI", tau / (k * (max(tau / 2, 2 * th) + th)), min(tau, 4 * (max(tau / 2, 2 * th) + th)), 0.0,
        "比 IMC 保守略快")
    add("Ziegler-Nichols 阶跃响应", "PID", 1.2 * tau / (k * th), 2 * th, 0.5 * th, "响应快、超调较大；θ 很小时增益极大，慎用于实物")
    add("Ziegler-Nichols 阶跃响应", "PI", 0.9 * tau / (k * th), th / 0.3)
    add("Cohen-Coon", "PID", (tau / (k * th)) * (4 / 3 + r / 4), th * (32 + 6 * r) / (13 + 8 * r), th * 4 / (11 + 2 * r))
    add("CHR 0%超调（设定值）", "PID", 0.6 * tau / (k * th), tau, 0.5 * th)
    add("CHR 0%超调（设定值）", "PI", 0.35 * tau / (k * th), 1.2 * tau)
    add("AMIGO", "PI", 0.15 / k + (0.35 - th * tau / (th + tau) ** 2) * tau / (k * th),
        0.35 * th + 13 * th * tau ** 2 / (tau ** 2 + 12 * th * tau + 7 * th ** 2), 0.0, "鲁棒性好（Ms≈1.4）")
    add("AMIGO", "PID", (0.2 + 0.45 * tau / th) / k, (0.4 * th + 0.8 * tau) / (th + 0.1 * tau) * th, 0.5 * th * tau / (0.3 * th + tau))
    for label, tc in (("SIMC(τc=θ)", th), ("SIMC 稳健(τc=2θ)", 2 * th)):
        kc = tau / (k * (tc + th))
        add(label, "PI", kc, min(tau, 4 * (tc + th)))
    lam = max(0.5 * tau, 1.5 * th)
    add("IMC/λ 整定(λ=max(0.5τ,1.5θ))", "PI", tau / (k * (lam + th)), tau)
    add("P 控制（1/4 衰减近似）", "P", tau / (k * th) if th > 0 else 1 / k, 0)
    return out


def rules_from_sopdt(K, tau1, tau2, theta, dt=0.0):
    k = abs(K)
    th = max(theta + dt / 2, 1e-6)
    out = []
    t1, t2 = max(tau1, tau2), min(tau1, tau2)
    for label, tc in (("SIMC-PID 串联(τc=θ)", th), ("SIMC-PID 稳健(τc=2θ)", 2 * th)):
        kc = t1 / (k * (tc + th))
        ti = min(t1, 4 * (tc + th))
        td = t2
        # 串联 → 并联：Kc' = Kc(1+Td/Ti)，Ti' = Ti+Td，Td' = Ti Td/(Ti+Td)
        kcp = kc * (1 + td / ti)
        tip = ti + td
        tdp = ti * td / (ti + td)
        out.append({"rule": label, "structure": "PID", "gains": _ideal_to_parallel(kcp, tip, tdp), "note": "二阶对象 SIMC"})
    # 半规则近似为 FOPDT
    out += [dict(r, rule=r["rule"] + "（半规则降阶）") for r in rules_from_fopdt(K, t1 + t2 / 2, theta + t2 / 2, dt)]
    return out


def rules_from_ipdt(Kv: float, theta: float, dt: float = 0.0) -> List[dict]:
    kv = abs(Kv)
    th = max(theta + dt / 2, 1e-6)
    out = []
    for label, tc in (("SIMC 积分对象(τc=θ)", th), ("SIMC 积分对象稳健(τc=2θ)", 2 * th), ("积分对象保守(τc=10θ，首次上实物)", 10 * th)):
        kc = 1 / (kv * (tc + th))
        out.append({"rule": label, "structure": "PI", "gains": _ideal_to_parallel(kc, 4 * (tc + th), 0)[:2] + [0.0], "note": ""})
        out.append({"rule": label.replace("积分对象", "积分对象 P"), "structure": "P", "gains": [kc, 0, 0], "note": "无积分可避免积分对象超调"})
    out.append({"rule": "Ziegler-Nichols（积分对象）", "structure": "PID", "gains": _ideal_to_parallel(1.2 / (kv * th), 2 * th, 0.5 * th), "note": ""})
    return out


def rules_from_ultimate(ku: float, pu: float) -> List[dict]:
    if not (ku > 0 and pu > 0):
        return []
    rows = [
        ("Ziegler-Nichols 临界比例", "P", 0.5 * ku, math.inf, 0),
        ("Ziegler-Nichols 临界比例", "PI", 0.45 * ku, pu / 1.2, 0),
        ("Ziegler-Nichols 临界比例", "PID", 0.6 * ku, pu / 2, pu / 8),
        ("Tyreus-Luyben（更稳健）", "PI", ku / 3.2, 2.2 * pu, 0),
        ("Tyreus-Luyben（更稳健）", "PID", ku / 2.2, 2.2 * pu, pu / 6.3),
        ("ZN 少超调", "PID", 0.33 * ku, pu / 2, pu / 3),
        ("ZN 无超调", "PID", 0.2 * ku, pu / 2, pu / 3),
        ("Pessen 积分", "PID", 0.7 * ku, pu / 2.5, 3 * pu / 20),
        ("ZN 临界 PD", "PD", 0.8 * ku, math.inf, pu / 8),
    ]
    out = []
    for name, kind, kc, ti, td in rows:
        g = _ideal_to_parallel(kc, ti, td)
        out.append({"rule": name, "structure": kind, "gains": g, "note": "基于继电/临界实验"})
    return out


def filter_by_mode(rules: List[dict], mode: str) -> List[dict]:
    mode = mode.upper()
    out = []
    for r in rules:
        g = list(r["gains"])
        if "I" not in mode:
            g[1] = 0.0
        if "D" not in mode:
            g[2] = 0.0
        out.append(dict(r, gains=g, applied_mode=mode))
    return out
