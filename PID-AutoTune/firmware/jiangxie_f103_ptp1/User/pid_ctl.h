/* PID-AutoTune 固件端 PID（C99，无动态内存，可用于 AVR / Cortex-M0+ / Cortex-M4）。
 * 算法与上位机仿真内核一致：并联连续增益、积分乘 dt、测量侧微分 + 一阶滤波、
 * 条件积分抗饱和、可选输出变化率限制与设定值权重。增益为非负幅值，方向由 direction 给出。
 */
#ifndef PID_CTL_H
#define PID_CTL_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    float kp, ki, kd;        /* 并联连续增益（非负） */
    float dt;                /* 采样周期 s，必须与定时器周期一致 */
    float out_min, out_max;  /* 输出限幅 */
    float direction;         /* +1 正作用，-1 反作用 */
    float d_alpha;           /* 微分滤波系数 dt/(tau+dt) */
    float bias;              /* 输出偏置 */
    float sp_weight;         /* 比例项设定值权重 b */
    float rate_limit;        /* 输出变化率限制（单位/s），0 表示不限 */
    float integral, d_filt, prev_y, prev_u;
    uint8_t first;
} pidctl_t;

void  pidctl_init(pidctl_t *c, float kp, float ki, float kd, float dt, float out_min, float out_max,
                  float direction, float d_tau, float bias);
void  pidctl_reset(pidctl_t *c);
/* 无扰切换：保持积分项对输出的贡献连续 */
void  pidctl_set_gains(pidctl_t *c, float kp, float ki, float kd);
float pidctl_update(pidctl_t *c, float sp, float y);

#ifdef __cplusplus
}
#endif
#endif
