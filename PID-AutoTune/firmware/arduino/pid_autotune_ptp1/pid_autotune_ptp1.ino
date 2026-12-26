/*
 * PID-AutoTune · Arduino / ESP32 固件（PTP-1 协议）
 *
 * 第一步建议保持 USE_SIM_PLANT = 1：板子上运行一个内置一阶对象（τ=0.5s），不接任何传感器和执行器，
 * 只验证“上位机 ⇄ 串口 ⇄ 固件 PID”整条链路（握手、写参数、读回、遥测、设备在环整定）。
 * 上位机载入模板 HWSIM（板载仿真对象），设备实验结果应与上位机仿真曲线基本重合。
 * 链路验证通过后，再改为 0，并实现 readSensor()/writeActuator()，设好 OUT_MIN/OUT_MAX 与方向。
 *
 * 控制算法与上位机一致：并联增益、积分乘 dt、测量侧微分+滤波、条件积分抗饱和。
 * 板子：Arduino UNO/Nano（arduino:avr:uno）、ESP32（esp32:esp32:esp32）均已用 arduino-cli 编译通过。
 */
#include "pid_ctl.h"
#include "ptp1.h"

/* ===================== 用户配置 ===================== */
#define PTP1_BAUD          115200
#define CONTROL_PERIOD_US  10000UL   /* 控制周期 10 ms（上位机工作台 dt 要填 0.01） */
#define REPORT_EVERY       1         /* 每 N 个周期上报一帧；周期很短时增大，避免串口跟不上 */
#define USE_SIM_PLANT      1         /* 1=板载仿真对象（先验证链路）；0=真实传感器/执行器 */
#define OUT_MIN            0.0f      /* 执行器输出范围（与上位机“输出下限/上限”一致） */
#define OUT_MAX            255.0f
#define DIRECTION          1.0f      /* +1 正作用；-1 反作用（如风扇降温） */
#define D_TAU              0.02f     /* 微分滤波时间常数 s */
#define IDLE_OUTPUT        0.0f      /* STOP / 上电时的安全输出 */
#define ACTUATOR_PIN       9
#define SENSOR_PIN         A0
/* ==================================================== */

static pidctl_t pid;
static ptp1_t ptp;
static unsigned long last_tick;

static void uart_write(const char *s) { Serial.print(s); }
static uint32_t dev_millis(void) { return (uint32_t)millis(); }

#if USE_SIM_PLANT
/* 板载对象：y' = (K·u − y)/τ，K = 100/255，τ = 0.5 s，按精确离散化更新（与上位机 RK4 结果几乎一致） */
static float sim_y = 0.0f;
static const float SIM_K = 100.0f / 255.0f;
static const float SIM_ALPHA = 0.0198013267f;   /* 1 − exp(−dt/τ)，dt = 0.01 s，τ = 0.5 s */
static float readSensor(void) { return sim_y; }
static void writeActuator(float u) { sim_y += SIM_ALPHA * (SIM_K * u - sim_y); }
#else
static float readSensor(void)
{
    /* TODO：换成你的传感器，返回与上位机同单位的测量值 */
    return analogRead(SENSOR_PIN) * (5.0f / 1023.0f);
}
static void writeActuator(float u)
{
    /* TODO：换成你的执行器；u 已经被限幅在 [OUT_MIN, OUT_MAX] */
#if defined(ESP32) && (ESP_ARDUINO_VERSION_MAJOR < 3)
    (void)u; /* ESP32 2.x 需用 ledcWrite，请按板子修改 */
#else
    analogWrite(ACTUATOR_PIN, (int)(u + 0.5f));
#endif
}
#endif

void setup()
{
    Serial.begin(PTP1_BAUD);
    pidctl_init(&pid, 1.0f, 0.5f, 0.0f, CONTROL_PERIOD_US * 1e-6f, OUT_MIN, OUT_MAX, DIRECTION, D_TAU, 0.0f);
    ptp1_init(&ptp, &pid, uart_write, dev_millis, USE_SIM_PLANT ? "arduino-simplant" : "arduino",
              IDLE_OUTPUT, (uint16_t)(CONTROL_PERIOD_US / 1000UL), REPORT_EVERY);
    writeActuator(IDLE_OUTPUT);
    last_tick = micros();
}

void loop()
{
    while (Serial.available() > 0) ptp1_feed(&ptp, (char)Serial.read());
    unsigned long now = micros();
    if ((unsigned long)(now - last_tick) >= CONTROL_PERIOD_US) {
        last_tick += CONTROL_PERIOD_US;
        float y = readSensor();
        float u = ptp1_control_step(&ptp, y);
        writeActuator(u);
    }
    ptp1_poll(&ptp);
}
