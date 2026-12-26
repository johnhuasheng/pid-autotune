"""一键全自动整定（任意 PTP-1 设备，不需要模板）。

用户只给：执行器输出范围、测量的安全范围（可选：目标值、结构、整定目标、实验次数）。流程：
  1. 静止观测：读设备声明的控制周期，测静止值、噪声、量化步长；
  2. 自适应开环阶跃：响应稳定或接近安全边界就停；响应太小加大阶跃、越界则减小阶跃重试；
  3. 辨识：FOPDT / 积分（IPDT）两种模型，按验证段拟合度和是否稳定下来选择；
  4. 自动生成实验配置（周期、窗口、目标、稳定带、对象模型），用模型仿真挑出不发散的保守初值；
  5. 设备在环整定（范围自动预检收窄），默认“输出平滑”目标；
  6. 复测验证：最佳参数与初值各跑 2 次，按同一评分选最终参数；
  7. 写入最终参数并读回核对，STOP。
所有实验都在测量安全范围内进行，越界立即 STOP；每次写参数都读回核对。
"""
from __future__ import annotations

import math
import re
import statistics
import time
from typing import Optional

from .device import DeviceError, parse_ptp1
from .identify import filter_by_mode, fit_model, rules_from_fopdt, rules_from_ipdt


class AutopilotError(RuntimeError):
    pass


def _quantum(values):
    """测量值的量化步长（整数编码器等）；连续量返回 0。"""
    vals = sorted(set(round(v, 6) for v in values))
    if len(vals) < 2:
        return 0.0
    diffs = [b - a for a, b in zip(vals, vals[1:]) if b - a > 1e-9]
    if not diffs:
        return 0.0
    q = min(diffs)
    # 所有差值都是 q 的整数倍才认为是量化（否则是连续噪声）
    if all(abs(d / q - round(d / q)) < 0.02 for d in diffs):
        return q
    return 0.0


def _observe_rest(session, seconds, cancel=None):
    """STOP 状态下读遥测：返回帧列表（不发送 STOP 以外的命令）。"""
    session._send("STOP")
    frames = []
    end = time.time() + seconds
    while time.time() < end:
        if cancel and cancel():
            break
        if session.pending_frames:
            _, line = session.pending_frames.pop(0)
        else:
            line = session.t.read_line(0.05)
        f = parse_ptp1(line) if line else None
        if f:
            frames.append(f)
    return frames


class Autopilot:
    def __init__(self, session, spec: dict, progress=None, cancel=None):
        if getattr(session, "protocol", "") != "ptp1":
            raise AutopilotError("全自动整定需要 PTP-1 固件（要用 OUT 做开环辨识、用 STOP 保证安全）")
        if "OUT" not in session.capabilities:
            raise AutopilotError("设备固件不支持 OUT（手动输出），无法做开环辨识")
        lo, hi = [float(v) for v in spec["output_limits"]]
        if not hi > lo:
            raise AutopilotError("输出范围无效：上限必须大于下限")
        y_min, y_max = float(spec["y_min"]), float(spec["y_max"])
        if not (math.isfinite(y_min) and math.isfinite(y_max) and y_max > y_min):
            raise AutopilotError("必须给出有限的测量安全范围 y_min < y_max（越界立即 STOP）")
        self.s = session
        self.spec = dict(spec)
        self.lo, self.hi = lo, hi
        self.safety = {"y_min": y_min, "y_max": y_max}
        self.progress = progress or (lambda ev: None)
        self.cancel = cancel
        self.log = []
        self.warnings = []

    # ------------------------------------------------------------------ 工具
    def _say(self, phase, text, **data):
        self.log.append({"t": round(time.time(), 3), "phase": phase, "text": text, **data})
        self.progress({"type": "phase", "phase": phase, "text": text})

    def _cancelled(self):
        return bool(self.cancel and self.cancel())

    # ------------------------------------------------------------------ 1. 静止观测
    def observe(self):
        m = re.search(r"DT_MS=(\d+)", self.s.info or "")
        frames = _observe_rest(self.s, 1.5, self.cancel)
        if len(frames) < 5:
            raise AutopilotError("STOP 状态下 1.5s 内收到的遥测不足 5 帧：固件需要在停止时也上报 D 帧")
        ms = [f["device_ms"] for f in frames]
        gaps = sorted(b - a for a, b in zip(ms, ms[1:]) if b > a)
        frame_dt = (gaps[len(gaps) // 2] / 1000.0) if gaps else None
        dt = int(m.group(1)) / 1000.0 if m else frame_dt
        if not dt or dt <= 0:
            raise AutopilotError("无法确定控制周期（设备未声明 DT_MS，遥测时间戳也无效）")
        ys = [f["y"] for f in frames]
        y0 = statistics.median(ys)
        noise = statistics.pstdev(ys)
        q = _quantum(ys)
        band = max(3 * q, 5 * noise, 1e-9)
        half = len(ys) // 2
        if abs(statistics.mean(ys[half:]) - statistics.mean(ys[:half])) > band:
            raise AutopilotError("STOP 状态下测量值仍在持续变化（对象还没停稳，或是开环不稳定/会漂移的对象）；请等它静止后再开始")
        if not self.safety["y_min"] < y0 < self.safety["y_max"]:
            raise AutopilotError(f"静止测量值 {y0:g} 不在安全范围 [{self.safety['y_min']:g}, {self.safety['y_max']:g}] 内，未做任何实验")
        self.rest = {"dt": dt, "frame_dt": frame_dt, "y0": y0, "noise_std": noise, "quantum": q, "frames": len(frames),
                     "u_idle": statistics.median(f["u"] for f in frames)}
        self._say("静止观测", f"控制周期 {dt * 1000:.0f} ms；静止值 {y0:g}，噪声 σ={noise:.3g}，量化步长 {q:g}")
        return self.rest

    # ------------------------------------------------------------------ 2. 自适应开环阶跃
    def open_loop(self):
        r = self.rest
        dt, y0 = r["dt"], r["y0"]
        u_base = 0.0 if self.lo <= 0.0 <= self.hi else self.lo
        frac = float(self.spec.get("step_fraction", 0.3))
        max_s = float(self.spec.get("max_openloop_s", 60.0))
        resolution = max(3 * r["quantum"], 4 * r["noise_std"], 1e-9)
        attempts = []
        self._ol_len = 1.0
        for attempt in range(4):
            if self._cancelled():
                raise AutopilotError("已取消")
            up, down = self.hi - u_base, u_base - self.lo
            u1 = u_base + frac * up if up >= down else u_base - frac * down  # 往余量大的一侧阶跃
            u1 = min(max(u1, self.lo), self.hi)
            limit_up, limit_dn = self.safety["y_max"] - y0, y0 - self.safety["y_min"]

            def until(rows, _y0=y0):
                post = [x for x in rows if x["t"] >= rows[0]["t"] + t_step]
                if len(post) < 30:
                    return None
                dy = post[-1]["y"] - _y0
                room = limit_up if dy >= 0 else limit_dn
                if abs(dy) >= 0.5 * room:
                    return "approaching_safety_limit"
                n = max(10, len(post) // 4)
                win = [x["y"] for x in post[-n:]]
                change = abs(statistics.mean(win) - _y0)
                if change > 2 * resolution and max(win) - min(win) <= max(resolution, 0.05 * change) \
                        and (post[-1]["t"] - post[0]["t"]) >= 20 * dt:
                    # 再确认：窗口前后两半均值差很小（不是还在缓慢爬升）
                    half = len(win) // 2
                    if abs(statistics.mean(win[half:]) - statistics.mean(win[:half])) <= max(resolution / 2, 0.02 * change):
                        return "settled"
                return None
            t_step = max(0.5, 10 * dt)
            self._say("开环辨识", f"第 {attempt + 1} 次：输出 {u_base:g} → {u1:g}（{frac * 100:.0f}% 行程），最长 {max_s:g}s，响应稳定或接近安全边界即停")
            run = self.s.run_open_loop_step(u_base, u1, t_step, t_step + max_s, self.safety, self.cancel, until=until)
            rows = run["rows"]
            post = [x for x in rows if x["t"] >= t_step]
            dy = (post[-1]["y"] - y0) if post else 0.0
            attempts.append({"u0": u_base, "u1": u1, "status": run["status"], "stop_reason": run["stop_reason"],
                             "early_stop": run.get("early_stop"), "samples": len(rows), "dy": dy})
            if run["status"] == "aborted" and run["stop_reason"] == "measurement_out_of_safe_range":
                frac /= 2
                self._say("开环辨识", "测量越过安全范围，已 STOP；阶跃减半重试")
                self._wait_rest()
                if not self._rest_ok:
                    raise AutopilotError("停止输出后对象回不到静止（测量值持续变化）：这是开环不稳定或会自己漂走的对象（如球杆、倒立摆、磁悬浮）。"
                                     "这类对象不能做开环阶跃，需要先有一组能让它稳定的参数（手动粗调或用模板），再用“设备在环整定”细调")
                continue
            if run["status"] != "completed":
                raise AutopilotError(f"开环实验异常中止：{run['stop_reason']}")
            if abs(dy) < 5 * resolution and frac < 0.99:
                frac = min(1.0, frac * 2)
                self._say("开环辨识", f"响应只有 {dy:g}（分辨率 {resolution:g}），阶跃加倍重试")
                self._wait_rest()
                continue
            self._ol_len = (rows[-1]["t"] - t_step) if rows else 1.0
            if not r["quantum"]:  # 静止时读数恒定看不出量化步长：用开环响应段再估一次（如编码器计数）
                q2 = _quantum([x["y"] for x in post])
                if q2:
                    r["quantum"] = q2
            self.ol = {"run": run, "rows": rows, "u_base": u_base, "u1": u1, "t_step": t_step, "dy": dy, "attempts": attempts}
            self.ol["y_after"] = self._wait_rest()
            if not self._rest_ok and run.get("early_stop") != "settled":
                raise AutopilotError("停止输出后对象回不到静止（测量值持续变化）：这是开环不稳定或会自己漂走的对象（如球杆、倒立摆、磁悬浮）。"
                                     "这类对象不能做开环阶跃，需要先有一组能让它稳定的参数（手动粗调或用模板），再用“设备在环整定”细调")
            return self.ol
        raise AutopilotError("多次开环阶跃都没有得到有效响应（响应太小或总是越界）；请检查执行器/传感器接线或放宽安全范围")

    def _wait_rest(self, max_s=None):
        """开环后等对象回到静止（不控制，只观察）。计时用设备时间：窗口 max(0.3s, 开环时长的 5%)，最长约开环时长的 2 倍。
        返回静止时的测量值（积分对象不会回到原点，用它作为后续实验的起点）。"""
        r = self.rest
        ol_len = getattr(self, "_ol_len", 1.0)
        max_s = max_s or max(3.0, 2.0 * ol_len)
        band = max(2 * r["quantum"], 3 * r["noise_std"], 1e-9)
        win_s = max(0.3, 0.05 * ol_len, 5 * r["dt"])
        pts, t0 = [], time.time()
        self.s._send("STOP")
        while not self._cancelled():
            if pts and pts[-1][0] - pts[0][0] >= max_s:
                break
            if time.time() - t0 > max_s + 10.0:
                break
            line = self.s.pending_frames.pop(0)[1] if self.s.pending_frames else self.s.t.read_line(0.05)
            f = parse_ptp1(line) if line else None
            if not f:
                continue
            pts.append((f["device_ms"] / 1000.0, f["y"]))
            win = [y for t, y in pts if t >= pts[-1][0] - win_s]
            if pts[-1][0] - pts[0][0] >= win_s and len(win) >= 3 and max(win) - min(win) <= band:
                self._rest_ok = True
                return statistics.median(win)
        self._rest_ok = False
        return pts[-1][1] if pts else None

    # ------------------------------------------------------------------ 3. 辨识
    def identify(self):
        m = self._identify_once()
        fitv = m["fit_validation_percent"] if m["fit_validation_percent"] is not None else m["fit_train_percent"]
        if fitv < 50 and not getattr(self, "_reidentified", False):
            self._reidentified = True
            self.warnings.append(f"第一次辨识拟合度只有 {fitv:.0f}%（可能有扰动），已重做一次开环实验")
            self._say("辨识", "拟合度偏低，重做开环实验")
            first_ol = self.ol
            self.open_loop()
            m2 = self._identify_once()
            f2 = m2["fit_validation_percent"] if m2["fit_validation_percent"] is not None else m2["fit_train_percent"]
            if f2 < fitv:
                self.model, self.ol = m, first_ol
        return self.model

    def _identify_once(self):
        ol = self.ol
        rows = ol["rows"]
        # 阶跃前的静止段只保留一小段（否则快对象的数据大半是平线，训练段里几乎没有阶跃响应）
        pre = [x for x in rows if x["t"] < ol["t_step"]]
        post = [x for x in rows if x["t"] >= ol["t_step"]]
        rows = pre[-max(5, len(post) // 10):] + post
        t = [x["t"] for x in rows]
        u = [x["u"] for x in rows]
        y = [x["y"] for x in rows]
        fits = []
        for model in ("fopdt", "ipdt"):
            try:
                f = fit_model(t, u, y, model, 0.3)
                f.pop("prediction", None)
                fits.append(f)
            except Exception as exc:  # noqa: BLE001
                self.warnings.append(f"{model} 拟合失败：{exc}")
        if not fits:
            raise AutopilotError("模型拟合全部失败")
        by = {f["model"]: f for f in fits}
        early = ol["run"].get("early_stop")
        score = lambda f: f["fit_validation_percent"] if f["fit_validation_percent"] is not None else f["fit_train_percent"]  # noqa: E731
        best = max(fits, key=score)
        if early == "settled" and "fopdt" in by and score(by["fopdt"]) >= score(best) - 5:
            best = by["fopdt"]  # 已经稳定下来：自衡对象
        if early != "settled" and "ipdt" in by and "fopdt" in by:
            # 没稳定下来：FOPDT 的 τ 远大于观测窗口时，按积分对象处理
            win = t[-1] - ol["t_step"]
            if by["fopdt"]["params"]["tau"] > 3 * win and score(by["ipdt"]) >= score(by["fopdt"]) - 5:
                best = by["ipdt"]
        p = best["params"]
        gain = p.get("K", p.get("Kv"))
        if gain is None or gain <= 0:
            raise AutopilotError("辨识出的对象增益为负（反作用：输出增大测量值反而减小）。PTP-1 固件只接受非负增益，"
                                 "请在固件里把方向设为反作用（direction=-1）后再整定")
        fitv = score(best)
        if fitv < 60:
            self.warnings.append(f"模型拟合度只有 {fitv:.0f}%：只用来定初值和实验窗口，最终以设备在环实验为准")
        self.model = {"model": best["model"], "params": p, "fit_train_percent": best["fit_train_percent"],
                      "fit_validation_percent": best["fit_validation_percent"],
                      "candidates": [{k: f[k] for k in ("model", "params", "fit_train_percent", "fit_validation_percent")} for f in fits]}
        desc = (f"一阶惯性+滞后：K={p['K']:.4g}，τ={p['tau']:.4g}s，θ={p['theta']:.4g}s" if best["model"] == "fopdt"
                else f"积分对象：Kv={p['Kv']:.4g}/s，θ={p['theta']:.4g}s")
        self._say("辨识", f"{desc}；验证段拟合度 {fitv:.0f}%")
        return self.model

    # ------------------------------------------------------------------ 4. 生成实验配置与初值
    def build_case(self):
        r, ol, m = self.rest, self.ol, self.model
        dt, y0 = r["dt"], r["y0"]
        p = m["params"]
        integrating = m["model"] == "ipdt"
        if integrating:
            if not (self.lo < ol["u_base"] < self.hi):
                raise AutopilotError("这是积分对象（如液位、位置），但执行器只能单向作用（只能加不能减）："
                                     "闭环实验做完回不到起点，无法反复实验。需要能双向作用的执行器（或泄放/回程机构）")
            if ol.get("y_after") is not None:
                y0 = ol["y_after"]  # 积分对象不会自己回到原点：以开环后的位置为新起点
        span = self.safety["y_max"] - self.safety["y_min"]
        inner_lo, inner_hi = self.safety["y_min"] + 0.1 * span, self.safety["y_max"] - 0.1 * span
        if self.spec.get("target") is not None:
            target = float(self.spec["target"])
            if not inner_lo <= target <= inner_hi:
                raise AutopilotError(f"目标 {target:g} 太靠近安全范围边界（需在 [{inner_lo:g}, {inner_hi:g}] 内）")
        elif integrating:
            up_room, dn_room = inner_hi - y0, y0 - inner_lo  # 往余量大的方向走（通常是回到中间）
            target = y0 + 0.4 * up_room if up_room >= dn_room else y0 - 0.4 * dn_room
        else:
            target = y0 + 0.8 * ol["dy"]  # 已经实测安全、执行器够得着的幅度
        target = min(max(target, inner_lo), inner_hi)
        amp = abs(target - y0)
        if amp < 5 * max(r["quantum"], r["noise_std"], 1e-12):
            raise AutopilotError("目标与静止值相差太小（不到测量分辨率的 5 倍），无法评价控制效果")
        theta = round(p.get("theta", 0.0) / dt) * dt  # 仿真要求滞后是周期的整数倍（否则模型预检会失效）
        if integrating:
            # 开环时以当前输出走完这段距离所需时间，闭环大致同量级
            t_ol = amp / max(p["Kv"] * abs(ol["u1"] - ol["u_base"]), 1e-12)
            window = max(60 * dt, 3 * t_ol, 20 * theta)
            plant = {"kind": "integrator", "gain": p["Kv"], "delay_s": theta}
        else:
            lam = max(p["tau"], 3 * theta)  # 保守 IMC 闭环时间常数
            window = max(60 * dt, 8 * (lam + theta))
            plant = {"kind": "first_order", "gain": p["K"], "tau": p["tau"], "delay_s": theta,
                     "offset": y0 - p["K"] * ol["u_base"]}
        ol_len = ol["rows"][-1]["t"] - ol["t_step"] if ol["rows"] else 0.0
        cap = float(self.spec.get("max_trial_s") or max(120.0, 2.0 * ol_len))  # 慢对象（温控）按开环观测时长放大
        window = min(window, cap)
        # 积分对象：阶跃前的闭环保持段要够长，让上一次实验结束的位置先被拉回起点
        step_time = max(0.5, 10 * dt, 0.5 * window if integrating else 0.0)
        # 自衡对象 PI；积分对象（位置/液位）PID：积分项补偿死区/静摩擦造成的停位偏差，微分项提供阻尼
        mode = (self.spec.get("mode") or ("PID" if integrating else "PI")).upper()
        band = max(2 * r["quantum"], 5 * r["noise_std"], 0.02 * amp)  # 5σ：几百个点里偶发的 3σ 噪声不再被判为“未稳定”
        self.case = {
            "id": "AUTO", "name": "全自动整定（由设备辨识生成）", "domain": "全自动", "category": "engineering",
            "dt": dt, "duration_s": round(step_time + window, 3), "step_time": step_time, "initial_y": y0, "target": target,
            "output_limits": [self.lo, self.hi], "state_limits": [self.safety["y_min"] - span, self.safety["y_max"] + span],
            "direction": 1, "minimum_hold_s": max(5 * dt, min(0.5, 0.2 * window)), "settling_band_fraction": 0.02,
            "settling_band_abs": band, "derivative_filter_tau_s": max(2 * dt, 0.0), "plant": plant,
            "sensor": {"quantization": r["quantum"]}, "measurement_noise_std": r["noise_std"],
            "controller": {"mode": mode, "anti_windup": "conditional", "derivative_on": "measurement"},
            "baseline_gains": [0.0, 0.0, 0.0], "real_data": True, "status": "由设备自动辨识生成",
            "description": "全自动整定根据开环辨识生成的实验配置；对象模型只用于定初值和预检参数范围，评价全部来自设备实测。",
        }
        rules = (rules_from_ipdt(p["Kv"], theta, dt) if integrating else rules_from_fopdt(p["K"], p["tau"], theta, dt))
        rules = filter_by_mode(rules, mode)
        init = self._safe_initial(rules, mode, integrating, theta, dt)
        self.rule_seeds = self._rule_seeds(rules, mode, theta, dt, init["gains"])
        self.case["baseline_gains"] = list(init["gains"])
        self.initial = init
        self._say("生成配置", f"周期 {dt * 1000:.0f}ms，窗口 {window:.2f}s，目标 {y0:g} → {target:g}，结构 {mode}；"
                            f"初值 Kp={init['gains'][0]:.4g} Ki={init['gains'][1]:.4g} Kd={init['gains'][2]:.4g}（{init['rule']}）")
        return self.case

    def _rule_seeds(self, rules, mode, theta, dt, init, n=3):
        """其余规则参数先用辨识模型仿真：不发散、超调不过分的作为在环整定的种子（最多 n 个，不重复初值）。"""
        from .sim import simulate
        out = []
        for r in rules:
            g = list(r["gains"])
            if "D" in mode and g[2] <= 0 and g[0] > 0:
                g[2] = g[0] * max(theta, 2 * dt)
            if g[0] <= 0 or not all(math.isfinite(x) and x >= 0 for x in g):
                continue
            if all(abs(a - b) <= 1e-9 * max(1, abs(b)) for a, b in zip(g, init)) or any(g == o["gains"] for o in out):
                continue
            try:
                res, _ = simulate(self.case, g)
                mm = res["metrics"]
                if res["status"] != "completed" or (mm.get("normalized_mean_abs_error") or 9) > 0.5 or (mm.get("overshoot_fraction") or 0) > 0.25:
                    continue
            except Exception:  # noqa: BLE001
                continue
            out.append({"rule": r["rule"], "structure": mode, "gains": g})
            if len(out) >= n:
                break
        return out

    def _safe_initial(self, rules, mode, integrating, theta, dt):
        from .sim import simulate
        prefer = ("保守", "稳健", "IMC", "SIMC")
        ordered = sorted(rules, key=lambda r: next((i for i, k in enumerate(prefer) if k in r["rule"]), len(prefer)))
        for r in ordered:
            g = list(r["gains"])
            if "D" in mode and g[2] <= 0 and g[0] > 0:
                g[2] = g[0] * max(theta, 2 * dt)  # 积分对象 PD：微分时间取滞后或两个周期
            if not all(math.isfinite(x) and x >= 0 for x in g) or g[0] <= 0:
                continue
            for k in range(8):
                try:
                    res, _ = simulate(self.case, g)
                    mm = res["metrics"]
                    ok = res["status"] == "completed" and (mm.get("normalized_mean_abs_error") or 9) < 0.5 \
                        and (mm.get("overshoot_fraction") or 0) <= 0.3
                except Exception:  # noqa: BLE001
                    ok = True  # 模型无法仿真时不阻止（设备实验仍有安全范围保护）
                if ok:
                    return {"rule": r["rule"] + ("" if k == 0 else f"（×{0.5 ** k:g} 降增益）"), "gains": g}
                g = [x * 0.5 for x in g]
        raise AutopilotError("按辨识模型找不到不发散的保守初值；请检查辨识数据或缩短实验")

    # ------------------------------------------------------------------ 5/6. 在环整定 + 复测
    def tune_and_validate(self):
        from .device import device_tuner_class
        req = {"case": self.case, "mode": self.case["controller"]["mode"], "initial": self.initial["gains"],
               "budget": int(self.spec.get("budget") or (12 if len(self.case["controller"]["mode"]) <= 2 else 18)), "objective": self.spec.get("objective", "smooth"),
               "safety": self.safety, "time_limit_s": float(self.spec.get("time_limit_s", 1800))}
        hist = []

        def prog(ev):
            if ev["type"] == "evaluation":
                rec = ev["record"]
                hist.append({k: rec.get(k) for k in ("index", "stage", "gains", "J", "feasible")} | {"metrics": rec.get("metrics")})
            self.progress(ev)
        self._say("在环整定", f"设备在环整定 {req['budget']} 次（目标：{req['objective']}）")
        seeds = list(getattr(self, "rule_seeds", []))

        class _Tuner(device_tuner_class()):
            def seeds(self_inner):
                base = super().seeds()
                self_inner.model_info_used.append("全自动：辨识模型给出的规则参数（经仿真筛选）作为在环种子")
                return base + seeds
        tuner = _Tuner(req, self.s, prog, self.cancel)
        result = tuner.run()
        if not result.get("best"):
            raise AutopilotError("在环整定没有得到可行参数：" + str(result.get("conclusion_text")))
        best = list(result["best"]["gains"])
        init = list(self.initial["gains"])
        self.tune = {"conclusion": result.get("conclusion"), "conclusion_text": result.get("conclusion_text"),
                     "best": best, "history": hist, "bounds": result.get("bounds"), "model_info_used": result.get("model_info_used")}
        # 复测：交替各 2 次，用同一评分函数
        reps = int(self.spec.get("validate_repeats", 2))
        cand = {"整定最佳": best} if best == init else {"整定最佳": best, "规则初值": init}
        scores = {k: [] for k in cand}
        runs = []
        self._say("复测验证", f"候选参数交替各复测 {reps} 次")
        for i in range(reps):
            for name, g in cand.items():
                if self._cancelled():
                    raise AutopilotError("已取消")
                res, trace = self.s.run_step_experiment(self.case, g, self.safety, self.cancel)
                J, hard, _, _ = tuner._scenario_cost(res, trace, self.case, g)
                mm = res.get("metrics") or {}
                runs.append({"candidate": name, "gains": g, "status": res["status"], "J": J,
                             "readback_verified": (res.get("write_confirmation") or {}).get("readback_verified"),
                             **{k: mm.get(k) for k in ("normalized_mean_abs_error", "overshoot_fraction", "settling_time_s",
                                                       "tail_output_std", "tail_mean_abs_error")}})
                scores[name].append(J if (J is not None and res["status"] == "completed") else math.inf)
        mean = {k: (sum(v) / len(v) if v else math.inf) for k, v in scores.items()}
        final_name = min(mean, key=mean.get)
        if not math.isfinite(mean[final_name]):
            raise AutopilotError("复测时所有候选参数都没有正常完成实验，未写入参数")
        self.validation = {"runs": runs, "mean_J": mean, "final": final_name}
        self.final = cand[final_name]
        return self.final

    # ------------------------------------------------------------------ 7. 写入
    def commit(self):
        self.s._send("STOP")
        w = self.s.set_pid(*self.final)
        self.s._send("SP", float(self.case["initial_y"]))
        self.s._send("STOP")
        self._say("写入", f"最终参数已写入并读回核对：Kp={self.final[0]:.4g} Ki={self.final[1]:.4g} Kd={self.final[2]:.4g}（设备保持 STOP）")
        return w

    def run(self):
        t0 = time.time()
        try:
            self.observe()
            self.open_loop()
            self.identify()
            self.build_case()
            self.tune_and_validate()
            write = self.commit()
        finally:
            try:
                self.s._send("STOP")
            except Exception:  # noqa: BLE001
                pass
        from .controller import convert_forms
        dt = self.case["dt"]
        return {
            "ok": True, "elapsed_s": round(time.time() - t0, 1),
            "final_gains": self.final, "final_from": self.validation["final"],
            "forms": convert_forms(*self.final, dt), "write_confirmation": write,
            "rest": self.rest, "open_loop_attempts": self.ol["attempts"], "open_loop_stop": self.ol["run"].get("early_stop"),
            "model": self.model, "case": self.case, "initial": self.initial,
            "tune": self.tune, "validation": self.validation, "warnings": self.warnings, "log": self.log,
            "open_loop_trace": [{"t": x["t"], "u": x["u"], "y": x["y"]} for x in self.ol["rows"]],
        }


def run_autopilot(session, spec, progress=None, cancel=None):
    return Autopilot(session, spec, progress, cancel).run()
