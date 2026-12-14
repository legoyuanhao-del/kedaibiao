"""试读和正式写作共用同一套附注校验，保留试读脚本入口。"""
from server.app.services.subject_correction_notes import SEPARATOR, has_article, split

__all__ = ["SEPARATOR", "has_article", "split"]
