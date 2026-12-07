from __future__ import annotations

import hashlib
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from app.core.config import DATA_DIR
from app.core.job_lease import assert_active_job_lease


DB_PATH = DATA_DIR / "app.db"

# SQLite 忙等时长（秒）。默认 30s，可用环境变量 SQLITE_BUSY_TIMEOUT_S 覆盖。
# 由来：E21 多任务链并发前，get_db 用的是 Python 默认 5s，多 worker 并发写必撞。
SQLITE_BUSY_TIMEOUT_S = float(os.getenv("SQLITE_BUSY_TIMEOUT_S", "30"))


SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS creators (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  mid TEXT UNIQUE,
  name TEXT NOT NULL,
  avatar_url TEXT,
  profile_url TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- M26.1: 视频单位从「BV 级」改「分P 级」。同一个 BV 的每个分P 各存一行，
-- 唯一约束改成 (bvid, page_number)。合并产生的「主题单元」也是一行
-- (source_type='merged'、用合成 bvid、parent_bvid 指向源 BV)。
CREATE TABLE IF NOT EXISTS videos (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  bvid TEXT NOT NULL,
  page_number INTEGER NOT NULL DEFAULT 1,
  part_title TEXT,
  source_type TEXT NOT NULL DEFAULT 'part',
  parent_bvid TEXT,
  aid INTEGER,
  cid INTEGER,
  title TEXT NOT NULL,
  url TEXT NOT NULL,
  creator_id INTEGER,
  cover_url TEXT,
  description TEXT,
  category TEXT,
  tags TEXT,
  published_at TEXT,
  duration INTEGER,
  has_subtitle INTEGER DEFAULT 0,
  imported_by INTEGER,
  saved_at TEXT DEFAULT CURRENT_TIMESTAMP,
  -- H7: 字幕-标题一致性检核状态（只增列，不删改既有列）
  transcript_check_status TEXT DEFAULT 'unchecked',
  transcript_check_reason TEXT,
  transcript_checked_at TEXT,
  transcript_check_content_hash TEXT,
  transcript_check_stage TEXT,
  transcript_check_model_provider TEXT,
  transcript_check_model_name TEXT,
  -- Analysis Harness Step1: 标准总结/分类/类型化分析链检核状态
  analysis_check_status TEXT DEFAULT 'unchecked',
  analysis_check_reason TEXT,
  analysis_checked_at TEXT,
  analysis_check_stage TEXT,
  analysis_check_model_provider TEXT,
  analysis_check_model_name TEXT,
  analysis_check_fingerprint TEXT,
  analysis_check_remediation TEXT,
  UNIQUE(bvid, page_number),
  FOREIGN KEY (creator_id) REFERENCES creators(id),
  FOREIGN KEY (imported_by) REFERENCES users(id)
);

-- M26.1: 主题单元 ← 由哪些分P 的哪段合成 + 时间轴累加偏移（供「对应关系说明」和重切）。
CREATE TABLE IF NOT EXISTS video_merge_map (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  merged_video_id INTEGER NOT NULL,
  source_video_id INTEGER NOT NULL,
  order_index INTEGER NOT NULL DEFAULT 0,
  src_from_sec REAL NOT NULL DEFAULT 0,
  src_to_sec REAL,
  time_offset_sec REAL NOT NULL DEFAULT 0,
  source_page_number INTEGER,
  source_part_title TEXT,
  FOREIGN KEY (merged_video_id) REFERENCES videos(id),
  FOREIGN KEY (source_video_id) REFERENCES videos(id)
);

-- M26.1: 一个多分P 的 BV 的「合并决定」状态（强制闸门）：pending/merged/declined。
CREATE TABLE IF NOT EXISTS bv_merge_state (
  bvid TEXT PRIMARY KEY,
  decision TEXT NOT NULL DEFAULT 'pending',
  decided_by INTEGER,
  decided_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- 18A/K8-A：分P 级归宿（粒度细于 bv_merge_state 的整组决定）。
-- 合并提交必须给每个源分P 明确归宿：merged=纳入某主题单元 /
-- standalone=独立转正（成为正常资产）/ discarded=显式废弃（永不转正）。
-- 一个 BV 没有任何归宿行时，退回 bv_merge_state 的旧语义（declined=整组独立）。
CREATE TABLE IF NOT EXISTS video_part_dispositions (
  bvid TEXT NOT NULL,
  page_number INTEGER NOT NULL,
  disposition TEXT NOT NULL,
  decided_by INTEGER,
  decided_at TEXT DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (bvid, page_number)
);

CREATE TABLE IF NOT EXISTS transcripts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  video_id INTEGER NOT NULL,
  source TEXT,
  language TEXT,
  content_text TEXT NOT NULL,
  segments_json TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (video_id) REFERENCES videos(id)
);

CREATE TABLE IF NOT EXISTS summaries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  video_id INTEGER NOT NULL,
  summary_type TEXT NOT NULL,
  model_provider TEXT,
  model_name TEXT,
  prompt_version TEXT,
  content_markdown TEXT NOT NULL,
  content_json TEXT,
  created_by INTEGER,
  origin TEXT DEFAULT 'user',
  bili_uid TEXT,
  bili_name TEXT,
  is_official INTEGER NOT NULL DEFAULT 0,
  experiment_prompt TEXT,
  source_transcript_hash TEXT,
  source_job_id TEXT,
  -- C1：官方链先落候选，整链验收后才统一转正。历史记录均迁为 published。
  publication_status TEXT NOT NULL DEFAULT 'published', -- candidate/published/withdrawn
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (video_id) REFERENCES videos(id)
);

CREATE TABLE IF NOT EXISTS analyses (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  video_id INTEGER NOT NULL,
  video_type TEXT NOT NULL,
  prompt_template_id TEXT,
  model_provider TEXT,
  model_name TEXT,
  content_markdown TEXT NOT NULL,
  content_json TEXT,
  created_by INTEGER,
  origin TEXT DEFAULT 'user',
  bili_uid TEXT,
  bili_name TEXT,
  is_official INTEGER NOT NULL DEFAULT 0,
  experiment_prompt TEXT,
  source_transcript_hash TEXT,
  source_job_id TEXT,
  publication_status TEXT NOT NULL DEFAULT 'published', -- candidate/published/withdrawn
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  -- 18B/E5-3 官方正式版本链：区分「当前系统正式版 / 系统历史版本 / 用户自制-其它非官方」
  -- current=当前系统正式版（每视频官方线恰好一个）superseded=系统历史版本 user=用户自制/其它
  version_status TEXT DEFAULT 'user',
  FOREIGN KEY (video_id) REFERENCES videos(id)
);

CREATE TABLE IF NOT EXISTS prompt_templates (
  id TEXT PRIMARY KEY,
  video_type TEXT NOT NULL,
  name TEXT NOT NULL,
  version TEXT NOT NULL,
  prompt_text TEXT NOT NULL,
  enabled INTEGER DEFAULT 1,
  is_default INTEGER NOT NULL DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  status TEXT NOT NULL,
  target_bvid TEXT,
  -- J12：只有会写官方产出的任务才彼此互斥；NULL 表示自制/实验任务，不参与互斥。
  exclusion_group TEXT,
  user_id INTEGER,
  stage TEXT NOT NULL DEFAULT 'queued',
  stage_label TEXT NOT NULL DEFAULT '任务已创建',
  progress INTEGER NOT NULL DEFAULT 0,
  video_id INTEGER,
  result_json TEXT,
  error TEXT,
  logs_json TEXT,
  -- L2：匿名任务的持有凭证只保存不可逆摘要，明文仅在创建响应中返回一次。
  access_token_hash TEXT,
  -- E10-B 持久队列。新库与旧库迁移必须具有同一套 jobs 列，不能要求
  -- 某个特定 Web/worker 启动入口额外补列后才允许入队。
  payload_json TEXT,
  worker_id TEXT,
  lease_until TEXT,
  attempts INTEGER NOT NULL DEFAULT 0,
  -- L7：创建任务时冻结的账本幂等键和价格计划。
  billing_key TEXT,
  billing_segment TEXT,
  billing_duration_seconds INTEGER,
  billing_plan_json TEXT,
  started_at TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- 存量补救后台任务状态：保存扫描队列、当前进度、每视频结果，支持中断后续跑。
CREATE TABLE IF NOT EXISTS backfill_state (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  status TEXT NOT NULL DEFAULT 'idle',
  queue_json TEXT NOT NULL DEFAULT '[]',
  current_index INTEGER NOT NULL DEFAULT 0,
  batch_size INTEGER NOT NULL DEFAULT 5,
  results_json TEXT NOT NULL DEFAULT '[]',
  job_id TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS artifacts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  video_id INTEGER NOT NULL,
  artifact_type TEXT NOT NULL,
  path TEXT NOT NULL,
  format TEXT NOT NULL,
  title TEXT,
  model_provider TEXT,
  model_name TEXT,
  prompt_template_id TEXT,
  created_by INTEGER,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(video_id, artifact_type, format),
  FOREIGN KEY (video_id) REFERENCES videos(id)
);

CREATE TABLE IF NOT EXISTS creator_type_preferences (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  creator_id INTEGER NOT NULL UNIQUE,
  video_type TEXT NOT NULL,
  source TEXT,
  confidence REAL,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (creator_id) REFERENCES creators(id)
);

-- 知识点卡片：把视频里的知识拆成可重组的最小单元
CREATE TABLE IF NOT EXISTS knowledge_points (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  video_id INTEGER NOT NULL,
  claim TEXT NOT NULL,
  point_type TEXT,
  card_kind TEXT DEFAULT '观点判断',
  issue TEXT,
  subject TEXT,
  stance TEXT DEFAULT '不适用',
  stance_label TEXT,
  framework TEXT,
  status TEXT DEFAULT 'active',
  source_analysis_id INTEGER,
  extractor_version TEXT,
  quality_score REAL,
  confidence REAL,
  source_quote TEXT,
  timestamp_start INTEGER,
  order_index INTEGER DEFAULT 0,
  origin TEXT DEFAULT 'auto',
  source TEXT DEFAULT 'system_composite',
  canonical_issue_id INTEGER,
  holder_type TEXT,
  holder_name TEXT,
  created_by INTEGER,
  source_job_id TEXT,
  publication_status TEXT NOT NULL DEFAULT 'published', -- candidate/published/withdrawn
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (video_id) REFERENCES videos(id),
  FOREIGN KEY (created_by) REFERENCES users(id),
  FOREIGN KEY (canonical_issue_id) REFERENCES issues(id)
);

-- B/C: 议题归一化库
CREATE TABLE IF NOT EXISTS issues (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  canonical_text TEXT NOT NULL UNIQUE,
  subject TEXT,
  domain TEXT,
  embedding BLOB,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS knowledge_point_embeddings (
  knowledge_point_id INTEGER PRIMARY KEY,
  provider TEXT,
  model TEXT,
  content_hash TEXT,
  dimension INTEGER,
  vector_json TEXT NOT NULL,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (knowledge_point_id) REFERENCES knowledge_points(id)
);

-- admin 待复核箱：自动流程只给建议，不直接改口径
CREATE TABLE IF NOT EXISTS admin_review_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  target_type TEXT NOT NULL,
  target_id INTEGER NOT NULL,
  creator_id INTEGER,
  video_id INTEGER,
  current_video_type TEXT,
  suggested_video_type TEXT,
  confidence REAL,
  title TEXT,
  reason TEXT,
  payload_json TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(kind, target_type, target_id)
);

-- 概念：知识点的归一化主题标签
CREATE TABLE IF NOT EXISTS concepts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT UNIQUE NOT NULL,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- 知识点与概念的多对多关系
CREATE TABLE IF NOT EXISTS knowledge_point_concepts (
  knowledge_point_id INTEGER NOT NULL,
  concept_id INTEGER NOT NULL,
  UNIQUE(knowledge_point_id, concept_id),
  FOREIGN KEY (knowledge_point_id) REFERENCES knowledge_points(id),
  FOREIGN KEY (concept_id) REFERENCES concepts(id)
);

-- 概念别名映射：把近义词/大小写/全半角变体归一化后落到同一个规范概念
CREATE TABLE IF NOT EXISTS concept_aliases (
  alias TEXT NOT NULL UNIQUE,         -- 归一化后的别名 key（去空格/全半角/英文小写）
  canonical_id INTEGER NOT NULL,      -- 指向 concepts.id 的规范概念
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (canonical_id) REFERENCES concepts(id)
);

CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  phone TEXT UNIQUE,
  -- 手机号只保留为存量迁移资料，不是已验证登录身份；正式身份由 auth_user_id/email 管理。
  email TEXT UNIQUE,
  auth_user_id TEXT UNIQUE,
  email_verified INTEGER NOT NULL DEFAULT 0,
  password_hash TEXT,
  credits INTEGER NOT NULL DEFAULT 0,
  role TEXT NOT NULL DEFAULT 'user',
  banned INTEGER NOT NULL DEFAULT 0,
  bili_uid TEXT,
  bili_name TEXT,
  display_pref TEXT NOT NULL DEFAULT 'register',
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS credit_transactions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  action_type TEXT NOT NULL,
  cost INTEGER NOT NULL DEFAULT 0,
  balance_after INTEGER NOT NULL DEFAULT 0,
  ref_id TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (user_id) REFERENCES users(id)
);

-- L7：正式账本。余额是 users.credits 的缓存，任何变化都必须同时写入不可变分录。
-- 预占单独落表，任务重试/恢复只复用 billing_key，绝不能重复扣款。
CREATE TABLE IF NOT EXISTS ledger_entries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  entry_type TEXT NOT NULL CHECK(entry_type IN ('opening', 'reserve', 'settle', 'release', 'admin_adjust', 'refund_reversal')),
  amount INTEGER NOT NULL,
  balance_after INTEGER NOT NULL,
  billing_key TEXT,
  job_id TEXT,
  segment TEXT CHECK(segment IN ('A', 'B', 'MOTION', 'non_knowledge', 'manual', 'opening')),
  price_snapshot_json TEXT,
  note TEXT NOT NULL DEFAULT '',
  actor_user_id INTEGER,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (user_id) REFERENCES users(id),
  FOREIGN KEY (actor_user_id) REFERENCES users(id),
  UNIQUE(billing_key, entry_type)
);
CREATE TABLE IF NOT EXISTS ledger_holds (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  billing_key TEXT NOT NULL UNIQUE,
  job_id TEXT,
  segment TEXT NOT NULL CHECK(segment IN ('A', 'B', 'MOTION')),
  amount INTEGER NOT NULL CHECK(amount > 0),
  price_snapshot_json TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('reserved', 'settled', 'released')),
  settled_amount INTEGER NOT NULL DEFAULT 0,
  released_amount INTEGER NOT NULL DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
  settled_at TEXT,
  released_at TEXT,
  FOREIGN KEY (user_id) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_ledger_entries_user_created ON ledger_entries(user_id, created_at, id);
CREATE INDEX IF NOT EXISTS idx_ledger_holds_job ON ledger_holds(job_id, status);

-- L8：角色、封禁和受信来源仍归业务库；Core 不保存业务权限。
CREATE TABLE IF NOT EXISTS login_attempts (
  email TEXT PRIMARY KEY,
  failures INTEGER NOT NULL DEFAULT 0,
  locked_until TEXT,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS admin_trusted_sources (
  source TEXT PRIMARY KEY,
  owner_user_id INTEGER NOT NULL,
  source_kind TEXT NOT NULL CHECK(source_kind IN ('stable-private-ip', 'fixed-public-ip')),
  active INTEGER NOT NULL DEFAULT 1,
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  revoked_at TEXT,
  FOREIGN KEY (owner_user_id) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS account_audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  action TEXT NOT NULL,
  actor_user_id INTEGER,
  subject_user_id INTEGER,
  detail_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (actor_user_id) REFERENCES users(id),
  FOREIGN KEY (subject_user_id) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS extension_authorizations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  token_hash TEXT NOT NULL UNIQUE,
  label TEXT NOT NULL,
  scopes_json TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  revoked_at TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (user_id) REFERENCES users(id)
);

-- 登录会话
CREATE TABLE IF NOT EXISTS sessions (
  token TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (user_id) REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS admin_sessions (
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL,
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  revoked_at REAL,
  FOREIGN KEY (user_id) REFERENCES users(id)
);

-- 观点碰撞结果（UGC）：用户挑若干观点做比较/PK 后沉淀下来
CREATE TABLE IF NOT EXISTS comparisons (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  type TEXT NOT NULL,                 -- compare / pk
  title TEXT,
  topic TEXT,
  source_point_ids TEXT NOT NULL,     -- JSON: 参与的观点 id 列表
  context_snapshot TEXT,              -- JSON: 碰撞时为每个观点抓取的上下文快照
  content_markdown TEXT,
  model_provider TEXT,
  model_name TEXT,
  user_id INTEGER,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (user_id) REFERENCES users(id)
);
-- P3: prompt 市场（用户自建 prompt 模板）
CREATE TABLE IF NOT EXISTS prompts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  video_type TEXT NOT NULL,
  name TEXT NOT NULL,
  content TEXT NOT NULL,
  is_official INTEGER DEFAULT 0,
  is_banned INTEGER DEFAULT 0,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (user_id) REFERENCES users(id)
);

-- P3: (视频 × prompt) 的分析结果
CREATE TABLE IF NOT EXISTS prompt_results (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  video_id INTEGER NOT NULL,
  prompt_id INTEGER NOT NULL,
  runner_id INTEGER,
  content_markdown TEXT NOT NULL,
  content_json TEXT,
  model_provider TEXT,
  model_name TEXT,
  is_suggestion INTEGER DEFAULT 0,
  suggestion_status TEXT DEFAULT "pending",
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (video_id) REFERENCES videos(id),
  FOREIGN KEY (prompt_id) REFERENCES prompts(id),
  FOREIGN KEY (runner_id) REFERENCES users(id)
);

-- P3: 点赞
CREATE TABLE IF NOT EXISTS result_likes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  result_id INTEGER NOT NULL,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(user_id, result_id),
  FOREIGN KEY (user_id) REFERENCES users(id),
  FOREIGN KEY (result_id) REFERENCES prompt_results(id)
);

-- 9A: 用户私有骨架（写作心法），仅创建者可见可用，不进 prompt_modules 官方体系
CREATE TABLE IF NOT EXISTS user_skeletons (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  name TEXT NOT NULL,
  analysis_type_id TEXT,
  mindset TEXT NOT NULL,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (user_id) REFERENCES users(id)
);

-- M11: UP主标签缓存（B站分区，月度刷新）
CREATE TABLE IF NOT EXISTS creator_tags (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  creator_id INTEGER NOT NULL UNIQUE,
  tags TEXT NOT NULL,
  updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (creator_id) REFERENCES creators(id)
);

-- 开发期「对比台连接工具」三表（Skill→prompt 测试/录入台，见 prd-compare-bench-tool.md）
CREATE TABLE IF NOT EXISTS compare_drafts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  sub_category TEXT NOT NULL,
  content TEXT NOT NULL,
  sample_basis TEXT,
  note TEXT,
  created_by INTEGER,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS compare_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  draft_id INTEGER,
  video_id INTEGER,
  left_label TEXT,
  left_markdown TEXT,
  left_model TEXT,
  right_label TEXT,
  right_markdown TEXT,
  right_model TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS compare_annotations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id INTEGER NOT NULL,
  side TEXT,
  snippet TEXT,
  comment TEXT NOT NULL,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

"""


def dict_factory(cursor: sqlite3.Cursor, row: sqlite3.Row) -> dict:
    return {col[0]: row[idx] for idx, col in enumerate(cursor.description)}


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH, timeout=SQLITE_BUSY_TIMEOUT_S) as conn:
        # 连接级启用外键执行（SQLite 默认 foreign_keys=0，每连接都要设）
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(f"PRAGMA busy_timeout = {int(SQLITE_BUSY_TIMEOUT_S * 1000)}")
        conn.executescript(SCHEMA)
        _migrate_jobs(conn)
        _migrate_job_publication_origin(conn)
        _migrate_creator_type_preferences(conn)
        _migrate_users(conn)
        from app.services.extension_authorizations import ensure_schema
        ensure_schema(conn)
        _migrate_account_and_ledger(conn)
        _migrate_account_identity(conn)
        _migrate_motion_ledger_segments(conn)
        _migrate_public_resource_owners(conn)
        _migrate_created_by(conn)
        _migrate_artifact_origin(conn)
        _migrate_bili_identity(conn)
        _migrate_official_versions(conn)
        _migrate_prompt_template_defaults(conn)
        _migrate_concept_aliases(conn)
        _migrate_knowledge_points_v2(conn)
        _migrate_admin_review_items(conn)
        _migrate_video_parts(conn)
        _migrate_subcategory(conn)
        _migrate_issue_normalization(conn)
        _migrate_opinion_system_2_0(conn)
        _migrate_transcript_check_status(conn)
        _migrate_analysis_harness(conn)
        _migrate_opinion_harness(conn)
        _migrate_opinion_holder_dimension(conn)
        _migrate_knowledge_v2(conn)
        _migrate_job_publication_state(conn)
        _migrate_job_typed_extraction_states(conn)
        _migrate_prompt_v2(conn)
        _migrate_analysis_provenance(conn)
        _migrate_content_review(conn)
        _migrate_fk_repair(conn)
        _migrate_user_skeletons(conn)
        _migrate_k8a_raw_material_classifications(conn)
        _migrate_analysis_version_chain(conn)
        _migrate_j21_card_analysis_links(conn)
        _migrate_type_gap_observations(conn)
        _ensure_default_admin(conn)
        _migrate_motion_tasks(conn)


def _migrate_motion_tasks(conn: sqlite3.Connection) -> None:
    """U13-T: only additive dedicated motion state. No changes to users/jobs/analyses."""
    ddl = """
    CREATE TABLE IF NOT EXISTS motion_agents (
      id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
      enabled INTEGER NOT NULL DEFAULT 1, expires_at REAL NOT NULL,
      created_by INTEGER NOT NULL, created_at REAL NOT NULL
    );
    CREATE TABLE IF NOT EXISTS motion_tasks (
      id TEXT PRIMARY KEY, video_id INTEGER NOT NULL, bvid TEXT NOT NULL, page_number INTEGER NOT NULL,
      agent_id TEXT NOT NULL REFERENCES motion_agents(id), mode TEXT NOT NULL,
      input_json TEXT NOT NULL, input_sha256 TEXT NOT NULL, binding_json TEXT NOT NULL,
      status TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 0, lease_id TEXT, lease_expires_at REAL,
      available_at REAL NOT NULL, create_key TEXT NOT NULL UNIQUE, request_hash TEXT NOT NULL,
      created_by INTEGER NOT NULL, artifact_id TEXT, error_code TEXT,
      created_at REAL NOT NULL, updated_at REAL NOT NULL
    );
    CREATE TABLE IF NOT EXISTS motion_attempts (
      id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES motion_tasks(id),
      attempt INTEGER NOT NULL, agent_id TEXT NOT NULL REFERENCES motion_agents(id),
      lease_id TEXT NOT NULL UNIQUE, claim_key TEXT NOT NULL, status TEXT NOT NULL,
      expires_at REAL NOT NULL, upload_key TEXT, package_sha256 TEXT, error_code TEXT,
      created_at REAL NOT NULL, updated_at REAL NOT NULL,
      UNIQUE(task_id,attempt), UNIQUE(agent_id,claim_key)
    );
    CREATE TABLE IF NOT EXISTS motion_artifacts (
      id TEXT PRIMARY KEY, task_id TEXT NOT NULL UNIQUE REFERENCES motion_tasks(id),
      package_sha256 TEXT NOT NULL, manifest_json TEXT NOT NULL, binding_json TEXT NOT NULL,
      storage_key TEXT NOT NULL UNIQUE, title TEXT NOT NULL, status TEXT NOT NULL,
      created_at REAL NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_motion_task_claim ON motion_tasks(agent_id,status,available_at);
    CREATE INDEX IF NOT EXISTS idx_motion_task_video ON motion_tasks(video_id,status);
    CREATE INDEX IF NOT EXISTS idx_motion_attempt_task ON motion_attempts(task_id,attempt);
    """
    conn.execute("SAVEPOINT motion_schema")
    try:
        for statement in ddl.split(";"):
            if statement.strip():
                conn.execute(statement)
        conn.execute("RELEASE motion_schema")
    except Exception:
        conn.execute("ROLLBACK TO motion_schema")
        conn.execute("RELEASE motion_schema")
        raise


def _migrate_analysis_version_chain(conn: sqlite3.Connection) -> None:
    """18B/E5-3：analyses.version_status —— 官方正式版本链的显式状态列。

    只增列、只加索引，不动既有数据语义；旧库（如生产副本）首次启动时自动补列。
    取值：current=当前系统正式版 superseded=系统历史版本 user=用户自制/其它非官方。
    is_official 仍保留为「当前正式槽位」标记（大量旧读路径依赖它）；version_status
    负责区分 is_official=0 里的「系统历史版」与「用户自制/其它」，两者缺一不可。
    """
    existing = {str(row[1]) for row in conn.execute("PRAGMA table_info(analyses)")}
    if "version_status" not in existing:
        conn.execute("ALTER TABLE analyses ADD COLUMN version_status TEXT DEFAULT 'user'")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_analyses_video_version_status ON analyses(video_id, version_status)"
    )


def _migrate_j21_card_analysis_links(conn: sqlite3.Connection) -> None:
    """J21：真实来源不动，候选审核与跨分析引用各自持久化。"""
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS knowledge_point_analysis_links (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      knowledge_point_id INTEGER NOT NULL,
      analysis_id INTEGER NOT NULL,
      link_kind TEXT NOT NULL DEFAULT 'official_card_reference',
      decision TEXT NOT NULL DEFAULT 'user_accepted_official',
      created_by INTEGER,
      candidate_evidence_json TEXT,
      created_at TEXT DEFAULT CURRENT_TIMESTAMP,
      UNIQUE(knowledge_point_id, analysis_id, link_kind),
      FOREIGN KEY (knowledge_point_id) REFERENCES knowledge_points(id),
      FOREIGN KEY (analysis_id) REFERENCES analyses(id),
      FOREIGN KEY (created_by) REFERENCES users(id)
    );
    CREATE TABLE IF NOT EXISTS knowledge_point_review_batches (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      video_id INTEGER NOT NULL,
      analysis_id INTEGER NOT NULL,
      request_key TEXT,
      -- J21 生产链审计：请求键是哈希，协议和实际抽卡模型必须可直接读取。
      card_protocol_version TEXT,
      extractor_provider TEXT,
      extractor_model TEXT,
      created_by INTEGER,
      status TEXT NOT NULL DEFAULT 'pending',
      created_at TEXT DEFAULT CURRENT_TIMESTAMP,
      updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
      FOREIGN KEY (video_id) REFERENCES videos(id),
      FOREIGN KEY (analysis_id) REFERENCES analyses(id),
      FOREIGN KEY (created_by) REFERENCES users(id)
    );
    CREATE INDEX IF NOT EXISTS idx_kp_links_analysis ON knowledge_point_analysis_links(analysis_id);
    CREATE INDEX IF NOT EXISTS idx_kp_reviews_analysis ON knowledge_point_review_batches(analysis_id, status);
    CREATE TABLE IF NOT EXISTS j21_review_items (
      id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id INTEGER NOT NULL, draft_json TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'pending', decision TEXT, selected_official_point_id INTEGER,
      materialized_point_id INTEGER, decided_by INTEGER, decided_at TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
      UNIQUE(batch_id, id), FOREIGN KEY(batch_id) REFERENCES knowledge_point_review_batches(id)
    );
    CREATE TABLE IF NOT EXISTS j21_review_item_candidates (
      id INTEGER PRIMARY KEY AUTOINCREMENT, item_id INTEGER NOT NULL, official_point_id INTEGER NOT NULL,
      evidence_json TEXT, UNIQUE(item_id, official_point_id), FOREIGN KEY(item_id) REFERENCES j21_review_items(id)
    );
    """)
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(knowledge_point_review_batches)")}
    additions = {
        "request_key": "ALTER TABLE knowledge_point_review_batches ADD COLUMN request_key TEXT",
        # 只增列：旧批次没有可追溯信息时保留 NULL，绝不重建或删除历史表。
        "card_protocol_version": "ALTER TABLE knowledge_point_review_batches ADD COLUMN card_protocol_version TEXT",
        "extractor_provider": "ALTER TABLE knowledge_point_review_batches ADD COLUMN extractor_provider TEXT",
        "extractor_model": "ALTER TABLE knowledge_point_review_batches ADD COLUMN extractor_model TEXT",
    }
    for column, statement in additions.items():
        if column not in cols:
            conn.execute(statement)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_j21_batch_request_key ON knowledge_point_review_batches(analysis_id, request_key)")


def _migrate_type_gap_observations(conn: sqlite3.Connection) -> None:
    """骨架「说不」：type_gap 观察记录表 + analysis_type_candidates 补充 admin_note 列。

    生产判定路径（routes_analysis._maybe_classify_v2）在 stage1 判定给出现有分析类型
    覆盖不到的缺口（type_gap 非 null）时，调用 classifier_v2.record_type_gap_observation
    落库；聚合/多视频确认端点从这里读。

    UNIQUE(video_id, structure)：同一视频重复判定报同一种结构缺口时幂等去重（更新覆盖），
    不会把观察越集越厚；不同结构缺口各自成行。handled 供管理员「标记已处理」。

    只新增表/只增列（CREATE/ALTER 幂等），不触碰任何既有旧表与旧数据。
    """
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS type_gap_observations (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          video_id INTEGER NOT NULL,
          structure TEXT NOT NULL,
          reason TEXT,
          analysis_type_id TEXT,
          classifier_policy_version INTEGER,
          handled INTEGER NOT NULL DEFAULT 0,
          handled_note TEXT,
          handled_by TEXT,
          handled_at TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(video_id, structure),
          FOREIGN KEY (video_id) REFERENCES videos(id)
        );
        CREATE INDEX IF NOT EXISTS idx_type_gap_obs_video ON type_gap_observations(video_id);
        """
    )
    cand_cols = {str(row[1]) for row in conn.execute("PRAGMA table_info(analysis_type_candidates)")}
    if "admin_note" not in cand_cols:
        conn.execute("ALTER TABLE analysis_type_candidates ADD COLUMN admin_note TEXT")


def _migrate_knowledge_points_v2(conn: sqlite3.Connection) -> None:
    """观点/知识卡片 2.0：结构化检索字段 + 轻量向量缓存 + FTS5 全文索引。"""
    existing = {str(row[1]) for row in conn.execute("PRAGMA table_info(knowledge_points)")}
    columns = {
        "card_kind": "ALTER TABLE knowledge_points ADD COLUMN card_kind TEXT DEFAULT '观点判断'",
        "issue": "ALTER TABLE knowledge_points ADD COLUMN issue TEXT",
        "subject": "ALTER TABLE knowledge_points ADD COLUMN subject TEXT",
        "stance": "ALTER TABLE knowledge_points ADD COLUMN stance TEXT DEFAULT '不适用'",
        "stance_label": "ALTER TABLE knowledge_points ADD COLUMN stance_label TEXT",
        "framework": "ALTER TABLE knowledge_points ADD COLUMN framework TEXT",
        "status": "ALTER TABLE knowledge_points ADD COLUMN status TEXT DEFAULT 'active'",
        "source_analysis_id": "ALTER TABLE knowledge_points ADD COLUMN source_analysis_id INTEGER",
        "extractor_version": "ALTER TABLE knowledge_points ADD COLUMN extractor_version TEXT",
        "quality_score": "ALTER TABLE knowledge_points ADD COLUMN quality_score REAL",
        "confidence": "ALTER TABLE knowledge_points ADD COLUMN confidence REAL",
        "parent_id": "ALTER TABLE knowledge_points ADD COLUMN parent_id INTEGER",
        "ring_role": "ALTER TABLE knowledge_points ADD COLUMN ring_role TEXT",
        "ring_nature": "ALTER TABLE knowledge_points ADD COLUMN ring_nature TEXT",
        "mechanism": "ALTER TABLE knowledge_points ADD COLUMN mechanism TEXT",
        "evidence": "ALTER TABLE knowledge_points ADD COLUMN evidence TEXT",
    }
    for column, ddl in columns.items():
        if column not in existing:
            conn.execute(ddl)

    conn.execute(
        """
        UPDATE knowledge_points
        SET card_kind = CASE
          WHEN point_type = '事实' THEN '事实证据'
          WHEN point_type = '方法' THEN '方法模型'
          WHEN point_type = '案例' THEN '案例材料'
          WHEN point_type = '定义' THEN '概念定义'
          ELSE COALESCE(card_kind, '观点判断')
        END
        WHERE card_kind IS NULL OR card_kind = ''
        """
    )
    conn.execute("UPDATE knowledge_points SET status='active' WHERE status IS NULL OR status=''")
    conn.execute("UPDATE knowledge_points SET stance='不适用' WHERE stance IS NULL OR stance=''")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS knowledge_point_embeddings (
          knowledge_point_id INTEGER PRIMARY KEY,
          provider TEXT,
          model TEXT,
          content_hash TEXT,
          dimension INTEGER,
          vector_json TEXT NOT NULL,
          updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY (knowledge_point_id) REFERENCES knowledge_points(id)
        )
        """
    )
    for sql in (
        "CREATE INDEX IF NOT EXISTS idx_kp_status ON knowledge_points(status)",
        "CREATE INDEX IF NOT EXISTS idx_kp_card_kind ON knowledge_points(card_kind)",
        "CREATE INDEX IF NOT EXISTS idx_kp_issue ON knowledge_points(issue)",
        "CREATE INDEX IF NOT EXISTS idx_kp_subject ON knowledge_points(subject)",
        "CREATE INDEX IF NOT EXISTS idx_kp_stance ON knowledge_points(stance)",
        "CREATE INDEX IF NOT EXISTS idx_kp_framework ON knowledge_points(framework)",
        "CREATE INDEX IF NOT EXISTS idx_kp_source_analysis ON knowledge_points(source_analysis_id)",
        "CREATE INDEX IF NOT EXISTS idx_kp_parent ON knowledge_points(parent_id)",
        "CREATE INDEX IF NOT EXISTS idx_kp_ring_nature ON knowledge_points(ring_nature)",
    ):
        conn.execute(sql)

    try:
        conn.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_points_fts USING fts5(
              point_id UNINDEXED,
              claim,
              issue,
              subject,
              framework,
              source_quote,
              concepts
            )
            """
        )
    except sqlite3.OperationalError:
        # 部分 SQLite 编译未启用 FTS5；主检索仍可用 LIKE/结构筛选，启动不应失败。
        pass


def _migrate_admin_review_items(conn: sqlite3.Connection) -> None:
    """通用 admin 待办箱：分类聚合建议、时政漏判提醒等都走这里。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS admin_review_items (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          kind TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'pending',
          target_type TEXT NOT NULL,
          target_id INTEGER NOT NULL,
          creator_id INTEGER,
          video_id INTEGER,
          current_video_type TEXT,
          suggested_video_type TEXT,
          confidence REAL,
          title TEXT,
          reason TEXT,
          payload_json TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(kind, target_type, target_id)
        )
        """
    )
    existing = {str(row[1]) for row in conn.execute("PRAGMA table_info(admin_review_items)")}
    columns = {
        "kind": "ALTER TABLE admin_review_items ADD COLUMN kind TEXT",
        "status": "ALTER TABLE admin_review_items ADD COLUMN status TEXT NOT NULL DEFAULT 'pending'",
        "target_type": "ALTER TABLE admin_review_items ADD COLUMN target_type TEXT",
        "target_id": "ALTER TABLE admin_review_items ADD COLUMN target_id INTEGER",
        "creator_id": "ALTER TABLE admin_review_items ADD COLUMN creator_id INTEGER",
        "video_id": "ALTER TABLE admin_review_items ADD COLUMN video_id INTEGER",
        "current_video_type": "ALTER TABLE admin_review_items ADD COLUMN current_video_type TEXT",
        "suggested_video_type": "ALTER TABLE admin_review_items ADD COLUMN suggested_video_type TEXT",
        "confidence": "ALTER TABLE admin_review_items ADD COLUMN confidence REAL",
        "title": "ALTER TABLE admin_review_items ADD COLUMN title TEXT",
        "reason": "ALTER TABLE admin_review_items ADD COLUMN reason TEXT",
        "payload_json": "ALTER TABLE admin_review_items ADD COLUMN payload_json TEXT",
        "created_at": "ALTER TABLE admin_review_items ADD COLUMN created_at TEXT DEFAULT CURRENT_TIMESTAMP",
        "updated_at": "ALTER TABLE admin_review_items ADD COLUMN updated_at TEXT DEFAULT CURRENT_TIMESTAMP",
    }
    for column, ddl in columns.items():
        if column not in existing:
            conn.execute(ddl)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_admin_review_kind_target ON admin_review_items(kind, target_type, target_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_admin_review_status_kind ON admin_review_items(status, kind)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_admin_review_creator ON admin_review_items(creator_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_admin_review_video ON admin_review_items(video_id)")


def _migrate_subcategory(conn: sqlite3.Connection) -> None:
    """C 小分类两字段系统（汇总线程落地，配合 codex/subcategory-system 的 routes/UI）：
    videos/analyses 加 sub_category（小分类，video_type 仍存大分类）、
    prompt_templates 加 parent_category（小分类模板属于哪个大分类）。"""
    adds = {
        "videos": {
            "sub_category": "ALTER TABLE videos ADD COLUMN sub_category TEXT",
            "sub_category_status": "ALTER TABLE videos ADD COLUMN sub_category_status TEXT",
            "sub_category_status_reason": "ALTER TABLE videos ADD COLUMN sub_category_status_reason TEXT",
            # T-4：单条视频大类 override（最高优先级，_video_type_expr 用），产品方 2026-06-30 选方案 b
            "video_type_override": "ALTER TABLE videos ADD COLUMN video_type_override TEXT",
        },
        "analyses": {
            "sub_category": "ALTER TABLE analyses ADD COLUMN sub_category TEXT",
            # 2026-08-12：分析 → 产出它的 prompt 组合（prompt_compositions.id）。
            # 此前两张表没有任何关联，导致「这篇分析是在哪套知识坐标、哪版镜头下写的」
            # 无从追溯——知识坐标升 v2 后想标出旧版分析，只能靠时间戳猜。
            # 老数据留 NULL（无法可靠回填，别去猜），新写入一律带上。
            "composition_id": "ALTER TABLE analyses ADD COLUMN composition_id INTEGER",
        },
        "prompt_templates": {
            "parent_category": "ALTER TABLE prompt_templates ADD COLUMN parent_category TEXT",
            # #2 Phase 2：自动生成的小分类默认 'pending'(待审)，人审转正后 'approved'。
            # 既有模板默认 'approved'，不影响。
            "review_status": "ALTER TABLE prompt_templates ADD COLUMN review_status TEXT DEFAULT 'approved'",
        },
    }
    for table, cols in adds.items():
        existing = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
        for col, ddl in cols.items():
            if col not in existing:
                conn.execute(ddl)
    # 大分类改名：政治经济学科知识 → 政治经济学（idempotent，旧数据回填）。
    for tbl, col in [("creator_type_preferences", "video_type"), ("analyses", "video_type"),
                     ("prompt_templates", "video_type"), ("prompt_templates", "parent_category")]:
        try:
            conn.execute(f"UPDATE {tbl} SET {col}='政治经济学' WHERE {col}='政治经济学科知识'")
        except Exception:
            pass


def _migrate_issue_normalization(conn: sqlite3.Connection) -> None:
    """B/C：议题归一化 + 观点来源字段。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS issues (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          canonical_text TEXT NOT NULL UNIQUE,
          subject TEXT,
          domain TEXT,
          embedding BLOB,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    existing = {str(row[1]) for row in conn.execute("PRAGMA table_info(knowledge_points)")}
    if "canonical_issue_id" not in existing:
        conn.execute("ALTER TABLE knowledge_points ADD COLUMN canonical_issue_id INTEGER")
    if "source" not in existing:
        conn.execute("ALTER TABLE knowledge_points ADD COLUMN source TEXT DEFAULT 'system_composite'")
    # 存量来源回填：auto_v2=集合卡，auto=轻观点，manual=用户
    # 注意：source 列有 DEFAULT 'system_composite'，老行默认值不是 NULL，
    # 所以要按 origin 强制回填，避免轻观点被误标为集合卡。
    conn.execute("UPDATE knowledge_points SET source = 'system_composite' WHERE origin = 'auto_v2'")
    conn.execute("UPDATE knowledge_points SET source = 'system_light' WHERE origin = 'auto'")
    conn.execute("UPDATE knowledge_points SET source = 'user' WHERE origin = 'manual'")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_kp_canonical_issue ON knowledge_points(canonical_issue_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_kp_source ON knowledge_points(source)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_issues_subject ON issues(subject)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_issues_domain ON issues(domain)")


def _migrate_opinion_system_2_0(conn: sqlite3.Connection) -> None:
    """观点体系 2.0：锁定状态机 + 主次分化字段。"""
    # videos：类型化抽取锁定状态
    existing_videos = {str(row[1]) for row in conn.execute("PRAGMA table_info(videos)")}
    if "typed_extraction_status" not in existing_videos:
        conn.execute("ALTER TABLE videos ADD COLUMN typed_extraction_status TEXT")
    if "typed_extraction_at" not in existing_videos:
        conn.execute("ALTER TABLE videos ADD COLUMN typed_extraction_at TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_videos_typed_status ON videos(typed_extraction_status)")

    # knowledge_points：主次字段 + 合并重定向
    existing_kp = {str(row[1]) for row in conn.execute("PRAGMA table_info(knowledge_points)")}
    if "importance" not in existing_kp:
        conn.execute("ALTER TABLE knowledge_points ADD COLUMN importance TEXT")
    if "superseded_by" not in existing_kp:
        conn.execute("ALTER TABLE knowledge_points ADD COLUMN superseded_by INTEGER")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_kp_importance ON knowledge_points(importance)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_kp_superseded_by ON knowledge_points(superseded_by)")
    # 存量回填：auto_v2 且 active → primary；auto 且 active → secondary；legacy/superseded 不动
    conn.execute(
        "UPDATE knowledge_points SET importance = 'primary' WHERE origin = 'auto_v2' AND COALESCE(status, 'active') = 'active' AND importance IS NULL"
    )
    conn.execute(
        "UPDATE knowledge_points SET importance = 'secondary' WHERE origin = 'auto' AND COALESCE(status, 'active') = 'active' AND importance IS NULL"
    )


def _migrate_transcript_check_status(conn: sqlite3.Connection) -> None:
    """H7: 字幕-标题一致性检核。只 ADD COLUMN，不删改既有列。"""
    existing = {str(row[1]) for row in conn.execute("PRAGMA table_info(videos)")}
    if "transcript_check_status" not in existing:
        conn.execute("ALTER TABLE videos ADD COLUMN transcript_check_status TEXT DEFAULT 'unchecked'")
    if "transcript_check_reason" not in existing:
        conn.execute("ALTER TABLE videos ADD COLUMN transcript_check_reason TEXT")
    if "transcript_checked_at" not in existing:
        conn.execute("ALTER TABLE videos ADD COLUMN transcript_checked_at TEXT")
    if "transcript_check_content_hash" not in existing:
        conn.execute("ALTER TABLE videos ADD COLUMN transcript_check_content_hash TEXT")
    if "transcript_check_stage" not in existing:
        conn.execute("ALTER TABLE videos ADD COLUMN transcript_check_stage TEXT")
    if "transcript_check_model_provider" not in existing:
        conn.execute("ALTER TABLE videos ADD COLUMN transcript_check_model_provider TEXT")
    if "transcript_check_model_name" not in existing:
        conn.execute("ALTER TABLE videos ADD COLUMN transcript_check_model_name TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_videos_transcript_check ON videos(transcript_check_status)")


def _migrate_analysis_harness(conn: sqlite3.Connection) -> None:
    """分析分类 Harness Step1：分析链检核状态 + 产物血缘字段。"""
    video_columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(videos)")}
    video_migrations = {
        "analysis_check_status": "ALTER TABLE videos ADD COLUMN analysis_check_status TEXT DEFAULT 'unchecked'",
        "analysis_check_reason": "ALTER TABLE videos ADD COLUMN analysis_check_reason TEXT",
        "analysis_checked_at": "ALTER TABLE videos ADD COLUMN analysis_checked_at TEXT",
        "analysis_check_stage": "ALTER TABLE videos ADD COLUMN analysis_check_stage TEXT",
        "analysis_check_model_provider": "ALTER TABLE videos ADD COLUMN analysis_check_model_provider TEXT",
        "analysis_check_model_name": "ALTER TABLE videos ADD COLUMN analysis_check_model_name TEXT",
        "analysis_check_fingerprint": "ALTER TABLE videos ADD COLUMN analysis_check_fingerprint TEXT",
        "analysis_check_remediation": "ALTER TABLE videos ADD COLUMN analysis_check_remediation TEXT",
    }
    for column, sql in video_migrations.items():
        if column not in video_columns:
            conn.execute(sql)

    summary_columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(summaries)")}
    if "source_transcript_hash" not in summary_columns:
        conn.execute("ALTER TABLE summaries ADD COLUMN source_transcript_hash TEXT")

    analysis_columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(analyses)")}
    if "source_transcript_hash" not in analysis_columns:
        conn.execute("ALTER TABLE analyses ADD COLUMN source_transcript_hash TEXT")

    conn.execute("CREATE INDEX IF NOT EXISTS idx_videos_analysis_check ON videos(analysis_check_status)")


def _migrate_opinion_harness(conn: sqlite3.Connection) -> None:
    """观点链路 Harness Step2：删除快照台账 + 抽取质检记录。"""
    kp_columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(knowledge_points)")}
    if "quality_flags" not in kp_columns:
        conn.execute("ALTER TABLE knowledge_points ADD COLUMN quality_flags TEXT")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS knowledge_point_deletions (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          video_id INTEGER,
          cause TEXT NOT NULL,
          card_ids_json TEXT NOT NULL DEFAULT '[]',
          snapshot_path TEXT NOT NULL,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS extraction_checks (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          video_id INTEGER NOT NULL,
          round TEXT NOT NULL,
          analysis_id INTEGER,
          transcript_hash TEXT,
          card_count INTEGER NOT NULL DEFAULT 0,
          rejected_count INTEGER NOT NULL DEFAULT 0,
          warning_count INTEGER NOT NULL DEFAULT 0,
          verdict TEXT,
          report_json TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_kp_quality_flags ON knowledge_points(quality_flags)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_kp_deletions_video ON knowledge_point_deletions(video_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_extraction_checks_video ON extraction_checks(video_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_extraction_checks_round ON extraction_checks(round)")


def _migrate_opinion_holder_dimension(conn: sqlite3.Connection) -> None:
    """观点体系 2.1：每张观点卡记录持有者维度。

    存量行必须保持 NULL，不能默认成“主体”，否则访谈/引述类旧卡会被误当成 UP 主观点。
    """
    kp_columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(knowledge_points)")}
    if "holder_type" not in kp_columns:
        conn.execute("ALTER TABLE knowledge_points ADD COLUMN holder_type TEXT")
    if "holder_name" not in kp_columns:
        conn.execute("ALTER TABLE knowledge_points ADD COLUMN holder_name TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_kp_holder_type ON knowledge_points(holder_type)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_kp_holder_name ON knowledge_points(holder_name)")


def _migrate_artifact_origin(conn: sqlite3.Connection) -> None:
    for table in ("summaries", "analyses"):
        columns = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
        if "origin" not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN origin TEXT DEFAULT 'user'")


def _migrate_bili_identity(conn: sqlite3.Connection) -> None:
    migrations = {
        "users": {
            "bili_uid": "ALTER TABLE users ADD COLUMN bili_uid TEXT",
            "bili_name": "ALTER TABLE users ADD COLUMN bili_name TEXT",
            "display_pref": "ALTER TABLE users ADD COLUMN display_pref TEXT NOT NULL DEFAULT 'register'",
            "nickname": "ALTER TABLE users ADD COLUMN nickname TEXT",
        },
        "summaries": {
            "bili_uid": "ALTER TABLE summaries ADD COLUMN bili_uid TEXT",
            "bili_name": "ALTER TABLE summaries ADD COLUMN bili_name TEXT",
        },
        "analyses": {
            "bili_uid": "ALTER TABLE analyses ADD COLUMN bili_uid TEXT",
            "bili_name": "ALTER TABLE analyses ADD COLUMN bili_name TEXT",
        },
    }
    for table, columns in migrations.items():
        existing = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
        for column, sql in columns.items():
            if column not in existing:
                conn.execute(sql)


def _migrate_official_versions(conn: sqlite3.Connection) -> None:
    # 已有归属原样保留；旧库缺字段时 0 仅表示未授官方槽位，不能据此
    # 断言私人。没有可靠来源证据，不能用最新 ID / 没有官方来猜当前官方。
    # 局部保存点只保护本函数的增列与索引，不承诺整个 init_db 原子迁移。
    conn.execute("SAVEPOINT official_versions_schema")
    try:
        for table in ("summaries", "analyses"):
            columns = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
            if "is_official" not in columns:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN is_official INTEGER NOT NULL DEFAULT 0")
            if "experiment_prompt" not in columns:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN experiment_prompt TEXT")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_summaries_official ON summaries(video_id, summary_type) WHERE is_official=1")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_analyses_official ON analyses(video_id) WHERE is_official=1")
        conn.execute("RELEASE official_versions_schema")
    except Exception:
        conn.execute("ROLLBACK TO official_versions_schema")
        conn.execute("RELEASE official_versions_schema")
        raise


def _migrate_prompt_template_defaults(conn: sqlite3.Connection) -> None:
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(prompt_templates)")}
    if "is_default" not in columns:
        conn.execute("ALTER TABLE prompt_templates ADD COLUMN is_default INTEGER NOT NULL DEFAULT 0")
    video_types = conn.execute("SELECT DISTINCT video_type FROM prompt_templates").fetchall()
    for (video_type,) in video_types:
        current_defaults = conn.execute(
            "SELECT id FROM prompt_templates WHERE video_type=? AND is_default=1",
            (video_type,),
        ).fetchall()
        if len(current_defaults) == 1:
            continue
        preferred = conn.execute(
            """
            SELECT id FROM prompt_templates
            WHERE video_type=?
            ORDER BY CASE WHEN version='v1' OR id=? THEN 0 ELSE 1 END,
                     updated_at DESC, id DESC
            LIMIT 1
            """,
            (video_type, f"{video_type}:v1"),
        ).fetchone()
        conn.execute("UPDATE prompt_templates SET is_default=0 WHERE video_type=?", (video_type,))
        if preferred:
            conn.execute("UPDATE prompt_templates SET is_default=1 WHERE id=?", (preferred[0],))
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_prompt_templates_default ON prompt_templates(video_type) WHERE is_default=1"
    )


def _migrate_jobs(conn: sqlite3.Connection) -> None:
    existing_columns = {
        str(row[1])
        for row in conn.execute("PRAGMA table_info(jobs)")
    }
    migrations = {
        "target_bvid": "ALTER TABLE jobs ADD COLUMN target_bvid TEXT",
        "exclusion_group": "ALTER TABLE jobs ADD COLUMN exclusion_group TEXT",
        "user_id": "ALTER TABLE jobs ADD COLUMN user_id INTEGER",
        "stage": "ALTER TABLE jobs ADD COLUMN stage TEXT NOT NULL DEFAULT 'queued'",
        "stage_label": "ALTER TABLE jobs ADD COLUMN stage_label TEXT NOT NULL DEFAULT '任务已创建'",
        "progress": "ALTER TABLE jobs ADD COLUMN progress INTEGER NOT NULL DEFAULT 0",
        "logs_json": "ALTER TABLE jobs ADD COLUMN logs_json TEXT",
        "started_at": "ALTER TABLE jobs ADD COLUMN started_at TEXT",
        "access_token_hash": "ALTER TABLE jobs ADD COLUMN access_token_hash TEXT",
        # E10-B/L7 的任务创建会同时写入这些列。它们必须跟随 init_db 的
        # 启动迁移补齐：旧隔离库、管理脚本等合法路径未必会经过 create_app()
        # 或 worker.start() 的 ensure_jobs_columns()。
        "payload_json": "ALTER TABLE jobs ADD COLUMN payload_json TEXT",
        "worker_id": "ALTER TABLE jobs ADD COLUMN worker_id TEXT",
        "lease_until": "ALTER TABLE jobs ADD COLUMN lease_until TEXT",
        "attempts": "ALTER TABLE jobs ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0",
        "billing_key": "ALTER TABLE jobs ADD COLUMN billing_key TEXT",
        "billing_segment": "ALTER TABLE jobs ADD COLUMN billing_segment TEXT",
        "billing_duration_seconds": "ALTER TABLE jobs ADD COLUMN billing_duration_seconds INTEGER",
        "billing_plan_json": "ALTER TABLE jobs ADD COLUMN billing_plan_json TEXT",
    }
    for column, sql in migrations.items():
        if column not in existing_columns:
            conn.execute(sql)

    # J12：给存量任务补上与 create_job 相同的分组。自制/实验任务保持 NULL，
    # 因而可与官方任务并发；未列出的旧 kind 按官方写入处理，宁可保守防重。
    conn.execute(
        """
        UPDATE jobs
        SET exclusion_group = CASE
          WHEN kind IN ('run_custom_analysis', 'extract_user_review_drafts', 'run_prompt', 'prompt_experiment_formal', 'prompt_experiment_analysis') THEN NULL
          WHEN kind IN ('generate_summary_image', 'compare_bench', 'generate_comparison') THEN 'official_read'
          ELSE 'official_write'
        END
        WHERE exclusion_group IS NULL
        """
    )


def _migrate_job_publication_origin(conn: sqlite3.Connection) -> None:
    """L3：产物必须带实际 job 归属，禁止按时间/BVID 猜撤下范围。"""
    for table in ("summaries", "analyses"):
        columns = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
        if "source_job_id" not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN source_job_id TEXT")
        conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{table}_source_job ON {table}(source_job_id)")
    # SQLite 的 NULL 不相等，配合部分唯一索引可让自制/实验任务天然不互斥；
    # queued/running 之外的终态不在索引内，完成后会自动释放名额。
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS ux_jobs_active_target_exclusion_group
        ON jobs(target_bvid, exclusion_group)
        WHERE target_bvid IS NOT NULL
          AND exclusion_group IS NOT NULL
          AND status IN ('queued', 'running')
        """
    )


def _migrate_job_publication_state(conn: sqlite3.Connection) -> None:
    """C1：四类官方链产物都要可精确归属到 job，并先作为候选保存。

    迁移只增列、不删除也不重写既有正文；数据库中已经存在的记录都是先前
    已经公开的历史结果，统一标为 published。新任务由资料库写入层显式标
    为 candidate，后续链路只能按 source_job_id 统一发布或撤下。
    """
    for table in ("summaries", "analyses", "knowledge_points", "video_classifications"):
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if not exists:
            continue
        columns = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
        if "source_job_id" not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN source_job_id TEXT")
        if "publication_status" not in columns:
            conn.execute(
                f"ALTER TABLE {table} ADD COLUMN publication_status TEXT NOT NULL DEFAULT 'published'"
            )
        # 旧库或早期补丁留下的 NULL/空值均是已在用的历史记录，不能变候选。
        conn.execute(
            f"UPDATE {table} SET publication_status='published' "
            "WHERE publication_status IS NULL OR publication_status=''"
        )
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{table}_job_publication "
            f"ON {table}(source_job_id, publication_status)"
        )


def _migrate_job_typed_extraction_states(conn: sqlite3.Connection) -> None:
    """C1：视频级抽卡锁定也必须随官方链候选/发布/撤下。

    ``videos.typed_extraction_status`` 是公共读取用的正式状态；不能把正在运行
    job 的局部结果直接写进去。独立状态表保留发布前基线和候选终态，兼容旧库
    时只建新表，不改写历史视频。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS job_typed_extraction_states (
          job_id TEXT NOT NULL,
          video_id INTEGER NOT NULL,
          previous_status TEXT,
          previous_at TEXT,
          candidate_status TEXT NOT NULL,
          candidate_at TEXT DEFAULT CURRENT_TIMESTAMP,
          publication_status TEXT NOT NULL DEFAULT 'candidate',
          published_at TEXT,
          withdrawn_at TEXT,
          PRIMARY KEY (job_id, video_id),
          FOREIGN KEY (video_id) REFERENCES videos(id)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_job_typed_extraction_states_publication
        ON job_typed_extraction_states(job_id, publication_status)
        """
    )


def _migrate_creator_type_preferences(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS creator_type_preferences (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          creator_id INTEGER NOT NULL UNIQUE,
          video_type TEXT NOT NULL,
          source TEXT,
          confidence REAL,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY (creator_id) REFERENCES creators(id)
        )
        """
    )


def _migrate_users(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          phone TEXT UNIQUE,
          password_hash TEXT,
          credits INTEGER NOT NULL DEFAULT 0,
          role TEXT NOT NULL DEFAULT 'user',
          banned INTEGER NOT NULL DEFAULT 0,
          nickname TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )


def _migrate_account_and_ledger(conn: sqlite3.Connection) -> None:
    """L7/L8 只增不删的正式接入迁移。

    存量 phone/password_hash 绝不被伪装成已验证邮箱身份：管理员需要通过受控工具显式
    绑定 auth_user_id；普通存量账号在首登时走重设密码/验证邮箱流程。余额不自动清零，
    只允许用期初分录工具按实测余额建立对账起点。
    """
    user_columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(users)")}
    additions = {
        "email": "ALTER TABLE users ADD COLUMN email TEXT",
        "auth_user_id": "ALTER TABLE users ADD COLUMN auth_user_id TEXT",
        "email_verified": "ALTER TABLE users ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 0",
    }
    for column, ddl in additions.items():
        if column not in user_columns:
            conn.execute(ddl)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_users_auth_user_id ON users(auth_user_id) WHERE auth_user_id IS NOT NULL")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_users_email ON users(email) WHERE email IS NOT NULL")
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS ledger_entries (
      id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
      entry_type TEXT NOT NULL, amount INTEGER NOT NULL, balance_after INTEGER NOT NULL,
      billing_key TEXT, job_id TEXT, segment TEXT, price_snapshot_json TEXT,
      note TEXT NOT NULL DEFAULT '', actor_user_id INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
      UNIQUE(billing_key, entry_type)
    );
    CREATE TABLE IF NOT EXISTS ledger_holds (
      id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
      billing_key TEXT NOT NULL UNIQUE, job_id TEXT, segment TEXT NOT NULL, amount INTEGER NOT NULL,
      price_snapshot_json TEXT NOT NULL, status TEXT NOT NULL,
      settled_amount INTEGER NOT NULL DEFAULT 0, released_amount INTEGER NOT NULL DEFAULT 0,
      created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
      settled_at TEXT, released_at TEXT
    );
    CREATE TABLE IF NOT EXISTS login_attempts (
      email TEXT PRIMARY KEY, failures INTEGER NOT NULL DEFAULT 0, locked_until TEXT,
      updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS admin_trusted_sources (
      source TEXT PRIMARY KEY, owner_user_id INTEGER NOT NULL, source_kind TEXT NOT NULL,
      active INTEGER NOT NULL DEFAULT 1, note TEXT NOT NULL DEFAULT '',
      created_at TEXT DEFAULT CURRENT_TIMESTAMP, revoked_at TEXT
    );
    CREATE TABLE IF NOT EXISTS account_audit (
      id INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT NOT NULL, actor_user_id INTEGER,
      subject_user_id INTEGER, detail_json TEXT NOT NULL DEFAULT '{}', created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS extension_authorizations (
      id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, token_hash TEXT NOT NULL UNIQUE,
      label TEXT NOT NULL, scopes_json TEXT NOT NULL, expires_at TEXT NOT NULL,
      revoked_at TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP
    );
    CREATE INDEX IF NOT EXISTS idx_ledger_entries_user_created ON ledger_entries(user_id, created_at, id);
    CREATE INDEX IF NOT EXISTS idx_ledger_holds_job ON ledger_holds(job_id, status);
    """)
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(users)")}
    if "banned" not in columns:
        conn.execute("ALTER TABLE users ADD COLUMN banned INTEGER NOT NULL DEFAULT 0")
    # L3：历史库若曾误建多个管理员，只保留最早的所有者；其余账号降为普通
    # 用户。之后由部分唯一索引从数据库层阻止再次提升/创建第二管理员。
    admin_rows = conn.execute(
        "SELECT id FROM users WHERE role = 'admin' ORDER BY id ASC"
    ).fetchall()
    from app.services.public_account_mode import enabled as public_accounts_enabled
    if len(admin_rows) > 1 and not public_accounts_enabled():
        # 关闭账号测试版保全已有角色；多管理员与唯一约束冲突，明确留待账号恢复时处理。
        # 不尝试建必定失败的索引，也不静默修改用户来让启动成功。
        import logging
        logging.getLogger(__name__).warning(
            "公众账号关闭：保留已有多个管理员，暂不创建 ux_users_single_admin 唯一索引"
        )
    else:
        if len(admin_rows) > 1:
            extra_ids = tuple(int(row[0]) for row in admin_rows[1:])
            placeholders = ",".join("?" for _ in extra_ids)
            conn.execute(f"UPDATE users SET role = 'user' WHERE id IN ({placeholders})", extra_ids)
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_users_single_admin ON users(role) WHERE role = 'admin'"
        )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS credit_transactions (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id INTEGER NOT NULL,
          action_type TEXT NOT NULL,
          cost INTEGER NOT NULL DEFAULT 0,
          balance_after INTEGER NOT NULL DEFAULT 0,
          ref_id TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY (user_id) REFERENCES users(id)
        )
        """
    )


def _migrate_created_by(conn: sqlite3.Connection) -> None:
    """D8: 为 summaries/analyses/artifacts 补 created_by 列"""
    for table in ("summaries", "analyses", "artifacts"):
        existing = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
        if "created_by" not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN created_by INTEGER")


def _migrate_concept_aliases(conn: sqlite3.Connection) -> None:
    """M4 tag 归一化：为老库补建 concept_aliases 别名表（幂等）。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS concept_aliases (
          alias TEXT NOT NULL UNIQUE,
          canonical_id INTEGER NOT NULL,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY (canonical_id) REFERENCES concepts(id)
        )
        """
    )
    for row in conn.execute("SELECT id, name FROM concepts ORDER BY id").fetchall():
        alias = _normalize_concept_alias(str(row[1] or ""))
        if alias:
            conn.execute(
                "INSERT OR IGNORE INTO concept_aliases (alias, canonical_id) VALUES (?, ?)",
                (alias, int(row[0])),
            )


def _normalize_concept_alias(name: str) -> str:
    chars: list[str] = []
    for ch in (name or ""):
        code = ord(ch)
        if code == 0x3000:
            chars.append(" ")
        elif 0xFF01 <= code <= 0xFF5E:
            chars.append(chr(code - 0xFEE0))
        else:
            chars.append(ch)
    return " ".join("".join(chars).strip().lower().split())


def _migrate_public_resource_owners(conn: sqlite3.Connection) -> None:
    video_columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(videos)")}
    if "imported_by" not in video_columns:
        conn.execute("ALTER TABLE videos ADD COLUMN imported_by INTEGER")

    point_columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(knowledge_points)")}
    if "created_by" not in point_columns:
        conn.execute("ALTER TABLE knowledge_points ADD COLUMN created_by INTEGER")


def _migrate_video_parts(conn: sqlite3.Connection) -> None:
    """M26.1：把 videos 从「bvid 唯一」重建成「(bvid, page_number) 唯一」+ 分P 字段。

    SQLite 不能直接改列约束，只能重建表。重建时**保留原 id**（其它表按
    video_id 关联，id 不变即不丢关系），老数据一律视作 page_number=1 的分P。
    幂等：已有 page_number 列就跳过。video_merge_map / bv_merge_state 由
    SCHEMA 的 CREATE TABLE IF NOT EXISTS 负责，这里只兜底建一次。
    """
    cols = {str(row[1]) for row in conn.execute("PRAGMA table_info(videos)")}
    if "page_number" in cols:
        return  # 已迁移
    # 表重建（RENAME + DROP 旧表）与外键执行不兼容：init_db/get_db 现已连接级开启
    # foreign_keys，重建期间临时关闭，结束后恢复。PRAGMA 需在事务外切换，先 commit。
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("ALTER TABLE videos RENAME TO videos_old_m26")
    conn.execute(
        """
        CREATE TABLE videos (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          bvid TEXT NOT NULL,
          page_number INTEGER NOT NULL DEFAULT 1,
          part_title TEXT,
          source_type TEXT NOT NULL DEFAULT 'part',
          parent_bvid TEXT,
          aid INTEGER,
          cid INTEGER,
          title TEXT NOT NULL,
          url TEXT NOT NULL,
          creator_id INTEGER,
          cover_url TEXT,
          description TEXT,
          category TEXT,
          tags TEXT,
          published_at TEXT,
          duration INTEGER,
          has_subtitle INTEGER DEFAULT 0,
          imported_by INTEGER,
          saved_at TEXT DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(bvid, page_number),
          FOREIGN KEY (creator_id) REFERENCES creators(id),
          FOREIGN KEY (imported_by) REFERENCES users(id)
        )
        """
    )
    conn.execute(
        """
        INSERT INTO videos
          (id, bvid, page_number, part_title, source_type, parent_bvid,
           aid, cid, title, url, creator_id, cover_url, description, category,
           tags, published_at, duration, has_subtitle, imported_by, saved_at)
        SELECT
           id, bvid, 1, NULL, 'part', NULL,
           aid, cid, title, url, creator_id, cover_url, description, category,
           tags, published_at, duration, has_subtitle, imported_by, saved_at
        FROM videos_old_m26
        """
    )
    conn.execute("DROP TABLE videos_old_m26")
    # 兜底：老库没有这两张表时补建（新库已由 SCHEMA 建好）
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS video_merge_map (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          merged_video_id INTEGER NOT NULL,
          source_video_id INTEGER NOT NULL,
          order_index INTEGER NOT NULL DEFAULT 0,
          src_from_sec REAL NOT NULL DEFAULT 0,
          src_to_sec REAL,
          time_offset_sec REAL NOT NULL DEFAULT 0,
          source_page_number INTEGER,
          source_part_title TEXT,
          FOREIGN KEY (merged_video_id) REFERENCES videos(id),
          FOREIGN KEY (source_video_id) REFERENCES videos(id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS bv_merge_state (
          bvid TEXT PRIMARY KEY,
          decision TEXT NOT NULL DEFAULT 'pending',
          decided_by INTEGER,
          decided_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    # 重建完成，恢复外键执行（同样需在事务外切换）
    conn.commit()
    conn.execute("PRAGMA foreign_keys = ON")


def _migrate_knowledge_v2(conn: sqlite3.Connection) -> None:
    """知识体系重构 阶段2（分类双轨与作者投影）：全新 8 组表。

    只新增表，不触碰 videos.sub_category / analyses.video_type 等任何旧分类字段；
    旧读取链路（_video_type_expr 等）完全不受影响。全部 CREATE IF NOT EXISTS，幂等。
    冻结依据：docs/knowledge-system/development/initialization/10-阶段1冻结与阶段2开发交接.md §4.2。
    """
    conn.executescript(
        """
        -- 1. 学科树版本
        CREATE TABLE IF NOT EXISTS taxonomy_versions (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          version TEXT NOT NULL UNIQUE,
          status TEXT NOT NULL DEFAULT 'draft',        -- draft/published/archived
          published_at TEXT,
          note TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );

        -- 2. 学科节点：严格单父级；node_key 为稳定 ID，与名称解耦
        CREATE TABLE IF NOT EXISTS taxonomy_nodes (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          version_id INTEGER NOT NULL,
          node_key TEXT NOT NULL,
          name TEXT NOT NULL,
          slug TEXT NOT NULL,
          parent_id INTEGER,                            -- NULL=第一层根
          depth INTEGER NOT NULL DEFAULT 1,
          definition TEXT,
          content_status TEXT NOT NULL DEFAULT 'active', -- active/inactive（未激活第一层不进前台）
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(version_id, node_key),
          UNIQUE(version_id, slug),
          FOREIGN KEY (version_id) REFERENCES taxonomy_versions(id),
          FOREIGN KEY (parent_id) REFERENCES taxonomy_nodes(id)
        );

        -- 3. 节点坐标：版本化人工配置，只增不改，不得由视频数量计算
        CREATE TABLE IF NOT EXISTS node_coordinates (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          node_id INTEGER NOT NULL,
          x_center REAL NOT NULL,
          x_min REAL NOT NULL,
          x_max REAL NOT NULL,
          y_center REAL NOT NULL,
          y_min REAL NOT NULL,
          y_max REAL NOT NULL,
          coord_version TEXT NOT NULL,
          updated_by TEXT,
          reason TEXT,
          updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY (node_id) REFERENCES taxonomy_nodes(id)
        );

        -- 4. 分析类型：正式 v1 共 10 种，模型不能创建第 11 种
        CREATE TABLE IF NOT EXISTS analysis_types (
          type_id TEXT PRIMARY KEY,
          name_zh TEXT NOT NULL,
          scope TEXT NOT NULL DEFAULT 'general',        -- general/domain_limited
          limited_domain TEXT,                          -- domain_limited 时填第一层领域名
          definition TEXT,
          status TEXT NOT NULL DEFAULT 'active',
          version TEXT NOT NULL
        );

        -- 5. 视频分类：每视频至多一条 is_current=1（部分唯一索引），历史版本保留不覆盖
        CREATE TABLE IF NOT EXISTS video_classifications (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          video_id INTEGER NOT NULL,
          knowledge_status TEXT NOT NULL DEFAULT 'unclassified', -- unclassified/knowledge/non_knowledge
          node_id INTEGER,                            -- knowledge 时必填，其余必须为 NULL
          path_text TEXT,                             -- 完整路径快照，如 计算机科学 > 人工智能 > 大语言模型
          analysis_type_id TEXT,                      -- knowledge 时必填（10 种之一），其余必须为 NULL
          source TEXT NOT NULL,                       -- mechanical_mapping/mimo_classification/manual_correction/formal_analysis
          confidence REAL,
          reason TEXT,
          classification_version INTEGER NOT NULL DEFAULT 1,
          is_current INTEGER NOT NULL DEFAULT 1,
          created_by TEXT,
          source_job_id TEXT,
          publication_status TEXT NOT NULL DEFAULT 'published', -- candidate/published/withdrawn
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY (video_id) REFERENCES videos(id),
          FOREIGN KEY (node_id) REFERENCES taxonomy_nodes(id),
          FOREIGN KEY (analysis_type_id) REFERENCES analysis_types(type_id)
        );
        CREATE UNIQUE INDEX IF NOT EXISTS ux_video_classifications_current
          ON video_classifications(video_id) WHERE is_current = 1;

        -- 6. 分类候选与异议：相邻候选 / 模型新节点建议 / 用户异议及管理员处理
        CREATE TABLE IF NOT EXISTS classification_candidates (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          video_id INTEGER NOT NULL,
          classification_id INTEGER,
          kind TEXT NOT NULL,                           -- adjacent_candidate/model_gap/user_objection
          payload_json TEXT,
          status TEXT NOT NULL DEFAULT 'pending',       -- pending/accepted/rejected
          admin_note TEXT,
          resolved_by TEXT,
          resolved_at TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY (video_id) REFERENCES videos(id),
          FOREIGN KEY (classification_id) REFERENCES video_classifications(id)
        );

        -- 7. 迁移批次与迁移项：默认 dry-run；UNIQUE(batch_id, video_id) 保证幂等断点
        CREATE TABLE IF NOT EXISTS migration_batches (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          name TEXT NOT NULL,
          mode TEXT NOT NULL DEFAULT 'dry_run',         -- dry_run/confirmed
          status TEXT NOT NULL DEFAULT 'preview',       -- preview/confirmed/executed
          created_by TEXT,
          note TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          confirmed_at TEXT,
          executed_at TEXT
        );
        CREATE TABLE IF NOT EXISTS migration_items (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          batch_id INTEGER NOT NULL,
          video_id INTEGER NOT NULL,
          old_sub_category TEXT,
          suggested_knowledge_status TEXT,
          suggested_node_id INTEGER,
          suggested_path_text TEXT,
          suggested_analysis_type_id TEXT,
          source TEXT,
          confidence REAL,
          reason TEXT,
          anomaly TEXT,                               -- 异常类别；无法安全恢复时标 pending_reclassify
          human_override_json TEXT,
          item_status TEXT NOT NULL DEFAULT 'pending',  -- pending/confirmed/executed/skipped
          executed_at TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(batch_id, video_id),
          FOREIGN KEY (batch_id) REFERENCES migration_batches(id),
          FOREIGN KEY (video_id) REFERENCES videos(id),
          FOREIGN KEY (suggested_node_id) REFERENCES taxonomy_nodes(id)
        );

        -- 8. 作者主领域投影与锁定：统计投影，不是作者永久身份
        CREATE TABLE IF NOT EXISTS creator_domain_projection (
          creator_id INTEGER PRIMARY KEY,
          current_node_id INTEGER,                      -- 当前主领域（第一层节点）
          evidence_json TEXT,                           -- {node_id: 证据单元数}
          unit_count INTEGER NOT NULL DEFAULT 0,
          status TEXT NOT NULL DEFAULT 'auto',          -- auto/locked
          lock_reason TEXT,
          locked_by TEXT,
          locked_at TEXT,
          suggested_node_id INTEGER,                    -- 锁定期间仅提示建议，不自动移动
          suggested_evidence_json TEXT,
          updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY (creator_id) REFERENCES creators(id),
          FOREIGN KEY (current_node_id) REFERENCES taxonomy_nodes(id),
          FOREIGN KEY (suggested_node_id) REFERENCES taxonomy_nodes(id)
        );

        CREATE INDEX IF NOT EXISTS idx_taxonomy_nodes_parent ON taxonomy_nodes(parent_id);
        CREATE INDEX IF NOT EXISTS idx_node_coordinates_node ON node_coordinates(node_id);
        CREATE INDEX IF NOT EXISTS idx_video_classifications_video ON video_classifications(video_id);
        CREATE INDEX IF NOT EXISTS idx_video_classifications_node ON video_classifications(node_id);
        CREATE INDEX IF NOT EXISTS idx_classification_candidates_video ON classification_candidates(video_id);
        CREATE INDEX IF NOT EXISTS idx_migration_items_batch ON migration_items(batch_id);
        """
    )


def _migrate_prompt_v2(conn: sqlite3.Connection) -> None:
    """知识体系重构 阶段3 阶段A：Prompt 模块库与影子批次 6 张新表。

    只新增表，不触碰阶段2及更早的任何表。全部 CREATE IF NOT EXISTS，幂等。
    注意：init_db / get_db 已连接级开启 PRAGMA foreign_keys（阶段A收口补丁），
    下列 FK 为真实执行的约束；服务层仍做自己的引用校验以给出可读错误。
    """
    conn.executescript(
        """
        -- 1. Prompt 模块库：四层模块（质量规则/类型骨架/领域镜头/组件协议）统一版本化存放。
        --    每个 (layer, module_key) 至多一条 published（部分唯一索引保证）。
        CREATE TABLE IF NOT EXISTS prompt_modules (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          layer TEXT NOT NULL,              -- quality_rule|type_skeleton|domain_lens|component_protocol
          module_key TEXT NOT NULL,         -- 'global' | type_id | node_key
          version INTEGER NOT NULL,
          content TEXT NOT NULL,            -- 文本/Markdown；type_skeleton 与 domain_lens 为结构化 JSON
          status TEXT NOT NULL DEFAULT 'draft',   -- draft|published|archived
          source TEXT NOT NULL DEFAULT 'seed',    -- seed|model_candidate|manual
          note TEXT, created_by TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(layer, module_key, version)
        );
        CREATE UNIQUE INDEX IF NOT EXISTS ux_prompt_modules_published
          ON prompt_modules(layer, module_key) WHERE status='published';

        -- 2. 分类器策略：全局单例，至多一条 published。
        CREATE TABLE IF NOT EXISTS classifier_policies (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          version INTEGER NOT NULL UNIQUE,
          content TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'draft',
          note TEXT, created_by TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE UNIQUE INDEX IF NOT EXISTS ux_classifier_policies_published
          ON classifier_policies(status) WHERE status='published';

        -- 3. Prompt 组合快照：每次组装记录模块版本与最终文本，保证历史分析可复现。
        CREATE TABLE IF NOT EXISTS prompt_compositions (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          video_id INTEGER NOT NULL,
          purpose TEXT NOT NULL,                 -- classifier|typed_analysis
          final_hash TEXT NOT NULL,
          modules_json TEXT NOT NULL,
          final_prompt TEXT NOT NULL,
          composer_version TEXT NOT NULL,
          protocol_version TEXT,
          classification_id INTEGER,
          classification_snapshot_json TEXT,
          taxonomy_version_id INTEGER,
          analysis_types_version TEXT,
          candidate_tree_hash TEXT,
          classifier_policy_version INTEGER,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY (video_id) REFERENCES videos(id),
          FOREIGN KEY (classification_id) REFERENCES video_classifications(id),
          FOREIGN KEY (taxonomy_version_id) REFERENCES taxonomy_versions(id)
        );

        -- 4. 影子批次：UNIQUE(name, kind) 保证批次幂等。
        CREATE TABLE IF NOT EXISTS shadow_batches (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          name TEXT NOT NULL,
          kind TEXT NOT NULL,                    -- classifier|typed_analysis
          status TEXT NOT NULL DEFAULT 'running',
          note TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(name, kind)
        );

        -- 5. 影子项：UNIQUE(batch_id, video_id) 保证断点续跑幂等。
        CREATE TABLE IF NOT EXISTS shadow_items (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          batch_id INTEGER NOT NULL,
          video_id INTEGER NOT NULL,
          item_status TEXT NOT NULL DEFAULT 'pending',  -- pending|running|done|failed
          provider TEXT, model TEXT,
          composition_id INTEGER, prompt_hash TEXT,
          raw_output TEXT, parsed_json TEXT,
          knowledge_status TEXT, node_id INTEGER, path_text TEXT,
          analysis_type_id TEXT, content_features_json TEXT,
          confidence REAL, reason TEXT,
          warnings_json TEXT,
          human_verdict TEXT NOT NULL DEFAULT 'pending',  -- pending|accepted|rejected
          review_note TEXT, reviewed_by TEXT, reviewed_at TEXT,
          error TEXT, attempts INTEGER NOT NULL DEFAULT 0,
          retry_count INTEGER NOT NULL DEFAULT 0,   -- v1.3：JSON 破损/模型异常自动重试次数
          first_error TEXT,                          -- v1.3：首次失败错误（重试成功时保留）
          first_raw_output TEXT,                     -- v1.3：首次破损 raw_output（重试成功时保留）
          duration_ms INTEGER,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(batch_id, video_id),
          FOREIGN KEY (batch_id) REFERENCES shadow_batches(id),
          FOREIGN KEY (video_id) REFERENCES videos(id),
          FOREIGN KEY (composition_id) REFERENCES prompt_compositions(id),
          FOREIGN KEY (node_id) REFERENCES taxonomy_nodes(id)
        );

        -- 6. 分析类型候选：影子运行中模型提出的第 11 种类型建议，人工复核。
        CREATE TABLE IF NOT EXISTS analysis_type_candidates (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          video_id INTEGER, shadow_item_id INTEGER,
          reason TEXT, evidence TEXT,
          status TEXT NOT NULL DEFAULT 'pending',
          reviewed_by TEXT, reviewed_at TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY (video_id) REFERENCES videos(id),
          FOREIGN KEY (shadow_item_id) REFERENCES shadow_items(id)
        );
        """
    )
    # v1.3：JSON 破损自动重试机制的存量库幂等补列（PRAGMA 检查后 ALTER TABLE；
    # 新库由上面 CREATE TABLE 直接带齐三列，此处自动跳过）
    existing = {str(row[1]) for row in conn.execute("PRAGMA table_info(shadow_items)")}
    for col, ddl in (
        ("retry_count", "ALTER TABLE shadow_items ADD COLUMN retry_count INTEGER NOT NULL DEFAULT 0"),
        ("first_error", "ALTER TABLE shadow_items ADD COLUMN first_error TEXT"),
        ("first_raw_output", "ALTER TABLE shadow_items ADD COLUMN first_raw_output TEXT"),
    ):
        if col not in existing:
            conn.execute(ddl)


def _migrate_analysis_provenance(conn: sqlite3.Connection) -> None:
    """分析运行溯源：让后续批处理按真实记录去重，而不是依赖 Agent 记忆。"""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS analysis_provenance (
          analysis_id INTEGER PRIMARY KEY,
          video_id INTEGER NOT NULL,
          pipeline_version TEXT NOT NULL,
          analysis_type_id TEXT,
          writing_protocol_version TEXT,
          writing_composition_id TEXT,
          writing_prompt_hash TEXT,
          structuring_protocol_version TEXT,
          structuring_composition_ids_json TEXT NOT NULL DEFAULT '{}',
          model_provider TEXT,
          model_name TEXT,
          source_transcript_hash TEXT,
          structure_status TEXT,
          component_count INTEGER NOT NULL DEFAULT 0,
          warning_count INTEGER NOT NULL DEFAULT 0,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY (analysis_id) REFERENCES analyses(id),
          FOREIGN KEY (video_id) REFERENCES videos(id)
        );
        CREATE INDEX IF NOT EXISTS idx_analysis_provenance_video
          ON analysis_provenance(video_id, pipeline_version, created_at DESC);
        """
    )


def _migrate_content_review(conn: sqlite3.Connection) -> None:
    """内容核查提示区（scanner-v1.5）：扫描器从「阻断验收」改为「发现、记录、
    用户端提示 + 投票 + 管理员闭环」的三张新表。

    只新增表，不触碰 shadow_items / analyses / videos 等任何旧表与旧业务数据。
    全部 CREATE IF NOT EXISTS，幂等。
    """
    conn.executescript(
        """
        -- 1. 核查项：六类内容核查命中各一行，fingerprint 幂等去重。
        CREATE TABLE IF NOT EXISTS content_review_items (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          analysis_ref_type TEXT NOT NULL,        -- 'shadow_item'（未来可扩展 'analysis'）
          analysis_ref_id INTEGER NOT NULL,
          video_id INTEGER NOT NULL,
          issue_type TEXT NOT NULL,               -- numeric_claim_unmatched/summary_conflict_suspected/unsupported_fact_suspected/external_citation_suspected/quote_not_verbatim/term_binding_mismatch
          analysis_excerpt TEXT NOT NULL,         -- 分析中的相关表述
          material_excerpt TEXT,                  -- 原始材料片段
          material_source TEXT,                   -- subtitle/description/published_at/formal_summary
          material_context TEXT,                  -- 前后各 1-2 句上下文
          scanner_version TEXT NOT NULL,          -- 如 scanner-v1.5
          fingerprint TEXT NOT NULL,              -- sha256(ref+type+excerpt) 幂等去重
          status TEXT NOT NULL DEFAULT 'open',    -- open/escalated/resolved
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY (video_id) REFERENCES videos(id)
        );
        CREATE UNIQUE INDEX IF NOT EXISTS ux_review_items_fingerprint ON content_review_items(fingerprint);
        CREATE INDEX IF NOT EXISTS idx_review_items_video ON content_review_items(video_id);
        CREATE INDEX IF NOT EXISTS idx_review_items_status ON content_review_items(status);

        -- 2. 用户投票：一人一票（UNIQUE(item_id,user_id)），改选覆盖。
        CREATE TABLE IF NOT EXISTS content_review_votes (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          item_id INTEGER NOT NULL,
          user_id INTEGER NOT NULL,
          choice TEXT NOT NULL,                   -- A=分析正确 B=原始材料正确 C=都不对需管理员核查
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(item_id, user_id),
          FOREIGN KEY (item_id) REFERENCES content_review_items(id),
          FOREIGN KEY (user_id) REFERENCES users(id)
        );

        -- 3. 处理动作流水：只增不改，历史全留（不覆盖原始 excerpt）。
        CREATE TABLE IF NOT EXISTS content_review_actions (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          item_id INTEGER NOT NULL,
          action TEXT NOT NULL,                   -- vote_escalated/manual_edit/rerun_model/keep_analysis/material_flagged/closed
          note TEXT, actor TEXT,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY (item_id) REFERENCES content_review_items(id)
        );
        """
    )


def _migrate_user_skeletons(conn: sqlite3.Connection) -> None:
    """9A：user_skeletons 表（SCHEMA 已有 CREATE IF NOT EXISTS，这里幂等确认）。"""
    conn.execute(
        """CREATE TABLE IF NOT EXISTS user_skeletons (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id INTEGER NOT NULL,
          name TEXT NOT NULL,
          analysis_type_id TEXT,
          mindset TEXT NOT NULL,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY (user_id) REFERENCES users(id)
        )"""
    )


def _migrate_fk_repair(conn: sqlite3.Connection) -> None:
    """修复 M26.1 遗留：若干子表的 FK 指向已被 DROP 的 videos_old_m26。

    成因：_migrate_video_parts 把 videos RENAME 为 videos_old_m26 时，SQLite 自动把
    依赖表（transcripts/summaries/analyses/knowledge_points/artifacts/video_merge_map/
    prompt_results 等）的 FK 引用改写为 videos_old_m26，随后该表被 DROP，留下悬挂 FK。
    后果：PRAGMA foreign_keys=ON 时这些表的任何 INSERT 都报 no such table。
    修法：重建这些表使 FK 重新指向 videos(id)。只改 schema，不动任何业务数据。
    关键：legacy_alter_table=ON 防止本次 RENAME 再次级联改写其他依赖表的 FK。
    幂等：没有任何表引用 videos_old_m26 时直接返回。
    """
    broken = [
        (row[0], row[1])
        for row in conn.execute("SELECT name, sql FROM sqlite_master WHERE type='table'").fetchall()
        if row[1] and "videos_old_m26" in row[1]
    ]
    if not broken:
        return
    conn.commit()  # pragma 在事务内不生效，先落盘
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("PRAGMA legacy_alter_table = ON")
    for name, ddl in broken:
        fixed = ddl.replace('"videos_old_m26"', "videos").replace("videos_old_m26", "videos")
        indexes = [
            r[0]
            for r in conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
                (name,),
            ).fetchall()
        ]
        conn.execute(f"ALTER TABLE {name} RENAME TO {name}_oldfk")
        conn.execute(fixed)
        cols = conn.execute(f"PRAGMA table_info({name})").fetchall()
        col_names = ",".join(str(c[1]) for c in cols)
        conn.execute(f"INSERT INTO {name} ({col_names}) SELECT {col_names} FROM {name}_oldfk")
        conn.execute(f"DROP TABLE {name}_oldfk")
        for sql in indexes:
            conn.execute(sql)
    conn.commit()
    conn.execute("PRAGMA legacy_alter_table = OFF")
    conn.execute("PRAGMA foreign_keys = ON")


def _migrate_k8a_raw_material_classifications(conn: sqlite3.Connection) -> None:
    """18A/K8-A：存量多P原料的现行分类失效化（可追溯失效，不删历史）。

    产品语义（2026-08-15 拍板）：未转正的多P原料不是资产，已有分类不得参与任何
    产品读取/投影/统计，也不得迁移给 merged 单元。处理 = 把这些 video_classifications
    行的 is_current 翻 0（历史行保留在库，可审计），而不是物理删除来伪造"从未发生"。

    命中范围：有多P兄弟（page_number>1）的原始分P，且未独立转正
    （无 standalone 归宿、所在 BV 也没有整组 declined 决定）。已转正/单P 不受影响。
    幂等：只动 is_current=1 的行，重复执行无效果。
    """
    rows = conn.execute(
        """
        SELECT vc.id AS id FROM video_classifications vc
        JOIN videos v ON v.id = vc.video_id
        WHERE vc.is_current = 1
          AND v.source_type != 'merged'
          AND EXISTS (
              SELECT 1 FROM videos s
              WHERE s.bvid = v.bvid AND s.source_type != 'merged' AND s.page_number > 1
          )
          AND NOT EXISTS (
              SELECT 1 FROM video_part_dispositions d
              WHERE d.bvid = v.bvid AND d.page_number = v.page_number AND d.disposition = 'standalone'
          )
          AND NOT EXISTS (
              SELECT 1 FROM bv_merge_state ms
              WHERE ms.bvid = v.bvid AND ms.decision = 'declined'
          )
        """
    ).fetchall()
    if not rows:
        return
    ids = [int(r[0]) for r in rows]
    placeholders = ",".join("?" for _ in ids)
    conn.execute(
        f"UPDATE video_classifications SET is_current = 0 WHERE id IN ({placeholders})",
        tuple(ids),
    )
    print(f"[migrate] 18A：{len(ids)} 条多P原料的现行分类已失效化（is_current=0，历史保留）")


def _ensure_default_admin(conn: sqlite3.Connection) -> None:
    """仅在显式配置首个管理员凭据时初始化管理员。

    空配置的全新库保持没有管理员，不能偷偷生成可猜的 ``admin/admin``。
    已有账号绝不在这里改密码；旧占位账号也只能由显式环境变量接管。
    """
    from app.services.public_account_mode import enabled as public_accounts_enabled
    if not public_accounts_enabled():
        return  # 暂停账号期间不凭遗留ADMIN_*环境建号、接管或重置余额。
    phone = str(os.environ.get("ADMIN_PHONE") or "").strip()
    password = str(os.environ.get("ADMIN_PASSWORD") or "")
    # 检查是否已有带真密码的 admin（排除旧占位符）
    admin = conn.execute(
        "SELECT id, password_hash FROM users WHERE role = 'admin' ORDER BY id LIMIT 1"
    ).fetchone()
    if admin:
        # 注意：init_db 的连接没有 row_factory，行是元组，必须用下标访问（admin[0]=id, admin[1]=password_hash）
        admin_id, admin_pw = admin[0], (admin[1] or "")
        if admin_pw and admin_pw != "managed-by-app-password":
            return  # 已有真密码，无需再种
        # 有 admin 但是旧占位符：只有显式提供新凭据才接管，不能回落到 admin/admin。
        if not phone or not password:
            return
        salt = os.urandom(16)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 100000)
        pw_hash = salt.hex() + ":" + dk.hex()
        conn.execute(
            "UPDATE users SET phone = ?, password_hash = ?, credits = 99999 WHERE id = ?",
            (phone, pw_hash, admin_id),
        )
        return

    # 无 admin：缺少安全初始化条件就保持空库，等待部署者显式配置。
    if not phone or not password:
        return
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 100000)
    pw_hash = salt.hex() + ":" + dk.hex()
    conn.execute(
        "INSERT INTO users (phone, password_hash, credits, role) VALUES (?, ?, 99999, 'admin')",
        (phone, pw_hash),
    )


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    # E21 前置（管理线程 2026-08-18 加）：库已是 WAL 模式，读写不互斥，
    # 但 **同时只允许一个写者**——多 worker 槽并发写时会排队，撞上默认 5s 忙等就抛
    # "database is locked"。这里把忙等放宽到 SQLITE_BUSY_TIMEOUT_S（默认 30s）。
    # ⚠️ 忙等只是「愿意等多久」，不解决「事务持有太久」。写库请保持短事务：
    #    用独立的 with get_db() 包住写操作，**不要跨 await 持写锁**
    #    （参照 routes_analysis/analysis.py 里 type_gap 观察落库的写法）。
    conn = sqlite3.connect(DB_PATH, timeout=SQLITE_BUSY_TIMEOUT_S)
    conn.row_factory = dict_factory
    # 连接级启用外键执行（与 init_db 同一口径，每连接都要设）
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute(f"PRAGMA busy_timeout = {int(SQLITE_BUSY_TIMEOUT_S * 1000)}")
    try:
        yield conn
        # worker 的业务写入不能只在 job 收尾时检查租约：模型返回后若已被新
        # worker 接管，旧执行此前写下的 summaries/analyses/cards 也必须回滚。
        # 仅在实际存在写事务时检查，普通只读请求与非 worker 的 Web 写入不受影响。
        if conn.in_transaction:
            # worker 业务写入在提交点复核封禁，模型等待期间的封禁也能回滚产物。
            from app.services.jobs import assert_active_job_publication_allowed
            assert_active_job_publication_allowed(conn)
            assert_active_job_lease(conn)
        conn.commit()
    except Exception:
        # 租约检查或业务写入报错时明确回滚；不能依赖连接关闭的隐式行为，
        # 否则旧 worker 的半成品是否消失会变成驱动实现细节。
        conn.rollback()
        raise
    finally:
        conn.close()


def _migrate_motion_ledger_segments(conn: sqlite3.Connection) -> None:
    """原子扩展两份旧账本的动画分段；加入外层事务而不提交它。

    SAVEPOINT必须先于任何CREATE：sqlite3在无外层事务时不会为DDL隐式开启
    事务。复制或后续索引失败都要连同两表DDL和自增序号一起撤销，便于重启重试。
    历史遗留的扩展表可能有独立数据，准确拒绝，不能通过删掉未知表来掩盖故障。
    """
    savepoint = "motion_ledger_segments_phase1"
    conn.execute(f"SAVEPOINT {savepoint}")
    try:
        tables = ("ledger_entries", "ledger_holds")
        for table in tables:
            replacement = table + "_phase1_expand"
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (replacement,)).fetchone():
                raise RuntimeError(f"发现未知迁移遗留对象 {replacement}；原表和遗留对象保持不变，请先核查恢复")
        for table in tables:
            definition = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
            if not definition:
                raise RuntimeError(f"账本原表 {table} 不存在，拒绝迁移")
            sql = definition[0]
            if "CHECK(segment IN" not in sql or "'MOTION'" in sql:
                continue
            new_sql = sql.replace("CHECK(segment IN ('A', 'B'", "CHECK(segment IN ('A', 'B', 'MOTION'")
            if new_sql == sql:
                raise RuntimeError(f"无法识别 {table} 的分段约束，拒绝猜测迁移")
            replacement = table + "_phase1_expand"
            new_sql = new_sql.replace("CREATE TABLE " + table, "CREATE TABLE " + replacement, 1)
            new_sql = new_sql.replace('CREATE TABLE "' + table + '"', 'CREATE TABLE "' + replacement + '"', 1)
            dependents = [r[0] for r in conn.execute(
                "SELECT sql FROM sqlite_master WHERE type IN ('index','trigger') AND tbl_name=? AND sql IS NOT NULL ORDER BY type,name", (table,)
            )]
            before_rows = conn.execute("SELECT * FROM " + table + " ORDER BY id").fetchall()
            sequence = conn.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (table,)).fetchone()
            high_water = int(sequence[0]) if sequence else 0
            conn.execute(new_sql)
            columns = ','.join('"' + r[1] + '"' for r in conn.execute("PRAGMA table_info(" + table + ")"))
            conn.execute(f"INSERT INTO {replacement} ({columns}) SELECT {columns} FROM {table}")
            if conn.execute("SELECT * FROM " + replacement + " ORDER BY id").fetchall() != before_rows:
                raise RuntimeError("账本扩展逐行校验不一致")
            conn.execute("DROP TABLE " + table)
            conn.execute(f"ALTER TABLE {replacement} RENAME TO {table}")
            if sequence is None:
                # 从未使用过的空表也保留“没有序号记录”的原状。
                conn.execute("DELETE FROM sqlite_sequence WHERE name=?", (table,))
            else:
                conn.execute("INSERT INTO sqlite_sequence(name,seq) SELECT ?,? WHERE NOT EXISTS (SELECT 1 FROM sqlite_sequence WHERE name=?)", (table, high_water, table))
                conn.execute("UPDATE sqlite_sequence SET seq=? WHERE name=?", (high_water, table))
            for ddl in dependents:
                conn.execute(ddl)
        conn.execute(f"RELEASE SAVEPOINT {savepoint}")
    except BaseException:
        conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        conn.execute(f"RELEASE SAVEPOINT {savepoint}")
        raise


def _migrate_account_identity(conn: sqlite3.Connection) -> None:
    """20261119账号增量；旧id、邮箱、余额和所有历史迁移保持原样。"""
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(users)")}
    if "username" not in columns:
        conn.execute("ALTER TABLE users ADD COLUMN username TEXT")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_users_email_nocase ON users(lower(email)) WHERE email IS NOT NULL")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_users_username ON users(username COLLATE NOCASE) WHERE username IS NOT NULL")
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS account_username_claims (
      username TEXT PRIMARY KEY COLLATE NOCASE, owner TEXT NOT NULL UNIQUE, email TEXT, attempts INTEGER NOT NULL DEFAULT 1,
      auth_user_id TEXT UNIQUE, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
    CREATE TABLE IF NOT EXISTS account_security_operations (
      op_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, auth_user_id TEXT NOT NULL,
      action TEXT NOT NULL, status TEXT NOT NULL, password_changed INTEGER, last_error_stage TEXT,
      extension_revoked INTEGER NOT NULL DEFAULT 0,
      all_sessions_revoked INTEGER NOT NULL DEFAULT 0,
      current_session_cleared INTEGER NOT NULL DEFAULT 0,
      created_at REAL NOT NULL, updated_at REAL NOT NULL
    );
    CREATE UNIQUE INDEX IF NOT EXISTS ux_account_security_pending
      ON account_security_operations(user_id)
      WHERE status NOT IN ('completed','failed');
    CREATE TABLE IF NOT EXISTS account_email_changes (
      user_id INTEGER PRIMARY KEY, auth_user_id TEXT NOT NULL, old_email TEXT NOT NULL,
      new_email TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
      expires_at REAL NOT NULL, sent_at REAL NOT NULL, status TEXT NOT NULL DEFAULT 'pending'
    );
    """)
