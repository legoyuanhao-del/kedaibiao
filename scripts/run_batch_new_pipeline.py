#!/usr/bin/env python3
"""批量触发完整三段式分析（写作 + 结构化 2A-2D）的 HTTP 驱动脚本。

用法：
    # 在 VPS 本机运行（推荐）：使用服务端令牌认证
    export BLIH_SERVICE_TOKEN=your_secret_token_here
    .venv/bin/python scripts/run_batch_new_pipeline.py --bvids BV1xx,BV1yy
    
    # 或者直接通过命令行参数传递令牌
    .venv/bin/python scripts/run_batch_new_pipeline.py --bvids BV1xx,BV1yy --service-token your_secret_token_here
    
    # 其他用法
    .venv/bin/python scripts/run_batch_new_pipeline.py --file bvids.txt --name batch3
    # 中断/重启后直接重跑同一命令即断点续跑；--fresh 从头再来

在 VPS 本机运行说明：
- 服务端令牌认证只接受来自 127.0.0.1 的请求，因此批量脚本必须在 VPS 本机上运行
- 令牌从环境变量 BLIH_SERVICE_TOKEN 或命令行参数 --service-token 读取
- 令牌优先级：--service-token > BLIH_SERVICE_TOKEN > BLIH_API_TOKEN
- 服务端令牌认证使用平台默认模型路由，不改变计费和 provider 回退逻辑

约束（历史教训，勿破）：
- 只通过 app 内 HTTP 端点驱动：分析在已运行的 uvicorn 进程里执行。
  绝不 standalone import app 直接调 LLM（VPS 上会在议题归一化处卡死）。
- 绝不直连 SQLite：job 状态走 GET /api/jobs/{id}，落库核对走
  GET /api/videos/{bvid}（公开读，返回 video + analyses 全列）。
  注意：/api/videos/{bvid}/analysis-versions 是 18B/E5-3 起管理员专属（产品方冻结语义），
  批次只带服务令牌（只放行、不授予身份）过不去，驱动一律不得调它。
- 收尾诚实：全部条目到达终态（completed/failed）才打印 batch_finished；
  否则打印 batch_incomplete。2026-08-09 "6+8" 事故就是服务重启中断后
  脚本照样打印 batch_finished 导致误判（docs/handoff-2026-08-10.md §4.2）。
- 区分「驱动不等了」与「任务失败了」（E19/J6，2026-08-18）：驱动只是 HTTP 客户端，
  单条等待超限（--timeout）时 job 仍在 worker 里跑——记非终态 wait_timeout，
  不记 failed；批次收尾统一回查（_recheck_non_terminal）：重查 job 终态 + 落库核对，
  已落库转 completed、真失败记 failed、仍在跑如实报「未完结」，不二值化。
  假成功防护不削弱：job 报 succeeded 但基线后无新行，仍判 failed(verification_mismatch)。

断点续跑语义：
- state 文件每跑完一条立即落盘（data/reports/batch_run_<name>_state.json）。
- 重跑同一命令：completed 且库里核对得到的条目跳过；failed/pending（已触发过的）
  一律先核对落库再决定重跑，interrupted/running 直接重跑。--fresh 忽略旧 state。
- 服务重启：uvicorn 启动时会把 queued/running job 一刀切标 failed
  （error 含"服务重启"）。本脚本对此先核对落库——分析已落库记 completed
  （#370 先例：job failed 但分析其实在），未落库自动重触发（上限 --max-retrigger）。

鉴权（二选一，服务端令牌优先）：
- 服务端令牌（推荐，无需人工登录）：--service-token 或环境变量 BLIH_SERVICE_TOKEN，
  以 X-Service-Token 头发送。服务端只接受来自 127.0.0.1 的请求，故必须在 VPS 本机跑。
- 用户登录态：环境变量 BLIH_API_TOKEN，以 Authorization: Bearer 发送。
任务状态读取不是公开能力：服务端令牌触发的 job 会在创建响应中附带一次性
job_access_token。驱动把**仍在运行**任务的令牌保存到受控断点 state（文件强制
0600），以便进程崩溃后能直接恢复轮询；终态立即从 state 清除。令牌绝不进入
普通报告、控制台或条目明细，GET /api/jobs/{id} 仍显式使用 X-Job-Access-Token。
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STATE_DIR = ROOT / "data" / "reports"
DEFAULT_BASE_URL = "http://127.0.0.1:18765"
TYPED_PREFIX = "typed-writing:"
TERMINAL_STATUSES = {"completed", "failed", "skipped"}
JOB_TERMINAL = {"completed", "succeeded", "failed"}
RESTART_MARKER = "服务重启"
JOB_ACCESS_TOKEN_MISSING = "job_access_token_missing"


def _now(fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    return datetime.now().strftime(fmt)


class ServerDown(Exception):
    """连接被拒绝/重置/超时：服务不可用（可能在重启）。"""


class HttpError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:300]}")
        self.status = status
        self.body = body


class Client:
    """对 app HTTP 端点的最小封装。"""

    def __init__(self, base_url: str, token: str = "", service_token: str = ""):
        self.base_url = base_url.rstrip("/")
        self.token = token                  # 用户登录态 → Authorization: Bearer
        self.service_token = service_token  # 服务端令牌 → X-Service-Token（只在本机有效）
        # 仅保存当前批次持有的 job 凭证；启动时会从受控 state 恢复活跃任务的令牌。
        self._job_access_tokens: dict[str, str] = {}

    def request(self, method: str, path: str, body: dict | None = None, timeout: int = 30,
                headers_extra: dict[str, str] | None = None) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if self.service_token:
            headers["X-Service-Token"] = self.service_token
        if headers_extra:
            headers.update(headers_extra)
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise HttpError(exc.code, exc.read().decode("utf-8", "replace")) from exc
        except (urllib.error.URLError, ConnectionError, socket.timeout, TimeoutError) as exc:
            raise ServerDown(str(exc)) from exc

    def trigger_reanalyze(self, bvid: str) -> dict[str, Any]:
        return self._remember_job_access_token(
            self.request("POST", f"/api/videos/{bvid}/reanalyze-async", body={}),
        )

    def trigger_classify(self, bvid: str, force: bool = False) -> dict[str, Any]:
        """只补齐到分类完成，不生成类型化分析（约 3 分钟 vs 全链路 10 分钟）。"""
        suffix = "?force=true" if force else ""
        return self._remember_job_access_token(self.request("POST", f"/api/videos/{bvid}/classify-async{suffix}", body={}))

    def get_job(self, job_id: str) -> dict[str, Any]:
        normalized_job_id = str(job_id)
        token = self._job_access_tokens.get(normalized_job_id)
        headers = {"X-Job-Access-Token": token} if token else None
        response = self.request("GET", f"/api/jobs/{job_id}", headers_extra=headers)
        if str(response.get("status") or "") in JOB_TERMINAL:
            # 任务终态后，不继续在进程内保留可读凭证；下次保存 state 也会一并清除。
            self._job_access_tokens.pop(normalized_job_id, None)
        return response

    def get_job_access_token(self, job_id: str) -> str | None:
        """只供受控 state 同步使用；调用方绝不可打印或塞入报告。"""
        return self._job_access_tokens.get(str(job_id))

    def restore_job_access_tokens(self, tokens: dict[str, Any] | None) -> None:
        """从私有断点 state 恢复仍活跃 job 的凭证。"""
        self._job_access_tokens = {
            str(job_id): token
            for job_id, token in (tokens or {}).items()
            if str(job_id).strip() and isinstance(token, str) and token
        }

    def _remember_job_access_token(self, response: dict[str, Any]) -> dict[str, Any]:
        """从刚刚的创建响应取令牌，仅在内存按 job_id 关联。"""
        job_id = str(response.get("job_id") or "").strip()
        access_token = response.get("job_access_token")
        if job_id and isinstance(access_token, str) and access_token:
            self._job_access_tokens[job_id] = access_token
        return response

    def get_video_detail(self, bvid: str) -> dict[str, Any]:
        """公开读视频详情基线：GET /api/videos/{bvid}（无需管理员身份，服务令牌/匿名可读）。

        返回 {video, analyses, ...}；analyses 为该视频官方分析行（含 id/prompt_template_id，
        按 id DESC）。E18：驱动不再调 /api/videos/{bvid}/analysis-versions——那是 18B/E5-3
        起管理员专属（产品方冻结语义），批次只带服务令牌（只放行、不授予身份）过不去。
        """
        return self.request("GET", f"/api/videos/{bvid}")

    def get_classification(self, bvid: str) -> dict[str, Any]:
        """B5：公开读当前知识分类（非知识类/未分类 → 正确地不生成分析，应记 skipped 而非 failed）。"""
        return self.request("GET", f"/api/knowledge/videos/{bvid}/classification")

    def ping(self) -> None:
        self.request("GET", "/api/jobs?limit=1", timeout=10)


# ---------------------------------------------------------------- 错误分类

def _classify_error(error: str) -> tuple[str, str]:
    """把模型/调用错误粗分为几类，并给出可读的失败原因说明。

    当前任务默认首选 MIMO；回退只在 MIMO 触发内容安全风控时发生。因此：
    - 最终错误来自回退厂商（如 deepseek）余额/权限类失败，可反推 MIMO 因政治/敏感内容拒答。
    - 直接包含 MIMO 名 + 安全/风控/拒答关键词，视为政治/内容安全拒绝。
    - 超时、连接类错误视为访问临时波动。
    """
    e = (error or "").lower()

    if "模型因内容安全限制拒答，本环节已记录并跳过" in e:
        return "safety_refusal", "模型安全拒答，该环节已交由管理员处理"

    # 1) 所有可用模型都因安全风控拒答（无可用回退）
    if "所有可用模型都因安全风控拒答" in (error or ""):
        return "mimo_safety_refusal", "MIMO 及所有备用模型均因安全/政治敏感内容拒答"

    # 2) MIMO 已安全拒答，回退到备用厂商后因余额/权限失败
    if ("insufficient balance" in e or "402" in e or "api key" in e or "权限" in e or "账号" in e) and (
        "deepseek" in e or "fallback" in e or "备用" in e
    ):
        return "mimo_safety_refusal_backup_failed", (
            "MIMO 因政治/敏感内容触发安全风控；回退到备用模型后失败（余额/权限/API Key）。"
            "根本原因是 MIMO 安全拒答，不是临时网络波动。"
        )

    # 3) MIMO 直接返回安全/政治拒答
    if "mimo" in e and any(
        k in e
        for k in (
            "safety", "安全", "风控", "内容审核", "political", "政治",
            "敏感", "拒绝回答", "refused", "high risk", "content policy",
        )
    ):
        return "mimo_safety_refusal", "MIMO 明确返回安全/政治敏感内容拒答"

    # 4) 超时
    if "timeout" in e or "timed out" in e:
        return "mimo_timeout", "调用超过单条时限仍未返回终态，视为临时波动/超时失败"

    # 5) 网络/连接/服务端瞬时错误
    if any(k in e for k in ("connection", "connect", "network", "dns", "unreachable",
                            "503", "504", "502", "网关", "gateway")):
        return "mimo_transient", "访问出现网络/服务端瞬时错误，可能为临时波动，可重试"

    return "other", f"未识别的错误类型，原文：{(error or '')[:200]}"


# ---------------------------------------------------------------- 落库核对与结果提取

def _typed_ids(versions: list[dict[str, Any]]) -> list[int]:
    ids = []
    for row in versions:
        if str(row.get("prompt_template_id") or "").startswith(TYPED_PREFIX):
            try:
                ids.append(int(row["id"]))
            except (KeyError, TypeError, ValueError):
                continue
    return ids


def _response_without_job_access_token(response: dict[str, Any]) -> dict[str, Any]:
    """异常文本可进 state/report/控制台时，绝不把创建响应中的明文凭证带出去。"""
    return {key: value for key, value in response.items() if key != "job_access_token"}


def _find_landed(versions: list[dict[str, Any]], baseline_id: int) -> dict[str, Any] | None:
    """基线之后新落库的 typed-writing 分析（id 更大者）。"""
    for row in versions:  # 端点按 id DESC 返回
        if str(row.get("prompt_template_id") or "").startswith(TYPED_PREFIX):
            try:
                if int(row["id"]) > baseline_id:
                    return row
            except (KeyError, TypeError, ValueError):
                continue
    return None


def _stage_report(structure: dict[str, Any]) -> dict[str, Any]:
    """从 content_json 的 structure 段提取 2A/2B/2C/2D 各阶段状态与实际 provider。"""
    metrics = structure.get("metrics") or {}
    stages = metrics.get("stages") or {}
    warnings = [str(w) for w in (structure.get("warnings") or [])]
    report: dict[str, Any] = {}

    s2a = stages.get("2a")
    if s2a:
        report["2A"] = {
            "status": "ok",
            "relation_candidates": s2a.get("relation_candidate_count"),
            "semantic_candidates": s2a.get("semantic_candidate_count"),
            "duration_ms": s2a.get("duration_ms"),
        }
    else:
        report["2A"] = {"status": "missing"}

    providers: set[str] = set()
    for key, label in (("2b", "2B"), ("2c", "2C"), ("2p", "2D")):
        s = stages.get(key)
        if not s:
            report[label] = {"status": "missing"}
            continue
        batches = s.get("batches") or []
        for b in batches:
            if b.get("provider"):
                providers.add(str(b["provider"]))
        failed = [w for w in warnings if w.startswith(f"{key}_batch_") and "_failed" in w]
        batch_count = int(s.get("batch_count") or 0)
        if batch_count == 0:
            # 2D(2p) 是股票汇总专属批，普通视频没有属正常
            status = "skipped" if key == "2p" else "empty"
        elif failed and len(failed) >= batch_count:
            status = "failed"
        elif failed:
            status = "partial"
        else:
            status = "ok"
        report[label] = {
            "status": status,
            "batch_count": batch_count,
            "failed_batches": len(failed),
            "providers": sorted({str(b.get("provider")) for b in batches if b.get("provider")}),
        }
    report["_providers"] = sorted(providers)
    return report


def _fill_from_analysis(record: dict[str, Any], row: dict[str, Any]) -> None:
    """用落库的分析行回填记录：新分析 id / 实际 provider / 2A-2D 各阶段状态。"""
    record["new_analysis_id"] = row.get("id")
    record["prompt_template_id"] = row.get("prompt_template_id")
    record["writing_provider"] = row.get("model_provider")
    record["writing_model"] = row.get("model_name")
    # C7：报告字段契约——显式带 model_provider/model_name（与 writing_* 同值，命名对齐任务书）
    record["model_provider"] = row.get("model_provider")
    record["model_name"] = row.get("model_name")
    record["markdown_length"] = len(row.get("content_markdown") or "")
    parsed: dict[str, Any] = {}
    try:
        parsed = json.loads(row.get("content_json") or "{}")
    except (json.JSONDecodeError, TypeError):
        pass
    record["pipeline_version"] = parsed.get("pipeline_version")
    structure = parsed.get("structure") or {}
    record["structure_status"] = structure.get("status")
    # B10：结构化失败原因（structure.warnings，如模型拒答/解析失败），供 failed 判据带原因
    record["structure_warnings"] = [str(w) for w in (structure.get("warnings") or [])]
    stages = _stage_report(structure)
    record["stages"] = {k: v for k, v in stages.items() if not k.startswith("_")}
    record["struct_providers"] = stages.get("_providers") or []
    # C7：回退可见性——以落库的 model_meta 为准（写作 pass 写入），
    # 不再用 "provider != mimo 即回退" 的旧启发式（它不知道原计划是谁，
    # 且会把 structuring 里某批 deepseek 误标成整篇回退）。
    # 旧数据没有 model_meta：fallback_used 置 None，绝不显示成"发生了回退"。
    _meta = parsed.get("model_meta")
    if isinstance(_meta, dict) and _meta.get("fallback_used") is not None:
        record["fallback_used"] = bool(_meta.get("fallback_used"))
        record["planned_provider"] = _meta.get("planned_provider")
        record["planned_model"] = _meta.get("planned_model")
    else:
        record["fallback_used"] = None
        record["planned_provider"] = None
        record["planned_model"] = None


# B10：结构化的非终态状态——写作已落库但结构化还没跑完（旧版会把它误记 completed）
STRUCTURE_NON_TERMINAL = {"pending", "running"}


def _structure_outcome(record: dict[str, Any]) -> tuple[str, str]:
    """B10：分析落库后的完成判据（与 4D/B6 的 classification 判据同族，只读不重写）。

    按 structure.status 定类别，返回 (类别, 说明)：
    - ('completed', '')  structure=completed（结构化全部跑完）；
       partial（部分批失败但已跑完，终态，组件存在）与缺失（旧 job 没有 structure 段，
       那是旧管道的正常形态，无后续可等）也按终态计 completed——但它们的状态值照常写进报告，
       读者仍能从 structure_status/stages 看出真值；
    - ('pending', '')    structure=pending/running——结构化还没跑完，非终态；
       未知状态同样按非终态处理（宁可报未完结，也不假成功）；
    - ('failed', reason) structure=failed——结构化失败，带原因（structure.warnings）。
    """
    status = str(record.get("structure_status") or "").strip()
    if status == "partial":
        # partial 仍是终态、组件存在，所以记 completed（不属于 B10 那种"还没跑完就报成功"）。
        # 但它意味着**产出可能是残的**，必须在报告里喊出来——2026-08-13 台儿庄 #502 就是 partial：
        # 2B 首批 TimeoutError，丢了 role_relation 与 evidence_check 两类组件，页面读起来
        # "变成一篇普通文章"。当时批次报告只说 completed，管理线程直接拿去给产品方看，
        # 产品方据此判了骨架不合格——是回查 content_json 才发现产出本身是坏的。
        # 教训：**残缺的产出不能用来判断设计好坏**，所以 partial 不能只藏在 structure_status 里。
        warnings = [str(w) for w in (record.get("structure_warnings") or [])]
        bad = [w for w in warnings if any(k in w.lower() for k in ("fail", "timeout", "abort"))]
        return "completed", "structure=partial：%d 条结构化告警（失败类 %d），产出可能残缺，判断质量前先核对组件" % (
            len(warnings), len(bad),
        )
    if status in ("completed", ""):
        return "completed", ""
    if status in STRUCTURE_NON_TERMINAL:
        return "pending", ""
    if status == "failed":
        warnings = [str(w) for w in (record.get("structure_warnings") or [])]
        reason = warnings[0] if warnings else "structure failed"
        return "failed", reason[:300]
    return "pending", ""


# ---------------------------------------------------------------- 轮询与服务重启

def _wait_server_back(client: Client, grace_seconds: int, poll_seconds: float = 15) -> bool:
    """服务不可达时等待其恢复（重启窗口），上限 grace 秒。"""
    print(f"[{_now()}]   服务不可达，等待恢复（上限 {grace_seconds}s）...", flush=True)
    deadline = time.time() + grace_seconds
    while time.time() < deadline:
        time.sleep(poll_seconds)
        try:
            client.ping()
            print(f"[{_now()}]   服务已恢复", flush=True)
            return True
        except ServerDown:
            continue
        except HttpError:
            # 能返回 HTTP 错误说明进程已起来
            return True
    return False


def _poll_job(client: Client, job_id: str, timeout_seconds: int, poll_seconds: float,
              grace_seconds: int, server_poll_seconds: float = 15) -> tuple[str, dict[str, Any] | None, bool]:
    """轮询 job 到终态。返回 (outcome, job, saw_server_down)。

    outcome: succeeded / failed / not_found / timeout / server_lost
    """
    deadline = time.time() + timeout_seconds
    saw_server_down = False
    while time.time() < deadline:
        try:
            job = client.get_job(job_id)
        except HttpError as exc:
            if exc.status == 404:
                return "not_found", None, saw_server_down
            raise
        except ServerDown:
            saw_server_down = True
            if not _wait_server_back(client, grace_seconds, server_poll_seconds):
                return "server_lost", None, saw_server_down
            continue
        status = str(job.get("status") or "")
        if status in JOB_TERMINAL:
            return ("failed" if status == "failed" else "succeeded"), job, saw_server_down
        time.sleep(poll_seconds)

    # 死线后最终检查，减少"刚好超时"的误失败
    try:
        job = client.get_job(job_id)
        status = str(job.get("status") or "")
        if status in JOB_TERMINAL:
            return ("failed" if status == "failed" else "succeeded"), job, saw_server_down
    except ServerDown:
        saw_server_down = True
        if _wait_server_back(client, grace_seconds, server_poll_seconds):
            try:
                job = client.get_job(job_id)
                status = str(job.get("status") or "")
                if status in JOB_TERMINAL:
                    return ("failed" if status == "failed" else "succeeded"), job, saw_server_down
            except (ServerDown, HttpError):
                pass
        return "server_lost", None, saw_server_down
    except HttpError as exc:
        if exc.status == 404:
            return "not_found", None, saw_server_down
        raise
    return "timeout", None, saw_server_down


# ---------------------------------------------------------------- 单条执行

def _run_one(
    client: Client, bvid: str, record: dict[str, Any], args: argparse.Namespace,
    state_dir: Path, state: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """跑单条。返回 (record, abort_batch)。abort_batch=True 表示服务长时间不可达，应终止整批。"""
    record.setdefault("attempts", 0)
    record["status"] = "running"
    record["started_at"] = _now()
    resume_job_id = str(record.get("job_id") or "").strip()
    # 只有拿着上次 state 中的专属凭证，才可直接恢复该 job；不能靠 service token
    # 或“已知 job id”读取。没有凭证时保持旧的触发/错误流程，绝不假称去重会补发它。
    resume_existing_job = bool(resume_job_id and client.get_job_access_token(resume_job_id))
    saved_baseline_id = int(record.get("baseline_analysis_id") or 0)

    while True:
        # 基线：触发前该视频最新 typed-writing 分析 id；结束后只认 id 更大的新行。
        # 来源改为公开读的 GET /api/videos/{bvid}（analyses 键）。analysis-versions 是
        # 18B/E5-3 起管理员专属（产品方冻结语义），批次只带服务令牌（只放行、不授予身份）过不去。
        try:
            versions_payload = client.get_video_detail(bvid)
        except HttpError as exc:
            if exc.status == 404:
                record["status"] = "failed"
                record["error"] = f"video not found: {bvid}"
                record["error_category"] = "video_not_found"
                record["error_note"] = "视频不在库中，无法分析"
                return record, False
            raise
        except ServerDown:
            if not _wait_server_back(client, args.server_grace, args.server_poll):
                record["status"] = "interrupted"
                record["error"] = "server unreachable beyond grace"
                record["error_note"] = "服务长时间不可达，批次中止；服务恢复后重跑同一命令可续跑"
                return record, True
            continue
        video = versions_payload.get("video") or {}
        record["video_id"] = video.get("id")
        record["title"] = video.get("title")
        versions = versions_payload.get("analyses") or []
        baseline_id = saved_baseline_id if resume_existing_job else max(_typed_ids(versions), default=0)
        record["baseline_analysis_id"] = baseline_id

        if resume_existing_job:
            job_id = resume_job_id
            print(f"[{_now()}] {bvid} 恢复 job={job_id} baseline_analysis={baseline_id}", flush=True)
        else:
            # 新触发（端点可能返回 deduped job，但 deduped 响应不会重新发一次性凭证；
            # 已有 state 凭证的恢复分支必须在这里之前截住，不能依赖重 POST）。
            try:
                resp = (client.trigger_classify(bvid, args.force_classify)
                        if args.classify_only else client.trigger_reanalyze(bvid))
            except ServerDown:
                if not _wait_server_back(client, args.server_grace, args.server_poll):
                    record["status"] = "interrupted"
                    record["error"] = "server unreachable beyond grace during trigger"
                    record["error_note"] = "服务长时间不可达，批次中止；服务恢复后重跑同一命令可续跑"
                    return record, True
                continue
            except HttpError as exc:
                record["status"] = "failed"
                record["error"] = f"trigger rejected: {exc}"
                record["error_category"] = "auth_failed" if exc.status in {401, 403} else "trigger_rejected"
                record["error_note"] = ("鉴权失败：检查 BLIH_API_TOKEN" if exc.status in {401, 403}
                                        else "触发端点拒绝请求")
                # 鉴权问题后面每条都会一样失败，直接终止整批
                return record, exc.status in {401, 403}
            job_id = resp.get("job_id")
            if not job_id:
                record["status"] = "failed"
                record["error"] = f"no job_id returned: {_response_without_job_access_token(resp)}"
                record["error_category"] = "trigger_rejected"
                record["error_note"] = "触发端点未返回 job_id"
                return record, False
            job_id = str(job_id)
            record["job_id"] = job_id
            # 条目已由 main 提前挂入 items；此刻立即落盘 token，不能等整条跑完。
            _checkpoint_job_access_token(state_dir, state, client, job_id)
            print(f"[{_now()}] {bvid} job={job_id} baseline_analysis={baseline_id}", flush=True)

        outcome, job, saw_server_down = _poll_job(
            client, job_id, args.timeout, args.poll, args.server_grace, args.server_poll)

        # 只判分类模式：核对"有没有当前分类"，不看分析（分析本来就不会生成）
        if args.classify_only:
            # 4D/B6：完成判据必须读 classification_v2.status——判定失败 ≠ 成功
            clf_status, clf_err = _classification_outcome(job)
            if clf_status == "failed":
                record["status"] = "failed"
                record["error"] = f"classification failed: {clf_err}"
                record["error_category"] = "classification_failed"
                record["error_note"] = clf_err
                record["completed_at"] = _now()
                print(f"[{_now()}] {bvid} FAILED [classification_failed]: {clf_err}", flush=True)
                return record, False
            if clf_status == "ok" and _verify_classified(client, record):
                record["status"] = "completed"
                if outcome != "succeeded":
                    record["note"] = f"job 终态为 {outcome}，但分类已落库（按落库为准）"
                record["completed_at"] = _now()
                print(f"[{_now()}] {bvid} classified -> {record.get('knowledge_status')} "
                      f"| {record.get('node_name') or '无坐标'} | {record.get('analysis_type') or '-'} "
                      f"| conf={record.get('confidence')}", flush=True)
                return record, False
            # E19（J6 假失败侧）：驱动等待超限 ≠ 任务失败——分类 job 可能仍在跑。
            # 记非终态 wait_timeout，终态定性交给批次收尾回查（_recheck_non_terminal）。
            if outcome == "timeout":
                record["status"] = "pending"
                record["error_category"] = "wait_timeout"
                record["error"] = f"驱动等待 {args.timeout}s 超限，分类 job {job_id} 未达终态（任务可能仍在运行）"
                record["error_note"] = ("驱动不再等待 ≠ 任务失败；批次收尾会回查 job 终态与分类落库后再定性；"
                                        "重跑同一命令可续跑")
                print(f"[{_now()}] {bvid} PENDING [wait_timeout]: 驱动等待 {args.timeout}s 超限，"
                      f"分类 job {job_id} 未达终态（不计 failed，收尾回查定性）", flush=True)
                return record, False
            # missing（结果没带 classification_v2）：job 本身失败 → 按 job 失败报；
            # 若 job 成功但库中无真实分类（unclassified）→ 也是失败（没判出来）
            if outcome != "succeeded":
                record["status"] = "failed"
                record["error"] = str((job or {}).get("error") or "") or f"job {outcome}"
                record["error_category"] = "classify_job_failed"
                record["error_note"] = f"分类 job 失败且无 classification_v2 结果（{_classification_outcome(job)[0]}）"
            else:
                record["status"] = "failed"
                record["error"] = f"job {outcome} 且无真实当前分类落库（classification_v2={clf_status}）"
                record["error_category"] = "classify_failed"
                record["error_note"] = "判定未产出有效分类（unclassified/空），需人工排查"
            record["completed_at"] = _now()
            print(f"[{_now()}] {bvid} FAILED [{record['error_category']}]: {record['error']}", flush=True)
            return record, False

        # 4D/B6：判定失败（stage1/stage2 校验拦下）时，即使有分析落库也是失败——
        # 那条分析是基于旧分类/旧坐标生成的，不是本次重判的结果。
        clf_status, clf_err = _classification_outcome(job)
        if clf_status == "failed":
            record["status"] = "failed"
            record["error"] = f"classification failed: {clf_err}"
            record["error_category"] = "classification_failed"
            record["error_note"] = clf_err
            # B10：判定失败与结构化未完成可能同时发生——把已落库分析的 structure 状态
            # 也带上，两个原因都看得见，不被其中一个盖掉（仍是 failed，主因=判定失败）。
            try:
                _landed_probe = _find_landed(client.get_video_detail(bvid).get("analyses") or [], baseline_id)
                if _landed_probe:
                    _fill_from_analysis(record, _landed_probe)
                    record["note"] = (
                        f"判定失败；同时新分析 #{record.get('new_analysis_id')} 已落库，"
                        f"structure={record.get('structure_status') or '（无 structure 段）'}"
                    )
            except (ServerDown, HttpError):
                pass
            record["completed_at"] = _now()
            print(f"[{_now()}] {bvid} FAILED [classification_failed]: {clf_err}"
                  f"{(' | ' + record.get('note') or '') if record.get('note') else ''}", flush=True)
            return record, False

        # 任何终态都先核对落库：job 失败/超时/消失但分析可能已落库（#370 先例）
        landed = None
        try:
            landed = _find_landed(client.get_video_detail(bvid).get("analyses") or [], baseline_id)
        except ServerDown:
            if _wait_server_back(client, args.server_grace, args.server_poll):
                try:
                    landed = _find_landed(client.get_video_detail(bvid).get("analyses") or [], baseline_id)
                except (ServerDown, HttpError):
                    landed = None
        if landed:
            _fill_from_analysis(record, landed)
            # B10：分析落库不等于完成——structure 非终态（pending/running）时不得计 completed。
            struct_kind, struct_reason = _structure_outcome(record)
            if struct_kind == "pending":
                record["status"] = "pending"
                record["error_category"] = "structure_pending"
                record["error"] = (
                    f"写作已落库但结构化未跑完（structure={record.get('structure_status')}），"
                    f"job 终态为 {outcome}"
                )
                record["error_note"] = "结构化还在进行或中途停止；批次按未完结报，重跑同一命令可续跑"
                print(f"[{_now()}] {bvid} PENDING [structure_pending]: analysis #{record['new_analysis_id']} "
                      f"structure={record.get('structure_status')}（结构化未跑完，不计 completed）", flush=True)
                return record, False
            if struct_kind == "failed":
                record["status"] = "failed"
                record["error"] = f"structure failed: {struct_reason}"
                record["error_category"] = "structure_failed"
                record["error_note"] = struct_reason
                record["completed_at"] = _now()
                print(f"[{_now()}] {bvid} FAILED [structure_failed]: {struct_reason}", flush=True)
                return record, False
            record["status"] = "completed"
            if outcome != "succeeded":
                record["note"] = f"job 终态为 {outcome}，但新分析已落库（按落库为准）"
            if struct_reason:
                # partial：终态但产出可能残缺，note 与终端行都要喊出来（理由见 _structure_outcome）
                record["note"] = struct_reason
            record["completed_at"] = _now()
            warn_tail = f"  ⚠️ {struct_reason}" if struct_reason else ""
            print(f"[{_now()}] {bvid} completed -> analysis #{record['new_analysis_id']} "
                  f"writing={record.get('writing_provider')}/{record.get('writing_model')} "
                  f"structure={record.get('structure_status')}{warn_tail}", flush=True)
            return record, False

        job_error = str((job or {}).get("error") or "")
        confirmed_refusal = outcome == "failed" and _classify_error(job_error)[0] == "safety_refusal"
        restart_interrupted = not confirmed_refusal and (
            outcome in {"not_found", "server_lost"}
            or RESTART_MARKER in job_error
            or (saw_server_down and outcome == "failed")
        )

        if outcome == "server_lost":
            record["status"] = "interrupted"
            record["error"] = "server unreachable beyond grace"
            record["error_note"] = "服务长时间不可达且分析未落库，批次中止；服务恢复后重跑同一命令可续跑"
            return record, True

        if restart_interrupted:
            record["attempts"] = int(record.get("attempts") or 0) + 1
            if record["attempts"] <= args.max_retrigger:
                print(f"[{_now()}] {bvid} 被服务重启打断且未落库，自动重触发 "
                      f"({record['attempts']}/{args.max_retrigger})", flush=True)
                record["note"] = f"第 {record['attempts']} 次被重启打断后重触发"
                continue
            record["status"] = "interrupted"
            record["error"] = job_error or f"job {outcome}"
            record["error_category"] = "restart_interrupted"
            record["error_note"] = "多次被服务重启打断且未落库，重触发次数用尽；可重跑命令续跑"
            return record, False

        # E19（J6 假失败侧）：驱动等待超限 ≠ 任务失败——驱动只是 HTTP 客户端，
        # job 在独立 worker 进程里继续跑（实测 25–37 分钟才完成且成功，驱动 600s 就放弃了）。
        # 此处只记非终态 wait_timeout，终态定性交给批次收尾回查（_recheck_non_terminal）：
        # 回查时 job 真成功且落库 → completed；真失败 → failed；仍在跑 → 如实报未完结。
        if outcome == "timeout":
            record["status"] = "pending"
            record["error_category"] = "wait_timeout"
            record["error"] = f"驱动等待 {args.timeout}s 超限，job {job_id} 未达终态（任务可能仍在运行）"
            record["error_note"] = ("驱动不再等待 ≠ 任务失败；批次收尾会回查 job 终态与落库后再定性；"
                                    "重跑同一命令可续跑")
            print(f"[{_now()}] {bvid} PENDING [wait_timeout]: 驱动等待 {args.timeout}s 超限，"
                  f"job {job_id} 未达终态（不计 failed，收尾回查定性）", flush=True)
            return record, False

        # 真正的失败：先把“job 成功但没落分析”的两种合法情形摘出来（B5）——
        # 非知识类 / 无当前分类：按级联规则/R4 硬前置“正确地不生成分析”，记 skipped 不计 failed。
        if outcome == "succeeded":
            skip_reason, skip_note = _legitimate_no_analysis_reason(client, bvid)
            if skip_reason:
                record["status"] = "skipped"
                record["error_category"] = skip_reason
                record["error"] = skip_note
                record["error_note"] = skip_note
                record["completed_at"] = _now()
                print(f"[{_now()}] {bvid} SKIPPED [{skip_reason}]: {skip_note}", flush=True)
                return record, False
            record["error"] = "job succeeded 但基线后无新 typed-writing 分析落库"
            record["error_category"] = "verification_mismatch"
            record["error_note"] = "job 报成功却没产出新分析，需人工排查"
        else:
            # 只剩 job 终态 failed 一种（timeout 已在上方记非终态，不会走到这里）
            record["error"] = job_error or f"job {outcome}"
            category, note = _classify_error(record["error"])
            record["error_category"] = category
            record["error_note"] = note
        record["status"] = "failed"
        record["completed_at"] = _now()
        print(f"[{_now()}] {bvid} FAILED [{record['error_category']}]: "
              f"{record['error'][:200]} | {record['error_note']}", flush=True)
        return record, False


def _classification_outcome(job: dict[str, Any] | None) -> tuple[str, str]:
    """从 job.result.classification_v2 读判定结果（4D/B6：完成判据必须读它）。

    返回 (状态, 说明)：
    - ('ok', reason) 判定成功或合法跳过（already_classified / not_recommended）；
    - ('failed', error) 判定失败（stage1/stage2 校验拦下等）——必须计 failed 并打印 error；
    - ('missing', '') job 结果里没有 classification_v2（旧版 job/非判定路径）→ 调用方按旧逻辑兜底。
    """
    result = (job or {}).get("result") if isinstance(job, dict) else None
    if not isinstance(result, dict):
        return "missing", ""
    clf = result.get("classification_v2")
    if not isinstance(clf, dict) or not clf:
        return "missing", ""
    status = str(clf.get("status") or "")
    if status == "done":
        return "ok", ""
    if status == "failed":
        return "failed", str(clf.get("error") or clf.get("reason") or "classification failed")
    if status == "skipped":
        reason = str(clf.get("reason") or "")
        if reason in ("already_classified", "not_recommended"):
            return "ok", reason
        return "failed", f"classification skipped: {reason or 'unknown'}"
    return "failed", f"classification status={status}"


def _legitimate_no_analysis_reason(client: Client, bvid: str) -> tuple[str, str]:
    """B5：job 成功但没落新分析时，判断是否属于“正确地不生成分析”的合法情形。

    返回 (reason, note)；reason 为空表示不合法（维持 verification_mismatch 失败）。
    """
    try:
        classification = client.get_classification(bvid)
    except (ServerDown, HttpError):
        return "", ""
    knowledge_status = str((classification or {}).get("knowledge_status") or "")
    if knowledge_status == "non_knowledge":
        return (
            "correctly_skipped_non_knowledge",
            "判为非知识类，按级联规则不生成官方类型化分析（正确行为）",
        )
    if knowledge_status in ("", "unclassified") or not (classification or {}).get("node_id"):
        return (
            "correctly_skipped_no_classification",
            "无当前知识分类（R4 硬前置：判定失败/尚未分类时官方分析会跳过），未落分析属正确行为",
        )
    return "", ""


# ---------------------------------------------------------------- state 与收尾

def _state_path(state_dir: Path, name: str) -> Path:
    return state_dir / f"batch_run_{name}_state.json"


def _report_path(state_dir: Path, name: str) -> Path:
    return state_dir / f"batch_run_{name}_report.json"


def _load_state(state_dir: Path, name: str) -> dict[str, Any]:
    path = _state_path(state_dir, name)
    if path.exists():
        # 老版本 state 可能由宽松 umask 创建；恢复前先收窄，避免令牌再次被旁路读取。
        path.chmod(0o600)
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    return {"name": name, "created_at": _now(), "items": {}}


def _prune_job_access_tokens(state: dict[str, Any]) -> None:
    """state 只保留非终态 job 的令牌，且绝不把令牌移入 items/report。"""
    items = state.get("items") or {}
    active_job_ids = {
        str(record.get("job_id"))
        for record in items.values()
        if isinstance(record, dict)
        and record.get("job_id")
        and str(record.get("status") or "") not in TERMINAL_STATUSES
    }
    tokens = state.get("job_access_tokens")
    if not isinstance(tokens, dict):
        state.pop("job_access_tokens", None)
        return
    active_tokens = {
        str(job_id): token
        for job_id, token in tokens.items()
        if str(job_id) in active_job_ids and isinstance(token, str) and token
    }
    if active_tokens:
        state["job_access_tokens"] = active_tokens
    else:
        state.pop("job_access_tokens", None)


def _checkpoint_job_access_token(
    state_dir: Path, state: dict[str, Any], client: Client, job_id: str,
) -> None:
    """创建响应一到手便把活跃 job 凭证原子写进私有 state，缩短崩溃丢失窗口。"""
    token = client.get_job_access_token(job_id)
    if token:
        state.setdefault("job_access_tokens", {})[str(job_id)] = token
    _save_state(state_dir, state)


def _save_state(state_dir: Path, state: dict[str, Any]) -> None:
    _prune_job_access_tokens(state)
    state["updated_at"] = _now()
    state_dir.mkdir(parents=True, exist_ok=True)
    path = _state_path(state_dir, str(state["name"]))
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        os.fchmod(f.fileno(), 0o600)
        json.dump(state, f, ensure_ascii=False, indent=2)
    tmp.replace(path)


def _load_bvids(args: argparse.Namespace) -> list[str]:
    bvids: list[str] = []
    if args.bvids:
        bvids.extend(x.strip() for x in args.bvids.split(",") if x.strip())
    if args.file:
        with open(args.file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.split("#", 1)[0].strip()
                if not line:
                    continue
                bvids.append(line.split()[0])
    seen: set[str] = set()
    result = []
    for b in bvids:
        if b not in seen:
            seen.add(b)
            result.append(b)
    bad = [b for b in result if not b.startswith("BV")]
    if bad:
        raise SystemExit(f"非法 BVID: {bad}")
    # 0 条：允许（批次什么都不做，收尾会计报 0，避免"什么都没发生"的路径崩掉）
    return result


def _verify_classified(client: Client, record: dict[str, Any]) -> bool:
    """只判分类模式的落库核对：必须有真实的当前分类（knowledge / non_knowledge）。

    unclassified / 空 一律不算成功——那是"没判出来"，不是合法的待细分（待细分也是 knowledge）。
    """
    try:
        cl = client.get_classification(record["bvid"])
    except (HttpError, ServerDown):
        return False
    status = str((cl or {}).get("knowledge_status") or "")
    if status not in ("knowledge", "non_knowledge"):
        return False
    record["knowledge_status"] = status
    record["node_id"] = (cl or {}).get("node_id")
    record["node_name"] = (cl or {}).get("node_name")
    record["analysis_type"] = (cl or {}).get("analysis_type_id")
    record["confidence"] = (cl or {}).get("confidence")
    return True


def _verify_completed(client: Client, record: dict[str, Any]) -> bool:
    """续跑跳过前的复核：库里还能查到该新分析、且结构化为终态才算真完成（B10）。

    structure=pending/running（结构化没跑完）或 failed 一律不算——旧 state 里被误记
    completed 的记录不得在续跑时跳过，要重新触发把结构化跑完。
    复核通过时顺带把 structure 真值回填进 record，让报告逐条可见。"""
    aid = record.get("new_analysis_id")
    if not aid:
        return False
    try:
        versions = client.get_video_detail(record["bvid"]).get("analyses") or []
    except (ServerDown, HttpError):
        return False
    for row in versions:
        if str(row.get("id")) == str(aid):
            tmp: dict[str, Any] = {**record, "bvid": record["bvid"]}
            _fill_from_analysis(tmp, row)
            if _structure_outcome(tmp)[0] != "completed":
                return False
            for k in ("new_analysis_id", "structure_status", "structure_warnings", "stages",
                      "writing_provider", "writing_model", "model_provider", "model_name",
                      "struct_providers", "markdown_length",
                      "prompt_template_id", "fallback_used", "planned_provider", "planned_model"):
                if k in tmp:
                    record[k] = tmp[k]
            return True
    return False


def _clear_error_fields(record: dict[str, Any]) -> None:
    for key in ("error", "error_category", "error_note"):
        record.pop(key, None)


def _mark_job_access_token_missing(record: dict[str, Any], bvid: str) -> None:
    """旧版 state 有活跃 job 但没留一次性凭证时，明确停住而不是重 POST。

    服务令牌不能读任意 job；而 active/dedup 响应也不会重新发创建时的一次性
    job_access_token。此时重新触发既不能恢复轮询，还可能把真实运行的任务误报成
    失败，所以保留 job_id 和非终态 interrupted 供人工追查。
    """
    job_id = str(record.get("job_id") or "").strip()
    record["bvid"] = bvid
    record["status"] = "interrupted"
    record["error_category"] = JOB_ACCESS_TOKEN_MISSING
    record["error"] = f"无法恢复 job {job_id}：旧 state 未保存创建时的一次性 job_access_token"
    record["error_note"] = (
        "为避免重 POST 命中 active/dedup 后仍拿不到凭证，未重新触发、未尝试用服务令牌读取；"
        "保留原 job_id 供人工追查。"
    )


def _recover_legacy_state_without_job_token(client: Client, record: dict[str, Any], bvid: str) -> None:
    """先只读核对公开产出；没有新产出才因旧 state 缺凭证而停住。

    job 状态读取需要一次性凭证，但视频详情仍是公开只读：不能因为旧 runner
    没有保存凭证，就漏掉“job 实际已落库”的成功或结构未终态结果。
    """
    # 这是状态标记，不是凭证；收尾回查据此避免再次无凭证读取 job 并覆盖真实结构状态。
    record["job_access_token_unavailable"] = True
    baseline_id = int(record.get("baseline_analysis_id") or 0)
    try:
        landed = _find_landed(client.get_video_detail(bvid).get("analyses") or [], baseline_id)
    except (ServerDown, HttpError):
        landed = None
    if not landed:
        _mark_job_access_token_missing(record, bvid)
        return

    _fill_from_analysis(record, landed)
    struct_kind, struct_reason = _structure_outcome(record)
    if struct_kind == "completed":
        _clear_error_fields(record)
        record["status"] = "completed"
        record["note"] = "旧 state 缺 job 凭证，但公开核对发现新分析已落库（按落库为准）"
        if struct_reason:
            record["note"] += f"；{struct_reason}"
        record["completed_at"] = _now()
    elif struct_kind == "failed":
        _clear_error_fields(record)
        record["status"] = "failed"
        record["error"] = f"structure failed: {struct_reason}"
        record["error_category"] = "structure_failed"
        record["error_note"] = struct_reason
        record["completed_at"] = _now()
    else:
        record["status"] = "pending"
        record["error_category"] = "structure_pending"
        record["error"] = (
            f"旧 state 缺 job 凭证，但新分析 #{record.get('new_analysis_id')} 已落库且结构化未跑完"
            f"（structure={record.get('structure_status')}）"
        )
        record["error_note"] = "结构化仍未终态；不重 POST、不读取无凭证 job，等待产出后再做公开核对"


def _recheck_non_terminal(client: Client, state: dict[str, Any], bvids: list[str],
                          args: argparse.Namespace) -> None:
    """批次收尾回查（E19 / J6）：对所有非终态条目统一重查 job 终态 + 落库核对，再定性。

    背景：单条等待上限（--timeout，默认 600s）远短于实际耗时（实测 25–37 分钟），
    驱动放弃等待时 job 往往还在 worker 里跑。超时只能记非终态 wait_timeout，
    不能原样进报告——既不许把还在跑/已成功的说成 failed（假失败），
    也不许把没产出的说成 completed（假成功）。定性规则：
    - 基线后有新分析落库 → 按结构化终态：completed / failed(structure_failed) /
      维持非终态 structure_pending；
    - 未落库且 job 终态 failed → failed（按 job error 分类）；
    - 未落库且 job 报 succeeded → 假成功防护不削弱：failed(verification_mismatch)，
      B5 合法跳过（非知识类/无分类）除外，记 skipped；
    - job 已不存在（404）→ interrupted(job_lost)，非终态，可续跑；
    - job 仍 running/queued → 维持非终态，如实报「未完结」，不二值化；
    - 此刻服务不可达 → 无法定性，维持原非终态。
    """
    items = state["items"]
    pending = [items[b] for b in bvids
               if b in items and str(items[b].get("status") or "") not in TERMINAL_STATUSES
               and not items[b].get("job_access_token_unavailable")]
    if not pending:
        return
    print(f"[{_now()}] 收尾回查：{len(pending)} 条非终态条目重查 job 终态 + 落库核对", flush=True)
    for record in pending:
        bvid = record.get("bvid")
        job_id = record.get("job_id")
        if not job_id:
            continue  # 从未成功触发过（如中断在触发前），无据可查，维持非终态
        prev_desc = f"{record.get('status')}/{record.get('error_category') or '-'}"
        baseline_id = int(record.get("baseline_analysis_id") or 0)

        # 1) job 终态（先查 job：终态上报与落库同源，避免"查了落库再查 job"的竞态漏判）
        job_status, job_error = "", ""
        try:
            job = client.get_job(job_id)
            job_status = str(job.get("status") or "")
            job_error = str(job.get("error") or "")
        except HttpError as exc:
            if exc.status == 404:
                job_status = "not_found"
            else:
                record["error_note"] = f"收尾回查失败（HTTP {exc.status}），维持原状；重跑同一命令可续跑"
                continue
        except ServerDown:
            record["error_note"] = "收尾回查时服务不可达，无法定性，维持原状；服务恢复后重跑同一命令可续跑"
            continue

        # 2) 落库核对
        if args.classify_only:
            if _verify_classified(client, record):
                _clear_error_fields(record)
                record["status"] = "completed"
                record["note"] = f"收尾回查转正（此前 {prev_desc}）：分类已落库（按落库为准）"
                record["completed_at"] = _now()
            elif job_status == "failed":
                _clear_error_fields(record)
                record["status"] = "failed"
                record["error"] = f"classification failed: {job_error}" if job_error else "classify job failed"
                record["error_category"] = "classify_job_failed"
                record["error_note"] = "收尾回查：分类 job 终态失败且无有效分类落库"
                record["completed_at"] = _now()
            elif job_status in ("succeeded", "completed"):
                _clear_error_fields(record)
                record["status"] = "failed"
                record["error"] = "收尾回查：job 报成功但库中无真实当前分类（unclassified/空）"
                record["error_category"] = "classify_failed"
                record["error_note"] = "判定未产出有效分类，需人工排查"
                record["completed_at"] = _now()
            elif job_status == "not_found":
                record["status"] = "interrupted"
                record["error_category"] = "job_lost"
                record["error"] = f"收尾回查：job {job_id} 已不存在（404），且无有效分类落库"
                record["error_note"] = "job 记录丢失（疑似服务重启清场），未产出；重跑同一命令可续跑"
            else:
                record["status"] = "pending"
                record["error_category"] = record.get("error_category") or "wait_timeout"
                record["error"] = f"收尾回查：分类 job {job_id} 仍为 {job_status or '未知'}，未完结"
                record["error_note"] = "任务仍在运行/排队；不二值化——重跑同一命令可续跑，或等其完成后复核"
            print(f"[{_now()}] {bvid} 收尾回查 -> {record['status'].upper()} "
                  f"[{record.get('error_category') or '-'}]（此前 {prev_desc}）", flush=True)
            continue

        landed = None
        try:
            landed = _find_landed(client.get_video_detail(bvid).get("analyses") or [], baseline_id)
        except (ServerDown, HttpError):
            landed = None
        if landed:
            _fill_from_analysis(record, landed)
            struct_kind, struct_reason = _structure_outcome(record)
            if struct_kind == "completed":
                _clear_error_fields(record)
                record["status"] = "completed"
                record["note"] = (f"收尾回查转正（此前 {prev_desc}）：新分析已落库（按落库为准）"
                                  + (f"；{struct_reason}" if struct_reason else ""))
                record["completed_at"] = _now()
            elif struct_kind == "failed":
                _clear_error_fields(record)
                record["status"] = "failed"
                record["error"] = f"structure failed: {struct_reason}"
                record["error_category"] = "structure_failed"
                record["error_note"] = struct_reason
                record["completed_at"] = _now()
            else:
                record["status"] = "pending"
                record["error_category"] = "structure_pending"
                record["error"] = (f"收尾回查：新分析 #{record.get('new_analysis_id')} 已落库但结构化未跑完"
                                   f"（structure={record.get('structure_status')}）")
                record["error_note"] = "结构化还在进行或中途停止；批次按未完结报，重跑同一命令可续跑"
            print(f"[{_now()}] {bvid} 收尾回查 -> {record['status'].upper()} "
                  f"[{record.get('error_category') or 'completed'}]（此前 {prev_desc}）", flush=True)
            continue

        # 3) 未落库，按 job 终态定性
        if job_status == "failed":
            _clear_error_fields(record)
            category, note = _classify_error(job_error)
            record["status"] = "failed"
            record["error"] = job_error or "job failed"
            record["error_category"] = category
            record["error_note"] = f"收尾回查：job 终态失败——{note}"
            record["completed_at"] = _now()
        elif job_status in ("succeeded", "completed"):
            skip_reason, skip_note = _legitimate_no_analysis_reason(client, bvid)
            _clear_error_fields(record)
            if skip_reason:
                record["status"] = "skipped"
                record["error_category"] = skip_reason
                record["error"] = skip_note
                record["error_note"] = skip_note
            else:
                record["status"] = "failed"
                record["error"] = "收尾回查：job succeeded 但基线后无新 typed-writing 分析落库"
                record["error_category"] = "verification_mismatch"
                record["error_note"] = "job 报成功却没产出新分析，需人工排查"
            record["completed_at"] = _now()
        elif job_status == "not_found":
            record["status"] = "interrupted"
            record["error_category"] = "job_lost"
            record["error"] = f"收尾回查：job {job_id} 已不存在（404），且未落库"
            record["error_note"] = "job 记录丢失（疑似服务重启清场），未产出；重跑同一命令可续跑"
        else:
            record["status"] = "pending"
            record["error_category"] = record.get("error_category") or "wait_timeout"
            record["error"] = f"收尾回查：job {job_id} 仍为 {job_status or '未知'}，未完结"
            record["error_note"] = "任务仍在运行/排队；不二值化——重跑同一命令可续跑，或等其完成后复核"
        print(f"[{_now()}] {bvid} 收尾回查 -> {record['status'].upper()} "
              f"[{record.get('error_category') or '-'}]（此前 {prev_desc}）", flush=True)


def _format_item_line(record: dict[str, Any]) -> str:
    bvid = record.get("bvid")
    status = str(record.get("status") or "?").upper()
    # B10：逐条都要能看出 structure 的真实值（completed 行已有；非 completed 行也补上）
    struct_txt = ""
    if record.get("structure_status") is not None:
        struct_txt = f" structure={record.get('structure_status')}"
    if record.get("status") == "completed":
        stages = record.get("stages") or {}
        stage_txt = " ".join(
            f"{label}:{(stages.get(label) or {}).get('status', '?')}"
            for label in ("2A", "2B", "2C", "2D")
        )
        fallback = " [回退]" if record.get("fallback_used") is True else ""
        return (f"  {bvid}  {status}  analysis=#{record.get('new_analysis_id')} "
                f"writing={record.get('writing_provider')}/{record.get('writing_model')} "
                f"struct_providers={record.get('struct_providers')}{fallback} "
                f"{stage_txt} structure={record.get('structure_status')}")
    reason = record.get("error_category") or ""
    return f"  {bvid}  {status}  [{reason}] {(record.get('error') or '')[:160]}{struct_txt}"


def _finalize(state_dir: Path, state: dict[str, Any], bvids: list[str]) -> int:
    """收尾会计：全部终态才打印 batch_finished，否则 batch_incomplete。"""
    items = state["items"]
    records = [items[b] for b in bvids if b in items]
    completed = [r for r in records if r.get("status") == "completed"]
    skipped = [r for r in records if r.get("status") == "skipped"]
    failed = [r for r in records if r.get("status") == "failed"]
    non_terminal = [r for r in records if r.get("status") not in TERMINAL_STATUSES]
    missing = [b for b in bvids if b not in items]
    # partial 计入 completed（终态），但单列一行——它意味着产出可能残缺，
    # 扫一眼收尾就该知道有几条要核对组件，不必回查 content_json（见 _structure_outcome）
    partial = [r for r in records if str(r.get("structure_status") or "").strip() == "partial"]
    # C7：回退可见性——收尾统计里喊出「本批 N 条发生了模型回退」；
    # 旧数据/未知（fallback_used=None）不算回退，不计入。
    fallback_occurred = [r for r in records if r.get("fallback_used") is True]

    report = {
        "name": state["name"],
        "generated_at": datetime.now().isoformat(),
        "total": len(bvids),
        "completed_count": len(completed),
        "skipped_count": len(skipped),
        "failed_count": len(failed),
        "non_terminal_count": len(non_terminal) + len(missing),
        "fallback_count": len(fallback_occurred),
        "items": records,
    }
    state_dir.mkdir(parents=True, exist_ok=True)
    with _report_path(state_dir, str(state["name"])).open("w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print("", flush=True)
    for r in records:
        print(_format_item_line(r), flush=True)
    for b in missing:
        print(f"  {b}  PENDING  [not_started] 尚未处理", flush=True)

    if non_terminal or missing:
        fallback_tail_incomplete = f"，其中 {len(fallback_occurred)} 条发生模型回退" if fallback_occurred else ""
        print(f"batch_incomplete: {len(completed)} completed, {len(skipped)} skipped, {len(failed)} failed, "
              f"{len(non_terminal) + len(missing)} 未完结（见上）{fallback_tail_incomplete}；"
              f"重跑同一命令可从断点续跑", flush=True)
        print(f"report: {_report_path(state_dir, str(state['name']))}", flush=True)
        return 2

    partial_tail = f", {len(partial)} partial(产出可能残缺，需核对组件)" if partial else ""
    fallback_tail = f", {len(fallback_occurred)} 回退(写作走了备用模型，质量可能更差)" if fallback_occurred else ""
    print(f"batch_finished: {len(completed)} completed, {len(skipped)} skipped, {len(failed)} failed{partial_tail}{fallback_tail}, total {len(bvids)}", flush=True)
    print(f"report: {_report_path(state_dir, str(state['name']))}", flush=True)
    return 0 if not failed else 1


# ---------------------------------------------------------------- main

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bvids", help="逗号分隔的 BVID 列表")
    parser.add_argument("--file", help="BVID 清单文件（每行一个，# 开头为注释）")
    parser.add_argument("--name", help="批次名（state/report 文件命名用）；默认取文件名或时间戳")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    parser.add_argument("--timeout", type=int, default=600, help="单条分析等待上限（秒），默认 600")
    parser.add_argument("--poll", type=float, default=10, help="job 轮询间隔（秒），默认 10")
    parser.add_argument("--server-poll", type=float, default=15,
                        help="服务不可达时探测恢复的间隔（秒），默认 15")
    parser.add_argument("--server-grace", type=int, default=1800,
                        help="服务不可达时等待恢复的上限（秒），默认 1800")
    parser.add_argument("--max-retrigger", type=int, default=2,
                        help="被服务重启打断后自动重触发上限，默认 2")
    parser.add_argument("--fresh", action="store_true", help="忽略已有 state，从头跑")
    # K1.1: 服务端令牌认证 - 用于VPS本机运行的批量脚本
    parser.add_argument("--service-token", help="服务端令牌（优先级：--service-token > BLIH_SERVICE_TOKEN > BLIH_API_TOKEN）")
    parser.add_argument("--classify-only", action="store_true",
                        help="只补齐到分类完成，不生成类型化分析（每条约 3 分钟；定义二级内容簇只需要分类覆盖率）")
    parser.add_argument("--force-classify", action="store_true",
                        help="配合 --classify-only：已有分类也强制重判（判据改进后重判存量用）")
    parser.add_argument("--dry-run", action="store_true",
                        help="干运行：零 HTTP、零 LLM——只走状态机（state/report 落盘、断点续跑），"
                             "供启动入口/部署护栏自检。产物带 dry_run 标记，不会伪装成真完成")
    parser.add_argument("--dry-run-sleep", type=float, default=1.0,
                        help="配合 --dry-run：每条之间停几秒（默认 1），让批次有可视的活跃窗口")
    return parser


def _main_dry_run(args: argparse.Namespace, bvids: list[str], name: str, state_dir: Path) -> int:
    """18C 干运行：零 HTTP、零 LLM，只走状态机——供启动入口/部署护栏自检。

    条目状态记 'dry_run'（刻意不在 TERMINAL_STATUSES 里，不会伪装 completed）；
    state 每条即落盘，与真跑同一断点语义：续跑时已完成 dry_run 的条目跳过。
    """
    state = _load_state(state_dir, name)
    state["name"] = name
    state["base_url"] = "(dry-run，无 HTTP)"
    state["dry_run"] = True
    items: dict[str, Any] = state.setdefault("items", {})
    if args.fresh:
        items.clear()
    print(f"[{_now()}] batch {name}: DRY-RUN {len(bvids)} 条（零 HTTP/LLM，仅自检状态机）", flush=True)
    try:
        for bvid in bvids:
            record = items.get(bvid)
            if record and record.get("status") == "dry_run":
                print(f"[{_now()}] {bvid} skipped (dry-run 已做过，断点续跑语义)", flush=True)
                continue
            time.sleep(max(0.0, float(args.dry_run_sleep)))
            items[bvid] = {"bvid": bvid, "status": "dry_run", "completed_at": _now(),
                           "note": "干运行条目：未发任何 HTTP/LLM 调用"}
            _save_state(state_dir, state)
            print(f"[{_now()}] {bvid} DRY-RUN ok（未发请求）", flush=True)
    except KeyboardInterrupt:
        _save_state(state_dir, state)
        print(f"\n[{_now()}] 收到中断信号，进度已落盘；重跑同一命令可续跑", flush=True)
    report = {
        "name": name,
        "dry_run": True,
        "generated_at": datetime.now().isoformat(),
        "total": len(bvids),
        "dry_run_count": sum(1 for b in bvids if (items.get(b) or {}).get("status") == "dry_run"),
        "items": [items[b] for b in bvids if b in items],
    }
    state_dir.mkdir(parents=True, exist_ok=True)
    with _report_path(state_dir, name).open("w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"dry_run_finished: {report['dry_run_count']}/{len(bvids)} 条（未做任何 HTTP/LLM 调用）", flush=True)
    print(f"report: {_report_path(state_dir, name)}", flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    bvids = _load_bvids(args)
    name = args.name or (Path(args.file).stem if args.file else "batch-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
    state_dir = Path(args.state_dir)
    if args.dry_run:
        return _main_dry_run(args, bvids, name, state_dir)
    # 鉴权二选一：服务端令牌（本机运行，推荐）优先；否则退回用户登录态 Bearer。
    service_token = args.service_token or os.environ.get("BLIH_SERVICE_TOKEN", "")
    client = Client(args.base_url,
                    token=os.environ.get("BLIH_API_TOKEN", ""),
                    service_token=service_token)

    state = _load_state(state_dir, name)
    state["name"] = name
    state["base_url"] = args.base_url
    items: dict[str, Any] = state.setdefault("items", {})
    if args.fresh:
        items.clear()
        state.pop("job_access_tokens", None)
    # 只恢复 state 仍持有的活跃 job 凭证。它们从不进入 items，故不会被 report 带出。
    client.restore_job_access_tokens(state.get("job_access_tokens"))

    print(f"[{_now()}] batch {name}: {len(bvids)} 条，base={args.base_url}", flush=True)
    try:
        for bvid in bvids:
            record = items.get(bvid)
            if (record and record.get("job_id")
                    and str(record.get("status") or "") not in TERMINAL_STATUSES
                    and not client.get_job_access_token(str(record["job_id"]))):
                _recover_legacy_state_without_job_token(client, record, bvid)
                items[bvid] = record
                _save_state(state_dir, state)
                print(f"[{_now()}] {bvid} {str(record.get('status') or '?').upper()} "
                      f"[{record.get('error_category') or 'landed'}]: 旧 state 缺少 job "
                      f"{record['job_id']} 的专属恢复凭证；未重 POST", flush=True)
                continue
            if record and record.get("status") == "completed":
                record["bvid"] = bvid
                if _verify_completed(client, record):
                    print(f"[{_now()}] {bvid} skipped (completed, analysis #{record.get('new_analysis_id')} 库中核对通过，"
                          f"structure={record.get('structure_status')})", flush=True)
                    continue
                print(f"[{_now()}] {bvid} 曾记 completed 但库中核对不到/结构化未终态，重跑", flush=True)
            if record and record.get("status") == "skipped":
                # B5：合法跳过（非知识类/无分类）在续跑时直接沿用，不重跑
                print(f"[{_now()}] {bvid} skipped (B5 合法跳过：{record.get('error_category') or record.get('error')})", flush=True)
                continue
            if record and record.get("status") in ("failed", "pending") and record.get("job_id"):
                # 判负/未完结条目续跑时先核对落库：可能判负后分析才落库（E19 假失败侧——
                # 不核对就重触发会重复烧钱；job 仍在跑时触发端点自带去重，返回原 job）。
                baseline = int(record.get("baseline_analysis_id") or 0)
                try:
                    landed = _find_landed(client.get_video_detail(bvid).get("analyses") or [], baseline)
                except (ServerDown, HttpError):
                    landed = None
                if landed:
                    _fill_from_analysis(record, landed)
                    # B10：转正同样要看结构化终态——分析落库但 structure 未跑完不算完成。
                    struct_kind, struct_reason = _structure_outcome(record)
                    prev_status = str(record.get("status") or "?")
                    if struct_kind == "pending":
                        prev_category = record.get("error_category") or "?"
                        prev_error = (record.get("error") or "")[:100]
                        record["status"] = "pending"
                        record["error_category"] = "structure_pending"
                        record["error"] = (
                            f"续跑复核：此前 {prev_status}（{prev_category}）"
                            + (f"：{prev_error}" if prev_error else "")
                            + f"；新分析已落库但结构化未跑完（structure={record.get('structure_status')}）"
                        )
                        record["error_note"] = "结构化还在进行或中途停止；批次按未完结报，重跑同一命令可续跑"
                        items[bvid] = record
                        _save_state(state_dir, state)
                        print(f"[{_now()}] {bvid} PENDING [structure_pending]: 此前 {prev_status}（{prev_category}）但新分析 structure="
                              f"{record.get('structure_status')}（两原因都可见，不计 completed）", flush=True)
                        continue
                    if struct_kind == "failed":
                        record["status"] = "failed"
                        record["error_category"] = "structure_failed"
                        record["error"] = f"structure failed: {struct_reason}"
                        record["error_note"] = struct_reason
                        record["completed_at"] = _now()
                        items[bvid] = record
                        _save_state(state_dir, state)
                        print(f"[{_now()}] {bvid} FAILED [structure_failed]: {struct_reason}", flush=True)
                        continue
                    record["status"] = "completed"
                    record["note"] = f"续跑复核：此前 {prev_status}，但新分析已落库（按落库为准）"
                    record["completed_at"] = _now()
                    items[bvid] = record
                    _save_state(state_dir, state)
                    print(f"[{_now()}] {bvid} 复核转正 -> analysis #{record.get('new_analysis_id')}", flush=True)
                    continue

            record = record or {"bvid": bvid, "status": "pending"}
            record["bvid"] = bvid
            has_resume_token = bool(
                record.get("job_id") and client.get_job_access_token(str(record["job_id"]))
            )
            if not has_resume_token:
                record["attempts"] = 0  # 新触发才重新计重触发次数
            for key in ("error", "error_category", "error_note", "note"):
                record.pop(key, None)
            # 创建响应回来时 _run_one 会立即把凭证和这条 running record 一起写进私有 state。
            items[bvid] = record
            try:
                record, abort = _run_one(client, bvid, record, args, state_dir, state)
            except Exception as exc:  # 驱动自身异常不该炸掉整批，记为该条失败
                record["status"] = "failed"
                record["error"] = f"{type(exc).__name__}: {exc}"
                record["error_category"] = "driver_error"
                record["error_note"] = "驱动脚本自身异常，非分析管道问题；可重跑命令续跑"
                record["completed_at"] = _now()
                abort = False
            items[bvid] = record
            _save_state(state_dir, state)
            if abort:
                print(f"[{_now()}] 服务长时间不可达，批次中止", flush=True)
                break
    except KeyboardInterrupt:
        _save_state(state_dir, state)
        print(f"\n[{_now()}] 收到中断信号，进度已落盘；重跑同一命令可续跑", flush=True)
    # E19/J6：收尾统一回查所有非终态条目（重查 job 终态 + 落库核对）再定性，
    # 两个方向都不说谎——还在跑的报「未完结」，已落库的转正，真失败的才记 failed。
    _recheck_non_terminal(client, state, bvids, args)
    _save_state(state_dir, state)
    return _finalize(state_dir, state, bvids)


if __name__ == "__main__":
    sys.exit(main())
