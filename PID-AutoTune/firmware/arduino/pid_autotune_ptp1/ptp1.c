#include "ptp1.h"
#include <stdlib.h>
#include <string.h>

/* ---------------------------------------------------------------- 文本拼接小工具（不依赖 printf） */
typedef struct { char *b; uint8_t n, cap; } sbuf_t;

static void app_s(sbuf_t *s, const char *t) { while (*t && s->n + 1 < s->cap) s->b[s->n++] = *t++; s->b[s->n] = 0; }
static void app_c(sbuf_t *s, char c) { if (s->n + 1 < s->cap) { s->b[s->n++] = c; s->b[s->n] = 0; } }
static void app_u32(sbuf_t *s, uint32_t v)
{
    char t[11]; int i = 10; t[i] = 0;
    do { t[--i] = (char)('0' + v % 10u); v /= 10u; } while (v && i > 0);
    app_s(s, &t[i]);
}
static void app_f(sbuf_t *s, float v) { char t[20]; ptp1_fmt_float(t, v); app_s(s, t); }

void ptp1_fmt_float(char *buf, float v)
{
    sbuf_t s = { buf, 0, 20 };
    float a;
    buf[0] = 0;
    if (v != v) { app_s(&s, "nan"); return; }
    if (v < 0.0f) { app_c(&s, '-'); a = -v; } else { a = v; }
    if (!((a - a) == 0.0f)) { app_s(&s, "inf"); return; }   /* 只有真正的无穷大才输出 inf */
    if (a == 0.0f) { app_c(&s, '0'); return; }
    if (a >= 1.0e7f || a < 1.0e-3f) {
        int e = 0; float m = a; uint32_t n;
        while (m >= 10.0f) { m /= 10.0f; e++; }
        while (m < 1.0f) { m *= 10.0f; e--; }
        {   float x = m * 1000000.0f; n = (uint32_t)x; if (x - (float)n >= 0.5f) n++; }  /* 避免 +0.5 在 float 中被舍入 */
        if (n >= 10000000u) { n /= 10u; e++; }
        app_u32(&s, n / 1000000u); app_c(&s, '.');
        {   char t[7]; int i; uint32_t f = n % 1000000u;
            for (i = 5; i >= 0; i--) { t[i] = (char)('0' + f % 10u); f /= 10u; }
            t[6] = 0; app_s(&s, t); }
        app_c(&s, 'e');
        if (e < 0) { app_c(&s, '-'); e = -e; }
        app_u32(&s, (uint32_t)e);
        return;
    }
    {
        int dec, ip = 1; float t = a; uint32_t scale = 1, n, ipart, fpart; int i;
        while (t >= 10.0f) { t /= 10.0f; ip++; }
        if (a >= 1.0f) dec = 7 - ip; else { dec = 7; t = a; while (t < 0.1f) { t *= 10.0f; dec++; } }   /* 7 位有效数字 */
        if (dec < 0) dec = 0;
        if (dec > 9) dec = 9;
        for (i = 0; i < dec; i++) scale *= 10u;
        {   float x = a * (float)scale; n = (uint32_t)x; if (x - (float)n >= 0.5f) n++; }
        ipart = n / scale; fpart = n % scale;
        app_u32(&s, ipart);
        if (dec > 0) {
            char f[10]; int k;
            for (k = dec - 1; k >= 0; k--) { f[k] = (char)('0' + fpart % 10u); fpart /= 10u; }
            f[dec] = 0;
            k = dec - 1; while (k >= 0 && f[k] == '0') f[k--] = 0;  /* 去掉末尾的 0 */
            if (f[0]) { app_c(&s, '.'); app_s(&s, f); }
        }
    }
}

/* ---------------------------------------------------------------- 协议 */
void ptp1_init(ptp1_t *p, pidctl_t *pid, void (*write)(const char *), uint32_t (*millis)(void),
               const char *name, float idle_output, uint16_t dt_ms, uint16_t report_every)
{
    memset(p, 0, sizeof(*p));
    p->pid = pid; p->write = write; p->millis = millis; p->name = name;
    p->idle_output = idle_output; p->manual_output = idle_output;
    p->dt_ms = dt_ms; p->report_every = report_every ? report_every : 1;
}

void ptp1_feed(ptp1_t *p, char c)
{
    uint8_t next = (uint8_t)((p->rx_head + 1u) % PTP1_RX_BUF);
    if (next != p->rx_tail) { p->rx[p->rx_head] = c; p->rx_head = next; }
}

static int is_finite_f(float v) { return v == v && (v - v) == 0.0f; }

static void reply_ack(ptp1_t *p, const char *seq, const char *cmd)
{
    char b[PTP1_LINE_MAX]; sbuf_t s = { b, 0, sizeof b };
    app_s(&s, "ACK "); app_s(&s, seq); app_c(&s, ' '); app_s(&s, cmd); app_c(&s, ' ');
    app_u32(&s, p->millis()); app_s(&s, "\n");
    p->write(b);
}

static void reply_err(ptp1_t *p, const char *seq, const char *why)
{
    char b[PTP1_LINE_MAX]; sbuf_t s = { b, 0, sizeof b };
    app_s(&s, "ERR "); app_s(&s, seq); app_c(&s, ' '); app_s(&s, why); app_s(&s, "\n");
    p->write(b);
}

/* 把一行按空白切成最多 6 个词，原地修改 */
static int split(char *line, char *tok[], int max)
{
    int n = 0;
    while (*line && n < max) {
        while (*line == ' ' || *line == '\t' || *line == '\r') *line++ = 0;
        if (!*line) break;
        tok[n++] = line;
        while (*line && *line != ' ' && *line != '\t' && *line != '\r') line++;
    }
    return n;
}

static int parse_f(const char *t, float *out)
{
    char *end; double v = strtod(t, &end);
    if (end == t || *end != 0) return 0;
    *out = (float)v;
    return is_finite_f(*out);
}

void ptp1_handle_line(ptp1_t *p, const char *text)
{
    char buf[PTP1_LINE_MAX]; char *tok[6]; int n, i;
    strncpy(buf, text, sizeof buf - 1); buf[sizeof buf - 1] = 0;
    n = split(buf, tok, 6);
    if (n == 0) return;
    for (i = 0; tok[0][i]; i++) if (tok[0][i] >= 'a' && tok[0][i] <= 'z') tok[0][i] -= 32;
    if (strcmp(tok[0], "HELLO") == 0) {
        char b[PTP1_LINE_MAX + 24]; sbuf_t s = { b, 0, sizeof b };
        app_s(&s, "INFO PTP-1 "); app_s(&s, p->name); app_s(&s, " CAP=PID,SP,RUN,STOP,GET,OUT DT_MS=");
        app_u32(&s, p->dt_ms); app_s(&s, " REPORT_EVERY="); app_u32(&s, p->report_every); app_s(&s, "\n");
        p->write(b);
        return;
    }
    if (n < 2) { reply_err(p, "0", "missing_seq"); return; }
    if (strcmp(tok[0], "PID") == 0) {
        float kp, ki, kd;
        if (n < 5 || !parse_f(tok[2], &kp) || !parse_f(tok[3], &ki) || !parse_f(tok[4], &kd) || kp < 0 || ki < 0 || kd < 0) {
            reply_err(p, tok[1], "bad_pid"); return;
        }
        if (p->lock) p->lock();
        pidctl_set_gains(p->pid, kp, ki, kd);
        if (p->unlock) p->unlock();
        reply_ack(p, tok[1], "PID");
    } else if (strcmp(tok[0], "SP") == 0) {
        float v;
        if (n < 3 || !parse_f(tok[2], &v)) { reply_err(p, tok[1], "bad_sp"); return; }
        p->setpoint = v;
        reply_ack(p, tok[1], "SP");
    } else if (strcmp(tok[0], "RUN") == 0) {
        if (p->lock) p->lock();
        pidctl_reset(p->pid);
        p->running = 1;
        if (p->unlock) p->unlock();
        reply_ack(p, tok[1], "RUN");
    } else if (strcmp(tok[0], "STOP") == 0) {
        p->running = 0;
        p->manual_output = p->idle_output;
        reply_ack(p, tok[1], "STOP");
    } else if (strcmp(tok[0], "OUT") == 0) {
        float v;
        if (n < 3 || !parse_f(tok[2], &v)) { reply_err(p, tok[1], "bad_out"); return; }
        if (p->running) { reply_err(p, tok[1], "running"); return; }   /* 闭环运行中不允许手动输出 */
        if (v < p->pid->out_min) v = p->pid->out_min;
        if (v > p->pid->out_max) v = p->pid->out_max;
        p->manual_output = v;
        reply_ack(p, tok[1], "OUT");
    } else if (strcmp(tok[0], "GET") == 0) {
        char b[PTP1_LINE_MAX + 24]; sbuf_t s = { b, 0, sizeof b };
        app_s(&s, "PIDV "); app_s(&s, tok[1]); app_c(&s, ' ');
        app_f(&s, p->pid->kp); app_c(&s, ' '); app_f(&s, p->pid->ki); app_c(&s, ' '); app_f(&s, p->pid->kd); app_c(&s, ' ');
        app_f(&s, p->setpoint); app_c(&s, ' '); app_c(&s, p->running ? '1' : '0'); app_s(&s, "\n");
        p->write(b);
    } else {
        reply_err(p, tok[1], "unknown_command");
    }
}

void ptp1_poll(ptp1_t *p)
{
    while (p->rx_tail != p->rx_head) {
        char c = p->rx[p->rx_tail];
        p->rx_tail = (uint8_t)((p->rx_tail + 1u) % PTP1_RX_BUF);
        if (c == '\n') {
            p->line[p->len] = 0;
            ptp1_handle_line(p, p->line);
            p->len = 0;
        } else if (p->len + 1 < PTP1_LINE_MAX) {
            p->line[p->len++] = c;
        } else {
            p->len = 0;  /* 行过长：丢弃 */
        }
    }
    if (p->sample_ready) {
        char b[PTP1_LINE_MAX + 24]; sbuf_t s = { b, 0, sizeof b };
        uint32_t fr, ms; float sp, y, u;
        if (p->lock) p->lock();
        fr = p->s_frame; ms = p->s_ms; sp = p->s_sp; y = p->s_y; u = p->s_u; p->sample_ready = 0;
        if (p->unlock) p->unlock();
        app_s(&s, "D "); app_u32(&s, fr); app_c(&s, ' '); app_u32(&s, ms); app_c(&s, ' ');
        app_f(&s, sp); app_c(&s, ' '); app_f(&s, y); app_c(&s, ' '); app_f(&s, u); app_s(&s, "\n");
        p->write(b);
    }
}

float ptp1_control_step(ptp1_t *p, float y)
{
    float u = p->running ? pidctl_update(p->pid, p->setpoint, y) : p->manual_output;
    uint32_t f = p->frame++;
    if (f % p->report_every == 0u) {
        if (p->sample_ready) {
            p->dropped++;  /* 主循环来不及发送：丢弃本帧，帧序号会体现缺口 */
        } else {
            p->s_frame = f; p->s_ms = p->millis(); p->s_sp = p->setpoint; p->s_y = y; p->s_u = u;
            p->sample_ready = 1;
        }
    }
    return u;
}
