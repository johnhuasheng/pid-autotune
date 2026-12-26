"""PID-AutoTune 单元/集成测试：python -m unittest discover -s tests -v"""
import copy
import importlib.util
import json
import math
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["PIDTUNE_DATA"] = tempfile.mkdtemp(prefix="pidtune_test_")
sys.path.insert(0, str(ROOT))

from pidtune import service  # noqa: E402
from pidtune.ai_assist import validate_candidate  # noqa: E402
from pidtune.codegen import generate  # noqa: E402
from pidtune.controller import ControllerConfig, PIDController, convert_forms  # noqa: E402
from pidtune.csvdata import analyze_csv  # noqa: E402
from pidtune.identify import fit_model, relay_test  # noqa: E402
from pidtune.library import EXTRA_TEMPLATES, all_templates, get_template  # noqa: E402
from pidtune.optimizer import AutoTuner, tune, tune_cascade  # noqa: E402
from pidtune.plants import Plant, parse_transfer_function  # noqa: E402
from pidtune.robust import ultimate_from_model  # noqa: E402
from pidtune.sim import simulate, validate_case  # noqa: E402

spec = importlib.util.spec_from_file_location("bench", ROOT / "vendor_benchmark" / "benchmark_runner.py")
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)
CASES = {c["id"]: c for c in json.loads((ROOT / "vendor_benchmark" / "cases.json").read_text(encoding="utf-8"))["cases"]}


class BenchmarkEquivalence(unittest.TestCase):
    def test_simulator_matches_independent_evaluator_exactly(self):
        for cid, case in CASES.items():
            for gains in (None, [0.2, 0, 0], [6, 4, 0.7]):
                for seed in (0, 17, 42):
                    with self.subTest(case=cid, gains=gains, seed=seed):
                        r1, t1 = bench.simulate(case, gains, seed)
                        r2, t2 = simulate(case, gains, seed)
                        self.assertEqual(r1["status"], r2["status"])
                        self.assertEqual(len(t1), len(t2))
                        for a, b in zip(t1, t2):
                            for k in a:
                                self.assertEqual(a[k], b[k])
                        for k, v in r1["metrics"].items():
                            self.assertEqual(v, r2["metrics"][k], k)


class ControllerTests(unittest.TestCase):
    def cfg(self, **kw):
        base = dict(kp=0, ki=0, kd=2, dt=0.01, output_limits=(-100, 100))
        base.update(kw)
        return ControllerConfig(**base)

    def test_no_derivative_kick_on_measurement(self):
        c = PIDController(self.cfg())
        c.update(0, 0)
        self.assertEqual(c.update(1, 0)[0], 0)

    def test_error_derivative_has_kick(self):
        c = PIDController(self.cfg(derivative_on="error"))
        c.update(0, 0)
        self.assertGreater(c.update(1, 0)[0], 0)

    def test_conditional_antiwindup(self):
        c = PIDController(self.cfg(kp=10, ki=2, kd=0, output_limits=(-1, 1)))
        for _ in range(1000):
            c.update(100, 0)
        self.assertEqual(c.integral, 0)

    def test_back_calculation_bounded(self):
        c = PIDController(self.cfg(kp=1, ki=5, kd=0, output_limits=(-1, 1), anti_windup="back_calculation"))
        for _ in range(2000):
            c.update(10, 0)
        self.assertLess(abs(c.ki * c.integral), 15)

    def test_rate_limit(self):
        c = PIDController(self.cfg(kp=100, kd=0, rate_limit=10))
        u0, _ = c.update(0, 0)
        u1, _ = c.update(1, 0)
        self.assertAlmostEqual(u1 - u0, 0.1, places=9)

    def test_mode_zeroes_terms(self):
        c = PIDController(self.cfg(kp=1, ki=5, kd=3, mode="P"))
        self.assertEqual((c.ki, c.kd), (0.0, 0.0))

    def test_form_conversion_roundtrip(self):
        f = convert_forms(2.0, 4.0, 0.25, 0.01)
        self.assertAlmostEqual(f["ideal_standard"]["Ti_s"], 0.5)
        self.assertAlmostEqual(f["ideal_standard"]["Td_s"], 0.125)
        q = f["discrete_incremental"]
        self.assertAlmostEqual(q["q0"] + q["q1"] + q["q2"], 4.0 * 0.01)


class PlantTests(unittest.TestCase):
    def test_transfer_function_parser(self):
        num, den = parse_transfer_function("2/((10s+1)(s+1))")
        self.assertAlmostEqual(num[0], 0.2)
        self.assertEqual([round(x, 9) for x in den], [0.1, 1.1, 1.0])

    def test_tf_first_order_matches_builtin(self):
        a = Plant({"kind": "transfer_function", "expr": "1/(10s+1)"})
        b = Plant({"kind": "first_order", "gain": 1, "tau": 10})
        sa, sb = a.initial_state(0), b.initial_state(0)
        for _ in range(500):
            sa, sb = a.step(sa, 1.0, 0.01), b.step(sb, 1.0, 0.01)
        self.assertAlmostEqual(a.outputs(sa)["y"], b.outputs(sb)["y"], places=9)

    def test_rejects_improper_tf(self):
        with self.assertRaises(ValueError):
            Plant({"kind": "transfer_function", "expr": "(s+1)^2/(s+1)"})

    def test_all_templates_validate_and_baseline_completes(self):
        for t in all_templates():
            with self.subTest(t=t["id"]):
                self.assertEqual(validate_case(t), [])
                res, trace = simulate(t, inner_gains=None)
                self.assertEqual(res["status"], "completed", res["stop_reason"])

    def test_unstable_maglev_falls_without_control(self):
        t = get_template("C24F")
        res, _ = simulate(t, [0, 0, 0])
        self.assertEqual(res["status"], "aborted")


class MetricTests(unittest.TestCase):
    def test_zero_controller_not_settled(self):
        res, _ = simulate(CASES["T01"], [0, 0, 0])
        self.assertIsNone(res["metrics"]["settling_time_s"])

    def test_multi_step_segments(self):
        c = copy.deepcopy(CASES["M01"])
        c["setpoint_profile"] = [{"t": 1.0, "value": 1.0}, {"t": 3.0, "value": -0.5}]
        res, _ = simulate(c, [2, 5, 0])
        segs = [s for s in res["metrics"]["segments"] if s["type"] == "setpoint"]
        self.assertEqual(len(segs), 2)
        self.assertEqual(segs[1]["to"], -0.5)

    def test_disturbance_window(self):
        res, _ = simulate(CASES["M02"], [2, 5, 0])
        self.assertIn("disturbance_recovery_time_s", res["metrics"])


class OptimizerTests(unittest.TestCase):
    def test_budget_and_history(self):
        r = tune({"case": CASES["M01"], "budget": 25, "initial": [0.2, 0, 0], "validate": False})
        self.assertLessEqual(r["evaluations"], 25)
        self.assertEqual(len(r["history"]), r["evaluations"])
        self.assertEqual(r["stop_reason"], "budget_exhausted")

    def test_locks_and_mode_respected(self):
        r = tune({"case": CASES["T01"], "budget": 20, "initial": [1, 0.1, 0.7], "locks": {"kd": 0.7}, "mode": "PID", "validate": False})
        self.assertTrue(all(h["gains"][2] == 0.7 for h in r["history"]))
        r = tune({"case": CASES["T01"], "budget": 15, "initial": [1, 0.1, 0], "mode": "PI", "validate": False})
        self.assertTrue(all(h["gains"][2] == 0 for h in r["history"]))

    def test_best_never_worse(self):
        seen = []
        tune({"case": CASES["P01"], "budget": 30, "initial": [0.2, 0, 0], "validate": False},
             progress=lambda e: seen.append(e["best"]["score"]) if e["type"] == "evaluation" and e["best"] else None)
        self.assertTrue(all(b <= a + 1e-15 for a, b in zip(seen, seen[1:])))

    def test_cancel_stops(self):
        count = {"n": 0}

        def prog(e):
            if e["type"] == "evaluation":
                count["n"] += 1
        r = tune({"case": CASES["T01"], "budget": 200, "initial": [0.2, 0, 0], "validate": False}, prog, cancel=lambda: count["n"] >= 5)
        self.assertEqual(r["conclusion"], "CANCELLED")
        self.assertLessEqual(r["evaluations"], 6)

    def test_model_infeasible(self):
        r = tune({"case": CASES["V01"], "budget": 15, "validate": False})
        self.assertEqual(r["conclusion"], "MODEL_INFEASIBLE")

    def test_no_feasible_reported_honestly(self):
        r = tune({"case": CASES["T01"], "budget": 12, "constraints": {"max_settling_s": 0.001}, "validate": False})
        self.assertEqual(r["conclusion"], "NO_FEASIBLE_FOUND")
        self.assertIsNone(r["best"])

    def test_weak_initial_improvement_gate(self):
        imps = []
        for cid in ("T01", "M01", "P01"):
            r = tune({"case": CASES[cid], "budget": 40, "initial": [0.2, 0, 0], "validate": False})
            w, _ = bench.simulate(CASES[cid], [0.2, 0, 0], 0)
            b, _ = bench.simulate(CASES[cid], r["best"]["gains"], 0)
            imps.append(1 - b["metrics"]["normalized_mean_abs_error"] / w["metrics"]["normalized_mean_abs_error"])
        self.assertGreaterEqual(sorted(imps)[1], 0.30)

    def test_cascade_inner_then_outer(self):
        r = tune_cascade({"case": get_template("MOT02"), "budget": 24, "validate": False})
        self.assertIsNotNone(r["inner_gains"])
        self.assertEqual(r["inner"]["loop"], "inner")

    def test_competition_task_reachable(self):
        r = tune({"case": get_template("C17B"), "budget": 40, "objective": "task", "validate": False})
        self.assertIsNotNone(r["best"])
        self.assertEqual(r["best"]["task"]["passed"], r["best"]["task"]["total"])


class IdentifyTests(unittest.TestCase):
    def test_fopdt_fit_recovers_parameters(self):
        dt, K, tau, theta = 0.05, 2.0, 3.0, 0.5
        t, u, y, x = [], [], [], 0.0
        for i in range(800):
            ti = i * dt
            ui = 0.0 if ti < 1.0 else 1.0
            t.append(ti); u.append(ui); y.append(x)
            ud = 0.0 if ti - theta < 1.0 else 1.0
            x += dt * (K * ud - x) / tau
        f = fit_model(t, u, y, "fopdt", 0.3)
        p = f["params"]
        self.assertAlmostEqual(p["K"], K, delta=0.1 * K)
        self.assertAlmostEqual(p["tau"], tau, delta=0.15 * tau)
        self.assertAlmostEqual(p["theta"], theta, delta=0.15)
        self.assertGreater(f["fit_validation_percent"], 90)

    def test_relay_matches_model_ultimate(self):
        r = relay_test(CASES["T02"])
        m = ultimate_from_model(CASES["T02"])
        self.assertIsNotNone(r["analysis"])
        self.assertAlmostEqual(r["analysis"]["Pu"], m["Pu"], delta=0.15 * m["Pu"])
        self.assertAlmostEqual(r["analysis"]["Ku"], m["Ku"], delta=0.25 * m["Ku"])


class CsvTests(unittest.TestCase):
    def test_rejects_bad_rows_without_permission(self):
        txt = "time,sp,y,u\n0,0,0,0\n0.1,1,abc,1\n" + "\n".join(f"{0.1*i},1,{i/50},1" for i in range(2, 40))
        r = analyze_csv(txt, {"time": "time", "setpoint": "sp", "measurement": "y", "output": "u"})
        self.assertTrue(r["errors"])
        r = analyze_csv(txt, {"time": "time", "setpoint": "sp", "measurement": "y", "output": "u"}, drop_invalid=True)
        self.assertFalse(r["errors"])

    def test_time_reversal_reported(self):
        rows = [f"{i*0.1},1,{i},1" for i in range(30)]
        rows[10], rows[11] = rows[11], rows[10]
        r = analyze_csv("t,sp,y,u\n" + "\n".join(rows), {"time": "t", "setpoint": "sp", "measurement": "y", "output": "u"})
        self.assertTrue(any("倒序" in e for e in r["errors"]))

    def test_identification_and_suggestion_from_sim(self):
        trial = service.run_trial(CASES["T02"], [1.5, 0.1, 0], save=False)
        d = trial["trace"]["data"]
        lines = ["time,setpoint,measurement,output"] + [f"{a},{b},{c},{e}" for a, b, c, e in zip(d["timestamp_s"], d["setpoint"], d["measurement_y"], d["output_u"])]
        r = analyze_csv("\n".join(lines))
        self.assertFalse(r["errors"])
        self.assertIn("metrics", r)
        self.assertIn("identification", r)


class CodegenTests(unittest.TestCase):
    def test_python_code_matches_controller(self):
        cfg = {"dt": 0.01, "output_limits": [-2, 2], "direction": -1, "derivative_filter_tau": 0.03, "bias": 0.1, "rate_limit": 50}
        code = generate("python", [1.3, 0.7, 0.05], cfg)
        ns = {}
        exec(code, ns)
        a = ns["PID"]()
        b = PIDController(ControllerConfig(kp=1.3, ki=0.7, kd=0.05, dt=0.01, output_limits=(-2, 2), direction=-1,
                                           derivative_filter_tau=0.03, bias=0.1, rate_limit=50))
        import random
        rng = random.Random(1)
        for k in range(500):
            sp, y = (1.0 if k > 10 else 0.0), rng.uniform(-1, 1)
            self.assertAlmostEqual(a.update(sp, y), b.update(sp, y)[0], places=12)

    def test_c_and_arduino_generate(self):
        for kind in ("c", "arduino", "matlab", "forms"):
            self.assertTrue(len(generate(kind, [1, 0.5, 0.1], {"dt": 0.001, "output_limits": [0, 100]})) > 50)


class DeviceTests(unittest.TestCase):
    def test_virtual_device_experiment(self):
        from pidtune.device import DeviceSession, VirtualTransport
        case = copy.deepcopy(CASES["M01"])
        case["duration_s"] = 2.0
        s = DeviceSession(VirtualTransport(case, time_scale=40))
        info = s.connect()
        self.assertIn("SIMULATED", info)
        res, trace = s.run_step_experiment(case, [2, 5, 0])
        s.close()
        self.assertEqual(res["status"], "completed", res["stop_reason"])
        self.assertEqual(res["source"], "virtual_device")
        self.assertGreater(len(trace), 100)
        self.assertTrue(res["metrics"]["valid"])

    def test_stale_frames_rejected_after_idle(self):
        from pidtune.device import DeviceSession, VirtualTransport
        case = copy.deepcopy(CASES["M01"])
        case["duration_s"] = 3.0
        s = DeviceSession(VirtualTransport(case, time_scale=50))
        s.connect()
        time.sleep(0.5)  # 设备空闲时持续上报，积压大量旧帧
        res, trace = s.run_step_experiment(case, [2, 5, 0])
        s.close()
        self.assertEqual(res["status"], "completed")
        self.assertGreater(res["frames_rejected"], 0)
        self.assertGreater(res["metrics"]["normalized_mean_abs_error"], 0.01)
        self.assertIsNotNone(res["metrics"]["settling_time_s"])
        self.assertGreater(res["metrics"]["settling_time_s"], 0.05)

    def test_disconnect_aborts(self):
        from pidtune.device import DeviceSession, VirtualTransport
        case = copy.deepcopy(CASES["M01"])
        s = DeviceSession(VirtualTransport(case, time_scale=40, fail_after_s=0.5), data_timeout_s=0.3)
        s.connect()
        res, _ = s.run_step_experiment(case, [2, 5, 0])
        self.assertEqual(res["status"], "aborted")
        s.close()

    def test_device_rejects_negative_gain(self):
        from pidtune.device import DeviceError, DeviceSession, VirtualTransport
        s = DeviceSession(VirtualTransport(CASES["M01"], time_scale=40))
        s.connect()
        with self.assertRaises(DeviceError):
            s.set_pid(-1, 0, 0)
        s.close()


class ServiceAndAiTests(unittest.TestCase):
    def test_trial_saved_and_readable(self):
        t = service.run_trial(get_template("HT01"), [3, 0.02, 0], project_id="t")
        rec = service.read_experiment(t["id"])
        self.assertEqual(rec["gains"], [3, 0.02, 0])
        self.assertTrue(rec["trace"]["data"]["plant_y_true"])
        self.assertTrue(rec["config_id"])

    def test_rejects_negative_gain(self):
        with self.assertRaises(ValueError):
            service.run_trial(CASES["T01"], [-1, 0, 0], save=False)

    def test_candidate_validation(self):
        self.assertFalse(validate_candidate({"kp": -1}, "PID", {})["ok"])
        self.assertFalse(validate_candidate({"kp": 1, "kd": 0.5}, "PI", {})["ok"])
        self.assertFalse(validate_candidate({"kp": 1, "kd": 0.2}, "PID", {"kd": 0.1})["ok"])
        self.assertFalse(validate_candidate({"kp": 10}, "P", {}, reference=[1, 0, 0], max_step_ratio=3)["ok"])
        self.assertTrue(validate_candidate({"kp": 2, "ki": 1}, "PI", {})["ok"])

    def test_job_runs_and_cancels(self):
        snap = service.JOBS.start_autotune({"case": CASES["T01"], "budget": 500, "initial": [0.2, 0, 0]})
        time.sleep(0.3)
        service.JOBS.cancel(snap["id"])
        s = service.JOBS.wait(snap["id"], 30)
        self.assertEqual(s["state"], "CANCELLED")
        self.assertLess(s["evals"], 500)

    def test_mcp_protocol(self):
        import mcp_server
        r = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
        self.assertEqual(r["result"]["serverInfo"]["name"], "pidtune")
        r = mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        self.assertTrue(any(t["name"] == "run_trial" for t in r["result"]["tools"]))
        r = mcp_server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "run_trial", "arguments": {"template_id": "T01", "gains": [3, 0.4, 0]}}})
        self.assertFalse(r["result"]["isError"])
        data = json.loads(r["result"]["content"][0]["text"])
        self.assertEqual(data["status"], "completed")
        r = mcp_server.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "propose_candidate", "arguments": {"template_id": "T01", "kp": -2}}})
        self.assertFalse(json.loads(r["result"]["content"][0]["text"])["accepted"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
