import sqlite3
import hashlib
from contextlib import closing

from scripts.reading_pilot.board_audit import run


class Fake:
    tokens = 0
    fail = False

    def __call__(self, text, questions):
        if self.fail:
            raise RuntimeError("transient")
        self.tokens += 20
        return {k: ({"score": 2} if k == "quality" else {"noul": .95}) for k in questions}


def snapshot(root, n, text="公开字幕", board="- 需核对", mismatch=False):
    folder = root / f"gen-{n}"
    folder.mkdir()
    file = folder / 'app.db'
    with closing(sqlite3.connect(file)) as conn:
        conn.executescript("""
        CREATE TABLE library_current(id,title,public_visible,creator_allowed,has_transcript,non_knowledge,has_formal_summary,content_fingerprint);
        CREATE TABLE transcripts(id,video_id,content_text,content_hash);
        CREATE TABLE summaries(id,video_id,content_markdown,summary_type,is_official,publication_status,source_transcript_hash);
        INSERT INTO library_current VALUES(1,'标题',1,1,1,0,1,'h'),(2,'私密',0,1,1,0,1,'h'),(3,'未发布',1,1,1,0,1,'h'),(4,'屏蔽',1,0,1,0,1,'h');
        INSERT INTO transcripts SELECT id,id,'不可发','h' FROM library_current;
        INSERT INTO summaries SELECT id,id,'不可发','formal',1,'published','h' FROM library_current;
        UPDATE summaries SET publication_status='draft' WHERE id=3;
        """)
        conn.execute('UPDATE transcripts SET content_text=? WHERE id=1', (text,))
        conn.execute('UPDATE summaries SET content_markdown=?,source_transcript_hash=? WHERE id=1',
                     (board,'mismatch' if mismatch else 'h'))
        conn.commit()
    (root / 'current').unlink(missing_ok=True)
    (root / 'current').symlink_to(folder)
    return file


def test_readonly_public_cache_and_revised_board(tmp_path):
    f = snapshot(tmp_path,1)
    before = hashlib.sha256(f.read_bytes()).digest()
    client = Fake()
    args = tmp_path, tmp_path, client, "2026-12"
    assert run(*args) == (1,1,1,0,2)
    assert hashlib.sha256(f.read_bytes()).digest() == before
    assert run(*args) is None
    assert '第1条 需核对' in (tmp_path / '待核对.txt').read_text()
    snapshot(tmp_path,2)
    assert run(*args) == (1,1,1,0,0)
    snapshot(tmp_path,3,board="- 更新")
    assert run(*args) == (1,1,1,0,2)
    snapshot(tmp_path,4,mismatch=True)
    assert run(*args) == (1,0,0,1,0)
    snapshot(tmp_path,5,text="变更")
    assert run(*args) == (1,1,1,0,2)
    assert '公开字幕'.encode() not in (tmp_path/'scores.sqlite').read_bytes()


def test_budget_and_partial_localization(tmp_path):
    snapshot(tmp_path,1)
    client = Fake()
    args = tmp_path, tmp_path, client
    assert run(*args,'12',limit=10) == (1,0,0,1,0)
    assert run(*args,'12',batch=1) == (1,1,0,1,1)
    assert run(*args,'12',limit=20) == (1,1,0,1,0)
    assert run(*args,'01') == (1,1,1,0,1)
    assert client.tokens == 40


def test_ambiguous_failure_not_replayed(tmp_path):
    snapshot(tmp_path,1)
    client = Fake()
    client.fail = True
    args = tmp_path, tmp_path, client, '12'
    assert run(*args) == (1,0,0,1,1)
    with closing(sqlite3.connect(tmp_path/'scores.sqlite')) as db:
        assert db.execute('select units>1024 AND result is null from audit').fetchone()[0]
    assert run(*args) == (1,0,0,1,0)
    assert client.tokens == 0
