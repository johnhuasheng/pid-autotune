#include "pid_ctl.h"

static float pidctl_clamp(float v, float lo, float hi) { return v < lo ? lo : (v > hi ? hi : v); }

void pidctl_init(pidctl_t *c, float kp, float ki, float kd, float dt, float out_min, float out_max,
                 float direction, float d_tau, float bias)
{
    c->kp = kp; c->ki = ki; c->kd = kd;
    c->dt = dt; c->out_min = out_min; c->out_max = out_max;
    c->direction = direction < 0.0f ? -1.0f : 1.0f;
    c->d_alpha = d_tau > 0.0f ? dt / (d_tau + dt) : 1.0f;
    c->bias = bias; c->sp_weight = 1.0f; c->rate_limit = 0.0f;
    pidctl_reset(c);
}

void pidctl_reset(pidctl_t *c)
{
    c->integral = 0.0f; c->d_filt = 0.0f; c->prev_y = 0.0f; c->prev_u = c->bias; c->first = 1;
}

void pidctl_set_gains(pidctl_t *c, float kp, float ki, float kd)
{
    float ui = c->ki * c->integral;
    c->kp = kp; c->ki = ki; c->kd = kd;
    c->integral = ki > 0.0f ? ui / ki : 0.0f;
}

float pidctl_update(pidctl_t *c, float sp, float y)
{
    float e = sp - y;
    float raw_d = c->first ? 0.0f : (y - c->prev_y) / c->dt;
    float p_term, d_term, cand_i, cand_u, du_i, u;
    c->d_filt += c->d_alpha * (raw_d - c->d_filt);
    p_term = c->kp * (c->sp_weight * sp - y);
    d_term = -c->kd * c->d_filt;
    cand_i = c->integral + e * c->dt;
    cand_u = c->bias + c->direction * (p_term + c->ki * cand_i + d_term);
    du_i = c->direction * c->ki * (cand_i - c->integral);
    if (!((cand_u > c->out_max && du_i > 0.0f) || (cand_u < c->out_min && du_i < 0.0f))) {
        c->integral = cand_i;
    }
    u = c->bias + c->direction * (p_term + c->ki * c->integral + d_term);
    if (c->rate_limit > 0.0f && !c->first) {
        float s = c->rate_limit * c->dt;
        u = pidctl_clamp(u, c->prev_u - s, c->prev_u + s);
    }
    u = pidctl_clamp(u, c->out_min, c->out_max);
    c->prev_y = y; c->prev_u = u; c->first = 0;
    return u;
}
