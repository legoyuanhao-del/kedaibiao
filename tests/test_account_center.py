"""积分页按真实报价分档，未开放的项目不能误导用户。"""
import json
import sqlite3
import time

import pytest

from app.services.account_pricing import account_pricing
from app.services.credit_ledger import price_quote


@pytest.fixture
def db(monkeypatch):
    monkeypatch.delenv("BLIH_MOTION_AGENT_ID", raising=False)
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE motion_agents(id TEXT, enabled INTEGER, expires_at REAL)")
    yield conn
    conn.close()


def test_pricing(db, monkeypatch):
    config = dict(pricing_version="site", P=5, A=15, B=30, non_knowledge=0)
    monkeypatch.setenv("BLIH_PHASE1_PRICES_JSON", json.dumps(config))
    prices = account_pricing(db)
    data = {row["key"]: row["amounts"] for row in prices["rows"]}
    assert prices["configured"] and prices["non_knowledge_amount"] == 0
    assert data == dict(paragraph=[5, 10, 20], formal=[15, 30, 60], analysis=[30, 60, 120],
                        combined=[45, 90, 180], motion=None)
    for n, i in [(0, 0), (15000, 0), (15001, 1), (40000, 1), (40001, 2)]:
        assert data["combined"][i] == sum(price_quote(seg, subtitle_chars=n)["amount"] for seg in "AB")
    config.update(subtitle_tiers=dict(standard_max_chars=70, long_max_chars=130, long_multiplier=3),
                  non_knowledge=7, MOTION=120)
    monkeypatch.setenv("BLIH_PHASE1_PRICES_JSON", json.dumps(config))
    monkeypatch.setenv("BLIH_MOTION_AGENT_ID", "example")
    db.execute("INSERT INTO motion_agents VALUES('example',1,?)", (time.time()-1,))
    prices = account_pricing(db)
    assert (prices["standard_max_chars"], prices["long_max_chars"]) == (70, 130)
    assert prices["non_knowledge_amount"] == 7
    assert prices["rows"][3]["amounts"] == [45, 135, 180]
    assert prices["rows"][4]["amounts"] is None
    db.execute("UPDATE motion_agents SET expires_at=?", (time.time()+100,))
    assert account_pricing(db)["rows"][4]["amounts"] == [120, 120, 120]


def test_partial_and_invalid_pricing(db, monkeypatch):
    for raw in ("", "[]", '{"pricing_version":"v","A":5,"subtitle_tiers":{"long_multiplier":1}}'):
        monkeypatch.setenv("BLIH_PHASE1_PRICES_JSON", raw)
        assert not account_pricing(db)["configured"]
    monkeypatch.setenv("BLIH_PHASE1_PRICES_JSON", '{"pricing_version":"v","A":7}')
    assert [row["amounts"] for row in account_pricing(db)["rows"]] == [None, [7,14,28], None, None, None]


def test_revised_prices_keep_nonknowledge_free_and_boundaries(db, monkeypatch):
    monkeypatch.setenv("BLIH_PHASE1_PRICES_JSON", json.dumps(
        dict(pricing_version="revised", P=5, A=10, B=20, non_knowledge=0)))
    table = account_pricing(db)
    assert {row["key"]: row["amounts"] for row in table["rows"]} == dict(
        paragraph=[5, 10, 20], formal=[10, 20, 40], analysis=[20, 40, 80],
        combined=[30, 60, 120], motion=None)
    for n, total in ((15000, 30), (15001, 60), (40000, 60), (40001, 120)):
        assert sum(price_quote(k, subtitle_chars=n)["amount"] for k in "AB") == total
        assert price_quote("A", subtitle_chars=n, non_knowledge=True)["amount"] == 0
