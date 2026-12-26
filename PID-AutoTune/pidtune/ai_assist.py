"""AI 协作：上下文打包、候选参数本地校验、可选的模型 API 提供方。

推荐方式（无需 API Key）：让 Claude Code / Codex 在本项目目录里调用 `python pidtune_cli.py ...`
或通过 MCP（mcp_server.py）读取结果、提交候选。AI 只在实验轮次之间给建议；
数值合法性、范围、锁定、单步变化幅度、预算和停止都由本地程序判定，AI 回复 DONE 也只是建议。

API 提供方（OpenAI 兼容 / Anthropic Messages）为可选扩展，状态“未验证”：没有配置密钥时不会发起任何网络请求。
"""
from __future__ import annotations

import json
import math
import re
import urllib.request
from typing import Optional

GAIN_NAMES = ("kp", "ki", "kd")

SYSTEM_PROMPT = """你是控制工程助手，帮助在实验之间提出下一组 PID 参数。
约定：并联连续增益 u = bias + direction*(Kp*e + Ki*∫e dt - Kd*dy/dt)，Kp/Ki/Kd 为非负数，方向由 direction 给出。
只根据给出的实验数据推理；不要假设未提供的对象信息。每次只返回一个 JSON 对象：
{"kp": 数值, "ki": 数值, "kd": 数值, "reason": "简短中文理由", "done": false}
若你认为已满足目标，可返回 "done": true（最终是否成功由本地验收器判定）。"""


def build_context(case: dict, history: list, constraints: dict, budget_left: int, locks: dict, mode: str) -> dict:
    """给 AI 的结构化上下文：任务、约定、约束、实验摘要、最近变化、剩余预算。原始曲线按需另行读取。"""
    recent = []
    for h in history[-12:]:
        m = h.get("metrics") or {}
        recent.append({"gains": [round(x, 6) for x in h["gains"]], "feasible": h.get("feasible"), "J": h.get("J"),
                       "overshoot": m.get("overshoot_fraction"), "settling_s": m.get("settling_time_s"),
                       "nmae": m.get("normalized_mean_abs_error"), "saturation": m.get("saturation_fraction"),
                       "violations": h.get("violations")})
    best = min((h for h in history if h.get("feasible")), key=lambda h: h["score"], default=None)
    return {
        "task": {"id": case.get("id"), "name": case.get("name"), "plant_kind": case["plant"]["kind"],
                 "units": case.get("units"), "description": case.get("description")},
        "controller_convention": {"form": "parallel_continuous_gains", "direction": case.get("direction", 1), "dt": case["dt"],
                                  "output_limits": case["output_limits"], "mode": mode, "locked": locks,
                                  "derivative": "measurement, first-order filter", "anti_windup": "conditional integration"},
        "experiment": {"initial_y": case.get("initial_y"), "target": case.get("target"), "setpoint_profile": case.get("setpoint_profile"),
                       "duration_s": case["duration_s"], "disturbances": case.get("disturbances") or case.get("disturbance")},
        "constraints": constraints, "budget_left": budget_left,
        "best_so_far": best and {"gains": best["gains"], "J": best["J"]}, "recent_trials": recent,
    }


def validate_candidate(candidate: dict, mode: str, locks: dict, bounds: Optional[dict] = None,
                       reference: Optional[list] = None, max_step_ratio: Optional[float] = None) -> dict:
    """本地校验 AI/外部提交的候选。返回 {ok, gains, errors, warnings}。"""
    errors, warnings = [], []
    g = []
    for n in GAIN_NAMES:
        v = candidate.get(n, 0.0 if n not in locks else locks[n])
        try:
            v = float(v)
        except (TypeError, ValueError):
            errors.append(f"{n} 不是数值")
            v = float("nan")
        if not math.isfinite(v):
            errors.append(f"{n} 不是有限数")
        elif v < 0:
            errors.append(f"{n} 为负：本约定增益为非负幅值，方向由 direction 决定")
        g.append(v)
    mode = mode.upper()
    if "I" not in mode and g[1] not in (0.0,) and math.isfinite(g[1]):
        errors.append("当前结构不含积分，ki 必须为 0")
    if "D" not in mode and g[2] not in (0.0,) and math.isfinite(g[2]):
        errors.append("当前结构不含微分，kd 必须为 0")
    for i, n in enumerate(GAIN_NAMES):
        if n in locks and math.isfinite(g[i]) and abs(g[i] - float(locks[n])) > 1e-12:
            errors.append(f"{n} 已锁定为 {locks[n]}，不能修改")
    if bounds:
        for i, n in enumerate(GAIN_NAMES):
            if n in bounds and math.isfinite(g[i]) and g[i] > 0:
                lo, hi = bounds[n]
                if not lo <= g[i] <= hi:
                    errors.append(f"{n}={g[i]:.6g} 超出允许范围 [{lo:.6g}, {hi:.6g}]")
    if reference and max_step_ratio and not errors:
        for i, n in enumerate(GAIN_NAMES):
            r, v = reference[i], g[i]
            if r > 0 and v > 0 and max(v / r, r / v) > max_step_ratio:
                errors.append(f"{n} 单步变化超过 {max_step_ratio} 倍（{r:.6g} → {v:.6g}），设备模式下需逐步调整")
    return {"ok": not errors, "gains": g, "errors": errors, "warnings": warnings}


def parse_reply(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("AI 回复中没有 JSON 对象")
    data = json.loads(m.group(0))
    return data


def call_provider(settings: dict, context: dict, timeout: float = 60.0) -> dict:
    """调用模型 API（可选）。settings: provider=openai_compatible|anthropic, base_url, model, api_key。"""
    provider = settings.get("provider")
    key = settings.get("api_key")
    if not provider or not key:
        raise RuntimeError("未配置 AI 提供方或密钥；本地仿真、手调和自动搜索不受影响")
    user = "实验上下文（JSON）：\n" + json.dumps(context, ensure_ascii=False)
    if provider == "anthropic":
        url = (settings.get("base_url") or "https://api.anthropic.com").rstrip("/") + "/v1/messages"
        body = {"model": settings.get("model") or "claude-sonnet-5-5", "max_tokens": 800, "system": SYSTEM_PROMPT,
                "messages": [{"role": "user", "content": user}]}
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
    elif provider == "openai_compatible":
        base = (settings.get("base_url") or "").rstrip("/")
        if not base:
            raise RuntimeError("OpenAI 兼容接口需要填写 base_url（例如 https://xxx/v1）")
        url = base + "/chat/completions"
        body = {"model": settings.get("model"), "temperature": 0.2,
                "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]}
        headers = {"Authorization": f"Bearer {key}", "content-type": "application/json"}
    else:
        raise RuntimeError(f"未知提供方 {provider}")
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if provider == "anthropic":
        text = "".join(part.get("text", "") for part in data.get("content", []) if part.get("type") == "text")
    else:
        text = data["choices"][0]["message"]["content"]
    out = parse_reply(text)
    out["_raw"] = text
    return out
