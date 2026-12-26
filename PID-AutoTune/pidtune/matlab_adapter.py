"""MATLAB / Simulink 适配层（状态：未验证——本机未检测到 MATLAB Engine for Python）。

设计约定：
- 只操作模型副本：原 .slx 复制到工作目录 _pidtune_copies/ 后再加载、改参数、仿真；原文件保持只读不动；
- 需要用户填写：模型路径、PID 模块路径、输出变量名（To Workspace，建议 Timeseries 或 Array+时间）、仿真时长；
- 参数写入 Simulink PID Controller（Parallel 形式）的 P/I/D/N 四个参数；
- 仿真结果读回后用与本软件相同的指标计算。
MATLAB Engine 的安装与版本兼容见 MathWorks 官方文档（不同 MATLAB 版本支持的 Python 版本不同）。
"""
from __future__ import annotations

import shutil
import time
from pathlib import Path


def availability() -> dict:
    try:
        import matlab.engine  # noqa: F401
        return {"available": True, "status": "已检测到 MATLAB Engine（适配器仍需用你的模型实测后才算验证）"}
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "status": "未验证：未检测到 MATLAB Engine for Python", "detail": str(exc),
                "how_to": "在 MATLAB 安装目录 extern/engines/python 下执行 python -m pip install .（版本需与 MATLAB 匹配）"}


class SimulinkAdapter:
    def __init__(self, model_path: str, pid_block: str, output_var: str = "y_out", stop_time: float = 10.0,
                 setpoint_var: str = None, workdir: str = None, derivative_tau: float = 0.02):
        self.src = Path(model_path)
        if not self.src.exists():
            raise FileNotFoundError(f"找不到模型 {model_path}")
        if self.src.suffix.lower() not in (".slx", ".mdl"):
            raise ValueError("模型文件应为 .slx 或 .mdl")
        self.workdir = Path(workdir) if workdir else self.src.parent / "_pidtune_copies"
        self.pid_block = pid_block
        self.output_var = output_var
        self.setpoint_var = setpoint_var
        self.stop_time = float(stop_time)
        self.derivative_tau = derivative_tau
        self.eng = None
        self.copy_path = None
        self.model_name = None

    def start(self):
        import matlab.engine
        self.workdir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        name = f"{self.src.stem}_pidtune_{stamp}"
        self.copy_path = self.workdir / f"{name}{self.src.suffix}"
        shutil.copy2(self.src, self.copy_path)  # 原模型只读，全部操作在副本上
        self.eng = matlab.engine.start_matlab()
        self.eng.addpath(str(self.workdir), nargout=0)
        self.model_name = name
        self.eng.load_system(str(self.copy_path), nargout=0)
        block = self.pid_block.split("/", 1)
        self.block_path = f"{name}/{block[1]}" if len(block) > 1 else f"{name}/{block[0]}"
        return {"copy": str(self.copy_path), "block": self.block_path}

    def run(self, gains):
        kp, ki, kd = gains
        n = 1.0 / self.derivative_tau if self.derivative_tau > 0 else 100.0
        e = self.eng
        e.set_param(self.block_path, "P", repr(float(kp)), "I", repr(float(ki)), "D", repr(float(kd)), "N", repr(n), nargout=0)
        e.set_param(self.model_name, "StopTime", repr(self.stop_time), nargout=0)
        out = e.sim(self.model_name, "ReturnWorkspaceOutputs", "on", nargout=1)
        y = e.get(out, self.output_var)
        try:
            t = list(e.getfield(y, "Time"))
            v = list(e.getfield(y, "Data"))
        except Exception:  # noqa: BLE001
            arr = list(y)
            t = [row[0] for row in arr]
            v = [row[1] for row in arr]
        t = [float(x if not hasattr(x, "__len__") else x[0]) for x in t]
        v = [float(x if not hasattr(x, "__len__") else x[0]) for x in v]
        return t, v

    def stop(self):
        if self.eng:
            try:
                self.eng.close_system(self.model_name, 0, nargout=0)
            finally:
                self.eng.quit()
                self.eng = None
