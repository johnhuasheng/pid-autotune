/* 在电脑上运行 STM32 电机固件（firmware/stm32/stm32_motor_ptp1.c）的逻辑：
 * 用最小的 HAL 替身代替寄存器，用一个直流减速电机 + 编码器模型代替硬件（参数与上位机模板 MOT03/MOT04 一致）。
 * 测的是将来烧进 STM32 的同一份固件代码：编码器回绕与测速换算、H 桥方向与 PWM 换算、PTP-1 协议、控制周期。
 *   stm32_motor_speed_host.exe proto [time_scale]      （速度环，编译时 MOTOR_MODE=0）
 *   stm32_motor_pos_host.exe   proto [time_scale]      （位置环，编译时 MOTOR_MODE=1）
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <math.h>

#define PTP1_HOST_SIM 1
typedef struct { uint32_t cnt, ccr, arr; } TIM_HandleTypeDef;
typedef struct { int id; } UART_HandleTypeDef;
typedef struct { int pins; } GPIO_TypeDef;
#define GPIO_PIN_RESET 0
#define GPIO_PIN_SET 1
#define TIM_CHANNEL_1 0u
#define TIM_CHANNEL_ALL 0x3Cu
#define __HAL_TIM_GET_COUNTER(h) ((h)->cnt)
#define __HAL_TIM_GET_AUTORELOAD(h) ((h)->arr)
#define __HAL_TIM_SET_COMPARE(h, ch, v) do { (void)(ch); (h)->ccr = (v); } while (0)

static CRITICAL_SECTION g_cs;
static uint8_t *g_rx_ptr;
static int g_pin_in1, g_pin_in2;
static void __disable_irq(void) { EnterCriticalSection(&g_cs); }
static void __enable_irq(void) { LeaveCriticalSection(&g_cs); }
static int HAL_UART_Transmit(UART_HandleTypeDef *h, uint8_t *d, uint16_t n, uint32_t t) { (void)h; (void)t; fwrite(d, 1, n, stdout); fflush(stdout); return 0; }
static int HAL_UART_Receive_IT(UART_HandleTypeDef *h, uint8_t *d, uint16_t n) { (void)h; (void)n; g_rx_ptr = d; return 0; }
static int HAL_TIM_Base_Start_IT(TIM_HandleTypeDef *h) { (void)h; return 0; }
static int HAL_TIM_PWM_Start(TIM_HandleTypeDef *h, uint32_t c) { (void)h; (void)c; return 0; }
static int HAL_TIM_Encoder_Start(TIM_HandleTypeDef *h, uint32_t c) { (void)h; (void)c; return 0; }
static GPIO_TypeDef PORT_A;
static void HAL_GPIO_WritePin(GPIO_TypeDef *p, uint16_t pin, int st) { (void)p; if (pin == 1) g_pin_in1 = st; else g_pin_in2 = st; }

#include "../stm32/stm32_motor_ptp1.c"

/* ---- 电机 + 编码器模型（输出轴等效）：与模板 MOT03/MOT04 相同 ---- */
static const double R = 2.5, L = 0.0015, KE = 0.344, KT = 0.344, J = 2.37e-3, B = 2e-3, DEADBAND = 0.8;
static double m_i, m_w, m_th;
static TIM_HandleTypeDef tim_tick, tim_enc, tim_pwm;
static UART_HandleTypeDef uart;

static void motor_integrate(double dt)
{
    double v = 0.0, mag;
    int k, n = 200;
    double h = dt / n;
    if (g_pin_in1 && !g_pin_in2) v = (double)tim_pwm.ccr / tim_pwm.arr * VBAT_V;
    else if (!g_pin_in1 && g_pin_in2) v = -(double)tim_pwm.ccr / tim_pwm.arr * VBAT_V;
    mag = fabs(v) - DEADBAND;
    v = mag > 0 ? (v > 0 ? mag : -mag) : 0.0;
    for (k = 0; k < n; k++) {
        double di = (v - R * m_i - KE * m_w) / L;
        double dw = (KT * m_i - B * m_w) / J;
        m_i += h * di;
        m_w += h * dw;
        m_th += h * m_w;
    }
    {
        double counts = floor(m_th / (2.0 * 3.14159265358979) * ENCODER_CPR);
        tim_enc.cnt = (uint32_t)((uint16_t)(int64_t)counts);   /* 16 位编码器计数器回绕 */
    }
}

static DWORD WINAPI reader(LPVOID arg)
{
    int c;
    (void)arg;
    while ((c = getchar()) != EOF) {
        if (c == '\r') continue;
        __disable_irq();
        if (g_rx_ptr) { *g_rx_ptr = (uint8_t)c; HAL_UART_RxCpltCallback(&uart); }
        __enable_irq();
    }
    ExitProcess(0);
    return 0;
}

int main(int argc, char **argv)
{
    double scale = argc >= 3 ? atof(argv[2]) : 50.0;
    LARGE_INTEGER freq, t0, now;
    long long tick = 0;
    motor_hw_t hw;
    InitializeCriticalSection(&g_cs);
    tim_pwm.arr = 999;
    hw.uart = &uart; hw.tick = &tim_tick; hw.enc = &tim_enc; hw.pwm = &tim_pwm; hw.pwm_channel = TIM_CHANNEL_1;
    hw.in1_port = &PORT_A; hw.in1_pin = 1; hw.in2_port = &PORT_A; hw.in2_pin = 2;
    motor_app_init(&hw);
    CreateThread(NULL, 0, reader, NULL, 0, NULL);
    QueryPerformanceFrequency(&freq);
    QueryPerformanceCounter(&t0);
    for (;;) {
        double due = (double)tick * (CONTROL_DT_MS / 1000.0) / scale, el;
        QueryPerformanceCounter(&now);
        el = (double)(now.QuadPart - t0.QuadPart) / (double)freq.QuadPart;
        if (el < due) {
            motor_app_poll();
            if (due - el > 0.002) Sleep(1); else Sleep(0);
            continue;
        }
        __disable_irq();
        HAL_TIM_PeriodElapsedCallback(&tim_tick);   /* 采样编码器 → PID → 写 PWM/方向 */
        __enable_irq();
        motor_integrate(CONTROL_DT_MS / 1000.0);    /* 输出在一个周期内保持，电机运动 */
        tick++;
        motor_app_poll();
    }
}
