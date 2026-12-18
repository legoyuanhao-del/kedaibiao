import unittest,os,base64,json,uuid,shutil
from contextlib import ExitStack
from unittest.mock import patch
from test_protection import ProtectionFixture,ROOT,h
from release_control import group_install as g

class GroupInstallTests(ProtectionFixture,unittest.TestCase):
    def group(self):
        stack=ExitStack();self.addCleanup(stack.close)
        install=self.tmp/'installed';install.mkdir();(h.RR/'.release-channel').mkdir()
        for p in (h.ROOT/'dispatcher.lock',h.RR/'.release-channel/serial.lock'):p.touch()
        h.atomic(h.ROOT/'reservation.json',{'active':None})
        targets={name:(h.ROOT/name if name.endswith('.json') else install/name) for name in g.TARGETS}
        stack.enter_context(patch.object(g,'BACKUP_ROOTS',(h.SQL_ROOT,h.FULL_ROOT)))
        stack.enter_context(patch.object(g,'CONTROL',h.ROOT));stack.enter_context(patch.object(g,'RR',h.RR));stack.enter_context(patch.object(g,'TARGETS',targets))
        stack.enter_context(patch.object(g.os,'geteuid',return_value=0));stack.enter_context(patch.object(g.os,'fchown',return_value=None))
        # Root-only read boundary is exercised separately; ownership maps to this local user.
        stack.enter_context(patch.object(g,'regular',side_effect=lambda p:p.read_bytes()))
        files={}
        for name,p in targets.items():
            if name.endswith('.json'):raw=b'{}'
            else:raw=(ROOT/'scripts/release_control'/name).read_bytes()
            files[name]={'sha256':g.sha(raw),'data':base64.b64encode(raw).decode(),'mode':0o640 if name.endswith('.json') else 0o644}
        for name in ('root_entry.py','release_channel.py','policy.json'):targets[name].write_text('old-'+name)
        return targets,files

    def test_A27_group_apply_restore_exact(self):
        targets,files=self.group();before=g.snapshot();cas={k:v['sha256'] if v else None for k,v in before.items()};rid=str(uuid.uuid4())
        g.adopt(rid,'release-before',cas,files);self.assertEqual(g.snapshot(),files)
        g.restore(rid);self.assertEqual(g.snapshot(),before)

    def test_A27_group_write_failure_restores(self):
        targets,files=self.group();before=g.snapshot();cas={k:v['sha256'] if v else None for k,v in before.items()};original=g.atomic;called=False
        def failing(p,raw,mode=0o640):
            nonlocal called
            if p==targets['release_remote_v2.sh'] and not called:called=True;raise InterruptedError('group switch failure')
            return original(p,raw,mode)
        with patch.object(g,'atomic',side_effect=failing),self.assertRaises(InterruptedError):g.adopt(str(uuid.uuid4()),'release-before',cas,files)
        self.assertEqual(g.snapshot(),before)

    def test_A16_mixed_pin_rejected_before_write(self):
        _,files=self.group();before=g.snapshot();files['release_protection.py']['data']=base64.b64encode(b'pass\n').decode();files['release_protection.py']['sha256']=g.sha(b'pass\n')
        with self.assertRaisesRegex(RuntimeError,'HELPER_PIN'):g.adopt(str(uuid.uuid4()),'release-before',{k:v['sha256'] if v else None for k,v in before.items()},files)
        self.assertEqual(g.snapshot(),before)

    def test_converted_backup_blocks_older_helper_restore(self):
        _,files=self.group()
        before=g.snapshot()
        rid=str(uuid.uuid4())
        g.adopt(rid,'release-before',{k:v['sha256'] if v else None for k,v in before.items()},files)
        h.atomic(h.SQL_ROOT/h.SHARING,{'schema':h.SHARING_SCHEMA,'phase':'ready','files':{'old-db':{}}})
        with self.assertRaisesRegex(RuntimeError,'INSTALL_SHARED_BACKUPS_READER'):
            g.restore(rid)
        self.assertEqual(g.snapshot(),files)
