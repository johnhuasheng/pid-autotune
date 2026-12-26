// PID-AutoTune 生成的 Arduino 示例（含 PTP-1 串口协议，可被本软件“串口设备”页连接）
// 由 PID-AutoTune 生成：Kp=2, Ki=5, Kd=0（并联连续增益），dt=0.005s，direction=+1，输出范围 [-3, 3]。仿真参数，请在实物上小心验证。
// 需要你实现 readSensor() 与 writeActuator()。
/* 由 PID-AutoTune 生成：Kp=2, Ki=5, Kd=0（并联连续增益），dt=0.005s，direction=+1，输出范围 [-3, 3]。仿真参数，请在实物上小心验证。
 * 用法：在固定周期 dt 的定时中断/任务中调用 pid_update(&ctl, setpoint, measurement)。
 * 注意：采样周期必须与整定时一致；修改 dt 需重新换算或重新整定。
 */

typedef struct {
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
} pidctl_t;

static inline float pid_clamp(float v, float lo, float hi) { return v < lo ? lo : (v > hi ? hi : v); }

void pid_init(pidctl_t *c) {
    c->kp = 2f; c->ki = 5f; c->kd = 0f;
    c->dt = 0.005f; c->out_min = -3f; c->out_max = 3f;
    c->direction = 1f; c->d_alpha = 0.2f; c->bias = 0f;
    c->sp_weight = 1f; c->rate_limit = 0.0f;
    c->integral = 0.0f; c->d_filt = 0.0f; c->prev_y = 0.0f; c->prev_u = c->bias; c->first = 1;
}

float pid_update(pidctl_t *c, float sp, float y) {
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
    if (c->rate_limit > 0.0f && !c->first) {
        float s = c->rate_limit * c->dt;
        u = pid_clamp(u, c->prev_u - s, c->prev_u + s);
    }
    u = pid_clamp(u, c->out_min, c->out_max);
    c->prev_y = y; c->prev_u = u; c->first = 0;
    return u;
}

/* 若你的固件使用“预乘采样周期”的写法：Ki_T = Ki*dt = 0.025，Kd_T = Kd/dt = 0
 * 若使用增量式：du = q0*e[k] + q1*e[k-1] + q2*e[k-2]，q0=2.025, q1=-2, q2=0
 * （增量式为误差侧微分、无滤波，与上面实现的响应会略有差异）
 */

pidctl_t ctl;
float setpoint = 0.0f;
unsigned long lastTick = 0, seq = 0;
bool running = false;

float readSensor() { return analogRead(A0) * (5.0f / 1023.0f); }   // TODO: 换成你的传感器
void writeActuator(float u) { analogWrite(9, (int)u); }              // TODO: 换成你的执行器

void handleLine(String s) {
  s.trim();
  int sp1 = s.indexOf(' ');
  String cmd = sp1 < 0 ? s : s.substring(0, sp1);
  String rest = sp1 < 0 ? "" : s.substring(sp1 + 1);
  if (cmd == "HELLO") { Serial.println("INFO PTP-1 pid-autotune-arduino CAP=PID,SP,RUN,STOP"); return; }
  // 命令格式：PID <seq> <kp> <ki> <kd> | SP <seq> <value> | RUN <seq> | STOP <seq>
  // 应答：ACK <seq> <命令> <设备毫秒>（设备毫秒用于主机拒绝 RUN 之前的旧帧）
  int a = rest.indexOf(' ');
  String q = a < 0 ? rest : rest.substring(0, a);
  String args = a < 0 ? "" : rest.substring(a + 1);
  if (cmd == "PID") {
    float v[3]; int k = 0; char buf[64]; args.toCharArray(buf, 64);
    for (char *tok = strtok(buf, " "); tok && k < 3; tok = strtok(NULL, " ")) v[k++] = atof(tok);
    if (k == 3 && v[0] >= 0 && v[1] >= 0 && v[2] >= 0) {
      ctl.kp = v[0]; ctl.ki = v[1]; ctl.kd = v[2];
      Serial.print("ACK "); Serial.print(q); Serial.print(" PID "); Serial.println(millis());
    } else { Serial.print("ERR "); Serial.print(q); Serial.println(" bad_pid"); }
  } else if (cmd == "SP") { setpoint = args.toFloat(); Serial.print("ACK "); Serial.print(q); Serial.print(" SP "); Serial.println(millis());
  } else if (cmd == "RUN") { running = true; pid_init_keep(); Serial.print("ACK "); Serial.print(q); Serial.print(" RUN "); Serial.println(millis());
  } else if (cmd == "STOP") { running = false; writeActuator(ctl.out_min > 0 ? ctl.out_min : 0); Serial.print("ACK "); Serial.print(q); Serial.print(" STOP "); Serial.println(millis());
  } else { Serial.print("ERR "); Serial.print(q); Serial.println(" unknown"); }
}

void pid_init_keep() { ctl.integral = 0; ctl.d_filt = 0; ctl.first = 1; }

void setup() { Serial.begin(115200); pid_init(&ctl); }

void loop() {
  if (Serial.available()) handleLine(Serial.readStringUntil('\n'));
  unsigned long now = millis();
  if (now - lastTick >= 5) {
    lastTick = now;
    float y = readSensor();
    float u = running ? pid_update(&ctl, setpoint, y) : 0.0f;
    if (running) writeActuator(u);
    // 遥测：D <seq> <设备毫秒> <设定值> <测量值> <输出>
    Serial.print("D "); Serial.print(seq++); Serial.print(' '); Serial.print(now); Serial.print(' ');
    Serial.print(setpoint, 4); Serial.print(' '); Serial.print(y, 4); Serial.print(' '); Serial.println(u, 4);
  }
}
