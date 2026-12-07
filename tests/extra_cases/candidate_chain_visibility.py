#!/usr/bin/env python3
"""候选正式总结仅对同一运行任务可见的隔离验收（零模型调用）。"""
from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path

from app.core import database


class _FakeProvider:
    name = "fake"
    model = "fake-model"


async def _run() -> None:
    old_db = database.DB_PATH
    try:
        with tempfile.TemporaryDirectory() as directory:
            database.DB_PATH = Path(directory) / "candidate-visibility.db"
            database.init_db()

            # 路由在建表后导入，所有读取都落在本临时库；不调用 MiMo。
            from app.api.routes_analysis import analysis
            from app.services import jobs

            with database.get_db() as db:
                user = db.execute(
                    "INSERT INTO users(phone,password_hash,role) VALUES ('candidate-u','x','user')"
                ).lastrowid
                p1 = db.execute(
                    "INSERT INTO videos(bvid,url,title,page_number,imported_by) VALUES ('BVC','https://x/1','单P',1,?)",
                    (user,),
                ).lastrowid
                p2 = db.execute(
                    "INSERT INTO videos(bvid,url,title,page_number,imported_by) VALUES ('BVC','https://x/2','多P-2',2,?)",
                    (user,),
                ).lastrowid
                p0 = db.execute(
                    "INSERT INTO videos(bvid,url,title,page_number,imported_by) VALUES ('BV0','https://x/0','空候选',1,?)",
                    (user,),
                ).lastrowid
                # 旧 current 必须继续供公开/其它任务读取，且不能被候选覆盖。
                old_id = db.execute(
                    """INSERT INTO summaries
                    (video_id,summary_type,content_markdown,content_json,is_official,publication_status)
                    VALUES (?, 'formal', 'OLD-PUBLISHED-' || printf('%090d', 1), '{\"主题\":\"old\"}', 1, 'published')""",
                    (p1,),
                ).lastrowid
                own_id = db.execute(
                    """INSERT INTO summaries
                    (video_id,summary_type,content_markdown,content_json,is_official,source_job_id,publication_status)
                    VALUES (?, 'formal', 'OWN-CANDIDATE-' || printf('%090d', 2), NULL, 0, 'job-own', 'candidate')""",
                    (p1,),
                ).lastrowid
                other_id = db.execute(
                    """INSERT INTO summaries
                    (video_id,summary_type,content_markdown,content_json,is_official,source_job_id,publication_status)
                    VALUES (?, 'formal', 'OTHER-CANDIDATE-' || printf('%090d', 3), '{\"主题\":\"other\"}', 0, 'job-other', 'candidate')""",
                    (p1,),
                ).lastrowid
                p2_id = db.execute(
                    """INSERT INTO summaries
                    (video_id,summary_type,content_markdown,content_json,is_official,source_job_id,publication_status)
                    VALUES (?, 'formal', 'P2-CANDIDATE-' || printf('%090d', 4), '{\"主题\":\"p2\"}', 0, 'job-own', 'candidate')""",
                    (p2,),
                ).lastrowid

            # 0/1/多候选；公开和另一任务绝不能见到 job-own 的候选。
            assert analysis._job_aware_formal_summary(p0) is None
            assert analysis._job_aware_formal_summary(p1)["id"] == old_id
            assert analysis._job_aware_formal_summary(p1, "job-own")["id"] == own_id
            assert analysis._job_aware_formal_summary(p1, "job-other")["id"] == other_id
            assert analysis._job_aware_formal_summary(p1, "job-unrelated")["id"] == old_id
            assert analysis._job_aware_formal_summary(p2, "job-own")["id"] == p2_id
            assert analysis._job_aware_formal_summary(p2) is None
            active_token = jobs._ACTIVE_JOB_OWNER.set(("job-own", "isolated-worker"))
            try:
                assert analysis._job_aware_formal_summary(p1)["id"] == own_id
            finally:
                jobs._ACTIVE_JOB_OWNER.reset(active_token)
            assert analysis._latest_formal_summary_id(p1, "job-own") == own_id
            assert analysis._latest_formal_summary_id(p1) == old_id

            # 字段补全和非知识说明只能写同 job 的候选，不能篡改旧 current。
            original_chat = analysis.chat_completion

            async def fake_chat(_prompt, **_kwargs):
                return json.dumps({"主题": "own", "视频结构": "own-structure", "说明": "own-note"}), _FakeProvider()

            analysis.chat_completion = fake_chat
            try:
                assert await analysis._ensure_formal_summary_fields(p1, "job-own") is True
                await analysis._write_non_knowledge_note(p1, "candidate-only", "job-own")
            finally:
                analysis.chat_completion = original_chat
            with database.get_db() as db:
                old_json = json.loads(db.execute("SELECT content_json FROM summaries WHERE id=?", (old_id,)).fetchone()["content_json"])
                own_json = json.loads(db.execute("SELECT content_json FROM summaries WHERE id=?", (own_id,)).fetchone()["content_json"])
            assert old_json == {"主题": "old"}
            assert own_json["主题"] == "own" and own_json["非知识类说明"] == "own-note"

            # no_formal_summary 回归：同 job 的候选要进入分类，并且 prompt 必须使用 own 而非 old。
            original_build = analysis.classifier_v2.build_classifier_prompt_stage1
            original_validate = analysis.classifier_v2.validate_stage1_result
            original_set = analysis.classification_v2.set_classification
            original_mark = analysis._mark_non_knowledge
            original_chat = analysis.chat_completion
            seen_prompts: list[str] = []

            def fake_build(_db, _video, formal_markdown, _weak_refs):
                seen_prompts.append(formal_markdown)
                return {"final_prompt": "fake-stage1", "classifier_policy_version": 1}

            def fake_validate(_db, _data):
                return {
                    "ok": True,
                    "cleaned": {
                        "knowledge_status": "non_knowledge",
                        "node_id": None,
                        "analysis_type_id": None,
                        "confidence": 0.9,
                        "reason": "fake result",
                        "type_gap": None,
                    },
                    "warnings": [],
                }

            def fake_set(*_args, **_kwargs):
                return 1

            async def fake_mark(*_args, **_kwargs):
                return None

            async def fake_stage1_chat(_prompt, **_kwargs):
                return "{}", _FakeProvider()

            analysis.classifier_v2.build_classifier_prompt_stage1 = fake_build
            analysis.classifier_v2.validate_stage1_result = fake_validate
            analysis.classification_v2.set_classification = fake_set
            analysis._mark_non_knowledge = fake_mark
            analysis.chat_completion = fake_stage1_chat
            try:
                classified = await analysis._maybe_classify_v2(p1, "job-own", force=True)
                no_access = await analysis._maybe_classify_v2(p2, "job-unrelated", force=True)
            finally:
                analysis.classifier_v2.build_classifier_prompt_stage1 = original_build
                analysis.classifier_v2.validate_stage1_result = original_validate
                analysis.classification_v2.set_classification = original_set
                analysis._mark_non_knowledge = original_mark
                analysis.chat_completion = original_chat
            assert classified["status"] == "done", classified
            assert seen_prompts == ["OWN-CANDIDATE-" + "0" * 89 + "2"], seen_prompts
            assert no_access == {"status": "skipped", "reason": "no_formal_summary"}, no_access

            # 失败撤回后本 job 也只能看到旧 current；另一条没有旧 current 的
            # 多 P 候选成功发布后，公开读取才会看到它。
            with database.get_db() as db:
                db.execute("UPDATE summaries SET publication_status='withdrawn' WHERE id=?", (own_id,))
            assert analysis._job_aware_formal_summary(p1, "job-own")["id"] == old_id
            with database.get_db() as db:
                db.execute(
                    "UPDATE summaries SET is_official=1, publication_status='published' WHERE id=?",
                    (p2_id,),
                )
            assert analysis._job_aware_formal_summary(p2)["id"] == p2_id
            with database.get_db() as db:
                old = db.execute("SELECT is_official,publication_status FROM summaries WHERE id=?", (old_id,)).fetchone()
            assert old == {"is_official": 1, "publication_status": "published"}

            print("CANDIDATE CHAIN VISIBILITY PASS")
    finally:
        database.DB_PATH = old_db


if __name__ == "__main__":
    asyncio.run(_run())
