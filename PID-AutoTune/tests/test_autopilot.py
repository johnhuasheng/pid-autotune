"""一键全自动整定：只给输出范围和安全范围，在不同类型的虚拟设备上自动完成辨识→配置→在环整定→复测→写入。"""
import copy
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pidtune import service  # noqa: E402
from pidtune.autopilot import AutopilotError, run_autopilot  # noqa: E402
from pidtune.device import DeviceSession, VirtualTransport  # noqa: E402
from pidtune.library import get_template  # noqa: E402


def _session(cid, ts):
    case = copy.deepcopy(get_template(cid))
    case.pop("disturbances", None)
    s = DeviceSession(VirtualTransport(case, time_scale=ts))
    s.connect()
    return case, s


class AutopilotTests(unittest.TestCase):
    def test_speed_loop_self_regulating(self):
        case, s = _session("JXFW", 20)
        try:
            r = run_autopilot(s, {"output_limits": case["output_limits"], "y_min": -150, "y_max": 150})
        finally:
            s.close()
        self.assertEqual(r["model"]["model"], "fopdt")
        self.assertAlmostEqual(r["case"]["dt"], 0.04)
        self.assertEqual(r["case"]["controller"]["mode"], "PI")
        self.assertTrue(r["write_confirmation"]["readback_verified"])
        mj = r["validation"]["mean_J"]
        self.assertLessEqual(mj[r["final_from"]], min(mj.values()) + 1e-12)
        self.assertGreater(r["model"]["fit_validation_percent"], 90)

    def test_position_loop_integrating(self):
        case, s = _session("JX04", 20)
        try:
            r = run_autopilot(s, {"output_limits": case["output_limits"], "y_min": -2000, "y_max": 2000})
        finally:
            s.close()
        self.assertEqual(r["model"]["model"], "ipdt")
        self.assertEqual(r["case"]["controller"]["mode"], "PID")  # 积分项补偿死区造成的停位偏差
        self.assertTrue(-2000 < r["case"]["target"] < 2000)

    def test_slow_plant_with_delay(self):
        case, s = _session("T02", 200)
        try:
            r = run_autopilot(s, {"output_limits": case["output_limits"], "y_min": -0.5, "y_max": 3.5})
        finally:
            s.close()
        p = r["model"]["params"]
        self.assertAlmostEqual(p["tau"], 10.0, delta=1.0)
        self.assertAlmostEqual(p["theta"], 2.0, delta=0.3)
        mj = r["validation"]["mean_J"]
        if len(mj) > 1:  # 模型给出的规则种子 + 在环整定应当优于保守初值
            self.assertLess(mj["整定最佳"], mj["规则初值"])

    def test_refuses_reverse_acting(self):
        case, s = _session("R01", 20)
        try:
            with self.assertRaisesRegex(AutopilotError, "反作用"):
                run_autopilot(s, {"output_limits": case["output_limits"], "y_min": -4, "y_max": 4})
        finally:
            s.close()

    def test_refuses_one_sided_integrator(self):
        case, s = _session("INT01", 200)
        try:
            with self.assertRaisesRegex(AutopilotError, "单向"):
                run_autopilot(s, {"output_limits": case["output_limits"], "y_min": 0.0, "y_max": 2.0})
        finally:
            s.close()

    def test_refuses_open_loop_unstable(self):
        case, s = _session("C17B", 50)  # 球杆：小球开环会一直滚，不能做开环阶跃
        try:
            with self.assertRaisesRegex(AutopilotError, "开环不稳定"):
                run_autopilot(s, {"output_limits": case["output_limits"], "y_min": -150, "y_max": 150})
        finally:
            s.close()

    def test_requires_finite_safety_range(self):
        case, s = _session("JXFW", 20)
        try:
            with self.assertRaises(AutopilotError):
                run_autopilot(s, {"output_limits": [-100, 100], "y_min": float("-inf"), "y_max": 150})
        finally:
            s.close()

    def test_job_api(self):
        case = copy.deepcopy(get_template("JXFW"))
        service.DEVICES.connect("virtual", case=case, time_scale=20)
        try:
            snap = service.JOBS.start_autopilot({"output_limits": [-100, 100], "y_min": -150, "y_max": 150, "project_id": "test"},
                                                service.DEVICES.session)
            job = service.JOBS.get(snap["id"])
            job.thread.join(120)
            s = job.snapshot()
        finally:
            service.DEVICES.disconnect()
        self.assertEqual(s["state"], "COMPLETED", s["error"])
        self.assertTrue(s["experiment_id"])
        self.assertTrue(any("辨识" == l["phase"] for l in s["log"]))
        self.assertGreater(s["evals"], 5)


if __name__ == "__main__":
    unittest.main()
