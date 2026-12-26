"""江协 PID 套件课程对照测试：把课程 02~11 的 C 代码逐行翻译成 Python，与本软件控制器逐步比较输出。

课程代码使用“预乘采样周期”的离散增益：Kp 相同，Ki_课 = Ki × T，Kd_课 = Kd / T（T = 0.04 s）。
唯一的已知差别：课程里 Error1/Actual1 全局变量初值为 0，第一拍会多一个 Kd·e0 的微分冲击；
本软件首拍不计微分。测试中让课程版本以第一拍的误差/实际值作为“上一拍”初值，其余逐步一致。
"""
import math
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("PIDTUNE_DATA", tempfile.mkdtemp(prefix="pidtune_kit_"))
sys.path.insert(0, str(ROOT))

from pidtune.codegen import kit_gains  # noqa: E402
from pidtune.controller import ControllerConfig, PIDController  # noqa: E402
from pidtune.library import KIT_TEMPLATES  # noqa: E402
from pidtune.sim import simulate, validate_case  # noqa: E402

T = 0.04


def clamp100(v):
    return 100.0 if v > 100 else (-100.0 if v < -100 else v)


class Lesson:
    """课程位置式 PID（02/04/06/07/08/09/10/11）的逐行翻译。"""

    def __init__(self, Kp, Ki, Kd, variant=None, first=None):
        self.Kp, self.Ki, self.Kd = Kp, Ki, Kd
        self.v = variant or {}
        self.Error0 = self.Error1 = self.ErrorInt = self.DifOut = 0.0
        self.Actual1 = None
        self.first = first

    def step(self, Target, Actual):
        v = self.v
        if self.Actual1 is None:      # 让“上一拍”等于第一拍（见模块说明）
            self.Actual1 = Actual
            self.Error0 = Target - Actual
        Actual1 = self.Actual1
        self.Actual1 = Actual
        self.Error1 = self.Error0
        self.Error0 = Target - Actual
        if v.get("deadband") is not None and abs(self.Error0) < v["deadband"]:      # 课程 11
            return 0.0
        if v.get("separation") is not None:                                         # 课程 07
            if abs(self.Error0) < v["separation"]:
                self.ErrorInt += self.Error0
            else:
                self.ErrorInt = 0.0
        elif v.get("variable_k") is not None:                                        # 课程 08
            C = 1 / (v["variable_k"] * abs(self.Error0) + 1)
            self.ErrorInt += C * self.Error0
        else:
            if self.Ki != 0:
                self.ErrorInt += self.Error0
            else:
                self.ErrorInt = 0.0
        if v.get("int_limit") is not None:                                           # 课程 06
            L = v["int_limit"]
            self.ErrorInt = max(-L, min(L, self.ErrorInt))
        if v.get("dif_first"):                                                       # 课程 09
            self.DifOut = -self.Kd * (Actual - Actual1)
        elif v.get("a") is not None:                                                 # 课程 10
            a = v["a"]
            self.DifOut = (1 - a) * self.Kd * (self.Error0 - self.Error1) + a * self.DifOut
        else:
            self.DifOut = self.Kd * (self.Error0 - self.Error1)
        Out = self.Kp * self.Error0 + self.Ki * self.ErrorInt + self.DifOut
        if v.get("offset"):                                                          # 课程 11
            if Out > 0:
                Out += v["offset"]
            elif Out < 0:
                Out -= v["offset"]
        return clamp100(Out)


class LessonIncremental:
    """课程 03/05 增量式。"""

    def __init__(self, Kp, Ki, Kd):
        self.Kp, self.Ki, self.Kd = Kp, Ki, Kd
        self.Error0 = self.Error1 = self.Error2 = self.Out = 0.0

    def step(self, Target, Actual):
        self.Error2 = self.Error1
        self.Error1 = self.Error0
        self.Error0 = Target - Actual
        self.Out += self.Kp * (self.Error0 - self.Error1) + self.Ki * self.Error0 + self.Kd * (self.Error0 - 2 * self.Error1 + self.Error2)
        self.Out = clamp100(self.Out)
        return self.Out


def ours(kp, ki, kd, **extra):
    cfg = dict(kp=kp, ki=ki, kd=kd, dt=T, output_limits=(-100, 100), anti_windup="none", derivative_on="error",
               derivative_filter_tau=0.0, mode="PID")
    cfg.update(extra)
    return PIDController(ControllerConfig(**cfg))


def sequence(n=600, seed=1, amp=400):
    rng = random.Random(seed)
    out, target, actual = [], 0.0, 0.0
    for k in range(n):
        if k % 120 == 0:
            target = rng.uniform(-amp, amp)
        actual += 0.15 * (target - actual) + rng.uniform(-8, 8)   # 只用来产生有起伏的输入序列
        out.append((target, round(actual)))
    return out


class LessonEquivalence(unittest.TestCase):
    KP, KI, KD = 0.4, 2.5, 0.016   # 本软件增益；对应课程 Kp 0.4、Ki 0.1、Kd 0.4

    def compare(self, lesson, ctl, seq=None):
        for k, (tg, ac) in enumerate(seq or sequence()):
            a = lesson.step(tg, ac)
            b = ctl.update(tg, ac)[0]
            self.assertAlmostEqual(a, b, places=9, msg=f"step {k}: lesson={a} ours={b}")

    def kit(self):
        return kit_gains(self.KP, self.KI, self.KD, T)

    def test_02_04_positional(self):
        self.compare(Lesson(*self.kit()), ours(self.KP, self.KI, self.KD))

    def test_03_05_incremental(self):
        self.compare(LessonIncremental(*self.kit()), ours(self.KP, self.KI, self.KD, form="incremental"))

    def test_06_integral_limit(self):
        self.compare(Lesson(*self.kit(), {"int_limit": 500}), ours(self.KP, self.KI, self.KD, integral_state_limit=500 * T))

    def test_07_integral_separation(self):
        self.compare(Lesson(*self.kit(), {"separation": 50}), ours(self.KP, self.KI, self.KD, integral_separation=50))

    def test_08_variable_integral(self):
        self.compare(Lesson(*self.kit(), {"variable_k": 0.2}), ours(self.KP, self.KI, self.KD, variable_integral_k=0.2))

    def test_09_derivative_on_measurement(self):
        self.compare(Lesson(*self.kit(), {"dif_first": True}), ours(self.KP, self.KI, self.KD, derivative_on="measurement"))

    def test_10_filtered_derivative(self):
        a = 0.9
        self.compare(Lesson(*self.kit(), {"a": a}), ours(self.KP, self.KI, self.KD, derivative_filter_tau=a * T / (1 - a)))

    def test_11_deadband_and_offset(self):
        self.compare(Lesson(*self.kit(), {"deadband": 5, "offset": 6}),
                     ours(self.KP, self.KI, self.KD, error_deadband=5, deadband_zero_output=True, output_offset=6))


class KitTemplates(unittest.TestCase):
    def test_all_kit_templates_run(self):
        for t in KIT_TEMPLATES:
            with self.subTest(t=t["id"]):
                self.assertEqual(validate_case(t), [])
                res, _ = simulate(t)
                self.assertEqual(res["status"], "completed")
                self.assertTrue(t.get("kit"))

    def test_incremental_pd_loses_position_when_saturated(self):
        t = next(x for x in KIT_TEMPLATES if x["id"] == "JX05")
        import copy
        c = copy.deepcopy(t)
        c["controller"]["mode"] = "PD"
        r, _ = simulate(c, [0.4, 0.0, 0.016])
        self.assertGreater(abs(r["metrics"]["tail_mean_error"]), 20)   # 增量式 PD 饱和后停不到目标（课程现象）


if __name__ == "__main__":
    unittest.main(verbosity=2)
