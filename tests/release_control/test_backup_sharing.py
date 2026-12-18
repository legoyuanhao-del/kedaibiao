"""File sharing for settled publication backups, using real SQLite and M5 files."""
import os
import shutil
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import test_full_retention as full_fixture
from test_protection import ProtectionFixture, h


class SharingTests(ProtectionFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(self.local_root())
        self.enterContext(patch.object(h, 'SHARING_OWNER', os.getuid()))
        self.enterContext(patch.object(h.os, 'geteuid', return_value=0))
        for base in (h.SQL_ROOT, h.FULL_ROOT):
            base.chmod(0o750)
            h.atomic(base/'registry.json', {'entries':{}, 'retired':[]})
        for root in (h.SQL_ROOT, h.FULL_ROOT):
            for p in root.iterdir():
                if p.is_dir():
                    p.rmdir()
        for p in (h.ROOT/'dispatcher.lock', h.STATE/'serial.lock', h.ROOT/'protection.lock'):
            p.touch()
        self.enterContext(patch.object(h, 'lt_publication_reservation', return_value={'active': None}))

    def local_root(self):
        original = h.read
        return patch.object(h, 'read', side_effect=lambda p,owner=None:
                            original(p, os.getuid() if owner == 0 else owner))

    def add(self, base, created, action='activate'):
        q = {**self.q, 'requestId':self.plan()['requestId'], 'action':action}
        mode = q['protection']['mode']
        p = h.action_root(q, action)
        p.mkdir()
        binding = h.identity(q, action)
        snapshot = h.sqlite_snapshot(h.DATA/'app.db', p/'app.db', binding)
        journal = {'schema':'bili-code-binding/v2', 'phase':'committed',
                   'binding':binding, 'snapshot':snapshot}
        if mode == 'full':
            h.action_root(q, action, 'full').mkdir()
            journal['full'] = h.full_checkpoint(q, action)
        entry_base = h.action_root(q, action, 'full') if base == h.FULL_ROOT else p
        h.journal_path(q, action).parent.mkdir()
        h.atomic(h.journal_path(q, action), journal)
        tx = h.ROOT/'transactions'/q['requestId']
        tx.mkdir(parents=True)
        h.atomic(tx/'plan.json', {**q, 'planSha256':h.plan_sha(q)})
        h.atomic(tx/(action+'.result.json'), {**q, 'supervisorVerified':True,
                 'reservationSettled':True, 'rootSettlement':{'ledgerAfter':{'active':None}},
                 'status':'activated' if action == 'activate' else 'rolled_back',
                 'protectionProof':{'mode':mode, 'action':action, 'planSha256':h.plan_sha(q),
                                    'journalSha256':h.digest(journal),
                                    'snapshotSha256':snapshot['file']['sha256']}})
        path = base/'registry.json'
        r = h.read(path)
        r['entries'][entry_base.name] = {'path':str(entry_base), 'files':h.tree_manifest(entry_base),
                'createdAt':created, 'requestId':q['requestId'], 'action':action,
                'releases':[q['expectedCurrent'],q['releaseId']], 'settled':True, 'protected':False}
        h.atomic(path, r)
        for item in (p, *p.rglob('*'), entry_base, *entry_base.rglob('*')):
            item.chmod(0o750 if item.is_dir() else 0o640)
        if base == h.FULL_ROOT:
            shutil.rmtree(p)
        return q, entry_base, journal

    def add_preswitch_failed_snapshot(self, created):
        q, output, original_journal = self.add(h.SQL_ROOT,created)
        q['protection'] = {'mode':'full','change':'migration'}
        rid, action = q['requestId'], q['action']
        tx = h.ROOT/'transactions'/rid
        result_path = tx/(action+'.result.json')
        audit_path = tx/(action+'.pre-switch-exit.json')
        closeout_path = tx/(action+'.failed-closeout.json')
        journal_path = h.journal_path(q,action)
        binding = h.identity(q,action)
        plan_sha = binding['planSha256']
        h.atomic(tx/'plan.json',{**q,'planSha256':plan_sha})
        journal = {'schema':'bili-code-binding/v2','phase':'prepared','binding':binding,
                   'newTree':{'sha256':'a'*64,'ino':100},'oldTree':{'sha256':'b'*64,'ino':101}}
        h.atomic(journal_path,journal)
        snapshot = {**original_journal['snapshot'],'binding':binding}
        h.atomic(output/'app.json',snapshot)
        (output/'app.json').chmod(0o640)
        result = {'requestId':rid,'action':action,'status':'failed','supervisorVerified':True,
                  'reservationSettled':False,'manifestSha256':q['manifestSha256'],
                  'releaseId':q['releaseId'],'expectedCurrent':q['expectedCurrent'],
                  'unit':f'bili-release-{rid}-{action}.service','invocationId':'call','bootId':'boot'}
        h.atomic(result_path,result)
        original_sha = h.file_pin(result_path)['sha256']
        audit = {'schema':'bili-pre-switch-failure-exit/v1','requestId':rid,'status':'verified',
                 'originalFailedSha256':original_sha,'journalSha256':h.file_pin(journal_path)['sha256'],
                 'phase':'prepared','currentUnswitched':q['expectedCurrent'],'fullRecoveryPointCreated':False,
                 'sqliteSnapshot':snapshot['file'],'candidateTree':journal['newTree'],
                 'candidatePath':str(h.RR/'releases'/q['releaseId']),'candidateRetainedByRequest':False,
                 'priorSQLiteRegistrySha256':'c'*64,'priorFullRegistrySha256':'d'*64}
        h.atomic(audit_path,audit)
        before = {'schema':'bili-release-reservation/v1','revision':7,'heldBytes':65536,'controlHeldBytes':65536,
                  'active':{'requestId':rid,'action':action,'planSha256':plan_sha,
                            'unit':result['unit'],'bootId':result['bootId'],'phase':'unknown'}}
        proof = {**result,'schema':'bili-failed-publication-closeout/v2','planSha256':plan_sha,
                 'originalFailedSha256':original_sha,'publicationClosed':True,
                 'rootSettlement':{'priorRevision':7,'ledgerBefore':before,
                                   'ledgerAfter':{**before,'revision':8,'active':None}},
                 'protectionProof':{'mode':'full','action':action,'planSha256':plan_sha,
                                    'exitStage':'prepared-before-full-checkpoint','currentNeverSwitched':True,
                                    'snapshotSha256':snapshot['file']['sha256'],'fullRecoveryPointCreated':False,
                                    'failureExitAuditSha256':h.digest(audit)}}
        h.atomic(closeout_path,proof)
        registry = h.SQL_ROOT/'registry.json'
        value = h.read(registry)
        value['entries'][output.name].update(files=h.tree_manifest(output),releases=[q['expectedCurrent']],
                                             failedBeforeSwitch=True,fullRecoveryPointCreated=False)
        h.atomic(registry,value)
        return output, closeout_path, audit_path

    def read_db(self, path):
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1', uri=True)) as db:
            return db.execute('SELECT value FROM payload').fetchone()[0]

    def test_keep_five_read_restore_prune_and_split(self):
        rows = [self.add(h.SQL_ROOT,i,'rollback' if i==2 else 'activate') for i in range(3)]
        with closing(sqlite3.connect(h.DATA/'app.db')) as db, db:
            db.execute("UPDATE payload SET value='new'")
        rows.extend(self.add(h.SQL_ROOT,i) for i in range(3,5))
        before = h.read(h.SQL_ROOT/'registry.json')
        receipts = {p:(p/'app.json').read_bytes() for _,p,_ in rows}
        planned = h.sharing_admin('plan')[h.SQL_ROOT.name]
        self.assertEqual(planned['changed'],3)
        self.assertFalse((h.SQL_ROOT/h.SHARING).exists())
        self.assertEqual(h.sharing_admin('audit')[h.SQL_ROOT.name]['points'],5)
        self.assertEqual(h.sharing_admin('merge')[h.SQL_ROOT.name], planned)
        self.assertEqual(h.sharing_admin('audit')[h.SQL_ROOT.name]['trackedFiles'],5)
        self.assertEqual(h.read(h.SQL_ROOT/'registry.json'),before)
        self.assertEqual(len({(p/'app.db').stat().st_ino for _,p,_ in rows}),2)
        for i,(q,p,j) in enumerate(rows):
            self.assertEqual((p/'app.json').read_bytes(),receipts[p])
            h.verify_snapshot(q,q['action'],j)
            self.assertEqual(self.read_db(p/'app.db'),'old' if i < 3 else 'new')
            with self.assertRaisesRegex(RuntimeError,'PROTECTION_FILE'):
                h.file_pin(p/'app.db')
            self.assertEqual(h.sqlite_snapshot(h.DATA/'app.db',p/'app.db',j['binding']),j['snapshot'])
        extra = self.add(h.SQL_ROOT,5)
        self.assertEqual(h.rotate(h.SQL_ROOT,5),[rows[0][1].name])
        h.merge_sharing(h.SQL_ROOT,5)
        rows = rows[1:] + [extra]
        for q,p,j in rows:
            h.verify_snapshot(q,q['action'],j)
        self.assertEqual(h.sharing_admin('disable')[h.SQL_ROOT.name],{'enabled':False})
        self.assertEqual((rows[0][1]/'app.db').stat().st_nlink,2)
        result = h.sharing_admin('split')[h.SQL_ROOT.name]
        self.assertEqual(result['changed'],3)
        self.assertFalse(h.sharing_state(h.SQL_ROOT)['enabled'])
        for q,p,j in rows:
            self.assertEqual((p/'app.db').stat().st_nlink,1)
            h.verify_snapshot(q,q['action'],j)
        self.assertEqual(h.sharing_admin('split')[h.SQL_ROOT.name]['changed'],0)

    def test_preswitch_failure_is_audited_but_never_joined_to_its_sha_group(self):
        good = [self.add(h.SQL_ROOT,i)[1] for i in range(3)]
        with closing(sqlite3.connect(h.DATA/'app.db')) as db, db:
            db.execute("UPDATE payload SET value='new'")
        failed, closeout, pre_switch = self.add_preswitch_failed_snapshot(3)
        peer = self.add(h.SQL_ROOT,4)[1]
        db = failed/'app.db'
        before = h.file_pin(db)
        registry = (h.SQL_ROOT/'registry.json').read_bytes()
        evidence = {p:p.read_bytes() for p in (failed/'app.json',closeout,pre_switch)}
        self.assertEqual(before['sha256'],h.file_pin(peer/'app.db')['sha256'])
        audit = h.audit_sharing(h.SQL_ROOT,5)
        self.assertEqual(audit['points'],5)
        self.assertEqual(audit['eligibleFiles'],4)
        self.assertEqual(audit['independentPreswitchSQLitePoints'],1)
        self.assertEqual(h.merge_sharing(h.SQL_ROOT,5,dry_run=True)['changed'],2)
        self.assertEqual(h.merge_sharing(h.SQL_ROOT,5)['changed'],2)
        self.assertEqual(h.file_pin(db),before)
        self.assertNotEqual(h.file_pin(peer/'app.db')['ino'],before['ino'])
        self.assertEqual(len({(p/'app.db').stat().st_ino for p in good}),1)
        self.assertEqual(db.stat().st_nlink,1)
        self.assertEqual(self.read_db(db),'new')
        self.assertEqual((h.SQL_ROOT/'registry.json').read_bytes(),registry)
        self.assertEqual({p:p.read_bytes() for p in evidence},evidence)
        self.assertEqual(h.audit_sharing(h.SQL_ROOT,5)['independentPreswitchSQLitePoints'],1)

    def test_missing_or_tampered_failed_closeout_refuses_the_plan(self):
        _, closeout, _ = self.add_preswitch_failed_snapshot(0)
        original = h.read(closeout)
        h.atomic(closeout,{**original,'originalFailedSha256':'0'*64})
        with self.assertRaisesRegex(RuntimeError,'SHARING_FAILED_CLOSEOUT_CHANGED'):
            h.merge_sharing(h.SQL_ROOT,5,dry_run=True)
        closeout.unlink()
        with self.assertRaisesRegex(RuntimeError,'SHARING_FAILED_CLOSEOUT_MISSING'):
            h.merge_sharing(h.SQL_ROOT,5,dry_run=True)

    def test_preswitch_rejects_replacing_snapshot_with_identical_bytes(self):
        output, _, _ = self.add_preswitch_failed_snapshot(0)
        candidate = output/'other'
        shutil.copyfile(output/'app.db',candidate)
        candidate.chmod(0o640)
        os.replace(candidate,output/'app.db')
        with self.assertRaisesRegex(RuntimeError,'SHARING_FAILED_SNAPSHOT_CHANGED'):
            h.audit_sharing(h.SQL_ROOT,5)

    def test_success_result_without_original_proof_is_refused(self):
        q, _, _ = self.add(h.SQL_ROOT,0)
        result_path = h.ROOT/'transactions'/q['requestId']/'activate.result.json'
        result = h.read(result_path)
        result.pop('protectionProof')
        h.atomic(result_path,result)
        with self.assertRaisesRegex(RuntimeError,'SHARING_TERMINAL_PROOF'):
            h.merge_sharing(h.SQL_ROOT,5,dry_run=True)

    def test_new_publish_and_code_rollback_after_existing_sharing(self):
        q,p,j = self.add(h.SQL_ROOT,0)
        self.add(h.SQL_ROOT,1)
        h.merge_sharing(h.SQL_ROOT,5)
        shared_inode = (p/'app.db').stat().st_ino
        h.allocate(self.q,'activate')
        self.assertEqual(self.run_switch()['mode'],'sqlite')
        (h.ROOT/'code-records').mkdir()
        chown = os.chown
        with patch.object(h.os,'chown',side_effect=lambda p,uid,gid:chown(p,os.getuid(),gid)):
            h.register(self.q,'activate')
        self.gate(True)
        rollback = {**self.q, 'action':'rollback'}
        h.allocate(rollback,'rollback')
        h.prepare(rollback,'rollback')
        h.binding_action(rollback,'rollback','activate')
        h.binding_action(rollback,'rollback','commit')
        self.gate(False)
        h.verify_result(rollback,'rollback',True)
        self.assertEqual((p/'app.db').stat().st_ino,shared_inode)
        h.verify_snapshot(q,q['action'],j)

    def test_existing_full_points_restore_via_real_m5(self):
        full_fixture.FullAndRetentionTests.full_source(self)
        _,first,j0 = self.add(h.FULL_ROOT,0)
        _,second,j1 = self.add(h.FULL_ROOT,1)
        source = first/'point/library/测试UP/sample.md'
        target = second/'point/library/测试UP/sample.md'
        self.assertNotEqual(source.stat().st_ino,target.stat().st_ino)
        self.assertGreaterEqual(h.merge_sharing(h.FULL_ROOT,2)['changed'],1)
        self.assertEqual(source.stat().st_ino,target.stat().st_ino)
        from restore_point import restore
        for i,(p,j) in enumerate(((first,j0),(second,j1))):
            self.assertEqual(h.backup_manifest(h.FULL_ROOT,p/'point'),j['full']['files'])
            dest = self.tmp/f'restored-{i}'
            restore(p/'point',dest,allowed_roots=[str(self.tmp)],allowed_mounts=[h.MOUNT])
            self.assertEqual((dest/'library/测试UP/sample.md').read_bytes(),source.read_bytes())
            self.assertEqual((dest/'library/测试UP/sample.md').stat().st_nlink,1)
            h.integrity(dest/'app.db')
            h.integrity(dest/'llm_calls.db')
        self.assertEqual(h.sharing_admin('audit')[h.FULL_ROOT.name]['points'],2)
        h.split_sharing(h.FULL_ROOT)
        self.assertEqual(h.sharing_state(h.FULL_ROOT)['files'],{})
        self.assertNotEqual(source.stat().st_ino,target.stat().st_ino)
        self.assertEqual(h.tree_manifest(first/'point'),j0['full']['files'])

    def test_extra_link_and_content_tamper_are_rejected(self):
        q,p,j = self.add(h.SQL_ROOT,0)
        self.add(h.SQL_ROOT,1)
        h.merge_sharing(h.SQL_ROOT,5)
        path = p/'app.db'
        external = self.tmp/'foreign'
        os.link(path, external)
        with self.assertRaisesRegex(RuntimeError,'SHARING_LINK_SCOPE'):
            h.verify_snapshot(q,q['action'],j)
        external.unlink()
        path.chmod(0o640)
        with path.open('r+b') as f:
            f.seek(-1, os.SEEK_END)
            f.write(b'X')
        path.chmod(0o440)
        with self.assertRaisesRegex(RuntimeError,'SHARING_CONTENT_CHANGED'):
            h.verify_snapshot(q,q['action'],j)

    def test_same_sha_unqualified_and_cross_root_are_refused(self):
        _,p,_ = self.add(h.SQL_ROOT,0)
        self.add(h.SQL_ROOT,1)
        (h.SQL_ROOT/'unregistered').mkdir()
        with self.assertRaisesRegex(RuntimeError,'SHARING_UNSETTLED_OUTPUT'):
            h.merge_sharing(h.SQL_ROOT,5)
        (h.SQL_ROOT/'unregistered').rmdir()
        os.link(p/'app.db', h.FULL_ROOT/'foreign.db')
        with self.assertRaisesRegex(RuntimeError,'SHARING_SOURCE_CHANGED'):
            h.merge_sharing(h.SQL_ROOT,5)
        self.assertFalse((h.SQL_ROOT/h.SHARING).exists())

    def test_crash_with_staging_link_then_resume_and_split(self):
        q,p,j = self.add(h.SQL_ROOT,0)
        self.add(h.SQL_ROOT,1)
        original = os.replace

        def interrupted(src,dst):
            if Path(src).name == h.SHARING_STAGE:
                raise InterruptedError('after link')
            return original(src,dst)

        with patch.object(h.os,'replace',side_effect=interrupted), self.assertRaises(InterruptedError):
            h.merge_sharing(h.SQL_ROOT,5)
        self.assertTrue((h.SQL_ROOT/h.SHARING_STAGE).is_file())
        with self.assertRaisesRegex(RuntimeError,'SHARING_MAINTENANCE_PENDING'):
            h.allocate(q,'activate')
        h.merge_sharing(h.SQL_ROOT,5)
        h.verify_snapshot(q,'activate',j)

        def interrupted_split(src,dst):
            if Path(src).parent.name == h.SHARING_SPLIT:
                raise InterruptedError('after verified split copy')
            return original(src,dst)

        with patch.object(h.os,'replace',side_effect=interrupted_split), self.assertRaises(InterruptedError):
            h.split_sharing(h.SQL_ROOT)
        self.assertEqual(h.sharing_state(h.SQL_ROOT)['phase'],'split')
        h.split_sharing(h.SQL_ROOT)
        h.verify_snapshot(q,'activate',j)

    def test_interrupted_retirement_resumes_without_losing_remaining_links(self):
        rows = [self.add(h.SQL_ROOT,i) for i in range(5)]
        h.merge_sharing(h.SQL_ROOT,5)
        self.add(h.SQL_ROOT,5)
        original = shutil.rmtree

        def interrupted(path,*args,**kwargs):
            if Path(path).name == h.SHARING_RETIRED:
                raise InterruptedError('after retirement rename')
            return original(path,*args,**kwargs)

        with patch.object(h.shutil,'rmtree',side_effect=interrupted), self.assertRaises(InterruptedError):
            h.rotate(h.SQL_ROOT,5)
        self.assertTrue((h.SQL_ROOT/h.SHARING_RETIRED).is_dir())
        h.rotate(h.SQL_ROOT,5)
        for q,p,j in rows[1:]:
            h.verify_snapshot(q,'activate',j)
        self.assertFalse((h.SQL_ROOT/h.SHARING_RETIRED).exists())
        self.assertEqual(len(h.read(h.SQL_ROOT/'registry.json')['entries']),5)

    def test_sqlite_sidecars_are_ineligible(self):
        _,p,_ = self.add(h.SQL_ROOT,0)
        self.add(h.SQL_ROOT,1)
        (p/'app.db-wal').write_bytes(b'not a quiet database')
        with self.assertRaisesRegex(RuntimeError,'SHARING_SQLITE_SIDECAR'):
            h.merge_sharing(h.SQL_ROOT,5)
        for name in ('app.db-wal','app.db-shm','llm_calls.db-journal'):
            self.assertFalse(h.full_payload(name))
        self.assertFalse((h.SQL_ROOT/h.SHARING).exists())

    def test_admin_read_only_plan_and_mutation_both_refuse_busy_ledger(self):
        with patch.object(h,'lt_publication_reservation',return_value={'active':{'requestId':'in-progress'}}):
            for op in ('plan','merge','split'):
                with self.assertRaisesRegex(RuntimeError,'SHARING_PUBLICATION_BUSY'):
                    h.sharing_admin(op)
        self.assertFalse((h.SQL_ROOT/h.SHARING).exists())
