/*
 * PID-AutoTune · STM32 HAL 接入层（PTP-1）。把本文件和 ../common/pid_ctl.c、ptp1.c 加进 STM32CubeIDE 工程。
 *
 * CubeMX 中需要：
 *   - 一个 USART（如 USART1/USART2，115200 8N1），开启全局中断；
 *   - 一个基本定时器（如 TIM6）配置为 10 ms 更新中断（dt 与上位机工作台一致）；
 *   - 你的执行器（TIM PWM）和传感器（ADC/编码器）。
 * 在 main.c 中：
 *   USER CODE BEGIN 2:  ptp1_app_init(&huart2, &htim6);
 *   while(1) 循环里：    ptp1_app_poll();
 * 并把下面两个 HAL 回调与你工程里已有的同名回调合并。
 *
 * 默认 USE_SIM_PLANT=1：固件内置一阶对象（与上位机模板 HWSIM 相同），先验证串口链路，再接真实对象。
 * 构建检查：用 HAL 替身在 Cortex-M4F 上编译通过（tools/firmware_build.py）；真实 HAL 工程本机未编译、未上板。
 */
#ifndef PTP1_GLUE_CHECK
#include "main.h"          /* CubeMX 生成，包含 HAL */
#endif
#include "pid_ctl.h"
#include "ptp1.h"

#define USE_SIM_PLANT   1
#define CONTROL_DT_MS   10u
#define REPORT_EVERY    1u
#define OUT_MIN         0.0f
#define OUT_MAX         255.0f
#define DIRECTION       1.0f
#define D_TAU           0.02f
#define IDLE_OUTPUT     0.0f

static UART_HandleTypeDef *s_uart;
static TIM_HandleTypeDef *s_tim;
static pidctl_t s_pid;
static ptp1_t s_ptp;
static uint8_t s_rx_byte;
static volatile uint32_t s_ms;

static void uart_write(const char *s)
{
    uint16_t n = 0;
    while (s[n]) n++;
    HAL_UART_Transmit(s_uart, (uint8_t *)s, n, 20);
}
static uint32_t dev_millis(void) { return s_ms; }
static void lock(void) { __disable_irq(); }
static void unlock(void) { __enable_irq(); }

#if USE_SIM_PLANT
static float s_sim_y;
static float read_measurement(void) { return s_sim_y; }
static void write_output(float u) { s_sim_y += 0.0198013267f * ((100.0f / 255.0f) * u - s_sim_y); }
#else
static float read_measurement(void) { return 0.0f; /* TODO：读 ADC/编码器并换算成上位机单位 */ }
static void write_output(float u) { (void)u; /* TODO：__HAL_TIM_SET_COMPARE(&htimX, TIM_CHANNEL_1, ...) */ }
#endif

void ptp1_app_init(UART_HandleTypeDef *uart, TIM_HandleTypeDef *tim)
{
    s_uart = uart; s_tim = tim;
    pidctl_init(&s_pid, 1.0f, 0.5f, 0.0f, CONTROL_DT_MS / 1000.0f, OUT_MIN, OUT_MAX, DIRECTION, D_TAU, 0.0f);
    ptp1_init(&s_ptp, &s_pid, uart_write, dev_millis, USE_SIM_PLANT ? "stm32-simplant" : "stm32",
              IDLE_OUTPUT, CONTROL_DT_MS, REPORT_EVERY);
    s_ptp.lock = lock; s_ptp.unlock = unlock;
    write_output(IDLE_OUTPUT);
    HAL_UART_Receive_IT(s_uart, &s_rx_byte, 1);
    HAL_TIM_Base_Start_IT(s_tim);
}

void ptp1_app_poll(void) { ptp1_poll(&s_ptp); }

void HAL_UART_RxCpltCallback(UART_HandleTypeDef *huart)
{
    if (huart == s_uart) {
        ptp1_feed(&s_ptp, (char)s_rx_byte);
        HAL_UART_Receive_IT(s_uart, &s_rx_byte, 1);
    }
}

void HAL_TIM_PeriodElapsedCallback(TIM_HandleTypeDef *htim)
{
    if (htim == s_tim) {
        float y, u;
        s_ms += CONTROL_DT_MS;
        y = read_measurement();
        u = ptp1_control_step(&s_ptp, y);
        write_output(u);
    }
}
