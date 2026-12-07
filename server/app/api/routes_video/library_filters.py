"""列表的只读分段状态，与详情使用同一份产物校验规则。"""
from functools import lru_cache

from app.services.paragraph_summary import has_complete_project_outline, has_usable_outline


@lru_cache(maxsize=512)
def _has_outline(content_json, provider, kind):
    row = {"content_json": content_json}
    if kind == "quick" and provider == "bilibili-official":
        return int(has_usable_outline(row))
    return int(has_complete_project_outline(row))


def register_outline_reader(db):
    # 仅当前SQLite连接生效，无schema/数据写入；缓存按正文值失效，不能缓存旧状态。
    db.create_function("library_has_outline", 3, _has_outline, deterministic=True)


def paragraph_present_expr(alias="v"):
    # 与bundle同样只检查最新quick及最新独立补充，旧的完整行不能冒充新产物。
    return f"""(
      EXISTS(SELECT 1 FROM summaries qs WHERE qs.id = (
        SELECT id FROM summaries WHERE video_id={alias}.id AND summary_type='quick'
          AND is_official=1 ORDER BY id DESC LIMIT 1
      ) AND library_has_outline(qs.content_json, qs.model_provider, 'quick'))
      OR EXISTS(SELECT 1 FROM summaries ps WHERE ps.id = (
        SELECT id FROM summaries WHERE video_id={alias}.id
          AND summary_type IN ('paragraph_complete','paragraph') AND is_official=1
          ORDER BY id DESC LIMIT 1
      ) AND library_has_outline(ps.content_json, ps.model_provider, 'paragraph'))
    )"""
