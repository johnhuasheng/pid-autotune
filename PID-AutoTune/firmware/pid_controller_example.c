/* 由 PID-AutoTune 生成：Kp=2, Ki=5, Kd=0（并联连续增益），dt=0.005s，direction=+1，输出范围 [-3, 3]。仿真参数，请在实物上小心验证。
 * 用法：在固定周期 dt 的定时中断/任务中调用 pid_update(&ctl, setpoint, measurement)。
 * 注意：采样周期必须与整定时一致；修改 dt 需重新换算或重新整定。
 */
#include <stdint.h>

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
