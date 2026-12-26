/* 构建检查用：最小 HAL 替身 + stm32_motor_ptp1.c，在 Cortex-M4F 上编译（不链接、不上板）。
 * 真实工程请直接把 stm32_motor_ptp1.c 加入 CubeIDE 工程。 */
#include <stdint.h>
#define PTP1_GLUE_CHECK 1
typedef struct { uint32_t cnt, ccr, arr; } TIM_HandleTypeDef;
typedef struct { int id; } UART_HandleTypeDef;
typedef struct { int pins; } GPIO_TypeDef;
#define GPIO_PIN_RESET 0
#define GPIO_PIN_SET 1
#define TIM_CHANNEL_ALL 0x3Cu
#define __HAL_TIM_GET_COUNTER(h) ((h)->cnt)
#define __HAL_TIM_GET_AUTORELOAD(h) ((h)->arr)
#define __HAL_TIM_SET_COMPARE(h, ch, v) do { (void)(ch); (h)->ccr = (v); } while (0)
static int HAL_UART_Transmit(UART_HandleTypeDef *h, uint8_t *d, uint16_t n, uint32_t t) { (void)h; (void)d; (void)n; (void)t; return 0; }
static int HAL_UART_Receive_IT(UART_HandleTypeDef *h, uint8_t *d, uint16_t n) { (void)h; (void)d; (void)n; return 0; }
static int HAL_TIM_Base_Start_IT(TIM_HandleTypeDef *h) { (void)h; return 0; }
static int HAL_TIM_PWM_Start(TIM_HandleTypeDef *h, uint32_t c) { (void)h; (void)c; return 0; }
static int HAL_TIM_Encoder_Start(TIM_HandleTypeDef *h, uint32_t c) { (void)h; (void)c; return 0; }
static void HAL_GPIO_WritePin(GPIO_TypeDef *p, uint16_t pin, int st) { (void)p; (void)pin; (void)st; }
static inline void __disable_irq(void) { __asm volatile ("cpsid i"); }
static inline void __enable_irq(void) { __asm volatile ("cpsie i"); }
#include "stm32_motor_ptp1.c"
