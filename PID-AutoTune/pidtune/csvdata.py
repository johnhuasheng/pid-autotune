"""CSV 历史数据分析（离线建议模式，不是在线闭环）。

- 明确列映射与时间单位；拒绝非数值/非有限值并给出行号；报告时间倒序、重复、缺失、异常间隔；
- 不静默插值、不改单位；
- 有设定值+测量值：按分段口径计算闭环性能指标并诊断；
- 有输入 u：拟合 FOPDT/SOPDT/IPDT（保留 30% 数据做验证），验证拟合度足够时给出规则建议，
  并可在辨识模型上做仿真搜索——结果标注“基于辨识模型的建议，未在设备上验证”。
"""
from __future__ import annotations

import csv
import io
import math
from typing import Dict, Optional

from .identify import fit_model, rules_from_fopdt, rules_from_ipdt, rules_from_sopdt
from .metrics import compute_metrics, diagnose


def _num(text):
    try:
        v = float(text)
    except (TypeError, ValueError):
        return None, "非数值"
    if not math.isfinite(v):
        return None, "非有限值"
    return v, None


def read_columns(text: str):
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text.lstrip("﻿")), dialect)
    rows = list(reader)
    if not rows:
        raise ValueError("文件为空")
    header = [h.strip() for h in rows[0]]
    numeric_header = all(_num(h)[0] is not None for h in header if h)
    if numeric_header:
        header = [f"col{i+1}" for i in range(len(rows[0]))]
        body = rows
        start_line = 1
    else:
        body = rows[1:]
        start_line = 2
    return header, body, start_line


def guess_mapping(header):
    low = [h.lower() for h in header]

    import re

    def hit(h, k):
        if len(k) <= 2:  # 短关键字要求整词匹配，避免 measurement 命中 u
            return h == k or k in re.split(r"[^a-z0-9]+", h)
        return k in h

    def find(*keys):
        for k in keys:
            for i, h in enumerate(low):
                if hit(h, k):
                    return header[i]
        return None
    return {
        "time": find("timestamp", "time", "时间", "sec", "t", "ms") or (header[0] if header else None),
        "setpoint": find("setpoint", "target", "sp", "设定", "目标", "ref"),
        "measurement": find("measurement", "input", "pv", "feedback", "测量", "实际", "y", "temp", "speed"),
        "output": find("output", "pwm", "duty", "u", "输出", "控制量", "mv"),
    }


def analyze_csv(text: str, mapping: Optional[Dict[str, str]] = None, time_unit: str = "s",
                drop_invalid: bool = False, output_limits=None, identify: bool = True,
                band_fraction: float = 0.02, hold_s: float = None) -> dict:
    header, body, start_line = read_columns(text)
    mapping = {k: v for k, v in (mapping or guess_mapping(header)).items() if v}
    report = {"header": header, "mapping": mapping, "time_unit": time_unit, "mode": "离线分析/建议模式（未连接设备，未执行闭环）",
              "errors": [], "warnings": [], "rows_total": len(body)}
    for role, col in mapping.items():
        if col not in header:
            report["errors"].append(f"映射的列“{col}”（{role}）不存在")
    if "time" not in mapping or "measurement" not in mapping:
        report["errors"].append("至少需要映射时间列和测量值列")
    if report["errors"]:
        return report
    idx = {role: header.index(col) for role, col in mapping.items()}
    scale = {"s": 1.0, "ms": 1e-3, "us": 1e-6, "min": 60.0}.get(time_unit)
    if scale is None:
        report["errors"].append("时间单位只能是 s/ms/us/min")
        return report
    data = {role: [] for role in idx}
    bad_rows = []
    for k, row in enumerate(body):
        line = start_line + k
        if not any(c.strip() for c in row):
            continue
        vals = {}
        problem = None
        for role, i in idx.items():
            if i >= len(row):
                problem = f"第 {line} 行缺少“{header[i]}”列"
                break
            v, err = _num(row[i].strip())
            if err:
                problem = f"第 {line} 行“{header[i]}”{err}：{row[i]!r}"
                break
            vals[role] = v
        if problem:
            bad_rows.append(problem)
            continue
        for role, v in vals.items():
            data[role].append(v * (scale if role == "time" else 1.0))
    report["invalid_rows"] = bad_rows[:50]
    report["invalid_row_count"] = len(bad_rows)
    if bad_rows and not drop_invalid:
        report["errors"].append(f"有 {len(bad_rows)} 行包含缺失/非数值/非有限值；请修正文件或勾选“剔除无效行后继续”（剔除不会插值补点）")
        return report
    if bad_rows:
        report["warnings"].append(f"已按要求剔除 {len(bad_rows)} 行无效数据（未插值）")
    t = data["time"]
    n = len(t)
    report["rows_valid"] = n
    if n < 10:
        report["errors"].append("有效数据少于 10 行")
        return report
    diffs = [t[i + 1] - t[i] for i in range(n - 1)]
    backwards = [i + start_line + 1 for i, d in enumerate(diffs) if d < 0]
    dups = [i + start_line + 1 for i, d in enumerate(diffs) if d == 0]
    pos = sorted(d for d in diffs if d > 0)
    if not pos:
        report["errors"].append("时间列没有递增")
        return report
    med = pos[len(pos) // 2]
    gaps = [(i + start_line + 1, d) for i, d in enumerate(diffs) if d > 1.5 * med]
    jitter = math.sqrt(sum((d - med) ** 2 for d in pos) / len(pos)) / med
    report["sampling"] = {"median_dt_s": med, "min_dt_s": pos[0], "max_dt_s": pos[-1], "relative_jitter": jitter,
                          "duration_s": t[-1] - t[0], "backwards_count": len(backwards), "duplicate_count": len(dups),
                          "gap_count": len(gaps)}
    if backwards:
        report["errors"].append(f"时间倒序 {len(backwards)} 处（如第 {backwards[:5]} 行），数据可能拼接或设备时钟复位；不做排序修复")
    if dups:
        report["warnings"].append(f"重复时间戳 {len(dups)} 处（如第 {dups[:5]} 行）")
    if gaps:
        report["warnings"].append(f"采样间隔异常（>1.5×中位数）{len(gaps)} 处，最大 {max(g[1] for g in gaps):.4g}s；未插值")
    if jitter > 0.2:
        report["warnings"].append(f"采样抖动较大（相对标准差 {jitter:.0%}），积分类指标按实际时间差计算")
    if report["errors"]:
        return report
    y = data["measurement"]
    sp = data.get("setpoint")
    u = data.get("output")
    t0 = t[0]
    tt = [x - t0 for x in t]
    report["series"] = {"t": _decimate(tt), "y": _decimate(y), "sp": _decimate(sp) if sp else None, "u": _decimate(u) if u else None}
    # ---------- 闭环指标
    if sp:
        changes = [i for i in range(1, n) if abs(sp[i] - sp[i - 1]) > 1e-12]
        if not changes:
            report["warnings"].append("设定值没有变化：只能统计稳态误差/波动，无法计算阶跃类指标")
            err = [s - m for s, m in zip(sp, y)]
            report["steady"] = {"mean_error": sum(err) / n, "mean_abs_error": sum(abs(e) for e in err) / n,
                                "std_measurement": _std(y), "peak_to_peak": max(y) - min(y)}
        else:
            lo_hi = output_limits
            trace = []
            for i in range(n):
                sat = 0
                if lo_hi and u:
                    sat = int(u[i] <= lo_hi[0] + 1e-12 or u[i] >= lo_hi[1] - 1e-12)
                trace.append({"timestamp_s": tt[i], "setpoint": sp[i], "plant_y_true": y[i], "measurement_y": y[i],
                              "output_u": u[i] if u else 0.0, "saturated": sat})
            profile = [{"t": tt[i], "value": sp[i]} for i in changes]
            case = {"dt": med, "initial_y": sp[changes[0] - 1], "setpoint_profile": profile, "duration_s": tt[-1] + med,
                    "settling_band_fraction": band_fraction, "minimum_hold_s": hold_s if hold_s is not None else max(10 * med, 0.0),
                    "output_limits": output_limits or [min(u) if u else -1, max(u) if u else 1]}
            # 采样不均匀时用实际时间差积分：用中位数 dt 近似并给出提示
            m = compute_metrics(trace, case)
            m["evaluation_signal"] = "measurement（实测，含噪声，非真值）"
            report["metrics"] = m
            report["diagnosis"] = diagnose({"status": "completed", "metrics": m}, case, trace)
            if not u:
                report["warnings"].append("没有控制输出 u 列：不能做对象辨识；只依据响应形态给出定性建议")
    # ---------- 辨识
    if u and identify:
        if max(u) - min(u) <= 1e-12:
            report["warnings"].append("控制输出没有变化，数据不含激励，无法辨识")
        else:
            fits = []
            for model in ("fopdt", "sopdt", "ipdt"):
                try:
                    f = fit_model(tt, u, y, model, 0.3)
                    f["prediction"] = _decimate(f["prediction"])
                    fits.append(f)
                except Exception as exc:  # noqa: BLE001
                    report["warnings"].append(f"{model} 拟合失败：{exc}")
            if fits:
                best = max(fits, key=lambda f: (f["fit_validation_percent"] if f["fit_validation_percent"] is not None else -1e9))
                report["identification"] = {"candidates": [{k: f[k] for k in ("model", "params", "fit_train_percent", "fit_validation_percent")} for f in fits],
                                            "best": {k: best[k] for k in ("model", "params", "fit_train_percent", "fit_validation_percent", "prediction")}}
                if sp and changes_present(sp):
                    report["warnings"].append("这是闭环数据：u 由控制器根据 y 计算，辨识可能有偏；最可靠的是开环阶跃或继电实验数据")
                vf = best["fit_validation_percent"] or 0
                p = best["params"]
                if vf >= 70:
                    if best["model"] == "fopdt":
                        rules = rules_from_fopdt(p["K"], p["tau"], p["theta"], med)
                    elif best["model"] == "sopdt":
                        rules = rules_from_sopdt(p["K"], p["tau1"], p["tau2"], p["theta"], med)
                    else:
                        rules = rules_from_ipdt(p["Kv"], p["theta"], med)
                    report["suggestions"] = {"direction": 1 if (p.get("K", p.get("Kv", 1)) >= 0) else -1, "rules": rules,
                                             "note": "基于辨识模型的规则建议，未在设备上验证；先小幅试用并观察"}
                    report["identified_case"] = identified_case(best, med, tt[-1], u, y, output_limits)
                else:
                    report["warnings"].append(f"最佳模型验证拟合度只有 {vf:.0f}%（<70%），不足以给出可靠的整定建议")
    return report


def changes_present(sp):
    return any(abs(sp[i] - sp[i - 1]) > 1e-12 for i in range(1, len(sp)))


def identified_case(fit, dt, duration, u, y, output_limits=None):
    """把辨识模型转成可仿真的案例（滞后取整到 dt 的整数倍）。"""
    p = fit["params"]
    theta = round(p.get("theta", 0) / dt) * dt
    lo, hi = output_limits or [min(u), max(u)]
    y0 = fit["y0"]
    u0 = fit["u0"]
    if fit["model"] == "fopdt":
        plant = {"kind": "first_order", "gain": p["K"], "tau": p["tau"], "delay_s": theta, "offset": y0 - p["K"] * u0}
    elif fit["model"] == "sopdt":
        plant = {"kind": "sopdt", "gain": p["K"], "tau1": p["tau1"], "tau2": p["tau2"], "delay_s": theta, "offset": y0 - p["K"] * u0}
    else:
        plant = {"kind": "integrator", "gain": p["Kv"], "delay_s": theta}
    span = max(y) - min(y) or 1.0
    K = p.get("K", p.get("Kv", 1))
    case = {"id": "CSV-ID", "name": f"辨识模型（{fit['model'].upper()}）", "dt": dt, "duration_s": max(duration, 20 * dt),
            "step_time": duration * 0.05, "initial_y": y0, "target": y0 + 0.5 * span,
            "direction": 1 if K >= 0 else -1, "output_limits": [lo, hi], "state_limits": [-1e9, 1e9],
            "baseline_gains": [0.0, 0.0, 0.0], "minimum_hold_s": 10 * dt, "settling_band_fraction": 0.02,
            "derivative_filter_tau_s": max(2 * dt, 0.0), "plant": plant, "bias": u0, "u_initial": u0,
            "category": "identified", "status": "由 CSV 辨识得到的模型（离线建议，未在设备上验证）"}
    if fit["model"] == "ipdt":
        # 积分模型以 u0 为平衡点：仿真中的输出是相对 u0 的偏差量
        case["bias"] = 0
        case["u_initial"] = 0
        case["output_limits"] = [lo - u0, hi - u0]
        case["status"] += "；输出为相对 u0={:.4g} 的偏差".format(u0)
    return case


def _std(v):
    m = sum(v) / len(v)
    return math.sqrt(sum((x - m) ** 2 for x in v) / len(v))


def _decimate(v, n=2500):
    if v is None:
        return None
    if len(v) <= n:
        return list(v)
    step = len(v) / n
    return [v[int(i * step)] for i in range(n)]
