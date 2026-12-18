"""Full protection uses the real M5 pipeline, with a complete synthetic schema."""
import os,sys,json,sqlite3,shutil
from contextlib import closing
from unittest.mock import patch
from pathlib import Path
import unittest
from test_protection import ProtectionFixture,ROOT,h,w

class FullAndRetentionTests(ProtectionFixture,unittest.TestCase):
    def full_source(self):
        sys.path.insert(0,str(ROOT/'tests/sync'))
        import fixture_base as f, baseline, datalib
        f.build_source(h.DATA,artifacts=[('summary','md','sample.md',b'complete attachment',100)])
        with closing(sqlite3.connect(h.DATA/'app.db')) as c:
            tables={x[0] for x in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for t in set(datalib.TABLE_TO_CATEGORY)-tables:c.execute('CREATE TABLE "'+t+'"(id INTEGER)')
            # 这份夹具模拟迁移完整的新库。限流表与两个身份列必须成组出现。
            columns={row[1] for row in c.execute("PRAGMA table_info(users)")}
            for column in ("phone_masked", "phone_identity_hash"):
                if column not in columns:
                    c.execute(f'ALTER TABLE users ADD COLUMN {column} TEXT')
            datalib.assert_contract_covered(c)
            c.commit()
        repo=h.RR/'releases'/self.q['expectedCurrent']
        for rel in [*baseline.FINGERPRINT_FILES,baseline.REGISTRY]:
            dst=repo/rel;dst.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(ROOT/rel,dst)
        # Export binding also imports canonical utilities next to export_input.mjs.
        for p in (ROOT/'scripts').glob('motion*.mjs'):
            dst=repo/'scripts'/p.name;dst.parent.mkdir(exist_ok=True);shutil.copyfile(p,dst)
        ops=ROOT/'scripts/sync'
        h.atomic(h.M5_CONFIG,{'repo':str(repo),'operations':str(ops)})
        h.atomic(h.ROOT/'full-operations-pins.json',{'repo':str(repo),'operations':str(ops),'files':{p.name:h.file_pin(p)['sha256'] for p in ops.glob('*.py')},'runtime':{name:{'path':str(repo/'app.py'),'sha256':h.file_pin(repo/'app.py')['sha256']} for name in ('python','node')}})
        self.q['protection']={'mode':'full','change':'migration'}
        return repo

    def local_root(self):
        # Ownership is the only platform adapter; real validation, copying and SHA run.
        original=h.read
        return patch.object(h,'read',side_effect=lambda p,owner=None:original(p,os.getuid() if owner==0 else owner))

    def test_A23_full_missing_rejects(self):
        self.full_source();(h.DATA/'library/测试UP/sample.md').unlink()
        with self.local_root(),self.assertRaises(Exception):h.full_checkpoint(self.q,'activate')
        self.assertFalse((h.action_root(self.q,'activate','full')/'complete.json').exists())
        self.assertEqual((h.RR/'current').resolve().name,'release-before')

    def test_A24_real_full_restore_replay(self):
        self.full_source()
        with self.local_root():
            result=h.full_checkpoint(self.q,'activate');again=h.full_checkpoint(self.q,'activate')
        self.assertEqual(result,again)
        point=h.action_root(self.q,'activate','full')/'point'
        h.integrity(point/'app.db');h.integrity(point/'llm_calls.db')
        self.assertEqual((point/'library/测试UP/sample.md').read_bytes(),b'complete attachment')
        self.assertTrue({'point','complete.json'} <= set(p.name for p in point.parent.iterdir()))
        self.assertFalse(any((point.parent/n).exists() for n in ('export','cache','store','verified-restore')))

    def entries(self,count,base):
        entries={}
        for i in range(count):
            p=base/('entry-'+str(i));p.mkdir();(p/'evidence').write_text(str(i))
            entries[p.name]={'path':str(p),'createdAt':i,'files':h.tree_manifest(p),'settled':True,'protected':False}
        h.atomic(base/'registry.json',{'entries':entries,'retired':[]})
        return entries

    def test_A19_actual_rotation(self):
        self.entries(6,h.SQL_ROOT)
        with self.local_root(),patch.object(h.os,'geteuid',return_value=0):self.assertEqual(h.rotate(h.SQL_ROOT,5),['entry-0'])
        self.assertEqual(len(h.read(h.SQL_ROOT/'registry.json')['entries']),5)

    def test_A20_tamper_no_deletion(self):
        self.entries(7,h.SQL_ROOT);(h.SQL_ROOT/'entry-1/evidence').write_text('changed')
        with self.local_root(),patch.object(h.os,'geteuid',return_value=0),self.assertRaisesRegex(RuntimeError,'TREE_CHANGED'):h.rotate(h.SQL_ROOT,5)
        self.assertTrue((h.SQL_ROOT/'entry-0').is_dir())

    def test_A22_import_seven_and_redo(self):
        legacy=self.tmp/'backups';old=legacy/'bili-db-pre-release-20261128';old.mkdir(parents=True)
        h.atomic(h.SQL_ROOT/'registry.json',{'entries':{},'retired':[]})
        with self.local_root(),patch.object(h.os,'geteuid',return_value=0),patch.object(h,'LEGACY_ROOT',legacy):
            for i in range(7):
                p=old/('app-pre-'+str(i)+'.db');shutil.copyfile(h.DATA/'app.db',p);os.utime(p,(i+1,i+1));h.import_legacy_snapshot(p,'release-before')
            original=h._finish_retirement
            with patch.object(h,'_finish_retirement',side_effect=InterruptedError('after unlink')):
                with self.assertRaises(InterruptedError):h.rotate(h.SQL_ROOT,5)
            h.rotate(h.SQL_ROOT,5)
        self.assertEqual(len(list(old.glob('*.db'))),5)
        self.assertEqual(len(h.read(h.SQL_ROOT/'registry.json')['entries']),5)

    def test_A25_actual_full_rotation(self):
        self.entries(3,h.FULL_ROOT)
        with self.local_root(),patch.object(h.os,'geteuid',return_value=0):h.rotate(h.FULL_ROOT,2)
        self.assertEqual(len(h.read(h.FULL_ROOT/'registry.json')['entries']),2)

    def test_A17_slot_and_references(self):
        target=h.RR/'releases'/'release-other';target.mkdir()
        record={'releaseId':target.name,'ino':target.stat().st_ino,'referenceAudit':{'process':0,'database':0,'config':0,'activeTransaction':0}}
        with self.assertRaisesRegex(RuntimeError,'PROTECTED'):h.retirement_preflight(target,record,{'directRollback':target.name},target)
        record.update(protectionKind='sqlite-code-v2',supervisorVerified=True,settled=True,tree=h.code_tree(target))
        self.assertTrue(h.retirement_preflight(target,record,{'directRollback':'release-before'},h.RR/'current')['eligible'])

    def test_A17_real_five_slot_inventory(self):
        for i in range(3):(h.RR/'releases'/('release-'+str(i))).mkdir()
        known={p.name:p.stat().st_ino for p in (h.RR/'releases').iterdir()}
        with patch.object(w,'RR',h.RR),patch.object(w,'load_history',return_value={}),patch.object(w,'registered_releases',return_value=known),patch.object(w,'read_regular',return_value=b'{"compatibilityAliases":[]}'):
            self.assertEqual(len(w.release_inventory({'directRollback':'release-after'})['managed']),5)
            with self.assertRaisesRegex(w.Refused,'RETENTION_FULL'):w.release_inventory({'directRollback':'release-after'},'release-sixth')

    def test_A28_m5_export_does_not_take_publication_lock(self):
        repo=self.full_source();(h.ROOT/'protection.lock').touch();dest=self.tmp/'m5-own-export'
        import export_bundle
        with h.repository_lock(None):
            result=export_bundle.build(h.DATA,dest,repo_root=repo,allowed_roots=[str(self.tmp)],allowed_mounts=[h.MOUNT])
        self.assertTrue((dest/'bundle.json').is_file())
        self.assertFalse((h.action_root(self.q,'activate','full')/'complete.json').exists())

    def test_A18_legacy_must_have_archive(self):
        target=h.RR/'releases'/'release-other';target.mkdir()
        r={'releaseId':target.name,'ino':target.stat().st_ino,'referenceAudit':{'process':0,'database':0,'config':0,'activeTransaction':0}}
        with self.assertRaisesRegex(RuntimeError,'LEGACY_ARCHIVE'):h.retirement_preflight(target,r,{'directRollback':'release-before'},h.RR/'current')
        self.assertTrue(h.retirement_preflight(target,r,{'directRollback':'release-before'},h.RR/'current',legacy_archive={'status':'complete','snapshot_id':'old'},legacy_index={'snapshot_ids':['old'],'partial':None})['eligible'])
