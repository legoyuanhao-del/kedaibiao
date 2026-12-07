"""Real supervisor settlement; only OS ownership and systemd are replaced."""
import unittest,json,uuid,subprocess,os
from pathlib import Path
from unittest.mock import patch
from contextlib import ExitStack
from test_protection import ProtectionFixture,ROOT,h,w,r,client

class SupervisorTests(ProtectionFixture,unittest.TestCase):
    def supervisor(self,status='activated'):
        stack=ExitStack();self.addCleanup(stack.close)
        original_read=h.read
        stack.enter_context(patch.object(h,'read',side_effect=lambda path,owner=None:original_read(path,os.getuid() if owner==0 else owner)))
        for module,key,value in [(r,'ROOT',h.ROOT),(r,'POLICY',h.POLICY),(r,'RESERVATION',h.ROOT/'reservation.json'),(w,'STATE',h.STATE),(w,'RR',h.RR),(w,'INBOX',h.ROOT/'requests')]:stack.enter_context(patch.object(module,key,value))
        w.INBOX.mkdir(exist_ok=True);(h.ROOT/'protection.lock').touch()
        self.policy={'directRollback':'release-before','controlBytes':65536,'reservationSchema':'bili-release-reservation/v1'}
        h.atomic(h.POLICY,self.policy)
        stack.enter_context(patch.object(w,'load_policy',side_effect=lambda:h.read(h.POLICY)))
        stack.enter_context(patch.object(h,'policy',side_effect=lambda:h.read(h.POLICY)))
        stack.enter_context(patch.object(r,'atomic',side_effect=lambda path,value,once=False:h.atomic(path,value)))
        stack.enter_context(patch.object(w,'read_regular',side_effect=lambda path,cap,owner=None:Path(path).read_bytes()))
        stack.enter_context(patch.object(r,'observed',return_value=131072))
        stack.enter_context(patch.object(r,'boot_id',return_value='boot'))
        stack.enter_context(patch.object(r,'empty_group',return_value=True))
        self.info={'LoadState':'loaded','ActiveState':'inactive','SubState':'exited','Result':'success','ExecMainStatus':'0','ExecMainCode':'1','MainPID':'0','InvocationID':'a'*32,'User':'ubuntu','Group':'1001','Type':'exec','RemainAfterExit':'yes','KillMode':'control-group','MemoryMax':'805306368','TasksMax':'96','RuntimeMaxUSec':'40min','WorkingDirectory':'/','UMask':'0077'}
        stack.enter_context(patch.object(r,'show',side_effect=lambda _:self.info))
        self.commands=[]
        stack.enter_context(patch.object(r.subprocess,'run',side_effect=lambda argv,**kw:(self.commands.append(argv) or subprocess.CompletedProcess(argv,0))))
        stack.enter_context(patch.object(h,'register',side_effect=lambda q,a:self.registered.append((q['requestId'],a))))
        self.registered=[]
        stack.enter_context(patch.object(h,'finalize_retention',return_value={}))
        folder,intent,result=r.paths(self.q);folder.mkdir(parents=True,exist_ok=True)
        unit=w.unit_name(self.q['requestId'],self.q['action'])
        h.atomic(intent,{'bootId':'boot','unit':unit,'requestId':self.q['requestId'],'planSha256':h.plan_sha(self.q),'admittedRevision':1})
        h.atomic(w.INBOX/(self.q['requestId']+'.json'),self.q)
        ledger={'schema':'bili-release-reservation/v1','revision':1,'heldBytes':131072,'controlHeldBytes':65536,'active':{'requestId':self.q['requestId'],'planSha256':h.plan_sha(self.q),'action':self.q['action'],'unit':unit,'bootId':'boot','phase':'admitted'}}
        h.atomic(r.RESERVATION,ledger)
        # Same receipt formatter as the worker, with OS identity provided by systemd fixture.
        from types import SimpleNamespace
        obj=SimpleNamespace(q=self.q,identity={'unit':unit,'invocationId':'a'*32,'bootId':'boot'})
        result=w.Worker.receipt(obj,self.q['action'],status)
        h.atomic(folder/(self.q['action']+'.stdout'),result)
        return stack

    def test_A11_root_verified_success_and_replay(self):
        self.run_switch();self.supervisor()
        value=r.settle(w,h,self.q)
        self.assertTrue(value['supervisorVerified']);self.assertTrue(value['reservationSettled'])
        self.assertIsNone(h.read(r.RESERVATION)['active'])
        self.assertEqual(value['protectionProof']['mode'],'sqlite')
        self.info={'LoadState':'not-found'}
        self.assertEqual(value,r.settle(w,h,self.q));self.assertEqual(len(self.registered),1)
        self.assertTrue(all(cmd[0]=='/usr/bin/systemctl' for cmd in self.commands))

    def test_A12_root_failed_rollback_settles_without_restic(self):
        before=(h.DATA/'app.db').read_bytes()
        h.prepare(self.q,'activate');h.binding_action(self.q,'activate','activate');h.binding_action(self.q,'activate','rollback');self.gate(False)
        self.supervisor('failed');self.info.update(Result='exit-code',ExecMainStatus='1')
        failed=r.settle(w,h,self.q);self.assertFalse(failed['reservationSettled'])
        with patch.object(r,'failed_closeout_health',return_value=None):done=r.close_failed_publication(w,h,self.q,failed)
        self.assertTrue(done['reservationSettled']);self.assertIsNone(h.read(r.RESERVATION)['active'])
        self.assertEqual(before,(h.DATA/'app.db').read_bytes())
        self.info={'LoadState':'not-found'}
        self.assertEqual(done,r.close_failed_publication(w,h,self.q,failed))

    def test_A13_wrong_invocation_or_running_never_settles(self):
        self.run_switch();self.supervisor()
        self.info['MainPID']='9'
        self.assertEqual(r.settle(w,h,self.q)['status'],'running_or_unknown')
        self.info.update(MainPID='0',InvocationID='b'*32)
        with self.assertRaisesRegex(RuntimeError,'UNIT_BINDING'):r.settle(w,h,self.q)
        self.assertIsNotNone(h.read(r.RESERVATION)['active'])

    def test_A03_old_schema_cannot_start(self):
        self.supervisor();q={k:v for k,v in self.q.items() if k!='protection'};q['schema']=w.SCHEMA
        with patch.object(w,'validate_plan',return_value=q),self.assertRaisesRegex(RuntimeError,'LEGACY_NEW_ACTION_DISABLED'):r.dispatch(w,h,q)
        self.assertFalse(self.commands)

    def test_A04_frozen_plan_rejects_mode_change(self):
        self.supervisor();folder=r.paths(self.q)[0];r.same_plan(w,self.q,folder)
        changed={**self.q,'protection':{'mode':'full','change':'migration'}}
        with self.assertRaisesRegex(RuntimeError,'PLAN_CHANGED'):r.same_plan(w,changed,folder)

    def test_A15_root_rollback_policy_reverse(self):
        self.run_switch();self.gate(True);self.q['action']='rollback'
        h.prepare(self.q,'rollback');h.binding_action(self.q,'rollback','activate');h.binding_action(self.q,'rollback','commit');self.gate(False)
        self.supervisor('rolled_back');out=r.settle(w,h,self.q)
        self.assertEqual(h.read(h.POLICY)['directRollback'],'release-after')
        self.assertEqual(out['status'],'rolled_back')

    def test_A26_terminal_legacy_receipt_stays_byte_equal(self):
        self.supervisor();q={k:v for k,v in self.q.items() if k!='protection'};q['schema']=w.SCHEMA
        folder=r.paths(q)[0];result=r.paths(q)[2]
        for generation in (92,93,94):
            value={'schema':w.RECEIPT,'requestId':q['requestId'],'action':'activate','status':'failed','supervisorVerified':True,'reservationSettled':False,'generation':generation}
            h.atomic(result,value);before=result.read_bytes()
            self.assertEqual(r.settle(w,h,q),value);self.assertEqual(result.read_bytes(),before)

    def test_A27_old_tool_restore_only_after_rollback(self):
        self.run_switch();self.supervisor();r.settle(w,h,self.q)
        # The actual rollback is required, not a receipt relabel. Retain two code trees.
        self.gate(True);self.q['action']='rollback';h.prepare(self.q,'rollback');h.binding_action(self.q,'rollback','activate');h.binding_action(self.q,'rollback','commit');self.gate(False)
        h.verify_result(self.q,'rollback',True)
        self.assertEqual((h.RR/'current').resolve().name,'release-before')
        self.assertTrue((h.RR/'releases/release-after').is_dir())
