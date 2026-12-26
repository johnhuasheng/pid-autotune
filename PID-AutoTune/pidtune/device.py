"""设备适配：PTP-1 文本串口协议、llm-pid-tuner 兼容协议、只读监视、虚拟设备（协议模拟）、设备在环实验与整定。

协议 PTP-1（每行一条，\\n 结尾，ASCII）：
  主机→设备： HELLO | PID <seq> <kp> <ki> <kd> | SP <seq> <value> | RUN <seq> | STOP <seq> | GET <seq>
              OUT <seq> <u>（仅 STOP 状态：手动输出，用于设备开环阶跃辨识）
  设备→主机： INFO PTP-1 <名称> CAP=PID,SP,RUN,STOP,GET,OUT
              ACK <seq> <命令> <设备毫秒>      ERR <seq> <原因>
              PIDV <seq> <kp> <ki> <kd> <设定值> <运行0/1>     （GET 的读回）
              D <帧序号> <设备毫秒> <设定值> <测量值> <输出>
写参数流程：PID → 等 ACK → GET 读回比对（设备声明 CAP 含 GET 时）。读回不一致即停止，绝不当作写入成功。
设备固件内运行 PID（与本软件同一算法，见 firmware/），主机只在两次实验之间改参数；实时闭环、限幅、急停在设备端。
主机侧另有：ACK 超时、数据超时（断连）、旧帧拒绝（早于 RUN 的帧）、测量越界即 STOP。

llm-pid-tuner 兼容协议（参考项目 firmware.cpp）：遥测 `timestamp_ms,setpoint,input,pwm,error,p,i,d`，
命令 `SET P:x I:y D:z`、`SETPOINT:v`。它没有 STOP/RUN 命令：主机无法让执行器停机，安全只能依赖固件自身限幅，
因此使用前必须显式确认；遥测里的 p/i/d 列用于读回校验（固件只打印 3 位小数，校验精度受限）。

没有接入实物时只能用 VirtualTransport 做协议模拟测试；虚拟设备的数据来自仿真模型，记录标注 source=virtual_device。
"""
from __future__ import annotations

import math
import queue
import random
import re
import threading
import time
from collections import deque
from typing import Optional

from .controller import PIDController
from .metrics import compute_metrics
from .plants import Plant
from .sim import controller_config_from_case

PROTOCOL = "PTP-1"
LOG_MAX = 3000


class DeviceError(Exception):
    pass


# ------------------------------------------------------------------ 帧解析
def parse_ptp1(line: str):
    if not line or not line.startswith("D "):
        return None
    try:
        _, fr, dev_ms, sp, y, u = line.split()[:6]
        return {"frame": int(fr), "device_ms": int(dev_ms), "setpoint": float(sp), "y": float(y), "u": float(u)}
    except ValueError:
        return None


def parse_legacy(line: str):
    """llm-pid-tuner 格式：timestamp_ms,setpoint,input,pwm[,error,p,i,d]"""
    if not line or line.startswith("#"):
        return None
    parts = line.split(",")
    if len(parts) < 4:
        return None
    try:
        vals = [float(x) for x in parts]
    except ValueError:
        return None
    if vals[0] < 0 or vals[0] != int(vals[0]):
        return None  # 第一列不是毫秒时间戳：不是该格式（避免把普通数值流误判为参考固件格式）
    out = {"device_ms": int(vals[0]), "setpoint": vals[1], "y": vals[2], "u": vals[3]}
    if len(vals) >= 8:
        out.update({"kp": vals[5], "ki": vals[6], "kd": vals[7]})
    return out


def parse_numeric(line: str):
    """通用数值行：逗号/分号/制表符/空格分隔的若干数字（设备自定义打印格式）。"""
    if not line:
        return None
    import re as _re
    parts = [x for x in _re.split(r"[,;\t ]+", line.strip()) if x]
    if not parts:
        return None
    try:
        vals = [float(x) for x in parts]
    except ValueError:
        return None
    if not all(math.isfinite(v) for v in vals):
        return None
    return vals


def parse_any(line: str):
    f = parse_ptp1(line)
    if f:
        f["format"] = "ptp1"
        return f
    f = parse_legacy(line)
    if f:
        f["format"] = "llm-pid-tuner"
    return f


# ------------------------------------------------------------------ 传输层
class SerialTransport:
    kind = "serial_device"

    def __init__(self, port: str, baud: int = 115200, dtr: bool = False, rts: bool = False):
        self.port, self.baud = port, baud
        self.dtr, self.rts = dtr, rts
        self.ser = None

    def open(self):
        try:
            import serial  # pyserial
        except ImportError as exc:
            raise DeviceError("未安装 pyserial：pip install pyserial") from exc
        try:
            ser = serial.Serial()
            ser.port, ser.baudrate, ser.timeout = self.port, self.baud, 0.05
            # 打开前设为不置位：常见 STM32 串口助手的默认做法，避免触发一键下载/复位电路
            ser.dtr = self.dtr
            ser.rts = self.rts
            ser.open()
            self.ser = ser
        except Exception as exc:  # noqa: BLE001
            raise DeviceError(f"打不开串口 {self.port}：{exc}") from exc

    def close(self):
        if self.ser:
            try:
                self.ser.close()
            finally:
                self.ser = None

    @property
    def is_open(self):
        return bool(self.ser and self.ser.is_open)

    def write_line(self, text: str):
        if not self.is_open:
            raise DeviceError("串口未打开")
        self.ser.write((text + "\n").encode("ascii"))

    def read_line(self, timeout: float) -> Optional[str]:
        end = time.time() + timeout
        buf = b""
        while time.time() < end:
            chunk = self.ser.readline()
            if chunk:
                buf += chunk
                if buf.endswith(b"\n"):
                    return buf.decode("ascii", errors="replace").strip()
        return buf.decode("ascii", errors="replace").strip() or None


class ProcessTransport:
    """通过子进程 stdin/stdout 与“主机版固件”（firmware/host_test 编译出的 ptp1_host.exe）通信。
    运行的是将来烧进单片机的同一份 C 代码，对象为固件内置的仿真对象。"""
    kind = "host_c_firmware"

    def __init__(self, exe: str, time_scale: float = 50.0):
        from pathlib import Path as _P
        self.exe, self.time_scale = str(_P(exe).resolve()), time_scale
        self.proc = None
        self.q: "queue.Queue[str]" = queue.Queue()

    def open(self):
        import subprocess
        self.proc = subprocess.Popen([self.exe, "proto", str(self.time_scale)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, bufsize=0)

        proc = self.proc

        def pump():
            try:
                for raw in proc.stdout:
                    self.q.put(raw.decode("ascii", errors="replace").strip())
            except (ValueError, OSError):
                pass  # 进程被关闭
        threading.Thread(target=pump, daemon=True).start()

    def close(self):
        if self.proc:
            try:
                self.proc.kill()
                self.proc.wait(timeout=2)
                for f in (self.proc.stdin, self.proc.stdout):
                    try:
                        f.close()
                    except OSError:
                        pass
            finally:
                self.proc = None

    @property
    def is_open(self):
        return self.proc is not None and self.proc.poll() is None

    def write_line(self, text: str):
        if not self.is_open:
            raise DeviceError("主机版固件进程未运行")
        self.proc.stdin.write((text + chr(10)).encode("ascii"))
        self.proc.stdin.flush()

    def read_line(self, timeout: float):
        try:
            return self.q.get(timeout=timeout)
        except queue.Empty:
            return None


def list_serial_ports():
    try:
        from serial.tools import list_ports
    except ImportError:
        return {"available": False, "ports": [], "reason": "未安装 pyserial"}
    return {"available": True, "ports": [{"device": p.device, "description": p.description, "hwid": p.hwid} for p in list_ports.comports()]}


class VirtualTransport:
    """虚拟设备：后台线程按设备节拍运行仿真对象 + 固件同款 PID。

    personality='ptp1'  模拟本软件固件（PTP-1）；
    personality='legacy' 模拟 llm-pid-tuner 参考固件的串口格式；
    corrupt_pid=True 模拟“收到参数却存错”的固件，用于验证读回校验。
    """
    kind = "virtual_device"

    def __init__(self, case: dict, time_scale: float = 50.0, seed: int = 0, drop_rate: float = 0.0,
                 ack_delay_s: float = 0.0, fail_after_s: Optional[float] = None, personality: str = "ptp1",
                 corrupt_pid: bool = False, report_every: int = 1):
        self.case = case
        self.time_scale = time_scale
        self.rng = random.Random(seed)
        self.drop_rate = drop_rate
        self.ack_delay_s = ack_delay_s
        self.fail_after_s = fail_after_s
        self.personality = personality
        self.corrupt_pid = corrupt_pid
        self.report_every = max(1, int(report_every))
        self.rx: "queue.Queue[str]" = queue.Queue()
        self.cmd: "queue.Queue[str]" = queue.Queue()
        self._stop = threading.Event()
        self.thread = None

    def open(self):
        self._stop.clear()
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def close(self):
        self._stop.set()
        if self.thread:
            self.thread.join(timeout=2)

    @property
    def is_open(self):
        return self.thread is not None and self.thread.is_alive()

    def write_line(self, text: str):
        if not self.is_open:
            raise DeviceError("虚拟设备未运行")
        self.cmd.put(text.strip())

    def read_line(self, timeout: float):
        try:
            return self.rx.get(timeout=timeout)
        except queue.Empty:
            return None

    def _loop(self):
        case = self.case
        dt = case["dt"]
        plant = Plant(case["plant"])
        signal = case.get("signal") or plant.primary_signal()
        state = plant.initial_state(case["initial_y"], case.get("initial_state"))
        cfg = controller_config_from_case(case, case.get("baseline_gains", [0, 0, 0]))
        pid = PIDController(cfg)
        sp = case["initial_y"]
        legacy = self.personality == "legacy"
        running = legacy  # 参考固件上电即闭环运行，没有 RUN/STOP
        lo, hi = cfg.output_limits
        idle_u = min(max(case.get("u_initial", cfg.bias), lo), hi)
        u = idle_u
        manual_u = idle_u
        noise = case.get("measurement_noise_std", 0)
        delay_n = round((case["plant"].get("delay_s", 0) or 0) / dt)
        dq = deque([u] * delay_n)
        frame = 0
        tick = 0
        next_wall = time.time()
        if legacy:
            self.rx.put("# LLM PID Tuner Firmware v1.0 Ready (virtual)")
            self.rx.put("# Format: timestamp_ms,setpoint,input,pwm,error,p,i,d")
        while not self._stop.is_set():
            if self.fail_after_s is not None and tick * dt >= self.fail_after_s:
                return  # 模拟断连：不再发送任何数据
            while True:
                try:
                    line = self.cmd.get_nowait()
                except queue.Empty:
                    break
                if self.ack_delay_s:
                    time.sleep(self.ack_delay_s / self.time_scale)
                now_ms = int(round(tick * dt * 1000))
                if legacy:
                    sp, running = self._legacy_command(line, pid, sp, running)
                    continue
                parts = line.split()
                if not parts:
                    continue
                c = parts[0].upper()
                if c == "HELLO":
                    self.rx.put(f"INFO {PROTOCOL} virtual-device CAP=PID,SP,RUN,STOP,GET,OUT DT_MS={int(round(dt * 1000))} REPORT_EVERY={self.report_every} SIMULATED=1")
                    continue
                seq = parts[1] if len(parts) > 1 else "0"
                try:
                    if c == "PID":
                        kp, ki, kd = (float(x) for x in parts[2:5])
                        if min(kp, ki, kd) < 0 or not all(math.isfinite(x) for x in (kp, ki, kd)):
                            raise ValueError
                        if self.corrupt_pid:
                            kp *= 0.5
                        pid.set_gains(kp, ki, kd)
                        self.rx.put(f"ACK {seq} PID {now_ms}")
                    elif c == "SP":
                        sp = float(parts[2])
                        self.rx.put(f"ACK {seq} SP {now_ms}")
                    elif c == "RUN":
                        running = True
                        pid.reset()
                        self.rx.put(f"ACK {seq} RUN {now_ms}")
                    elif c == "STOP":
                        running = False
                        manual_u = idle_u
                        self.rx.put(f"ACK {seq} STOP {now_ms}")
                    elif c == "OUT":
                        v = float(parts[2])
                        if not math.isfinite(v):
                            raise ValueError
                        if running:
                            self.rx.put(f"ERR {seq} running")
                        else:
                            manual_u = min(max(v, lo), hi)
                            self.rx.put(f"ACK {seq} OUT {now_ms}")
                    elif c == "GET":
                        self.rx.put(f"PIDV {seq} {pid.kp:.9g} {pid.ki:.9g} {pid.kd:.9g} {sp:.9g} {int(running)}")
                    else:
                        self.rx.put(f"ERR {seq} unknown_command")
                except (ValueError, IndexError):
                    self.rx.put(f"ERR {seq} bad_arguments")
            y = plant.outputs(state)[signal]
            ym = y + self.rng.gauss(0, noise)
            u = pid.update(sp, ym)[0] if running else (idle_u if legacy else manual_u)
            if tick % self.report_every == 0 and self.rng.random() >= self.drop_rate:
                ms = int(round(tick * dt * 1000))
                if legacy:
                    self.rx.put(f"{ms},{sp:.2f},{ym:.4f},{u:.4f},{sp - ym:.4f},{pid.kp:.3f},{pid.ki:.3f},{pid.kd:.3f}")
                else:
                    self.rx.put(f"D {frame} {ms} {sp:.6g} {ym:.6g} {u:.6g}")
            frame += 1
            applied = u
            if delay_n:
                dq.append(u)
                applied = dq.popleft()
            state = plant.step(state, applied, dt, 0.0)
            if any(not math.isfinite(x) for x in state):
                state = plant.initial_state(case["initial_y"])
            tick += 1
            next_wall += dt / self.time_scale
            sleep = next_wall - time.time()
            if sleep > 0:
                time.sleep(sleep)

    def _legacy_command(self, line, pid, sp, running):
        cmd = line.strip()
        up = cmd.upper()
        if up.startswith("SETPOINT"):
            m = re.search(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", cmd.split(":", 1)[-1])
            if m:
                sp = float(m.group(0))
                self.rx.put(f"# Setpoint Updated: {sp:.2f}")
            else:
                self.rx.put("# ERROR: SETPOINT format invalid")
        elif up.startswith("SET ") or up.startswith("PID"):
            body = cmd[4:] if up.startswith("SET ") else cmd[3:]
            vals = re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", body)
            if len(vals) >= 3:
                kp, ki, kd = (float(v) for v in vals[:3])
                if min(kp, ki, kd) >= 0:
                    pid.set_gains(kp, ki, kd)
                    self.rx.put(f"# PID Updated: P={kp:.3f} I={ki:.3f} D={kd:.3f}")
                else:
                    self.rx.put("# ERROR: PID params rejected (out of valid range)")
            else:
                self.rx.put("# ERROR: PID format invalid")
        elif up == "RESET":
            pid.reset()
            self.rx.put("# System Reset")
        return sp, running


# ------------------------------------------------------------------ PTP-1 会话
class DeviceSession:
    protocol = "ptp1"

    def __init__(self, transport, ack_timeout_s: float = 1.0, data_timeout_s: float = 1.0):
        self.t = transport
        self.ack_timeout = ack_timeout_s
        self.data_timeout = data_timeout_s
        self.seq = 0
        self.info = None
        self.capabilities = set()
        self.lock = threading.Lock()
        self.pending_frames = []
        self.log = deque(maxlen=LOG_MAX)
        self.last_ack_dev_ms = None
        self.last_readback = None

    @property
    def source(self):
        return getattr(self.t, "kind", "device")

    def _log(self, direction, text):
        self.log.append({"t": round(time.time(), 3), direction: text})

    def connect(self):
        self.t.open()
        self.t.write_line("HELLO")
        self._log("tx", "HELLO")
        end = time.time() + max(self.ack_timeout, 2.0)
        while time.time() < end:
            line = self.t.read_line(0.2)
            if line and line.startswith("INFO"):
                self._log("rx", line)
                self.info = line
                if PROTOCOL not in line:
                    self.t.close()
                    raise DeviceError(f"设备协议不是 {PROTOCOL}：{line}")
                m = re.search(r"CAP=([A-Z,]+)", line)
                self.capabilities = set(m.group(1).split(",")) if m else set()
                return line
        self.t.close()
        raise DeviceError("设备未响应 HELLO（检查端口、波特率和固件协议；若是 llm-pid-tuner 固件请选兼容协议）")

    def close(self):
        try:
            if self.t.is_open:
                self._send("STOP", wait=False)
        except Exception:  # noqa: BLE001
            pass
        self.t.close()

    def _send(self, cmd, *args, wait=True, expect="ACK"):
        self.seq += 1
        seq = self.seq
        text = " ".join([cmd, str(seq)] + [f"{a:.9g}" if isinstance(a, float) else str(a) for a in args])
        self.t.write_line(text)
        self._log("tx", text)
        if not wait:
            return None
        end = time.time() + self.ack_timeout
        while time.time() < end:
            line = self.t.read_line(0.05)
            if not line:
                continue
            if line.startswith("D "):
                self.pending_frames.append((time.time(), line))
                continue
            self._log("rx", line)
            parts = line.split()
            if parts[0] == expect and len(parts) >= 2 and parts[1] == str(seq):
                if expect == "ACK":
                    self.last_ack_dev_ms = int(parts[3]) if len(parts) >= 4 and parts[3].lstrip("-").isdigit() else None
                return line
            if parts[0] == "ERR" and len(parts) >= 2 and parts[1] == str(seq):
                raise DeviceError(f"设备拒绝命令 {text}：{line}")
        raise DeviceError(f"命令 {text} 在 {self.ack_timeout}s 内没有收到 {expect}，写入状态未知，已停止")

    def read_back(self):
        line = self._send("GET", expect="PIDV")
        p = line.split()
        self.last_readback = {"kp": float(p[2]), "ki": float(p[3]), "kd": float(p[4]), "setpoint": float(p[5]), "running": p[6] == "1"}
        return self.last_readback

    def set_pid(self, kp, ki, kd):
        ack = self._send("PID", float(kp), float(ki), float(kd))
        if "GET" in self.capabilities:
            rb = self.read_back()
            for name, want in (("kp", kp), ("ki", ki), ("kd", kd)):
                got = rb[name]
                if abs(got - want) > 1e-6 * max(1.0, abs(want)):
                    raise DeviceError(f"读回校验失败：{name} 写入 {want:.9g}，设备读回 {got:.9g}；参数未生效，已停止")
            return {"ack": ack, "readback_verified": True, "readback": rb}
        return {"ack": ack, "readback_verified": False, "note": "设备未声明 GET 能力，未做读回校验"}

    def run_open_loop_step(self, u0: float, u1: float, t_step: float, duration: float, safety: Optional[dict] = None, cancel=None,
                           until=None):
        """设备开环阶跃（辨识用）：STOP 状态下 OUT u0 → t_step 后 OUT u1 → 记录到 duration → STOP。
        需要设备声明 OUT 能力；测量越界、断连会立即 STOP。
        until(rows) 返回非空字符串时提前结束（用于“响应稳定/接近安全边界就停”的自适应时长），原因记在 early_stop。"""
        if "OUT" not in self.capabilities:
            raise DeviceError("设备固件不支持 OUT（手动输出），无法做开环辨识；请更新到本软件 firmware/ 下的固件")
        safety = safety or {}
        lo_y, hi_y = safety.get("y_min", -math.inf), safety.get("y_max", math.inf)
        status, reason, rows, rejected, early = "completed", None, [], 0, None
        try:
            self._send("STOP")
            self._send("OUT", float(u0))
            out_dev_ms = self.last_ack_dev_ms
            rejected += len(self.pending_frames)
            self.pending_frames.clear()
            t0 = None
            stepped = False
            last_frame, last_rx = -1, time.time()
            while True:
                if cancel and cancel():
                    status, reason = "cancelled", "user_cancelled"
                    break
                if self.pending_frames:
                    _, line = self.pending_frames.pop(0)
                else:
                    line = self.t.read_line(0.05)
                if not line:
                    if time.time() - last_rx > self.data_timeout:
                        status, reason = "aborted", "data_timeout_or_disconnected"
                        break
                    continue
                f = parse_ptp1(line)
                if f is None:
                    continue
                last_rx = time.time()
                if f["frame"] <= last_frame or (out_dev_ms is not None and f["device_ms"] < out_dev_ms):
                    rejected += 1
                    continue
                last_frame = f["frame"]
                if t0 is None:
                    t0 = f["device_ms"]
                t = (f["device_ms"] - t0) / 1000.0
                if not math.isfinite(f["y"]) or not (lo_y <= f["y"] <= hi_y):
                    status, reason = "aborted", "measurement_out_of_safe_range"
                    break
                if not stepped and t >= t_step:
                    self._send("OUT", float(u1))
                    stepped = True
                rows.append({"t": round(t, 6), "u": f["u"], "y": f["y"]})
                if t >= duration:
                    break
                if stepped and until is not None:
                    why = until(rows)
                    if why:
                        early = why
                        break
        except DeviceError as exc:
            status, reason = "aborted", str(exc)
        finally:
            try:
                self._send("STOP")
            except Exception:  # noqa: BLE001
                status = "aborted" if status == "completed" else status
                reason = reason or "stop_not_acknowledged"
        return {"status": status, "stop_reason": reason, "rows": rows, "frames_rejected": rejected, "source": self.source,
                "u0": u0, "u1": u1, "t_step": t_step, "early_stop": early}

    def run_step_experiment(self, case: dict, gains, safety: Optional[dict] = None, cancel=None):
        """设备阶跃实验：写参数（ACK + 读回）→ 设定初值并运行 → step_time 后切换目标 → 记录到 duration → STOP。"""
        safety = safety or {}
        lo_y = safety.get("y_min", -math.inf)
        hi_y = safety.get("y_max", math.inf)
        lo_u, hi_u = case["output_limits"]
        status, reason = "completed", None
        trace = []
        frames_rejected = 0
        write = None
        rest = None
        try:
            self._send("STOP")
            write = self.set_pid(*gains)
            rest = self._wait_rest(case, cancel)
            self._send("SP", float(case["initial_y"]))
            self._send("RUN")
            run_dev_ms = self.last_ack_dev_ms
            frames_rejected += len(self.pending_frames)  # 等待 ACK 期间收到的帧都早于 RUN
            self.pending_frames.clear()
            if run_dev_ms is None:
                while True:  # ACK 不带设备时间：清空已缓冲数据，之后的帧才算本次实验
                    old = self.t.read_line(0.02)
                    if old is None:
                        break
                    if old.startswith("D "):
                        frames_rejected += 1
            t0_dev = None
            stepped = False
            last_frame = -1
            last_dev_ms = -1
            last_rx = time.time()
            while True:
                if cancel and cancel():
                    status, reason = "cancelled", "user_cancelled"
                    break
                if self.pending_frames:
                    host_t, line = self.pending_frames.pop(0)
                else:
                    line = self.t.read_line(0.05)
                    host_t = time.time()
                if not line:
                    if time.time() - last_rx > self.data_timeout:
                        status, reason = "aborted", "data_timeout_or_disconnected"
                        break
                    continue
                f = parse_ptp1(line)
                if f is None:
                    if line and not line.startswith("ACK"):
                        self._log("rx", line)
                    continue
                last_rx = time.time()
                fr, dev_ms = f["frame"], f["device_ms"]
                if fr <= last_frame or dev_ms < last_dev_ms or (run_dev_ms is not None and dev_ms < run_dev_ms):
                    frames_rejected += 1  # 旧帧（早于 RUN）/重复帧/设备时钟回退
                    continue
                last_frame, last_dev_ms = fr, dev_ms
                if t0_dev is None:
                    t0_dev = dev_ms
                t = (dev_ms - t0_dev) / 1000.0
                y, u = f["y"], f["u"]
                if not math.isfinite(y) or not (lo_y <= y <= hi_y):
                    status, reason = "aborted", "measurement_out_of_safe_range"
                    break
                if not stepped and t >= case["step_time"]:
                    self._send("SP", float(case["target"]))
                    stepped = True
                trace.append({"timestamp_s": round(t, 6), "setpoint": f["setpoint"], "measurement_y": y, "plant_y_true": y,
                              "output_u": u, "raw_output_u": u, "saturated": int(u <= lo_u + 1e-9 or u >= hi_u - 1e-9),
                              "host_time": host_t, "device_ms": dev_ms, "frame": fr})
                if t >= case["duration_s"]:
                    break
        except DeviceError as exc:
            status, reason = "aborted", str(exc)
        finally:
            try:
                self._send("STOP")
            except Exception:  # noqa: BLE001
                status = "aborted" if status == "completed" else status
                reason = reason or "stop_not_acknowledged"
        res, trace = self._result(case, gains, status, reason, trace, frames_rejected, write)
        if rest is not None:
            res["pre_run_rest"] = rest
        return res, trace

    def _wait_rest(self, case: dict, cancel=None):
        """运行前静止等待：STOP 后读遥测，直到测量值在一段时间内不再变化（例如电机惯性滑行停下、加热器降温）。
        避免上一次实验的残余状态让本次实验从错误的起点开始（或一开始就猛刹/反转）。
        计时用设备时间：观察窗口 = max(0.2s, 实验时长的 5%)，最长 rest_timeout_s（默认 max(3s, 实验时长的一半)，0 关闭）；
        停止状态下没有遥测的固件直接跳过。"""
        dur = float(case.get("duration_s", 3.0))
        timeout = float(case.get("rest_timeout_s", max(3.0, 0.5 * dur)))
        if timeout <= 0:
            return None
        amp = abs(float(case["target"]) - float(case["initial_y"]))
        q = float((case.get("sensor") or {}).get("quantization") or 0.0)
        band = max(float(case.get("settling_band_abs", 0) or 0), float(case.get("settling_band_fraction", 0.02)) * amp, q)
        win_s = max(0.2, 0.05 * dur, 3 * float(case["dt"]))
        t_start = time.time()
        pts = []  # (device_s, y)
        while True:
            if cancel and cancel():
                break
            if pts and pts[-1][0] - pts[0][0] >= timeout:
                break
            if time.time() - t_start > timeout + 5.0:  # 真实时间兜底（设备时间不走时）
                break
            if self.pending_frames:
                _, line = self.pending_frames.pop(0)
            else:
                line = self.t.read_line(0.05)
            f = parse_ptp1(line) if line else None
            if f is None:
                if not pts and time.time() - t_start > 0.5:
                    return {"rested": None, "note": "停止状态下设备不发遥测，跳过静止等待"}
                continue
            pts.append((f["device_ms"] / 1000.0, f["y"]))
            win = [y for t, y in pts if t >= pts[-1][0] - win_s]
            if pts[-1][0] - pts[0][0] >= win_s and len(win) >= 3 and max(win) - min(win) <= band:
                return {"rested": True, "waited_s": round(pts[-1][0] - pts[0][0], 3), "y": win[-1], "band": band}
        return {"rested": False, "waited_s": round(pts[-1][0] - pts[0][0], 3) if pts else 0.0, "y": pts[-1][1] if pts else None,
                "band": band, "note": f"{timeout:g}s（设备时间）内测量值仍在变化，按原计划开始实验"}

    def _result(self, case, gains, status, reason, trace, frames_rejected, write):
        mcase = dict(case)
        if len(trace) > 2:
            # 遥测可能按 REPORT_EVERY 抽样：积分类指标按实际帧间隔计算
            gaps = sorted(b["timestamp_s"] - a["timestamp_s"] for a, b in zip(trace, trace[1:]))
            mcase["dt"] = gaps[len(gaps) // 2] or case["dt"]
        if trace:  # 设定值切换时刻以设备回报为准
            change = next((r["timestamp_s"] for r in trace if abs(r["setpoint"] - case["target"]) < 1e-6 * max(1, abs(case["target"]))), None)
            if change is not None:
                mcase["step_time"] = change
        result = {"status": status, "stop_reason": reason, "gains": list(gains), "source": self.source, "protocol": self.protocol,
                  "frames": len(trace), "frames_rejected": frames_rejected,
                  "write_confirmation": write,
                  "metrics": compute_metrics(trace, mcase) if status == "completed" else {"valid": False, "reason": reason},
                  "evaluation_signal": "设备回报的测量值（含噪声，非真值）", "device_info": self.info}
        return result, trace


# ------------------------------------------------------------------ llm-pid-tuner 兼容会话
class LegacySession(DeviceSession):
    """兼容参考项目固件。没有 RUN/STOP：实验期间及之后执行器由固件持续控制，异常时只能把设定值改回初值。"""
    protocol = "llm-pid-tuner"
    PRINT_DECIMALS = 3

    def connect(self):
        self.t.open()
        end = time.time() + 3.0
        while time.time() < end:
            line = self.t.read_line(0.2)
            if not line:
                continue
            self._log("rx", line)
            if line.startswith("#"):
                self.info = (self.info + " | " if self.info else "") + line
                continue
            if parse_legacy(line):
                self.info = self.info or "llm-pid-tuner 兼容数据流（未收到启动横幅）"
                self.capabilities = {"PID", "SETPOINT", "READBACK_3DP"}
                return self.info
        self.t.close()
        raise DeviceError("没有收到 llm-pid-tuner 格式的数据（timestamp_ms,setpoint,input,pwm,...）；检查端口、波特率")

    def close(self):
        self.t.close()

    def _write(self, text):
        self.t.write_line(text)
        self._log("tx", text)

    def _wait_frame(self, predicate, timeout, what):
        end = time.time() + timeout
        while time.time() < end:
            line = self.t.read_line(0.05)
            if not line:
                continue
            if line.startswith("#"):
                self._log("rx", line)
                if "ERROR" in line.upper():
                    raise DeviceError(f"设备拒绝{what}：{line}")
                continue
            f = parse_legacy(line)
            if f and predicate(f):
                return f
        raise DeviceError(f"{what}在 {timeout}s 内没有在遥测中确认，写入状态未知，已停止")

    def set_pid(self, kp, ki, kd):
        q = 10 ** -self.PRINT_DECIMALS
        for name, v in (("kp", kp), ("ki", ki), ("kd", kd)):
            if v != 0 and abs(v) < q:
                raise DeviceError(f"{name}={v:.6g} 小于该固件遥测的显示精度 {q}，无法读回确认；请改用 PTP-1 固件或调整增益单位")
        self._write(f"SET P:{kp:.6g} I:{ki:.6g} D:{kd:.6g}")
        tol = q / 2 + 1e-9
        f = self._wait_frame(lambda f: "kp" in f and abs(f["kp"] - kp) <= tol and abs(f["ki"] - ki) <= tol and abs(f["kd"] - kd) <= tol,
                             max(self.ack_timeout, 2.0), "PID 参数")
        self.last_readback = {"kp": f["kp"], "ki": f["ki"], "kd": f["kd"]}
        return {"readback_verified": True, "readback": self.last_readback,
                "note": f"按遥测 p/i/d 列读回，精度 ±{tol:.4g}（固件只打印 {self.PRINT_DECIMALS} 位小数）"}

    def _set_sp(self, v):
        self._write(f"SETPOINT:{v:.6g}")

    def run_step_experiment(self, case: dict, gains, safety: Optional[dict] = None, cancel=None):
        safety = safety or {}
        lo_y = safety.get("y_min", -math.inf)
        hi_y = safety.get("y_max", math.inf)
        lo_u, hi_u = case["output_limits"]
        status, reason, trace, frames_rejected, write = "completed", None, [], 0, None
        sp0, sp1 = float(case["initial_y"]), float(case["target"])
        tol_sp = 0.006 + 1e-6 * abs(sp1)  # 固件设定值打印 2 位小数
        try:
            write = self.set_pid(*gains)
            self._set_sp(sp0)
            first = self._wait_frame(lambda f: abs(f["setpoint"] - sp0) <= tol_sp, max(self.ack_timeout, 2.0), "初始设定值")
            t0_dev = first["device_ms"]
            last_dev = t0_dev - 1
            stepped = False
            last_rx = time.time()
            pending = [first]
            while True:
                if cancel and cancel():
                    status, reason = "cancelled", "user_cancelled"
                    break
                if pending:
                    f = pending.pop(0)
                    host_t = time.time()
                else:
                    line = self.t.read_line(0.05)
                    host_t = time.time()
                    if not line:
                        if time.time() - last_rx > self.data_timeout:
                            status, reason = "aborted", "data_timeout_or_disconnected"
                            break
                        continue
                    if line.startswith("#"):
                        self._log("rx", line)
                        continue
                    f = parse_legacy(line)
                    if f is None:
                        continue
                last_rx = time.time()
                if f["device_ms"] <= last_dev:
                    frames_rejected += 1
                    continue
                if "kp" in f and (abs(f["kp"] - gains[0]) > 0.0006 or abs(f["ki"] - gains[1]) > 0.0006 or abs(f["kd"] - gains[2]) > 0.0006):
                    frames_rejected += 1  # 参数不是本次写入的值：旧帧或被其他程序改写
                    continue
                last_dev = f["device_ms"]
                t = (f["device_ms"] - t0_dev) / 1000.0
                y, u = f["y"], f["u"]
                if not math.isfinite(y) or not (lo_y <= y <= hi_y):
                    status, reason = "aborted", "measurement_out_of_safe_range（该固件无 STOP，已把设定值改回初值）"
                    break
                if not stepped and t >= case["step_time"]:
                    self._set_sp(sp1)
                    stepped = True
                trace.append({"timestamp_s": round(t, 6), "setpoint": f["setpoint"], "measurement_y": y, "plant_y_true": y,
                              "output_u": u, "raw_output_u": u, "saturated": int(u <= lo_u + 1e-9 or u >= hi_u - 1e-9),
                              "host_time": host_t, "device_ms": f["device_ms"]})
                if t >= case["duration_s"]:
                    break
        except DeviceError as exc:
            status, reason = "aborted", str(exc)
        finally:
            try:
                self._set_sp(sp0)  # 没有 STOP：实验结束/异常时把设定值恢复到初值
            except Exception:  # noqa: BLE001
                pass
        res, tr = self._result(case, gains, status, reason, trace, frames_rejected, write)
        res["safety_note"] = "该固件没有 STOP 命令，实验结束后设定值已改回初值，执行器仍由固件闭环控制"
        return res, tr


def monitor(transport, seconds: float = 5.0, max_lines: int = 200000, fmt: str = "auto",
            columns: Optional[dict] = None, period_s: Optional[float] = None):
    """只读监视：不发送任何命令，只解析设备主动上报的数据。

    fmt: auto（PTP-1 或 llm-pid-tuner）/ ptp1 / llm-pid-tuner / numeric（通用数值行，需要 columns 映射，1 起计）。
    numeric 格式没有设备时间戳：给出 period_s 时按“行序号×周期”计时（假设设备按固定周期打印、无丢行），
    否则用主机接收时间（USB 串口按包到达，时间会成簇，只适合粗看）。
    """
    transport.open()
    rows, other, detected = [], [], None
    t_start = time.time()
    try:
        while time.time() - t_start < seconds and len(rows) < max_lines:
            line = transport.read_line(0.1)
            if not line:
                continue
            host_t = time.time() - t_start
            if fmt == "numeric":
                vals = parse_numeric(line)
                if vals is None:
                    other.append(line)
                    continue
                rows.append({"host_t": host_t, "vals": vals})
                continue
            f = parse_ptp1(line) if fmt == "ptp1" else parse_legacy(line) if fmt == "llm-pid-tuner" else parse_any(line)
            if not f:
                other.append(line)
                continue
            f.setdefault("format", fmt)
            detected = detected or f["format"]
            if f["format"] != detected:
                continue
            rows.append(f)
    finally:
        transport.close()
    if not rows:
        hint = ""
        if fmt != "numeric" and sum(1 for l in other if parse_numeric(l)) > 5:
            hint = "；收到的是普通数值行，请把格式选为“通用数值行”并指定各列含义"
        return {"format": None, "rows": 0, "other_lines": other[-20:], "trace": [],
                "note": "没有解析到数据帧（只读模式不会发送任何命令）" + hint}
    trace, rejected = [], 0
    if fmt == "numeric":
        cols = columns or {}
        ncol = max(len(r["vals"]) for r in rows)
        good = [r for r in rows if len(r["vals"]) == ncol]
        rejected = len(rows) - len(good)

        def col(r, role):
            k = cols.get(role)
            return r["vals"][k - 1] if k and 1 <= k <= ncol else None
        for i, r in enumerate(good):
            t = i * period_s if period_s else r["host_t"]
            rec = {"timestamp_s": round(t, 6), "setpoint": col(r, "setpoint"), "measurement_y": col(r, "measurement"),
                   "plant_y_true": col(r, "measurement"), "output_u": col(r, "output")}
            for j, v in enumerate(r["vals"]):
                rec[f"c{j + 1}"] = v
            trace.append(rec)
        detected = "numeric"
        timing = f"按行序号×{period_s}s 计时（假设固定周期、无丢行）" if period_s else "按主机接收时间计时（USB 分包导致时间成簇，仅供粗看）"
        return {"format": detected, "rows": len(trace), "rejected": rejected, "columns_found": ncol, "other_lines": other[-20:],
                "trace": trace, "timing": timing, "mapping": cols,
                "note": "只读监视：未写入任何数据。通用数值行没有设备时间戳，各列含义按你的映射解释"}
    t0 = rows[0]["device_ms"]
    last = None
    for f in rows:
        if last is not None and f["device_ms"] <= last:
            rejected += 1
            continue
        last = f["device_ms"]
        trace.append({"timestamp_s": (f["device_ms"] - t0) / 1000.0, "setpoint": f["setpoint"], "measurement_y": f["y"],
                      "plant_y_true": f["y"], "output_u": f["u"]})
    return {"format": detected, "rows": len(trace), "rejected": rejected, "other_lines": other[-20:], "trace": trace,
            "note": "只读监视：未写入任何参数；数据可直接送入 CSV 分析"}


def precheck_device_bounds(case: dict, bounds: dict, init, safety: dict, shrink: float = 0.7, max_iter: int = 8):
    """自动生成的设备整定范围（初值 1/4~4 倍）先用模板模型仿真检查上边界：会发散或冲出安全范围就逐步收窄上界
    （不低于初值的 1.2 倍）。只收窄、不放宽；模型本身不准时这只是一道保守的预检，不能代替实物安全范围。
    实物经验：江协电机 40ms 采样下 Kp 超过约 1.5 就会正反满幅振荡，而初值 ×4 = 1.78。"""
    from .sim import simulate
    names = [n for n in ("kp", "ki", "kd") if n in bounds]
    if not names or not case.get("plant"):
        return bounds, None
    lo_y, hi_y = safety.get("y_min", -math.inf), safety.get("y_max", math.inf)
    amp = max(abs(float(case["target"]) - float(case["initial_y"])), 1e-9)
    floor = {n: v * 1.2 for n, v in zip(("kp", "ki", "kd"), init) if v and v > 0}
    b = {n: list(v) for n, v in bounds.items()}

    def bad(g):
        try:
            res, trace = simulate(case, g)
        except Exception:  # noqa: BLE001
            return False  # 模型无法仿真时不做判断
        m = res.get("metrics") or {}
        ys = [r["plant_y_true"] for r in trace]
        out = any(not math.isfinite(y) or y < lo_y or y > hi_y for y in ys)
        return out or res.get("status") not in (None, "completed") or (m.get("normalized_mean_abs_error") or 0) > 0.5             or (m.get("settling_time_s") is None and (m.get("overshoot_fraction") or 0) > 0.5)

    def corners():
        full = [b[n][1] if n in b else (v or 0.0) for n, v in zip(("kp", "ki", "kd"), init)]
        kp_only = [b["kp"][1] if "kp" in b else (init[0] or 0.0)] + [b[n][0] if n in b else (v or 0.0) for n, v in zip(("ki", "kd"), init[1:])]
        return [full, kp_only]

    shrunk = 0
    for _ in range(max_iter):
        if not any(bad(g) for g in corners()):
            break
        changed = False
        for n in names:
            new_hi = max(b[n][1] * shrink, floor.get(n, b[n][0] * 1.5))
            if new_hi < b[n][1] - 1e-12:
                b[n][1] = new_hi
                changed = True
        if not changed:
            break
        shrunk += 1
    if not shrunk:
        return b, None
    txt = "、".join(f"{n}≤{b[n][1]:.4g}" for n in names)
    return b, f"整定范围预检：模板模型显示初值×4 的上边界会发散或越过安全范围，已收窄到 {txt}（只收窄不放宽）"


def device_tuner_class():
    from .optimizer import AutoTuner

    class DeviceTuner(AutoTuner):
        """设备在环整定：黑箱、只用闭环阶跃实验；参数范围默认限制在初值的 1/4~4 倍。"""

        def __init__(self, request, session: DeviceSession, progress=None, cancel=None):
            request = dict(request, robust_level="nominal", info_mode="blackbox", validate=False)
            init = request.get("initial") or request["case"].get("baseline_gains")
            precheck = None
            if not request.get("bounds") and init:
                b = {}
                for name, v in zip(("kp", "ki", "kd"), init):
                    if v and v > 0:
                        b[name] = [v / 4, v * 4]
                b, precheck = precheck_device_bounds(request["case"], b, init, request.get("safety") or {})
                request["bounds"] = b
            super().__init__(request, progress, cancel)
            self.session = session
            self.safety = request.get("safety") or {}
            if precheck:
                self.model_info_used.append(precheck)

        def _run(self, sc, g):
            return self.session.run_step_experiment(sc["case"], g, self.safety, self.cancel)

        def seeds(self):
            self.model_info_used.append(f"设备在环（{self.session.source}，{self.session.protocol}）：仅使用闭环阶跃实验，未做开环/继电实验")
            return []

    return DeviceTuner
