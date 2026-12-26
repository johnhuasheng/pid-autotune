/*
 * PID-AutoTune · STM32 直流减速电机固件（HAL，PTP-1 协议）——速度环或位置环
 *
 * 适用：电赛/智能车常见的“编码器减速电机 + TB6612/L298N 类 H 桥”。上位机模板：
 *   MOT03（速度环，rpm）/ MOT04（位置环，度），对象参数与本文件默认配置一致。
 *
 * CubeMX 配置（型号无关，F103/F407 等都可以）：
 *   1. USART（115200 8N1）开全局中断 —— 接 USB 转串口或 ST-Link 虚拟串口；
 *   2. 一个定时器配为 Encoder Mode（TI1 and TI2），计数周期 65535；
 *   3. 一个定时器 PWM 通道（如 10~20 kHz，ARR 任意），接 H 桥 PWM 输入；
 *   4. 两个 GPIO 输出接 H 桥方向脚（TB6612 的 AIN1/AIN2；L298N 的 IN1/IN2）；
 *   5. 一个基本定时器 10 ms 更新中断（控制周期，必须与 CONTROL_DT_MS 一致）。
 * main.c：
 *   USER CODE BEGIN 2：
 *     motor_hw_t hw = { &huart2, &htim6, &htim3, &htim1, TIM_CHANNEL_1, AIN1_GPIO_Port, AIN1_Pin, AIN2_GPIO_Port, AIN2_Pin };
 *     motor_app_init(&hw);
 *   while(1)：motor_app_poll();
 *   并把文件末尾两个 HAL 回调与工程里已有的同名回调合并。
 *
 * 安全：上电/STOP 时输出 0（H 桥刹车）；输出限幅 ±OUT_LIMIT_V；上位机不在线时电机不会转。
 * 第一次上电请把轮子架空；先用上位机“只读监视”确认转一圈时计数方向，反了就把 ENCODER_DIR 改为 -1。
 */
#if !defined(PTP1_GLUE_CHECK) && !defined(PTP1_HOST_SIM)
#include "main.h"
#endif
#include "pid_ctl.h"
#include "ptp1.h"

/* ===================== 用户配置 ===================== */
#define MOTOR_MODE_SPEED     0
#define MOTOR_MODE_POSITION  1
#ifndef MOTOR_MODE
#define MOTOR_MODE           MOTOR_MODE_SPEED   /* 速度环：测量 rpm；位置环：测量 度 */
#endif
#define CONTROL_DT_MS        10u        /* 控制周期，上位机工作台 dt 填 0.01 */
#define REPORT_EVERY         1u
#define ENCODER_CPR          1320.0f    /* 输出轴每圈计数 = 编码器线数 × 4（四倍频）× 减速比，如 11×4×30 */
#define ENCODER_DIR          1          /* 正转时计数减小就改成 -1 */
#define VBAT_V               12.0f      /* 电机电源电压 */
#define OUT_LIMIT_V          12.0f      /* 输出（等效电压）限幅 ±，可小于 VBAT 以保护电机 */
#define DIRECTION            1.0f       /* 正电压使测量增大为 +1 */
#define D_TAU                0.02f
#define INIT_KP              0.02f      /* 上电默认参数（保守），上位机会覆盖 */
#define INIT_KI              0.2f
#define INIT_KD              0.0f
/* ==================================================== */

typedef struct {
    UART_HandleTypeDef *uart;
    TIM_HandleTypeDef *tick;      /* 10 ms 控制定时器 */
    TIM_HandleTypeDef *enc;       /* 编码器定时器 */
    TIM_HandleTypeDef *pwm;       /* PWM 定时器 */
    uint32_t pwm_channel;
    GPIO_TypeDef *in1_port; uint16_t in1_pin;
    GPIO_TypeDef *in2_port; uint16_t in2_pin;
} motor_hw_t;

static motor_hw_t s_hw;
static pidctl_t s_pid;
static ptp1_t s_ptp;
static uint8_t s_rx_byte;
static volatile uint32_t s_ms;
static uint16_t s_enc_last;
static int32_t s_enc_total;

static void uart_write(const char *s)
{
    uint16_t n = 0;
    while (s[n]) n++;
    HAL_UART_Transmit(s_hw.uart, (uint8_t *)s, n, 20);
}
static uint32_t dev_millis(void) { return s_ms; }
static void lock(void) { __disable_irq(); }
static void unlock(void) { __enable_irq(); }

/* 读编码器：16 位计数器差分（int16 强转处理回绕），每周期调用一次 */
static float motor_measure(void)
{
    uint16_t now = (uint16_t)__HAL_TIM_GET_COUNTER(s_hw.enc);
    int16_t delta = (int16_t)(uint16_t)(now - s_enc_last);
    s_enc_last = now;
    s_enc_total += (int32_t)delta * ENCODER_DIR;
#if MOTOR_MODE == MOTOR_MODE_SPEED
    return (float)((int32_t)delta * ENCODER_DIR) / ENCODER_CPR / (CONTROL_DT_MS / 1000.0f) * 60.0f;   /* rpm */
#else
    return (float)s_enc_total / ENCODER_CPR * 360.0f;                                                  /* 度 */
#endif
}

/* 输出等效电压 u ∈ [-OUT_LIMIT_V, OUT_LIMIT_V] → 方向脚 + PWM 占空比 */
static void motor_drive(float u)
{
    uint32_t arr = __HAL_TIM_GET_AUTORELOAD(s_hw.pwm);
    float mag = u < 0.0f ? -u : u;
    uint32_t ccr;
    if (mag > OUT_LIMIT_V) mag = OUT_LIMIT_V;
    ccr = (uint32_t)(mag / VBAT_V * (float)arr + 0.5f);
    if (ccr > arr) ccr = arr;
    if (u > 0.0f) {
        HAL_GPIO_WritePin(s_hw.in1_port, s_hw.in1_pin, GPIO_PIN_SET);
        HAL_GPIO_WritePin(s_hw.in2_port, s_hw.in2_pin, GPIO_PIN_RESET);
    } else if (u < 0.0f) {
        HAL_GPIO_WritePin(s_hw.in1_port, s_hw.in1_pin, GPIO_PIN_RESET);
        HAL_GPIO_WritePin(s_hw.in2_port, s_hw.in2_pin, GPIO_PIN_SET);
    } else {   /* 0：短路刹车 */
        HAL_GPIO_WritePin(s_hw.in1_port, s_hw.in1_pin, GPIO_PIN_SET);
        HAL_GPIO_WritePin(s_hw.in2_port, s_hw.in2_pin, GPIO_PIN_SET);
        ccr = 0;
    }
    __HAL_TIM_SET_COMPARE(s_hw.pwm, s_hw.pwm_channel, ccr);
}

void motor_app_init(const motor_hw_t *hw)
{
    s_hw = *hw;
    pidctl_init(&s_pid, INIT_KP, INIT_KI, INIT_KD, CONTROL_DT_MS / 1000.0f, -OUT_LIMIT_V, OUT_LIMIT_V, DIRECTION, D_TAU, 0.0f);
    ptp1_init(&s_ptp, &s_pid, uart_write, dev_millis,
              MOTOR_MODE == MOTOR_MODE_SPEED ? "stm32-motor-speed" : "stm32-motor-position",
              0.0f, CONTROL_DT_MS, REPORT_EVERY);
    s_ptp.lock = lock;
    s_ptp.unlock = unlock;
    motor_drive(0.0f);
    HAL_TIM_Encoder_Start(s_hw.enc, TIM_CHANNEL_ALL);
    s_enc_last = (uint16_t)__HAL_TIM_GET_COUNTER(s_hw.enc);
    HAL_TIM_PWM_Start(s_hw.pwm, s_hw.pwm_channel);
    HAL_UART_Receive_IT(s_hw.uart, &s_rx_byte, 1);
    HAL_TIM_Base_Start_IT(s_hw.tick);
}

void motor_app_poll(void) { ptp1_poll(&s_ptp); }

void HAL_UART_RxCpltCallback(UART_HandleTypeDef *huart)
{
    if (huart == s_hw.uart) {
        ptp1_feed(&s_ptp, (char)s_rx_byte);
        HAL_UART_Receive_IT(s_hw.uart, &s_rx_byte, 1);
    }
}

void HAL_TIM_PeriodElapsedCallback(TIM_HandleTypeDef *htim)
{
    if (htim == s_hw.tick) {
        float y, u;
        s_ms += CONTROL_DT_MS;
        y = motor_measure();
        u = ptp1_control_step(&s_ptp, y);
        motor_drive(u);
    }
}
