"""实验记录持久化（data/ 目录下的 JSON 文件）。每次实验生成新标识；元数据与曲线分开存放。"""
from __future__ import annotations

import hashlib
import json
import math
import os
import random
import threading
import time
from pathlib import Path

from . import ALGORITHM_VERSION, SCHEMA_VERSION, VERSION

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("PIDTUNE_DATA", ROOT / "data"))
_lock = threading.Lock()


def _clean(o):
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items() if not str(k).startswith("_")}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    return o


def dumps(o, **kw):
    return json.dumps(_clean(o), ensure_ascii=False, **kw)


def new_id(prefix="E"):
    return f"{prefix}{time.strftime('%Y%m%d-%H%M%S')}-{random.randint(0, 0xFFFF):04x}"


def config_hash(case: dict) -> str:
    keep = {k: v for k, v in case.items() if k not in ("name", "description", "status", "domain", "scenario_ids", "competition")}
    return hashlib.sha1(json.dumps(_clean(keep), sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:12]


def _dir(name):
    d = DATA / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def trace_to_columns(trace: list) -> dict:
    if not trace:
        return {"columns": [], "data": {}}
    cols = [c for c in trace[0].keys()]
    return {"columns": cols, "data": {c: [r.get(c) for r in trace] for c in cols}}


def decimate_columns(cols: dict, max_points: int = 3000) -> dict:
    data = cols.get("data", {})
    n = len(next(iter(data.values()), []))
    if n <= max_points:
        return cols
    # 分桶保留首点与桶内 y 的极值点，避免振荡被抽稀掉
    keys = list(data.keys())
    ykey = "plant_y_true" if "plant_y_true" in data else keys[0]
    bucket = n / (max_points / 2)
    idx = []
    i = 0.0
    while int(i) < n:
        a, b = int(i), min(n, int(i + bucket))
        seg = range(a, b)
        lo = min(seg, key=lambda k: data[ykey][k] if data[ykey][k] is not None else 0)
        hi = max(seg, key=lambda k: data[ykey][k] if data[ykey][k] is not None else 0)
        idx.extend(sorted({lo, hi}))
        i += bucket
    if idx[-1] != n - 1:
        idx.append(n - 1)
    return {"columns": cols["columns"], "data": {k: [v[j] for j in idx] for k, v in data.items()}, "decimated_from": n}


def save_experiment(record: dict, trace: list = None) -> dict:
    with _lock:
        eid = record.get("id") or new_id("E")
        record["id"] = eid
        record.setdefault("created", time.strftime("%Y-%m-%d %H:%M:%S"))
        record.setdefault("software_version", VERSION)
        record.setdefault("algorithm_version", ALGORITHM_VERSION)
        record.setdefault("schema_version", SCHEMA_VERSION)
        if record.get("case"):
            record.setdefault("config_id", config_hash(record["case"]))
        d = _dir("experiments")
        if trace is not None:
            cols = trace_to_columns(trace)
            (d / f"{eid}.trace.json").write_text(dumps(cols), encoding="utf-8")
            record["has_trace"] = True
            record["samples"] = len(trace)
        (d / f"{eid}.json").write_text(dumps(record, indent=1), encoding="utf-8")
        return record


def load_experiment(eid: str, with_trace: bool = False, max_points: int = None):
    if not eid or any(c in eid for c in "/\\.."):
        raise KeyError("非法实验编号")
    d = DATA / "experiments"
    p = d / f"{eid}.json"
    if not p.exists():
        raise KeyError(f"实验 {eid} 不存在")
    rec = json.loads(p.read_text(encoding="utf-8"))
    if with_trace and rec.get("has_trace"):
        cols = json.loads((d / f"{eid}.trace.json").read_text(encoding="utf-8"))
        rec["trace"] = decimate_columns(cols, max_points) if max_points else cols
    return rec


def list_experiments(project_id: str = None, limit: int = 200, kind: str = None):
    d = _dir("experiments")
    files = sorted((p for p in d.glob("E*.json") if not p.name.endswith(".trace.json")), key=lambda p: p.name, reverse=True)
    out = []
    for p in files:
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if project_id and rec.get("project_id") != project_id:
            continue
        if kind and rec.get("kind") != kind:
            continue
        m = (rec.get("result") or {}).get("metrics") or {}
        out.append({k: rec.get(k) for k in ("id", "created", "kind", "source", "project_id", "template_id", "case_name", "gains",
                                            "inner_gains", "seed", "status", "config_id", "note", "conclusion", "job_id")} |
                   {"nmae": m.get("normalized_mean_abs_error"), "overshoot": m.get("overshoot_fraction"),
                    "settling": m.get("settling_time_s"), "task": rec.get("task_summary")})
        if len(out) >= limit:
            break
    return out


def load_trace_rows(eid: str):
    rec = load_experiment(eid, with_trace=True)
    cols = rec.get("trace") or {"columns": [], "data": {}}
    n = len(next(iter(cols["data"].values()), []))
    return rec, [{c: cols["data"][c][i] for c in cols["columns"]} for i in range(n)]


# ---------------------------------------------------------------- 项目 & 设置
def _json_file(name, default):
    p = DATA / name
    DATA.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return default


def _write_json(name, obj):
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = DATA / (name + ".tmp")
    tmp.write_text(dumps(obj, indent=1), encoding="utf-8")
    tmp.replace(DATA / name)


def list_projects():
    projects = _json_file("projects.json", [])
    if not projects:
        projects = [{"id": "default", "name": "默认项目", "created": time.strftime("%Y-%m-%d %H:%M:%S"), "state": None}]
        _write_json("projects.json", projects)
    return projects


def save_project(project: dict):
    with _lock:
        projects = list_projects()
        if not project.get("id"):
            project["id"] = new_id("P")
            project["created"] = time.strftime("%Y-%m-%d %H:%M:%S")
        for i, p in enumerate(projects):
            if p["id"] == project["id"]:
                projects[i] = {**p, **project}
                break
        else:
            projects.append(project)
        _write_json("projects.json", projects)
        return project


def get_settings():
    return _json_file("settings.json", {})


def save_settings(s):
    _write_json("settings.json", s)
