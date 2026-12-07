#!/usr/bin/env python3
"""正式上传只占用全新目标；使用隔离SSH/rsync替身验证真实mkdir原子门禁。"""
from pathlib import Path
import os,subprocess,tempfile,shutil,unittest
ROOT=Path(__file__).resolve().parents[2];REPORT=Path(os.environ['BILIUP_TEST_REPORT_DIR'])
class UploadClaim(unittest.TestCase):
    def test_existing_and_same_id_concurrent_upload_are_rejected_before_rsync(self):
        (REPORT/'runtime').mkdir(parents=True,exist_ok=True);base=Path(tempfile.mkdtemp(prefix='upload-',dir=REPORT/'runtime'))
        try:
            rr=base/'release-root';(rr/'releases/existing').mkdir(parents=True);(rr/'releases/existing/sentinel').write_text('must remain unchanged')
            (rr/'current').symlink_to(rr/'releases/existing');bin=base/'bin';bin.mkdir();key=base/'dummy-authorized-test-key';key.write_text('dummy');key.chmod(0o600)
            (bin/'ssh').write_text('#!/usr/bin/env python3\nimport sys,subprocess\ncommand=sys.argv[-1]\nif command.startswith("mkdir "):raise SystemExit(subprocess.call(["bash","-c",command]))\nif "release_remote.sh" in command:raise SystemExit(0)\nraise SystemExit(99)\n')
            (bin/'rsync').write_text('#!/usr/bin/env python3\nimport os,time\nwith open(os.environ["TEST_RSYNC_LOG"],"a")as f:f.write("rsync called\\n")\ntime.sleep(.3)\n')
            for file in bin.iterdir():file.chmod(0o755)
            env=dict(os.environ,PATH=str(bin)+os.pathsep+os.environ['PATH'],BILI_VPS_HOST='release.example.org',BILI_VPS_SSH_KEY=str(key),BILI_RELEASE_ROOT=str(rr),TEST_RSYNC_LOG=str(base/'rsync.log'))
            def command(name):return ['bash',str(ROOT/'scripts/release_deploy.sh'),'--release-id',name]
            existing=subprocess.run(command('existing'),env=env,capture_output=True,text=True)
            self.assertNotEqual(existing.returncode,0);self.assertFalse((base/'rsync.log').exists())
            self.assertEqual((rr/'releases/existing/sentinel').read_text(),'must remain unchanged')
            procs=[subprocess.Popen(command('same-new-id'),env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)for _ in range(2)]
            statuses=[]
            for proc in procs:proc.communicate();statuses.append(proc.returncode)
            self.assertEqual(statuses.count(0),1);self.assertEqual((base/'rsync.log').read_text().count('rsync called'),1)
            self.assertEqual((rr/'current').resolve(),rr/'releases/existing')
            env.pop('BILI_VPS_SSH_KEY');missing=subprocess.run(command('no-key'),env=env,capture_output=True,text=True)
            self.assertNotEqual(missing.returncode,0);self.assertFalse((rr/'releases/no-key').exists())
        finally:shutil.rmtree(base)
if __name__=='__main__':unittest.main(verbosity=2)
