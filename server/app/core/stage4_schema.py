"""Additive phase-four tables only; never migrate existing business tables."""
SCHEMA = '''
CREATE TABLE IF NOT EXISTS runtime_ops_settings (
 id INTEGER PRIMARY KEY CHECK(id=1), settings_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runtime_daily_admissions (
 kind TEXT NOT NULL CHECK(kind IN ('register','analysis','motion')),
 admission_key TEXT NOT NULL, day TEXT NOT NULL,
 PRIMARY KEY(kind,admission_key)
);
CREATE INDEX IF NOT EXISTS runtime_daily_day ON runtime_daily_admissions(kind,day);
CREATE TABLE IF NOT EXISTS runtime_ops_audit (
 id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id INTEGER NOT NULL,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, before_json TEXT NOT NULL, after_json TEXT NOT NULL
);
'''
SCHEMA += '''
CREATE TABLE IF NOT EXISTS redemption_batches (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
 credits_amount INTEGER NOT NULL CHECK(credits_amount>0), quantity INTEGER NOT NULL CHECK(quantity BETWEEN 1 AND 500),
 expires_at REAL, created_by INTEGER NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS redemption_codes (
 id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES redemption_batches(id),
 code_hash TEXT NOT NULL UNIQUE, code_mask TEXT NOT NULL,
 credits_amount INTEGER NOT NULL CHECK(credits_amount>0),
 status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','redeemed','voided')),
 redeemed_by INTEGER, redeemed_at TEXT, voided_at TEXT
);
CREATE INDEX IF NOT EXISTS redemption_batch_codes ON redemption_codes(batch_id,status);
CREATE TABLE IF NOT EXISTS redemption_failures (
 dimension TEXT NOT NULL CHECK(dimension IN ('user','ip')), subject_hash TEXT NOT NULL,
 window_start REAL NOT NULL, failures INTEGER NOT NULL, locked_until REAL NOT NULL DEFAULT 0,
 PRIMARY KEY(dimension,subject_hash)
);
'''
SCHEMA += '''
CREATE TABLE IF NOT EXISTS creator_blocks (
 mid TEXT PRIMARY KEY, creator_name_snapshot TEXT NOT NULL DEFAULT '',
 status TEXT NOT NULL CHECK(status IN ('pending_hidden','blocked','withdrawn')),
 reason TEXT NOT NULL DEFAULT '', evidence_note TEXT NOT NULL DEFAULT '',
 updated_by INTEGER NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, withdrawn_at TEXT
);
CREATE TABLE IF NOT EXISTS creator_block_audit (
 id INTEGER PRIMARY KEY AUTOINCREMENT, mid TEXT NOT NULL, actor_id INTEGER NOT NULL,
 before_json TEXT, after_json TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
'''
