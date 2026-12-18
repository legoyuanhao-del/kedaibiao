"""隔离试读。轻量路径在速览后一次判断收录、学科和类型。"""
import asyncio
import json
import re

from server.app.services.reading_board import generate_board_guide

from . import correction_notes, decision_notes, hybrid, local_review, prompts, routing


def clean(value):
    return re.sub(r"^\s*```(?:json|markdown)?\s*|\s*```\s*$", "", value.strip())


async def run_light(conn, video_id, title, sentences, chapters, call, *, manual, decide=None):
    """隔离试读入口。使用已备好提示模块的副本，全文与分类都不写回正式库。"""
    nodes, types = routing.catalog(conn)

    def compose(markdown, record):
        return routing.writing_prompt(conn, video_id, record, board=markdown)

    # 只在 Mac 显式传入独立判定器时开启。原句列表始终用于生成时间锚点。
    audit = {}
    if decide is not None:
        _, audit = await asyncio.to_thread(decision_notes.note_material, sentences, decide)

    async def local_call(step, prompt, temperature):
        if step == "board" and audit.get("omitted"):
            prompt = decision_notes.prepare_prompt(prompt, sentences, audit["omitted"])
        return await call(step, prompt, temperature)

    result = await run(title, sentences, chapters, None, compose, local_call, light=(nodes, types, manual))
    if decide is not None:
        result["note_review"] = audit
        try:
            result["board_review"] = await asyncio.to_thread(
                decision_notes.check_board, "\n".join(sentences), result["formal"]["content_markdown"], decide)
        except Exception:
            result["board_review"] = {"unavailable": True}
    return result


async def run(title, sentences, chapters, classify, compose, call, *, light=None):
    """classify(板书) 保存或复用当前分类，返回 completion_state 和分类记录。
    compose(板书, 分类记录) 根据该次分类选择正式模板。call 接收步骤名、提示词、温度。
    """
    async def ask(name, prompt, temperature=0):
        return json.loads(clean(await call(name, prompt, temperature)))

    # 分类和专题都使用通过回看点检查的同一份板书。专题写作仍可对照字幕。
    board, formal = await generate_board_guide(title, sentences, chapters, call)
    markdown = formal["content_markdown"]
    if light is not None:
        nodes, types, manual = light
        overview = json.loads(formal["content_json"])
        overview.pop("reading_guide", None)
        material = routing.short_material(overview or markdown, sentences)
        choice = await ask("finalroute", routing.classification_prompt(title, material, nodes, types))
        state, record = routing.decide(choice, nodes, types, manual=manual)
    else:
        state, record = await classify(markdown)
    return await finish(board, formal, sentences, state, record, compose, call, title=title)


async def finish(board, formal, sentences, state, record, compose, call, *, title=""):
    async def ask(name, prompt, temperature=0):
        return json.loads(clean(await call(name, prompt, temperature)))

    markdown = formal["content_markdown"]
    result = dict(guide=board, formal=formal, classification_state=state, classification=record)
    # 轻量路径用独立的通用状态。旧接口的失败、校验不通过等状态仍不触发写作。
    if state not in ("completed", "general") or not record or record.get("knowledge_status") != "knowledge":
        return result
    analysis_type = record.get("analysis_type_id")
    if state == "completed" and (not analysis_type or not record.get("node_id")):
        raise ValueError("已完成的知识分类缺少学科或分析类型")
    pairs = prompts.contrast_examples(sentences)
    base_prompt = compose(markdown, record)
    topic = clean(await call("topicFinal", prompts.topic_prompt(base_prompt, pairs), 0.15))
    article, notes = correction_notes.split(topic, sentences)
    if not correction_notes.has_article(article):
        raise ValueError("专题写作没有返回正文")
    article, log, review_meta = await local_review.review_article(article, sentences, call, base_prompt=base_prompt, title=title)
    choice = await ask("rich", hybrid.prompt(article))
    structure = hybrid.build(article, choice, analysis_type, include_evidence_check=False)
    if notes:
        structure["correction_notes"] = notes
    return dict(result, review=log, review_meta=review_meta, article=article, structure=structure)
