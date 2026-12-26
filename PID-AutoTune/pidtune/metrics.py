"""性能指标与响应诊断。

summary 中与评测器同名的字段采用完全相同的公式（单次阶跃时逐位一致）；
segments 对每次设定值变化、扰动、对象参数变化单独开窗计算（多段目标、负向阶跃、扰动恢复）。
调节时间：从未持续进入误差带或观察时长不足最短保持时间时返回 None，绝不返回 0 冒充。
"""
from __future__ import annotations

import math
from typing import Optional


def _pstd(v):
    if not v:
        return 0.0
    mu = sum(v) / len(v)
    return math.sqrt(sum((x - mu) ** 2 for x in v) / len(v))


def _settling(times, errors, band, t0, hold):
    bad = [i for i, e in enumerate(errors) if abs(e) > band]
    cand = 0 if not bad else bad[-1] + 1
    if cand < len(times):
        if times[-1] - times[cand] >= hold:
            return times[cand] - t0
    return None


def _benchmark_summary(trace, case, step_time, target, initial):
    """与 benchmark_runner.metrics 相同的公式。"""
    dt = case["dt"]
    active = [r for r in trace if r["timestamp_s"] >= step_time]
    if not active:
        return {"valid": False, "reason": "目标变化之后没有采样（实验可能提前中止）"}
    amplitude = abs(target - initial)
    scale = max(amplitude, 1e-9)
    errors = [r["setpoint"] - r["plant_y_true"] for r in active]
    signed = 1 if target >= initial else -1
    overshoot = max(0, max(signed * (r["plant_y_true"] - target) for r in active)) / scale
    band = max(case.get("settling_band_abs", 0), case.get("settling_band_fraction", 0.02) * scale)
    times = [r["timestamp_s"] for r in active]
    settling = _settling(times, errors, band, step_time, case.get("minimum_hold_s", 0.5))
    tail_count = max(1, len(errors) // 10)
    return {
        "valid": True,
        "iae": sum(abs(e) for e in errors) * dt,
        "normalized_mean_abs_error": sum(abs(e) for e in errors) / len(errors) / scale,
        "rmse": math.sqrt(sum(e * e for e in errors) / len(errors)),
        "overshoot_fraction": overshoot,
        "tail_mean_error": sum(errors[-tail_count:]) / tail_count,
        "tail_mean_abs_error": sum(abs(e) for e in errors[-tail_count:]) / tail_count,
        "settling_time_s": settling,
        "settling_band_abs": band,
        "observed_window_s": len(active) * dt,
        "settling_is_finite_observation_only": True,
        "saturation_fraction": sum(r["saturated"] for r in active) / len(active),
        "output_total_variation": sum(abs(b["output_u"] - a["output_u"]) for a, b in zip(active, active[1:])),
        # 稳态输出纹波：末尾 20% 样本的输出标准差（量化/噪声下执行器抖得多厉害；实物上比总变差更能反映“稳不稳”）
        "tail_output_std": _pstd([r["output_u"] for r in active[-max(5, len(active) // 5):]]),
        "evaluation_signal": "plant_y_true (simulation-only ground truth)",
        "_active": active, "_errors": errors, "_scale": scale, "_band": band,
    }


def _segment(trace, t0, t1, ev, case, ref_scale):
    seg = [r for r in trace if t0 <= r["timestamp_s"] < t1]
    if len(seg) < 2:
        return None
    dt = case["dt"]
    errs = [r["setpoint"] - r["plant_y_true"] for r in seg]
    times = [r["timestamp_s"] for r in seg]
    hold = case.get("minimum_hold_s", 0.5)
    out = {"type": ev["type"], "t_start": t0, "t_end": t1 if math.isfinite(t1) else times[-1] + dt,
           "iae": sum(abs(e) for e in errs) * dt, "samples": len(seg)}
    if ev["type"] == "setpoint":
        amp = abs(ev["to"] - ev["from"])
        scale = max(amp, 1e-9)
        sign = 1 if ev["to"] >= ev["from"] else -1
        band = max(case.get("settling_band_abs", 0), case.get("settling_band_fraction", 0.02) * scale)
        out.update({
            "from": ev["from"], "to": ev["to"], "amplitude": amp,
            "overshoot_fraction": max(0, max(sign * (r["plant_y_true"] - ev["to"]) for r in seg)) / scale,
            "settling_time_s": _settling(times, errs, band, t0 + (ev.get("ramp_s") or 0), hold),
            "band_abs": band,
        })
        # 10%-90% 上升时间（仅当到达 90%）
        y0 = ev["from"]
        t10 = t90 = None
        for r in seg:
            frac = sign * (r["plant_y_true"] - y0) / scale
            if t10 is None and frac >= 0.1:
                t10 = r["timestamp_s"]
            if t90 is None and frac >= 0.9:
                t90 = r["timestamp_s"]
                break
        out["rise_time_s"] = (t90 - t10) if (t10 is not None and t90 is not None) else None
        peak = max(seg, key=lambda r: sign * r["plant_y_true"])
        out["peak_time_s"] = peak["timestamp_s"] - t0
    else:
        band = max(case.get("settling_band_abs", 0), case.get("settling_band_fraction", 0.02) * ref_scale)
        out.update({
            "peak_deviation": max(abs(e) for e in errs),
            "peak_deviation_fraction": max(abs(e) for e in errs) / max(ref_scale, 1e-9),
            "recovery_time_s": _settling(times, errs, band, t0, hold),
            "band_abs": band,
        })
        if ev["type"] == "plant_change":
            out["changed"] = ev.get("set")
    tail = max(1, len(errs) // 10)
    out["tail_mean_abs_error"] = sum(abs(e) for e in errs[-tail:]) / tail
    out["tail_mean_error"] = sum(errs[-tail:]) / tail
    return out


def _oscillation_count(errors, band):
    """误差在带外的过零次数（后半段），用于识别持续振荡。"""
    half = errors[len(errors) // 2:]
    count, prev = 0, 0
    for e in half:
        if abs(e) <= band:
            continue
        s = 1 if e > 0 else -1
        if prev and s != prev:
            count += 1
        prev = s
    return count


def compute_metrics(trace: list, case: dict, events: Optional[list] = None) -> dict:
    from .sim import event_boundaries  # 延迟导入避免循环
    events = events if events is not None else event_boundaries(case)
    sp_events = [e for e in events if e["type"] == "setpoint"]
    if not sp_events:
        return {"valid": False, "reason": "没有设定值变化，无法计算阶跃类指标"}
    first = sp_events[0]
    if case.get("setpoint_profile"):
        target = sp_events[0]["to"]
    else:
        target = case["target"]
    summary = _benchmark_summary(trace, case, first["t"], target, case["initial_y"])
    if not summary.get("valid"):
        return summary
    active = summary.pop("_active")
    errors = summary.pop("_errors")
    scale = summary.pop("_scale")
    band = summary.pop("_band")
    dt = case["dt"]
    t_first = first["t"]
    summary["itae"] = sum((r["timestamp_s"] - t_first) * abs(e) for r, e in zip(active, errors)) * dt
    summary["ise"] = sum(e * e for e in errors) * dt
    summary["mean_abs_output"] = sum(abs(r["output_u"]) for r in active) / len(active)
    summary["oscillation_crossings"] = _oscillation_count(errors, band)
    summary["normalization"] = {"amplitude": scale, "window_s": len(active) * dt, "band_abs": band}
    # 分段
    bounds = [e["t"] for e in events] + [math.inf]
    segments = []
    ref_scale = scale
    for k, ev in enumerate(events):
        t1 = bounds[k + 1]
        if t1 <= ev["t"]:
            continue
        seg = _segment(trace, ev["t"], t1, ev, case, ref_scale)
        if seg is None:
            continue
        if ev["type"] == "setpoint" and abs(ev["to"] - ev["from"]) > 0:
            ref_scale = abs(ev["to"] - ev["from"])
        segments.append(seg)
    summary["segments"] = segments
    if len(sp_events) > 1 or len(segments) > 1:
        sp_segs = [s for s in segments if s["type"] == "setpoint"]
        dist_segs = [s for s in segments if s["type"] != "setpoint"]
        if len(sp_events) > 1 and sp_segs:
            summary["overshoot_fraction"] = max(s["overshoot_fraction"] for s in sp_segs)
            sts = [s["settling_time_s"] for s in sp_segs]
            summary["settling_time_s"] = None if any(v is None for v in sts) else max(sts)
            summary["settling_note"] = "多段目标：取各段最大超调与最长调节时间（任一段未稳定则为 None）"
        if dist_segs:
            rts = [s["recovery_time_s"] for s in dist_segs]
            summary["disturbance_recovery_time_s"] = None if any(v is None for v in rts) else max(rts)
            summary["disturbance_peak_deviation_fraction"] = max(s["peak_deviation_fraction"] for s in dist_segs)
            summary["disturbance_iae"] = sum(s["iae"] for s in dist_segs)
    first_seg = next((s for s in segments if s["type"] == "setpoint"), None)
    if first_seg:
        summary["rise_time_s"] = first_seg.get("rise_time_s")
        summary["peak_time_s"] = first_seg.get("peak_time_s")
    return summary


def diagnose(result: dict, case: dict, trace: Optional[list] = None) -> list:
    """把指标翻译成中文诊断与调整建议（规则诊断，非 AI）。"""
    m = result.get("metrics") or {}
    out = []

    def add(level, code, text, suggestion):
        out.append({"level": level, "code": code, "text": text, "suggestion": suggestion})

    if result.get("status") == "aborted":
        add("error", "ABORTED", f"实验中止：{result.get('stop_reason')}（状态越界或数值发散）",
            "参数可能导致不稳定：降低 Kp/Ki，或对不稳定对象先找稳定的 PD；检查控制方向是否正确。")
        return out
    if result.get("status") == "cancelled":
        add("warn", "CANCELLED", "实验被取消，指标不完整。", "重新运行。")
        return out
    if not m.get("valid"):
        add("error", "NO_DATA", "数据不足，无法计算指标。", "延长实验时长。")
        return out
    os_ = m.get("overshoot_fraction", 0)
    st = m.get("settling_time_s")
    tail = m.get("tail_mean_abs_error", 0)
    band = (m.get("normalization") or {}).get("band_abs", 0)
    osc = m.get("oscillation_crossings", 0)
    sat = m.get("saturation_fraction", 0)
    amp = (m.get("normalization") or {}).get("amplitude", 1)
    if osc >= 4 and tail > band:
        add("error", "SUSTAINED_OSCILLATION", f"后半段仍在振荡（带外过零 {osc} 次）",
            "降低 Kp 或 Ki（约 30%~50%），适当增加 Kd 提供阻尼；有滞后时优先减小积分。")
    if os_ > 0.2:
        add("warn", "HIGH_OVERSHOOT", f"超调 {os_*100:.1f}%",
            "减小 Ki 或增大 Kd；也可将设定值权重 b 调到 0.5~0.8，在不影响抗扰的前提下降低超调。")
    elif os_ > 0.05:
        add("info", "MODERATE_OVERSHOOT", f"超调 {os_*100:.1f}%", "若要求无超调，略减 Ki 或增加 Kd。")
    if st is None:
        if tail > band:
            if abs(m.get("tail_mean_error", 0)) > 0.7 * tail:
                add("warn", "STEADY_STATE_ERROR", f"末段存在单侧稳态误差（均值 {m.get('tail_mean_error', 0):.4g}）",
                    "增加 Ki（或开启积分）；若输出已长时间饱和，说明执行器能力不足或目标不可达。")
            else:
                add("warn", "NOT_SETTLED", "观察窗口内没有持续进入误差带。", "延长实验或调整参数；检查噪声是否超过误差带。")
    elif m.get("observed_window_s") and st > 0.6 * m["observed_window_s"]:
        add("info", "SLOW", f"调节时间 {st:.3g}s，占观察窗口 {st/m['observed_window_s']*100:.0f}%",
            "响应偏慢：在超调允许范围内增大 Kp/Ki。")
    if sat > 0.3:
        add("warn", "SATURATION", f"输出饱和时间占比 {sat*100:.0f}%",
            "执行器长时间饱和：降低增益或放宽输出范围；确认目标在执行器能力范围内。")
    tv = m.get("output_total_variation", 0)
    if trace and len(trace) > 10:
        lo, hi = case["output_limits"]
        span = max(hi - lo, 1e-9)
        per = tv / span / len(trace)
        if per > 0.05:
            add("warn", "NOISY_OUTPUT", f"控制输出抖动大（全变差 {tv:.3g}）",
                "微分放大噪声：减小 Kd、增大微分滤波时间常数，或加测量滤波。")
    dist = m.get("disturbance_recovery_time_s", "absent")
    if dist is None:
        add("warn", "DISTURBANCE_NOT_RECOVERED", "扰动后未在观察窗口内恢复到误差带。", "增大 Ki/Kp 提升抗扰能力。")
    if not out:
        add("ok", "GOOD", "响应在当前指标口径下表现良好。", "可做鲁棒性验证（参数变化/噪声种子）后再用于实物。")
    del amp
    return out
