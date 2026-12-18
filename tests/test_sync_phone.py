"""旧备份可读，手机号限流表随库恢复，单次短信不触发内容重传。"""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/sync"))
import datalib


def test_phone_restore_contract():
    assert datalib.contract_selfcheck() == []
    assert "phone_auth_attempts" in datalib.SENSITIVE_TABLES
    assert datalib.TABLE_TO_CATEGORY["phone_auth_attempts"] == "ephemeral"
    with closing(sqlite3.connect(":memory:")) as db:
        for table in datalib.TABLE_TO_CATEGORY:
            if table != "phone_auth_attempts":
                db.execute(f'CREATE TABLE "{table}" (id INTEGER)')
        assert datalib.assert_contract_covered(db)["absent"] == ["phone_auth_attempts"]
        db.execute("ALTER TABLE users ADD COLUMN phone_masked TEXT")
        with pytest.raises(datalib.ContractDrift):
            datalib.assert_contract_covered(db)
        db.execute("ALTER TABLE users ADD COLUMN phone_identity_hash TEXT")
        with pytest.raises(datalib.ContractDrift):
            datalib.assert_contract_covered(db)
        db.execute("CREATE TABLE phone_auth_attempts (action TEXT)")
        assert datalib.assert_contract_covered(db)["absent"] == []
        db.execute("CREATE TABLE unregistered (id INTEGER)")
        with pytest.raises(datalib.ContractDrift):
            datalib.assert_contract_covered(db, allow_partial=True)
