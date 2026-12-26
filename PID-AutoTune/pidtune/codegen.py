"""把整定结果导出为可直接放进工程的代码。算法与本软件仿真内核一致：
并联增益、积分乘 dt、测量侧微分 + 一阶滤波、条件积分抗饱和、可选输出变化率限制与设定值权重。
生成代码未在具体芯片上编译验证（Python 版本有单元测试与仿真内核逐点对比）。
"""
from __future__ import annotations

import math

from .controller import convert_forms


def _f(x):
    if x is None:
        return "0.0f"
    return f"{float(x):.9g}f" if "e" not in f"{float(x):.9g}" else f"{float(x):.9e}f"


def _py(x):
    return repr(float(x)) if x is not None else "None"


def generate(kind: str, gains, cfg: dict, name: str = "pid") -> str:
    kp, ki, kd = (float(v) for v in gains)
    dt = float(cfg.get("dt", 0.01))
    lo, hi = (float(v) for v in cfg.get("output_limits", [-1, 1]))
    direction = int(cfg.get("direction", 1))
    tau = float(cfg.get("derivative_filter_tau", 0.02))
    bias = float(cfg.get("bias", 0.0))
    b = float(cfg.get("setpoint_weight", 1.0))
    rate = cfg.get("rate_limit")
    alpha = dt / (tau + dt) if tau > 0 else 1.0
    header_note = (f"由 PID-AutoTune 生成：Kp={kp:.6g}, Ki={ki:.6g}, Kd={kd:.6g}（并联连续增益），dt={dt:g}s，"
                   f"direction={direction:+d}，输出范围 [{lo:g}, {hi:g}]。仿真参数，请在实物上小心验证。")
    if kind == "c":
        return _c_code(kp, ki, kd, dt, lo, hi, direction, alpha, bias, b, rate, header_note, name)
    if kind == "arduino":
        return _arduino(kp, ki, kd, dt, lo, hi, direction, alpha, bias, b, rate, header_note)
    if kind == "python":
        return _python(kp, ki, kd, dt, lo, hi, direction, tau, bias, b, rate, header_note)
    if kind == "matlab":
        return _matlab(kp, ki, kd, dt, tau, lo, hi, direction, header_note)
    if kind == "jiangxie":
        return _jiangxie(kp, ki, kd, dt, lo, hi, direction, tau, cfg)
    if kind == "forms":
        import json
        return json.dumps(convert_forms(kp, ki, kd, dt, tau, direction), ensure_ascii=False, indent=2,
                          default=lambda o: None if isinstance(o, float) and not math.isfinite(o) else o)
    raise ValueError("kind 只能是 c / arduino / python / matlab / forms / jiangxie")


def _c_code(kp, ki, kd, dt, lo, hi, direction, alpha, bias, b, rate, note, name):
    rate_c = _f(rate) if rate else "0.0f"
    return f"""/* {note}
 * 用法：在固定周期 dt 的定时中断/任务中调用 {name}_update(&ctl, setpoint, measurement)。
 * 注意：采样周期必须与整定时一致；修改 dt 需重新换算或重新整定。
 */
#include <stdint.h>

typedef struct {{
    float kp, ki, kd;       /* 并联连续增益（非负），方向由 direction 给出 */
    float dt;               /* 采样周期 s */
    float out_min, out_max; /* 输出限幅 */
    float direction;        /* +1 正作用，-1 反作用 */
    float d_alpha;          /* 微分滤波系数 = dt/(tau+dt) */
    float bias;             /* 输出偏置/工作点 */
    float sp_weight;        /* 比例项设定值权重 b */
    float rate_limit;       /* 输出变化率限制（单位/s），0 表示不限 */
    float integral, d_filt, prev_y, prev_u;
    uint8_t first;
}} pidctl_t;

static inline float {name}_clamp(float v, float lo, float hi) {{ return v < lo ? lo : (v > hi ? hi : v); }}

void {name}_init(pidctl_t *c) {{
    c->kp = {_f(kp)}; c->ki = {_f(ki)}; c->kd = {_f(kd)};
    c->dt = {_f(dt)}; c->out_min = {_f(lo)}; c->out_max = {_f(hi)};
    c->direction = {_f(direction)}; c->d_alpha = {_f(alpha)}; c->bias = {_f(bias)};
    c->sp_weight = {_f(b)}; c->rate_limit = {rate_c};
    c->integral = 0.0f; c->d_filt = 0.0f; c->prev_y = 0.0f; c->prev_u = c->bias; c->first = 1;
}}

float {name}_update(pidctl_t *c, float sp, float y) {{
    float e = sp - y;
    float raw_d = c->first ? 0.0f : (y - c->prev_y) / c->dt;      /* 测量侧微分，无设定值冲击 */
    c->d_filt += c->d_alpha * (raw_d - c->d_filt);
    float p_term = c->kp * (c->sp_weight * sp - y);
    float d_term = -c->kd * c->d_filt;
    float cand_i = c->integral + e * c->dt;
    float cand_u = c->bias + c->direction * (p_term + c->ki * cand_i + d_term);
    float du_i = c->direction * c->ki * (cand_i - c->integral);
    /* 条件积分抗饱和：输出已饱和且积分继续推向饱和方向时冻结积分 */
    if (!((cand_u > c->out_max && du_i > 0.0f) || (cand_u < c->out_min && du_i < 0.0f))) c->integral = cand_i;
    float u = c->bias + c->direction * (p_term + c->ki * c->integral + d_term);
    if (c->rate_limit > 0.0f && !c->first) {{
        float s = c->rate_limit * c->dt;
        u = {name}_clamp(u, c->prev_u - s, c->prev_u + s);
    }}
    u = {name}_clamp(u, c->out_min, c->out_max);
    c->prev_y = y; c->prev_u = u; c->first = 0;
    return u;
}}

/* 若你的固件使用“预乘采样周期”的写法：Ki_T = Ki*dt = {ki*dt:.9g}，Kd_T = Kd/dt = {kd/dt:.9g}
 * 若使用增量式：du = q0*e[k] + q1*e[k-1] + q2*e[k-2]，q0={kp+ki*dt+kd/dt:.9g}, q1={-(kp+2*kd/dt):.9g}, q2={kd/dt:.9g}
 * （增量式为误差侧微分、无滤波，与上面实现的响应会略有差异）
 */
"""


def _arduino(kp, ki, kd, dt, lo, hi, direction, alpha, bias, b, rate, note):
    c = _c_code(kp, ki, kd, dt, lo, hi, direction, alpha, bias, b, rate, note, "pid").replace("#include <stdint.h>\n", "")
    ms = max(1, int(round(dt * 1000)))
    return f"""// PID-AutoTune 生成的 Arduino 示例（含 PTP-1 串口协议，可被本软件“串口设备”页连接）
// {note}
// 需要你实现 readSensor() 与 writeActuator()。
{c}
pidctl_t ctl;
float setpoint = 0.0f;
unsigned long lastTick = 0, seq = 0;
bool running = false;

float readSensor() {{ return analogRead(A0) * (5.0f / 1023.0f); }}   // TODO: 换成你的传感器
void writeActuator(float u) {{ analogWrite(9, (int)u); }}              // TODO: 换成你的执行器

void handleLine(String s) {{
  s.trim();
  int sp1 = s.indexOf(' ');
  String cmd = sp1 < 0 ? s : s.substring(0, sp1);
  String rest = sp1 < 0 ? "" : s.substring(sp1 + 1);
  if (cmd == "HELLO") {{ Serial.println("INFO PTP-1 pid-autotune-arduino CAP=PID,SP,RUN,STOP"); return; }}
  // 命令格式：PID <seq> <kp> <ki> <kd> | SP <seq> <value> | RUN <seq> | STOP <seq>
  // 应答：ACK <seq> <命令> <设备毫秒>（设备毫秒用于主机拒绝 RUN 之前的旧帧）
  int a = rest.indexOf(' ');
  String q = a < 0 ? rest : rest.substring(0, a);
  String args = a < 0 ? "" : rest.substring(a + 1);
  if (cmd == "PID") {{
    float v[3]; int k = 0; char buf[64]; args.toCharArray(buf, 64);
    for (char *tok = strtok(buf, " "); tok && k < 3; tok = strtok(NULL, " ")) v[k++] = atof(tok);
    if (k == 3 && v[0] >= 0 && v[1] >= 0 && v[2] >= 0) {{
      ctl.kp = v[0]; ctl.ki = v[1]; ctl.kd = v[2];
      Serial.print("ACK "); Serial.print(q); Serial.print(" PID "); Serial.println(millis());
    }} else {{ Serial.print("ERR "); Serial.print(q); Serial.println(" bad_pid"); }}
  }} else if (cmd == "SP") {{ setpoint = args.toFloat(); Serial.print("ACK "); Serial.print(q); Serial.print(" SP "); Serial.println(millis());
  }} else if (cmd == "RUN") {{ running = true; pid_init_keep(); Serial.print("ACK "); Serial.print(q); Serial.print(" RUN "); Serial.println(millis());
  }} else if (cmd == "STOP") {{ running = false; writeActuator(ctl.out_min > 0 ? ctl.out_min : 0); Serial.print("ACK "); Serial.print(q); Serial.print(" STOP "); Serial.println(millis());
  }} else {{ Serial.print("ERR "); Serial.print(q); Serial.println(" unknown"); }}
}}

void pid_init_keep() {{ ctl.integral = 0; ctl.d_filt = 0; ctl.first = 1; }}

void setup() {{ Serial.begin(115200); pid_init(&ctl); }}

void loop() {{
  if (Serial.available()) handleLine(Serial.readStringUntil('\\n'));
  unsigned long now = millis();
  if (now - lastTick >= {ms}) {{
    lastTick = now;
    float y = readSensor();
    float u = running ? pid_update(&ctl, setpoint, y) : 0.0f;
    if (running) writeActuator(u);
    // 遥测：D <seq> <设备毫秒> <设定值> <测量值> <输出>
    Serial.print("D "); Serial.print(seq++); Serial.print(' '); Serial.print(now); Serial.print(' ');
    Serial.print(setpoint, 4); Serial.print(' '); Serial.print(y, 4); Serial.print(' '); Serial.println(u, 4);
  }}
}}
"""


def _python(kp, ki, kd, dt, lo, hi, direction, tau, bias, b, rate, note):
    return f'''"""{note}"""


class PID:
    def __init__(self, kp={_py(kp)}, ki={_py(ki)}, kd={_py(kd)}, dt={_py(dt)}, out_min={_py(lo)}, out_max={_py(hi)},
                 direction={direction}, derivative_tau={_py(tau)}, bias={_py(bias)}, setpoint_weight={_py(b)}, rate_limit={_py(rate) if rate else None}):
        self.kp, self.ki, self.kd, self.dt = kp, ki, kd, dt
        self.out_min, self.out_max, self.direction = out_min, out_max, direction
        self.alpha = dt / (derivative_tau + dt) if derivative_tau > 0 else 1.0
        self.bias, self.b, self.rate_limit = bias, setpoint_weight, rate_limit
        self.integral = 0.0
        self.d = 0.0
        self.prev_y = None
        self.prev_u = None

    def update(self, sp, y):
        e = sp - y
        raw_d = 0.0 if self.prev_y is None else (y - self.prev_y) / self.dt
        self.d += self.alpha * (raw_d - self.d)
        p = self.kp * (self.b * sp - y)
        cand_i = self.integral + e * self.dt
        cand_u = self.bias + self.direction * (p + self.ki * cand_i - self.kd * self.d)
        du_i = self.direction * self.ki * (cand_i - self.integral)
        if not ((cand_u > self.out_max and du_i > 0) or (cand_u < self.out_min and du_i < 0)):
            self.integral = cand_i
        u = self.bias + self.direction * (p + self.ki * self.integral - self.kd * self.d)
        if self.rate_limit and self.prev_u is not None:
            s = self.rate_limit * self.dt
            u = min(max(u, self.prev_u - s), self.prev_u + s)
        u = min(max(u, self.out_min), self.out_max)
        self.prev_y, self.prev_u = y, u
        return u
'''


def _matlab(kp, ki, kd, dt, tau, lo, hi, direction, note):
    n = 1 / tau if tau > 0 else 100
    sign = "" if direction > 0 else "-"
    return f"""% {note}
% 连续形式控制器（与本软件一致：并联增益 + 微分一阶滤波）
Kp = {kp:.9g}; Ki = {ki:.9g}; Kd = {kd:.9g}; Tf = {tau:.9g}; Ts = {dt:.9g};
C  = {sign}pid(Kp, Ki, Kd, Tf);            % 连续 PID
Cd = c2d(C, Ts, 'tustin');                 % 离散化（固件为前向欧拉时略有差异）

% Simulink PID Controller 模块（Form=Parallel，Time domain 选 Discrete-time，Sample time = Ts）：
%   P = {kp:.9g}, I = {ki:.9g}, D = {kd:.9g}, N = {n:.9g}
%   Output saturation: Upper = {hi:.9g}, Lower = {lo:.9g}; Anti-windup method: clamping
%   设定值权重 c = 0 可实现“测量侧微分”（模块 Advanced 页的 Setpoint weighting）
% 用命令设置（把 'model/PID Controller' 换成你的模块路径）：
% set_param('model/PID Controller','P','{kp:.9g}','I','{ki:.9g}','D','{kd:.9g}','N','{n:.9g}');
"""


def kit_gains(kp, ki, kd, T):
    """本软件并联连续增益 → 课程代码写法（Out = Kp·e + Ki·ΣE + Kd·(e0−e1)，采样周期 T 预乘进参数）。"""
    return kp, ki * T, kd / T


def _knob(v, full):
    if v < 0:
        return "—"
    if v > full:
        return f"超出旋钮范围（0~{full:g}），需改代码里的系数"
    return f"{v / full * 100:.1f}%（AD≈{round(v / full * 4095)}）"


def _jiangxie(kp, ki, kd, dt, lo, hi, direction, tau, cfg):
    T = dt
    full = float(cfg.get("knob_full_scale", 2.0))
    Kp, Ki, Kd = kit_gains(kp, ki, kd, T)
    a = tau / (tau + T) if tau > 0 else 0.0
    lines = [
        f"/* 由 PID-AutoTune 换算的“课程代码写法”参数（采样周期 T = {T:g} s 已预乘进 Ki、Kd）",
        f" * 本软件并联连续增益：Kp={kp:.6g}, Ki={ki:.6g}, Kd={kd:.6g}",
        " * 课程公式：Out = Kp*Error0 + Ki*ErrorInt + Kd*(Error0 - Error1)，ErrorInt += Error0",
        " * 仿真参数，请先在实物上小幅试用。 */",
        f"Kp = {Kp:.6g}f;   /* 旋钮 RP1：{_knob(Kp, full)} */",
        f"Ki = {Ki:.6g}f;   /* 旋钮 RP2：{_knob(Ki, full)} */",
        f"Kd = {Kd:.6g}f;   /* 旋钮 RP3：{_knob(Kd, full)} */",
        "",
        "/* 课程 13 封装写法（PID_t 结构体）： */",
        f"PID_t Pid = {{ .Kp = {Kp:.6g}, .Ki = {Ki:.6g}, .Kd = {Kd:.6g}, .OutMax = {hi:g}, .OutMin = {lo:g} }};",
    ]
    extra = []
    if direction < 0:
        extra.append("/* 反作用：课程代码需改为 Error0 = Actual - Target */")
    if cfg.get("form") == "incremental":
        extra.append(f"/* 增量式（课程 03/05）：Out += Kp*(Error0-Error1) + Ki*Error0 + Kd*(Error0-2*Error1+Error2)，系数同上 */")
    if cfg.get("integral_separation"):
        extra.append(f"/* 积分分离（课程 07）：if (fabs(Error0) < {cfg['integral_separation']:g}) ErrorInt += Error0; else ErrorInt = 0; */")
    if cfg.get("variable_integral_k"):
        extra.append(f"/* 变速积分（课程 08）：C = 1 / ({cfg['variable_integral_k']:g} * fabs(Error0) + 1); ErrorInt += C * Error0; */")
    if cfg.get("integral_state_limit"):
        lim = cfg["integral_state_limit"] / T
        extra.append(f"/* 积分限幅（课程 06）：ErrorInt 限制在 ±{lim:.6g}（= ∫e·dt ±{cfg['integral_state_limit']:g}） */")
    if cfg.get("error_deadband") and cfg.get("deadband_zero_output"):
        extra.append(f"/* 输入死区（课程 11）：if (fabs(Error0) < {cfg['error_deadband']:g}) Out = 0; */")
    if cfg.get("output_offset"):
        extra.append(f"/* 输出偏移（课程 11）：Out>0 时 Out += {cfg['output_offset']:g}；Out<0 时 Out -= {cfg['output_offset']:g} */")
    if cfg.get("derivative_on") == "measurement":
        extra.append(f"/* 微分先行（课程 09）：DifOut = -Kd * (Actual - Actual1); 系数 Kd 同上 */")
    if a > 0:
        extra.append(f"/* 不完全微分（课程 10）：DifOut = (1 - a)*Kd*(Error0 - Error1) + a*DifOut，a = {a:.4g} */")
    return "\n".join(lines + ([""] + extra if extra else [])) + "\n"
