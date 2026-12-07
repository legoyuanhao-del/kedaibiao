"""Finite wire/state tests plus real pinned engine imports/CLI and bounded copy.

No release tree, dependency install, restore repository, SSH or service launch.
"""
import base64
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'scripts'))
import release_channel as server
import release_channel_client as client

class ChannelTests(unittest.TestCase):
    def setUp(self):
        self.directory=Path(tempfile.mkdtemp()).resolve();self.addCleanup(shutil.rmtree,self.directory)
        data=b'<html>reviewed</html>'
        meta={'path':'web/index.html','oldSha256':'a'*64,'sha256':server.sha(data),'bytes':len(data)}
        self.plan={'schema':server.SCHEMA,'requestId':str(uuid4()),'action':'prepare-build',
            'expectedCurrent':'release-old','releaseId':'release-new','files':[{**meta,'dataBase64':base64.b64encode(data).decode()}],
            'manifestSha256':server.sha(server.canonical([meta]))}

    def test_wire_rejects_commands_paths_wrong_digest_and_duplicate_keys(self):
        self.assertEqual(server.validate_plan(self.plan),self.plan)
        for key,value in [('command','whoami'),('env',{}),('releaseDir','/etc')]:
            with self.assertRaises(server.Refused):server.validate_plan({**self.plan,key:value})
        for field,value in [('path','../../etc/passwd'),('sha256','0'*64),('bytes',True)]:
            q={**self.plan,'files':[{**self.plan['files'][0],field:value}]}
            with self.assertRaises(server.Refused):server.validate_plan(q)
        with self.assertRaises(server.Refused):server.strict(b'{"x":1,"x":2}')

    def test_symlink_parent_is_not_an_input(self):
        (self.directory/'target').mkdir();(self.directory/'target/f').write_text('x')
        (self.directory/'link').symlink_to(self.directory/'target')
        with self.assertRaises(OSError):server.read_regular(self.directory/'link/f')

    def test_owned_build_stage_vanishing_during_successful_cleanup_is_zero(self):
        stage=self.directory/'owned-stage';stage.mkdir()
        def vanish(root):root.rmdir();raise FileNotFoundError()
        with patch.object(server,'_allocated',vanish):
            self.assertEqual(server.allocated(stage,owned_temporary=True),0)
        stable=self.directory/'protected-root';stable.mkdir()
        with patch.object(server,'_allocated',vanish):
            with self.assertRaises(FileNotFoundError):server.allocated(stable)

    def test_pending_and_terminal_status_never_starts_a_unit(self):
        folder=self.directory/self.plan['requestId'];folder.mkdir()
        with patch.object(server,'STATE',self.directory):
            self.assertEqual(server.status(self.plan)['status'],'not_started')
            server.save(folder/'prepare-build.intent.json',{'requestId':self.plan['requestId']},once=True)
            self.assertEqual(server.status(self.plan)['status'],'running_or_unknown')
            result={'schema':server.RECEIPT,'requestId':self.plan['requestId'],'manifestSha256':self.plan['manifestSha256'],'action':'prepare-build','status':'ready'}
            server.save(folder/'prepare-build.result.json',result,once=True)
            self.assertEqual(server.status(self.plan)['action'],'status')
            self.assertEqual(server.status(self.plan)['operation'],'prepare-build')
            with self.assertRaises(FileExistsError):server.save(folder/'prepare-build.intent.json',{},once=True)

    def test_prepare_failure_removes_only_owned_unactivated_candidate(self):
        releases=self.directory/'releases';releases.mkdir()
        mother=releases/'release-old';mother.mkdir();(self.directory/'current').symlink_to(mother)
        target=releases/'release-new';target.mkdir();(target/'only-owned').write_bytes(b'x'*1024)
        stage=self.directory/'assets/.staging';stage.mkdir(parents=True)
        work=self.directory/'work';work.mkdir();server.save(work/'release.json',{'releaseId':'release-new','ino':target.lstat().st_ino})
        worker=object.__new__(server.Worker);worker.q=self.plan;worker.work=work;worker.target=target;worker.children_terminal=True
        with patch.object(server,'RR',self.directory),patch.object(server,'ASSETS',self.directory/'assets'):
            out=worker.clean_failed_prepare();self.assertTrue(out['candidateRemoved']);self.assertTrue(mother.exists())
            target.mkdir();(self.directory/'current').unlink();(self.directory/'current').symlink_to(target)
            with self.assertRaises(server.Refused):worker.clean_failed_prepare()
            self.assertTrue(target.exists())

    def test_client_and_worker_manifest_contract_and_unknown_query_only(self):
        plan={k:v for k,v in self.plan.items() if k!='action'}
        client.validate_plan(plan)
        config={'sshUser':'bili-player03-be90','host':'release.example.org','keyFile':'/private/key','knownHostsFile':'/private/known'}
        self.assertEqual(client.ssh_argv(config,'prepare-build')[-1],'release-prepare-build')
        self.assertIn('bili-player03-be90@release.example.org',client.ssh_argv(config,'prepare-build'))
        self.assertNotIn('ubuntu@'+config['host'],client.ssh_argv(config,'prepare-build'))
        state={'schema':client.STATE_SCHEMA,'plan':plan,'planSha256':client.sha(client.canonical(plan)),'outcome':'unknown'}
        commands=[]
        def lost(argv,**kwargs):commands.append(argv[-1]);raise subprocess.TimeoutExpired(argv,1)
        with self.assertRaises(client.ChannelError):client.run_action(config,self.directory,state,'prepare-build',runner=lost)
        def status(argv,**kwargs):
            commands.append(argv[-1]);wire=json.loads(kwargs['input']);self.assertEqual(wire['action'],'status')
            r={'schema':server.RECEIPT,'requestId':plan['requestId'],'action':'status','manifestSha256':plan['manifestSha256'],'status':'running_or_unknown'}
            return subprocess.CompletedProcess(argv,0,client.canonical(r),b'')
        client.run_action(config,self.directory,state,'prepare-build',runner=status)
        self.assertEqual(commands,['release-prepare-build','release-status'])
        bad={'schema':server.RECEIPT,'requestId':plan['requestId'],'action':'status','manifestSha256':plan['manifestSha256'],'status':'ready'}
        self.assertEqual(client.validate_receipt(client.canonical(bad),plan,'status')['status'],'unknown')

    def test_actual_child_command_is_reaped_before_cleanup(self):
        worker=object.__new__(server.Worker);worker.work=self.directory;worker.children_terminal=True;worker.check=lambda pending=0:{}
        worker.command([sys.executable,'-I','-S','-B','-c','print("finite command")'],'safe-command')
        self.assertTrue(worker.children_terminal)
        self.assertEqual((self.directory/'safe-command.log').read_text().strip(),'finite command')
        worker.q=self.plan;worker.target=self.directory/'must-remain';worker.target.mkdir()
        server.save(self.directory/'release.json',{'releaseId':'release-new'})
        worker.children_terminal=False
        with self.assertRaises(server.Refused):worker.clean_failed_prepare()
        self.assertTrue(worker.target.exists())

    def test_success_requires_exact_supervisor_identity_and_preserves_evidence(self):
        plan={k:v for k,v in self.plan.items() if k!='action'}
        receipt={'schema':server.RECEIPT,'requestId':plan['requestId'],'action':'status','operation':'prepare-build',
            'manifestSha256':plan['manifestSha256'],'status':'ready','supervisorVerified':True,
            'unit':server.unit_name(plan['requestId'],'prepare-build'),'invocationId':'c'*32,'bootId':str(uuid4()),
            'sourceTreeSha256':'d'*64,'storage':{'observedBytes':4096,'peakBytes':8192,'controlsBytes':4096}}
        out=client.validate_receipt(client.canonical(receipt),plan,'status')
        self.assertEqual(out['status'],'ready');self.assertEqual(out['storage']['peakBytes'],8192)
        receipt['supervisorVerified']=False
        self.assertEqual(client.validate_receipt(client.canonical(receipt),plan,'status')['status'],'unknown')

    def test_preflight_no_objects_settles_then_next_request_enters_without_replay(self):
        state=self.directory/'state';state.mkdir(mode=0o700)
        inbox=self.directory/'inbox';inbox.mkdir()
        releases=self.directory/'releases';releases.mkdir();mother=releases/'release-old';mother.mkdir()
        (self.directory/'current').symlink_to(mother)
        staging=self.directory/'assets/.staging';staging.mkdir(parents=True)
        q=self.plan;(inbox/(q['requestId']+'.json')).write_bytes(server.canonical(q))
        original_read=server.read_regular;original_stat=Path.stat
        def read(path,limit=8*server.M,owner=None):return original_read(path,limit,owner=None)
        def metadata(path,*args,**kwargs):
            actual=original_stat(path,*args,**kwargs)
            if path==state:
                values=list(actual);values[4]=1000;return os.stat_result(values)
            return actual
        events=[]
        class UnadmittedRootBudget:
            @contextlib.contextmanager
            def repository_lock(self,owner):
                self.held=True;events.append('locked')
                try:yield
                finally:self.held=False;events.append('unlocked')
            def lt_publication_reservation(self):
                if not self.held:raise AssertionError('Root admission must be read under the original lock')
                events.append('read');return {'active':None}
        budget=UnadmittedRootBudget()
        def unit_identity(request_id,action):
            return {'unit':server.unit_name(request_id,action),'bootId':'12345678-1234-1234-1234-123456789abc'}
        with patch.object(server,'STATE',state),patch.object(server,'INBOX',inbox),patch.object(server,'RR',self.directory),patch.object(server,'ASSETS',self.directory/'assets'),patch.object(server,'read_regular',read),patch.object(server,'load_policy',return_value={}),patch.object(server,'verify_unit',side_effect=unit_identity),patch.object(Path,'stat',metadata),patch.object(server,'originals',return_value=(budget,None,None)) as engines,patch.object(server,'Worker',side_effect=AssertionError('No business worker before root admission')) as business:
            first=server.run('prepare-build',q['requestId'])
            self.assertEqual(first['code'],'ROOT_RESERVATION_BINDING');self.assertTrue(first['cleanup']['settled'])
            old=state/q['requestId'];intent=(old/'prepare-build.intent.json').read_bytes();failed=(old/'prepare-build.result.json').read_bytes()
            next_q={**q,'requestId':str(uuid4()),'releaseId':'release-second'}
            (inbox/(next_q['requestId']+'.json')).write_bytes(server.canonical(next_q))
            second=server.run('prepare-build',next_q['requestId'])
            self.assertEqual(second['code'],'ROOT_RESERVATION_BINDING')
            self.assertTrue(second['cleanup']['settled']);self.assertEqual(engines.call_count,2);self.assertFalse(business.called)
            self.assertEqual(events,['locked','read','unlocked']*2)
            self.assertEqual((old/'prepare-build.intent.json').read_bytes(),intent)
            self.assertEqual((old/'prepare-build.result.json').read_bytes(),failed)
            self.assertEqual(list(releases.iterdir()),[mother])
            prior={'requestId':q['requestId']}
            self.assertTrue(server.prior_slot_complete(prior))
            # Adjacent conditions retain the slot: unknown target, owned-key stage,
            # activation intent, or unconfirmed child termination.
            target=releases/q['releaseId'];target.mkdir()
            self.assertFalse(server.prior_slot_complete(prior));target.rmdir()
            key=server.sha(os.fsencode(target))[:12];stage=staging/('build-'+key+'-owned');stage.mkdir()
            self.assertFalse(server.prior_slot_complete(prior));stage.rmdir()
            (old/'activate.intent.json').write_text('{}')
            self.assertFalse(server.prior_slot_complete(prior));(old/'activate.intent.json').unlink()
            changed=json.loads(failed);changed['cleanup']['childrenTerminal']=False
            (old/'prepare-build.result.json').write_bytes(server.canonical(changed))
            self.assertFalse(server.prior_slot_complete(prior))

    def test_frozen_twenty_history_does_not_consume_five_managed_slots(self):
        releases=self.directory/'releases';releases.mkdir();state=self.directory/'state';state.mkdir()
        frozen={}
        for index in range(20):
            path=releases/('release-historic-'+str(index));path.mkdir();frozen[path.name]=path.lstat().st_ino
        (self.directory/'current').symlink_to(releases/'release-historic-0')
        policy={'directRollback':'release-historic-1'}
        with patch.object(server,'RR',self.directory),patch.object(server,'STATE',state),patch.object(server,'load_history',return_value=frozen):
            result=server.release_inventory(policy,prospective='release-next')
            self.assertEqual(len(result['historical']),20);self.assertEqual(len(result['managed']),3)
            # Frozen removals are allowed; additions/replacements are never adopted.
            (releases/'release-historic-19').rmdir()
            self.assertEqual(len(server.release_inventory(policy)['historical']),19)
            unknown=releases/'release-not-in-baseline';unknown.mkdir()
            with self.assertRaisesRegex(server.Refused,'UNKNOWN_RELEASE_DIRECTORY'):server.release_inventory(policy)
            unknown.rmdir()
            for index in range(3):
                path=releases/('release-managed-'+str(index));path.mkdir()
                folder=state/str(uuid4());folder.mkdir()
                server.save(folder/'release.json',{'releaseId':path.name,'ino':path.lstat().st_ino})
            self.assertEqual(len(server.release_inventory(policy)['managed']),5)
            with self.assertRaisesRegex(server.Refused,'RELEASE_RETENTION_FULL'):server.release_inventory(policy,prospective='release-sixth')
            original=releases/'release-historic-18';original.rename(self.directory/'old-frozen-directory');original.mkdir()
            with self.assertRaisesRegex(server.Refused,'FROZEN_HISTORY_REPLACED'):server.release_inventory(policy)

    def test_reverse_approved_subset_is_sorted_by_client_and_matches_worker(self):
        files=[]
        for name,raw in [('web/index.html',b'html'),('server/app/services/motion_tasks.py',b'python')]:
            path=self.directory/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(raw)
            files.append({'path':name,'oldSha256':None,'sha256':client.sha(raw),'bytes':len(raw)})
        manifest=self.directory/'manifest.json';manifest.write_bytes(client.canonical(files))
        with patch.object(client,'ROOT',self.directory):
            q=client.build_plan(manifest,self.directory,'release-old','release-new')
        self.assertEqual([f['path'] for f in q['files']],sorted(f['path'] for f in q['files']))
        from release_control import release_channel as v2_server, release_protection
        with patch.object(v2_server,'protection_v2',return_value=release_protection):
            v2_server.validate_plan({**q,'action':'prepare-build'})
        reversed_q={**q,'files':list(reversed(q['files']))}
        reversed_q['manifestSha256']=client.sha(client.canonical(client.manifest_metadata(reversed_q['files'])))
        with self.assertRaisesRegex(client.ChannelError,'PATH_ORDER'):client.validate_plan(reversed_q)
        with patch.object(v2_server,'protection_v2',return_value=release_protection),self.assertRaisesRegex(v2_server.Refused,'PATH_ORDER'):v2_server.validate_plan({**reversed_q,'action':'prepare-build'})


    def test_prepare_build_uses_pinned_supervisor_invocation(self):
        launch=server.launch_spec(self.plan['requestId'],'prepare-build')
        self.assertEqual(launch[0],'/usr/bin/systemd-run')
        self.assertIn('--property=WorkingDirectory=/',launch)
        self.assertIn('--property=MemoryMax=805306368',launch)
        self.assertEqual(launch[-3:],['/usr/local/libexec/bili-release-channel/release_channel.py','prepare-build',self.plan['requestId']])


class PinnedChannelTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.directory)

    def test_exact_pinned_real_modules_paths_parameters_cli_and_copy_cleanup(self):
        release_source = Path(os.environ['BILIUP_RELEASE_PINNED_SOURCE']).resolve()
        protected = release_source / 'scripts'
        engine_source = release_source / 'restic_backup.py'
        remote_source = protected / 'release_remote.sh'
        self.assertTrue(protected.is_dir(), 'Provide the original pinned release source tree')
        old={k:sys.modules.get(k) for k in ('restic_backup','shared_build','release_assets')}
        self.addCleanup(lambda:[sys.modules.__setitem__(k,v) if v is not None else sys.modules.pop(k,None) for k,v in old.items()])
        engine=server.load_module('restic_backup',engine_source,server.ENGINE_SHA)
        sb=server.load_module('shared_build',protected/'shared_build.py',server.PINS['shared_build.py'])
        assets=server.load_module('release_assets',protected/'release_assets.py',server.PINS['release_assets.py'])
        self.assertEqual(Path(sb.__file__),protected/'shared_build.py')
        self.assertEqual(Path(assets.__file__),protected/'release_assets.py')
        self.assertTrue(callable(engine.lt_joint_budget));self.assertTrue(callable(assets.verify_dist))
        args=sb.parser().parse_args(['build','--release-dir',str(server.RR/'releases/release-probe'),
             '--assets-root',str(server.ASSETS),'--require-cached-asset','8'*64])
        self.assertEqual(args.require_cached_asset,'8'*64)
        # Real executable starts at cwd=/, keeping its actual __file__. --help has no writes.
        result=subprocess.run([sys.executable,'-I','-S','-B',str(protected/'shared_build.py'),'--help'],cwd='/',capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stderr);self.assertIn('build',result.stdout)
        with patch.object(sys,'argv',[str(protected/'release_assets.py'),'--help']),contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as end:assets.main()
            self.assertEqual(end.exception.code,0)
        self.assertEqual(server.sha(remote_source.read_bytes()),server.PINS['release_remote.sh'])
        result=subprocess.run(['/bin/bash','-n',str(remote_source)],cwd='/',capture_output=True,timeout=10)
        self.assertEqual(result.returncode,0)
        source=self.directory/'finite-source';source.mkdir();(source/'one.txt').write_bytes(b'x'*4096)
        target=self.directory/'finite-copy';checks=[]
        assets.copy_tree(source,target,(),lambda pending=0:checks.append(pending))
        self.assertEqual(assets.scan(source),assets.scan(target));self.assertTrue(any(x>0 for x in checks))
        shutil.rmtree(target);self.assertFalse(target.exists())

if __name__ == "__main__":
    unittest.main(verbosity=2)
