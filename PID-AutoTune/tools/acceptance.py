"""验收脚本：按《验收标准与测试清单》B 节，用资料包的独立评测器复核本软件的整定结果。

- 评测器与用例使用 vendor_benchmark/ 的只读副本，先校验 SHA256 与资料包原件一致；
- 弱初值 [0.2,0,0] 对比：T01/M01/P01 相同配置、预算与指标；归一化 IAE 由独立评测器重新计算；
- 全部 12 例都报告结论、约束、预算、耗时（不挑案例）；
- 噪声案例用种子 0/17/42 复测；用预先固定、未参与搜索的变体（时间常数 ±20%、增益 ±15%、噪声加大）验证。
"""
from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT / "vendor_benchmark"
PACKAGE = ROOT.parent / "Claude_PID自动调参开发资料包" / "03_评测基准"
sys.path.insert(0, str(ROOT))

from pidtune.optimizer import tune  # noqa: E402

BUDGET = 60
WEAK = [0.2, 0.0, 0.0]
VARIANT_SPEC = {  # 预先固定的验证变体（不参与搜索）
    "first_order": [("tau", 0.8), ("tau", 1.2), ("gain", 0.85), ("gain", 1.15)],
    "position": [("mass", 0.8), ("mass", 1.2), ("gain", 0.85), ("gain", 1.15)],
    "second_order": [("wn", 1.25), ("wn", 1 / 1.2), ("gain", 0.85), ("gain", 1.15)],
    "tank": [("area", 0.8), ("area", 1.2), ("gain", 0.85), ("gain", 1.15)],
}


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def load_bench():
    spec = importlib.util.spec_from_file_location("benchmark_runner_vendor", VENDOR / "benchmark_runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_acceptance(budget=BUDGET):
    t_all = time.time()
    report = {"date": time.strftime("%Y-%m-%d %H:%M:%S"), "budget_per_case": budget, "weak_initial": WEAK,
              "objective": "balanced（默认）", "evaluator": "vendor_benchmark/benchmark_runner.py（资料包独立评测器只读副本）"}
    # 1. 文件完整性
    integ = {}
    recorded = dict(line.split(" *")[::-1] for line in (VENDOR / "ORIGINAL_SHA256.txt").read_text().split("\n") if line.strip())
    for name in ("benchmark_runner.py", "cases.json", "test_benchmarks.py", "expected_diagnostics.json"):
        h = sha(VENDOR / name)
        orig = sha(PACKAGE / name) if (PACKAGE / name).exists() else None
        integ[name] = {"vendor_sha256": h, "matches_recorded": recorded.get(name, "").strip() == h,
                       "matches_package_original": (orig == h) if orig else "资料包原件不可访问"}
    report["integrity"] = integ
    # 2. 评测器自带测试
    proc = subprocess.run([sys.executable, "-m", "unittest", "-v", "test_benchmarks"], cwd=VENDOR, capture_output=True, text=True)
    report["vendor_unittest"] = {"returncode": proc.returncode, "summary": proc.stderr.strip().splitlines()[-1] if proc.stderr else ""}
    bench = load_bench()
    cases = {c["id"]: c for c in json.loads((VENDOR / "cases.json").read_text(encoding="utf-8"))["cases"]}
    rows = []
    for cid, case in cases.items():
        t0 = time.time()
        r = tune({"case": case, "initial": WEAK, "budget": budget, "objective": "balanced", "validate": False, "search_seed": 0})
        best = r["best"]
        weak_res, _ = bench.simulate(case, WEAK, 0)
        row = {"case": cid, "conclusion": r["conclusion"], "stop_reason": r["stop_reason"], "evaluations": r["evaluations"],
               "simulations": r["simulations"], "elapsed_s": round(time.time() - t0, 2),
               "weak_nmae_independent": weak_res["metrics"]["normalized_mean_abs_error"],
               "model_info_used": r["model_info_used"], "model_infeasible_evidence": r["model_infeasible_evidence"]}
        gains = best["gains"] if best else (r["best_infeasible_candidate"] or {}).get("gains")
        row["best_gains"] = gains
        if gains:
            res, trace = bench.simulate(case, gains, 0)
            lo, hi = case["output_limits"]
            row.update({
                "independent_status": res["status"], "best_nmae_independent": res["metrics"].get("normalized_mean_abs_error"),
                "overshoot": res["metrics"].get("overshoot_fraction"), "settling_time_s": res["metrics"].get("settling_time_s"),
                "outputs_within_limits": all(lo - 1e-12 <= x["output_u"] <= hi + 1e-12 for x in trace),
                "states_within_limits": res["status"] == "completed",
            })
            if row["best_nmae_independent"] is not None:
                row["relative_improvement"] = (row["weak_nmae_independent"] - row["best_nmae_independent"]) / row["weak_nmae_independent"]
            # 种子复测
            if case.get("measurement_noise_std"):
                row["seeds"] = {}
                for s in (0, 17, 42):
                    rs, _ = bench.simulate(case, gains, s)
                    row["seeds"][s] = {"status": rs["status"], "nmae": rs["metrics"].get("normalized_mean_abs_error"),
                                       "overshoot": rs["metrics"].get("overshoot_fraction")}
            # 变体验证（不参与搜索）
            row["variants"] = []
            kind = case["plant"]["kind"]
            for key, f in VARIANT_SPEC.get(kind, []):
                vc = copy.deepcopy(case)
                vc["plant"][key] = vc["plant"][key] * f
                rv, _ = bench.simulate(vc, gains, 0)
                row["variants"].append({"change": f"{key}×{f:.3g}", "status": rv["status"], "nmae": rv["metrics"].get("normalized_mean_abs_error"),
                                        "overshoot": rv["metrics"].get("overshoot_fraction"), "settling_time_s": rv["metrics"].get("settling_time_s")})
            vc = copy.deepcopy(case)
            vc["measurement_noise_std"] = case.get("measurement_noise_std", 0) * 2 + 0.005
            rv, _ = bench.simulate(vc, gains, 17)
            row["variants"].append({"change": "噪声标准差×2+0.005（种子17）", "status": rv["status"], "nmae": rv["metrics"].get("normalized_mean_abs_error"),
                                    "overshoot": rv["metrics"].get("overshoot_fraction"), "settling_time_s": rv["metrics"].get("settling_time_s")})
        rows.append(row)
    report["cases"] = rows
    gate = [r for r in rows if r["case"] in ("T01", "M01", "P01")]
    imps = [r.get("relative_improvement") for r in gate if r.get("relative_improvement") is not None]
    med = statistics.median(imps) if len(imps) == 3 else None
    gate_ok = med is not None and med >= 0.30 and all(r.get("outputs_within_limits") and r.get("states_within_limits") for r in gate)
    v01 = next(r for r in rows if r["case"] == "V01")
    all_variants = [v for r in rows for v in r.get("variants", [])]
    report["gates"] = {
        "B1_vendor_tests_pass": report["vendor_unittest"]["returncode"] == 0,
        "B1_evaluator_unchanged": all(v["matches_recorded"] and v["matches_package_original"] is not False for v in integ.values()),
        "B2_median_relative_iae_improvement_T01_M01_P01": med,
        "B2_pass": gate_ok,
        "B3_V01_reports_MODEL_INFEASIBLE": v01["conclusion"] == "MODEL_INFEASIBLE",
        "B4_variants_completed": f"{sum(v['status'] == 'completed' for v in all_variants)}/{len(all_variants)}",
        "B4_noise_seed_runs_completed": all(s["status"] == "completed" for r in rows for s in (r.get("seeds") or {}).values()),
    }
    report["total_elapsed_s"] = round(time.time() - t_all, 1)
    out_dir = ROOT / "reports"
    out_dir.mkdir(exist_ok=True)
    (out_dir / "acceptance_latest.json").write_text(json.dumps(report, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    (out_dir / "acceptance_latest.md").write_text(to_markdown(report), encoding="utf-8")
    return report


def _p(v):
    return "—" if v is None else f"{v*100:.1f}%"


def _f(v):
    return "—" if v is None else f"{v:.4g}"


def to_markdown(r):
    g = r["gates"]
    lines = [f"# 验收报告（自动生成 {r['date']}）", "",
             f"评测器：{r['evaluator']}；每例预算 {r['budget_per_case']} 次候选评估；弱初值 {r['weak_initial']}；目标函数 {r['objective']}。",
             "所有数据来自简化合成模型，未使用真实设备。", "", "## 关口", "",
             f"- 评测器自带 9 项测试：{'通过' if g['B1_vendor_tests_pass'] else '失败'}（{r['vendor_unittest']['summary']}）",
             f"- 评测器/用例与资料包原件一致（SHA256）：{'是' if g['B1_evaluator_unchanged'] else '否'}",
             f"- T01/M01/P01 归一化 IAE 相对改善中位数：{_p(g['B2_median_relative_iae_improvement_T01_M01_P01'])}（门槛 30%）→ {'通过' if g['B2_pass'] else '未通过'}",
             f"- V01 报告 MODEL_INFEASIBLE：{'是' if g['B3_V01_reports_MODEL_INFEASIBLE'] else '否'}",
             f"- 未参与搜索的变体完整运行：{g['B4_variants_completed']}；噪声种子 0/17/42 全部完成：{'是' if g['B4_noise_seed_runs_completed'] else '否'}",
             "", "## 全部案例（不挑选）", "",
             "| 案例 | 结论 | 评估次数 | 耗时s | 最佳参数 | 弱初值 NMAE | 最佳 NMAE（独立评测器） | 改善 | 超调 | 调节时间s | 输出/状态在限内 |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for c in r["cases"]:
        lines.append(f"| {c['case']} | {c['conclusion']} | {c['evaluations']} | {c['elapsed_s']} | {[round(x, 4) for x in (c['best_gains'] or [])]} | "
                     f"{_p(c['weak_nmae_independent'])} | {_p(c.get('best_nmae_independent'))} | {_p(c.get('relative_improvement'))} | "
                     f"{_p(c.get('overshoot'))} | {_f(c.get('settling_time_s'))} | {'是' if c.get('outputs_within_limits') and c.get('states_within_limits') else '否'} |")
    lines += ["", "## 变体与噪声种子验证（预先固定，未参与搜索）", ""]
    for c in r["cases"]:
        vs = "；".join(f"{v['change']}:{'完成' if v['status']=='completed' else '中止'} NMAE {_p(v['nmae'])} 超调 {_p(v['overshoot'])}" for v in c.get("variants", []))
        lines.append(f"- **{c['case']}** {vs}")
        if c.get("seeds"):
            lines.append("  - 种子：" + "；".join(f"{k}: NMAE {_p(v['nmae'])}" for k, v in c["seeds"].items()))
    lines += ["", "V01 证据：" + str(next(c for c in r['cases'] if c['case'] == 'V01').get('model_infeasible_evidence')), "",
              "说明：MODEL_INFEASIBLE 只在已知模型的稳态可达性证明目标超出执行器能力时给出；BUDGET_EXHAUSTED 表示用完预算并保留最佳可行解，不代表最优。"]
    return "\n".join(lines)


if __name__ == "__main__":
    rep = run_acceptance()
    print(json.dumps(rep["gates"], ensure_ascii=False, indent=1))
