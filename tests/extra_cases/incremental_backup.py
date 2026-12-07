#!/usr/bin/env python3
"""备份治理隔离实跑：真实 restic、SQLite WAL、迁移和失败路径，不读现役数据。"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import shlex
import signal
import time
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
REPORT = Path(os.environ['BILIUP_TEST_REPORT_DIR'])


class IncrementalBackupTest(unittest.TestCase):
    def setUp(self):
        (REPORT / 'runtime').mkdir(parents=True, exist_ok=True)
        self.base = Path(tempfile.mkdtemp(prefix='engine.', dir=REPORT / 'runtime'))
        self.data = self.base / 'data'; self.config = self.base / 'config'
        self.refs = self.base / 'refs'; self.repo = self.base / 'repo'
        self.data.mkdir(); self.config.mkdir()
        self.password = self.base / 'password'; self.password.write_text('isolated-only-test-password\n'); self.password.chmod(0o600)
        self.env = dict(os.environ, RESTIC_PASSWORD_FILE=str(self.password), BILI_RESTIC_REPOSITORY=str(self.repo))
        self.restic = os.environ.get('BILI_RESTIC_BIN', 'restic')
        self.restic_run('init')
        for name in ('app.db', 'llm_calls.db'):
            with sqlite3.connect(self.data / name) as db:
                db.execute('CREATE TABLE probe(id INTEGER PRIMARY KEY, body TEXT)')
                db.execute("INSERT INTO probe(body) VALUES('first')")
        (self.data / 'library/deep/nested').mkdir(parents=True)
        (self.data / 'library/deep/nested/large.bin').write_bytes(os.urandom(12 * 1024 * 1024))
        (self.data / 'library/empty').mkdir()
        (self.config / 'batch.json').write_text('{"batch": 2}')
        (self.config / 'llm.json').write_text('{"api_key":"must-be-excluded"}')
        self.record = []

    def tearDown(self):
        shutil.rmtree(self.base)

    def restic_run(self, *args):
        return subprocess.run([self.restic, '-r', str(self.repo), *args], env=self.env, text=True, capture_output=True, check=True)

    def engine(self, *args, success=True, env=None):
        result = subprocess.run(['python3', str(ROOT / 'scripts/restic_backup.py'), *map(str, args)], env=env or self.env, text=True, capture_output=True)
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def backup(self, name, **kwargs):
        return self.engine('backup', '--source-dir', self.data, '--config-dir', self.config, '--backup-root', self.refs, '--name', name, **kwargs)

    def restore(self, name, folder):
        self.engine('restore', '--backup-dir', self.refs / name, '--restore-dir', folder)
        return folder

    def repo_bytes(self):
        return sum(p.stat().st_size for p in self.repo.rglob('*') if p.is_file())

    def test_real_incremental_wal_and_historical_restores(self):
        # WAL仍由活跃连接持有；在线backup必须包含已提交的新行。
        writer = sqlite3.connect(self.data / 'app.db'); writer.execute('PRAGMA journal_mode=WAL')
        writer.execute("INSERT INTO probe(body) VALUES('in-wal')"); writer.commit()
        self.assertTrue((self.data / 'app.db-wal').exists())
        self.backup('baseline'); size1 = self.repo_bytes()
        self.backup('unchanged'); size2 = self.repo_bytes()
        blob = self.data / 'library/deep/nested/large.bin'
        with blob.open('r+b') as f: f.seek(6 * 1024 * 1024); f.write(b'one-small-change')
        writer.execute("UPDATE probe SET body='changed' WHERE id=1"); writer.commit()
        self.backup('modified'); size3 = self.repo_bytes()
        writer.close()
        self.assertLess(size2 - size1, size1 * .05, '相同内容再次写入了完整大文件')
        self.assertLess(size3 - size2, size1 * .6, '小改动没有块级去重收益')
        first = self.restore('baseline', self.base / 'restore-first')
        changed = self.restore('modified', self.base / 'restore-changed')
        with sqlite3.connect(first / 'data/app.db') as db:
            self.assertEqual(db.execute('SELECT body FROM probe ORDER BY id').fetchall(), [('first',), ('in-wal',)])
        with sqlite3.connect(changed / 'data/app.db') as db:
            self.assertEqual(db.execute('SELECT body FROM probe ORDER BY id').fetchall(), [('changed',), ('in-wal',)])
        self.assertFalse((first / 'config/llm.json').exists())
        self.assertNotEqual(hashlib.sha256((first / 'artifacts/library/deep/nested/large.bin').read_bytes()).digest(), hashlib.sha256(blob.read_bytes()).digest())
        self.assertEqual(hashlib.sha256((changed / 'artifacts/library/deep/nested/large.bin').read_bytes()).digest(), hashlib.sha256(blob.read_bytes()).digest())
        self.engine('restore', '--backup-dir', self.refs / 'baseline')
        self.engine('check')
        (REPORT / 'incremental-bytes.json').write_text(json.dumps({'source': 'isolated random 12MiB + two SQLite files', 'first_repository_bytes':size1,'unchanged_added_bytes':size2-size1,'small_change_added_bytes':size3-size2}, indent=2)+'\n')

    def test_failure_markers_existing_targets_and_symlink(self):
        self.backup('one'); original = (self.refs / 'one/.complete.json').read_bytes()
        self.backup('one', success=False)
        self.assertEqual((self.refs / 'one/.complete.json').read_bytes(), original)
        self.engine('restore', '--backup-dir', self.refs / 'one', '--restore-dir', self.data, success=False)
        (self.data / 'llm_calls.db').unlink()
        self.backup('missing', success=False); self.assertFalse((self.refs / 'missing/.complete.json').exists())
        with sqlite3.connect(self.data / 'llm_calls.db') as db: db.execute('create table probe(id int)')
        (self.data / 'library/escape').symlink_to(self.password)
        self.backup('symlink', success=False); self.assertFalse((self.refs / 'symlink/.complete.json').exists())
        (self.data / 'library/escape').unlink()
        self.password.chmod(0o644); self.backup('bad-password-mode', success=False)
        self.password.chmod(0o600)
        self.engine('backup', '--source-dir', self.data, '--config-dir', self.config, '--backup-root', self.refs, '--name','dry','--dry-run')
        self.assertFalse((self.refs / 'dry').exists())

    def test_legacy_migration_extra_files_and_daily_single_database(self):
        legacy = self.base / 'legacy'; (legacy / 'databases').mkdir(parents=True); (legacy / 'artifacts/library').mkdir(parents=True); (legacy / 'config').mkdir()
        for name in ('app.db','llm_calls.db'): shutil.copy2(self.data / name, legacy / 'databases' / name)
        (legacy / 'artifacts/library/original.txt').write_text('original\n')
        files = [{'path':p.relative_to(legacy).as_posix(),'bytes':p.stat().st_size,'sha256':hashlib.sha256(p.read_bytes()).hexdigest()} for p in legacy.rglob('*') if p.is_file()]
        (legacy / 'manifest.json').write_text(json.dumps({'format':'biliup-recovery-set-v1','created_at':'2026-09-01T12:00:00+00:00','files':files}))
        (legacy / '.complete.json').write_text('{"status":"complete"}')
        (legacy / 'unlisted-original.txt').write_text('must not vanish')
        self.engine('import', '--legacy-dir', legacy, '--backup-root', self.refs,'--name','imported')
        restored = self.restore('imported', self.base / 'import-restore')
        self.assertEqual((restored / 'payload/legacy/unlisted-original.txt').read_bytes(), (legacy / 'unlisted-original.txt').read_bytes())
        self.assertEqual((restored / 'payload/legacy/manifest.json').read_bytes(), (legacy / 'manifest.json').read_bytes())
        self.assertTrue((legacy / 'databases/app.db').exists(), '导入不应自行删除原集')
        self.engine('import','--legacy-file',self.data / 'app.db','--backup-root',self.refs,'--name','daily-import','--kind','daily')
        daily = self.restore('daily-import', self.base / 'daily-restore')
        with sqlite3.connect(daily / 'data/app.db') as db: self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
        self.assertFalse((daily / 'data/llm_calls.db').exists(), '历史单库不能伪造为双库恢复集')
        (legacy / 'artifacts/library/original.txt').write_text('corrupt')
        self.engine('import','--legacy-dir',legacy,'--backup-root',self.refs,'--name','bad-import', success=False)
        self.assertFalse((self.refs / 'bad-import/.complete.json').exists())

    def test_empty_artifacts_and_config(self):
        shutil.rmtree(self.data / 'library'); shutil.rmtree(self.config); self.config.mkdir()
        self.backup('empty')
        restored = self.restore('empty', self.base / 'empty-restored')
        for name in ('app.db','llm_calls.db'):
            with sqlite3.connect(restored / 'data' / name) as db: self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')

    def test_directory_state_changes_and_offline_without_references(self):
        self.backup('directory-before')
        # 此阶段只改变空目录，文件字节/路径/config完全不变。
        (self.data/'library/new-empty').mkdir()
        self.backup('directory-added')
        first=json.loads((self.refs/'directory-before/snapshot.json').read_text())
        second=json.loads((self.refs/'directory-added/snapshot.json').read_text())
        self.assertNotEqual(first['snapshot_id'],second['snapshot_id'], '仅空目录变化必须进入备份状态')
        (self.data/'library/new-empty').rmdir()
        self.backup('directory-deleted')
        added=self.restore('directory-added',self.base/'added-restored')
        deleted=self.restore('directory-deleted',self.base/'deleted-restored')
        self.assertTrue((added/'artifacts/library/new-empty').is_dir())
        self.assertFalse((deleted/'artifacts/library/new-empty').exists())
        self.engine('restore','--snapshot-id',second['snapshot_id'],'--restore-dir',self.base/'no-ref-restored')
        self.assertTrue((self.base/'no-ref-restored/data/app.db').exists())
        # 再单独验证非空资料新增、删除及配置删除。
        (self.data/'library/new-item.txt').write_text('new original article')
        (self.config/'batch.json').unlink()
        self.backup('file-added')
        (self.data/'library/new-item.txt').unlink()
        self.backup('file-deleted')
        added_file=self.restore('file-added',self.base/'file-added-restored')
        deleted_file=self.restore('file-deleted',self.base/'file-deleted-restored')
        self.assertEqual((added_file/'artifacts/library/new-item.txt').read_text(),'new original article')
        self.assertFalse((deleted_file/'artifacts/library/new-item.txt').exists())
        self.assertFalse((added_file/'config/batch.json').exists())

    def test_crash_retry_and_exclusive_repository_lock(self):
        lockfile=self.repo.parent/('.'+self.repo.name+'.biliup.lock')
        with lockfile.open('a') as held:
            fcntl.flock(held,fcntl.LOCK_EX)
            self.backup('locked',success=False)
            self.assertFalse((self.refs/'locked/.complete.json').exists())
        wrapper=self.base/'pause-restic'
        wrapper.write_text('#!/usr/bin/env python3\nimport os,sys,time\nfrom pathlib import Path\nif "backup" in sys.argv and not Path(os.environ["TEST_PAUSED"]).exists():\n Path(os.environ["TEST_PAUSED"]).write_text("paused")\n time.sleep(30)\nos.execv(os.environ["TEST_REAL_RESTIC"],[os.environ["TEST_REAL_RESTIC"],*sys.argv[1:]])\n')
        wrapper.chmod(0o700)
        marker=self.base/'paused'
        env=dict(self.env,BILI_RESTIC_BIN=str(wrapper),TEST_PAUSED=str(marker),TEST_REAL_RESTIC=self.restic)
        process=subprocess.Popen(['python3',str(ROOT/'scripts/restic_backup.py'),'backup','--source-dir',str(self.data),'--config-dir',str(self.config),'--backup-root',str(self.refs),'--name','interrupted'],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
        deadline=time.monotonic()+10
        while not marker.exists() and time.monotonic()<deadline: time.sleep(.05)
        self.assertTrue(marker.exists(),'未进入目标中断环节')
        os.killpg(process.pid,signal.SIGKILL); process.communicate(timeout=5)
        self.assertFalse((self.refs/'interrupted/.complete.json').exists())
        self.backup('interrupted')
        self.restore('interrupted',self.base/'retry-restored')
        self.engine('check')

    def test_five_distinct_daily_states_and_pinned_history(self):
        # 用小型库减少保留策略验收的读写，不改变文件状态边界。
        shutil.rmtree(self.data/'library')
        legacy=self.base/'legacy-one';(legacy/'databases').mkdir(parents=True)
        for db in ('app.db','llm_calls.db'):shutil.copy2(self.data/db,legacy/'databases'/db)
        self.engine('import','--legacy-dir',legacy,'--backup-root',self.refs,'--name','pinned-history','--kind','release')
        for i in range(6):
            with sqlite3.connect(self.data/'app.db') as db: db.execute('UPDATE probe SET body=?',('state-'+str(i),))
            self.backup('state-'+str(i))
            if i==0:self.backup('state-0-same')
        snapshots=json.loads(self.engine('list').stdout)
        daily=[x for x in snapshots if 'daily' in x.get('tags',[]) and 'pinned' not in x.get('tags',[])]
        self.assertEqual(len(daily),5)
        self.assertFalse((self.refs/'state-0/.complete.json').exists())
        self.assertFalse((self.refs/'state-0-same/.complete.json').exists())
        self.assertTrue((self.refs/'pinned-history/.complete.json').exists())
        self.restore('pinned-history',self.base/'pinned-restored')
        self.engine('prune')
        self.restore('state-5',self.base/'retained-restored')

    def test_wrong_password_and_corrupt_repository_never_complete_restore(self):
        shutil.rmtree(self.data/'library')
        self.backup('safe')
        wrong=self.base/'wrong-password';wrong.write_text('incorrect-isolated-password');wrong.chmod(0o600)
        self.engine('restore','--backup-dir',self.refs/'safe','--restore-dir',self.base/'wrong-restored',env=dict(self.env,RESTIC_PASSWORD_FILE=str(wrong)),success=False)
        self.assertFalse((self.base/'wrong-restored').exists())
        pack=next(p for p in (self.repo/'data').rglob('*') if p.is_file())
        pack.chmod(0o600) # 故障注入：restic正常把已写pack设为只读。
        with pack.open('r+b') as stream:
            stream.seek(128);value=stream.read(1);stream.seek(128);stream.write(bytes([value[0]^0xff]))
        self.engine('check',success=False)
        self.engine('restore','--backup-dir',self.refs/'safe','--restore-dir',self.base/'corrupt-restored',success=False)
        self.assertFalse((self.base/'corrupt-restored').exists())

    def test_live_capture_changes_are_not_accepted_as_complete(self):
        code = '''
import importlib.util,sys,sqlite3,os
from pathlib import Path
spec=importlib.util.spec_from_file_location('engine',sys.argv[1]);engine=importlib.util.module_from_spec(spec);spec.loader.exec_module(engine)
original=engine.snapshot_db
writers=[]
source=Path(sys.argv[2])
def capture_with_change(db,target):
 original(db,target)
 if db.name=='app.db':
  if os.environ['TEST_CAPTURE_MODE'] in ('app-database','llm-database'):
   name='app.db' if os.environ['TEST_CAPTURE_MODE']=='app-database' else 'llm_calls.db'
   connection=sqlite3.connect(source/name);writers.append(connection)
   connection.execute('PRAGMA journal_mode=WAL')
   connection.execute("INSERT INTO probe(body) VALUES('during-capture')");connection.commit()
  elif os.environ['TEST_CAPTURE_MODE']=='artifact':
   (source/'library/deep/nested/large.bin').unlink(missing_ok=True)
  else:
   Path(sys.argv[sys.argv.index('--config-dir')+1],'batch.json').write_text('changed during capture')
engine.snapshot_db=capture_with_change
sys.argv=['engine','backup','--source-dir',sys.argv[2],'--config-dir',sys.argv[3],'--backup-root',sys.argv[4],'--name','unstable']
raise SystemExit(engine.main())
'''
        for mode in ('app-database','llm-database','artifact','config'):
            result=subprocess.run(['python3','-c',code,str(ROOT/'scripts/restic_backup.py'),str(self.data),str(self.config),str(self.refs)],env=dict(self.env,TEST_CAPTURE_MODE=mode),capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0,result.stdout+result.stderr)
            self.assertFalse((self.refs/'unstable/.complete.json').exists())
            self.assertIn('错误：',result.stderr)
        # 实际变更后稳定的新捕获可以成功，失败不能损坏仓库。
        self.backup('stable-after-change');self.restore('stable-after-change',self.base/'stable-restored')
        self.engine('check')

    def test_readonly_sender_and_ssd2_launch_guard(self):
        self.backup('external')
        sender = ROOT / 'scripts/backup_repo_readonly.py'
        binroot = self.base / 'bin'
        binroot.mkdir()
        marker = self.base / 'rsync-arguments'
        rsync = binroot / 'rsync'
        rsync.write_text('#!/bin/sh\nprintf "%s\\n" "$@" >"$TEST_SENDER_ARGS"\n')
        rsync.chmod(0o700)
        env = dict(self.env, TEST_SENDER_ARGS=str(marker))
        locked_repo = shlex.quote(str(self.repo))
        command = [sys.executable, str(sender), '--repository', str(self.repo),
                   '--rsync-bin', str(rsync)]
        valid = subprocess.run(
            command, env=dict(env, SSH_ORIGINAL_COMMAND=f'rsync --server --sender -logDtpr . {locked_repo}'),
            capture_output=True, text=True,
        )
        self.assertEqual(valid.returncode, 0, valid.stderr)
        self.assertEqual(marker.read_text().splitlines()[-1], str(self.repo))
        marker.unlink()
        for remote in (
            'sh -c id',
            f'rsync --server -logDtpr . {locked_repo}',
            'rsync --server --sender -logDtpr . /etc',
            f'rsync --server --sender --remove-source-files . {locked_repo}',
        ):
            result = subprocess.run(
                command, env=dict(env, SSH_ORIGINAL_COMMAND=remote),
                capture_output=True, text=True,
            )
            self.assertNotEqual(result.returncode, 0, remote)
            self.assertFalse(marker.exists())

        ssh = binroot / 'ssh'
        ssh.write_text('#!/bin/sh\nprintf called >"$TEST_SENDER_ARGS"\n')
        ssh.chmod(0o700)
        # The current launchd entry requires an explicit bound configuration; older
        # overrides by themselves must stop before contacting a backup source.
        env.update(PATH=str(binroot) + os.pathsep + env['PATH'],
                   BILI_SSD2_MOUNT=str(self.base), BILI_RESTIC_COPY_ROOT=str(self.base / 'copies'))
        refusal = subprocess.run(
            ['bash', str(ROOT / 'scripts/backup_repo_to_ssd2.sh')], env=env,
            capture_output=True, text=True,
        )
        self.assertNotEqual(refusal.returncode, 0, refusal.stdout + refusal.stderr)
        self.assertIn('configuration refused', refusal.stderr)
        self.assertFalse(marker.exists())
        self.assertFalse((self.base / 'copies').exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)
