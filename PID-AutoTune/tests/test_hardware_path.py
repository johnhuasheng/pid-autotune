"""实物链路测试：PTP-1 读回校验、参考固件兼容、只读监视、安全门槛，以及“主机版 C 固件”端到端（运行真实固件 C 代码）。

主机版固件需先编译：python tools/firmware_build.py --skip-esp32（需要 Visual Studio C++）；未编译时相关用例跳过。
"""
import copy
import os
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("PIDTUNE_DATA", tempfile.mkdtemp(prefix="pidtune_hw_"))
sys.path.insert(0, str(ROOT))

from pidtune import service  # noqa: E402
from pidtune.controller import ControllerConfig, PIDController  # noqa: E402
from pidtune.device import (precheck_device_bounds, DeviceError, DeviceSession, LegacySession, ProcessTransport, VirtualTransport,  # noqa: E402
                            device_tuner_class, monitor, parse_legacy, parse_ptp1)
from pidtune.library import get_template  # noqa: E402
from pidtune.sim import simulate  # noqa: E402

EXE = ROOT / "firmware" / "host_test" / "build" / "ptp1_host.exe"
MOTOR_SPEED = ROOT / "firmware" / "host_test" / "build" / "stm32_motor_speed_host.exe"
MOTOR_POS = ROOT / "firmware" / "host_test" / "build" / "stm32_motor_pos_host.exe"
SAFE = {"y_min": -10, "y_max": 150}


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.case = copy.deepcopy(get_template("M01"))
        self.case["duration_s"] = 3.0

    def test_parsers(self):
        self.assertEqual(parse_ptp1("D 5 120 1 0.5 2")["frame"], 5)
        self.assertIsNone(parse_ptp1("ACK 1 PID 3"))
        f = parse_legacy("1000,100.00,20.5,300.0,79.5,1.000,0.100,0.050")
        self.assertEqual((f["device_ms"], f["kp"], f["kd"]), (1000, 1.0, 0.05))
        self.assertIsNone(parse_legacy("# LLM PID Tuner Firmware v1.0 Ready"))

    def test_readback_catches_bad_firmware(self):
        s = DeviceSession(VirtualTransport(self.case, time_scale=50, corrupt_pid=True))
        s.connect()
        res, _ = s.run_step_experiment(self.case, [2, 5, 0])
        s.close()
        self.assertEqual(res["status"], "aborted")
        self.assertIn("读回校验失败", res["stop_reason"])

    def test_waits_for_rest_before_run(self):
        # 实物发现：上一次实验 STOP 后电机还在滑行，下一次 RUN 会猛刹/反转；现在 RUN 前先等测量值静止
        case = copy.deepcopy(get_template("JX02"))
        case.update({"duration_s": 1.5, "step_time": 0.3})
        s = DeviceSession(VirtualTransport(case, time_scale=20))
        s.connect()
        s.run_step_experiment(case, [0.44, 7.15, 0], {"y_min": -150, "y_max": 150})
        res, trace = s.run_step_experiment(case, [0.44, 7.15, 0], {"y_min": -150, "y_max": 150})
        res_off, _ = s.run_step_experiment(dict(case, rest_timeout_s=0), [0.44, 7.15, 0], {"y_min": -150, "y_max": 150})
        s.close()
        self.assertEqual(res["status"], "completed")
        self.assertTrue(res["pre_run_rest"]["rested"])
        self.assertLessEqual(abs(trace[0]["measurement_y"]), res["pre_run_rest"]["band"] + 1)
        self.assertNotIn("pre_run_rest", res_off)

    def test_device_bounds_precheck(self):
        # 实物经验：江协电机 40ms 采样下 Kp≈1.5 以上会正反满幅振荡；自动生成的范围（初值×4=1.78）须先收窄
        case = copy.deepcopy(get_template("JXFW"))
        init = [0.4439, 7.154, 0.0]
        b, note = precheck_device_bounds(case, {"kp": [init[0] / 4, init[0] * 4], "ki": [init[1] / 4, init[1] * 4]}, init,
                                         {"y_min": -150, "y_max": 150})
        self.assertLess(b["kp"][1], 1.5)
        self.assertGreaterEqual(b["kp"][1], init[0] * 1.2)
        self.assertIn("收窄", note)
        m = copy.deepcopy(get_template("M01"))
        g = m["baseline_gains"]
        b0 = {n: [v / 4, v * 4] for n, v in zip(("kp", "ki", "kd"), g) if v > 0}
        self.assertEqual(precheck_device_bounds(m, b0, g, {})[0], b0)  # 稳定的范围不动

    def test_readback_verified_normally(self):
        s = DeviceSession(VirtualTransport(self.case, time_scale=50))
        s.connect()
        w = s.set_pid(1.25, 3.5, 0.001)
        s.close()
        self.assertTrue(w["readback_verified"])

    def test_legacy_firmware_experiment(self):
        s = LegacySession(VirtualTransport(self.case, time_scale=50, personality="legacy"))
        s.connect()
        res, trace = s.run_step_experiment(self.case, [2, 5, 0])
        s.close()
        self.assertEqual(res["status"], "completed", res["stop_reason"])
        self.assertTrue(res["write_confirmation"]["readback_verified"])
        ref, _ = simulate(self.case, [2, 5, 0])
        self.assertAlmostEqual(res["metrics"]["settling_time_s"], ref["metrics"]["settling_time_s"], delta=0.05)

    def test_legacy_refuses_unverifiable_gain(self):
        s = LegacySession(VirtualTransport(self.case, time_scale=50, personality="legacy"))
        s.connect()
        with self.assertRaises(DeviceError):
            s.set_pid(2, 0.0004, 0)
        s.close()

    def test_monitor_is_read_only(self):
        tr = VirtualTransport(self.case, time_scale=50, personality="legacy")
        sent = []
        orig = tr.write_line
        tr.write_line = lambda t: (sent.append(t), orig(t))
        r = monitor(tr, 0.5)
        self.assertEqual(sent, [])
        self.assertEqual(r["format"], "llm-pid-tuner")
        self.assertGreater(r["rows"], 10)

    def test_safety_gates(self):
        D = service.DeviceManager()
        with self.assertRaises(ValueError):
            D.connect("serial", port="COM250")
        with self.assertRaises(ValueError):
            D.connect("serial", port="COM250", confirm_real_device=True, protocol="llm-pid-tuner")
        self.assertIsNotNone(service._safety_ok({"y_min": -1e9, "y_max": 1e9}, self.case))
        self.assertIsNotNone(service._safety_ok({"y_min": 0.5, "y_max": 2}, self.case))  # 初值 0 不在范围内
        self.assertIsNone(service._safety_ok({"y_min": -0.5, "y_max": 2}, self.case))

    def test_self_test_virtual(self):
        D = service.DeviceManager()
        D.connect("virtual", case=self.case)
        r = D.self_test(0.3)
        D.disconnect()
        self.assertEqual(r["passed"], r["total"], r["checks"])


@unittest.skipUnless(EXE.exists(), "主机版 C 固件未编译（python tools/firmware_build.py --skip-esp32）")
class RealFirmwareCodeTests(unittest.TestCase):
    """这些用例运行的是 firmware/common 下将来烧进单片机的同一份 C 代码。"""

    def test_float_format_roundtrip(self):
        rng = random.Random(3)
        vals = [0.0, 1.0, -1.5, 255.0, 0.1, 1e-9, 3.4e38, -98765.4321, 2.675]
        vals += [rng.uniform(-1e6, 1e6) for _ in range(200)] + [10 ** rng.uniform(-8, 8) for _ in range(200)]
        out = subprocess.run([str(EXE), "fmt"], input="\n".join(repr(v) for v in vals) + "\n", capture_output=True, text=True, timeout=30).stdout
        for line in out.strip().splitlines():
            f32, txt = line.split()
            a, b = float(f32), float(txt)
            self.assertLessEqual(abs(a - b), 6e-7 * abs(a) + 1e-30, line)

    def test_c_controller_matches_python(self):
        args = ["1.3", "0.7", "0.05", "0.01", "-2", "2", "-1", "0.03", "0.1", "50", "1"]
        rng = random.Random(5)
        seq = [((1.0 if k > 10 else 0.0), rng.uniform(-1, 1)) for k in range(800)]
        out = subprocess.run([str(EXE), "pid", *args, "x"], input="\n".join(f"{a} {b}" for a, b in seq) + "\n",
                             capture_output=True, text=True, timeout=30).stdout.split()
        py = PIDController(ControllerConfig(kp=1.3, ki=0.7, kd=0.05, dt=0.01, output_limits=(-2, 2), direction=-1,
                                            derivative_filter_tau=0.03, bias=0.1, rate_limit=50))
        self.assertEqual(len(out), len(seq))
        for (sp, y), u_c in zip(seq, out):
            self.assertAlmostEqual(float(u_c), py.update(sp, y)[0], delta=2e-4)  # float32 vs float64

    def test_end_to_end_matches_simulation(self):
        case = get_template("HWSIM")
        s = DeviceSession(ProcessTransport(str(EXE), 50))
        info = s.connect()
        self.assertIn("DT_MS=10", info)
        res, trace = s.run_step_experiment(case, [1.0, 0.5, 0.0], SAFE)
        s.close()
        self.assertEqual(res["status"], "completed", res["stop_reason"])
        self.assertTrue(res["write_confirmation"]["readback_verified"])
        sim, _ = simulate(case, [1.0, 0.5, 0.0])
        self.assertAlmostEqual(res["metrics"]["normalized_mean_abs_error"], sim["metrics"]["normalized_mean_abs_error"], delta=2e-4)

    def test_firmware_rejects_bad_parameters(self):
        s = DeviceSession(ProcessTransport(str(EXE), 50))
        s.connect()
        with self.assertRaises(DeviceError):
            s.set_pid(-1, 0, 0)
        with self.assertRaises(DeviceError):
            s._send("PID", "nan", 1.0, 1.0)
        s.close()

    def test_device_in_the_loop_tuning_improves(self):
        case = get_template("HWSIM")
        s = DeviceSession(ProcessTransport(str(EXE), 50))
        s.connect()
        r = device_tuner_class()({"case": case, "budget": 10, "initial": [1, 0.5, 0], "safety": SAFE}, s).run()
        s.close()
        self.assertIsNotNone(r["best"])
        self.assertLess(r["best"]["metrics"]["normalized_mean_abs_error"], r["baseline"]["metrics"]["normalized_mean_abs_error"])
        for h in r["history"]:
            for g, g0 in zip(h["gains"], [1, 0.5, 0]):
                if g0 > 0:
                    self.assertTrue(g0 / 4 - 1e-12 <= g <= g0 * 4 + 1e-12)


@unittest.skipUnless(MOTOR_SPEED.exists() and MOTOR_POS.exists(), "主机版 STM32 电机固件未编译")
class Stm32MotorFirmwareTests(unittest.TestCase):
    """运行 firmware/stm32/stm32_motor_ptp1.c（HAL 替身 + 电机/编码器模型），对照上位机模板 MOT03/MOT04 的仿真。"""

    def _session(self, exe, case):
        s = DeviceSession(ProcessTransport(str(exe), 50))
        s.connect()
        return s

    def test_speed_loop_matches_template(self):
        case = get_template("MOT03")
        s = self._session(MOTOR_SPEED, case)
        self.assertIn("OUT", s.capabilities)
        res, _ = s.run_step_experiment(case, [0.03, 0.6, 0.0], {"y_min": -600, "y_max": 600})
        s.close()
        sim, _ = simulate(case, [0.03, 0.6, 0.0])
        self.assertEqual(res["status"], "completed", res["stop_reason"])
        a, b = res["metrics"]["normalized_mean_abs_error"], sim["metrics"]["normalized_mean_abs_error"]
        self.assertLess(abs(a - b), 0.25 * b + 0.01)

    def test_position_loop_matches_template(self):
        case = get_template("MOT04")
        s = self._session(MOTOR_POS, case)
        res, _ = s.run_step_experiment(case, [0.05, 0.0, 0.002], {"y_min": -3600, "y_max": 3600})
        s.close()
        sim, _ = simulate(case, [0.05, 0.0, 0.002])
        self.assertEqual(res["status"], "completed", res["stop_reason"])
        self.assertAlmostEqual(res["metrics"]["normalized_mean_abs_error"], sim["metrics"]["normalized_mean_abs_error"], delta=0.01)

    def test_open_loop_identification_on_firmware(self):
        case = get_template("MOT03")
        s = self._session(MOTOR_SPEED, case)
        run = s.run_open_loop_step(0.0, 6.0, 0.5, 3.0, {"y_min": -600, "y_max": 600})
        s.close()
        self.assertEqual(run["status"], "completed")
        from pidtune.identify import fit_model
        f = fit_model([r["t"] for r in run["rows"]], [r["u"] for r in run["rows"]], [r["y"] for r in run["rows"]], "fopdt")
        k_theory = 0.344 / (0.344 * 0.344 + 2.5 * 2e-3) * 60 / (2 * 3.141592653589793) * (6.0 - 0.8) / 6.0  # rpm/V（含死区）
        self.assertAlmostEqual(f["params"]["K"], k_theory, delta=0.1 * k_theory)
        self.assertAlmostEqual(f["params"]["tau"], 2.37e-3 * 2.5 / (0.344 * 0.344 + 2.5 * 2e-3), delta=0.015)

    def test_out_refused_while_running(self):
        case = get_template("MOT03")
        s = self._session(MOTOR_SPEED, case)
        s._send("RUN")
        with self.assertRaises(DeviceError):
            s._send("OUT", 3.0)
        s.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
