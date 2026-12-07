#!/usr/bin/env python3
"""run_batch_new_pipeline.py 的 stub 集成测试（不调真实 LLM、不碰真实服务）。

用标准库 http.server 模拟三个 app 端点：
- POST /api/videos/{bvid}/reanalyze-async
- GET  /api/jobs/{id}（及 /api/jobs?limit=1 探活）
- GET  /api/videos/{bvid}（公开读，返回 video + analyses 全列；E18 起驱动改用它取基线，
  旧的 /api/videos/{bvid}/analysis-versions 是管理员专属，驱动一律不调）

覆盖场景：
1. 正常成功
2. 安全风控拒答 → failed + mimo_safety_refusal 分类
3. 服务重启 + 分析已落库 → completed（按落库为准，#370 先例）
4. 服务重启 + 未落库 → 自动重触发 → completed
5. 轮询超时但 job 仍在跑 → 非终态 wait_timeout + batch_incomplete（E19：不许记 failed）
6. 批次中途服务挂掉 → batch_incomplete；恢复后重跑同一命令断点续跑 → batch_finished
   且已完成的条目不重复触发
7. 轮询超时后 job 真成功并落库 → 收尾回查转 completed（E19 假失败主用例）
8. 轮询超时后 job 真失败 → 收尾回查判 failed（不许因超时改革而漏报真失败）
9. 假成功防护不削弱：job 报 succeeded 但基线后无落库新行 → failed(verification_mismatch)
10. 单批五种形态混合（E19 实况形态：一批多条超时，结局各不相同）：
    超时→成功 / 超时→失败 / 超时→仍 running / 正常成功 / 假成功 → 逐条定性正确
11. 旧 state 有活跃 job_id 但没有一次性凭证 → interrupted(job_access_token_missing)，
    保留 job_id、不重 POST、不假称 dedup 会补发凭证
12. 同一类旧 state 若公开详情已经有基线后的新分析 → 按既有落库规则转正，
    仍不读取无凭证 job、更不重 POST

用法：.venv/bin/python tests/extra_cases/batch_driver.py
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import stat
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

DRIVER_PATH = Path(__file__).resolve().parents[2] / "scripts/run_batch_new_pipeline.py"
spec = importlib.util.spec_from_file_location("run_batch_new_pipeline", DRIVER_PATH)
driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)


# ---------------------------------------------------------------- stub 服务

def make_analysis_row(aid: int, provider: str = "mimo", model: str = "mimo-v2.5-pro",
                      structure_status: str = "completed") -> dict:
    content = {
        "pipeline_version": "writing-pass-v1",
        "writing": {"composition_id": f"w{aid}", "protocol_version": "writing-pass-v1",
                    "analysis_type_id": "test_type"},
        "structure": {
            "status": structure_status,
            "metrics": {"stages": {
                "2a": {"relation_candidate_count": 5, "semantic_candidate_count": 3, "duration_ms": 100},
                "2b": {"batch_count": 2, "batches": [
                    {"provider": provider, "model": model, "batch_index": 1},
                    {"provider": provider, "model": model, "batch_index": 2}]},
                "2c": {"batch_count": 1, "batches": [
                    {"provider": provider, "model": model, "batch_index": 1}]},
                "2p": {"batch_count": 0, "batches": []},
            }},
            "warnings": [],
            "components": [],
        },
    }
    return {"id": aid, "prompt_template_id": "typed-writing:test_type",
            "model_provider": provider, "model_name": model,
            "content_markdown": "正文" * 200, "content_json": json.dumps(content)}


def default_spec() -> dict:
    return {"queue": ["succeeded"], "error": None, "landed_row": None}


def make_handler(state: dict):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # 静音
            pass

        def _send(self, code: int, obj: dict):
            body = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _route(self, method: str):
            path = urlparse(self.path).path
            hook = state.get("hook")
            if hook:
                action = hook(path)
                if action == "drop":
                    time.sleep(0.6)  # 等服务真正停下，再把本连接掐掉
                    raise ConnectionResetError("dropped by stub")
            seg = [s for s in path.split("/") if s]

            if method == "POST" and len(seg) == 4 and seg[:2] == ["api", "videos"] and seg[3] == "reanalyze-async":
                bvid = seg[2]
                state["posts"][bvid] = state["posts"].get(bvid, 0) + 1
                specs = state["job_specs"].get(bvid) or []
                js = specs.pop(0) if specs else default_spec()
                state["job_specs"][bvid] = specs
                state["next_job"] += 1
                job_id = f"job-{state['next_job']}"
                access_token = f"stub-job-token-{job_id}"
                state["jobs"][job_id] = {
                    "bvid": bvid, "queue": list(js["queue"]),
                    "error": js.get("error"), "landed_row": js.get("landed_row"),
                    "landed_added": False,
                    "access_token": access_token,
                }
                state["current_jobs"][bvid] = job_id
                self._send(200, {"job_id": job_id, "status": "queued", "job_access_token": access_token})
                return

            if method == "GET" and seg == ["api", "jobs"]:
                self._send(200, {"jobs": []})
                return

            if method == "GET" and len(seg) == 3 and seg[:2] == ["api", "jobs"]:
                job = state["jobs"].get(seg[2])
                if not job:
                    self._send(404, {"detail": "job not found"})
                    return
                supplied_token = self.headers.get("X-Job-Access-Token", "")
                state["job_access_headers"].append({"job_id": seg[2], "token": supplied_token})
                if state.get("require_job_access_token") and supplied_token != job["access_token"]:
                    self._send(404, {"detail": "job not found"})
                    return
                state["job_gets"][seg[2]] = state["job_gets"].get(seg[2], 0) + 1
                q = job["queue"]
                status = q.pop(0) if len(q) > 1 else q[0]
                if status in {"succeeded", "completed", "failed"} and job.get("landed_row") and not job["landed_added"]:
                    job["landed_added"] = True
                    state["versions"][job["bvid"]].insert(0, job["landed_row"])
                self._send(200, {"id": seg[2], "status": status,
                                 "error": job.get("error") if status == "failed" else None,
                                 "result": {}})
                return

            if method == "GET" and len(seg) == 3 and seg[:2] == ["api", "videos"]:
                # 公开读 GET /api/videos/{bvid}：返回 video + analyses（按 id DESC）
                bvid = seg[2]
                video = state["videos"].get(bvid)
                if not video:
                    self._send(404, {"detail": "video not found"})
                    return
                self._send(200, {"video": video, "analyses": state["versions"].get(bvid, [])})
                return

            self._send(404, {"detail": f"no route {method} {path}"})

        def do_GET(self):
            self._route("GET")

        def do_POST(self):
            self._route("POST")

    return Handler


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):  # 吞掉 stub 主动掐连接的报错
        pass


def fresh_state() -> dict:
    return {
        "videos": {}, "versions": {}, "jobs": {}, "job_specs": {},
        "posts": {}, "job_gets": {}, "job_access_headers": [], "current_jobs": {}, "next_job": 0,
        "require_job_access_token": False,
        "hook": None,
    }


class Stub:
    def __init__(self, state: dict):
        self.state = state
        self.httpd: QuietServer | None = None
        self.thread: threading.Thread | None = None
        self.port: int | None = None

    def start(self, port: int = 0):
        self.httpd = QuietServer(("127.0.0.1", port), make_handler(self.state))
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.thread.join(timeout=5)
            self.httpd = None

    def restart(self):
        self.start(self.port)


def run_driver(stub: Stub, tmpdir: str, name: str, bvids: list[str],
               timeout: int = 30, grace: float = 5, max_retrigger: int = 2):
    argv = [
        "--bvids", ",".join(bvids), "--name", name,
        "--base-url", f"http://127.0.0.1:{stub.port}",
        "--state-dir", tmpdir,
        "--poll", "0.1", "--server-poll", "0.1",
        "--timeout", str(timeout), "--server-grace", str(grace),
        "--max-retrigger", str(max_retrigger),
    ]
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = driver.main(argv)
    return code, buf.getvalue()


def load_state(tmpdir: str, name: str) -> dict:
    with open(Path(tmpdir) / f"batch_run_{name}_state.json", encoding="utf-8") as f:
        return json.load(f)


def add_video(state: dict, bvid: str, video_id: int, baseline_id: int = 100):
    state["videos"][bvid] = {"id": video_id, "title": f"t-{bvid}", "bvid": bvid}
    state["versions"][bvid] = [make_analysis_row(baseline_id)]


def wait_until(cond, timeout: float = 5.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return True
        time.sleep(0.05)
    return False


# ---------------------------------------------------------------- 场景

def s1_normal() -> str | None:
    state = fresh_state()
    add_video(state, "BV1", 1)
    state["job_specs"]["BV1"] = [
        {"queue": ["running", "succeeded"], "landed_row": make_analysis_row(101)},
    ]
    stub = Stub(state)
    stub.start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_driver(stub, tmp, "s1", ["BV1"])
            rec = load_state(tmp, "s1")["items"]["BV1"]
            if code != 0:
                return f"exit={code} out={out}"
            if rec["status"] != "completed" or rec["new_analysis_id"] != 101:
                return f"record={rec}"
            if rec["writing_provider"] != "mimo" or rec["fallback_used"]:
                return f"provider 提取错误: {rec}"
            stages = rec["stages"]
            if stages["2A"]["status"] != "ok" or stages["2B"]["status"] != "ok" \
                    or stages["2C"]["status"] != "ok" or stages["2D"]["status"] != "skipped":
                return f"stages={stages}"
            if rec["structure_status"] != "completed":
                return f"structure_status={rec['structure_status']}"
            if "batch_finished" not in out:
                return f"缺 batch_finished: {out}"
            return None
    finally:
        stub.stop()


def s2_safety_refusal() -> str | None:
    state = fresh_state()
    add_video(state, "BV1", 1)
    state["job_specs"]["BV1"] = [
        {"queue": ["running", "failed"],
         "error": "模型 mimo / mimo-v2.5-pro 因（内容）安全风控拒答：内容涉及敏感"},
    ]
    stub = Stub(state)
    stub.start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_driver(stub, tmp, "s2", ["BV1"])
            rec = load_state(tmp, "s2")["items"]["BV1"]
            if code != 1:
                return f"exit={code}（有失败应为 1）out={out}"
            if rec["status"] != "failed" or rec["error_category"] != "mimo_safety_refusal":
                return f"record={rec}"
            if rec.get("new_analysis_id"):
                return "失败条目不应有新分析 id"
            return None
    finally:
        stub.stop()


def s16_recorded_refusal_continues_batch() -> str | None:
    state = fresh_state()
    add_video(state, "BV1", 1)
    add_video(state, "BV2", 2)
    state["job_specs"]["BV1"] = [
        {"queue": ["failed"], "error": "模型因内容安全限制拒答，本环节已记录并跳过。"},
    ]
    state["job_specs"]["BV2"] = [{"queue": ["succeeded"], "landed_row": make_analysis_row(201)}]
    stub = Stub(state)
    stub.start()
    poll_job = driver._poll_job

    def poll_after_interruption(*args, **kwargs):
        outcome, job, saw_server_down = poll_job(*args, **kwargs)
        return outcome, job, saw_server_down or outcome == "failed"

    try:
        with tempfile.TemporaryDirectory() as tmp, patch.object(driver, "_poll_job", poll_after_interruption):
            code, out = run_driver(stub, tmp, "s16", ["BV1", "BV2"])
            items = load_state(tmp, "s16")["items"]
            if code != 1 or "batch_finished" not in out:
                return f"exit={code} out={out}"
            if items["BV1"]["status"] != "failed" or items["BV1"]["error_category"] != "safety_refusal":
                return f"拒答未按终态记录：{items['BV1']}"
            if state["posts"] != {"BV1": 1, "BV2": 1} or items["BV2"]["status"] != "completed":
                return f"拒答不应重触发，后续视频应完成：posts={state['posts']} items={items}"
            return None
    finally:
        stub.stop()


def _restart_while_polling(state: dict, stub: Stub, bvid: str, landed_row: dict | None):
    """等驱动开始轮询后：停服务 → 把 job 标成'服务重启'failed（可选落库新分析）→ 恢复服务。"""
    def worker():
        if not wait_until(lambda: state["job_gets"].get(state["current_jobs"].get(bvid, ""), 0) >= 1):
            return
        time.sleep(0.2)
        stub.stop()
        job_id = state["current_jobs"][bvid]
        state["jobs"][job_id]["queue"] = ["failed"]
        state["jobs"][job_id]["error"] = "服务重启，旧任务线程已中止"
        if landed_row:
            state["versions"][bvid].insert(0, landed_row)
        stub.restart()

    threading.Thread(target=worker, daemon=True).start()


def s3_restart_but_landed() -> str | None:
    state = fresh_state()
    add_video(state, "BV1", 1)
    state["job_specs"]["BV1"] = [{"queue": ["running"] * 50}]
    stub = Stub(state)
    stub.start()
    try:
        _restart_while_polling(state, stub, "BV1", landed_row=make_analysis_row(101))
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_driver(stub, tmp, "s3", ["BV1"])
            rec = load_state(tmp, "s3")["items"]["BV1"]
            if code != 0:
                return f"exit={code} out={out}"
            if rec["status"] != "completed" or rec["new_analysis_id"] != 101:
                return f"record={rec}"
            if "按落库为准" not in str(rec.get("note") or ""):
                return f"缺落库备注: {rec}"
            if state["posts"].get("BV1") != 1:
                return f"不应重触发: posts={state['posts']}"
            return None
    finally:
        stub.stop()


def s4_restart_not_landed_retrigger() -> str | None:
    state = fresh_state()
    add_video(state, "BV1", 1)
    state["job_specs"]["BV1"] = [
        {"queue": ["running"] * 50},  # 第一次：将被重启打断
        {"queue": ["succeeded"], "landed_row": make_analysis_row(101)},  # 重触发后成功
    ]
    stub = Stub(state)
    stub.start()
    try:
        _restart_while_polling(state, stub, "BV1", landed_row=None)
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_driver(stub, tmp, "s4", ["BV1"])
            rec = load_state(tmp, "s4")["items"]["BV1"]
            if code != 0:
                return f"exit={code} out={out}"
            if rec["status"] != "completed" or rec["new_analysis_id"] != 101:
                return f"record={rec}"
            if state["posts"].get("BV1") != 2:
                return f"应重触发一次: posts={state['posts']}"
            if int(rec.get("attempts") or 0) != 1:
                return f"attempts={rec.get('attempts')}"
            if "自动重触发" not in out:
                return f"缺重触发日志: {out}"
            return None
    finally:
        stub.stop()


def s5_timeout_still_running() -> str | None:
    """E19：轮询超时但到批次收尾 job 仍在跑 → 非终态，不是 completed 也不是 failed。"""
    state = fresh_state()
    add_video(state, "BV1", 1)
    state["job_specs"]["BV1"] = [{"queue": ["running"] * 100000}]
    stub = Stub(state)
    stub.start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_driver(stub, tmp, "s5", ["BV1"], timeout=1)
            rec = load_state(tmp, "s5")["items"]["BV1"]
            if code != 2:
                return f"exit={code}（有未完结应为 2）out={out}"
            if rec["status"] == "failed":
                return f"E19 回潮：超时被判成 failed: {rec}"
            if rec["status"] == "completed":
                return f"未落库却判 completed（假成功）: {rec}"
            if rec["status"] != "pending" or rec["error_category"] != "wait_timeout":
                return f"record={rec}"
            if "batch_incomplete" not in out or "batch_finished" in out:
                return f"收尾口径错误（应 batch_incomplete）: {out}"
            if "未完结" not in out:
                return f"收尾未如实报未完结: {out}"
            return None
    finally:
        stub.stop()


def _flip_job_after_timeout(state: dict, bvid: str, final_status: str,
                            error: str | None = None, landed_row: dict | None = None):
    """模拟「job 慢于驱动超时」：驱动每条会 GET /api/videos/{bvid} 两次（取基线、
    超时后核对落库）。第二次 GET 发生在驱动放弃等待之后——此刻翻转 job 终态，
    接下来的批次收尾回查就会看到翻转后的状态。"""
    video_gets = {"n": 0}

    def hook(path: str):
        if path == f"/api/videos/{bvid}":
            video_gets["n"] += 1
            if video_gets["n"] == 2:
                job_id = state["current_jobs"][bvid]
                state["jobs"][job_id]["queue"] = [final_status]
                state["jobs"][job_id]["error"] = error
                if landed_row is not None:
                    state["jobs"][job_id]["landed_row"] = landed_row
        return None

    prev_hook = state.get("hook")
    if prev_hook is None:
        state["hook"] = hook
    else:
        def chained(path: str):
            hook(path)
            return prev_hook(path)
        state["hook"] = chained
    return hook


def s7_timeout_then_success() -> str | None:
    """E19 主用例：超时后 job 真成功并落库 → 收尾回查转 completed，不得记 failed。"""
    state = fresh_state()
    add_video(state, "BV1", 1)
    state["job_specs"]["BV1"] = [{"queue": ["running"] * 100000}]
    _flip_job_after_timeout(state, "BV1", "succeeded", landed_row=make_analysis_row(101))
    stub = Stub(state)
    stub.start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_driver(stub, tmp, "s7", ["BV1"], timeout=1)
            rec = load_state(tmp, "s7")["items"]["BV1"]
            if code != 0:
                return f"exit={code} out={out}"
            if rec["status"] != "completed" or rec["new_analysis_id"] != 101:
                return f"record={rec}"
            if "收尾回查" not in str(rec.get("note") or ""):
                return f"缺收尾回查转正备注: {rec}"
            if "wait_timeout" not in out or "收尾回查" not in out:
                return f"过程日志缺 wait_timeout/收尾回查: {out}"
            if "batch_finished" not in out:
                return f"缺 batch_finished: {out}"
            return None
    finally:
        stub.stop()


def s8_timeout_then_failure() -> str | None:
    """超时后 job 真失败 → 收尾回查必须判 failed（不许因超时改革漏报真失败）。"""
    state = fresh_state()
    add_video(state, "BV1", 1)
    state["job_specs"]["BV1"] = [{"queue": ["running"] * 100000}]
    _flip_job_after_timeout(state, "BV1", "failed",
                            error="模型 mimo / mimo-v2.5-pro 因（内容）安全风控拒答：内容涉及敏感")
    stub = Stub(state)
    stub.start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_driver(stub, tmp, "s8", ["BV1"], timeout=1)
            rec = load_state(tmp, "s8")["items"]["BV1"]
            if code != 1:
                return f"exit={code}（有失败应为 1）out={out}"
            if rec["status"] != "failed" or rec["error_category"] != "mimo_safety_refusal":
                return f"record={rec}"
            if "收尾回查" not in str(rec.get("error_note") or ""):
                return f"缺收尾回查定性备注: {rec}"
            if rec.get("new_analysis_id"):
                return "失败条目不应有新分析 id"
            return None
    finally:
        stub.stop()


def s9_fake_success_guard() -> str | None:
    """假成功防护不削弱：job 报 succeeded 但基线后无落库新行 → failed(verification_mismatch)。"""
    state = fresh_state()
    add_video(state, "BV1", 1)
    state["job_specs"]["BV1"] = [{"queue": ["succeeded"]}]  # 无 landed_row
    stub = Stub(state)
    stub.start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_driver(stub, tmp, "s9", ["BV1"])
            rec = load_state(tmp, "s9")["items"]["BV1"]
            if code != 1:
                return f"exit={code}（有失败应为 1）out={out}"
            if rec["status"] != "failed" or rec["error_category"] != "verification_mismatch":
                return f"record={rec}"
            return None
    finally:
        stub.stop()


def s10_mixed_batch() -> str | None:
    """E19 实况形态：一批多条超时，结局各不相同——逐条定性，不许一刀切。

    BV1 超时→最终真成功（落库）→ 收尾回查 completed
    BV2 超时→最终真失败 → 收尾回查 failed(mimo_safety_refusal)
    BV3 超时→收尾时仍 running → 非终态 wait_timeout
    BV4 正常成功 → completed（不受影响）
    BV5 假成功（succeeded 无落库）→ failed(verification_mismatch)
    """
    state = fresh_state()
    for i in range(1, 6):
        add_video(state, f"BV{i}", i)
    state["job_specs"]["BV1"] = [{"queue": ["running"] * 100000}]
    state["job_specs"]["BV2"] = [{"queue": ["running"] * 100000}]
    state["job_specs"]["BV3"] = [{"queue": ["running"] * 100000}]
    state["job_specs"]["BV4"] = [{"queue": ["running", "succeeded"],
                                  "landed_row": make_analysis_row(401)}]
    state["job_specs"]["BV5"] = [{"queue": ["succeeded"]}]
    _flip_job_after_timeout(state, "BV1", "succeeded", landed_row=make_analysis_row(101))
    _flip_job_after_timeout(state, "BV2", "failed",
                            error="模型 mimo / mimo-v2.5-pro 因（内容）安全风控拒答：内容涉及敏感")
    stub = Stub(state)
    stub.start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            bvids = [f"BV{i}" for i in range(1, 6)]
            code, out = run_driver(stub, tmp, "s10", bvids, timeout=1)
            items = load_state(tmp, "s10")["items"]
            actual = {b: (items[b]["status"], items[b].get("error_category") or "-") for b in bvids}
            expected = {
                "BV1": ("completed", "-"),
                "BV2": ("failed", "mimo_safety_refusal"),
                "BV3": ("pending", "wait_timeout"),
                "BV4": ("completed", "-"),
                "BV5": ("failed", "verification_mismatch"),
            }
            if actual != expected:
                return f"逐条比对不一致:\n  期望 {expected}\n  实际 {actual}\nout={out}"
            if code != 2 or "batch_incomplete" not in out:
                return f"BV3 未完结，收尾应为 batch_incomplete/exit=2: exit={code} out={out}"
            if items["BV1"].get("new_analysis_id") != 101 or items["BV4"].get("new_analysis_id") != 401:
                return f"落库 id 错误: BV1={items['BV1'].get('new_analysis_id')} BV4={items['BV4'].get('new_analysis_id')}"
            if state["posts"].get("BV1") != 1 or state["posts"].get("BV4") != 1:
                return f"触发次数错误: posts={state['posts']}"
            return None
    finally:
        stub.stop()


def s6_crash_and_resume() -> str | None:
    state = fresh_state()
    add_video(state, "BV1", 1)
    add_video(state, "BV2", 2)
    state["job_specs"]["BV1"] = [
        {"queue": ["succeeded"], "landed_row": make_analysis_row(101)},
    ]
    state["job_specs"]["BV2"] = [
        {"queue": ["succeeded"], "landed_row": make_analysis_row(201)},
    ]
    stub = Stub(state)
    stub.start()

    # run1：BV1 完成后、BV2 第一次请求时把服务掐死（模拟批次中途服务挂掉）
    def hook(path: str):
        if "BV2" in path and state["posts"].get("BV1") == 1:
            state["hook"] = None  # 只掐一次
            threading.Thread(target=lambda: (time.sleep(0.05), stub.stop()), daemon=True).start()
            return "drop"
        return None

    state["hook"] = hook
    try:
        with tempfile.TemporaryDirectory() as tmp:
            code1, out1 = run_driver(stub, tmp, "s6", ["BV1", "BV2"], grace=1)
            if code1 != 2:
                return f"run1 exit={code1}（应为 2）out={out1}"
            if "batch_incomplete" not in out1 or "batch_finished" in out1:
                return f"run1 收尾口径错误: {out1}"
            if state["posts"].get("BV2"):
                return "服务已挂，BV2 不应有触发请求"

            # 服务恢复，重跑同一命令：BV1 跳过不重触发，BV2 续跑成功
            stub.restart()
            code2, out2 = run_driver(stub, tmp, "s6", ["BV1", "BV2"], grace=1)
            if code2 != 0:
                return f"run2 exit={code2} out={out2}"
            if "batch_finished" not in out2:
                return f"run2 缺 batch_finished: {out2}"
            if state["posts"].get("BV1") != 1:
                return f"BV1 已完成却被重复触发: posts={state['posts']}"
            if state["posts"].get("BV2") != 1:
                return f"BV2 触发次数错误: posts={state['posts']}"
            items = load_state(tmp, "s6")["items"]
            if items["BV1"]["status"] != "completed" or items["BV2"]["status"] != "completed":
                return f"items={items}"
            return None
    finally:
        if stub.httpd:
            stub.stop()


def s11_service_job_access_token() -> str | None:
    """服务批次只靠创建响应的 job token 轮询；终态 state/report/控制台均不留令牌。"""
    state = fresh_state()
    state["require_job_access_token"] = True
    add_video(state, "BV1", 1)
    state["job_specs"]["BV1"] = [
        {"queue": ["running", "succeeded"], "landed_row": make_analysis_row(101)},
    ]
    stub = Stub(state)
    stub.start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            code, out = run_driver(stub, tmp, "s11", ["BV1"])
            if code != 0:
                return f"exit={code} out={out}"
            job_id = state["current_jobs"]["BV1"]
            expected = state["jobs"][job_id]["access_token"]
            supplied = [row["token"] for row in state["job_access_headers"] if row["job_id"] == job_id]
            if not supplied or any(token != expected for token in supplied):
                return f"轮询未显式带创建响应的 job token: {supplied!r}"
            state_text = (Path(tmp) / "batch_run_s11_state.json").read_text(encoding="utf-8")
            report_text = (Path(tmp) / "batch_run_s11_report.json").read_text(encoding="utf-8")
            if expected in state_text or expected in report_text or expected in out:
                return "终态 job token 被写入 state、报告或控制台输出"
            return None
    finally:
        stub.stop()


def s12_service_job_token_crash_resume() -> str | None:
    """模拟驱动退出：私有 state 恢复原 job 轮询，且不重 POST/dedup 取新令牌。"""
    state = fresh_state()
    state["require_job_access_token"] = True
    add_video(state, "BV1", 1)
    state["job_specs"]["BV1"] = [{"queue": ["running"] * 1000}]
    stub = Stub(state)
    stub.start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            # 第一进程只跑到超时，留下 active job + 私有恢复令牌，等同驱动退出。
            code1, out1 = run_driver(stub, tmp, "s12", ["BV1"], timeout=0)
            if code1 != 2 or "batch_incomplete" not in out1:
                return f"第一进程应留下未完结断点: exit={code1} out={out1}"
            job_id = state["current_jobs"]["BV1"]
            expected = state["jobs"][job_id]["access_token"]
            state_path = Path(tmp) / "batch_run_s12_state.json"
            report_path = Path(tmp) / "batch_run_s12_report.json"
            checkpoint = load_state(tmp, "s12")
            if checkpoint.get("job_access_tokens") != {job_id: expected}:
                return f"活跃 job token 未单独保存到 state: {checkpoint}"
            if stat.S_IMODE(state_path.stat().st_mode) != 0o600:
                return f"state 文件权限不是 0600: {oct(stat.S_IMODE(state_path.stat().st_mode))}"
            if expected in report_path.read_text(encoding="utf-8") or expected in out1:
                return "活跃 job token 泄漏到普通报告或控制台"

            # 无 token / 错 token 均不能读取；服务令牌本身绝不是万能读权限。
            no_token_client = driver.Client(f"http://127.0.0.1:{stub.port}", service_token="stub-service")
            wrong_token_client = driver.Client(f"http://127.0.0.1:{stub.port}", service_token="stub-service")
            wrong_token_client.restore_job_access_tokens({job_id: "wrong-token"})
            for label, client in (("无令牌", no_token_client), ("错令牌", wrong_token_client)):
                try:
                    client.get_job(job_id)
                except driver.HttpError as exc:
                    if exc.status != 404:
                        return f"{label}读取应 404，实际 {exc}"
                else:
                    return f"{label}读取不应成功"

            # 第二进程从同一 state 恢复。任务随后终态；必须直接轮询旧 job，不得再 POST。
            headers_before_resume = len(state["job_access_headers"])
            state["jobs"][job_id]["queue"] = ["succeeded"]
            state["jobs"][job_id]["landed_row"] = make_analysis_row(101)
            code2, out2 = run_driver(stub, tmp, "s12", ["BV1"])
            if code2 != 0 or "batch_finished" not in out2:
                return f"恢复进程应完成: exit={code2} out={out2}"
            if state["posts"].get("BV1") != 1:
                return f"恢复错误地再次 POST（可能命中 dedup）：posts={state['posts']}"
            supplied = [
                row["token"] for row in state["job_access_headers"][headers_before_resume:]
                if row["job_id"] == job_id
            ]
            if not supplied or any(token != expected for token in supplied if token):
                return f"恢复轮询未使用正确 token: {supplied!r}"
            final_state_text = state_path.read_text(encoding="utf-8")
            final_report_text = report_path.read_text(encoding="utf-8")
            if expected in final_state_text or expected in final_report_text or expected in out2:
                return "终态后 token 未清除，或泄漏到普通输出"
            if "job_access_tokens" in load_state(tmp, "s12"):
                return "终态 state 仍保留 job_access_tokens"
            return None
    finally:
        stub.stop()


def s13_legacy_state_missing_job_token() -> str | None:
    """旧 runner 没存 token 时，必须如实停住，不能重 POST/dedup 后假装可恢复。"""
    state = fresh_state()
    state["require_job_access_token"] = True
    add_video(state, "BV1", 1)
    job_id = "legacy-running-job"
    expected_token = "stub-job-token-legacy-running-job"
    state["jobs"][job_id] = {
        "bvid": "BV1", "queue": ["running"] * 1000,
        "error": None, "landed_row": None, "landed_added": False,
        "access_token": expected_token,
    }
    stub = Stub(state)
    stub.start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "batch_run_s13_state.json"
            # 模拟旧 runner 留下的运行中任务：有 job_id，却没有 job_access_tokens。
            state_path.write_text(json.dumps({
                "name": "s13", "items": {
                    "BV1": {"bvid": "BV1", "status": "pending", "job_id": job_id,
                            "baseline_analysis_id": 100},
                },
            }), encoding="utf-8")
            state_path.chmod(0o644)

            code1, out1 = run_driver(stub, tmp, "s13", ["BV1"])
            saved = load_state(tmp, "s13")
            rec = saved["items"]["BV1"]
            report_text = (Path(tmp) / "batch_run_s13_report.json").read_text(encoding="utf-8")
            if code1 != 2 or "batch_incomplete" not in out1:
                return f"旧 state 缺凭证应如实未完结: exit={code1} out={out1}"
            if rec.get("status") != "interrupted" or rec.get("error_category") != driver.JOB_ACCESS_TOKEN_MISSING:
                return f"旧 state 定性错误: {rec}"
            if rec.get("job_id") != job_id:
                return f"旧 job_id 未保留: {rec}"
            if state["posts"].get("BV1") or state["job_access_headers"]:
                return f"缺凭证却发生 POST/GET 读取: posts={state['posts']} headers={state['job_access_headers']}"
            if stat.S_IMODE(state_path.stat().st_mode) != 0o600:
                return f"旧 state 恢复后权限不是 0600: {oct(stat.S_IMODE(state_path.stat().st_mode))}"
            if expected_token in state_path.read_text(encoding="utf-8") or expected_token in report_text or expected_token in out1:
                return "旧 state 凭证缺失场景泄漏了 job token"
            report = json.loads(report_text)
            if report["completed_count"] or report["failed_count"] or report["non_terminal_count"] != 1:
                return f"旧 state 成功/失败会计误报: {report}"
            if "未保存创建时的一次性 job_access_token" not in rec.get("error", ""):
                return f"缺少如实错误表达: {rec}"

            # 重跑也必须停在同一条记录，不能第二次才偷偷 POST。
            code2, out2 = run_driver(stub, tmp, "s13", ["BV1"])
            if code2 != 2 or state["posts"].get("BV1") or state["job_access_headers"]:
                return f"重复恢复错误地触发/读取 job: exit={code2} posts={state['posts']} headers={state['job_access_headers']} out={out2}"
            if expected_token in out2:
                return "重复恢复控制台泄漏 job token"
            return None
    finally:
        stub.stop()


def s14_legacy_state_missing_job_token_but_landed() -> str | None:
    """旧 state 虽无凭证，公开可见的新产出仍必须按既有规则如实转正。"""
    state = fresh_state()
    state["require_job_access_token"] = True
    add_video(state, "BV1", 1)
    state["versions"]["BV1"].insert(0, make_analysis_row(101))
    job_id = "legacy-landed-job"
    expected_token = "stub-job-token-legacy-landed-job"
    state["jobs"][job_id] = {
        "bvid": "BV1", "queue": ["running"],
        "error": None, "landed_row": None, "landed_added": False,
        "access_token": expected_token,
    }
    stub = Stub(state)
    stub.start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "batch_run_s14_state.json"
            state_path.write_text(json.dumps({
                "name": "s14", "items": {
                    "BV1": {"bvid": "BV1", "status": "pending", "job_id": job_id,
                            "baseline_analysis_id": 100},
                },
            }), encoding="utf-8")
            code, out = run_driver(stub, tmp, "s14", ["BV1"])
            saved = load_state(tmp, "s14")
            rec = saved["items"]["BV1"]
            report = json.loads((Path(tmp) / "batch_run_s14_report.json").read_text(encoding="utf-8"))
            if code != 0 or "batch_finished" not in out:
                return f"落库旧 state 应转正: exit={code} out={out}"
            if rec.get("status") != "completed" or rec.get("new_analysis_id") != 101:
                return f"落库转正结果错误: {rec}"
            if report["completed_count"] != 1 or report["failed_count"] or report["non_terminal_count"]:
                return f"落库转正会计错误: {report}"
            if state["posts"].get("BV1") or state["job_access_headers"]:
                return f"落库核对不应 POST/读取 job: posts={state['posts']} headers={state['job_access_headers']}"
            if expected_token in state_path.read_text(encoding="utf-8") or expected_token in out:
                return "落库旧 state 场景泄漏 job token"
            return None
    finally:
        stub.stop()


def s15_legacy_state_missing_job_token_structure_pending() -> str | None:
    """公开产出已落库但结构未终态时，保留 structure_pending，且不读取无凭证 job。"""
    state = fresh_state()
    state["require_job_access_token"] = True
    add_video(state, "BV1", 1)
    state["versions"]["BV1"].insert(0, make_analysis_row(101, structure_status="running"))
    job_id = "legacy-structure-running-job"
    expected_token = "stub-job-token-legacy-structure-running-job"
    state["jobs"][job_id] = {
        "bvid": "BV1", "queue": ["running"],
        "error": None, "landed_row": None, "landed_added": False,
        "access_token": expected_token,
    }
    stub = Stub(state)
    stub.start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "batch_run_s15_state.json"
            state_path.write_text(json.dumps({
                "name": "s15", "items": {
                    "BV1": {"bvid": "BV1", "status": "pending", "job_id": job_id,
                            "baseline_analysis_id": 100},
                },
            }), encoding="utf-8")
            code, out = run_driver(stub, tmp, "s15", ["BV1"])
            saved = load_state(tmp, "s15")
            rec = saved["items"]["BV1"]
            report = json.loads((Path(tmp) / "batch_run_s15_report.json").read_text(encoding="utf-8"))
            if code != 2 or "batch_incomplete" not in out:
                return f"结构未终态应保持未完结: exit={code} out={out}"
            if rec.get("status") != "pending" or rec.get("error_category") != "structure_pending":
                return f"结构未终态定性错误: {rec}"
            if rec.get("structure_status") != "running" or not rec.get("job_access_token_unavailable"):
                return f"结构状态或无凭证标记丢失: {rec}"
            if report["completed_count"] or report["failed_count"] or report["non_terminal_count"] != 1:
                return f"结构未终态会计误报: {report}"
            if state["posts"].get("BV1") or state["job_access_headers"]:
                return f"结构未终态不应 POST/读取 job: posts={state['posts']} headers={state['job_access_headers']}"
            if expected_token in state_path.read_text(encoding="utf-8") or expected_token in out:
                return "结构未终态旧 state 场景泄漏 job token"
            return None
    finally:
        stub.stop()


SCENARIOS = [
    ("s1 正常成功", s1_normal),
    ("s2 安全风控拒答", s2_safety_refusal),
    ("s3 重启但已落库→按落库为准", s3_restart_but_landed),
    ("s4 重启未落库→自动重触发", s4_restart_not_landed_retrigger),
    ("s5 超时但job仍跑→非终态(E19)", s5_timeout_still_running),
    ("s6 中途挂掉→incomplete→续跑", s6_crash_and_resume),
    ("s7 超时后真成功→回查转completed(E19)", s7_timeout_then_success),
    ("s8 超时后真失败→回查判failed", s8_timeout_then_failure),
    ("s9 假成功防护→verification_mismatch", s9_fake_success_guard),
    ("s10 单批五种形态混合逐条定性(E19)", s10_mixed_batch),
    ("s11 服务job令牌终态清除且不泄漏", s11_service_job_access_token),
    ("s12 服务job令牌崩溃恢复、隔离与终态清除", s12_service_job_token_crash_resume),
    ("s13 旧state缺job凭证→如实中断且不重触发", s13_legacy_state_missing_job_token),
    ("s14 旧state缺job凭证但已落库→公开核对转正", s14_legacy_state_missing_job_token_but_landed),
    ("s15 旧state缺job凭证但结构未终态→保持pending", s15_legacy_state_missing_job_token_structure_pending),
    ("s16 已记账拒答不重触发，继续下一篇", s16_recorded_refusal_continues_batch),
]


def main() -> int:
    failures = 0
    for name, fn in SCENARIOS:
        try:
            err = fn()
        except Exception:
            err = "异常:\n" + traceback.format_exc()
        if err:
            failures += 1
            print(f"FAIL {name}\n  {err}")
        else:
            print(f"PASS {name}")
    print(f"\n{len(SCENARIOS) - failures}/{len(SCENARIOS)} 通过")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
