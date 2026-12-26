"""统一服务层：网页界面、命令行（pidtune_cli.py）和 MCP（mcp_server.py）都调用这里，保证口径一致。"""
from __future__ import annotations

import copy
import math
import threading
import time
import traceback
from typing import Optional

from . import ALGORITHM_VERSION, VERSION, storage
from .ai_assist import build_context, call_provider, validate_candidate
from .codegen import generate
from .controller import convert_forms
from .csvdata import analyze_csv as _analyze_csv
from .identify import fopdt_from_step_run, relay_test, rules_from_fopdt, rules_from_ipdt, rules_from_ultimate, step_test, filter_by_mode
from .library import all_templates, get_template, scenario_catalog, template_summary
from .matlab_adapter import availability as matlab_availability
from .metrics import diagnose
from .optimizer import CONSTRAINT_KEYS, OBJECTIVES, AutoTuner, check_model_feasibility, tune_cascade
from .plants import PLANT_KINDS
from .robust import margins_at_steady_state, run_scenarios, validation_scenarios
from .sim import inner_loop_case, simulate, validate_case
from .tasks import evaluate_task


def capabilities():
    return {
        "version": VERSION, "algorithm": ALGORITHM_VERSION, "root": str(storage.ROOT), "data_dir": str(storage.DATA),
        "plant_kinds": {k: {kk: v[kk] for kk in ("label", "family", "equation", "params", "outputs")} for k, v in PLANT_KINDS.items()},
        "objectives": {k: v["label"] for k, v in OBJECTIVES.items()},
        "constraints": CONSTRAINT_KEYS,
        "support_matrix": SUPPORT_MATRIX,
        "matlab": matlab_availability(),
    }


SUPPORT_MATRIX = [
    {"feature": "仿真对象库（16 种对象，含评测器同款 4 种）", "status": "已支持（仿真）"},
    {"feature": "P/PI/PD/PID、参数锁定、方向、采样周期、限幅、变化率限制、3 种抗饱和、测量侧/误差侧微分、设定值权重、误差死区", "status": "已支持（仿真）"},
    {"feature": "串级双环（先内后外整定）", "status": "已支持（仿真）"},
    {"feature": "本地自动整定（规则初值+探索+NM 精修，约束优先、预算/时间/取消、缓存、回退最佳）", "status": "已支持（仿真）"},
    {"feature": "继电反馈/开环阶跃辨识实验 + ZN/CC/CHR/AMIGO/SIMC/IMC/TL 规则", "status": "已支持（仿真对象上实际运行实验）"},
    {"feature": "鲁棒性：种子 0/17/42、时间常数±20%、增益±15%、噪声加大、额外滞后；频域 GM/PM/Ms", "status": "已支持（仿真，频域为线性化近似）"},
    {"feature": "赛题判据（到达时限、误差带、停留、范围）", "status": "已支持（仿真近似，不等于官方评分）"},
    {"feature": "CSV 历史数据：检查、指标、FOPDT/SOPDT/IPDT 辨识、建议", "status": "已支持（离线建议模式）"},
    {"feature": "代码导出：C / Arduino(含协议) / Python / MATLAB / 课程代码写法（江协）；增益形式换算", "status": "已支持"},
    {"feature": "课程算法变体：增量式、积分限幅、积分分离、变速积分、微分先行、不完全微分、输出偏移、输入死区（与课程 C 代码逐步一致）", "status": "已支持（仿真与代码导出）；PTP-1 固件核心为标准位置式"},
    {"feature": "PTP-1 串口协议（写入→ACK→GET 读回校验）+ 设备在环整定 + 协议自检", "status": "仅协议模拟测试（虚拟设备）；未接实物验证"},
    {"feature": "llm-pid-tuner 参考固件兼容（遥测 p/i/d 列读回）与只读监视", "status": "仅协议模拟测试（虚拟设备）；未接实物验证"},
    {"feature": "设备开环阶跃辨识（OUT 手动输出）→ 保守规则初值 → 设备实验/整定", "status": "已在主机版 STM32 电机固件上运行验证；未接实物"},
    {"feature": "固件：Arduino UNO/ESP32、MSPM0G3507、STM32 HAL 接入层（同一份 C 核心）", "status": "已编译通过（见 reports/firmware_build_latest.md）；主机版 C 固件已端到端运行测试；未烧录实物"},
    {"feature": "MATLAB/Simulink 适配（操作模型副本）", "status": "未验证（未安装与当前 Python 匹配的 MATLAB Engine）"},
    {"feature": "Claude Code / Codex 通过 CLI 或 MCP 参与调参", "status": "已支持（本地工具接口）"},
    {"feature": "模型 API（Anthropic / OpenAI 兼容）在应用内给建议", "status": "未验证（需用户自备密钥）"},
    {"feature": "CAN / Modbus / TCP 设备驱动", "status": "未实现（规划）"},
    {"feature": "36 个场景条目中“待建模”的项目、真实设备", "status": "未实现/未验证"},
]


def list_templates():
    return [template_summary(t) for t in all_templates()]


def template(tid):
    return get_template(tid)


def validate(case: dict):
    errors = validate_case(case)
    warnings = []
    if not errors:
        inf = check_model_feasibility(case)
        if inf:
            warnings.append("目标可能不可达：" + inf["evidence"])
        dt = case["dt"]
        if case.get("derivative_filter_tau_s", 0.02) < dt:
            warnings.append("微分滤波时间常数小于采样周期，滤波基本不起作用")
        sens = case.get("sensor") or {}
        if sens.get("hold_s") and sens["hold_s"] < dt:
            warnings.append("采样保持周期小于 dt，无效")
    return {"ok": not errors, "errors": errors, "warnings": warnings}


def _trial_record(case, gains, inner_gains, seed, res, trace, project_id, kind="trial", source="simulation", note=None, extra=None):
    task_report = evaluate_task(trace, case["task"], res) if case.get("task") else None
    rec = {
        "kind": kind, "source": source, "project_id": project_id or "default", "template_id": case.get("id"),
        "case_name": case.get("name"), "case": case, "gains": list(gains), "inner_gains": inner_gains, "seed": seed,
        "status": res["status"], "result": res, "diagnosis": diagnose(res, case, trace),
        "task_report": task_report, "task_summary": f"{task_report['passed']}/{task_report['total']}" if task_report else None,
        "note": note, "data_origin": "仿真合成数据（非实测）" if source == "simulation" else source,
    }
    if extra:
        rec.update(extra)
    return rec


def run_trial(case: dict, gains, inner_gains=None, seed: int = 0, project_id: str = None, note: str = None,
              with_margins: bool = True, save: bool = True, max_points: int = 3000):
    v = validate(case)
    if not v["ok"]:
        raise ValueError("配置无效：" + "；".join(v["errors"]))
    gains = [float(x) for x in gains]
    if any((not math.isfinite(x)) or x < 0 for x in gains):
        raise ValueError("增益必须是有限非负数")
    if case.get("cascade") and inner_gains is None:
        ci = case["cascade"]["inner"]
        inner_gains = [ci.get("kp", 0), ci.get("ki", 0), ci.get("kd", 0)]
    t0 = time.time()
    res, trace = simulate(case, gains, seed, inner_gains=inner_gains)
    res["elapsed_s"] = round(time.time() - t0, 4)
    margins = None
    if with_margins and not case.get("cascade") and res["status"] == "completed":
        try:
            from .robust import loop_margins
            margins = loop_margins(case, gains, res["final_state"], res["final_u"])
        except Exception as exc:  # noqa: BLE001
            margins = {"available": False, "reason": str(exc)}
    rec = _trial_record(case, gains, inner_gains, seed, res, trace, project_id, note=note, extra={"margins": margins, "warnings": v["warnings"]})
    if save:
        rec = storage.save_experiment(rec, trace)
    out = dict(rec)
    out["trace"] = storage.decimate_columns(storage.trace_to_columns(trace), max_points)
    return out


def read_experiment(eid, with_trace=True, max_points=3000):
    return storage.load_experiment(eid, with_trace, max_points)


def list_experiments(project_id=None, limit=200, kind=None):
    return storage.list_experiments(project_id, limit, kind)


def compare(ids, max_points=1500):
    rows = []
    configs = set()
    for eid in ids:
        rec = storage.load_experiment(eid, True, max_points)
        m = (rec.get("result") or {}).get("metrics") or {}
        configs.add(rec.get("config_id"))
        rows.append({"id": eid, "gains": rec.get("gains"), "inner_gains": rec.get("inner_gains"), "seed": rec.get("seed"),
                     "status": rec.get("status"), "config_id": rec.get("config_id"), "case_name": rec.get("case_name"),
                     "source": rec.get("source"), "task": rec.get("task_summary"),
                     "metrics": {k: m.get(k) for k in ("iae", "normalized_mean_abs_error", "rmse", "overshoot_fraction", "settling_time_s",
                                                         "tail_mean_abs_error", "saturation_fraction", "output_total_variation",
                                                         "rise_time_s", "disturbance_recovery_time_s")},
                     "trace": rec.get("trace")})
    note = "全部实验配置一致，可直接比较" if len(configs) <= 1 else "注意：实验配置不同（对象/时长/工况/种子可能不同），指标不在同一口径"
    return {"rows": rows, "same_config": len(configs) <= 1, "note": note}


def robustness(case, gains, inner_gains=None, project_id=None, save=True):
    if case.get("cascade") and inner_gains is None:
        ci = case["cascade"]["inner"]
        inner_gains = [ci.get("kp", 0), ci.get("ki", 0), ci.get("kd", 0)]
    rows = run_scenarios(gains, validation_scenarios(case), inner_gains=inner_gains)
    margins = None if case.get("cascade") else margins_at_steady_state(case, gains)
    ok = sum(r["status"] == "completed" for r in rows)
    out = {"kind": "robustness", "gains": list(gains), "inner_gains": inner_gains, "rows": rows, "margins": margins,
           "completed": ok, "total": len(rows), "template_id": case.get("id"), "case_name": case.get("name"),
           "note": "验证集合预先固定且不参与搜索：种子 0/17/42、时间常数 ±20%、增益 ±15%、噪声加大、额外 2 步滞后"}
    if save:
        rec = storage.save_experiment({"kind": "robustness", "source": "simulation", "project_id": project_id or "default",
                                       "template_id": case.get("id"), "case_name": case.get("name"), "case": case,
                                       "gains": list(gains), "inner_gains": inner_gains, "status": "completed",
                                       "result": out})
        out["id"] = rec["id"]
    return out


def identify(case, method="relay", mode="PID", seed=0, project_id=None):
    if case.get("cascade"):
        case = inner_loop_case(case)
    if method == "relay":
        run = relay_test(case, seed=seed)
        rules = rules_from_ultimate(run["analysis"]["Ku"], run["analysis"]["Pu"]) if run["analysis"] else []
        model = run["analysis"]
    else:
        run = step_test(case, seed=seed)
        fit = fopdt_from_step_run(run)
        model = {k: fit[k] for k in ("model", "params", "fit_train_percent")} if fit else None
        rules = []
        if fit:
            p = fit["params"]
            rules = rules_from_fopdt(p["K"], p["tau"], p["theta"], case["dt"]) if fit["model"] == "fopdt" else rules_from_ipdt(p["Kv"], p["theta"], case["dt"])
            run["prediction"] = fit["prediction"]
    rules = filter_by_mode(rules, mode)
    trace = [{"timestamp_s": t, "u": u, "y": y} for t, u, y in zip(run["t"], run["u"], run["y_measured"])]
    rec = storage.save_experiment({"kind": "identify_" + method, "source": "simulation", "project_id": project_id or "default",
                                   "template_id": case.get("id"), "case_name": case.get("name"), "case": case,
                                   "status": run["status"], "result": {"model": model, "rules": rules, "stop_reason": run["stop_reason"]}},
                                  trace)
    cols = storage.decimate_columns(storage.trace_to_columns(trace), 2500)
    return {"id": rec["id"], "method": method, "status": run["status"], "stop_reason": run["stop_reason"], "model": model,
            "rules": rules, "trace": cols, "prediction": run.get("prediction") and storage.decimate_columns({"columns": ["p"], "data": {"p": run["prediction"]}}, 2500),
            "note": "辨识实验在仿真对象上真实运行；规则结果只是初值，需仿真/实验验证"}


def analyze_csv(text, mapping=None, time_unit="s", drop_invalid=False, output_limits=None, project_id=None):
    rep = _analyze_csv(text, mapping, time_unit, drop_invalid, output_limits)
    if not rep.get("errors"):
        rec = storage.save_experiment({"kind": "csv_analysis", "source": "csv_offline", "project_id": project_id or "default",
                                       "status": "completed", "case_name": "CSV 离线分析",
                                       "result": {k: v for k, v in rep.items() if k != "series"}})
        rep["id"] = rec["id"]
    return rep


def codegen(kind, gains, case):
    extra = case.get("controller") or {}
    cfg = {"dt": case["dt"], "output_limits": case["output_limits"], "direction": case.get("direction", 1),
           "derivative_filter_tau": case.get("derivative_filter_tau_s", 0.02), "bias": case.get("bias", 0),
           "setpoint_weight": extra.get("setpoint_weight", 1.0), "rate_limit": extra.get("rate_limit")}
    for k in ("form", "integral_separation", "variable_integral_k", "integral_state_limit", "error_deadband",
              "deadband_zero_output", "output_offset", "derivative_on"):
        if k in extra:
            cfg[k] = extra[k]
    if case.get("kit"):
        cfg["knob_full_scale"] = case["kit"].get("knob_full_scale", 2.0)
    return generate(kind, gains, cfg)


def forms(gains, case):
    return convert_forms(*gains, case["dt"], case.get("derivative_filter_tau_s", 0.02), case.get("direction", 1))


# ------------------------------------------------------------------ 后台任务
class Job:
    def __init__(self, kind, request):
        self.id = storage.new_id("J")
        self.kind = kind
        self.request = request
        self.state = "CREATED"
        self.created = time.time()
        self.events = []
        self.history = []
        self.best = None
        self.phase = None
        self.evals = 0
        self.budget = request.get("budget")
        self.result = None
        self.error = None
        self.cancel_flag = threading.Event()
        self.thread = None
        self.experiment_id = None
        self.best_trial_id = None
        self.loop = None
        self.log = []

    def snapshot(self, since=0):
        return {"id": self.id, "kind": self.kind, "state": self.state, "phase": self.phase, "evals": self.evals,
                "budget": self.budget, "best": self.best, "loop": self.loop, "elapsed_s": round(time.time() - self.created, 2),
                "history": self.history[since:], "history_len": len(self.history), "error": self.error,
                "experiment_id": self.experiment_id, "best_trial_id": self.best_trial_id, "log": self.log[-60:],
                "result": _strip_result(self.result) if self.result else None}


def _strip_result(r):
    r = copy.deepcopy(r)
    for part in ([r] if "history" in r else []) + [r.get("inner") or {}, r.get("outer") or {}]:
        if isinstance(part, dict):
            part.pop("history", None)
    return r


class JobManager:
    def __init__(self, max_active=2):
        self.jobs = {}
        self.lock = threading.Lock()
        self.max_active = max_active

    def active(self):
        return [j for j in self.jobs.values() if j.state in ("CREATED", "VALIDATING", "RUNNING", "CANCELLING")]

    def start_autotune(self, request: dict, device_session=None):
        with self.lock:
            if len(self.active()) >= self.max_active:
                raise RuntimeError("已有自动整定任务在运行，请等待或取消后再启动")
            job = Job("autotune", request)
            self.jobs[job.id] = job
        job.thread = threading.Thread(target=self._run_autotune, args=(job, device_session), daemon=True)
        job.thread.start()
        return job.snapshot()

    def start_autopilot(self, spec: dict, device_session):
        """一键全自动整定（任意 PTP-1 设备）：静止观测 → 自适应开环辨识 → 自动配置 → 在环整定 → 复测 → 写入。"""
        with self.lock:
            if len(self.active()) >= self.max_active:
                raise RuntimeError("已有任务在运行，请等待或取消后再启动")
            job = Job("autopilot", spec)
            self.jobs[job.id] = job
        job.thread = threading.Thread(target=self._run_autopilot, args=(job, device_session), daemon=True)
        job.thread.start()
        return job.snapshot()

    def _run_autopilot(self, job: Job, session):
        from .autopilot import run_autopilot
        spec = job.request
        job.state, job.loop = "RUNNING", "device"

        def progress(ev):
            if ev["type"] == "phase":
                job.phase = ev.get("phase")
                if ev.get("text"):
                    job.log.append({"t": round(time.time() - job.created, 1), "phase": ev.get("phase"), "text": ev["text"]})
            elif ev["type"] == "evaluation":
                rec = ev["record"]
                job.history.append({k: rec.get(k) for k in ("index", "stage", "gains", "J", "score", "feasible", "violations",
                                                            "targets_met", "metrics", "task", "elapsed_s")} | {"loop": "device"})
                job.evals = len(job.history)
                if ev.get("best"):
                    job.best = {k: ev["best"].get(k) for k in ("index", "gains", "J", "score", "metrics", "task", "targets_met")} | {"loop": "device"}
        try:
            result = run_autopilot(session, spec, progress, job.cancel_flag.is_set)
            trace = [{"timestamp_s": r["t"], "u": r["u"], "y": r["y"]} for r in result.pop("open_loop_trace", [])]
            result["tune"] = {k: v for k, v in result["tune"].items() if k != "history"}
            job.result = result
            exp = storage.save_experiment({"kind": "autopilot", "source": session.source, "project_id": spec.get("project_id", "default"),
                                           "template_id": "AUTO", "case_name": "全自动整定（设备辨识生成）", "case": result["case"],
                                           "gains": result["final_gains"], "status": "completed", "conclusion": "AUTOPILOT_DONE",
                                           "request": {k: v for k, v in spec.items()}, "result": result}, trace)
            job.experiment_id = exp["id"]
            job.state = "COMPLETED"
        except Exception as exc:  # noqa: BLE001
            job.error = f"{exc}"
            job.events.append(traceback.format_exc())
            job.state = "CANCELLED" if job.cancel_flag.is_set() else "FAILED"
            try:
                session._send("STOP")
            except Exception:  # noqa: BLE001
                pass

    def _run_autotune(self, job: Job, device_session):
        req = job.request
        try:
            job.state = "VALIDATING"
            case = req["case"]
            if device_session is None:
                v = validate(case)
                if not v["ok"]:
                    raise ValueError("配置无效：" + "；".join(v["errors"]))
            job.state = "RUNNING"

            def progress(ev):
                if ev["type"] == "evaluation":
                    rec = ev["record"]
                    job.history.append({k: rec[k] for k in ("index", "stage", "gains", "J", "score", "feasible", "violations",
                                                            "targets_met", "metrics", "task", "elapsed_s")} | {"loop": job.loop})
                    job.evals = len(job.history)
                    if ev["best"]:
                        job.best = {k: ev["best"][k] for k in ("index", "gains", "J", "score", "metrics", "task", "targets_met")} | {"loop": job.loop}
                elif ev["type"] == "phase":
                    job.phase = ev["phase"]
            cancel = job.cancel_flag.is_set
            if device_session is not None:
                from .device import device_tuner_class
                job.loop = "device"
                tuner = device_tuner_class()(req, device_session, progress, cancel)
                result = tuner.run()
            elif case.get("cascade") and req.get("loop", "both") == "both":
                job.loop = "inner"

                from .optimizer import AutoTuner as _AT
                ci = case["cascade"]["inner"]
                inner_req = dict(req, loop="inner", budget=max(10, int(req.get("budget", 80)) // 2),
                                 mode=req.get("inner_mode", ci.get("mode", "PI")),
                                 initial=req.get("inner_initial") or [ci.get("kp", 1.0), ci.get("ki", 0.0), ci.get("kd", 0.0)],
                                 locks=req.get("inner_locks"), targets=None, constraints=req.get("inner_constraints"), bounds=req.get("inner_bounds"))
                inner = _AT(inner_req, progress, cancel).run()
                result = {"inner": inner, "outer": None}
                if inner["best"] and inner["stop_reason"] != "cancelled":
                    job.loop = "outer"
                    job.best = None
                    outer_req = dict(req, loop="outer", budget=max(10, int(req.get("budget", 80)) - inner["evaluations"]),
                                     inner_gains=inner["best"]["gains"])
                    outer = _AT(outer_req, progress, cancel).run()
                    result.update({"outer": outer, "conclusion": outer["conclusion"], "conclusion_text": "先内环后外环。" + outer["conclusion_text"],
                                   "inner_gains": inner["best"]["gains"], "outer_gains": outer["best"]["gains"] if outer["best"] else None,
                                   "best": outer["best"]})
                else:
                    result.update({"conclusion": "CANCELLED" if inner["stop_reason"] == "cancelled" else "NO_FEASIBLE_FOUND",
                                   "conclusion_text": "内环未得到可行参数或已取消，未整定外环（先内后外）。", "best": None})
            else:
                job.loop = req.get("loop", "outer") if case.get("cascade") else "single"
                result = AutoTuner(req, progress, cancel).run()
            job.result = result
            # 保存：整定记录 + 最佳参数复现实验（带曲线）
            exp = storage.save_experiment({"kind": "autotune", "source": getattr(device_session, "source", "virtual_device") if device_session else "simulation",
                                           "project_id": req.get("project_id", "default"), "template_id": case.get("id"),
                                           "case_name": case.get("name"), "case": case, "job_id": job.id,
                                           "status": "completed", "conclusion": result.get("conclusion"),
                                           "request": {k: v for k, v in req.items() if k != "case"}, "result": result})
            job.experiment_id = exp["id"]
            best = result.get("best")
            if best and device_session is None:
                pid_ = req.get("project_id")
                trial = None
                if case.get("cascade"):
                    loop = req.get("loop", "both")
                    if loop == "both" and result.get("outer_gains"):
                        trial = run_trial(case, result["outer_gains"], result["inner_gains"], 0, pid_, note=f"自动整定 {job.id} 的最佳参数（串级）")
                    elif loop == "inner":
                        trial = run_trial(inner_loop_case(case), best["gains"], None, 0, pid_, note=f"自动整定 {job.id} 的内环最佳参数")
                    elif loop == "outer":
                        trial = run_trial(case, best["gains"], req.get("inner_gains"), 0, pid_, note=f"自动整定 {job.id} 的外环最佳参数")
                else:
                    trial = run_trial(case, best["gains"], None, 0, pid_, note=f"自动整定 {job.id} 的最佳参数")
                job.best_trial_id = trial["id"] if trial else None
            job.state = "CANCELLED" if result.get("stop_reason") == "cancelled" or result.get("conclusion") == "CANCELLED" else "COMPLETED"
        except Exception as exc:  # noqa: BLE001
            job.error = f"{exc}"
            job.events.append(traceback.format_exc())
            job.state = "FAILED"

    def get(self, jid):
        if jid not in self.jobs:
            raise KeyError(f"任务 {jid} 不存在（服务重启后运行中的任务不会保留，已完成的结果在实验记录中）")
        return self.jobs[jid]

    def cancel(self, jid):
        job = self.get(jid)
        if job.state in ("CREATED", "VALIDATING", "RUNNING"):
            job.state = "CANCELLING"
            job.cancel_flag.set()
        return job.snapshot()

    def wait(self, jid, timeout=None):
        job = self.get(jid)
        job.thread.join(timeout)
        return job.snapshot()


JOBS = JobManager()


def autotune_blocking(request: dict, progress=None):
    """命令行用：同步运行（Ctrl+C 取消）。"""
    snap = JOBS.start_autotune(request)
    job = JOBS.get(snap["id"])
    last = 0
    try:
        while job.thread.is_alive():
            job.thread.join(0.5)
            if progress and len(job.history) > last:
                for h in job.history[last:]:
                    progress(h)
                last = len(job.history)
    except KeyboardInterrupt:
        JOBS.cancel(job.id)
        job.thread.join()
    return job.snapshot()


def propose(case, candidate: dict, project_id=None, reference_job: str = None, max_step_ratio=None, seed=0, inner_gains=None):
    """外部（AI 助手/用户脚本）提交候选：本地校验通过才运行仿真。"""
    mode = ((case.get("controller") or {}).get("mode") or "PID").upper()
    locks = candidate.get("locks") or {}
    bounds = candidate.get("bounds")
    reference = candidate.get("reference")
    check = validate_candidate(candidate, mode, locks, bounds, reference, max_step_ratio)
    if not check["ok"]:
        return {"accepted": False, "errors": check["errors"]}
    trial = run_trial(case, check["gains"], inner_gains, seed, project_id, note=("AI/外部候选：" + str(candidate.get("reason", ""))[:200]))
    trial.pop("trace", None)
    return {"accepted": True, "experiment": trial}


# ------------------------------------------------------------------ 设备
HOST_FIRMWARE = {  # 在电脑上运行的“同一份固件代码”（firmware/host_test 编译）
    "host_fw": ("ptp1_host.exe", "通用 C 核心 + 内置一阶对象（模板 HWSIM）"),
    "host_stm32_speed": ("stm32_motor_speed_host.exe", "STM32 电机固件·速度环 + 电机/编码器模型（模板 MOT03）"),
    "host_stm32_pos": ("stm32_motor_pos_host.exe", "STM32 电机固件·位置环 + 电机/编码器模型（模板 MOT04）"),
}


def _safety_ok(safety, case):
    """真实设备必须给出有限的测量安全范围，且实验目标在范围内。"""
    if not safety:
        return "真实设备实验必须填写测量安全下限/上限"
    lo, hi = safety.get("y_min"), safety.get("y_max")
    if lo is None or hi is None or not (math.isfinite(lo) and math.isfinite(hi)) or lo >= hi or abs(lo) >= 1e8 or abs(hi) >= 1e8:
        return "测量安全下限/上限必须是有限值（不能保留默认的 ±1e9），且下限小于上限"
    for v in (case["initial_y"], case["target"]):
        if not lo <= v <= hi:
            return f"实验初值/目标 {v} 不在安全范围 [{lo}, {hi}] 内"
    return None


class DeviceManager:
    def __init__(self):
        self.session = None
        self.case = None
        self.lock = threading.Lock()
        self.confirmed = False

    def status(self):
        from .device import list_serial_ports
        s = self.session
        return {"connected": bool(s and s.t.is_open), "source": s.source if s else None, "info": s.info if s else None,
                "protocol": s.protocol if s else None, "capabilities": sorted(s.capabilities) if s else None,
                "last_readback": s.last_readback if s else None, "ports": list_serial_ports(),
                "host_fw_available": {k: (storage.ROOT / "firmware" / "host_test" / "build" / v[0]).exists() for k, v in HOST_FIRMWARE.items()},
                "note": "virtual_device = 用仿真模型模拟的设备，仅用于协议测试；serial_device = 真实串口设备"}

    def _make_transport(self, kind, port, baud, case, time_scale, personality="ptp1"):
        from .device import ProcessTransport, SerialTransport, VirtualTransport
        if kind in HOST_FIRMWARE:
            exe = storage.ROOT / "firmware" / "host_test" / "build" / HOST_FIRMWARE[kind][0]
            if not exe.exists():
                raise ValueError(f"未找到主机版固件 {exe.name}：运行 python tools/firmware_build.py --skip-esp32（需要 Visual Studio C++）")
            if personality != "ptp1":
                raise ValueError("主机版固件只支持 PTP-1 协议")
            return ProcessTransport(str(exe), time_scale)
        if kind == "virtual":
            if not case:
                raise ValueError("虚拟设备需要选择一个仿真模板作为对象")
            return VirtualTransport(case, time_scale=time_scale, personality=personality)
        if kind == "serial":
            if not port:
                raise ValueError("请选择或填写串口号（如 COM5）")
            return SerialTransport(port, baud)
        raise ValueError("kind 只能是 virtual / serial / " + " / ".join(HOST_FIRMWARE))

    def connect(self, kind, port=None, baud=115200, case=None, time_scale=50.0, protocol="ptp1",
                confirm_real_device=False, allow_no_stop=False):
        from .device import DeviceSession, LegacySession
        if kind == "serial" and not confirm_real_device:
            raise ValueError("连接真实设备前请勾选安全确认：执行器有硬件限位/急停、固件已做输出限幅、你在现场可随时断电")
        if protocol == "llm-pid-tuner" and kind == "serial" and not allow_no_stop:
            raise ValueError("llm-pid-tuner 固件没有 STOP 命令，主机无法让执行器停机；请确认“允许无 STOP 协议”后再连接")
        with self.lock:
            self.disconnect()
            personality = "legacy" if protocol == "llm-pid-tuner" else "ptp1"
            tr = self._make_transport(kind, port, baud, case, time_scale, personality)
            s = LegacySession(tr) if protocol == "llm-pid-tuner" else DeviceSession(tr)
            info = s.connect()
            self.session = s
            self.case = case
            self.confirmed = bool(confirm_real_device)
            return {"connected": True, "info": info, "source": s.source, "protocol": s.protocol,
                    "capabilities": sorted(s.capabilities)}

    def disconnect(self):
        if self.session:
            try:
                self.session.close()
            finally:
                self.session = None
        return {"connected": False}

    def check_safety(self, case, safety):
        if self.session and self.session.source == "serial_device":
            err = _safety_ok(safety, case)
            if err:
                raise ValueError(err)

    def trial(self, case, gains, safety=None, project_id=None):
        if not self.session:
            raise RuntimeError("设备未连接")
        self.check_safety(case, safety)
        with self.lock:
            res, trace = self.session.run_step_experiment(case, gains, safety)
        rec = _trial_record(case, gains, None, None, res, trace, project_id, kind="device_trial", source=self.session.source)
        rec = storage.save_experiment(rec, trace)
        out = dict(rec)
        out["trace"] = storage.decimate_columns(storage.trace_to_columns(trace), 3000)
        return out

    def self_test(self, seconds=1.0):
        """协议自检：握手、能力、参数读回、数据流（帧率/单调/丢帧）。PTP-1 下做一次“读回值原样写回再读回”的无害往返。"""
        from .device import parse_legacy, parse_ptp1
        if not self.session:
            raise RuntimeError("设备未连接")
        s = self.session
        checks = []

        def add(name, ok, detail):
            checks.append({"name": name, "passed": bool(ok), "detail": detail})
        with self.lock:
            add("握手", bool(s.info), s.info or "无")
            add("协议能力", True, ",".join(sorted(s.capabilities)) or "（设备未声明）")
            if s.protocol == "ptp1":
                if "GET" in s.capabilities:
                    try:
                        rb = s.read_back()
                        add("参数读回 GET", True, f"Kp={rb['kp']:.6g} Ki={rb['ki']:.6g} Kd={rb['kd']:.6g} SP={rb['setpoint']:.6g} 运行={rb['running']}")
                        w = s.set_pid(rb["kp"], rb["ki"], rb["kd"])
                        add("写入→ACK→读回往返（写回原值，无害）", w.get("readback_verified"), "一致" if w.get("readback_verified") else str(w))
                    except Exception as exc:  # noqa: BLE001
                        add("参数读回 GET", False, str(exc))
                else:
                    add("参数读回 GET", False, "设备不支持 GET：写参数后无法确认，建议改用本软件生成的固件")
            frames, t_end = [], time.time() + seconds
            while time.time() < t_end:
                line = s.t.read_line(0.05)
                f = parse_ptp1(line) if s.protocol == "ptp1" else parse_legacy(line)
                if f:
                    frames.append(f)
            s.pending_frames.clear()
        if len(frames) < 2:
            add("数据流", False, f"{seconds}s 内只收到 {len(frames)} 帧（设备未上报或波特率不对）")
        else:
            ms = [f["device_ms"] for f in frames]
            mono = all(b > a for a, b in zip(ms, ms[1:]))
            span = (ms[-1] - ms[0]) / 1000.0
            rate = (len(frames) - 1) / span if span > 0 else 0
            gaps = 0
            import re as _re
            m_dt = _re.search(r"DT_MS=(\d+)", s.info or "")
            m_rep = _re.search(r"REPORT_EVERY=(\d+)", s.info or "")
            rep = int(m_rep.group(1)) if m_rep else 1
            if s.protocol == "ptp1":
                fr = [f["frame"] for f in frames]
                gaps = sum((b - a) // rep - 1 for a, b in zip(fr, fr[1:]) if b - a > rep)
            add("数据流", mono, f"{len(frames)} 帧，设备时间跨度 {span:.3f}s，约 {rate:.1f} 帧/秒（按设备时间）；时间单调={mono}；丢帧 {gaps}")
            if m_dt and self.case:
                dev_dt = int(m_dt.group(1)) / 1000.0
                add("控制周期与工作台 dt 一致", abs(dev_dt - self.case["dt"]) <= 1e-9 + 0.001,
                    f"设备声明 DT_MS={m_dt.group(1)}（{dev_dt}s），工作台 dt={self.case['dt']}s；不一致时整定出的 Ki/Kd 含义会变")
            if self.case:
                expect = 1 / ((int(m_dt.group(1)) / 1000.0) if m_dt else self.case["dt"]) / rep
                add("遥测帧率符合声明", bool(rate) and abs(rate - expect) / expect < 0.15,
                    f"期望约 {expect:.1f} 帧/秒（周期 × REPORT_EVERY={rep}），实测约 {rate:.1f} 帧/秒（按设备时间）")
        return {"checks": checks, "passed": sum(c["passed"] for c in checks), "total": len(checks),
                "source": s.source, "protocol": s.protocol}

    def identify_step(self, case, u0, u1, t_step=None, duration=None, safety=None, mode="PID", project_id=None):
        """设备开环阶跃辨识：设备上真实运行 → 拟合 FOPDT/积分模型 → 规则初值（只给建议，不自动写入）。"""
        from .identify import fit_model
        if not self.session:
            raise RuntimeError("设备未连接")
        if getattr(self.session, "protocol", "") != "ptp1":
            raise RuntimeError("开环辨识需要 PTP-1 固件（llm-pid-tuner 固件没有手动输出命令）")
        self.check_safety(case, safety)
        lo, hi = case["output_limits"]
        for v in (u0, u1):
            if not lo <= v <= hi:
                raise ValueError(f"手动输出 {v} 超出输出范围 [{lo}, {hi}]")
        duration = duration or case["duration_s"]
        t_step = t_step if t_step is not None else min(1.0, duration * 0.1)
        with self.lock:
            run = self.session.run_open_loop_step(u0, u1, t_step, duration, safety)
        rows = run["rows"]
        out = {k: v for k, v in run.items() if k != "rows"}
        out["samples"] = len(rows)
        if run["status"] == "completed" and len(rows) > 30:
            t = [r["t"] for r in rows]
            u = [r["u"] for r in rows]
            y = [r["y"] for r in rows]
            fits = []
            for model in ("fopdt", "ipdt"):
                try:
                    f = fit_model(t, u, y, model, 0.3)
                    f.pop("prediction", None)
                    fits.append(f)
                except Exception as exc:  # noqa: BLE001
                    out.setdefault("warnings", []).append(f"{model} 拟合失败：{exc}")
            if fits:
                best = max(fits, key=lambda f: f["fit_validation_percent"] if f["fit_validation_percent"] is not None else -1e9)
                out["model"] = {k: best[k] for k in ("model", "params", "fit_train_percent", "fit_validation_percent")}
                out["candidates"] = [{k: f[k] for k in ("model", "params", "fit_train_percent", "fit_validation_percent")} for f in fits]
                dt = sorted(b - a for a, b in zip(t, t[1:]))[len(t) // 2]
                p = best["params"]
                rules = rules_from_fopdt(p["K"], p["tau"], p["theta"], dt) if best["model"] == "fopdt" else rules_from_ipdt(p["Kv"], p["theta"], dt)
                out["rules"] = filter_by_mode(rules, mode)
                out["direction_hint"] = 1 if p.get("K", p.get("Kv", 1)) >= 0 else -1
                if (best["fit_validation_percent"] or 0) < 70:
                    out.setdefault("warnings", []).append("验证段拟合度低于 70%：模型不可靠，规则参数只能作为很粗的起点")
        trace = [{"timestamp_s": r["t"], "u": r["u"], "y": r["y"]} for r in rows]
        rec = storage.save_experiment({"kind": "device_identify", "source": self.session.source, "project_id": project_id or "default",
                                       "template_id": case.get("id"), "case_name": case.get("name"), "status": run["status"],
                                       "result": out}, trace)
        out["id"] = rec["id"]
        out["trace"] = storage.decimate_columns(storage.trace_to_columns(trace), 2500)
        out["note"] = "设备上真实运行的开环阶跃；规则参数只是建议初值，不会自动写入设备"
        return out

    def log(self, n=200):
        if not self.session:
            return []
        return list(self.session.log)[-n:]

    def monitor(self, kind, port=None, baud=115200, case=None, seconds=5.0, time_scale=50.0, protocol="ptp1", project_id=None,
                fmt="auto", columns=None, period_s=None):
        """只读监视（不发送任何命令）。需先断开当前连接。"""
        from .device import monitor as _monitor
        with self.lock:
            if self.session:
                raise RuntimeError("请先断开当前连接再做只读监视")
            personality = "legacy" if protocol == "llm-pid-tuner" else "ptp1"
            tr = self._make_transport(kind, port, baud, case, time_scale, personality if kind == "virtual" else "ptp1")
            r = _monitor(tr, seconds, fmt=fmt, columns=columns, period_s=period_s)
        if r["trace"]:
            rec = storage.save_experiment({"kind": "device_monitor", "source": tr.kind + "_readonly", "project_id": project_id or "default",
                                           "status": "completed", "case_name": f"只读监视（{r['format']}）",
                                           "result": {k: v for k, v in r.items() if k != "trace"}}, r["trace"])
            r["id"] = rec["id"]
            keys = [k for k in r["trace"][0].keys() if k != "plant_y_true"]
            fmtv = lambda v: "" if v is None else repr(v)  # noqa: E731
            lines = [",".join(keys)] + [",".join(fmtv(x.get(k)) for k in keys) for x in r["trace"]]
            r["csv"] = chr(10).join(lines)
        r["trace"] = storage.decimate_columns(storage.trace_to_columns(r["trace"]), 3000)
        return r


DEVICES = DeviceManager()


def ai_settings(update: Optional[dict] = None):
    s = storage.get_settings()
    if update is not None:
        ai = s.get("ai", {})
        for k in ("provider", "base_url", "model"):
            if k in update:
                ai[k] = update[k]
        if update.get("api_key"):
            ai["api_key"] = update["api_key"]
        if update.get("clear_key"):
            ai.pop("api_key", None)
        s["ai"] = ai
        storage.save_settings(s)
    ai = dict(s.get("ai", {}))
    ai["api_key_set"] = bool(ai.pop("api_key", None))
    ai["status"] = "未验证：本软件未用真实密钥测试过 API 调用；推荐用 Claude Code/Codex 通过 CLI/MCP 协作"
    return ai


def ai_suggest(case, job_id=None, history=None, constraints=None, budget_left=10, locks=None):
    s = storage.get_settings().get("ai", {})
    if job_id:
        job = JOBS.get(job_id)
        history = job.history
    history = history or []
    mode = ((case.get("controller") or {}).get("mode") or "PID").upper()
    ctx = build_context(case, history, constraints or {}, budget_left, locks or {}, mode)
    reply = call_provider(s, ctx)
    check = validate_candidate(reply, mode, locks or {})
    return {"reply": {k: v for k, v in reply.items() if k != "_raw"}, "raw": reply.get("_raw"), "validation": check, "context": ctx}
