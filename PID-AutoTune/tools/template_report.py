"""对全部新增模板（工程/教学/竞赛）运行自动整定并汇总：结论、参数、关键指标、赛题判据、未参与搜索的验证工况。"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pidtune.library import EXTRA_TEMPLATES  # noqa: E402
from pidtune.optimizer import tune, tune_cascade  # noqa: E402
from pidtune.robust import run_scenarios, validation_scenarios  # noqa: E402
from pidtune.sim import simulate  # noqa: E402
from pidtune.tasks import evaluate_task  # noqa: E402


def main(budget=80):
    rows = []
    for t in EXTRA_TEMPLATES:
        t0 = time.time()
        obj = "task" if t.get("task") else t.get("recommended_objective", "balanced")
        req = {"case": t, "budget": budget, "objective": obj, "validate": False}
        base_res, base_tr = simulate(t)
        base_task = evaluate_task(base_tr, t["task"], base_res) if t.get("task") else None
        if t.get("cascade"):
            r = tune_cascade(req)
            gains, inner = r.get("outer_gains"), r.get("inner_gains")
            concl = r["conclusion"]
        else:
            r = tune(req)
            gains, inner, concl = (r["best"] or {}).get("gains"), None, r["conclusion"]
        row = {"id": t["id"], "name": t["name"], "objective": obj, "conclusion": concl, "gains": gains, "inner_gains": inner,
               "baseline_task": f"{base_task['passed']}/{base_task['total']}" if base_task else None,
               "elapsed_s": round(time.time() - t0, 1)}
        if gains:
            res, tr = simulate(t, gains, 0, inner_gains=inner)
            m = res["metrics"]
            row.update({"nmae": m.get("normalized_mean_abs_error"), "overshoot": m.get("overshoot_fraction"),
                        "settling": m.get("settling_time_s")})
            if t.get("task"):
                rep = evaluate_task(tr, t["task"], res)
                row["task"] = f"{rep['passed']}/{rep['total']}"
            val = run_scenarios(gains, validation_scenarios(t), inner_gains=inner)
            row["validation_completed"] = f"{sum(v['status'] == 'completed' for v in val)}/{len(val)}"
            if t.get("task"):
                ok = 0
                for sc in validation_scenarios(t):
                    rr, tt = simulate(sc["case"], gains, sc["seed"], inner_gains=inner)
                    ok += evaluate_task(tt, t["task"], rr)["all_passed"]
                row["validation_task_all_pass"] = f"{ok}/{len(validation_scenarios(t))}"
        rows.append(row)
        print(row["id"], row["conclusion"], row.get("task"), row.get("validation_completed"), row.get("validation_task_all_pass"), flush=True)
    out = ROOT / "reports"
    out.mkdir(exist_ok=True)
    (out / "templates_latest.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    pct = lambda v: "—" if v is None else f"{v*100:.1f}%"  # noqa: E731
    lines = [f"# 新增模板自动整定汇总（{time.strftime('%Y-%m-%d %H:%M')}，每个模板预算 {budget}）", "",
             "全部为简化仿真模型；赛题判据是仿真近似检查，不等于官方评分。“验证工况”= 种子 0/17/42、时间常数±20%、增益±15%、噪声加大、额外滞后（不参与搜索）。", "",
             "| 模板 | 目标函数 | 结论 | 参数（串级为外环；内环另列） | 归一化IAE | 超调 | 调节时间s | 判据（初值→整定后） | 验证工况完成 | 验证工况判据全过 | 耗时s |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        g = [round(x, 5) for x in (r["gains"] or [])]
        ig = f"<br>内环 {[round(x, 5) for x in r['inner_gains']]}" if r.get("inner_gains") else ""
        lines.append(f"| {r['id']} {r['name']} | {r['objective']} | {r['conclusion']} | {g}{ig} | {pct(r.get('nmae'))} | {pct(r.get('overshoot'))} | "
                     f"{'—' if r.get('settling') is None else round(r['settling'], 3)} | {(r.get('baseline_task') or '—')} → {r.get('task') or '—'} | "
                     f"{r.get('validation_completed', '—')} | {r.get('validation_task_all_pass', '—')} | {r['elapsed_s']} |")
    (out / "templates_latest.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    main()
