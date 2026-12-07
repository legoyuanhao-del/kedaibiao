"""Run actual bash control flow + actual protection CLI, replacing OS/network endpoints.

The only shell source substitutions relocate its two fixed helper paths and the
fixed output root into the fixture. Service commands and HTTP have local fakes.
"""
import unittest,os,sys,json,subprocess,shlex
from pathlib import Path
from test_protection import ProtectionFixture,ROOT,h

class ShellPipelineTests(ProtectionFixture,unittest.TestCase):
    def shell_setup(self):
        bin=self.tmp/'bin';bin.mkdir();self.commands=self.tmp/'commands.jsonl'
        cfg={k:str(getattr(h,k)) for k in ('ROOT','RR','STATE','DATA','POLICY','SQL_ROOT','FULL_ROOT')}
        proxy=self.tmp/'helper.py'
        proxy.write_text('import sys,os,json\nfrom pathlib import Path\nsys.path.insert(0,'+repr(str(ROOT/'scripts'))+')\nfrom release_control import release_protection as h\nfor k,v in '+repr(cfg)+'.items():setattr(h,k,Path(v))\nh.UID=os.getuid();h.GID=os.getgid()\nread=h.read\nh.read=lambda p,owner=None:read(p,os.getuid() if owner==0 else owner)\nh.cli()\n')
        verifier=self.tmp/'verifier.py';verifier.write_text('pass\n')
        text=(ROOT/'scripts/release_control/release_remote_v2.sh').read_text()
        text=text.replace('/usr/local/libexec/bili-release-channel/release_protection.py',shlex.quote(str(proxy))).replace('/usr/local/libexec/bili-release-channel/verify_static_migration.py',shlex.quote(str(verifier))).replace('/var/backups/bili-db-pre-release-v2',shlex.quote(str(h.SQL_ROOT)))
        text=text.replace('/usr/bin/python3',shlex.quote(sys.executable))
        shell=self.tmp/'remote.sh';shell.write_text(text)
        fake='#!/usr/bin/env python3\n'+'''import sys,os,json
from pathlib import Path
a=sys.argv[1:];name=Path(sys.argv[0]).name
with open(os.environ['TEST_COMMANDS'],'a') as f:f.write(json.dumps([name,*a])+"\\n")
if name=='curl':
 p=Path(os.environ['TEST_DATA'])/'runtime/maintenance.json'
 if '--data' in a:p.write_text(json.dumps({'enabled':json.loads(a[a.index('--data')+1])['enabled']}))
 print(json.dumps({**json.loads(p.read_text()),'active_write_jobs':0}))
elif name=='systemctl':
 if a[0]=='show':print(os.environ['TEST_RR']+'/current/server')
 if a[0]=='restart' and os.environ.get('TEST_FAIL_FIRST'):
  p=Path(os.environ['TEST_DATA'])/'failed-once'
  if not p.exists():p.write_text('1');sys.exit(1)
elif name=='sudo':os.execvp(a[1],a[1:])
else:raise AssertionError(name)
'''
        for name in ('curl','systemctl','sudo'):
            p=bin/name;p.write_text(fake);p.chmod(0o755)
        envfile=self.tmp/'release.env';envfile.write_text('BILI_MAINTENANCE_TOKEN=synthetic-fixture-only\n');envfile.chmod(0o600)
        config=self.tmp/'config';config.mkdir()
        self.env={**os.environ,'PATH':str(bin)+':'+os.environ['PATH'],'BILI_RELEASE_ROOT':str(h.RR),'BILI_RELEASE_PYTHON':sys.executable,'BILI_PERSISTENT_DATA_DIR':str(h.DATA),'BILI_PERSISTENT_CONFIG_DIR':str(config),'BILI_RELEASE_ENV_FILE':str(envfile),'BILI_RELEASE_BUILD_COMMAND':'true','BILI_RELEASE_VALIDATE_COMMAND':'true','TEST_COMMANDS':str(self.commands),'TEST_DATA':str(h.DATA),'TEST_RR':str(h.RR)}
        p={'schema':'bili-release-protection-policy/v1','defaultMode':'sqlite','allowedModes':['sqlite','full'],'legacyNewRequests':False,'sqliteKeep':5,'sqliteRoot':str(h.SQL_ROOT),'fullKeep':2,'fullRoot':str(h.FULL_ROOT),'legacyResticReadonly':True}
        h.atomic(h.POLICY,{'releaseProtection':p,'controlBytes':65536,'reservationSchema':'bili-release-reservation/v1'})
        (h.ROOT/'requests').mkdir();(h.ROOT/'transactions'/self.q['requestId']).mkdir(parents=True)
        h.atomic(h.ROOT/'requests'/(self.q['requestId']+'.json'),self.q)
        h.atomic(h.ROOT/'transactions'/self.q['requestId']/'plan.json',{'planSha256':h.plan_sha(self.q)})
        h.atomic(h.ROOT/'reservation.json',{'schema':'bili-release-reservation/v1','revision':1,'heldBytes':131072,'controlHeldBytes':65536,'active':{'requestId':self.q['requestId'],'planSha256':h.plan_sha(self.q),'action':'activate','unit':'bili-release-'+self.q['requestId']+'-activate.service','bootId':'boot','phase':'admitted'}})
        (h.ROOT/'protection.lock').touch()
        return shell

    def test_A11_real_bash_cli_success(self):
        shell=self.shell_setup();p=subprocess.run(['/bin/bash',str(shell),'activate','--release-dir',str(h.RR/'releases/release-after'),'--protection-request',self.q['requestId']],env=self.env,capture_output=True,text=True,timeout=30)
        self.assertEqual(p.returncode,0,p.stderr);h.verify_result(self.q,'activate',True)
        rows=[json.loads(line)[0] for line in self.commands.read_text().splitlines()];self.assertEqual(set(rows),{'sudo','systemctl','curl'})

    def test_A12_real_bash_failure_auto_rollback(self):
        shell=self.shell_setup();self.env['TEST_FAIL_FIRST']='1';before=(h.DATA/'app.db').read_bytes()
        p=subprocess.run(['/bin/bash',str(shell),'activate','--release-dir',str(h.RR/'releases/release-after'),'--protection-request',self.q['requestId']],env=self.env,capture_output=True,text=True,timeout=30)
        self.assertNotEqual(p.returncode,0);h.verify_result(self.q,'activate',False)
        self.assertEqual(before,(h.DATA/'app.db').read_bytes())
