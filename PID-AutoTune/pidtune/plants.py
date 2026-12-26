"""被控对象模型库。

前 4 种（first_order / second_order / position / tank）与资料包独立评测器的方程、
死区写法和 RK4 积分逐项一致；其余为本软件新增的简化物理模型，全部为“仅仿真”，
参数是教学/演示用的合理量级，不代表任何真实设备。
"""
from __future__ import annotations

import ast
import cmath
import math
from typing import Callable, Dict, List, Optional, Sequence, Tuple

G = 9.81


def rk4_step(state: tuple, dt: float, derivative: Callable[[tuple], tuple]) -> tuple:
    """与评测器完全相同的 RK4 写法（保证逐点一致）。"""
    def plus(a, b, factor):
        return tuple(x + factor * y for x, y in zip(a, b))
    a = derivative(state)
    b = derivative(plus(state, a, dt / 2))
    c = derivative(plus(state, b, dt / 2))
    d = derivative(plus(state, c, dt))
    return tuple(x + dt * (v + 2 * w + 2 * z + q) / 6 for x, v, w, z, q in zip(state, a, b, c, d))


def deadband_input(u: float, deadband: float) -> float:
    return math.copysign(max(abs(u) - deadband, 0), u)


# ---------------------------------------------------------------- 传递函数解析
class Poly:
    """以升幂存储的多项式 c0 + c1 s + c2 s^2 ..."""

    def __init__(self, coeffs: Sequence[float]):
        c = [float(x) for x in coeffs] or [0.0]
        while len(c) > 1 and abs(c[-1]) < 1e-300:
            c.pop()
        self.c = c

    def __add__(self, o):
        n = max(len(self.c), len(o.c))
        return Poly([(self.c[i] if i < len(self.c) else 0) + (o.c[i] if i < len(o.c) else 0) for i in range(n)])

    def __neg__(self):
        return Poly([-x for x in self.c])

    def __sub__(self, o):
        return self + (-o)

    def __mul__(self, o):
        out = [0.0] * (len(self.c) + len(o.c) - 1)
        for i, a in enumerate(self.c):
            for j, b in enumerate(o.c):
                out[i + j] += a * b
        return Poly(out)

    @property
    def degree(self):
        return len(self.c) - 1

    def __call__(self, s):
        acc = 0
        for coef in reversed(self.c):
            acc = acc * s + coef
        return acc


class Rational:
    def __init__(self, num: Poly, den: Poly):
        self.num, self.den = num, den

    def __add__(self, o):
        return Rational(self.num * o.den + o.num * self.den, self.den * o.den)

    def __sub__(self, o):
        return Rational(self.num * o.den - o.num * self.den, self.den * o.den)

    def __mul__(self, o):
        return Rational(self.num * o.num, self.den * o.den)

    def __truediv__(self, o):
        if all(abs(x) < 1e-300 for x in o.num.c):
            raise ValueError("传递函数中出现除以 0")
        return Rational(self.num * o.den, self.den * o.num)

    def __neg__(self):
        return Rational(-self.num, self.den)


def parse_transfer_function(text: str) -> Tuple[List[float], List[float]]:
    """解析如 "2/((10s+1)(s+1))"、"(-0.5s+1)/(s^2+0.4s+1)" 的表达式，返回升幂 num, den。

    只允许数字、s、+ - * / ^ 和括号；不使用 eval。
    """
    import re
    expr = text.strip().replace(" ", "").replace("^", "**").replace("（", "(").replace("）", ")")
    if not expr or len(expr) > 400:
        raise ValueError("传递函数表达式为空或过长")
    if not re.fullmatch(r"[0-9sS.+\-*/()eE]+", expr):
        raise ValueError("传递函数只允许数字、s、+-*/^ 和括号")
    expr = expr.replace("S", "s")
    # 补全隐式乘法：2s、)(、)s、s(、2(
    expr = re.sub(r"(?<=[0-9.)s])(?=[s(])", "*", expr)
    expr = re.sub(r"(?<=\))(?=[0-9.])", "*", expr)
    tree = ast.parse(expr, mode="eval")

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return Rational(Poly([node.value]), Poly([1]))
        if isinstance(node, ast.Name) and node.id == "s":
            return Rational(Poly([0, 1]), Poly([1]))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            v = ev(node.operand)
            return -v if isinstance(node.op, ast.USub) else v
        if isinstance(node, ast.BinOp):
            if isinstance(node.op, ast.Pow):
                if not (isinstance(node.right, ast.Constant) and isinstance(node.right.value, int) and 0 <= node.right.value <= 8):
                    raise ValueError("幂次只能是 0~8 的整数")
                base = ev(node.left)
                out = Rational(Poly([1]), Poly([1]))
                for _ in range(node.right.value):
                    out = out * base
                return out
            a, b = ev(node.left), ev(node.right)
            if isinstance(node.op, ast.Add):
                return a + b
            if isinstance(node.op, ast.Sub):
                return a - b
            if isinstance(node.op, ast.Mult):
                return a * b
            if isinstance(node.op, ast.Div):
                return a / b
        raise ValueError("传递函数含不支持的写法")

    r = ev(tree)
    num, den = r.num.c, r.den.c
    lead = den[-1]
    if abs(lead) < 1e-300:
        raise ValueError("分母无效")
    return [x / lead for x in num], [x / lead for x in den]


# ---------------------------------------------------------------- 对象定义
def _p(key, label, default, unit="", minimum=None, maximum=None):
    return {"key": key, "label": label, "default": default, "unit": unit, "min": minimum, "max": maximum}


PLANT_KINDS: Dict[str, dict] = {
    "first_order": {
        "label": "一阶惯性（可含输入滞后/死区/偏置）",
        "family": "评测器同款",
        "equation": "τ·dy/dt = -(y - y_offset) + K·u_eff + d",
        "params": [_p("gain", "增益 K", 1.0), _p("tau", "时间常数 τ", 1.0, "s", 1e-6), _p("delay_s", "输入滞后 θ", 0.0, "s", 0),
                   _p("deadband", "执行器死区", 0.0, "", 0), _p("offset", "环境/零点偏置 y_offset", 0.0)],
        "outputs": ["y"],
    },
    "second_order": {
        "label": "二阶振荡对象",
        "family": "评测器同款",
        "equation": "y'' = ωn²(K·u_eff - y) - 2ζωn·y' + d",
        "params": [_p("gain", "增益 K", 1.0), _p("wn", "自然频率 ωn", 2.0, "rad/s", 1e-6), _p("zeta", "阻尼比 ζ", 0.3, "", 0),
                   _p("delay_s", "输入滞后", 0.0, "s", 0), _p("deadband", "执行器死区", 0.0, "", 0)],
        "outputs": ["y", "y_dot"],
    },
    "position": {
        "label": "位置型（惯性+阻尼，积分特性）",
        "family": "评测器同款",
        "equation": "m·y'' = K·u_eff - c·y' + d",
        "params": [_p("gain", "增益 K", 1.0), _p("mass", "惯量 m", 1.0, "", 1e-9), _p("damping", "阻尼 c", 1.0, "", 0),
                   _p("delay_s", "输入滞后", 0.0, "s", 0), _p("deadband", "执行器死区/静摩擦", 0.0, "", 0)],
        "outputs": ["y", "y_dot"],
    },
    "tank": {
        "label": "水箱液位（平方根出流）",
        "family": "评测器同款",
        "equation": "A·dh/dt = K·max(u_eff,0) - a·√h + d",
        "params": [_p("gain", "进水增益 K", 1.0), _p("area", "截面积 A", 1.0, "", 1e-9), _p("outlet", "出流系数 a", 0.3, "", 0),
                   _p("delay_s", "输入滞后", 0.0, "s", 0), _p("deadband", "阀门死区", 0.0, "", 0)],
        "outputs": ["y"],
    },
    "sopdt": {
        "label": "二阶惯性+滞后（过程工业/热工）",
        "family": "新增",
        "equation": "y = K·e^{-θs}/((τ1 s+1)(τ2 s+1))·u + y_offset",
        "params": [_p("gain", "增益 K", 1.0), _p("tau1", "τ1", 5.0, "s", 1e-6), _p("tau2", "τ2", 1.0, "s", 1e-6),
                   _p("delay_s", "滞后 θ", 0.5, "s", 0), _p("offset", "偏置", 0.0), _p("deadband", "死区", 0.0, "", 0)],
        "outputs": ["y"],
    },
    "integrator": {
        "label": "积分对象（液位/累计量，可含泄漏）",
        "family": "新增",
        "equation": "dy/dt = K·u_eff - leak·y + d",
        "params": [_p("gain", "增益 K", 1.0), _p("leak", "泄漏系数", 0.0, "1/s", 0), _p("delay_s", "滞后", 0.0, "s", 0),
                   _p("deadband", "死区", 0.0, "", 0)],
        "outputs": ["y"],
    },
    "transfer_function": {
        "label": "自定义传递函数（如 MATLAB 的 tf）",
        "family": "新增",
        "equation": "Y(s)/U(s) = num(s)/den(s)·e^{-θs}，严格真分式",
        "params": [_p("expr", "传递函数表达式", "1/(10s+1)"), _p("delay_s", "滞后 θ", 0.0, "s", 0), _p("deadband", "死区", 0.0, "", 0)],
        "outputs": ["y"],
    },
    "dc_motor": {
        "label": "直流电机（电枢电流+转速+转角）",
        "family": "新增",
        "equation": "L di/dt = V - R i - Ke ω；J dω/dt = Kt i - b ω - T_load",
        "params": [_p("R", "电枢电阻", 2.0, "Ω", 1e-6), _p("L", "电枢电感", 0.002, "H", 1e-9), _p("Ke", "反电动势常数", 0.05, "V·s/rad"),
                   _p("Kt", "转矩常数", 0.05, "N·m/A"), _p("J", "转动惯量", 2e-5, "kg·m²", 1e-12), _p("b", "粘滞摩擦", 1e-5, "N·m·s", 0),
                   _p("output", "被控量 speed/position/current", "speed"), _p("deadband", "驱动死区", 0.0, "V", 0), _p("delay_s", "滞后", 0.0, "s", 0),
                   _p("substeps", "积分细分（0=自动）", 0, "", 0)],
        "outputs": ["speed_rpm", "angle_deg", "current_A"],
    },
    "buck": {
        "label": "Buck 降压变换器（平均模型，电压环）",
        "family": "新增",
        "equation": "L diL/dt = d·Vin - vC - rL iL；C dvC/dt = iL - vC/R",
        "params": [_p("Vin", "输入电压", 12.0, "V"), _p("L", "电感", 1e-4, "H", 1e-12), _p("C", "电容", 2.2e-4, "F", 1e-12),
                   _p("R", "负载电阻", 5.0, "Ω", 1e-6), _p("rL", "电感内阻", 0.05, "Ω", 0), _p("output", "被控量 voltage/current", "voltage"),
                   _p("delay_s", "采样/PWM 延迟", 0.0, "s", 0)],
        "outputs": ["voltage_V", "current_A"],
    },
    "maglev": {
        "label": "磁悬浮钢球（吸引式，开环不稳定）",
        "family": "新增",
        "equation": "m x'' = m g - km (i/x)²；L di/dt = V - R i（x 为气隙）",
        "params": [_p("m", "质量", 0.02, "kg", 1e-6), _p("km", "电磁力系数", 7.848e-5, "N·m²/A²", 1e-12), _p("R", "线圈电阻", 10.0, "Ω", 1e-6),
                   _p("L", "线圈电感", 0.1, "H", 1e-9), _p("delay_s", "滞后", 0.0, "s", 0)],
        "outputs": ["gap_mm", "current_A"],
    },
    "ball_beam": {
        "label": "滚球横杆（舵机驱动横杆角度）",
        "family": "新增",
        "equation": "r'' = (5/7) g sinα - c r'；α' = (α_cmd - α)/Ts",
        "params": [_p("servo_tau", "舵机时间常数 Ts", 0.05, "s", 1e-6), _p("friction", "滚动阻尼 c", 0.1, "1/s", 0),
                   _p("deadband", "舵机死区", 0.0, "°", 0), _p("delay_s", "执行滞后", 0.0, "s", 0)],
        "outputs": ["ball_cm", "beam_deg"],
    },
    "fan_board": {
        "label": "风板/风力摆（风机推力驱动摆角）",
        "family": "新增",
        "equation": "J θ'' = Lf·f - m g Lc sinθ - b θ' + d；τf f' = kf·u - f",
        "params": [_p("m", "摆体质量", 0.05, "kg", 1e-6), _p("Lc", "质心距转轴", 0.10, "m", 1e-6), _p("Lf", "推力作用点距转轴", 0.15, "m", 1e-6),
                   _p("J", "转动惯量", 6.7e-4, "kg·m²", 1e-9), _p("b", "转轴阻尼", 2e-3, "N·m·s", 0), _p("kf", "推力系数", 0.01, "N/%", 0),
                   _p("fan_tau", "风机时间常数", 0.25, "s", 1e-6), _p("deadband", "风机启动死区", 0.0, "%", 0), _p("delay_s", "滞后", 0.0, "s", 0),
                   _p("bidirectional", "双向推力（对置风机=1）", 0)],
        "outputs": ["angle_deg", "thrust_N"],
    },
    "inverted_pendulum": {
        "label": "平衡车/倒立摆（开环不稳定，含车速）",
        "family": "新增",
        "equation": "l θ'' = g sinθ - a cosθ - b θ'；τ a' = u - a；v' = a",
        "params": [_p("l", "等效摆长", 0.2, "m", 1e-6), _p("b", "阻尼", 0.05, "1/s", 0), _p("motor_tau", "电机加速度响应", 0.03, "s", 1e-6),
                   _p("deadband", "电机死区", 0.0, "m/s²", 0), _p("delay_s", "滞后", 0.0, "s", 0)],
        "outputs": ["angle_deg", "speed_mps", "rate_dps"],
    },
    "line_follow": {
        "label": "循迹小车横向偏差（差速转向）",
        "family": "新增",
        "equation": "ey' = v sinψ；ψ' = ω + d；τ ω' = u - ω",
        "params": [_p("v", "车速", 0.5, "m/s", 1e-6), _p("turn_tau", "转向响应", 0.08, "s", 1e-6), _p("deadband", "转向死区", 0.0, "rad/s", 0),
                   _p("delay_s", "检测滞后", 0.0, "s", 0)],
        "outputs": ["offset_cm", "heading_deg"],
    },
    "quad_attitude": {
        "label": "多旋翼单轴姿态（角速度+角度）",
        "family": "新增",
        "equation": "J ω' = τm + d；Tm τm' = u - τm；φ' = ω",
        "params": [_p("J", "转动惯量", 0.01, "kg·m²", 1e-9), _p("motor_tau", "电机时间常数", 0.03, "s", 1e-6), _p("delay_s", "滞后", 0.0, "s", 0)],
        "outputs": ["angle_deg", "rate_dps"],
    },
    "air_levitation": {
        "label": "风管悬浮球/风机悬浮高度",
        "family": "新增",
        "equation": "m h'' = cd·(va - h')|va - h'| - m g；τ va' = Kv·u - va",
        "params": [_p("m", "球质量", 0.0027, "kg", 1e-6), _p("cd", "气动系数", 6.6e-4, "kg/m", 1e-9), _p("Kv", "风速增益", 0.06, "m/s/%", 0),
                   _p("fan_tau", "风机时间常数", 0.3, "s", 1e-6), _p("tube_m", "管长", 0.6, "m", 0.01), _p("delay_s", "滞后", 0.0, "s", 0)],
        "outputs": ["height_cm", "air_mps"],
    },
}


def param_defaults(kind: str) -> dict:
    return {p["key"]: p["default"] for p in PLANT_KINDS[kind]["params"]}


class Plant:
    """对象实例：deriv/输出/后处理。参数可被 plant_events 在运行中修改。"""

    def __init__(self, spec: dict):
        kind = spec.get("kind")
        if kind not in PLANT_KINDS:
            raise ValueError(f"不支持的对象类型 {kind}")
        self.kind = kind
        self.p = dict(param_defaults(kind))
        self.p.update(spec)
        self._prepare()

    # 预处理（如传递函数转状态空间）
    def _prepare(self):
        if self.kind == "transfer_function":
            num, den = parse_transfer_function(str(self.p["expr"]))
            if len(num) > len(den) - 1:
                if len(num) == len(den) and all(abs(x) < 1e-15 for x in num[len(den) - 1:]):
                    num = num[:len(den) - 1]
                else:
                    raise ValueError("仅支持严格真分式（分子阶数低于分母），请在分母补充执行器/滤波极点")
            n = len(den) - 1
            if n < 1 or n > 8:
                raise ValueError("分母阶数需在 1~8")
            self._a = den[:n]          # 升幂系数 a0..a_{n-1}（首一）
            self._b = num + [0.0] * (n - len(num))
            self._n = n

    @property
    def n_states(self):
        k = self.kind
        return {"first_order": 1, "tank": 1, "integrator": 1, "second_order": 2, "position": 2, "sopdt": 2,
                "dc_motor": 3, "buck": 2, "maglev": 3, "ball_beam": 3, "fan_board": 3, "inverted_pendulum": 4,
                "line_follow": 3, "quad_attitude": 3, "air_levitation": 3}.get(k, getattr(self, "_n", 1))

    def initial_state(self, y0: float, override: Optional[Sequence[float]] = None) -> tuple:
        if override:
            s = list(float(x) for x in override)
            s += [0.0] * (self.n_states - len(s))
            return tuple(s[:self.n_states])
        k, p = self.kind, self.p
        if k in ("first_order", "tank", "integrator"):
            return (y0,)
        if k in ("second_order", "position"):
            return (y0, 0)
        if k == "sopdt":
            off = p.get("offset", 0.0)
            return (y0 - off, y0 - off)
        if k == "transfer_function":
            # 置为与输出 y0 对应的稳态（若 K 有定义），否则仅设第一个状态
            s = [0.0] * self._n
            if abs(self._b[0]) > 1e-15:
                s[0] = y0 / self._b[0]
            return tuple(s)
        if k == "dc_motor":
            out = p.get("output", "speed")
            if out == "position":
                return (0.0, 0.0, math.radians(y0))
            if out == "speed":
                return (0.0, y0 * 2 * math.pi / 60, 0.0)
            return (y0, 0.0, 0.0)
        if k == "buck":
            if p.get("output", "voltage") == "current":
                return (y0, y0 * p["R"])
            return (y0 / p["R"], y0)
        if k == "maglev":
            x = y0 / 1000.0
            i_eq = x * math.sqrt(p["m"] * G / p["km"])
            return (x, 0.0, i_eq)
        if k == "ball_beam":
            return (y0, 0.0, 0.0)
        if k == "fan_board":
            th = math.radians(y0)
            f = p["m"] * G * p["Lc"] * math.sin(th) / p["Lf"]
            return (th, 0.0, f if p.get("bidirectional") else max(f, 0.0))
        if k == "inverted_pendulum":
            return (math.radians(y0), 0.0, 0.0, 0.0)
        if k == "line_follow":
            return (y0, 0.0, 0.0)
        if k == "quad_attitude":
            return (math.radians(y0), 0.0, 0.0)
        if k == "air_levitation":
            # 若 y0>0 视为已悬浮稳态
            va = math.sqrt(self.p["m"] * G / self.p["cd"]) if y0 > 0 else 0.0
            return (y0 / 100.0, 0.0, va)
        return (y0,)

    # 统一的 dx/dt
    def derivative(self, state: tuple, u: float, d: float) -> tuple:
        p, k = self.p, self.kind
        eu = deadband_input(u, p.get("deadband", 0) or 0)
        scale = p.get("input_scale")
        if scale is not None and scale != 1:
            eu = eu * scale  # 执行器增益偏差（鲁棒性验证用），默认不参与以保持与评测器一致
        gain = p.get("gain", 1)
        if k == "first_order":
            off = p.get("offset", 0.0) or 0.0
            if off == 0.0:
                return ((-state[0] + gain * eu + d) / p["tau"],)
            return ((-(state[0] - off) + gain * eu + d) / p["tau"],)
        if k == "second_order":
            wn, zeta = p["wn"], p["zeta"]
            return (state[1], wn ** 2 * (gain * eu - state[0]) - 2 * zeta * wn * state[1] + d)
        if k == "position":
            return (state[1], (gain * eu - p["damping"] * state[1] + d) / p["mass"])
        if k == "tank":
            return ((gain * max(eu, 0) - p["outlet"] * math.sqrt(max(state[0], 0)) + d) / p["area"],)
        if k == "sopdt":
            x1, x2 = state
            return ((gain * eu + d - x1) / p["tau1"], (x1 - x2) / p["tau2"])
        if k == "integrator":
            return (gain * eu - p.get("leak", 0) * state[0] + d,)
        if k == "transfer_function":
            n = self._n
            x = state
            dx = list(x[1:]) + [0.0]
            dx[n - 1] = -sum(self._a[i] * x[i] for i in range(n)) + eu + d
            return tuple(dx)
        if k == "dc_motor":
            i, w, th = state
            di = (eu - p["R"] * i - p["Ke"] * w) / p["L"]
            dw = (p["Kt"] * i - p["b"] * w - d) / p["J"]
            return (di, dw, w)
        if k == "buck":
            il, vc = state
            duty = min(max(eu, 0.0), 1.0)
            dil = (duty * p["Vin"] - vc - p["rL"] * il) / p["L"]
            dvc = (il - vc / p["R"] - d) / p["C"]
            return (dil, dvc)
        if k == "maglev":
            x, v, i = state
            xs = max(x, 1e-4)
            acc = G - p["km"] * (i / xs) ** 2 / p["m"] + d
            return (v, acc, (eu - p["R"] * i) / p["L"])
        if k == "ball_beam":
            r, rd, a = state
            acc = 100.0 * (5.0 / 7.0) * G * math.sin(a) - p["friction"] * rd + d
            return (rd, acc, (math.radians(eu) - a) / p["servo_tau"])
        if k == "fan_board":
            th, w, f = state
            dw = (p["Lf"] * f - p["m"] * G * p["Lc"] * math.sin(th) - p["b"] * w + d) / p["J"]
            df = (p["kf"] * (eu if p.get("bidirectional") else max(eu, 0.0)) - f) / p["fan_tau"]
            return (w, dw, df)
        if k == "inverted_pendulum":
            th, w, a, v = state
            dw = (G * math.sin(th) - a * math.cos(th)) / p["l"] - p["b"] * w + d
            return (w, dw, (eu - a) / p["motor_tau"], a)
        if k == "line_follow":
            ey, psi, om = state
            return (100.0 * p["v"] * math.sin(psi), om + d, (eu - om) / p["turn_tau"])
        if k == "quad_attitude":
            phi, om, tq = state
            return (om, (tq + d) / p["J"], (eu - tq) / p["motor_tau"])
        if k == "air_levitation":
            h, hv, va = state
            rel = va - hv
            acc = p["cd"] * rel * abs(rel) / p["m"] - G + d
            if h <= 0 and acc < 0:
                acc, hv = 0.0, max(hv, 0.0)
            return (hv, acc, (p["Kv"] * max(eu, 0.0) - va) / p["fan_tau"])
        raise ValueError(k)

    def post_step(self, state: tuple) -> tuple:
        k = self.kind
        if k == "tank":
            return (max(state[0], 0),)
        if k == "air_levitation":
            h, hv, va = state
            top = self.p["tube_m"]
            if h <= 0:
                return (0.0, max(hv, 0.0), va)
            if h >= top:
                return (top, min(hv, 0.0), va)
        return state

    def outputs(self, state: tuple) -> Dict[str, float]:
        k, p = self.kind, self.p
        if k in ("first_order", "tank", "integrator"):
            return {"y": state[0]}
        if k in ("second_order", "position"):
            return {"y": state[0], "y_dot": state[1]}
        if k == "sopdt":
            return {"y": state[1] + (p.get("offset", 0.0) or 0.0)}
        if k == "transfer_function":
            return {"y": sum(self._b[i] * state[i] for i in range(self._n))}
        if k == "dc_motor":
            i, w, th = state
            return {"speed_rpm": w * 60 / (2 * math.pi), "angle_deg": math.degrees(th), "current_A": i}
        if k == "buck":
            return {"voltage_V": state[1], "current_A": state[0]}
        if k == "maglev":
            return {"gap_mm": state[0] * 1000.0, "current_A": state[2]}
        if k == "ball_beam":
            return {"ball_cm": state[0], "beam_deg": math.degrees(state[2])}
        if k == "fan_board":
            return {"angle_deg": math.degrees(state[0]), "thrust_N": state[2]}
        if k == "inverted_pendulum":
            return {"angle_deg": math.degrees(state[0]), "speed_mps": state[3], "rate_dps": math.degrees(state[1])}
        if k == "line_follow":
            return {"offset_cm": state[0], "heading_deg": math.degrees(state[1])}
        if k == "quad_attitude":
            return {"angle_deg": math.degrees(state[0]), "rate_dps": math.degrees(state[1])}
        if k == "air_levitation":
            return {"height_cm": state[0] * 100.0, "air_mps": state[2]}
        return {"y": state[0]}

    def primary_signal(self) -> str:
        k, p = self.kind, self.p
        if k == "dc_motor":
            return {"speed": "speed_rpm", "position": "angle_deg", "current": "current_A"}[p.get("output", "speed")]
        if k == "buck":
            return "current_A" if p.get("output", "voltage") == "current" else "voltage_V"
        return PLANT_KINDS[k]["outputs"][0]

    def substeps(self, dt: float) -> int:
        """刚性电气环节（电枢电感）比控制周期快很多时，在一个控制周期内细分积分，保持数值稳定。
        评测器同款对象始终为 1（保证与评测器逐点一致）。"""
        n = int(self.p.get("substeps", 0) or 0)
        if n > 0:
            return n
        if self.kind == "dc_motor":
            tau_e = self.p["L"] / self.p["R"]
            return max(1, min(200, math.ceil(dt / (0.5 * tau_e))))
        return 1

    def step(self, state: tuple, u: float, dt: float, d: float = 0.0) -> tuple:
        n = self.substeps(dt)
        if n == 1:
            return self.post_step(rk4_step(state, dt, lambda s: self.derivative(s, u, d)))
        h = dt / n
        for _ in range(n):  # 执行器输出在控制周期内保持（零阶保持）
            state = self.post_step(rk4_step(state, h, lambda s: self.derivative(s, u, d)))
        return state

    # -------------------------------------------------------- 稳态可达性（用于 MODEL_INFEASIBLE 判定）
    def steady_state_range(self, u_lo: float, u_hi: float, d: float = 0.0) -> Optional[Tuple[float, float]]:
        """已知模型在输入范围内可达的稳态输出区间；无法判定或无界时返回 None。"""
        k, p = self.kind, self.p
        db = p.get("deadband", 0) or 0
        e_lo, e_hi = deadband_input(u_lo, db), deadband_input(u_hi, db)
        gain = p.get("gain", 1)
        if k in ("first_order", "sopdt"):
            off = p.get("offset", 0.0) or 0.0
            vals = [off + gain * e_lo + d, off + gain * e_hi + d]
            return (min(vals), max(vals))
        if k == "second_order":
            wn = p["wn"]
            vals = [gain * e_lo + d / wn ** 2, gain * e_hi + d / wn ** 2]
            return (min(vals), max(vals))
        if k == "tank":
            if p["outlet"] <= 0:
                return None
            vals = [((max(gain * max(e, 0) + d, 0)) / p["outlet"]) ** 2 for e in (e_lo, e_hi)]
            return (min(vals), max(vals))
        if k == "transfer_function":
            if abs(self._a[0]) < 1e-12:
                return None
            kk = self._b[0] / self._a[0]
            vals = [kk * (e_lo + d), kk * (e_hi + d)]
            return (min(vals), max(vals))
        if k == "buck":
            if p.get("output", "voltage") == "current":
                return None
            ratio = p["R"] / (p["R"] + p["rL"])
            lo, hi = max(min(e_lo, 1), 0), max(min(e_hi, 1), 0)
            return (lo * p["Vin"] * ratio, hi * p["Vin"] * ratio)
        if k == "fan_board":
            fmax = p["kf"] * max(e_hi, 0)
            ratio = fmax * p["Lf"] / (p["m"] * G * p["Lc"])
            if ratio >= 1:
                return (0.0, 180.0)
            return (0.0, math.degrees(math.asin(ratio)))
        if k == "maglev":
            # 平衡 i = x sqrt(mg/km)，V=R i 必须在输入范围内
            c = math.sqrt(p["m"] * G / p["km"])
            xmax = max(e_hi, 0) / p["R"] / c * 1000.0
            return (0.0, xmax)
        return None

    # -------------------------------------------------------- 线性化（频域分析）
    def linearize(self, state: tuple, u: float, signal: Optional[str] = None):
        """数值雅可比：返回 (A, B, C)，C 为所选输出对状态的偏导。"""
        signal = signal or self.primary_signal()
        n = len(state)
        f0 = self.derivative(state, u, 0.0)
        A = [[0.0] * n for _ in range(n)]
        C = [0.0] * n
        for j in range(n):
            h = 1e-6 * max(1.0, abs(state[j]))
            sp = list(state); sm = list(state)
            sp[j] += h; sm[j] -= h
            fp = self.derivative(tuple(sp), u, 0.0)
            fm = self.derivative(tuple(sm), u, 0.0)
            for i in range(n):
                A[i][j] = (fp[i] - fm[i]) / (2 * h)
            C[j] = (self.outputs(tuple(sp))[signal] - self.outputs(tuple(sm))[signal]) / (2 * h)
        hu = 1e-6 * max(1.0, abs(u))
        db = self.p.get("deadband", 0) or 0
        if db and abs(u) <= db:
            # 死区内线性化增益为 0，取刚越过死区的斜率作为近似
            u = math.copysign(db + hu * 2, u if u != 0 else 1)
        fp = self.derivative(state, u + hu, 0.0)
        fm = self.derivative(state, u - hu, 0.0)
        B = [(fp[i] - fm[i]) / (2 * hu) for i in range(n)]
        del f0
        return A, B, C


def frequency_response(A, B, C, w: float, delay: float = 0.0) -> complex:
    """P(jw) = C (jwI - A)^{-1} B · e^{-jwθ}（复数高斯消元）。"""
    n = len(A)
    M = [[(1j * w if i == j else 0) - A[i][j] for j in range(n)] + [B[i]] for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(M[r][col]))
        if abs(M[piv][col]) < 1e-300:
            return complex("nan")
        M[col], M[piv] = M[piv], M[col]
        for r in range(n):
            if r != col:
                f = M[r][col] / M[col][col]
                if f != 0:
                    for c in range(col, n + 1):
                        M[r][c] -= f * M[col][c]
    x = [M[i][n] / M[i][i] for i in range(n)]
    val = sum(C[i] * x[i] for i in range(n))
    return val * cmath.exp(-1j * w * delay)
