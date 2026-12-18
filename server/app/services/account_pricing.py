"""把正式报价器的结果投影为用户能读懂的 AI 处理费表。"""
from .credit_ledger import LedgerError, price_quote, subtitle_price_tiers
from .motion_requests import public_agent_available


def account_pricing(db):
    try:
        tiers = subtitle_price_tiers()
    except LedgerError:
        return {"configured": False, "standard_max_chars": None, "long_max_chars": None,
                "rows": [], "non_knowledge_amount": None}
    standard = tiers["standard_max_chars"]
    long = tiers["long_max_chars"]

    def amounts(segment):
        try:
            return [price_quote(segment, subtitle_chars=n)["amount"] for n in (0, standard + 1, long + 1)]
        except LedgerError:
            return None

    paragraph, formal, analysis = (amounts(key) for key in ("P", "A", "B"))
    combined = [a + b for a, b in zip(formal, analysis)] if formal and analysis else None
    motion = amounts("MOTION") if public_agent_available(db) else None
    rows = [
        {"key": "paragraph", "label": "单独生成分段概要", "amounts": paragraph},
        {"key": "formal", "label": "全文梳理", "amounts": formal},
        {"key": "analysis", "label": "单独补专题解读", "amounts": analysis},
        {"key": "combined", "label": "全文梳理＋专题解读", "amounts": combined},
        {"key": "motion", "label": "重点逻辑动画", "amounts": motion},
    ]
    return {"configured": any(row["amounts"] for row in rows), "standard_max_chars": standard,
            "long_max_chars": long, "rows": rows,
            "non_knowledge_amount": price_quote("A", non_knowledge=True)["amount"] if formal else None}
