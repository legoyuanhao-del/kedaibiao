"""验证正式写作、关键人物重跑和组件重建共享同一正文边界。"""
import asyncio
from contextlib import contextmanager
import json
from types import SimpleNamespace

import pytest

from app.api import shared
from app.services.subject_correction_notes import SEPARATOR


@pytest.mark.parametrize("accept_rerun", [False, True])
def test_official_subject_notes_survive_component_rebuild(monkeypatch, accept_rerun):
    transcript = "字幕给出 12.5% 的处理效果。另一指标以 20 件计。"
    first_body = "## 一、试验条件\n\n试验只覆盖当前工作范围。"
    retry_body = "## 一、关键人物\n\n讲者负责这次试验。"
    first_note = dict(kind="correction", original="12.5%", explanation="保留百分号。")
    retry_note = dict(kind="uncertain", original="20件", explanation="未交代测量周期。")
    false_note = dict(kind="uncertain", original="12.5", explanation="丢了单位。")
    first_output = "# 专题\n\n" + first_body + "\n" + SEPARATOR + "\n" + json.dumps([first_note, false_note])
    retry_output = "# 专题\n\n" + retry_body + "\n" + SEPARATOR + "\n" + json.dumps([retry_note])
    provider = SimpleNamespace(name="fixture", model="fixture")
    stored = {}
    generated = []

    class Database:
        def execute(self, sql, args):
            if sql.startswith("SELECT") and "video_classifications" in sql:
                return SimpleNamespace(fetchone=lambda: {
                    "id": 1, "knowledge_status": "knowledge", "analysis_type_id": "science_explanation",
                })
            if sql.startswith("SELECT content_json"):
                return SimpleNamespace(fetchone=lambda: {"content_json": stored["parsed"]})
            assert sql.startswith("UPDATE analyses SET content_json"), sql
            stored["parsed"] = args[0]

    @contextmanager
    def database():
        yield Database()

    async def model(prompt, **kwargs):
        assert prompt == "fixture writing prompt"
        generated.append(prompt)
        if len(generated) == 1:
            return first_output, provider
        assert len(generated) == 2
        return retry_output, provider

    def save(_video, _type, _provider, _model, article, content_json, **kwargs):
        stored.update(article=article, parsed=content_json)
        return 2

    def compose_structure(_conn, classification_id, article_markdown, **kwargs):
        assert classification_id == 1
        assert article_markdown == stored["article"]
        assert SEPARATOR not in article_markdown
        assert "保留百分号" not in article_markdown and "未交代测量周期" not in article_markdown
        return {key: [] for key in (
            "relation_batches", "semantic_batches", "relation_candidates", "semantic_candidates",
        )}

    async def refine(article, *_args):
        assert SEPARATOR not in article
        return article, {"supplemented": False}

    monkeypatch.setattr(shared, "get_db", database)
    monkeypatch.setattr(shared, "chat_completion", model)
    monkeypatch.setattr(shared, "_check_and_supplement", refine)
    monkeypatch.setattr(shared, "save_analysis", save)
    monkeypatch.setattr(shared, "_is_official_version", lambda *_: False)
    monkeypatch.setattr(shared, "run_mechanical_check", lambda *_: None)
    monkeypatch.setattr(shared, "_record_analysis_provenance", lambda *_: None)
    monkeypatch.setattr(shared, "_key_people_rerun_enabled", lambda: True)
    monkeypatch.setattr(shared, "official_model_enabled", lambda: True)
    monkeypatch.setattr(shared, "_key_people_check", lambda _id, article, _job: {
        "missing": not (accept_rerun and article == retry_body),
    })
    monkeypatch.setattr(shared, "planned_provider", lambda *_: (provider.name, provider.model))
    monkeypatch.setattr(shared.prompt_composer, "compose_typed_writing", lambda *_args, **_kwargs: {
        "final_prompt": "fixture writing prompt", "analysis_type_name": "科普解读",
        "analysis_type_id": "science_explanation", "composition_id": 5,
        "final_hash": "fixture", "transcript": transcript,
    })
    monkeypatch.setattr(shared.prompt_composer, "compose_staged_structuring_passes", compose_structure)

    result = asyncio.run(shared._generate_analysis(1, {}, transcript))
    assert len(generated) == 2
    assert result["structure_status"] == "completed"
    assert stored["article"] == (retry_body if accept_rerun else first_body)
    parsed = json.loads(stored["parsed"])
    assert parsed["writing"]["draft_markdown"] == first_output
    notes = [retry_note if accept_rerun else first_note]
    assert parsed["structure"]["correction_notes"] == notes
    assert not any(w.startswith("disclaimer_section_malformed") for w in parsed["structure"]["warnings"])

    rebuilt = asyncio.run(shared.run_structuring_pass_for_analysis(1, 2, stored["article"]))
    assert rebuilt["status"] == "completed"
    assert rebuilt["correction_notes"] == notes
    assert json.loads(stored["parsed"])["structure"]["correction_notes"] == notes
    assert len(generated) == 2
