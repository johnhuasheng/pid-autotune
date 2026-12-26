/* 构建检查用：用最小的 HAL 替身编译 stm32_ptp1_glue.c（不链接、不上板），
 * 确认接入层与可移植核心的接口、类型在 Cortex-M4F 上能通过编译。真实工程请直接使用 stm32_ptp1_glue.c。 */
#include <stdint.h>
#define PTP1_GLUE_CHECK 1
typedef struct { int dummy; } UART_HandleTypeDef;
typedef struct { int dummy; } TIM_HandleTypeDef;
static int HAL_UART_Transmit(UART_HandleTypeDef *h, uint8_t *d, uint16_t n, uint32_t t) { (void)h; (void)d; (void)n; (void)t; return 0; }
static int HAL_UART_Receive_IT(UART_HandleTypeDef *h, uint8_t *d, uint16_t n) { (void)h; (void)d; (void)n; return 0; }
static int HAL_TIM_Base_Start_IT(TIM_HandleTypeDef *h) { (void)h; return 0; }
static inline void __disable_irq(void) { __asm volatile ("cpsid i"); }
static inline void __enable_irq(void) { __asm volatile ("cpsie i"); }
#include "stm32_ptp1_glue.c"
