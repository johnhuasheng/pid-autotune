"""PID-AutoTune MCP 服务器（stdio，JSON-RPC 2.0，仅标准库）。

让 Claude Code / Codex 等支持 MCP 的助手以工具形式调用：列模板、跑实验、读结果、提交候选、自动整定、鲁棒性验证。
所有候选都经过本地校验；AI 无法关闭硬约束或修改评测器。
注册（Claude Code）：claude mcp add pidtune -- python <本目录>/mcp_server.py
"""
from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from pidtune import VERSION, service, storage  # noqa: E402

CASE_PROPS = {
    "template_id": {"type": "string", "description": "模板编号，如 T01、C17B；与 case 二选一"},
    "case": {"type": "object", "description": "完整实验配置（格式同 get_template 返回值）"},
}
GAINS = {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3, "description": "[kp, ki, kd]，非负"}

TOOLS = [
    {"name": "list_templates", "description": "列出全部仿真模板（基准、工程、竞赛赛题）及实现状态", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "get_template", "description": "读取模板完整配置（对象、控制器约定、目标剖面、赛题判据）",
     "inputSchema": {"type": "object", "properties": {"template_id": {"type": "string"}}, "required": ["template_id"]}},
    {"name": "validate_configuration", "description": "检查配置的错误、警告和可运行性", "inputSchema": {"type": "object", "properties": CASE_PROPS}},
    {"name": "run_trial", "description": "用给定 PID 运行一次仿真实验，返回指标、诊断、赛题判据和实验编号",
     "inputSchema": {"type": "object", "properties": {**CASE_PROPS, "gains": GAINS, "inner_gains": GAINS, "seed": {"type": "integer"}}, "required": ["gains"]}},
    {"name": "read_trial", "description": "读取实验记录（include_trace=true 时返回抽稀曲线）",
     "inputSchema": {"type": "object", "properties": {"experiment_id": {"type": "string"}, "include_trace": {"type": "boolean"}}, "required": ["experiment_id"]}},
    {"name": "propose_candidate", "description": "提交下一组候选参数；本地校验（有限、非负、结构、锁定、范围、单步变化）通过后才运行",
     "inputSchema": {"type": "object", "properties": {**CASE_PROPS, "kp": {"type": "number"}, "ki": {"type": "number"}, "kd": {"type": "number"},
                                                      "locks": {"type": "object"}, "reason": {"type": "string"},
                                                      "reference": GAINS, "max_step_ratio": {"type": "number"}, "inner_gains": GAINS}, "required": ["kp"]}},
    {"name": "start_autotune", "description": "启动本地自动整定（后台运行），返回任务编号",
     "inputSchema": {"type": "object", "properties": {**CASE_PROPS, "budget": {"type": "integer"}, "objective": {"type": "string"},
                                                      "initial": GAINS, "locks": {"type": "object"}, "constraints": {"type": "object"},
                                                      "targets": {"type": "object"}, "info_mode": {"type": "string"}, "robust_level": {"type": "string"},
                                                      "time_limit_s": {"type": "number"}, "mode": {"type": "string"}}}},
    {"name": "autotune_status", "description": "查询整定任务状态、最佳可行解、结论",
     "inputSchema": {"type": "object", "properties": {"job_id": {"type": "string"}, "wait_s": {"type": "number"}}, "required": ["job_id"]}},
    {"name": "cancel_autotune", "description": "取消整定任务（本地内核停止后不再运行新实验）",
     "inputSchema": {"type": "object", "properties": {"job_id": {"type": "string"}}, "required": ["job_id"]}},
    {"name": "compare_trials", "description": "同口径比较多次实验", "inputSchema": {"type": "object", "properties": {"ids": {"type": "array", "items": {"type": "string"}}}, "required": ["ids"]}},
    {"name": "robustness_check", "description": "在未参与搜索的固定工况（种子、参数±、噪声、滞后）下验证参数，并给出频域裕度",
     "inputSchema": {"type": "object", "properties": {**CASE_PROPS, "gains": GAINS, "inner_gains": GAINS}, "required": ["gains"]}},
    {"name": "identify", "description": "在对象上运行继电反馈或开环阶跃辨识实验，返回模型与规则初值",
     "inputSchema": {"type": "object", "properties": {**CASE_PROPS, "method": {"type": "string", "enum": ["relay", "step"]}}}},
    {"name": "export_code", "description": "导出控制器代码（c/arduino/python/matlab/forms）",
     "inputSchema": {"type": "object", "properties": {**CASE_PROPS, "gains": GAINS, "kind": {"type": "string"}}, "required": ["gains"]}},
    {"name": "analyze_csv", "description": "离线分析 CSV 文本（建议模式）",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}, "mapping": {"type": "object"}, "time_unit": {"type": "string"}}, "required": ["text"]}},
]


def _case(a):
    if a.get("case"):
        return a["case"]
    if a.get("template_id"):
        return service.template(a["template_id"])
    raise ValueError("需要 template_id 或 case")


def _brief(t):
    from pidtune_cli import brief_trial
    return brief_trial(t)


def call(name, a):
    if name == "list_templates":
        return service.list_templates()
    if name == "get_template":
        return service.template(a["template_id"])
    if name == "validate_configuration":
        return service.validate(_case(a))
    if name == "run_trial":
        case = _case(a)
        return _brief(service.run_trial(case, a["gains"], a.get("inner_gains"), int(a.get("seed", 0)), "mcp", "MCP 调用"))
    if name == "read_trial":
        rec = service.read_experiment(a["experiment_id"], bool(a.get("include_trace")), 400)
        out = _brief(rec)
        if a.get("include_trace"):
            out["trace"] = rec.get("trace")
        return out
    if name == "propose_candidate":
        cand = {k: a.get(k, 0.0) for k in ("kp", "ki", "kd")}
        cand.update({"locks": a.get("locks") or {}, "reason": a.get("reason", ""), "reference": a.get("reference")})
        r = service.propose(_case(a), cand, "mcp", max_step_ratio=a.get("max_step_ratio"), inner_gains=a.get("inner_gains"))
        if r.get("accepted"):
            r["experiment"] = _brief(r["experiment"])
        return r
    if name == "start_autotune":
        case = _case(a)
        req = {k: a[k] for k in ("budget", "objective", "initial", "locks", "constraints", "targets", "info_mode", "robust_level", "time_limit_s", "mode") if k in a}
        req.setdefault("objective", "task" if case.get("task") else case.get("recommended_objective", "balanced"))
        req["case"] = case
        req["project_id"] = "mcp"
        if case.get("cascade"):
            req.setdefault("loop", "both")
        snap = service.JOBS.start_autotune(req)
        return {"job_id": snap["id"], "state": snap["state"]}
    if name == "autotune_status":
        job = service.JOBS.get(a["job_id"])
        if a.get("wait_s"):
            job.thread.join(min(float(a["wait_s"]), 120))
        s = job.snapshot(len(job.history))
        return {k: s[k] for k in ("id", "state", "phase", "evals", "budget", "best", "elapsed_s", "error", "experiment_id", "best_trial_id", "result")}
    if name == "cancel_autotune":
        s = service.JOBS.cancel(a["job_id"])
        return {"id": s["id"], "state": s["state"]}
    if name == "compare_trials":
        r = service.compare(a["ids"])
        for row in r["rows"]:
            row.pop("trace", None)
        return r
    if name == "robustness_check":
        return service.robustness(_case(a), a["gains"], a.get("inner_gains"), "mcp")
    if name == "identify":
        r = service.identify(_case(a), a.get("method", "relay"), project_id="mcp")
        r.pop("trace", None)
        r.pop("prediction", None)
        return r
    if name == "export_code":
        return {"code": service.codegen(a.get("kind", "c"), a["gains"], _case(a))}
    if name == "analyze_csv":
        r = service.analyze_csv(a["text"], a.get("mapping"), a.get("time_unit", "s"), project_id="mcp")
        r.pop("series", None)
        return r
    raise ValueError(f"未知工具 {name}")


def handle(msg):
    mid = msg.get("id")
    method = msg.get("method")
    if method == "initialize":
        pv = (msg.get("params") or {}).get("protocolVersion", "2025-06-18")
        return {"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": pv, "capabilities": {"tools": {"listChanged": False}},
                                                       "serverInfo": {"name": "pidtune", "version": VERSION},
                                                       "instructions": "PID 仿真与自动整定工具。先 list_templates/get_template，再 run_trial、propose_candidate 或 start_autotune。增益为非负幅值，方向由配置的 direction 决定。"}}
    if method and method.startswith("notifications/"):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        p = msg.get("params") or {}
        try:
            data = call(p.get("name"), p.get("arguments") or {})
            return {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": storage.dumps(data, indent=1)}], "isError": False}}
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write(traceback.format_exc())
            return {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": f"错误：{exc}"}], "isError": True}}
    if mid is None:
        return None
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def main():
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    for raw in stdin:
        line = raw.decode("utf-8").strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            stdout.write((json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}) + "\n").encode("utf-8"))
            stdout.flush()
            continue
        resp = handle(msg)
        if resp is not None:
            stdout.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
            stdout.flush()


if __name__ == "__main__":
    main()
