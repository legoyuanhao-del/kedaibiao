"""隔离试读。轻量路径在速览后一次判断收录、学科和类型。"""
import json
import re

from server.app.services.reading_guide import formal_payload

from . import correction_notes, hybrid, local_review, prompts, routing


def clean(value):
    return re.sub(r"^\s*```(?:json|markdown)?\s*|\s*```\s*$", "", value.strip())


async def run_light(conn, video_id, title, sentences, chapters, call, *, manual):
    """隔离试读入口。使用已备好提示模块的副本，全文与分类都不写回正式库。"""
    nodes, types = routing.catalog(conn)

    def compose(markdown, record):
        return routing.writing_prompt(conn, video_id, record, board=markdown)

    return await run(title, sentences, chapters, None, compose, call, light=(nodes, types, manual))


async def run(title, sentences, chapters, classify, compose, call, *, light=None):
    """classify(板书) 保存或复用当前分类，返回 completion_state 和分类记录。
    compose(板书, 分类记录) 根据该次分类选择正式模板。call 接收步骤名、提示词、温度。
    """
    async def ask(name, prompt, temperature=0):
        return json.loads(clean(await call(name, prompt, temperature)))

    draft = await ask("board", prompts.board_prompt(title, sentences, chapters), 0.15)
    # 分类和专题都使用通过回看点检查的同一份板书。专题写作仍可对照字幕。
    is_long = bool(chapters) and sum(map(len, sentences)) >= 10000
    board = draft
    if is_long:
        patch = await ask("long", prompts.long_board_prompt(draft, chapters), 0.12)
        board = prompts.checked_long_board(draft, patch, chapters)
    elif (request := prompts.bridge_prompt(draft["board"], sentences, chapters)):
        patch = await ask("bridge", request, 0.12)
        board = prompts.merge_board(draft, patch, sentences)
    formal = formal_payload(board, sentences)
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
