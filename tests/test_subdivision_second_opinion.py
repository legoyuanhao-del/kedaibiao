"""二审与审批走真实本机 SQLite，所有模型调用均由断言过的替身提供。"""
from pathlib import Path
import os
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def test_subdivision_second_opinion(tmp_path):
    result = subprocess.run(
        [sys.executable, "-B", __file__], cwd=ROOT, capture_output=True, text=True, timeout=90,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "TMPDIR": str(tmp_path),
             "BLIH_DATA_DIR": str(tmp_path / "data"), "PYTHONPATH": str(ROOT / "server"),
             "BLIH_PUBLIC_ACCOUNTS_ENABLED": "true"},
    )
    assert result.returncode == 0, result.stdout + result.stderr


def exercise():
    import asyncio
    import json
    import socket
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch
    from fastapi import HTTPException
    import pytest
    from app.api import shared
    from app.api.routes_admin import correction
    from app.api.routes_analysis import analysis
    from app.core.database import get_db, init_db
    from app.services import classification_v2 as cv, classifier_v2, jobs, llm, paragraph_summary as ps, prompt_modules, taxonomy

    def no_network(*_args, **_kwargs):
        raise AssertionError("此契约测试禁止访问网络")

    socket.socket.connect = no_network
    init_db()
    jobs.ensure_jobs_columns()
    with get_db() as db:
        admin_id = db.execute(
            """INSERT INTO users(email,username,role,email_verified)
               VALUES('review@example.invalid','review-admin','admin',1)"""
        ).lastrowid
        shared._set_request_user(db.execute("SELECT * FROM users WHERE id=?", (admin_id,)).fetchone())
        version = db.execute("INSERT INTO taxonomy_versions(version,status) VALUES('review-test','published')").lastrowid
        root, other_root = [
            db.execute(
                """INSERT INTO taxonomy_nodes(version_id,node_key,name,slug,depth,definition)
                   VALUES(?,?,?,?,1,?)""", (version, name, name, name, name + "边界")
            ).lastrowid for name in ("一级学科", "外部学科")
        ]
        l2 = taxonomy.add_content_cluster(db, root, "现役二级", "完整定义二级段落末尾")
        l3 = taxonomy.add_content_cluster(db, l2, "现役三级", "完整定义三级段落末尾", depth=3)
        outside = taxonomy.add_content_cluster(db, other_root, "另一子树", "不能越界")
        dead = taxonomy.add_content_cluster(db, l2, "废弃三级", "不能看到", depth=3)
        db.execute("UPDATE taxonomy_nodes SET content_status='inactive' WHERE id=?", (dead,))
        retired_parent = taxonomy.add_content_cluster(db, root, "失效父级")
        orphan = taxonomy.add_content_cluster(db, retired_parent, "父级失效的三级", depth=3)
        db.execute("UPDATE taxonomy_nodes SET content_status='inactive' WHERE id=?", (retired_parent,))
        assert cv.completion_state(db, {"knowledge_status": "knowledge", "node_id": orphan}) == "invalid"
        db.execute("INSERT INTO analysis_types(type_id,name_zh,scope,version) VALUES('review','测试','general','review')")
        db.execute("UPDATE classifier_policies SET status='archived' WHERE status='published'")
        db.execute("INSERT INTO classifier_policies(version,status,content) VALUES(999,'published','测试分类器')")
        prompt_modules.add_cluster_focus(db, l2, "二级关注点")
        l3_key = db.execute("SELECT node_key FROM taxonomy_nodes WHERE id=?", (l3,)).fetchone()["node_key"]
        prompt_modules._insert_prompt_module(
            db, "domain_lens", l3_key, 1, '{"attributes":[{"key":"nope","text":"三级镜头不能生效"}]}',
            "published", "manual",
        )
        assert prompt_modules.merge_domain_lens(db, l2) == prompt_modules.merge_domain_lens(db, l3)
        with pytest.raises(ValueError):
            prompt_modules.add_cluster_focus(db, l3, "非法三级关注点")
        with pytest.raises(ValueError):
            taxonomy.add_content_cluster(db, l2, "现 役 三 级", depth=3)

    def video(number, current=None):
        with get_db() as db:
            vid = db.execute(
                "INSERT INTO videos(bvid,page_number,url,title,duration) VALUES(?,1,'https://example.invalid','完整标题',60)",
                (f"BVTEST{number:06d}",),
            ).lastrowid
            db.execute("INSERT INTO transcripts(video_id,content_text,segments_json) VALUES(?,?,?)",
                       (vid, "字幕测试。"*80, json.dumps([{"from": 0, "to": 10, "content": "字幕测试。"}])))
            db.execute(
                "INSERT INTO summaries(video_id,summary_type,content_markdown,is_official) VALUES(?,'formal',?,1)",
                (vid, "完整全文（结尾不可丢）"),
            )
            if current is not None:
                cv.set_classification(db, vid, "knowledge", current, "review", source="manual_correction")
            return vid

    stage1 = dict(knowledge_status="knowledge", node_id=root, analysis_type_id="review", content_features=[],
                  reason="一审一级理由", confidence=.93, taxonomy_gap=None, type_gap=None)
    stage2 = dict(chosen_node_id=None, confidence=.5, reason="一审摇摆原因",
                  gap={"proposed_node": "一审候选", "reason": "一审候选理由"})
    primary = SimpleNamespace(name="mimo", model="mimo-v2.6-flash")
    second = SimpleNamespace(name="deepseek", model="deepseek-v4-pro")

    def proposal(depth, parent, name, coverage=20):
        return {"decision": "propose_new", "proposed_depth": depth, "proposed_parent_node_id": parent,
                "proposed_node": name, "definition": "跨视频的固定领域边界", "best_existing_coverage": coverage,
                "reason": "各现役二级都无法覆盖主线，该领域能稳定收录多篇。"}

    def classify(vid, review, first_stage2=stage2):
        primary_chat = AsyncMock(side_effect=[
            (json.dumps(stage1, ensure_ascii=False), primary),
            (json.dumps(first_stage2, ensure_ascii=False), primary),
        ])
        secondary = AsyncMock(return_value=(json.dumps(review, ensure_ascii=False), second) if review else None)
        with patch.object(analysis, "_request_classification", primary_chat), patch.object(llm, "classification_second_opinion", secondary):
            result = asyncio.run(analysis._maybe_classify_v2(vid))
        primary_chat.assert_awaited()
        assert secondary.await_count == 1
        assert secondary.await_args.kwargs["primary"] == (primary.name, primary.model)
        prompt = secondary.await_args.args[0]
        for expected in ("完整标题", "完整全文（结尾不可丢）", "完整定义二级段落末尾", "完整定义三级段落末尾",
                         "一审摇摆原因", "宁归勿建", "70%", "不为一篇建新类"):
            assert expected in prompt
        assert all(name not in prompt for name in ("另一子树", "废弃三级", "父级失效的三级"))
        return result

    for v, node in ((video(1), l2), (video(2), l3)):
        result = classify(v, {"decision": "assign_existing", "node_id": node, "reason": "适合现有分类"})
        assert result["status"] == "done"
        with get_db() as db:
            assert cv.get_current(db, v)["node_id"] == node
            analysis._assert_analysis_generation_gate(db, v, require_formal=True, require_knowledge=True)

    v2a, v2b, v3a, unrelated, stale = video(3), video(4), video(5), video(6, root), video(7)
    assert classify(v2a, proposal(2, root, "二级新案"))["status"] == "pending"
    assert classify(v2b, proposal(2, root, "二级 新案"))["status"] == "pending"
    assert classify(v3a, proposal(3, l2, "三级新案"))["status"] == "pending"
    assert classify(stale, proposal(2, root, "二级新案"))["status"] == "pending"
    with get_db() as db:
        cv.set_classification(db, stale, "knowledge", l2, "review", source="manual_correction")
        candidate_ids = {
            r["video_id"]: r["id"] for r in db.execute("SELECT * FROM classification_candidates WHERE kind='model_gap'")
        }
        assert set(candidate_ids) == {v2a, v2b, v3a, stale}
        for v in (v2a, v3a):
            current = cv.get_current(db, v)
            assert current["node_id"] == root
            assert cv.completion_state(db, current) == "pending"
            analysis._assert_analysis_generation_gate(db, v, require_formal=True, require_knowledge=True)
        for invalid in (proposal(2, root, "不该新增", 70), proposal(3, outside, "越界"),
                        {"decision": "assign_existing", "node_id": outside, "reason": "越界"}):
            with pytest.raises(ValueError):
                classifier_v2.validate_second_opinion(db, root, invalid)

    assert classify(video(8), None, {**stage2, "chosen_node_id": l2, "gap": None})["status"] == "pending"
    groups = correction.list_classification_candidates()["items"]
    assert groups[0]["candidate_ids"] == [candidate_ids[v2a], candidate_ids[v2b]]
    assert {p["id"] for p in groups[0]["parent_options"]} == {root, l2}
    assert groups[0]["definition"] == "跨视频的固定领域边界"

    cls = correction.ClassificationApproval
    with patch.object(correction, "create_job", wraps=correction.create_job) as enqueue:
        result = correction.approve_classification_candidate(candidate_ids[v2a], cls(
            depth=2, parent_node_id=root, name="二级修订", definition="确认的二级定义",
            focus="只补充一段关注点", resume_missing=True, rejudge_other_pending=True,
        ))
    assert result["classified_video_ids"] == [v2a, v2b]
    assert result["accepted_candidate_ids"] == [candidate_ids[v2a], candidate_ids[v2b]]
    assert result["resume_video_ids"] == [v2a, v2b] and len(result["resume_job_ids"]) == 4
    kinds = [r.args[0] for r in enqueue.call_args_list]
    assert kinds == ["resume_classified_paragraph", "resume_classified_artifacts"] * 2 + ["batch_rejudge"]
    rejudged = {r["id"] for r in enqueue.call_args_list[-1].kwargs["params"]["rows"]}
    assert unrelated in rejudged and rejudged.isdisjoint({v2a, v2b})

    para_job, topic_job = result["resume_job_ids"][:2]
    outline = AsyncMock(return_value=("## 总体概述\n实际摘要\n\n## 章节\n### 00:00 开始\n- 00:00 内容", second))
    jobs.claim_next_jobs("resume-test", limit=5)
    with patch.object(ps, "_generate_paragraph_outline", outline):
        jobs.execute_job(para_job, worker_id="resume-test")
    paragraph_job = jobs.get_job(para_job)
    assert paragraph_job["status"] == "succeeded", paragraph_job
    assert ps.get_paragraph_summary_bundle(v2a)["has_outline"]
    outline.assert_awaited_once()

    topic = AsyncMock(return_value={"results": {"analysis": {"structure_status": "partial"}}})
    with patch.object(analysis, "_job_generate_artifact", topic):
        jobs.execute_job(topic_job, worker_id="resume-test")
    assert jobs.get_job(topic_job)["status"] == "failed"
    assert ps.get_paragraph_summary_bundle(v2a)["has_outline"]
    topic.assert_awaited_once()
    shared._set_request_user({"id": admin_id, "role": "admin"})

    existing = {"steps": {"typed_analysis": {"status": "completed"}, "components": {"status": "partial"}},
                "analysis": {"id": 15, "content_markdown": "复用已落库正文"}}
    restructure = AsyncMock(return_value={"structure_status": "completed"})
    with patch.object(analysis, "_chain_db_snapshot", return_value=existing), \
            patch.object(analysis, "_job_restructure_analysis", restructure):
        asyncio.run(correction._job_resume_classified_artifacts(topic_job, {"video_id": v2a}))
    restructure.assert_awaited_once_with(topic_job, {
        "video_id": v2a, "analysis_id": 15, "content_markdown": "复用已落库正文",
    })
    with pytest.raises(HTTPException):
        correction.approve_classification_candidate(candidate_ids[v3a], cls(
            depth=3, parent_node_id=l2, name="三级新案", definition="定义", focus="三级不可设置",
        ))
    result3 = correction.approve_classification_candidate(candidate_ids[v3a], cls(
        depth=3, parent_node_id=l2, name="三级修订", definition="确认的三级定义",
    ))
    with get_db() as db:
        node = db.execute("SELECT * FROM taxonomy_nodes WHERE id=?", (result3["cluster_id"],)).fetchone()
        assert (node["depth"], node["parent_id"], node["definition"]) == (3, l2, "确认的三级定义")
        assert cv.get_current(db, v3a)["node_id"] == node["id"]
        assert not prompt_modules.get_published(db, "domain_lens", node["node_key"])
        assert cv.get_current(db, unrelated)["node_id"] == root
        assert cv.get_current(db, stale)["node_id"] == l2
        l2_new = prompt_modules.merge_domain_lens(db, result["cluster_id"])
        assert l2_new["merged"]["attributes"] == ["只补充一段关注点"]

    selected = {"providers": {"qwen": {"api_key": "local-test-key", "base_url": "https://example.invalid"}}}
    chat = AsyncMock(return_value=("{}", second))
    with patch.dict(os.environ, {"LLM_CLASSIFICATION_SECOND_OPINION_PROVIDER": "qwen",
                                 "LLM_CLASSIFICATION_SECOND_OPINION_MODEL": "qwen3.8-flash"}), \
            patch.object(llm, "load_official_llm_config", return_value=selected), \
            patch.object(llm, "_chat_completion_with_provider", chat):
        asyncio.run(llm.classification_second_opinion("测试", primary=("mimo", primary.model)))
        assert asyncio.run(llm.classification_second_opinion("测试", primary=("qwen", "qwen3.8-flash"))) is None
    chat.assert_awaited_once()
    provider = chat.await_args.args[2]
    assert (provider.name, provider.model) == ("qwen", "qwen3.8-flash")
    assert chat.await_args.kwargs["thinking"] is False


if __name__ == "__main__":
    exercise()
