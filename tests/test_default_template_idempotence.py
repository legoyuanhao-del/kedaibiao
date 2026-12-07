"""Run actual initializers against an isolated DB, never developer data."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_financial_template_idempotence(tmp_path):
    env = {**os.environ, "BLIH_DATA_DIR": str(tmp_path / "data"),
           "PYTHONPATH": str(ROOT / "server"), "BLIH_PUBLIC_ACCOUNTS_ENABLED": "false"}
    result = subprocess.run([sys.executable, "-B", __file__, "run"], env=env,
                            cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


def run():
    from app.core.database import init_db, get_db
    from app.services.library import ensure_default_prompt_templates
    from app.services.prompts import DEFAULT_ANALYSIS_PROMPTS
    init_db()
    # Missing defaults are still created normally.
    ensure_default_prompt_templates()
    with get_db() as db:
        row = db.execute("SELECT * FROM prompt_templates WHERE id=?", ("金融投资:v1",)).fetchone()
        assert row["prompt_text"] == DEFAULT_ANALYSIS_PROMPTS["金融投资"]
        assert row["name"] == "金融投资默认模板" and row["is_default"] == 1
        db.execute("UPDATE prompt_templates SET updated_at='2000-01-01 00:00:00' WHERE id=?", (row["id"],))
        before = db.execute("SELECT * FROM prompt_templates ORDER BY id").fetchall()
    ensure_default_prompt_templates()
    ensure_default_prompt_templates()
    with get_db() as db:
        assert db.execute("SELECT * FROM prompt_templates ORDER BY id").fetchall() == before
    # Each genuine field difference must update, independently.
    for column, value in (("prompt_text", "old prompt"), ("name", "old name")):
        with get_db() as db:
            db.execute(f"UPDATE prompt_templates SET {column}=?, updated_at='2000-01-01 00:00:00' WHERE id=?", (value, "金融投资:v1"))
        ensure_default_prompt_templates()
        with get_db() as db:
            row = db.execute("SELECT * FROM prompt_templates WHERE id=?", ("金融投资:v1",)).fetchone()
            assert row["prompt_text"] == DEFAULT_ANALYSIS_PROMPTS["金融投资"]
            assert row["name"] == "金融投资默认模板"
            assert row["updated_at"] != "2000-01-01 00:00:00"


if __name__ == "__main__":
    run()
