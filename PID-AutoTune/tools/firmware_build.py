"""固件构建检查：用本机已有的工具链真正编译各平台固件，并把结果写入 reports/firmware_build_latest.md。

- host：MSVC 编译 firmware/common + host_test → ptp1_host.exe（可运行，用于端到端测试真实 C 代码）
- mspm0：SysConfig CLI 生成外设配置 → TI Clang 编译 + 链接 → .out（LP-MSPM0G3507）
- arduino-uno / arduino-esp32：arduino-cli 编译
- stm32-core：TI Clang 以 Cortex-M4F 编译可移植核心（检查可移植性；HAL 接入层需在 CubeIDE 工程中编译）
每一项找不到工具链时标记“跳过”，不会伪装成通过。用法：python tools/firmware_build.py [--skip-esp32]
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FW = ROOT / "firmware"
COMMON = FW / "common"
BUILD = Path(os.environ.get("PIDTUNE_FW_BUILD", Path(tempfile.gettempdir()) / "pidtune_fw_build"))
TI = Path(os.environ.get("TI_ROOT", "C:/ti"))
ARDUINO_CLI = Path(os.environ.get("ARDUINO_CLI", Path.home() / "AppData/Local/Programs/Arduino IDE/resources/app/lib/backend/resources/arduino-cli.exe"))


def run(cmd, cwd=None, timeout=900, shell=False):
    t0 = time.time()
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, shell=shell)
    return p.returncode, (p.stdout or "") + (p.stderr or ""), round(time.time() - t0, 1)


def newest(pattern_dir: Path, prefix: str):
    cands = sorted([p for p in pattern_dir.glob(prefix + "*") if p.is_dir()], reverse=True)
    return cands[0] if cands else None


def sync_arduino():
    sk = FW / "arduino" / "pid_autotune_ptp1"
    for f in ("pid_ctl.c", "pid_ctl.h", "ptp1.c", "ptp1.h"):
        shutil.copy2(COMMON / f, sk / f)
    return sk


def build_host():
    bat = FW / "host_test" / "build_host.bat"
    if not bat.exists():
        return {"target": "host", "status": "跳过", "detail": "缺少 build_host.bat"}
    code, out, sec = run(["cmd", "/c", str(bat)])
    exe = FW / "host_test" / "build" / "ptp1_host.exe"
    exes = [FW / "host_test" / "build" / n for n in ("ptp1_host.exe", "stm32_motor_speed_host.exe", "stm32_motor_pos_host.exe")]
    ok = code == 0 and all(e.exists() for e in exes)
    return {"target": "主机版固件（MSVC，可运行：C 核心 + STM32 电机固件速度/位置）", "status": "通过" if ok else "失败", "seconds": sec,
            "artifact": "、".join(e.name for e in exes) if ok else None, "log_tail": out[-1500:] if not ok else ""}


def build_mspm0():
    sdk = newest(TI, "mspm0_sdk_")
    syscfg = newest(TI, "sysconfig_")
    clang = newest(TI, "ti_cgt_arm_llvm_")
    if not (sdk and syscfg and clang):
        return {"target": "mspm0g3507", "status": "跳过", "detail": "未找到 MSPM0 SDK / SysConfig / TI Clang"}
    src = FW / "mspm0" / "pid_autotune_mspm0g3507"
    out = BUILD / "mspm0"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    log = []
    code, o, _ = run([str(syscfg / "sysconfig_cli.bat"), "--compiler", "ticlang", "--product", str(sdk / ".metadata/product.json"),
                      "--output", str(out), str(src / "pid_autotune.syscfg")], shell=False)
    log.append(o)
    if code != 0:
        return {"target": "mspm0g3507", "status": "失败", "detail": "SysConfig 生成失败", "log_tail": o[-2000:]}
    cc = str(clang / "bin" / "tiarmclang.exe")
    cflags = ["-I" + str(src), "-I" + str(out), "@" + str(out / "device.opt"), "-I" + str(sdk / "source/third_party/CMSIS/Core/Include"),
              "-I" + str(sdk / "source"), "-O2", "-gdwarf-3", "-mcpu=cortex-m0plus", "-march=thumbv6m", "-mfloat-abi=soft", "-mthumb", "-Wall"]
    sources = [src / "main.c", COMMON / "pid_ctl.c", COMMON / "ptp1.c", out / "ti_msp_dl_config.c",
               sdk / "source/ti/devices/msp/m0p/startup_system_files/ticlang/startup_mspm0g350x_ticlang.c"]
    objs = []
    t0 = time.time()
    for s in sources:
        obj = out / (s.stem + ".obj")
        code, o, _ = run([cc, *cflags, "-c", str(s), "-o", str(obj)])
        log.append(o)
        if code != 0:
            return {"target": "mspm0g3507", "status": "失败", "detail": f"编译 {s.name} 失败", "log_tail": o[-2500:]}
        objs.append(str(obj))
    exe = out / "pid_autotune_mspm0g3507.out"
    lflags = ["-mcpu=cortex-m0plus", "-march=thumbv6m", "-mfloat-abi=soft", "-mthumb", "-Wl,-m," + str(out / "pid_autotune.map"),
              "-Wl,--rom_model", "-Wl,--warn_sections", "-L" + str(sdk / "source"), "-L" + str(out), "-L" + str(clang / "lib"),
              "-Wl,-l" + str(out / "device.cmd.genlibs"), str(out / "device_linker.cmd"), "-Wl,-llibc.a"]
    code, o, _ = run([cc, *objs, *lflags, "-o", str(exe)])
    log.append(o)
    if code != 0 or not exe.exists():
        return {"target": "mspm0g3507", "status": "失败", "detail": "链接失败", "log_tail": o[-2500:]}
    size = _map_usage(out / "pid_autotune.map")
    warnings = [line for line in "\n".join(log).splitlines() if "warning" in line.lower() and ("main.c" in line or "ptp1" in line or "pid_ctl" in line)]
    return {"target": "mspm0g3507（LP-MSPM0G3507）", "status": "通过", "seconds": round(time.time() - t0, 1), "artifact": str(exe),
            "memory": size, "own_code_warnings": warnings[:10],
            "toolchain": f"{sdk.name} / {syscfg.name} / {clang.name}"}


def _map_usage(mp: Path):
    try:
        text = mp.read_text(errors="replace")
    except OSError:
        return None
    out = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0] in ("FLASH", "SRAM"):
            try:
                out[parts[0]] = {"length": int(parts[2], 16), "used": int(parts[3], 16)}
            except ValueError:
                pass
    return out or None


def build_arduino(fqbn, label):
    if not ARDUINO_CLI.exists():
        return {"target": label, "status": "跳过", "detail": "未找到 arduino-cli"}
    sk = sync_arduino()
    code, out, sec = run([str(ARDUINO_CLI), "compile", "--fqbn", fqbn, "--build-path", str(BUILD / fqbn.replace(":", "_")),
                          "--warnings", "all" if "avr" in fqbn else "default", str(sk)], timeout=1800)
    if code != 0:
        return {"target": label, "status": "失败", "seconds": sec, "log_tail": out[-2500:]}
    mem = [l for l in out.splitlines() if l.startswith("Sketch uses") or l.startswith("Global variables")]
    own = [l for l in out.splitlines() if "warning" in l.lower() and any(k in l for k in ("pid_ctl", "ptp1", "pid_autotune_ptp1.ino"))]
    return {"target": label, "status": "通过", "seconds": sec, "memory": mem, "own_code_warnings": own[:10]}


def build_stm32_core():
    clang = newest(TI, "ti_cgt_arm_llvm_")
    if not clang:
        return {"target": "stm32-core", "status": "跳过", "detail": "未找到 ARM 编译器"}
    out = BUILD / "stm32core"
    out.mkdir(parents=True, exist_ok=True)
    cc = str(clang / "bin" / "tiarmclang.exe")
    for s in (COMMON / "pid_ctl.c", COMMON / "ptp1.c", FW / "stm32" / "stm32_ptp1_glue_check.c", FW / "stm32" / "stm32_motor_check.c"):
        code, o, _ = run([cc, "-mcpu=cortex-m4", "-mfloat-abi=hard", "-mfpu=fpv4-sp-d16", "-mthumb", "-O2", "-Wall", "-Wextra",
                          "-I" + str(COMMON), "-c", str(s), "-o", str(out / (s.stem + ".obj"))])
        if code != 0:
            return {"target": "stm32-core（Cortex-M4F）", "status": "失败", "log_tail": o[-2000:]}
    return {"target": "STM32（Cortex-M4F）：C 核心 + 通用接入层 + 电机固件", "status": "通过",
            "detail": "以最小 HAL 替身编译（不链接）；电机固件另在电脑上以电机/编码器模型运行测试。真实 HAL 工程本机未编译（无 arm-none-eabi-gcc 与 HAL 库）"}


def build_keil_jiangxie():
    uv4 = Path(os.environ.get("KEIL_UV4", "C:/Keil_v5/UV4/UV4.exe"))
    proj = FW / "jiangxie_f103_ptp1" / "Project.uvprojx"
    if not uv4.exists():
        return {"target": "江协套件 STM32F103（Keil）", "status": "跳过", "detail": "未找到 Keil UV4"}
    log = proj.parent / "build_log.txt"
    if log.exists():
        log.unlink()
    code, out, sec = run([str(uv4), "-b", str(proj), "-j0", "-o", str(log)], timeout=600)
    text = log.read_text(encoding="gbk", errors="replace") if log.exists() else out
    ok = "0 Error(s)" in text
    size = next((l.strip() for l in text.splitlines() if "Program Size" in l), "")
    warn = next((l.strip() for l in text.splitlines() if "Error(s)" in l), "")
    return {"target": "江协 PID 套件 STM32F103C8（Keil ARMCC 5.06，firmware/jiangxie_f103_ptp1）", "status": "通过" if ok else "失败",
            "seconds": sec, "memory": [size, warn] if ok else None, "log_tail": "" if ok else text[-2000:]}


def main():
    skip_esp32 = "--skip-esp32" in sys.argv
    results = [build_host(), build_mspm0(), build_arduino("arduino:avr:uno", "Arduino UNO（AVR）")]
    if not skip_esp32:
        results.append(build_arduino("esp32:esp32:esp32", "ESP32 Dev Module"))
    results.append(build_stm32_core())
    results.append(build_keil_jiangxie())
    rep = ROOT / "reports"
    rep.mkdir(exist_ok=True)
    (rep / "firmware_build_latest.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    lines = [f"# 固件构建检查（{time.strftime('%Y-%m-%d %H:%M')}）", "",
             "只表示能在本机工具链上编译/链接通过；**没有烧录到实物、没有在开发板上运行**。主机版 ptp1_host.exe 会被测试用例真正运行。", "",
             "| 目标 | 结果 | 耗时s | 资源/产物 | 本项目代码警告 |", "|---|---|---|---|---|"]
    for r in results:
        mem = r.get("memory")
        if isinstance(mem, dict):
            mem = "；".join(f"{k} {v['used']}/{v['length']} 字节" for k, v in mem.items())
        elif isinstance(mem, list):
            mem = "；".join(mem)
        lines.append(f"| {r['target']} | {r['status']} | {r.get('seconds', '—')} | {mem or r.get('artifact') or r.get('detail', '')} | "
                     f"{len(r.get('own_code_warnings') or [])} |")
    (rep / "firmware_build_latest.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    for r in results:
        print(r["target"], r["status"], r.get("detail", ""), (r.get("log_tail") or "")[-800:])
    return results


if __name__ == "__main__":
    main()
