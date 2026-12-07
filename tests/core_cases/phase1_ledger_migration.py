#!/usr/bin/env python3
"""账本扩展原子迁移：真实SQLite DDL、授权器故障注入、外层事务与重启重试。"""
from pathlib import Path
import json
import os
import sqlite3
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'server'))
from app.core.database import SCHEMA, _migrate_motion_ledger_segments

REPORT = Path(os.environ['BLIH_PHASE1_REPORT_DIR'])
REPORT.mkdir(parents=True, exist_ok=True)
checks = []
def check(value, label):
    assert value, label
    checks.append(label)
    print('[PASS]', label)

LEDGER_DDL = SCHEMA[SCHEMA.index('CREATE TABLE IF NOT EXISTS ledger_entries'):SCHEMA.index('-- L8：')].replace("'MOTION', ", '').replace(", 'MOTION'", '')

def seed(path):
    db = sqlite3.connect(path)
    db.execute('PRAGMA foreign_keys=ON')
    db.executescript('CREATE TABLE users(id INTEGER PRIMARY KEY);INSERT INTO users VALUES(1);CREATE TABLE marker(value TEXT);CREATE TABLE audit(table_name TEXT,row_id INTEGER);' + LEDGER_DDL)
    for table in ('ledger_entries','ledger_holds'):
        db.execute(f'ALTER TABLE {table} ADD COLUMN legacy_extra BLOB')
        db.execute(f"CREATE TRIGGER audit_{table} AFTER INSERT ON {table} BEGIN INSERT INTO audit VALUES('{table}',new.id);END")
    for ident, segment, extra in [(1,'A',b'\x00\xff'),(2,'B',None),(900,'A',b'deleted')]:
        db.execute("INSERT INTO ledger_entries(id,user_id,entry_type,amount,balance_after,billing_key,job_id,segment,price_snapshot_json,note,actor_user_id,created_at,legacy_extra) VALUES(?,1,'reserve',-3,97,?,? ,?,NULL,?,NULL,'2026-11-18',?)",(ident,f'key{ident}',f'job{ident}',segment,'中文历史说明',extra))
    for ident, segment, extra in [(1,'A',b'\xfe\x00'),(2,'B',None),(800,'B',b'deleted')]:
        db.execute("INSERT INTO ledger_holds(id,user_id,billing_key,job_id,segment,amount,price_snapshot_json,status,settled_amount,released_amount,created_at,updated_at,settled_at,released_at,legacy_extra) VALUES(?,1,?,?,?,3,'{}','reserved',0,0,'2026-11-18','2026-11-18',NULL,NULL,?)",(ident,f'hold{ident}',f'job{ident}',segment,extra))
    db.execute('DELETE FROM ledger_entries WHERE id=900')
    db.execute('DELETE FROM ledger_holds WHERE id=800')
    db.commit()
    return db

def snapshot(db):
    result={'schema':db.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name").fetchall()}
    for table in ('ledger_entries','ledger_holds','sqlite_sequence','marker','audit'):
        result[table]=db.execute(f'SELECT * FROM {table} ORDER BY 1').fetchall()
    return result

def expanded(db):
    return all("'MOTION'" in db.execute("SELECT sql FROM sqlite_master WHERE name=?",(t,)).fetchone()[0] for t in ('ledger_entries','ledger_holds'))

def successful(db,before,label,next_ids=(901,801)):
    check(expanded(db),label+' 两张表均允许MOTION')
    after=snapshot(db)
    for table in ('ledger_entries','ledger_holds','sqlite_sequence','audit','marker'):
        check(after[table]==before[table],label+f' {table}逐列内容及序号保持不变')
    before_deps=sorted(r for r in before['schema'] if r[0] in ('index','trigger'))
    after_deps=sorted(r for r in after['schema'] if r[0] in ('index','trigger'))
    check(before_deps==after_deps,label+' 全部索引及触发器完整保留')
    check(not db.execute("SELECT name FROM sqlite_master WHERE name LIKE '%phase1_expand%'").fetchall(),label+' 无临时扩展对象遗留')
    db.execute('SAVEPOINT insert_probe')
    try:
        entry=db.execute("INSERT INTO ledger_entries(user_id,entry_type,amount,balance_after,billing_key,segment,note) VALUES(1,'reserve',-11,86,'motion-entry','MOTION','test')").lastrowid
        hold=db.execute("INSERT INTO ledger_holds(user_id,billing_key,segment,amount,price_snapshot_json,status) VALUES(1,'motion-hold','MOTION',11,'{}','reserved')").lastrowid
        check((entry,hold)==next_ids,label+' 自增起点与原始历史一致')
    finally:
        db.execute('ROLLBACK TO insert_probe');db.execute('RELEASE insert_probe')

def authorizer(point):
    def callback(action,arg1,arg2,*_rest):
        deny=(point=='entries_copy' and action==sqlite3.SQLITE_INSERT and arg1=='ledger_entries_phase1_expand') or (point=='holds_copy' and action==sqlite3.SQLITE_INSERT and arg1=='ledger_holds_phase1_expand') or (point=='holds_rename' and action==sqlite3.SQLITE_ALTER_TABLE and arg2=='ledger_holds_phase1_expand') or (point=='holds_index' and action==sqlite3.SQLITE_CREATE_INDEX and arg1=='idx_ledger_holds_job')
        return sqlite3.SQLITE_DENY if deny else sqlite3.SQLITE_OK
    return callback

with tempfile.TemporaryDirectory(prefix='ledger-migration-',dir=REPORT) as tmp:
    for outer in (False,True):
        for point in ('entries_copy','holds_copy','holds_rename','holds_index'):
            label=f'{"有" if outer else "无"}外层事务/{point}'
            path=Path(tmp)/(str(outer)+'-'+point+'.db')
            db=seed(path)
            committed=snapshot(db)
            check(not db.in_transaction,label+' 起点与真实init的自动提交状态一致')
            if outer:
                db.execute('BEGIN');db.execute("INSERT INTO marker VALUES('outer-owned')")
            before=snapshot(db)
            db.set_authorizer(authorizer(point))
            try:
                _migrate_motion_ledger_segments(db)
                raise AssertionError(label+' 未触发预期中断')
            except sqlite3.DatabaseError as exc:
                check('not authorized' in str(exc) or 'prohibited' in str(exc),label+' 注入故障准确抛出')
            finally: db.set_authorizer(None)
            check(snapshot(db)==before,label+' 失败后两表/索引/触发器/序号/外层数据完整回滚')
            check(db.in_transaction is outer,label+' 不意外提交或终止外层事务')
            if not outer: db.rollback()  # 管理复现相同的显式回滚后重启路径
            _migrate_motion_ledger_segments(db)
            check(db.in_transaction is outer,label+' 再运行成功后事务归属不变')
            successful(db,before,label+' 重试')
            migrated=snapshot(db)
            _migrate_motion_ledger_segments(db)
            check(snapshot(db)==migrated,label+' 成功后重复迁移幂等')
            if outer:
                with sqlite3.connect(path) as observer:
                    check(observer.execute('SELECT COUNT(*) FROM marker').fetchone()[0]==0 and not expanded(observer),label+' 第二连接确认外层尚未被提交')
                db.rollback()
                check(snapshot(db)==committed,label+' 调用方回滚可撤销成功迁移及外层写入')
                _migrate_motion_ledger_segments(db)
                successful(db,committed,label+' 外层回滚后再次运行')
            else:
                db.close();db=sqlite3.connect(path)
                check(expanded(db),label+' 重新打开数据库迁移已完整持久化')
            db.close()
    # 历史遗留未知扩展表不能静默删除或混入正式账本。
    for name in ('ledger_entries_phase1_expand','ledger_holds_phase1_expand'):
        path=Path(tmp)/(name+'.db');db=seed(path)
        db.execute(f'CREATE TABLE {name}(evidence TEXT)');db.execute(f'INSERT INTO {name} VALUES(?)',('未知独立历史数据',));db.commit()
        before=snapshot(db);unknown=db.execute(f'SELECT * FROM {name}').fetchall()
        for _ in range(2):
            try: _migrate_motion_ledger_segments(db);raise AssertionError('未知遗留应拒绝')
            except RuntimeError as exc:check(name in str(exc),'未知遗留准确指出对象 '+name)
            check(snapshot(db)==before and db.execute(f'SELECT * FROM {name}').fetchall()==unknown,'未知遗留和正式旧表内容完整保留 '+name)
        db.close()
    # 空表但曾有高位自增序号，也必须保留高水位。
    db=seed(Path(tmp)/'empty.db')
    db.execute('DELETE FROM ledger_entries');db.execute('DELETE FROM ledger_holds');db.commit();before=snapshot(db)
    _migrate_motion_ledger_segments(db);successful(db,before,'空账本')
    db.close()
    db=seed(Path(tmp)/'never-used.db')
    db.execute('DELETE FROM ledger_entries');db.execute('DELETE FROM ledger_holds')
    db.execute("DELETE FROM sqlite_sequence WHERE name IN ('ledger_entries','ledger_holds')");db.commit()
    before=snapshot(db)
    _migrate_motion_ledger_segments(db);successful(db,before,'从未使用过的空账本',next_ids=(1,1))
    db.close()
(REPORT/'ledger-migration-tests.json').write_text(json.dumps({'passed':len(checks),'checks':checks,'input':'报告目录内独立SQLite，退出删除；未打开生产库','faults':'SQLite authorizer真实禁止复制、第二表重命名、第二表索引建立'},ensure_ascii=False,indent=2))
print('账本迁移回归通过',len(checks))
