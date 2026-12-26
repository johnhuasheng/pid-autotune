/* PTP-1 设备端协议（与 PID-AutoTune 上位机配套），平台无关，C99。
 *
 * 主机→设备： HELLO | PID <seq> <kp> <ki> <kd> | SP <seq> <v> | RUN <seq> | STOP <seq> | GET <seq>
 *             OUT <seq> <u>   （仅在 STOP 状态有效：手动输出，限幅后作用，用于开环阶跃辨识；STOP 时恢复 idle_output）
 * 设备→主机： INFO PTP-1 <名称> CAP=PID,SP,RUN,STOP,GET,OUT DT_MS=<周期> REPORT_EVERY=<N>
 *             ACK <seq> <命令> <设备毫秒>   ERR <seq> <原因>   PIDV <seq> <kp> <ki> <kd> <sp> <运行>
 *             D <帧序号> <设备毫秒> <设定值> <测量值> <输出>
 *
 * 用法（见各平台 main）：
 *   - 串口每收到一个字节调用 ptp1_feed()（可在中断里调用，只做入缓冲）；
 *   - 主循环调用 ptp1_poll() 处理完整命令行、发送遥测；
 *   - 固定周期（定时器中断）调用 ptp1_control_step(y) 得到输出 u 并写执行器。
 * 安全：STOP 后输出 idle_output；参数校验（有限、非负）在设备端执行，非法参数回 ERR 不生效。
 */
#ifndef PTP1_H
#define PTP1_H

#include <stdint.h>
#include "pid_ctl.h"

#ifdef __cplusplus
extern "C" {
#endif

#define PTP1_LINE_MAX 72
#define PTP1_RX_BUF   128

typedef struct {
    void (*write)(const char *s);       /* 发送字符串（不自动加换行） */
    uint32_t (*millis)(void);           /* 设备毫秒计时 */
    void (*lock)(void);                 /* 可选：关中断，保护与控制中断共享的数据 */
    void (*unlock)(void);
    pidctl_t *pid;
    const char *name;
    float idle_output;                  /* STOP 时的安全输出 */
    volatile float manual_output;       /* 非闭环时的输出（OUT 命令设置，STOP 复位为 idle_output） */
    uint16_t dt_ms;                     /* 控制周期（ms，用于 INFO） */
    uint16_t report_every;              /* 每 N 个控制周期上报一帧 */
    volatile float setpoint;
    volatile uint8_t running;
    volatile uint32_t frame;
    /* 中断与主循环之间的遥测快照 */
    volatile uint8_t sample_ready;
    volatile uint32_t s_frame, s_ms;
    volatile float s_sp, s_y, s_u;
    volatile uint32_t dropped;
    /* 接收环形缓冲（中断写，主循环读） */
    volatile uint8_t rx_head, rx_tail;
    char rx[PTP1_RX_BUF];
    char line[PTP1_LINE_MAX];
    uint8_t len;
} ptp1_t;

void  ptp1_init(ptp1_t *p, pidctl_t *pid, void (*write)(const char *), uint32_t (*millis)(void),
                const char *name, float idle_output, uint16_t dt_ms, uint16_t report_every);
void  ptp1_feed(ptp1_t *p, char c);               /* 可在串口接收中断中调用 */
void  ptp1_poll(ptp1_t *p);                       /* 主循环中调用 */
float ptp1_control_step(ptp1_t *p, float y);      /* 定时器中断中调用，返回执行器输出 */
void  ptp1_handle_line(ptp1_t *p, const char *line);
/* 不依赖 printf 浮点支持的格式化（AVR 的 printf 默认不支持 %f），7 位有效数字 */
void  ptp1_fmt_float(char *buf, float v);

#ifdef __cplusplus
}
#endif
#endif
