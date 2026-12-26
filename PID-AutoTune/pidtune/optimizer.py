"""本地自动整定：约束优先的混合搜索（规则初值 → 对数空间拉丁超立方探索 → Nelder–Mead 局部精修 + 重启）。

关键行为（对应验收清单 D）：
- 只搜索启用且未锁定的增益；锁定值和结构为 0 的项不变；
- 严格预算（候选评估次数）、时间上限、用户取消，停止后不再运行新实验；
- 硬约束优先：可行解永远优于不可行解；失败/更差的候选不会覆盖历史最佳可行解；
- 重复候选走缓存；记录全部候选、算法版本、随机种子、给算法提供了哪些模型信息；
- 没有可行解如实报告 NO_FEASIBLE_FOUND；已知模型证明目标不可达时报告 MODEL_INFEASIBLE。
"""
from __future__ import annotations

import copy
import math
import random
import time
from typing import Callable, Dict, List, Optional

from . import ALGORITHM_VERSION
from .identify import (filter_by_mode, fopdt_from_step_run, nelder_mead, relay_test, rules_from_fopdt,
                       rules_from_ipdt, rules_from_ultimate, step_test)
from .plants import Plant
from .robust import margins_at_steady_state, run_scenarios, search_scenarios, ultimate_from_model, validation_scenarios
from .sim import disturbance_function, inner_loop_case, simulate
from .tasks import evaluate_task, task_violation

GAIN_NAMES = ("kp", "ki", "kd")

OBJECTIVES = {
    "balanced": {"label": "均衡（误差+超调+调节时间+噪声敏感度）", "w": {"iae": 1.0, "overshoot": 0.5, "settling": 0.3, "tv": 0.01, "tail": 2.0, "noise": 0.05}},
    "fast": {"label": "快速响应", "w": {"iae": 1.0, "overshoot": 0.15, "settling": 0.6, "tv": 0.002, "tail": 2.0, "noise": 0.01}},
    "no_overshoot": {"label": "无超调/平稳（温控、液位、定位）", "w": {"iae": 1.0, "overshoot": 5.0, "settling": 0.2, "tv": 0.01, "tail": 2.0, "noise": 0.05}},
    "smooth": {"label": "输出平滑/省执行器/抑制噪声（含稳态纹波）", "w": {"iae": 1.0, "overshoot": 0.5, "settling": 0.2, "tv": 0.1, "saturation": 0.3, "tail": 2.0, "noise": 0.3, "ripple": 1.0}},
    "disturbance": {"label": "抗扰优先", "w": {"iae": 0.5, "disturbance": 3.0, "overshoot": 0.3, "settling": 0.2, "tv": 0.01, "tail": 2.0, "noise": 0.02}},
    "iae": {"label": "仅积分绝对误差（IAE）", "w": {"iae": 1.0}},
    "task": {"label": "赛题判据优先", "w": {"iae": 1.0, "overshoot": 0.3, "settling": 0.3, "tv": 0.005, "tail": 2.0, "task": 5.0, "noise": 0.02}},
}

CONSTRAINT_KEYS = {
    "max_overshoot": "最大超调（比例，如 0.05=5%）",
    "max_settling_s": "最长调节时间（秒）",
    "max_saturation_fraction": "最大饱和时间占比",
    "max_tail_abs_error": "末段平均绝对误差上限（测量单位）",
    "require_settled": "必须在窗口内稳定",
    "max_disturbance_recovery_s": "扰动恢复时间上限（秒）",
    "min_phase_margin_deg": "最小相位裕度（度，线性化近似）",
    "max_Ms": "最大灵敏度 Ms 上限（线性化近似）",
    "task_all_pass": "赛题/任务判据全部通过",
}


class _Stop(Exception):
    pass


def check_model_feasibility(case: dict) -> Optional[dict]:
    """已知模型：检查所有目标值是否在执行器能力对应的稳态范围内。"""
    if case.get("cascade") or case.get("signal"):
        return None
    try:
        plant = Plant(case["plant"])
    except Exception:  # noqa: BLE001
        return None
    lo, hi = case["output_limits"]
    d_end = disturbance_function(case)(case["duration_s"])
    rng = plant.steady_state_range(lo, hi, d_end)
    if rng is None:
        return None
    levels = [p["value"] for p in case["setpoint_profile"]] if case.get("setpoint_profile") else [case["target"]]
    amp = max(abs(v - case["initial_y"]) for v in levels) or 1.0
    tol = max(case.get("settling_band_abs", 0), case.get("settling_band_fraction", 0.02) * amp)
    bad = [v for v in levels if v < rng[0] - tol or v > rng[1] + tol]
    if not bad:
        return None
    return {"reachable_steady_state_range": list(rng), "unreachable_setpoints": bad, "output_limits": [lo, hi],
            "evidence": f"已知模型在输出范围 [{lo}, {hi}] 内的稳态可达区间为 [{rng[0]:.4g}, {rng[1]:.4g}]，目标 {bad} 超出该区间"}


def _default_bounds(case: dict, center: Optional[List[float]]):
    lo, hi = case["output_limits"]
    span = hi - lo
    levels = [p["value"] for p in case["setpoint_profile"]] if case.get("setpoint_profile") else [case.get("target", 1)]
    amp = max([abs(v - case["initial_y"]) for v in levels] + [1e-9])
    s = span / amp if amp > 0 else 1.0
    T = case["duration_s"]
    dt = case["dt"]
    b = {
        "kp": [s * 1e-3, s * 1e3],
        "ki": [s * 1e-3 / T, s * 1e3 / (10 * dt)],
        "kd": [s * 1e-3 * dt, s * 1e3 * T / 10],
    }
    if center:
        for i, name in enumerate(GAIN_NAMES):
            c = center[i]
            if c and c > b[name][0] * 10:
                b[name] = [min(b[name][0], c / 100), max(b[name][1], c * 100)]
    return b


class AutoTuner:
    def __init__(self, request: dict, progress: Optional[Callable[[dict], None]] = None,
                 cancel: Optional[Callable[[], bool]] = None):
        self.req = request
        self.progress = progress or (lambda e: None)
        self.cancel = cancel or (lambda: False)
        self.case = copy.deepcopy(request["case"])
        self.loop = request.get("loop", "outer")
        self.inner_gains = request.get("inner_gains")
        if self.case.get("cascade") and self.loop == "inner":
            self.case = inner_loop_case(self.case)
        self.mode = (request.get("mode") or (self.case.get("controller") or {}).get("mode") or "PID").upper()
        self.case.setdefault("controller", {})["mode"] = self.mode
        self.locks: Dict[str, float] = {k: float(v) for k, v in (request.get("locks") or {}).items() if k in GAIN_NAMES}
        self.budget = int(request.get("budget", 60))
        self.time_limit = float(request.get("time_limit_s", 120))
        obj = request.get("objective", "balanced")
        self.objective = obj
        self.weights = dict(OBJECTIVES.get(obj, OBJECTIVES["balanced"])["w"])
        self.weights.update(request.get("weights") or {})
        self.constraints = {k: v for k, v in (request.get("constraints") or {}).items() if v not in (None, "", False)}
        self.targets = {k: v for k, v in (request.get("targets") or {}).items() if v not in (None, "", False)}
        if obj == "no_overshoot" and "max_overshoot" not in self.constraints:
            self.constraints["max_overshoot"] = 0.02
        if obj == "task" and self.case.get("task") and "task_all_pass" not in self.targets:
            self.targets["task_all_pass"] = True
        self.robust_level = request.get("robust_level", "nominal")
        self.info_mode = request.get("info_mode", "experiment")
        self.stop_on_target = bool(request.get("stop_on_target", False))
        self.search_seed = int(request.get("search_seed", 0))
        self.validate = bool(request.get("validate", True))
        self.rng = random.Random(self.search_seed)
        self.scenarios = search_scenarios(self.case, self.robust_level)
        self.cache: Dict[tuple, dict] = {}
        self.history: List[dict] = []
        self.best: Optional[dict] = None
        self.best_any: Optional[dict] = None
        self.evals = 0
        self.sims = 0
        self.t0 = time.time()
        self.stop_reason = None
        self.identification: List[dict] = []
        self.model_info_used: List[str] = []
        initial = request.get("initial")
        if initial is None:
            initial = self.case.get("baseline_gains") if request.get("use_case_initial", True) else None
        self.initial = [float(x) for x in initial] if initial is not None else None
        self.active = [i for i, n in enumerate(GAIN_NAMES)
                       if n not in self.locks and (n == "kp" or (n == "ki" and "I" in self.mode) or (n == "kd" and "D" in self.mode))]

    # ------------------------------------------------------------ 候选组装与校验
    def full_gains(self, active_values: List[float]) -> List[float]:
        g = [0.0, 0.0, 0.0]
        base = self.initial or [0.0, 0.0, 0.0]
        for i, n in enumerate(GAIN_NAMES):
            if n in self.locks:
                g[i] = self.locks[n]
            elif (n == "ki" and "I" not in self.mode) or (n == "kd" and "D" not in self.mode):
                g[i] = 0.0
            else:
                g[i] = base[i]
        for j, i in enumerate(self.active):
            g[i] = active_values[j]
        return g

    def legal(self, g: List[float]) -> Optional[str]:
        for v in g:
            if not (isinstance(v, (int, float)) and math.isfinite(v)) or v < 0:
                return "增益必须是有限非负数"
        for i, n in enumerate(GAIN_NAMES):
            if n in self.locks and abs(g[i] - self.locks[n]) > 1e-12:
                return f"{n} 已锁定为 {self.locks[n]}"
        if "I" not in self.mode and g[1] != 0:
            return "当前结构不含积分"
        if "D" not in self.mode and g[2] != 0:
            return "当前结构不含微分"
        return None

    # ------------------------------------------------------------ 评价
    def _scenario_cost(self, res, trace, case, g=None):
        m = res["metrics"]
        if res["status"] != "completed" or not m.get("valid"):
            return None, {"aborted": 10.0}, {}, None
        norm = m["normalization"]
        A, W = norm["amplitude"], norm["window_s"]
        lo, hi = case["output_limits"]
        n_sp = max(1, len([s for s in m.get("segments", []) if s["type"] == "setpoint"]))
        terms = {
            "iae": m["normalized_mean_abs_error"],
            "overshoot": m["overshoot_fraction"],
            "settling": (m["settling_time_s"] if m["settling_time_s"] is not None else W) / W,
            "tv": m["output_total_variation"] / max(hi - lo, 1e-12) / n_sp,
            "saturation": m["saturation_fraction"],
            "tail": m["tail_mean_abs_error"] / A,
            "disturbance": (m.get("disturbance_iae", 0.0) or 0.0) / (A * W),
            "ripple": (m.get("tail_output_std", 0.0) or 0.0) / max(0.01 * (hi - lo), 1e-12),  # 稳态输出纹波（占量程的百分数）
        }
        if g is not None:
            # 噪声敏感度：1% 幅值的高频测量噪声经控制器高频增益（Kp + Kd/τf）引起的输出抖动占量程的比例
            tau_f = max(case.get("derivative_filter_tau_s", 0.02), case["dt"])
            terms["noise"] = (g[0] + g[2] / tau_f) * 0.01 * A / max(hi - lo, 1e-12)
        task_report = None
        if case.get("task"):
            task_report = evaluate_task(trace, case["task"], res)
            terms["task"] = task_violation(task_report)
        J = sum(self.weights.get(k, 0) * v for k, v in terms.items())
        hard = self._violations(self.constraints, m, task_report)
        soft = self._violations(self.targets, m, task_report)
        return J, hard, soft, task_report

    @staticmethod
    def _violations(spec, m, task_report):
        v = {}
        if not spec:
            return v

        def rel(val, lim):
            return max(0.0, (val - lim) / max(abs(lim), 1e-9))
        if "max_overshoot" in spec and m["overshoot_fraction"] > spec["max_overshoot"]:
            v["max_overshoot"] = max(rel(m["overshoot_fraction"], spec["max_overshoot"]), 0.01)
        st = m.get("settling_time_s")
        if "max_settling_s" in spec:
            if st is None:
                v["max_settling_s"] = 1.0 + m["tail_mean_abs_error"] / max(m["normalization"]["amplitude"], 1e-9)
            elif st > spec["max_settling_s"]:
                v["max_settling_s"] = rel(st, spec["max_settling_s"])
        if spec.get("require_settled") and st is None:
            v["require_settled"] = 1.0 + m["tail_mean_abs_error"] / max(m["normalization"]["amplitude"], 1e-9)
        if "max_saturation_fraction" in spec and m["saturation_fraction"] > spec["max_saturation_fraction"]:
            v["max_saturation_fraction"] = rel(m["saturation_fraction"], spec["max_saturation_fraction"]) + 0.01
        if "max_tail_abs_error" in spec and m["tail_mean_abs_error"] > spec["max_tail_abs_error"]:
            v["max_tail_abs_error"] = rel(m["tail_mean_abs_error"], spec["max_tail_abs_error"])
        if "max_disturbance_recovery_s" in spec and "disturbance_recovery_time_s" in m:
            r = m["disturbance_recovery_time_s"]
            if r is None:
                v["max_disturbance_recovery_s"] = 1.0
            elif r > spec["max_disturbance_recovery_s"]:
                v["max_disturbance_recovery_s"] = rel(r, spec["max_disturbance_recovery_s"])
        if spec.get("task_all_pass") and task_report and not task_report["all_passed"]:
            v["task_all_pass"] = task_violation(task_report)
        return v

    def evaluate(self, g: List[float], stage: str) -> dict:
        key = tuple(round(math.log10(x), 6) if x > 0 else -99.0 for x in g)
        if key in self.cache:
            return self.cache[key]
        if self.cancel():
            self.stop_reason = "cancelled"
            raise _Stop()
        if self.evals >= self.budget:
            self.stop_reason = "budget_exhausted"
            raise _Stop()
        if time.time() - self.t0 > self.time_limit:
            self.stop_reason = "time_limit"
            raise _Stop()
        err = self.legal(g)
        if err:
            raise ValueError("候选非法：" + err)
        self.evals += 1
        per = []
        Js, hard, soft = [], {}, {}
        aborted = False
        task_report = None
        nominal_metrics = None
        for sc in self.scenarios:
            res, trace = self._run(sc, g)
            self.sims += 1
            if res["status"] == "cancelled":
                self.stop_reason = "cancelled"
                raise _Stop()
            J, h, s, tr = self._scenario_cost(res, trace, sc["case"], g)
            if nominal_metrics is None:
                nominal_metrics = res["metrics"]
                task_report = tr
            per.append({"name": sc["name"], "J": J, "status": res["status"]})
            if J is None:
                aborted = True
            else:
                Js.append(J)
            for k, v in h.items():
                hard[k] = max(hard.get(k, 0), v)
            for k, v in s.items():
                soft[k] = max(soft.get(k, 0), v)
        if aborted:
            hard["aborted"] = 10.0
        J = None
        if Js and not aborted:
            mean = sum(Js) / len(Js)
            J = mean + (0.5 * (max(Js) - mean) if len(Js) > 1 else 0)
        margins = None
        if J is not None and not hard and ("min_phase_margin_deg" in self.constraints or "max_Ms" in self.constraints):
            margins = margins_at_steady_state(self.case, g)
            if margins.get("available"):
                pm, ms = margins.get("phase_margin_deg"), margins.get("max_sensitivity_Ms")
                if "min_phase_margin_deg" in self.constraints and (pm is None or pm < self.constraints["min_phase_margin_deg"]):
                    hard["min_phase_margin_deg"] = 1.0 if pm is None else (self.constraints["min_phase_margin_deg"] - pm) / self.constraints["min_phase_margin_deg"]
                if "max_Ms" in self.constraints and ms > self.constraints["max_Ms"]:
                    hard["max_Ms"] = (ms - self.constraints["max_Ms"]) / self.constraints["max_Ms"]
        feasible = J is not None and not hard
        soft_total = sum(soft.values())
        score = (J + 0.5 * soft_total) if feasible else 1e3 + 100 * sum(hard.values()) + (min(J, 999) if J is not None else 999)
        m = nominal_metrics or {}
        rec = {
            "index": self.evals, "stage": stage, "gains": [float(x) for x in g], "J": J, "score": score,
            "feasible": feasible, "violations": hard, "target_gaps": soft, "targets_met": feasible and not soft,
            "scenarios": per, "elapsed_s": round(time.time() - self.t0, 3),
            "metrics": {k: m.get(k) for k in ("iae", "normalized_mean_abs_error", "overshoot_fraction", "settling_time_s",
                                                "tail_mean_abs_error", "saturation_fraction", "output_total_variation",
                                                "disturbance_recovery_time_s")},
            "task": ({"passed": task_report["passed"], "total": task_report["total"]} if task_report else None),
            "margins": ({k: margins.get(k) for k in ("gain_margin_db", "phase_margin_deg", "max_sensitivity_Ms")} if margins and margins.get("available") else None),
        }
        self.cache[key] = rec
        self.history.append(rec)
        improved = False
        if feasible and (self.best is None or score < self.best["score"]):
            self.best = rec
            improved = True
        if self.best_any is None or score < self.best_any["score"]:
            self.best_any = rec
        self.progress({"type": "evaluation", "record": rec, "improved": improved, "evals": self.evals, "budget": self.budget,
                       "best": self.best})
        if improved and self.stop_on_target and rec["targets_met"] and (self.targets or self.case.get("task")):
            self.stop_reason = "target_met"
            raise _Stop()
        return rec

    def _run(self, sc, g):
        """运行一次实验。仿真模式调用仿真内核；设备模式由子类改为真实/虚拟设备实验。"""
        return simulate(sc["case"], g, sc["seed"], inner_gains=self.inner_gains, cancel=self.cancel)

    # ------------------------------------------------------------ 初值来源
    def seeds(self) -> List[dict]:
        seeds = []
        dt = self.case["dt"]
        if self.info_mode == "blackbox":
            self.model_info_used.append("黑箱：仅使用闭环实验结果，没有向算法提供对象模型或开环实验")
            return seeds
        if self.info_mode == "model":
            self.model_info_used.append("白箱：允许算法读取对象模型（线性化求 Ku/Pu）")
            try:
                u = ultimate_from_model(self.case)
            except Exception:  # noqa: BLE001
                u = None
            if u:
                self.identification.append({"kind": "model_ultimate", **u})
                seeds += rules_from_ultimate(u["Ku"], u["Pu"])
        # 继电反馈实验（闭环，适合实物）
        try:
            relay = relay_test(self.case, seed=self.search_seed)
            self.sims += 1
            info = {"kind": "relay_test", "status": relay["status"], "analysis": relay["analysis"],
                    "h": relay["h"], "u0": relay["u0"], "samples": len(relay["t"])}
            self.identification.append(info)
            if relay["analysis"]:
                self.model_info_used.append("继电反馈实验：Ku=%.4g, Pu=%.4g s" % (relay["analysis"]["Ku"], relay["analysis"]["Pu"]))
                seeds += rules_from_ultimate(relay["analysis"]["Ku"], relay["analysis"]["Pu"])
        except Exception as exc:  # noqa: BLE001
            self.identification.append({"kind": "relay_test", "status": "failed", "error": str(exc)})
        # 开环阶跃实验（稳定对象）
        try:
            st = step_test(self.case, seed=self.search_seed)
            self.sims += 1
            fit = fopdt_from_step_run(st) if st["status"] == "completed" else None
            info = {"kind": "step_test", "status": st["status"], "stop_reason": st["stop_reason"], "du": st["du"]}
            if fit:
                info["model"] = fit["model"]
                info["params"] = fit["params"]
                info["fit_percent"] = fit["fit_train_percent"]
                p = fit["params"]
                if fit["model"] == "fopdt" and fit["fit_train_percent"] > 60:
                    seeds += rules_from_fopdt(p["K"], p["tau"], p["theta"], dt)
                    self.model_info_used.append("开环阶跃实验拟合 FOPDT：K=%.4g, τ=%.4g, θ=%.4g（拟合度 %.0f%%）" % (p["K"], p["tau"], p["theta"], fit["fit_train_percent"]))
                elif fit["model"] == "ipdt":
                    seeds += rules_from_ipdt(p["Kv"], p["theta"], dt)
                    self.model_info_used.append("开环阶跃实验拟合积分模型：Kv=%.4g, θ=%.4g" % (p["Kv"], p["theta"]))
            self.identification.append(info)
        except Exception as exc:  # noqa: BLE001
            self.identification.append({"kind": "step_test", "status": "failed", "error": str(exc)})
        return filter_by_mode(seeds, self.mode)

    # ------------------------------------------------------------ 主流程
    def run(self) -> dict:
        req = self.req
        infeasible = None if self.loop == "inner" else check_model_feasibility(self.case)
        if infeasible:
            self.model_info_used.append("已知模型稳态可达性检查（执行器上限 × 对象稳态增益）")
        dims = len(self.active)
        baseline = None
        seeds_info = []
        try:
            if self.initial is not None:
                baseline = self.evaluate(self.full_gains([self.initial[i] for i in self.active]), "initial")
            if dims == 0:
                self.stop_reason = "no_free_parameters"
                raise _Stop()
            seeds = self.seeds()
            self.progress({"type": "phase", "phase": "规则初值", "count": len(seeds)})
            center = None
            floor = _default_bounds(self.case, None)
            for s in seeds:
                # 规则给出 0 的启用项（如 PI 规则用于 PID 结构）用默认下界代替，避免出现 1e-12 这类无意义数值
                g = self.full_gains([max(s["gains"][i], floor[GAIN_NAMES[i]][0]) for i in self.active])
                if any(not math.isfinite(g[i]) or g[i] <= 0 for i in self.active):
                    continue
                rec = self.evaluate(g, "rule:" + s["rule"] + "-" + s["structure"])
                seeds_info.append({"rule": s["rule"], "structure": s["structure"], "gains": g, "score": rec["score"], "feasible": rec["feasible"]})
            ranked = sorted(self.history, key=lambda r: r["score"])
            if ranked:
                center = ranked[0]["gains"]
            bounds = _default_bounds(self.case, center)
            for k, v in (req.get("bounds") or {}).items():
                if k in bounds and v and v[0] > 0 and v[1] > v[0]:
                    bounds[k] = [float(v[0]), float(v[1])]
            self.bounds = bounds
            lo = [math.log10(bounds[GAIN_NAMES[i]][0]) for i in self.active]
            hi = [math.log10(bounds[GAIN_NAMES[i]][1]) for i in self.active]
            # 探索阶段：对数空间拉丁超立方，一半围绕当前最佳 ±1 数量级，一半全局
            frac = 0.3 if seeds_info else 0.45  # 没有规则初值（黑箱/不稳定对象）时加大全局探索
            n_explore = max(4 * dims, int(frac * self.budget))
            self.progress({"type": "phase", "phase": "全局探索", "count": n_explore})
            pts = self._lhs(n_explore, lo, hi, center)
            for x in pts:
                self.evaluate(self.full_gains([10 ** v for v in x]), "explore")
            # 局部精修：Nelder–Mead + 重启
            self.progress({"type": "phase", "phase": "局部精修"})
            restarts = 0
            starts_used = []
            while True:
                start = self._pick_start(starts_used)
                if start is None:
                    break
                starts_used.append(start)
                x0 = [math.log10(max(start["gains"][i], 1e-300)) for i in self.active]
                step = 0.35 / (1 + restarts * 0.6)

                def f(x):
                    return self.evaluate(self.full_gains([10 ** v for v in x]), f"refine{restarts}")["score"]
                nelder_mead(f, x0, step=step, max_evals=10 ** 9, tol=1e-6, lower=lo, upper=hi)
                restarts += 1
                if restarts > 30:
                    break
            self.stop_reason = self.stop_reason or "converged"
        except _Stop:
            pass
        elapsed = time.time() - self.t0
        best = self.best
        validation = None
        margins = None
        if best and self.validate and self.stop_reason != "cancelled":
            try:
                validation = run_scenarios(best["gains"], validation_scenarios(self.case), inner_gains=self.inner_gains)
            except Exception as exc:  # noqa: BLE001
                validation = [{"name": "验证失败", "status": "error", "stop_reason": str(exc)}]
            try:
                margins = margins_at_steady_state(self.case, best["gains"])
            except Exception as exc:  # noqa: BLE001
                margins = {"available": False, "reason": str(exc)}
        if infeasible:
            conclusion = "MODEL_INFEASIBLE"
        elif self.stop_reason == "cancelled":
            conclusion = "CANCELLED"
        elif best is None:
            conclusion = "NO_FEASIBLE_FOUND"
        elif best["targets_met"] and (self.targets or self.case.get("task")):
            conclusion = "TARGET_MET"
        elif self.stop_reason == "budget_exhausted":
            conclusion = "BUDGET_EXHAUSTED"
        elif self.stop_reason == "time_limit":
            conclusion = "TIME_LIMIT"
        else:
            conclusion = "CONVERGED"
        explanations = {
            "TARGET_MET": "找到满足全部硬约束且达到设定目标的参数（仅在本仿真工况与窗口内成立）。",
            "BUDGET_EXHAUSTED": "评估次数用尽；保留了历史最佳可行解，不代表已达最优。",
            "TIME_LIMIT": "到达时间上限；保留了历史最佳可行解。",
            "CONVERGED": "局部搜索已收敛；保留了历史最佳可行解，不保证全局最优。",
            "NO_FEASIBLE_FOUND": "在预算内没有找到满足硬约束的参数。这不证明对象不可控，可放宽约束、扩大搜索范围或增加预算。",
            "MODEL_INFEASIBLE": "已知模型证据表明目标在执行器能力范围外不可达；搜索结果只是尽力而为，不能视为成功。",
            "CANCELLED": "用户取消；停止后未再运行新实验，保留取消前的最佳可行解。",
        }
        improvement = None
        if baseline and best and baseline.get("metrics", {}).get("iae") and best["metrics"].get("iae") is not None:
            b_iae = baseline["metrics"]["normalized_mean_abs_error"]
            n_iae = best["metrics"]["normalized_mean_abs_error"]
            if b_iae:
                improvement = {"baseline_gains": baseline["gains"], "baseline_normalized_iae": b_iae,
                               "best_normalized_iae": n_iae, "relative_improvement": (b_iae - n_iae) / b_iae,
                               "baseline_feasible": baseline["feasible"], "baseline_score": baseline["score"],
                               "best_score": best["score"],
                               "objective_improvement": (baseline["score"] - best["score"]) / abs(baseline["score"]) if baseline["score"] else None}
        unmet = sorted(best["target_gaps"].keys()) if best else []
        return {
            "algorithm": ALGORITHM_VERSION, "search_seed": self.search_seed, "objective": self.objective,
            "weights": self.weights, "constraints": self.constraints, "targets": self.targets,
            "mode": self.mode, "locks": self.locks, "active_parameters": [GAIN_NAMES[i] for i in self.active],
            "bounds": getattr(self, "bounds", None), "robust_level": self.robust_level,
            "scenarios": [s["name"] for s in self.scenarios], "info_mode": self.info_mode,
            "model_info_used": self.model_info_used, "identification": self.identification,
            "rule_seeds": seeds_info, "budget": self.budget, "evaluations": self.evals, "simulations": self.sims,
            "elapsed_s": round(elapsed, 3), "stop_reason": self.stop_reason, "conclusion": conclusion,
            "conclusion_text": explanations[conclusion], "model_infeasible_evidence": infeasible,
            "best": best, "best_infeasible_candidate": None if best else self.best_any,
            "baseline": baseline, "improvement": improvement, "unmet_targets": unmet,
            "validation": validation, "margins": margins, "history": self.history, "loop": self.loop,
            "case_id": self.case.get("id"),
            "normalization_note": "IAE 按 |阶跃幅值|×窗口时长归一化；调节时间按窗口时长归一化；输出全变差按输出量程归一化；评价信号为仿真真值",
        }

    def _lhs(self, n, lo, hi, center):
        d = len(lo)
        pts = []
        half = n // 2 if center else 0
        for block, count in (("local", half), ("global", n - half)):
            if count <= 0:
                continue
            perms = [self.rng.sample(range(count), count) for _ in range(d)]
            for k in range(count):
                x = []
                for j in range(d):
                    u = (perms[j][k] + self.rng.random()) / count
                    if block == "local":
                        c = math.log10(max(center[self.active[j]], 1e-300))
                        a, b = max(lo[j], c - 1), min(hi[j], c + 1)
                        if b <= a:
                            a, b = lo[j], hi[j]
                    else:
                        a, b = lo[j], hi[j]
                    x.append(a + u * (b - a))
                pts.append(x)
        return pts

    def _pick_start(self, used):
        ranked = sorted(self.history, key=lambda r: r["score"])
        for r in ranked[:12]:
            if all(max(abs(math.log10(max(r["gains"][i], 1e-300)) - math.log10(max(u["gains"][i], 1e-300))) for i in self.active) > 0.15
                   for u in used):
                return r
        if ranked:
            # 在最佳点附近随机扰动重启
            best = ranked[0]
            g = list(best["gains"])
            for i in self.active:
                g[i] = g[i] * 10 ** self.rng.uniform(-0.4, 0.4)
            return {"gains": g}
        return None


def tune(request: dict, progress=None, cancel=None) -> dict:
    return AutoTuner(request, progress, cancel).run()


def tune_cascade(request: dict, progress=None, cancel=None) -> dict:
    """串级：先内环（外环断开、内环阶跃测试），再固定内环整定外环。"""
    case = request["case"]
    if not case.get("cascade"):
        raise ValueError("该案例不是串级结构")
    budget = int(request.get("budget", 80))
    ci = case["cascade"]["inner"]
    inner_req = dict(request, loop="inner", budget=max(10, budget // 2),
                     mode=request.get("inner_mode", ci.get("mode", "PI")),
                     initial=request.get("inner_initial") or [ci.get("kp", 1.0), ci.get("ki", 0.0), ci.get("kd", 0.0)], locks=request.get("inner_locks"),
                     constraints=request.get("inner_constraints"), targets=None, bounds=request.get("inner_bounds"))
    inner = AutoTuner(inner_req, progress, cancel).run()
    if inner["best"] is None:
        return {"inner": inner, "outer": None, "conclusion": "NO_FEASIBLE_FOUND",
                "conclusion_text": "内环没有找到可行参数，未继续整定外环（先内后外）。"}
    if inner["stop_reason"] == "cancelled":
        return {"inner": inner, "outer": None, "conclusion": "CANCELLED", "conclusion_text": "用户取消。"}
    outer_req = dict(request, loop="outer", budget=max(10, budget - inner["evaluations"]),
                     inner_gains=inner["best"]["gains"])
    outer = AutoTuner(outer_req, progress, cancel).run()
    return {"inner": inner, "outer": outer, "conclusion": outer["conclusion"],
            "conclusion_text": "先整定内环再整定外环。" + outer["conclusion_text"],
            "inner_gains": inner["best"]["gains"], "outer_gains": outer["best"]["gains"] if outer["best"] else None}
