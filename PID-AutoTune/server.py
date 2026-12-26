"""PID-AutoTune 本地服务：只绑定 127.0.0.1，提供网页界面与 JSON 接口。

启动：python server.py   （或双击 启动PID调参平台.bat）
关闭：界面右上角“关闭服务”，或在命令行窗口按 Ctrl+C。
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import sys
import threading
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from pidtune import service, storage  # noqa: E402

WEB = ROOT / "web"
SERVER = None


def _case_from(body):
    if body.get("case"):
        return body["case"]
    if body.get("template_id"):
        return service.template(body["template_id"])
    raise ValueError("需要 case 或 template_id")


ROUTES_GET = {}
ROUTES_POST = {}


def get(path):
    def deco(f):
        ROUTES_GET[path] = f
        return f
    return deco


def post(path):
    def deco(f):
        ROUTES_POST[path] = f
        return f
    return deco


@get("/api/capabilities")
def _caps(q):
    return service.capabilities()


@get("/api/templates")
def _templates(q):
    return service.list_templates()


@get("/api/template")
def _template(q):
    return service.template(q["id"])


@get("/api/scenarios")
def _scenarios(q):
    return service.scenario_catalog()


@get("/api/experiments")
def _exps(q):
    return service.list_experiments(q.get("project_id"), int(q.get("limit", 200)), q.get("kind"))


@get("/api/experiment")
def _exp(q):
    return service.read_experiment(q["id"], q.get("trace", "1") == "1", int(q.get("max_points", 3000)))


@get("/api/job")
def _job(q):
    return service.JOBS.get(q["id"]).snapshot(int(q.get("since", 0)))


@get("/api/jobs")
def _jobs(q):
    return [j.snapshot(len(j.history)) for j in service.JOBS.jobs.values()]


@get("/api/projects")
def _projects(q):
    return storage.list_projects()


@get("/api/device/status")
def _dev_status(q):
    return service.DEVICES.status()


@get("/api/ai/settings")
def _ai_get(q):
    return service.ai_settings()


@post("/api/validate")
def _validate(b):
    return service.validate(_case_from(b))


@post("/api/trial")
def _trial(b):
    case = _case_from(b)
    if b.get("loop") == "inner":
        if not case.get("cascade"):
            raise ValueError("该案例不是串级结构")
        from pidtune.sim import inner_loop_case
        return service.run_trial(inner_loop_case(case), b["inner_gains"], None, int(b.get("seed", 0)), b.get("project_id"),
                                 b.get("note") or "串级内环单独测试")
    return service.run_trial(case, b["gains"], b.get("inner_gains"), int(b.get("seed", 0)), b.get("project_id"), b.get("note"))


@post("/api/autotune")
def _autotune(b):
    req = dict(b.get("request") or {})
    req["case"] = _case_from(b)
    req.setdefault("project_id", b.get("project_id", "default"))
    if b.get("device"):
        if not service.DEVICES.session:
            raise RuntimeError("设备未连接")
        service.DEVICES.check_safety(req["case"], req.get("safety"))
        return service.JOBS.start_autotune(req, service.DEVICES.session)
    return service.JOBS.start_autotune(req)


@post("/api/job/cancel")
def _cancel(b):
    return service.JOBS.cancel(b["id"])


@post("/api/robustness")
def _robust(b):
    return service.robustness(_case_from(b), b["gains"], b.get("inner_gains"), b.get("project_id"))


@post("/api/identify")
def _identify(b):
    return service.identify(_case_from(b), b.get("method", "relay"), b.get("mode", "PID"), int(b.get("seed", 0)), b.get("project_id"))


@post("/api/compare")
def _compare(b):
    return service.compare(b["ids"])


@post("/api/csv")
def _csv(b):
    return service.analyze_csv(b["text"], b.get("mapping"), b.get("time_unit", "s"), bool(b.get("drop_invalid")),
                               b.get("output_limits"), b.get("project_id"))


@post("/api/codegen")
def _codegen(b):
    return {"code": service.codegen(b.get("kind", "c"), b["gains"], _case_from(b)), "forms": service.forms(b["gains"], _case_from(b))}


@post("/api/propose")
def _propose(b):
    return service.propose(_case_from(b), b["candidate"], b.get("project_id"), max_step_ratio=b.get("max_step_ratio"))


@post("/api/project")
def _project(b):
    return storage.save_project(b["project"])


@post("/api/device/connect")
def _dev_connect(b):
    case = _case_from(b) if (b.get("case") or b.get("template_id")) else None
    return service.DEVICES.connect(b["kind"], b.get("port"), int(b.get("baud", 115200)), case, float(b.get("time_scale", 50)),
                                   b.get("protocol", "ptp1"), bool(b.get("confirm_real_device")), bool(b.get("allow_no_stop")))


@post("/api/device/selftest")
def _dev_selftest(b):
    return service.DEVICES.self_test(float(b.get("seconds", 1.0)))


@post("/api/device/monitor")
def _dev_monitor(b):
    case = _case_from(b) if (b.get("case") or b.get("template_id")) else None
    return service.DEVICES.monitor(b["kind"], b.get("port"), int(b.get("baud", 115200)), case, float(b.get("seconds", 5)),
                                   float(b.get("time_scale", 50)), b.get("protocol", "ptp1"), b.get("project_id"),
                                   b.get("format", "auto"), b.get("columns"), b.get("period_s"))


@post("/api/device/identify")
def _dev_identify(b):
    return service.DEVICES.identify_step(_case_from(b), float(b["u0"]), float(b["u1"]), b.get("t_step"), b.get("duration"),
                                         b.get("safety"), b.get("mode", "PID"), b.get("project_id"))


@post("/api/device/autopilot")
def _dev_autopilot(b):
    """一键全自动整定：只需输出范围与测量安全范围（可选目标值/结构/目标/实验次数）。"""
    d = service.DEVICES
    if not d.session:
        raise RuntimeError("设备未连接")
    if d.session.source == "serial_device" and not d.confirmed:
        raise RuntimeError("真实设备需要先勾选安全确认再连接")
    spec = {k: b[k] for k in ("output_limits", "y_min", "y_max", "target", "mode", "objective", "budget", "max_openloop_s",
                              "step_fraction", "validate_repeats", "project_id") if b.get(k) not in (None, "")}
    for k in ("y_min", "y_max"):
        if k not in spec:
            raise ValueError("请填写测量安全范围（越界立即 STOP）")
    spec.setdefault("project_id", "default")
    return service.JOBS.start_autopilot(spec, d.session)


@get("/api/device/log")
def _dev_log(q):
    return service.DEVICES.log(int(q.get("n", 200)))


@post("/api/device/disconnect")
def _dev_disc(b):
    return service.DEVICES.disconnect()


@post("/api/device/trial")
def _dev_trial(b):
    return service.DEVICES.trial(_case_from(b), b["gains"], b.get("safety"), b.get("project_id"))


@post("/api/ai/settings")
def _ai_set(b):
    return service.ai_settings(b)


@post("/api/ai/suggest")
def _ai_suggest(b):
    return service.ai_suggest(_case_from(b), b.get("job_id"), b.get("history"), b.get("constraints"), int(b.get("budget_left", 10)), b.get("locks"))


@post("/api/shutdown")
def _shutdown(b):
    threading.Timer(0.3, lambda: SERVER.shutdown()).start()
    return {"ok": True, "message": "服务正在关闭"}


class Handler(BaseHTTPRequestHandler):
    server_version = "PIDAutoTune/1.0"

    def log_message(self, fmt, *args):  # 安静一些
        first = str(args[0]) if args else ""
        if "/api/job" in first or "/api/device/status" in first:
            return
        sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    def _send(self, code, payload, ctype="application/json; charset=utf-8", headers=None):
        body = payload if isinstance(payload, (bytes, bytearray)) else storage.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost", "")

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "只允许本机访问"})
        url = urlparse(self.path)
        q = {k: v[-1] for k, v in parse_qs(url.query).items()}
        if url.path in ROUTES_GET:
            return self._call(ROUTES_GET[url.path], q)
        if url.path == "/api/export":
            return self._export(q)
        path = "index.html" if url.path in ("/", "") else url.path.lstrip("/")
        f = (WEB / path).resolve()
        if WEB.resolve() not in f.parents and f != WEB.resolve() or not f.is_file():
            return self._send(404, {"error": "not found"})
        ctype = mimetypes.guess_type(str(f))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        self._send(200, f.read_bytes(), ctype)

    def do_HEAD(self):
        self.send_response(200 if self._host_ok() else 403)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()

    def do_POST(self):
        if not self._host_ok():
            return self._send(403, {"error": "只允许本机访问"})
        url = urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        if n > 50 * 1024 * 1024:
            return self._send(413, {"error": "请求过大"})
        try:
            body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return self._send(400, {"error": "JSON 格式错误"})
        if url.path not in ROUTES_POST:
            return self._send(404, {"error": "未知接口"})
        self._call(ROUTES_POST[url.path], body)

    def _call(self, fn, arg):
        try:
            self._send(200, fn(arg))
        except KeyError as exc:
            self._send(404, {"error": str(exc).strip("'\"")})
        except (ValueError, RuntimeError) as exc:
            self._send(400, {"error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._send(500, {"error": f"内部错误：{exc}"})

    def _export(self, q):
        eid = q.get("id")
        fmt = q.get("fmt", "json")
        try:
            if fmt == "csv":
                rec, rows = storage.load_trace_rows(eid)
                if not rows:
                    return self._send(404, {"error": "该实验没有曲线数据"})
                cols = list(rows[0].keys())
                lines = ["# experiment_id=%s; source=%s; gains=%s; seed=%s; software=%s; config_id=%s; data_origin=%s" % (
                    eid, rec.get("source"), rec.get("gains"), rec.get("seed"), rec.get("software_version"), rec.get("config_id"),
                    rec.get("data_origin")), ",".join(cols)]
                for r in rows:
                    lines.append(",".join("" if r[c] is None else repr(r[c]) if isinstance(r[c], float) else str(r[c]) for c in cols))
                data = ("﻿" + "\n".join(lines)).encode("utf-8")
                return self._send(200, data, "text/csv; charset=utf-8", {"Content-Disposition": f'attachment; filename="{eid}.csv"'})
            rec = storage.load_experiment(eid, True)
            data = storage.dumps(rec, indent=1).encode("utf-8")
            return self._send(200, data, "application/json; charset=utf-8", {"Content-Disposition": f'attachment; filename="{eid}.json"'})
        except KeyError as exc:
            return self._send(404, {"error": str(exc)})


def main():
    global SERVER
    ap = argparse.ArgumentParser(description="PID-AutoTune 本地服务")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    port = args.port
    for p in range(port, port + 20):
        try:
            SERVER = ThreadingHTTPServer(("127.0.0.1", p), Handler)
            port = p
            break
        except OSError:
            continue
    else:
        print("找不到可用端口")
        sys.exit(1)
    SERVER.daemon_threads = True
    url = f"http://127.0.0.1:{port}/"
    print(f"PID-AutoTune 已启动：{url}  （仅本机可访问；Ctrl+C 或界面“关闭服务”退出）", flush=True)
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        SERVER.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        service.DEVICES.disconnect()
        for j in service.JOBS.active():
            j.cancel_flag.set()
        SERVER.server_close()
        print("服务已关闭")


if __name__ == "__main__":
    main()
