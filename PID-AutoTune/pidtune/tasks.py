"""任务判据：把赛题/工程验收口径（到达时限、误差带、停留时长、范围约束）变成可计算的检查项。

判据由模板作者依据原题文字整理，是“仿真中的近似检查”，不等于官方评分；
真实测评还涉及机械结构、传感器、视觉等仿真没有包含的部分。
"""
from __future__ import annotations

import math


def _first_hold(trace, t_from, target, band, hold):
    start = None
    for r in trace:
        t = r["timestamp_s"]
        if t < t_from:
            continue
        if abs(r["plant_y_true"] - target) <= band:
            if start is None:
                start = t
            if t - start >= hold:
                return start
        else:
            start = None
    return None


def evaluate_task(trace: list, task: dict, result: dict) -> dict:
    checks = []
    for chk in task.get("checks", []):
        kind = chk["type"]
        label = chk.get("label", kind)
        if kind == "completed":
            ok = result.get("status") == "completed"
            checks.append({"label": label, "passed": ok, "detail": "实验完整运行" if ok else f"中止：{result.get('stop_reason')}"})
            continue
        if result.get("status") != "completed" and kind != "max_overshoot":
            checks.append({"label": label, "passed": False, "detail": "实验未完整运行"})
            continue
        if kind == "reach_and_hold":
            t_from = chk.get("t_from", 0)
            start = _first_hold(trace, t_from, chk["target"], chk["band_abs"], chk.get("hold_s", 0))
            deadline = chk.get("deadline_s")
            if start is None:
                checks.append({"label": label, "passed": False, "detail": f"未在 ±{chk['band_abs']} 内连续停留 {chk.get('hold_s', 0)}s"})
            else:
                used = start - t_from
                ok = deadline is None or used <= deadline
                checks.append({"label": label, "passed": ok, "detail": f"{used:.2f}s 进入误差带并保持" + (f"（时限 {deadline}s）" if deadline else ""),
                               "value": used, "limit": deadline})
        elif kind == "max_abs_error_after":
            seg = [abs(r["plant_y_true"] - r["setpoint"]) for r in trace if chk["t_from"] <= r["timestamp_s"] <= chk.get("t_to", math.inf)]
            worst = max(seg) if seg else math.inf
            checks.append({"label": label, "passed": worst <= chk["limit"], "detail": f"最大误差 {worst:.3g}（限值 {chk['limit']}）",
                           "value": worst, "limit": chk["limit"]})
        elif kind == "stay_within":
            seg = [r["plant_y_true"] for r in trace if chk.get("t_from", 0) <= r["timestamp_s"] <= chk.get("t_to", math.inf)]
            ok = bool(seg) and min(seg) >= chk["low"] and max(seg) <= chk["high"]
            checks.append({"label": label, "passed": ok,
                           "detail": f"范围 [{min(seg):.3g}, {max(seg):.3g}]（要求 [{chk['low']}, {chk['high']}]）" if seg else "无数据"})
        elif kind == "max_overshoot":
            m = result.get("metrics") or {}
            v = m.get("overshoot_fraction")
            ok = v is not None and v <= chk["limit"] and result.get("status") == "completed"
            checks.append({"label": label, "passed": ok, "detail": f"超调 {v*100:.1f}%（限值 {chk['limit']*100:.0f}%）" if v is not None else "无指标",
                           "value": v, "limit": chk["limit"]})
        elif kind == "max_output_abs":
            seg = [abs(r["output_u"]) for r in trace]
            worst = max(seg) if seg else math.inf
            checks.append({"label": label, "passed": worst <= chk["limit"], "detail": f"最大输出 {worst:.3g}"})
        else:
            checks.append({"label": label, "passed": False, "detail": f"未知判据类型 {kind}"})
    passed = sum(c["passed"] for c in checks)
    return {"title": task.get("title"), "source": task.get("source"), "checks": checks,
            "passed": passed, "total": len(checks), "all_passed": passed == len(checks) and len(checks) > 0,
            "disclaimer": "仿真近似检查，不等于官方评分或实物测试结果"}


def task_violation(report: dict) -> float:
    """未通过项的归一化违反程度（供优化器做约束排序）。"""
    v = 0.0
    for c in report["checks"]:
        if c["passed"]:
            continue
        val, lim = c.get("value"), c.get("limit")
        if isinstance(val, (int, float)) and isinstance(lim, (int, float)) and lim and math.isfinite(val):
            v += min(max((val - lim) / abs(lim), 0.05), 10)
        else:
            v += 1.0
    return v
