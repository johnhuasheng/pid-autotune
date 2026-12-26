"""PID-AutoTune 命令行：供用户脚本和 Claude Code / Codex 等编程助手调用。所有输出为 JSON（UTF-8）。

示例：
  python pidtune_cli.py templates
  python pidtune_cli.py show --template C17B
  python pidtune_cli.py trial --template C17B --gains 0.2,0,0.17
  python pidtune_cli.py read --id E20261020-...      （--trace 输出抽稀曲线）
  python pidtune_cli.py diagnose --id E20261020-...
  python pidtune_cli.py propose --template C17B --kp 0.25 --kd 0.2 --reason "加阻尼"
  python pidtune_cli.py autotune --template T01 --budget 60 --initial 0.2,0,0
  python pidtune_cli.py robustness --template T01 --gains 20,10,0
  python pidtune_cli.py compare --ids E1,E2
  python pidtune_cli.py codegen --template T01 --gains 3,0.4,0 --kind c
  python pidtune_cli.py csv --file data.csv --time time --setpoint sp --measurement y --output u
  python pidtune_cli.py benchmark-acceptance
可用 --case-file my_case.json 代替 --template（自定义对象/实验配置，格式同模板）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from pidtune import service, storage  # noqa: E402


def out(obj):
    sys.stdout.buffer.write((storage.dumps(obj, indent=1) + "\n").encode("utf-8"))


def floats(text):
    return [float(x) for x in text.split(",")] if text else None


def load_case(a):
    if getattr(a, "case_file", None):
        return json.loads(Path(a.case_file).read_text(encoding="utf-8"))
    if getattr(a, "template", None):
        return service.template(a.template)
    raise SystemExit("需要 --template 或 --case-file")


def brief_trial(t):
    m = (t.get("result") or {}).get("metrics") or {}
    return {"id": t.get("id"), "status": t.get("status"), "gains": t.get("gains"), "inner_gains": t.get("inner_gains"),
            "seed": t.get("seed"), "source": t.get("source"),
            "metrics": {k: m.get(k) for k in ("iae", "normalized_mean_abs_error", "overshoot_fraction", "settling_time_s", "rise_time_s",
                                                "tail_mean_abs_error", "saturation_fraction", "output_total_variation",
                                                "disturbance_recovery_time_s")},
            "segments": [{k: s.get(k) for k in ("type", "t_start", "from", "to", "overshoot_fraction", "settling_time_s", "recovery_time_s", "peak_deviation")}
                         for s in m.get("segments", [])],
            "diagnosis": t.get("diagnosis"), "task_report": t.get("task_report"),
            "margins": {k: (t.get("margins") or {}).get(k) for k in ("gain_margin_db", "phase_margin_deg", "max_sensitivity_Ms")} if t.get("margins") else None}


def main(argv=None):
    ap = argparse.ArgumentParser(description="PID-AutoTune 命令行（JSON 输出）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def with_case(p):
        p.add_argument("--template")
        p.add_argument("--case-file")
        p.add_argument("--project", default="cli")
        return p

    sub.add_parser("templates", help="列出模板")
    sub.add_parser("scenarios", help="场景目录与实现状态")
    sub.add_parser("capabilities", help="对象类型、目标函数、约束、支持清单")
    with_case(sub.add_parser("show", help="输出模板完整配置"))
    p = with_case(sub.add_parser("validate"))
    p = with_case(sub.add_parser("trial", help="运行一次仿真实验"))
    p.add_argument("--gains", help="kp,ki,kd（默认用模板参考初值）")
    p.add_argument("--inner-gains")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--note")
    p.add_argument("--trace", action="store_true", help="同时输出抽稀曲线")
    p = sub.add_parser("read", help="读取实验记录")
    p.add_argument("--id", required=True)
    p.add_argument("--trace", action="store_true")
    p = sub.add_parser("diagnose", help="读取实验的指标与诊断")
    p.add_argument("--id", required=True)
    p = sub.add_parser("list", help="列出实验")
    p.add_argument("--project")
    p.add_argument("--kind")
    p.add_argument("--limit", type=int, default=30)
    p = with_case(sub.add_parser("propose", help="提交候选参数（本地校验后运行）"))
    p.add_argument("--kp", type=float, default=0.0)
    p.add_argument("--ki", type=float, default=0.0)
    p.add_argument("--kd", type=float, default=0.0)
    p.add_argument("--lock", default="", help="锁定项及值，如 kd=0")
    p.add_argument("--reference", help="参考参数（用于单步变化限制）kp,ki,kd")
    p.add_argument("--max-step-ratio", type=float)
    p.add_argument("--reason", default="")
    p.add_argument("--inner-gains")
    p.add_argument("--seed", type=int, default=0)
    p = with_case(sub.add_parser("autotune", help="本地自动整定（阻塞运行，Ctrl+C 取消）"))
    p.add_argument("--budget", type=int, default=60)
    p.add_argument("--time-limit", type=float, default=300)
    p.add_argument("--objective", default=None)
    p.add_argument("--mode")
    p.add_argument("--initial")
    p.add_argument("--lock", default="")
    p.add_argument("--info-mode", default="experiment", choices=["experiment", "blackbox", "model"])
    p.add_argument("--robust", action="store_true")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--constraints", default="{}", help='JSON，如 {"max_overshoot":0.05}')
    p.add_argument("--targets", default="{}")
    p.add_argument("--stop-on-target", action="store_true")
    p.add_argument("--quiet", action="store_true")
    p = with_case(sub.add_parser("robustness"))
    p.add_argument("--gains", required=True)
    p.add_argument("--inner-gains")
    p = with_case(sub.add_parser("identify"))
    p.add_argument("--method", default="relay", choices=["relay", "step"])
    p = sub.add_parser("compare")
    p.add_argument("--ids", required=True)
    p = with_case(sub.add_parser("codegen"))
    p.add_argument("--gains", required=True)
    p.add_argument("--kind", default="c", choices=["c", "arduino", "python", "matlab", "forms", "jiangxie"])
    p = sub.add_parser("csv", help="离线分析 CSV")
    p.add_argument("--file", required=True)
    p.add_argument("--time")
    p.add_argument("--setpoint")
    p.add_argument("--measurement")
    p.add_argument("--output")
    p.add_argument("--time-unit", default="s")
    p.add_argument("--drop-invalid", action="store_true")
    sub.add_parser("benchmark-acceptance", help="运行验收：独立评测器复核、弱初值改善、种子与变体验证")
    a = ap.parse_args(argv)

    if a.cmd == "templates":
        return out([{k: t[k] for k in ("id", "name", "category", "plant_kind", "cascade", "has_task", "status")} for t in service.list_templates()])
    if a.cmd == "scenarios":
        return out(service.scenario_catalog())
    if a.cmd == "capabilities":
        return out(service.capabilities())
    if a.cmd == "show":
        return out(load_case(a))
    if a.cmd == "validate":
        return out(service.validate(load_case(a)))
    if a.cmd == "trial":
        case = load_case(a)
        t = service.run_trial(case, floats(a.gains) or case["baseline_gains"], floats(a.inner_gains), a.seed, a.project, a.note)
        o = brief_trial(t)
        if a.trace:
            o["trace"] = storage.decimate_columns(t["trace"], 400)
        return out(o)
    if a.cmd == "read":
        rec = service.read_experiment(a.id, a.trace, 400)
        return out(rec)
    if a.cmd == "diagnose":
        rec = service.read_experiment(a.id, False)
        return out(brief_trial(rec))
    if a.cmd == "list":
        return out(service.list_experiments(a.project, a.limit, a.kind))
    if a.cmd == "propose":
        case = load_case(a)
        locks = {}
        for part in filter(None, a.lock.split(",")):
            k, v = part.split("=")
            locks[k.strip()] = float(v)
        cand = {"kp": a.kp, "ki": a.ki, "kd": a.kd, "locks": locks, "reason": a.reason, "reference": floats(a.reference)}
        r = service.propose(case, cand, a.project, max_step_ratio=a.max_step_ratio, seed=a.seed, inner_gains=floats(a.inner_gains))
        if r.get("accepted"):
            r["experiment"] = brief_trial(r["experiment"])
        return out(r)
    if a.cmd == "autotune":
        case = load_case(a)
        locks = {}
        for part in filter(None, a.lock.split(",")):
            k, v = part.split("=")
            locks[k.strip()] = float(v)
        req = {"case": case, "budget": a.budget, "time_limit_s": a.time_limit,
               "objective": a.objective or ("task" if case.get("task") else case.get("recommended_objective", "balanced")),
               "mode": a.mode or (case.get("controller") or {}).get("mode", "PID"), "locks": locks,
               "info_mode": a.info_mode, "robust_level": "robust" if a.robust else "nominal", "search_seed": a.seed,
               "constraints": json.loads(a.constraints), "targets": json.loads(a.targets), "stop_on_target": a.stop_on_target,
               "project_id": a.project}
        if a.initial:
            req["initial"] = floats(a.initial)
        if case.get("cascade"):
            req["loop"] = "both"

        def prog(h):
            if not a.quiet:
                sys.stderr.write(f"[{h['index']:>4}] {h['stage']:<28} gains={[round(x, 5) for x in h['gains']]} "
                                 f"J={'—' if h['J'] is None else round(h['J'], 5)} feasible={h['feasible']}\n")
        snap = service.autotune_blocking(req, prog)
        res = snap.get("result") or {}
        return out({"job": snap["id"], "state": snap["state"], "error": snap.get("error"), "experiment_id": snap["experiment_id"],
                    "best_trial_id": snap["best_trial_id"], "result": res})
    if a.cmd == "robustness":
        return out(service.robustness(load_case(a), floats(a.gains), floats(a.inner_gains), a.project))
    if a.cmd == "identify":
        r = service.identify(load_case(a), a.method, project_id=a.project)
        r.pop("trace", None)
        r.pop("prediction", None)
        return out(r)
    if a.cmd == "compare":
        r = service.compare(a.ids.split(","))
        for row in r["rows"]:
            row.pop("trace", None)
        return out(r)
    if a.cmd == "codegen":
        case = load_case(a)
        code = service.codegen(a.kind, floats(a.gains), case)
        sys.stdout.buffer.write(code.encode("utf-8"))
        return None
    if a.cmd == "csv":
        text = Path(a.file).read_text(encoding="utf-8-sig")
        mapping = {k: v for k, v in {"time": a.time, "setpoint": a.setpoint, "measurement": a.measurement, "output": a.output}.items() if v}
        r = service.analyze_csv(text, mapping or None, a.time_unit, a.drop_invalid, None, "cli")
        r.pop("series", None)
        if r.get("identification"):
            r["identification"]["best"].pop("prediction", None)
        return out(r)
    if a.cmd == "benchmark-acceptance":
        from tools.acceptance import run_acceptance
        return out(run_acceptance())


if __name__ == "__main__":
    main()
