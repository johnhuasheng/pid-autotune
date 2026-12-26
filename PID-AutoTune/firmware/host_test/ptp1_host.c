/* 主机版固件：把 firmware/common 的同一份 C 代码编译成 Windows 程序，通过 stdin/stdout 说 PTP-1。
 * 用途：在没有开发板时，对“真正会烧进单片机的 C 代码”做端到端测试（协议、读回、遥测、整定）。
 * 被控对象与 Arduino 固件的 USE_SIM_PLANT 相同（一阶，K=100/255，τ=0.5s，dt=10ms，输出 0~255）。
 *
 *   ptp1_host proto [time_scale]     时间按 time_scale 倍速推进（默认 50）
 *   ptp1_host pid kp ki kd dt omin omax dir dtau bias rate b   从 stdin 读 "sp y"，逐行输出 u（与上位机控制器比对）
 *   ptp1_host fmt                     从 stdin 读数字，输出 ptp1_fmt_float 结果
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "../common/pid_ctl.h"
#include "../common/ptp1.h"

static pidctl_t pid;
static ptp1_t ptp;
static volatile uint32_t sim_ms = 0;
static CRITICAL_SECTION cs;

static void host_write(const char *s) { fputs(s, stdout); fflush(stdout); }
static uint32_t host_millis(void) { return sim_ms; }
static void host_lock(void) { EnterCriticalSection(&cs); }
static void host_unlock(void) { LeaveCriticalSection(&cs); }

static DWORD WINAPI reader(LPVOID arg)
{
    int c;
    (void)arg;
    while ((c = getchar()) != EOF) {
        if (c == '\r') continue;
        host_lock();
        ptp1_feed(&ptp, (char)c);
        host_unlock();
    }
    ExitProcess(0);
    return 0;
}

static int run_proto(double scale)
{
    const float dt = 0.01f, K = 100.0f / 255.0f, ALPHA = 0.0198013267f;
    float y = 0.0f;
    LARGE_INTEGER freq, t0, now;
    long long tick = 0;
    InitializeCriticalSection(&cs);
    pidctl_init(&pid, 1.0f, 0.5f, 0.0f, dt, 0.0f, 255.0f, 1.0f, 0.02f, 0.0f);
    ptp1_init(&ptp, &pid, host_write, host_millis, "host-c-firmware", 0.0f, 10, 1);
    ptp.lock = host_lock; ptp.unlock = host_unlock;
    CreateThread(NULL, 0, reader, NULL, 0, NULL);
    QueryPerformanceFrequency(&freq);
    QueryPerformanceCounter(&t0);
    for (;;) {
        double due = (double)tick * dt / scale;
        QueryPerformanceCounter(&now);
        double el = (double)(now.QuadPart - t0.QuadPart) / (double)freq.QuadPart;
        if (el < due) {
            host_lock(); ptp1_poll(&ptp); host_unlock();
            if (due - el > 0.002) Sleep(1); else Sleep(0);
            continue;
        }
        host_lock();
        {
            float u = ptp1_control_step(&ptp, y);
            y += ALPHA * (K * u - y);
        }
        sim_ms = (uint32_t)((tick + 1) * 10);
        host_unlock();
        tick++;
        host_lock(); ptp1_poll(&ptp); host_unlock();
    }
}

static int run_pid(int argc, char **argv)
{
    float sp, y;
    if (argc < 14) { fprintf(stderr, "args\n"); return 2; }
    pidctl_init(&pid, (float)atof(argv[2]), (float)atof(argv[3]), (float)atof(argv[4]), (float)atof(argv[5]),
                (float)atof(argv[6]), (float)atof(argv[7]), (float)atof(argv[8]), (float)atof(argv[9]), (float)atof(argv[10]));
    pid.rate_limit = (float)atof(argv[11]);
    pid.sp_weight = (float)atof(argv[12]);
    (void)argv[13];
    while (scanf("%f %f", &sp, &y) == 2) printf("%.9g\n", pidctl_update(&pid, sp, y));
    return 0;
}

static int run_fmt(void)
{
    char line[64], out[24];
    while (fgets(line, sizeof line, stdin)) {
        float v = (float)atof(line);
        ptp1_fmt_float(out, v);
        printf("%.9g %s\n", v, out);
    }
    return 0;
}

int main(int argc, char **argv)
{
    if (argc >= 2 && strcmp(argv[1], "pid") == 0) return run_pid(argc, argv);
    if (argc >= 2 && strcmp(argv[1], "fmt") == 0) return run_fmt();
    return run_proto(argc >= 3 ? atof(argv[2]) : 50.0);
}
