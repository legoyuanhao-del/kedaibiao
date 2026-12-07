#!/usr/bin/env python3
"""独立 SQLite 账本合同；不代表 HTTP 生成链通过，不调用模型、不配置生产价格。"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "server"))
REPORT_ROOT = Path(os.environ['BILIUP_TEST_REPORT_DIR'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime', type=Path, required=True, help='C 掌管的本轮私密目录')
    args = parser.parse_args()
    runtime = args.runtime.resolve(strict=True)
    if not runtime.is_dir() or runtime.stat().st_mode & 0o077:
        parser.error('runtime 必须是现存私密目录（700）')
    if runtime != REPORT_ROOT.resolve():
        parser.error('runtime 必须是测试入口创建的隔离目录')
    target = runtime / 'ledger-contract.db'
    # mode=rwc 会误开已有库；独占创建可保证没有用户账本被复制或修改。
    with target.open('xb'):
        pass
    target.chmod(0o600)
    from app.core.database import SCHEMA
    from app.services import credit_ledger as ledger
    conn = sqlite3.connect(target)
    conn.row_factory = sqlite3.Row
    results = []
    def check(ok, name):
        results.append({'case': name, 'status': 'PASS' if ok else 'FAIL'})
        if not ok:
            raise AssertionError(name)
    try:
        conn.executescript(SCHEMA)
        conn.executemany('INSERT INTO users(id,credits) VALUES (?,?)', [(1,0),(2,77)])
        conn.commit()
        ledger.migrate_opening_balances(conn)
        ledger.grant_signup_bonus(conn, user_id=1)
        ledger.grant_signup_bonus(conn, user_id=1)
        check(ledger.reconcile_user(conn,1)['available_credits'] == 300, '验证赠分重复回调仅300')
        # 快照只属于测试夹具，绝不写环境变量或生产配置。
        def reserve(key, segment, amount):
            return ledger.reserve_hold(conn,user_id=1,billing_key=key,job_id=key.split(':')[0],segment=segment,
                duration_seconds=None,price_snapshot={'segment':segment,'amount':amount,'pricing_version':'test-only','non_knowledge_amount':0})
        reserve('single:A','A',7)
        check(reserve('single:A','A',7)['reused'], '单项缺项重复点击只预占一次')
        ledger.settle_hold(conn,billing_key='single:A')
        check(ledger.settle_hold(conn,billing_key='single:A')['reused'], '成功结算回调幂等')
        reserve('double:A','A',7)
        reserve('double:B','B',11)
        ledger.settle_hold(conn,billing_key='double:A')
        ledger.release_hold(conn,billing_key='double:B',reason='测试部分失败')
        check(ledger.release_hold(conn,billing_key='double:B',reason='重复失败')['reused'], '双项部分失败只退款失败项且幂等')
        reserve('motion:MOTION','MOTION',13)
        ledger.release_hold(conn,billing_key='motion:MOTION',reason='测试无法制作')
        check(ledger.reconcile_user(conn,1)['available_credits'] == 286, '单项成功双项部分成功动画退回最终余额')
        check(ledger.reconcile_user(conn,2)['available_credits'] == 77, '账号B余额不受账号A影响')
        check(all(ledger.reconcile_user(conn,i)['ok'] for i in (1,2)), '可用余额等于实际流水和')
        try:
            ledger.reserve_hold(conn,user_id=2,billing_key='single:A',job_id='single',segment='A',duration_seconds=None,
                price_snapshot={'segment':'A','amount':7})
        except ledger.LedgerError:
            check(True,'另一个账号不能复用既有计费键')
        else:
            check(False,'另一个账号不能复用既有计费键')
        results.append({'case':'已有结果0收费及单双项缺项判断','status':'NOT_RUN','reason':'账本不判定产物是否存在；需C真实HTTP/worker验收'})
    finally:
        conn.close()
        REPORT_ROOT.mkdir(parents=True,exist_ok=True)
        (REPORT_ROOT/'ledger-contract.json').write_text(json.dumps({'scope':'SQLite contract only','results':results},ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'passed':sum(x['status']=='PASS' for x in results),'not_run':sum(x['status']=='NOT_RUN' for x in results)},ensure_ascii=False))


if __name__ == '__main__':
    main()
