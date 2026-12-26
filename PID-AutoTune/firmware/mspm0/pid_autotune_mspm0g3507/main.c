/*
 * PID-AutoTune · MSPM0G3507（LP-MSPM0G3507 LaunchPad）固件，PTP-1 协议
 *
 * 外设（见 pid_autotune.syscfg，可在 SysConfig 里改引脚）：
 *   UART0  PA10(TX)/PA11(RX) 115200 —— LaunchPad 上接 XDS110 虚拟串口，USB 连电脑即可通信
 *   TIMG0  10 ms 周期中断 —— 控制周期（上位机工作台 dt 填 0.01）
 *   PWM_0  执行器 PWM 输出（计数 0~1000）
 *   ADC0   测量输入（12 位）
 *
 * 第一次上板请保持 USE_SIM_PLANT = 1：使用固件内置一阶对象（与上位机模板 HWSIM 相同），
 * 不接任何传感器/执行器，先用上位机“设备接入 → 协议自检 → 设备阶跃实验”确认整条链路。
 * 之后改为 0，并检查 read_measurement()/write_output() 的换算与安全限幅。
 *
 * 构建：CCS 导入本目录（或用 tools/firmware_build.py 的命令行流程）；需要 MSPM0 SDK 与 TI Clang。
 */
#include "ti_msp_dl_config.h"
#include "../../common/pid_ctl.h"
#include "../../common/ptp1.h"

/* ===================== 用户配置 ===================== */
#define USE_SIM_PLANT   1
#define CONTROL_DT_MS   10u
#define REPORT_EVERY    1u
#define OUT_MIN         0.0f
#define OUT_MAX         255.0f     /* 上位机输出范围；write_output 把它映射到 PWM 计数 */
#define DIRECTION       1.0f
#define D_TAU           0.02f
#define IDLE_OUTPUT     0.0f
#define PWM_PERIOD      1000u
/* ==================================================== */

static pidctl_t g_pid;
static ptp1_t g_ptp;
static volatile uint32_t g_ms = 0;

static uint32_t dev_millis(void) { return g_ms; }
static void irq_lock(void) { __disable_irq(); }
static void irq_unlock(void) { __enable_irq(); }

static void uart_write(const char *s)
{
    while (*s) {
        DL_UART_Main_transmitDataBlocking(UART_0_INST, (uint8_t)*s++);
    }
}

#if USE_SIM_PLANT
static float g_sim_y = 0.0f;
static float read_measurement(void) { return g_sim_y; }
static void write_output(float u)
{
    g_sim_y += 0.0198013267f * ((100.0f / 255.0f) * u - g_sim_y);   /* 与 HWSIM 模板一致 */
    DL_TimerG_setCaptureCompareValue(PWM_0_INST, (uint32_t)(u / OUT_MAX * PWM_PERIOD), DL_TIMER_CC_0_INDEX);
}
#else
static float read_measurement(void)
{
    /* 12 位 ADC → 电压（3.3V 参考）。TODO：换算成与上位机一致的物理单位 */
    DL_ADC12_startConversion(ADC12_0_INST);
    while (DL_ADC12_isConversionStarted(ADC12_0_INST)) { }
    while (!DL_ADC12_getRawInterruptStatus(ADC12_0_INST, DL_ADC12_INTERRUPT_MEM0_RESULT_LOADED)) { }
    DL_ADC12_clearInterruptStatus(ADC12_0_INST, DL_ADC12_INTERRUPT_MEM0_RESULT_LOADED);
    {
        uint16_t raw = DL_ADC12_getMemResult(ADC12_0_INST, DL_ADC12_MEM_IDX_0);
        DL_ADC12_enableConversions(ADC12_0_INST);
        return (float)raw * (3.3f / 4095.0f);
    }
}
static void write_output(float u)
{
    /* u 已被限幅到 [OUT_MIN, OUT_MAX]；映射为 PWM 比较值。TODO：确认驱动电路极性 */
    DL_TimerG_setCaptureCompareValue(PWM_0_INST, (uint32_t)((u - OUT_MIN) / (OUT_MAX - OUT_MIN) * PWM_PERIOD), DL_TIMER_CC_0_INDEX);
}
#endif

int main(void)
{
    SYSCFG_DL_init();
    pidctl_init(&g_pid, 1.0f, 0.5f, 0.0f, CONTROL_DT_MS / 1000.0f, OUT_MIN, OUT_MAX, DIRECTION, D_TAU, 0.0f);
    ptp1_init(&g_ptp, &g_pid, uart_write, dev_millis, USE_SIM_PLANT ? "mspm0g3507-simplant" : "mspm0g3507",
              IDLE_OUTPUT, (uint16_t)CONTROL_DT_MS, (uint16_t)REPORT_EVERY);
    g_ptp.lock = irq_lock;
    g_ptp.unlock = irq_unlock;
    write_output(IDLE_OUTPUT);
#if !USE_SIM_PLANT
    DL_ADC12_enableConversions(ADC12_0_INST);
#endif
    DL_TimerG_startCounter(PWM_0_INST);
    NVIC_ClearPendingIRQ(UART_0_INST_INT_IRQN);
    NVIC_EnableIRQ(UART_0_INST_INT_IRQN);
    NVIC_EnableIRQ(TIMER_0_INST_INT_IRQN);
    DL_TimerG_startCounter(TIMER_0_INST);
    for (;;) {
        ptp1_poll(&g_ptp);   /* 处理命令、发送遥测（阻塞发送只在主循环中进行） */
    }
}

void UART_0_INST_IRQHandler(void)
{
    switch (DL_UART_Main_getPendingInterrupt(UART_0_INST)) {
    case DL_UART_MAIN_IIDX_RX:
        ptp1_feed(&g_ptp, (char)DL_UART_Main_receiveData(UART_0_INST));
        break;
    default:
        break;
    }
}

void TIMER_0_INST_IRQHandler(void)
{
    switch (DL_TimerG_getPendingInterrupt(TIMER_0_INST)) {
    case DL_TIMER_IIDX_ZERO: {
        float y, u;
        g_ms += CONTROL_DT_MS;
        y = read_measurement();
        u = ptp1_control_step(&g_ptp, y);
        write_output(u);
        break;
    }
    default:
        break;
    }
}
