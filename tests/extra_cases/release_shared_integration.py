#!/usr/bin/env python3
"""真实项目Vite→默认发布代码档案→禁npm回滚/离线恢复，服务均为隔离替身。"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
ROOT=Path(__file__).resolve().parents[2]
REPORT=Path(os.environ['BILIUP_TEST_REPORT_DIR'])
class ReleaseIntegration(unittest.TestCase):
    def test_default_archive_and_cacheless_rollback_and_restore(self):
        (REPORT/'runtime').mkdir(parents=True,exist_ok=True)
        base=Path(tempfile.mkdtemp(prefix='release-integration-',dir=REPORT/'runtime'))
        try:
            root=base/'release-root';new=root/'releases/new-real';old=root/'releases/old-ready'
            for p in (new/'scripts',old/'web/dist',root/'shared/data',root/'shared/config',base/'bin',base/'code-archives'):p.mkdir(parents=True)
            (old/'web/dist/index.html').write_text('actual already-built rollback HTML')
            (root/'current').symlink_to(old)
            shutil.copytree(ROOT/'web',new/'web',ignore=shutil.ignore_patterns('node_modules','dist','.env','.env.local','test-results','playwright-report'))
            scripts=('shared_build.py','restic_backup.py','backup_db.sh','release_assets.py','manage_release_assets.sh')
            for name in scripts:shutil.copy2(ROOT/'scripts'/name,new/'scripts'/name)
            fake_system=base/'bin/systemctl';fake_system.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >>"$TEST_SERVICE_LOG"\nexit 0\n');fake_system.chmod(0o755)
            gate=base/'gate';gate.write_text('false\n');password=base/'password';password.write_text('isolated-release-integration-password');password.chmod(0o600)
            env=dict(os.environ,PATH=str(base/'bin')+os.pathsep+os.environ['PATH'],BILI_RELEASE_ROOT=str(root),BILI_RELEASE_LOCAL_GATE_FILE=str(gate),BILI_RELEASE_SKIP_SYSTEMD_PATH_CHECK='1',BILI_RELEASE_PYTHON=shutil.which('python3'),BILI_RELEASE_VALIDATE_COMMAND='true',BILI_RELEASE_BACKUP_COMMAND='true',BILI_CODE_ARCHIVE_ROOT=str(base/'code-archives'),BILI_BUILD_ASSETS_ROOT=str(root/'shared/build-assets'),BILI_RESTIC_REPOSITORY=str(base/'repository'),RESTIC_PASSWORD_FILE=str(password),BILI_BACKUP_LOCK_FILE=str(base/'.repo.lock'),TEST_SERVICE_LOG=str(base/'service.log'))
            env.pop('BILI_RELEASE_BUILD_COMMAND',None);env.pop('BILI_RELEASE_CODE_ARCHIVE_COMMAND',None)
            restic=env.get('BILI_RESTIC_BIN','restic')
            subprocess.run([restic,'-r',env['BILI_RESTIC_REPOSITORY'],'init'],env=env,capture_output=True,text=True,check=True)
            def run(args,ok=True,environment=env):
                result=subprocess.run([str(x) for x in args],env=environment,capture_output=True,text=True)
                if ok:self.assertEqual(result.returncode,0,result.stdout+result.stderr)
                else:self.assertNotEqual(result.returncode,0,result.stdout+result.stderr)
                return result
            activated=run(['bash',ROOT/'scripts/release_remote.sh','activate','--release-dir',new])
            (REPORT/'default-activation-output.txt').write_text(activated.stdout+activated.stderr)
            self.assertEqual((root/'current').resolve(),new)
            self.assertFalse((new/'web/node_modules').exists())
            self.assertTrue((new/'web/dist/release-build.json').exists())
            ref=base/'code-archives/new-real';self.assertTrue((ref/'.complete.json').exists())
            # 只删除新构建清单不能降级legacy，且必须在任何源码变化前单独验证。
            binding=new/'web/dist/release-build.json';binding_bytes=binding.read_bytes();binding.unlink()
            run(['python3',ROOT/'scripts/release_assets.py','archive-release','--release-dir',new,'--archive-root',base/'code-archives','--name','missing-binding'],False)
            self.assertFalse((base/'code-archives/missing-binding/.complete.json').exists());binding.write_bytes(binding_bytes)
            # build结束后只有非package源码变化，也必须让归档拒绝；恢复原源码再只改dist独立拒绝。
            source=new/'web/src/main.js';original=source.read_bytes();source.write_bytes(original+b'\n// change after build\n')
            run(['python3',ROOT/'scripts/release_assets.py','archive-release','--release-dir',new,'--archive-root',base/'code-archives','--name','bad-source'],False)
            self.assertFalse((base/'code-archives/bad-source/.complete.json').exists());source.write_bytes(original)
            bundle=next((new/'web/dist/assets').glob('*.js'));original_bundle=bundle.read_bytes();bundle.write_bytes(original_bundle+b'\n// manual stale dist\n')
            run(['python3',ROOT/'scripts/release_assets.py','archive-release','--release-dir',new,'--archive-root',base/'code-archives','--name','bad-dist'],False)
            bundle.write_bytes(original_bundle)
            # 正式默认归档真实失败时：构建可成功，但代码引用不完成、current和服务保持原状。
            blocked=root/'releases/archive-blocked'
            shutil.copytree(new,blocked,symlinks=True,ignore=shutil.ignore_patterns('dist','node_modules'))
            wrong=base/'wrong-password';wrong.write_text('incorrect-isolated-password');wrong.chmod(0o600)
            before_services=(base/'service.log').read_bytes()
            run(['bash',ROOT/'scripts/release_remote.sh','activate','--release-dir',blocked],False,dict(env,RESTIC_PASSWORD_FILE=str(wrong)))
            self.assertEqual((root/'current').resolve(),new)
            self.assertEqual((base/'service.log').read_bytes(),before_services)
            self.assertEqual(gate.read_text().strip(),'false')
            self.assertFalse((base/'code-archives/archive-blocked/.complete.json').exists())
            # 正式默认流程也不得因构建后清单被删除而降级legacy。
            missing=root/'releases/missing-managed-binding'
            shutil.copytree(new,missing,symlinks=True,ignore=shutil.ignore_patterns('dist','node_modules'))
            delete_binding="python3 -c \"from pathlib import Path;Path('web/dist/release-build.json').unlink()\""
            run(['bash',ROOT/'scripts/release_remote.sh','activate','--release-dir',missing],False,dict(env,BILI_RELEASE_VALIDATE_COMMAND=delete_binding))
            self.assertEqual((root/'current').resolve(),new)
            self.assertEqual((base/'service.log').read_bytes(),before_services)
            self.assertFalse((base/'code-archives/missing-managed-binding/.complete.json').exists())
            # 已完成dist的回滚和正常代码恢复都不需要构建缓存、npm、node或网络。
            (root/'shared/build-assets').rename(base/'unavailable-shared-assets')
            for command in ('node','npm'):
                path=base/'bin'/command;path.write_text('#!/bin/sh\necho unexpected-tool >>"$TEST_TOOL_LOG"\nexit 99\n');path.chmod(0o755)
            offline=dict(env,HTTP_PROXY='http://127.0.0.1:1',HTTPS_PROXY='http://127.0.0.1:1',TEST_TOOL_LOG=str(base/'unexpected-tools'))
            restored=base/'offline-code'
            run(['python3',ROOT/'scripts/release_assets.py','restore','--archive-dir',ref,'--target',restored],environment=offline)
            self.assertEqual(hashlib.sha256((restored/'web/dist/index.html').read_bytes()).digest(),hashlib.sha256((new/'web/dist/index.html').read_bytes()).digest())
            run(['bash',ROOT/'scripts/release_remote.sh','rollback','--release-dir',old],environment=offline)
            self.assertEqual((root/'current').resolve(),old)
            self.assertEqual((old/'web/dist/index.html').read_text(),'actual already-built rollback HTML')
            self.assertFalse((base/'unexpected-tools').exists())
        finally:shutil.rmtree(base)
if __name__=='__main__':unittest.main(verbosity=2)
