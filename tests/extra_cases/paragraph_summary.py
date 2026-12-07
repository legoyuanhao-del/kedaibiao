#!/usr/bin/env python3
"""段落总结：正式槽位幂等、来源与无/空字幕、多分 P HTTP 验收。"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.core import database


old_db_path = database.DB_PATH
old_state_path = os.environ.get("BILIUP_MAINTENANCE_STATE_FILE")

try:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        database.DB_PATH = root / "app.db"
        os.environ["BILIUP_MAINTENANCE_STATE_FILE"] = str(root / "maintenance.json")
        database.init_db()

        from app.main import create_app
        from app.services import llm, paragraph_summary

        calls = 0

        async def fake_chat(_prompt: str, *, task: str, **_kwargs):
            nonlocal_calls[0] += 1
            assert task == "quick_summary"
            assert llm.official_model_enabled()
            await asyncio.sleep(0)
            return (
                "# 分析站模拟段落摘要\n\n## 概要\n\n测试视频概述。\n\n## 章节\n\n"
                "### 00:00 开场\n- 00:00 介绍测试主题\n\n### 00:10 展开\n- 00:10 解释核心内容",
                SimpleNamespace(name="test-platform", model="test-model"),
            )

        # list 包装避免嵌套函数中的 nonlocal 与脚本顶层作用域冲突。
        nonlocal_calls = [calls]
        old_chat = paragraph_summary.chat_completion
        old_artifact = paragraph_summary.write_html_artifact
        paragraph_summary.chat_completion = fake_chat
        paragraph_summary.write_html_artifact = lambda *_args, **_kwargs: {"markdown": "fake.md", "html": "fake.html"}

        with database.get_db() as db:
            user_id = db.execute("INSERT INTO users(phone,password_hash,role) VALUES('paragraph-user','x','admin')").lastrowid
            db.execute("INSERT INTO sessions(user_id,token) VALUES(?, 'paragraph-session')", (user_id,))
            no_subtitle = db.execute("INSERT INTO videos(bvid,title,url) VALUES('BVPARANOSUB01','无字幕','https://x')").lastrowid
            empty_subtitle = db.execute("INSERT INTO videos(bvid,title,url) VALUES('BVPARAEMPTY01','空字幕','https://x')").lastrowid
            db.execute("INSERT INTO transcripts(video_id,source,language,content_text) VALUES(?,?,?,?)", (empty_subtitle, "test", "zh", ""))
            p1 = db.execute("INSERT INTO videos(bvid,page_number,source_type,title,url) VALUES('BVPARAPARTS01',1,'part','测试主题 P1','https://x')").lastrowid
            p2 = db.execute("INSERT INTO videos(bvid,page_number,source_type,title,url) VALUES('BVPARAPARTS01',2,'part','测试主题 P2','https://x')").lastrowid
            for video_id in (p1, p2):
                db.execute("INSERT INTO transcripts(video_id,source,language,content_text) VALUES(?,?,?,?)", (video_id, "test", "zh", "测试主题在这里开始，随后解释核心内容。"))
            bili = db.execute("INSERT INTO videos(bvid,title,url) VALUES('BVPARABILIOF1','B站已有','https://x')").lastrowid
            db.execute("INSERT INTO transcripts(video_id,source,language,content_text) VALUES(?,?,?,?)", (bili, "test", "zh", "B站已有的字幕。"))
            db.execute(
                """INSERT INTO summaries(video_id,summary_type,model_provider,model_name,content_markdown,content_json,is_official)
                   VALUES(?, 'quick', 'bilibili-official', 'bilibili', 'B站已有', ?, 1)""",
                (bili, '{"has_conclusion":true,"summary":"已有","outline":[{"title":"已有","timestamp":0,"part_outline":[{"timestamp":0,"content":"已有内容"}]}]}'),
            )
            bare = db.execute("INSERT INTO videos(bvid,title,url) VALUES('BVPARABARE01','只有总体摘要','https://x')").lastrowid
            db.execute("INSERT INTO transcripts(video_id,source,language,content_text) VALUES(?,?,?,?)", (bare, "test", "zh", "只有总体摘要也有完整字幕。"))
            bare_quick = db.execute(
                """INSERT INTO summaries(video_id,summary_type,model_provider,model_name,content_markdown,content_json,is_official)
                   VALUES(?, 'quick', 'bilibili-official', 'bilibili', 'B站原总体摘要', ?, 1)""",
                (bare, '{"has_conclusion":true,"summary":"原总体摘要","outline":[]}'),
            ).lastrowid
            outline_only = db.execute("INSERT INTO videos(bvid,title,url) VALUES('BVPARAOUTLINE1','只有章节','https://x')").lastrowid
            db.execute("INSERT INTO transcripts(video_id,source,language,content_text) VALUES(?,?,?,?)", (outline_only, "test", "zh", "只有章节也有字幕。"))
            db.execute(
                """INSERT INTO summaries(video_id,summary_type,model_provider,model_name,content_markdown,content_json,is_official)
                   VALUES(?, 'quick', 'bilibili-official', 'bilibili', '无总体文本', ?, 1)""",
                (outline_only, '{"has_conclusion":true,"outline":[{"title":"唯一章节","timestamp":0,"part_outline":[{"timestamp":0,"content":"唯一小节"}]}]}'),
            )
            damaged = db.execute("INSERT INTO videos(bvid,title,url) VALUES('BVPARADAMAGED','损坏 JSON','https://x')").lastrowid
            db.execute("INSERT INTO transcripts(video_id,source,language,content_text) VALUES(?,?,?,?)", (damaged, "test", "zh", "损坏 JSON 仍有字幕。"))
            db.execute(
                """INSERT INTO summaries(video_id,summary_type,model_provider,model_name,content_markdown,content_json,is_official)
                   VALUES(?, 'quick', 'bilibili-official', 'bilibili', '损坏 B站总体摘要', 'not-json', 1)""",
                (damaged,),
            )

        from app.services import admin_auth
        from fixture_account import account_test_client
        client = account_test_client(create_app)
        os.environ["BLIH_TRUSTED_PROXY_PROOF"] = "isolated-proof"
        with database.get_db() as db:
            db.execute("INSERT INTO admin_trusted_sources(source,owner_user_id,source_kind) VALUES('fixture',?,'stable-private-ip')", (user_id,))
        headers = {"Authorization": "Bearer " + admin_auth.issue(user_id)[0],
                   "X-BLIH-Proxy-Proof": "isolated-proof", "X-BLIH-Verified-Source": "fixture"}
        no_subtitle_response = client.post(f"/api/videos/{no_subtitle}/paragraph-summary", headers=headers)
        assert no_subtitle_response.status_code == 409, no_subtitle_response.text
        empty = client.post(f"/api/videos/{empty_subtitle}/paragraph-summary", headers=headers)
        assert empty.status_code == 409 and empty.json()["detail"]["code"] == "empty_subtitle", empty.text

        pending = client.post(f"/api/videos/{p1}/paragraph-summary", headers=headers)
        assert pending.status_code == 409 and nonlocal_calls[0] == 0, pending.text
        disposition = client.post("/api/merge/decline", json={"bvid": "BVPARAPARTS01"}, headers=headers)
        assert disposition.status_code == 200, disposition.text

        generated = client.post(f"/api/videos/{p1}/paragraph-summary", headers=headers)
        assert generated.status_code == 200, generated.text
        body = generated.json()
        assert body["status"] == "generated" and body["source"] == "project", body
        assert body["outline"][0]["part_outline"][0]["timestamp"] == 0, body

        # 插件首先走 cache_only：项目生成的正式 quick 也必须可只读回取，且来源不能伪装成 B 站。
        project_cached = client.get(f"/api/bilibili/conclusion?bvid=BVPARAPARTS01&p=1&cache_only=true")
        assert project_cached.status_code == 200, project_cached.text
        assert project_cached.json()["has_conclusion"] is True
        assert project_cached.json()["source"] == "library-project"
        assert project_cached.json()["summary_source"] == "project"
        # 完全没有正式 quick 时，cache_only 只能明确 cache-miss，不能抓取或生成。
        cache_miss = client.get(f"/api/bilibili/conclusion?bvid=BVPARANOSUB01&cache_only=true")
        assert cache_miss.status_code == 200 and cache_miss.json() == {"has_conclusion": False, "source": "cache-miss"}

        # B站只有总体摘要不是“段落总结完成”：保留原 quick，再独立补一条项目章节。
        bare_generated = client.post(f"/api/videos/{bare}/paragraph-summary", headers=headers)
        assert bare_generated.status_code == 200, bare_generated.text
        bare_body = bare_generated.json()
        assert bare_body["status"] == "generated" and bare_body["source"] == "project", bare_body
        assert bare_body["summary"] == "B站原总体摘要", bare_body
        assert bare_body["paragraph_summary"]["overview_source"] == "bilibili", bare_body
        assert bare_body["paragraph_summary"]["outline_source"] == "project", bare_body
        assert bare_body["paragraph_summary"]["has_outline"] is True, bare_body
        with database.get_db() as db:
            original = db.execute("SELECT id,content_markdown FROM summaries WHERE id=?", (bare_quick,)).fetchone()
            supplement = db.execute("SELECT * FROM summaries WHERE video_id=? AND summary_type='paragraph_complete' AND is_official=1", (bare,)).fetchone()
        assert original == {"id": bare_quick, "content_markdown": "B站原总体摘要"}
        assert supplement and supplement["origin"] == "project-generated" and supplement["model_provider"] == "test-platform"
        detail = client.get(f"/api/videos/by-bvid/BVPARABARE01/detail")
        assert detail.status_code == 200, detail.text
        detail_bundle = detail.json()["paragraph_summary"]
        assert detail_bundle["overview"]["id"] == bare_quick and detail_bundle["overview_source"] == "bilibili"
        assert detail_bundle["outline_source"] == "project" and len(detail_bundle["outline"]) == 2
        # 已补过项目章节时直接读，不重复调模型；B站完整章节与只有章节也同样直接读。
        bare_repeat = client.post(f"/api/videos/{bare}/paragraph-summary", headers=headers)
        assert bare_repeat.status_code == 200 and bare_repeat.json()["status"] == "existing", bare_repeat.text
        outline_only_existing = client.post(f"/api/videos/{outline_only}/paragraph-summary", headers=headers)
        assert outline_only_existing.status_code == 200 and outline_only_existing.json()["status"] == "existing", outline_only_existing.text
        assert nonlocal_calls[0] == 2, nonlocal_calls

        # 损坏 JSON 不可当作完成：原 B站 quick 保留不动，另存项目章节补充。
        damaged_generated = client.post(f"/api/videos/{damaged}/paragraph-summary", headers=headers)
        assert damaged_generated.status_code == 200 and damaged_generated.json()["status"] == "generated", damaged_generated.text
        with database.get_db() as db:
            damaged_rows = db.execute("SELECT summary_type,content_markdown FROM summaries WHERE video_id=? AND is_official=1 ORDER BY id", (damaged,)).fetchall()
        assert damaged_rows == [
            {"summary_type": "quick", "content_markdown": "损坏 B站总体摘要"},
            {"summary_type": "paragraph_complete", "content_markdown": damaged_rows[1]["content_markdown"]},
        ], damaged_rows
        assert nonlocal_calls[0] == 3, nonlocal_calls

        # 这是烧模型的入口：未登录匿名请求必须拒绝；匿名也不能用 BYOK 头绕过管理员维护门槛。
        anonymous = client.post(f"/api/videos/{p1}/paragraph-summary")
        assert anonymous.status_code == 401, anonymous.text
        byok = client.post(
            f"/api/videos/{p1}/paragraph-summary",
            headers={"X-LLM-Provider": "deepseek", "X-LLM-Key": "test-byok-key"},
        )
        assert byok.status_code == 401, byok.text

        # 同一正式槽位重复提交不再触发模型，也不新增第二条正式结果。
        repeat = client.post(f"/api/videos/{p1}/paragraph-summary", headers=headers)
        assert repeat.status_code == 200 and repeat.json()["status"] == "existing", repeat.text
        assert nonlocal_calls[0] == 3, nonlocal_calls
        with database.get_db() as db:
            assert db.execute("SELECT COUNT(*) AS n FROM summaries WHERE video_id=? AND summary_type='quick' AND is_official=1", (p1,)).fetchone()["n"] == 1

        # 多分 P 分开存、分开生成，不会把 P1 的时间轴覆盖到 P2。
        p2_generated = client.post(f"/api/videos/{p2}/paragraph-summary", headers=headers)
        assert p2_generated.status_code == 200 and p2_generated.json()["status"] == "generated", p2_generated.text
        assert nonlocal_calls[0] == 4, nonlocal_calls

        # 有 B 站正式段落总结时必须只读返回，不能调用模型、更不能覆盖。
        bili_existing = client.post(f"/api/videos/{bili}/paragraph-summary", headers=headers)
        assert bili_existing.status_code == 200, bili_existing.text
        assert bili_existing.json()["status"] == "existing" and bili_existing.json()["source"] == "bilibili", bili_existing.text
        assert nonlocal_calls[0] == 4, nonlocal_calls
        bili_cached = client.get(f"/api/bilibili/conclusion?bvid=BVPARABILIOF1&cache_only=true")
        assert bili_cached.status_code == 200, bili_cached.text
        assert bili_cached.json()["has_conclusion"] is True
        assert bili_cached.json()["source"] == "library-cache"
        assert bili_cached.json()["summary_source"] == "bilibili"

        # 格式边界：同一时间合法；跨小时可解析；超出当前分P字幕时长必须拒绝。
        same_time = paragraph_summary._parse_generated_markdown(
            "## 章节\n### 00:00 同时开始\n- 00:00 同时的小节"
        )
        assert same_time["outline"][0]["timestamp"] == same_time["outline"][0]["part_outline"][0]["timestamp"] == 0
        cross_hour = paragraph_summary._parse_generated_markdown(
            "## 章节\n### 01:00:00 跨小时\n- 01:00:01 跨小时小节"
        )
        assert cross_hour["outline"][0]["timestamp"] == 3600 and cross_hour["outline"][0]["part_outline"][0]["timestamp"] == 3601
        try:
            paragraph_summary._validate_outline_in_current_timeline(cross_hour, [{"start": 0, "end": 3600, "text": "当前分P结束"}])
            raise AssertionError("超视频时长的章节不应通过")
        except paragraph_summary.ParagraphSummaryFormatError:
            pass
        # 超安全上下文时按连续字幕行切块，首尾都在，不能再静默 [:24000] 丢尾部。
        long_segments = [{"start": index * 10, "end": index * 10 + 8, "text": "长字幕" * 20} for index in range(5)]
        chunks = paragraph_summary._timeline_chunks(long_segments, 80)
        assert len(chunks) > 1 and [item["start"] for chunk in chunks for item in chunk] == [item["start"] for item in long_segments]

        # 时间回退/大章节与小章节边界错误：第一次模型输出不落库，自动带原文修复一次。
        with database.get_db() as db:
            retry_video = db.execute("INSERT INTO videos(bvid,title,url) VALUES('BVPARARETRY01','自动修复','https://x')").lastrowid
            retry_segments = [{"start": 0, "end": 10, "text": "开场"}, {"start": 20, "end": 30, "text": "后续"}]
            db.execute("INSERT INTO transcripts(video_id,source,language,content_text,segments_json) VALUES(?,?,?,?,?)", (retry_video, "test", "zh", "开场 后续", json.dumps(retry_segments, ensure_ascii=False)))
        repair_calls = [0]
        async def repair_chat(prompt: str, *, task: str, **_kwargs):
            repair_calls[0] += 1
            assert task == "quick_summary"
            assert llm.official_model_enabled()
            if repair_calls[0] == 1:
                # 首章按主题跨聚到后段、下一章又回到前段；不能简单排序后落库。
                return "## 章节\n### 00:00 跨时间主题\n- 00:00 开场\n- 00:20 后段\n### 00:10 中段\n- 00:10 应独立归属", SimpleNamespace(name="test", model="bad")
            assert "校验错误" in prompt and "原输出" in prompt and "连续时间区间" in prompt
            return "## 章节\n### 00:00 开场\n- 00:00 开场内容\n### 00:20 后段\n- 00:20 后续内容", SimpleNamespace(name="test", model="fixed")
        paragraph_summary.chat_completion = repair_chat
        repaired = client.post(f"/api/videos/{retry_video}/paragraph-summary", headers=headers)
        assert repaired.status_code == 200 and repaired.json()["status"] == "generated", repaired.text
        assert repair_calls[0] == 2 and len(repaired.json()["outline"]) == 2, repair_calls

        # 同一进程双击共用一次模型调用；第二个请求只读同一正式结果。
        with database.get_db() as db:
            concurrent_video = db.execute("INSERT INTO videos(bvid,title,url) VALUES('BVPARACONCUR01','并发','https://x')").lastrowid
        concurrent_calls = [0]
        async def concurrent_chat(_prompt: str, *, task: str, **_kwargs):
            concurrent_calls[0] += 1
            assert task == "quick_summary" and llm.official_model_enabled()
            await asyncio.sleep(0)
            return "## 章节\n### 00:00 开始\n- 00:00 内容", SimpleNamespace(name="test", model="once")
        paragraph_summary.chat_completion = concurrent_chat
        async def run_concurrent():
            return await asyncio.gather(
                paragraph_summary.ensure_project_paragraph_summary(concurrent_video, metadata={"title": "并发", "owner": {}}, transcript="字幕", subtitle_segments=[{"start": 0, "end": 10, "text": "字幕"}]),
                paragraph_summary.ensure_project_paragraph_summary(concurrent_video, metadata={"title": "并发", "owner": {}}, transcript="字幕", subtitle_segments=[{"start": 0, "end": 10, "text": "字幕"}]),
            )
        concurrent_results = asyncio.run(run_concurrent())
        assert sorted(result["status"] for result in concurrent_results) == ["existing", "generated"]
        assert concurrent_calls[0] == 1, concurrent_calls
        paragraph_summary.chat_completion = fake_chat

        # 不带可解析时间轴的模型输出一律失败，正式槽位不会留下半成品。
        async def invalid_chat(*_args, **_kwargs):
            return "## 章节\n\n### 开场\n- 没有时间", SimpleNamespace(name="test", model="bad")

        paragraph_summary.chat_completion = invalid_chat
        with database.get_db() as db:
            invalid = db.execute("INSERT INTO videos(bvid,title,url) VALUES('BVPARAINVALID','测试主题','https://x')").lastrowid
            db.execute("INSERT INTO transcripts(video_id,source,language,content_text) VALUES(?,?,?,?)", (invalid, "test", "zh", "测试主题有字幕。"))
        invalid_response = client.post(f"/api/videos/{invalid}/paragraph-summary", headers=headers)
        assert invalid_response.status_code == 502 and invalid_response.json()["detail"]["code"] == "invalid_paragraph_summary", invalid_response.text
        assert invalid_response.json()["detail"]["message"] == "暂未整理出可靠的章节时间轴，请稍后重试。", invalid_response.text
        with database.get_db() as db:
            assert db.execute("SELECT COUNT(*) AS n FROM summaries WHERE video_id=? AND summary_type='quick'", (invalid,)).fetchone()["n"] == 0

        paragraph_summary.chat_completion = old_chat
        paragraph_summary.write_html_artifact = old_artifact

    print("PARAGRAPH SUMMARY PASS")
finally:
    database.DB_PATH = old_db_path
    if old_state_path is None:
        os.environ.pop("BILIUP_MAINTENANCE_STATE_FILE", None)
    else:
        os.environ["BILIUP_MAINTENANCE_STATE_FILE"] = old_state_path
