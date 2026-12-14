"""Real v2 state machine boundaries. Synthetic DBs only; no network/systemd."""
import base64,hashlib,importlib.util,json,os,shutil,sqlite3,sys,tempfile,time,unittest,uuid
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'scripts'))
from release_control import release_protection as h
from release_control import release_channel as w
from release_control import root_entry as r
import release_channel_client as client

class ProtectionFixture:
    def setUp(self):
        report=Path(os.environ.get('BILIUP_TEST_REPORT_DIR') or ROOT/'data/reports/release-control-fixtures');report.mkdir(parents=True,exist_ok=True)
        ep=patch.dict(os.environ,{'BILIUP_TEST_REPORT_DIR':str(report)});ep.start();self.addCleanup(ep.stop)
        self.tmp=Path(tempfile.mkdtemp(prefix='protection-',dir=report)).resolve()
        self.addCleanup(shutil.rmtree,self.tmp)
        test_mount = next(parent for parent in self.tmp.parents if parent.is_mount())
        self.ps=[]
        for k,v in {'ROOT':self.tmp/'control','RR':self.tmp/'releases-root','STATE':self.tmp/'state','DATA':self.tmp/'data','SQL_ROOT':self.tmp/'sql','FULL_ROOT':self.tmp/'full','POLICY':self.tmp/'control/policy.json','M5_CONFIG':self.tmp/'m5.json','UID':os.getuid(),'GID':os.getgid(),'MOUNT':str(test_mount)}.items():
            p=patch.object(h,k,v);p.start();self.ps.append(p)
        self.addCleanup(lambda:[p.stop() for p in reversed(self.ps)])
        for p in [h.ROOT,h.RR/'releases',h.STATE,h.DATA/'runtime',h.SQL_ROOT,h.FULL_ROOT]:p.mkdir(parents=True)
        self.q=self.plan()
        for name in ['expectedCurrent','releaseId']:
            p=h.RR/'releases'/self.q[name];p.mkdir();(p/'app.py').write_text(name)
        (h.RR/'current').symlink_to(h.RR/'releases'/self.q['expectedCurrent'])
        (h.STATE/self.q['requestId']).mkdir()
        for action in ['activate','rollback']:
            for kind in ['sqlite','full']:h.action_root(self.q,action,kind).mkdir()
        self.gate(True)
        c=sqlite3.connect(h.DATA/'app.db');c.executescript("CREATE TABLE jobs(id TEXT,status TEXT); CREATE TABLE motion_tasks(id TEXT,status TEXT,lease_expires_at REAL); CREATE TABLE payload(id INTEGER,value TEXT); INSERT INTO payload VALUES(1,'old');");c.commit();c.close()
    def plan(self):
        b=b'pass\n';sha=hashlib.sha256(b).hexdigest();files=[{'path':'web/src/example.js','oldSha256':sha,'sha256':sha,'bytes':len(b),'dataBase64':base64.b64encode(b).decode()}]
        return {'schema':h.SCHEMA,'requestId':str(uuid.uuid4()),'action':'activate','expectedCurrent':'release-before','releaseId':'release-after','protection':{'mode':'sqlite','change':'code'},'files':files,'manifestSha256':h.digest([{k:v for k,v in f.items() if k!='dataBase64'} for f in files])}
    def gate(self,b):h.atomic(h.DATA/'runtime/maintenance.json',{'enabled':b})
    def run_switch(self):
        h.prepare(self.q,'activate');h.binding_action(self.q,'activate','activate');h.binding_action(self.q,'activate','commit');self.gate(False)
        return h.verify_result(self.q,'activate',True)

class ProtectionTests(ProtectionFixture,unittest.TestCase):
    def test_A01_default_client_plan(self):
        f=self.q['files'][0];p=self.tmp/'manifest.json';p.write_text(json.dumps([{k:v for k,v in f.items() if k!='dataBase64'}]));src=self.tmp/'src';(src/'web/src').mkdir(parents=True);(src/f['path']).write_bytes(base64.b64decode(f['dataBase64']))
        with patch.object(client,'ROOT',src):out=client.build_plan(p,src,'release-before','release-after')
        self.assertEqual(out['protection'],{'mode':'sqlite','change':'code'})
    def test_A02_v1_plan_unchanged(self):
        q={k:v for k,v in self.q.items() if k not in ('action','protection')};q['schema']=client.WIRE_SCHEMA;raw=client.canonical(q);client.validate_plan(q);self.assertEqual(raw,client.canonical(q))
    def test_A03_bad_mode_fields(self):
        for v in [{'mode':'skip','change':'code'},{'mode':'sqlite','change':'code','extra':1}]:
            with self.assertRaises(RuntimeError):h.validate_protection(v)
    def test_A04_plan_and_receipt_binding(self):
        h.prepare(self.q,'activate');q={**self.q,'protection':{'mode':'full','change':'code'}}
        with self.assertRaisesRegex(RuntimeError,'IDENTITY'):h.load_journal(q,'activate')
        q={k:v for k,v in self.q.items() if k!='action'}
        receipt={'schema':client.RECEIPT_SCHEMA,'requestId':q['requestId'],'action':'activate','manifestSha256':q['manifestSha256'],'status':'activated','supervisorVerified':True,'unit':'bili-release-'+q['requestId']+'-activate.service','invocationId':'a'*32,'bootId':str(uuid.uuid4()),'protectionProof':{'mode':'full','planSha256':client.sha(client.canonical(q)),'journalSha256':'b'*64,'snapshotSha256':'c'*64,'action':'activate'}}
        with self.assertRaisesRegex(client.ChannelError,'PROTECTION_RECEIPT'):client.validate_receipt(json.dumps(receipt).encode(),q,'activate')
    def test_A05_migration_requires_full(self):
        with self.assertRaisesRegex(RuntimeError,'MIGRATION'):h.validate_protection({'mode':'sqlite','change':'migration'})
        q=self.plan();q['files'][0].update(path='server/app/core/database.py',oldSha256='b'*64)
        with self.assertRaisesRegex(RuntimeError,'STARTUP'):h.check_plan(q)
    def test_A06_wal_backup(self):
        c=sqlite3.connect(h.DATA/'app.db');c.execute('PRAGMA journal_mode=WAL');c.execute("UPDATE payload SET value='wal-new'");c.commit()
        s=h.sqlite_snapshot(h.DATA/'app.db',h.action_root(self.q,'activate')/'app.db',h.identity(self.q,'activate'))
        with sqlite3.connect(h.action_root(self.q,'activate')/'app.db') as d:self.assertEqual(d.execute('SELECT value FROM payload').fetchone()[0],'wal-new')
        c.close();self.assertEqual(s['integrity'],'ok')
    def test_A07_corrupt_source(self):
        (h.DATA/'app.db').write_bytes(b'broken')
        with self.assertRaises(sqlite3.DatabaseError):h.prepare(self.q,'activate')
        self.assertEqual((h.RR/'current').resolve().name,'release-before')
    def test_A07_backup_interrupt_and_integrity_failure(self):
        for failure in (InterruptedError('interrupted'),OSError(28,'full disk')):
            q=self.plan();(h.STATE/q['requestId']).mkdir();h.action_root(q,'activate').mkdir()
            with patch.object(h,'sqlite_snapshot',side_effect=failure),self.assertRaises(type(failure)):h.prepare(q,'activate')
            self.assertEqual(h.load_journal(q,'activate')['phase'],'prepared')
        with patch.object(h,'integrity',side_effect=RuntimeError('SQLITE_INTEGRITY')),self.assertRaisesRegex(RuntimeError,'INTEGRITY'):h.prepare(self.q,'activate')
        self.assertEqual((h.RR/'current').resolve().name,'release-before')
    def test_A08_paths_and_owner(self):
        t=h.action_root(self.q,'activate')/'app.db';t.symlink_to(h.DATA/'app.db')
        with self.assertRaises(RuntimeError):h.sqlite_snapshot(h.DATA/'app.db',t,{})
        with self.assertRaises(RuntimeError):h.sqlite_snapshot(h.DATA/'app.db',h.DATA/'app.db',{})
        with self.assertRaises(RuntimeError):h.plain_path(h.DATA/'app.db',os.getuid()+1)
    def test_A09_writers(self):
        c=sqlite3.connect(h.DATA/'app.db');c.execute("INSERT INTO motion_tasks VALUES('x','leased',?)",(time.time()+120,));c.commit();c.close()
        with self.assertRaisesRegex(RuntimeError,'DRAINED'):h.prepare(self.q,'activate')
        self.gate(False)
        with self.assertRaisesRegex(RuntimeError,'MAINTENANCE'):h.prepare(self.q,'activate')
    def test_A10_snapshot_tamper(self):
        h.prepare(self.q,'activate');p=h.action_root(self.q,'activate')/'app.db';c=sqlite3.connect(p);c.execute("UPDATE payload SET value='tampered'");c.commit();c.close()
        with self.assertRaisesRegex(RuntimeError,'SNAPSHOT_CHANGED'):h.binding_action(self.q,'activate','activate')
    def test_A10_same_bytes_replaced_inode(self):
        h.prepare(self.q,'activate');p=h.action_root(self.q,'activate')/'app.db';other=p.with_name('other');other.write_bytes(p.read_bytes());os.replace(other,p)
        with self.assertRaisesRegex(RuntimeError,'SNAPSHOT_CHANGED'):h.binding_action(self.q,'activate','activate')
    def test_A11_normal_no_restic(self):
        sentinel=self.tmp/'legacy-index';sentinel.write_bytes(b'94')
        with patch.object(subprocess_stub := h.subprocess,'run',side_effect=AssertionError('no external commands in sqlite helper')):proof=self.run_switch()
        self.assertEqual(sentinel.read_bytes(),b'94');self.assertEqual(proof['mode'],'sqlite')
    def test_A12_failed_new_service_rollback(self):
        before=(h.DATA/'app.db').read_bytes();h.prepare(self.q,'activate');h.binding_action(self.q,'activate','activate');h.binding_action(self.q,'activate','rollback');self.gate(False)
        h.verify_result(self.q,'activate',False);self.assertEqual(before,(h.DATA/'app.db').read_bytes())
    def test_A13_unknown_rollback_keeps_failure(self):
        h.prepare(self.q,'activate');h.binding_action(self.q,'activate','activate')
        with self.assertRaises(RuntimeError):h.verify_result(self.q,'activate',False)
        info={'MainPID':'1','ActiveState':'active','SubState':'running','LoadState':'loaded'}
        self.assertFalse(r.terminal('bili-release-x',info))
    def test_A14_durable_transition_replay(self):
        a=h.prepare(self.q,'activate');p=h.action_root(self.q,'activate')/'app.db';before=h.file_pin(p)
        self.assertEqual(a,h.prepare(self.q,'activate'))
        orig=h.save_phase
        def crash(q,action,record,phase):
            if phase=='switched':raise InterruptedError('after replace')
            return orig(q,action,record,phase)
        with patch.object(h,'save_phase',side_effect=crash):
            with self.assertRaises(InterruptedError):h.binding_action(self.q,'activate','activate')
        self.assertEqual(h.load_journal(self.q,'activate')['phase'],'switching')
        h.binding_action(self.q,'activate','activate');h.binding_action(self.q,'activate','commit');h.binding_action(self.q,'activate','commit');self.assertEqual(h.file_pin(p),before)
    def test_A14_resume_after_snapshot_before_ready(self):
        original=h.save_phase
        with patch.object(h,'save_phase',side_effect=InterruptedError('before ready')):
            with self.assertRaises(InterruptedError):h.prepare(self.q,'activate')
        p=h.action_root(self.q,'activate')/'app.db';before=h.file_pin(p)
        h.prepare(self.q,'activate');self.assertEqual(h.file_pin(p),before)
        self.assertEqual(h.load_journal(self.q,'activate')['phase'],'snapshot-ready')
    def test_A15_explicit_rollback(self):
        self.run_switch();self.gate(True);q={**self.q,'action':'rollback'};h.prepare(q,'rollback');h.binding_action(q,'rollback','activate');h.binding_action(q,'rollback','commit');self.gate(False);h.verify_result(q,'rollback',True)
        self.assertEqual((h.RR/'current').resolve().name,'release-before')
    def test_A16_pin_mismatch(self):
        p=self.tmp/'module.py';p.write_text('raise AssertionError("must not execute")')
        with self.assertRaises(w.Refused):w.load_module('bad',p,'0'*64)
    def test_A19_rotation_latest_five(self):
        entries={str(i):{'createdAt':i,'settled':True,'protected':False} for i in range(6)}
        self.assertEqual(h.rotation_plan(entries,5),['0'])
    def test_A20_unregistered_and_symlink(self):
        e={str(i):{'createdAt':i,'settled':True,'protected':False} for i in range(6)}
        # Rotation planner only receives registered entries; an unknown file is not a candidate.
        (h.SQL_ROOT/'unknown.db').write_bytes(b'keep');h.rotation_plan(e,5);self.assertTrue((h.SQL_ROOT/'unknown.db').exists())
        link=self.tmp/'link';link.symlink_to(h.SQL_ROOT)
        with self.assertRaises(RuntimeError):h.plain_path(link/'unknown.db')
    def test_A21_protected_overflow(self):
        e={str(i):{'createdAt':i,'settled':True,'protected':True} for i in range(6)}
        with self.assertRaisesRegex(RuntimeError,'OVERFLOW'):h.rotation_plan(e,5)
    def test_A22_legacy_integrity(self):
        h.integrity(h.DATA/'app.db');(self.tmp/'bad.db').write_bytes(b'bad')
        with self.assertRaises(sqlite3.DatabaseError):h.integrity(self.tmp/'bad.db')
    def test_A25_full_rotation_count(self):
        e={str(i):{'createdAt':i,'settled':True,'protected':False} for i in range(3)}
        self.assertEqual(h.rotation_plan(e,2),['0']);e['0']['protected']=True
        with self.assertRaises(RuntimeError):h.rotation_plan(e,2)
    def test_full_registry_accepts_third_checkpoint_size(self):
        registry = h.FULL_ROOT / 'registry.json'
        previous = {'entries': {'first': {}, 'second': {}}, 'retired': []}
        updated = {'entries': {**previous['entries'], 'third': {'files': ''}}, 'retired': []}
        updated['entries']['third']['files'] = 'x' * (5_745_075 - len(h.canonical(updated)))

        with self.subTest(operation='atomic write'):
            h.atomic(registry, previous)
            previous_inode = registry.stat().st_ino
            h.atomic(registry, updated)
            self.assertGreater(registry.stat().st_size, 4 * h.M)
            self.assertNotEqual(registry.stat().st_ino, previous_inode)
            self.assertFalse(registry.with_suffix('.json.next').exists())

        with self.subTest(operation='read'):
            # Exercise the reader on old code even when the writer rejects the update.
            if registry.stat().st_size <= 4 * h.M:
                registry.write_bytes(h.canonical(updated))
            self.assertEqual(h.read(registry, os.getuid()), updated)

    def test_other_json_files_keep_the_default_size_limit(self):
        oversized = {'payload': 'x' * (4 * h.M)}
        raw = h.canonical(oversized)
        paths = (
            h.SQL_ROOT / 'registry.json',
            self.tmp / 'registry.json',
            h.action_root(self.q, 'activate', 'full') / 'registry.json',
            h.FULL_ROOT / 'retirement.json',
        )
        for path in paths:
            with self.subTest(path=path.relative_to(self.tmp)):
                h.atomic(path, {})
                with self.assertRaisesRegex(RuntimeError, '^PROTECTION_JSON_SIZE$'):
                    h.atomic(path, oversized)
                self.assertEqual(h.read(path), {})
                self.assertFalse(path.with_suffix('.json.next').exists())
                path.write_bytes(raw)
                with self.assertRaisesRegex(RuntimeError, '^PROTECTION_JSON_SIZE$'):
                    h.read(path)

    def test_full_registry_still_rejects_excessive_size(self):
        registry = h.FULL_ROOT / 'registry.json'
        initial = {'entries': {}, 'retired': []}
        h.atomic(registry, initial)
        oversized = {'entries': {'checkpoint': {'files': ''}}, 'retired': []}
        size = 8 * h.M + 1
        oversized['entries']['checkpoint']['files'] = 'x' * (size - len(h.canonical(oversized)))
        with self.assertRaisesRegex(RuntimeError, '^PROTECTION_JSON_SIZE$'):
            h.atomic(registry, oversized)
        self.assertEqual(h.read(registry), initial)
        self.assertFalse(registry.with_suffix('.json.next').exists())

        with registry.open('r+b') as handle:
            handle.truncate(size)
        with self.assertRaisesRegex(RuntimeError, '^PROTECTION_JSON_SIZE$'):
            h.read(registry)

    def test_A28_shared_lock_exclusion(self):
        (h.ROOT/'protection.lock').touch()
        with h.repository_lock(None):
            with self.assertRaises(BlockingIOError):
                with h.repository_lock(None):pass
    def test_A29_second_release(self):
        self.run_switch();self.gate(True);q=self.plan();q.update(expectedCurrent='release-after',releaseId='release-third');(h.RR/'releases'/q['releaseId']).mkdir();(h.RR/'releases'/q['releaseId']/'app.py').write_text('third');(h.STATE/q['requestId']).mkdir();h.action_root(q,'activate').mkdir()
        h.prepare(q,'activate');h.binding_action(q,'activate','activate');h.binding_action(q,'activate','commit');self.gate(False);h.verify_result(q,'activate',True)

if __name__=='__main__':unittest.main()
