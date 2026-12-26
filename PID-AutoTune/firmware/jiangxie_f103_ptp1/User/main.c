/*
 * PID-AutoTune · 江协科技 PID 入门套件（STM32F103C8T6）PTP-1 固件 —— 电机定速控制
 *
 * 由工程 06-位置式PID定速控制-积分限幅 复制而来，沿用原有的 Motor / Encoder / Key / OLED 驱动，
 * 只替换 main.c，并把串口改为 115200、接收中断交给 PTP-1 协议。原工程未做任何修改。
 *
 * 与原工程的对应关系：
 *   - 控制周期 40 ms（TIM1 1 ms 中断计次 40），测量值 = Encoder_Get()（每 40 ms 的编码器计数，与原 Actual 相同单位）
 *   - 输出 = Motor_SetPWM 的 PWM 百分比，限幅 ±100
 *   - 上位机工作台：模板 JX06，dt = 0.04，输出范围 -100~100
 *   - 增益换算：原工程 Out = Kp*e + Ki*ΣE + Kd*(e0-e1) 是“预乘采样周期”的离散写法，
 *     与本固件（并联连续增益）的关系：Kp 相同，Ki_原 = Ki × 0.04，Kd_原 = Kd / 0.04
 *
 * 安全：
 *   - 上电默认 STOP，电机不转；上位机发 RUN 才闭环。
 *   - K1 键 = 本地急停：立即 STOP 并输出 0（上位机下一次实验前必须重新 RUN）。
 *   - 串口 115200 8N1（CH340 默认可用）；OLED 每 200 ms 刷新一次，显示状态与参数。
 */
#include "stm32f10x.h"
#include "OLED.h"
#include "Key.h"
#include "Motor.h"
#include "Encoder.h"
#include "Serial.h"
#include "Timer.h"
#include "pid_ctl.h"
#include "ptp1.h"

#define CONTROL_PERIOD_MS   40u
#define OUT_LIMIT           100.0f
#define INIT_KP             0.3f      /* 保守初值；上位机会覆盖 */
#define INIT_KI             2.5f      /* 连续增益；相当于原工程 Ki = 0.1 */
#define INIT_KD             0.0f

static pidctl_t g_pid;
static ptp1_t g_ptp;
static volatile uint32_t g_ms;
static volatile uint8_t g_estop;
static volatile float g_last_y, g_last_u;

static void uart_write(const char *s) { Serial_SendString((char *)s); }
static uint32_t dev_millis(void) { return g_ms; }
static void irq_lock(void) { __disable_irq(); }
static void irq_unlock(void) { __enable_irq(); }

/* 由 Serial.c 的 USART1_IRQHandler 调用 */
void App_SerialRx(uint8_t b) { ptp1_feed(&g_ptp, (char)b); }

static int8_t to_pwm(float u)
{
    if (u > OUT_LIMIT) u = OUT_LIMIT;
    if (u < -OUT_LIMIT) u = -OUT_LIMIT;
    return (int8_t)(u >= 0.0f ? u + 0.5f : u - 0.5f);
}

int main(void)
{
    uint32_t last_oled = 0;
    OLED_Init();
    Key_Init();
    Motor_Init();
    Encoder_Init();
    Serial_Init();      /* 115200，RX 中断 → App_SerialRx */
    pidctl_init(&g_pid, INIT_KP, INIT_KI, INIT_KD, CONTROL_PERIOD_MS / 1000.0f, -OUT_LIMIT, OUT_LIMIT, 1.0f, 0.0f, 0.0f);
    ptp1_init(&g_ptp, &g_pid, uart_write, dev_millis, "jiangxie-f103-speed", 0.0f, CONTROL_PERIOD_MS, 1);
    g_ptp.lock = irq_lock;
    g_ptp.unlock = irq_unlock;
    Motor_SetPWM(0);
    Timer_Init();       /* TIM1 1 ms 中断 */
    OLED_Printf(0, 0, OLED_8X16, "PTP-1 115200");
    OLED_Update();
    while (1) {
        if (Key_GetNum() == 1) {          /* K1：本地急停 */
            irq_lock();
            g_ptp.running = 0;
            g_ptp.manual_output = 0.0f;
            g_estop = 1;
            irq_unlock();
            Motor_SetPWM(0);
        }
        if (g_ptp.running) g_estop = 0;
        ptp1_poll(&g_ptp);                /* 处理命令、发送遥测 */
        if (g_ms - last_oled >= 200u) {   /* OLED 慢，降低刷新率，避免耽误串口 */
            last_oled = g_ms;
            OLED_Printf(0, 0, OLED_8X16, "%s", g_estop ? "E-STOP      " : (g_ptp.running ? "RUN         " : "STOP(host)  "));
            OLED_Printf(0, 16, OLED_8X16, "Kp:%5.3f", g_pid.kp);
            OLED_Printf(0, 32, OLED_8X16, "Ki:%5.3f", g_pid.ki);
            OLED_Printf(0, 48, OLED_8X16, "Kd:%5.3f", g_pid.kd);
            OLED_Printf(72, 16, OLED_8X16, "T%+04.0f", g_ptp.setpoint);
            OLED_Printf(72, 32, OLED_8X16, "A%+04.0f", g_last_y);
            OLED_Printf(72, 48, OLED_8X16, "O%+04.0f", g_last_u);
            OLED_Update();
            ptp1_poll(&g_ptp);
        }
    }
}

void TIM1_UP_IRQHandler(void)
{
    static uint16_t count;
    if (TIM_GetITStatus(TIM1, TIM_IT_Update) == SET) {
        g_ms++;
        Key_Tick();
        if (++count >= CONTROL_PERIOD_MS) {
            float y, u;
            count = 0;
            y = (float)Encoder_Get();             /* 每 40 ms 的编码器计数 */
            u = ptp1_control_step(&g_ptp, y);
            if (g_estop) u = 0.0f;
            Motor_SetPWM(to_pwm(u));
            g_last_y = y;
            g_last_u = u;
        }
        TIM_ClearITPendingBit(TIM1, TIM_IT_Update);
    }
}
