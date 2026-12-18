#!/usr/bin/env python3
"""准确版本归档与依赖独立复用的隔离实测；真实restic，不连接VPS。"""
import importlib.util
import copy
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
REPORT=Path(os.environ['BILIUP_TEST_REPORT_DIR'])
sys.path.insert(0, str(ROOT / 'scripts'))
spec=importlib.util.spec_from_file_location('release_assets',ROOT/'scripts/release_assets.py')
assets=importlib.util.module_from_spec(spec);spec.loader.exec_module(assets)

class ReleaseAssetsTest(unittest.TestCase):
    def setUp(self):
        (REPORT/'runtime').mkdir(parents=True,exist_ok=True)
        self.base=Path(tempfile.mkdtemp(prefix='archives-',dir=REPORT/'runtime'))
        self.repo=self.base/'repository';self.refs=self.base/'refs';self.release=self.base/'original-release'
        self.password=self.base/'password';self.password.write_text('isolated-test-archive-password');self.password.chmod(0o600)
        self.restic=os.environ.get('BILI_RESTIC_BIN','restic')
        self.env=dict(os.environ,BILI_RESTIC_REPOSITORY=str(self.repo),RESTIC_PASSWORD_FILE=str(self.password),BILI_BACKUP_LOCK_FILE=str(self.base/'.repo.lock'))
        subprocess.run([self.restic,'-r',str(self.repo),'init'],env=self.env,capture_output=True,text=True,check=True)
        (self.release/'web/dist/assets').mkdir(parents=True)
        (self.release/'web/dist/index.html').write_text('<html><script src="/assets/old-hotfix.js"></script></html>')
        (self.release/'web/dist/assets/old-hotfix.js').write_text('console.log("actual historical hotfix")')
        (self.release/'old-hotfix.py').write_text('# unique runtime patch\n')
        (self.release/'old-hotfix.py').chmod(0o755)
        (self.release/'empty/deep-empty').mkdir(parents=True)
        (self.release/'link-to-hotfix').symlink_to('old-hotfix.py')
        (self.release/'data').symlink_to('/exact/original/shared/data')
        (self.release/'config').symlink_to('/exact/original/shared/config')
        (self.release/'.venv').symlink_to('/exact/original/shared/.venv')
        (self.release/'web/node_modules/.bin').mkdir(parents=True)
        (self.release/'web/node_modules/vite/bin').mkdir(parents=True)
        (self.release/'web/node_modules/vite/bin/vite.js').write_text('#!node\n')
        (self.release/'web/node_modules/vite/bin/vite.js').chmod(0o755)
        (self.release/'web/node_modules/.bin/vite').symlink_to('../vite/bin/vite.js')
        (self.release/'web/package.json').write_text('{"scripts":{"build":"vite build"}}')
        (self.release/'web/package-lock.json').write_text('{"lockfileVersion":3}')
    def tearDown(self):shutil.rmtree(self.base)
    def cli(self,*args,ok=True,env=None):
        result=subprocess.run([sys.executable,'-B',str(ROOT/'scripts/release_assets.py'),*map(str,args)],env=env or self.env,capture_output=True,text=True)
        if ok:self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        else:self.assertNotEqual(result.returncode,0,result.stdout+result.stderr)
        return result
    def archive(self):
        self.cli('archive-deps','--asset-dir',self.release/'web/node_modules','--archive-root',self.refs,'--name','one-dependency')
        self.cli('archive-release','--legacy-observed','--release-dir',self.release,'--archive-root',self.refs,'--name','old-version')
    def test_full_historical_reconstruction_and_code_only_offline(self):
        before=assets.scan(self.release)
        inspected=json.loads(self.cli('inspect','--legacy-observed','--release-dir',self.release).stdout)
        self.assertEqual(inspected['entries'],before)
        self.assertEqual(inspected['tree_sha256'],assets.fingerprint(before))
        self.archive()
        # 第二套相同依赖的代码点不再包含node_modules。
        second=self.base/'another-release';shutil.copytree(self.release,second,symlinks=True)
        (second/'old-hotfix.py').write_text('# different actual hotfix\n');(second/'old-hotfix.py').chmod(0o755)
        self.cli('archive-release','--legacy-observed','--release-dir',second,'--archive-root',self.refs,'--name','other-version')
        code_ref=json.loads((self.refs/'old-version/archive.json').read_text())
        raw=subprocess.check_output([self.restic,'-r',str(self.repo),'ls','--json',code_ref['snapshot_id']],env=self.env,text=True)
        self.assertNotIn('/payload/tree/web/node_modules',raw)
        snapshots=json.loads(subprocess.check_output([self.restic,'-r',str(self.repo),'snapshots','--json'],env=self.env,text=True))
        self.assertEqual(len([x for x in snapshots if 'dependencies' in x.get('tags',[])]),1)
        self.assertTrue(all('pinned'in x['tags'] and 'biliup-code-assets'in x['tags'] for x in snapshots))
        # 不存在共享依赖，npm和网络禁用环境也能恢复已构建页面。
        shutil.rmtree(self.release/'web/node_modules')
        npm_bin=self.base/'disabled-bin';npm_bin.mkdir();(npm_bin/'npm').write_text('#!/bin/sh\nexit 99\n');(npm_bin/'npm').chmod(0o755)
        offline=dict(self.env,PATH=str(npm_bin)+os.pathsep+os.environ['PATH'],HTTP_PROXY='http://127.0.0.1:1',HTTPS_PROXY='http://127.0.0.1:1')
        restored=self.base/'runtime-code'
        self.cli('restore','--archive-dir',self.refs/'old-version','--target',restored,env=offline)
        self.assertFalse((restored/'web/node_modules').exists())
        self.assertEqual((restored/'web/dist/assets/old-hotfix.js').read_text(),'console.log("actual historical hotfix")')
        self.assertEqual(os.readlink(restored/'data'),'/exact/original/shared/data')
        self.assertEqual(assets.scan(restored),[e for e in before if not(e['path']=='web/node_modules' or e['path'].startswith('web/node_modules/'))])
        full=self.base/'exact-old-release'
        self.cli('restore','--archive-dir',self.refs/'old-version','--dependency-archive',self.refs/'one-dependency','--target',full)
        self.assertEqual(assets.scan(full),before)
        self.cli('restore','--snapshot-id',code_ref['snapshot_id'],'--target',self.base/'no-ref','--work-root',self.base)
        self.assertTrue((self.base/'no-ref/web/dist/index.html').exists())
        listed=json.loads(self.cli('list').stdout)
        depid=next(x['id'] for x in listed if 'dependencies'in x.get('tags',[]))
        needed=code_ref['split_assets'][0]['tree_sha256']
        self.assertTrue(any('provides:'+needed in x.get('tags',[]) for x in listed if x['id']==depid))
        shutil.rmtree(self.refs)
        self.cli('restore','--snapshot-id',code_ref['snapshot_id'],'--dependency-snapshot-id',depid,'--target',self.base/'no-ref-exact','--work-root',self.base)
        self.assertEqual(assets.scan(self.base/'no-ref-exact'),before)
    def test_missing_dist_incomplete_refs_wrong_deps_and_existing_target_rejected(self):
        self.archive()
        self.cli('restore','--archive-dir',self.refs/'old-version','--target',self.release,ok=False)
        missing=self.release/'web/dist/assets/old-hotfix.js';missing.unlink()
        self.cli('archive-release','--legacy-observed','--release-dir',self.release,'--archive-root',self.refs,'--name','missing-dist',ok=False)
        self.assertFalse((self.refs/'missing-dist/.complete.json').exists())
        extra=self.base/'wrong-deps';extra.mkdir();(extra/'wrong.js').write_text('not original dependencies')
        self.cli('archive-deps','--asset-dir',extra,'--archive-root',self.refs,'--name','wrong-dependencies')
        self.cli('restore','--archive-dir',self.refs/'old-version','--dependency-archive',self.refs/'wrong-dependencies','--target',self.base/'wrong-full',ok=False)
        self.assertFalse((self.base/'wrong-full').exists())
        (self.refs/'old-version/.complete.json').unlink()
        self.cli('restore','--archive-dir',self.refs/'old-version','--target',self.base/'partial',ok=False)
    def test_external_dist_index_and_required_cdn_assets_rejected(self):
        outside=self.base/'external-dist';shutil.copytree(self.release/'web/dist',outside)
        shutil.rmtree(self.release/'web/dist');(self.release/'web/dist').symlink_to(outside)
        self.cli('archive-release','--legacy-observed','--release-dir',self.release,'--archive-root',self.refs,'--name','external-dist',ok=False)
        (self.release/'web/dist').unlink();shutil.copytree(outside,self.release/'web/dist')
        index=self.release/'web/dist/index.html';index.unlink();index.symlink_to(outside/'index.html')
        self.cli('archive-release','--legacy-observed','--release-dir',self.release,'--archive-root',self.refs,'--name','external-index',ok=False)
        index.unlink();index.write_text('<script src="https://cdn.example.test/runtime.js"></script>')
        self.cli('archive-release','--legacy-observed','--release-dir',self.release,'--archive-root',self.refs,'--name','external-runtime',ok=False)
        self.assertFalse(self.refs.exists())

    def test_actual_env_and_project_auth_files_rejected_without_silent_loss(self):
        for name in ('.env.production','.env.local','.npmrc'):
            path=self.release/'web'/name;path.write_text('ISOLATED_SENTINEL_MUST_NOT_ARCHIVE')
            result=self.cli('archive-release','--legacy-observed','--release-dir',self.release,'--archive-root',self.refs,'--name','secret-'+name.replace('.','-'),ok=False)
            self.assertNotIn('ISOLATED_SENTINEL_MUST_NOT_ARCHIVE',result.stdout+result.stderr)
            self.assertTrue(path.exists());path.unlink()
        outside=self.base/'outside-env';outside.mkdir()
        linked=self.release/'web/.env.linked';linked.symlink_to(outside,target_is_directory=True)
        result=self.cli('archive-release','--legacy-observed','--release-dir',self.release,'--archive-root',self.refs,'--name','secret-dir-link',ok=False)
        self.assertTrue(linked.is_symlink());linked.unlink()
        self.assertFalse(self.refs.exists())

    def test_repository_latest_resolution_happens_under_copy_lock(self):
        import fcntl
        from unittest.mock import patch
        latest=self.base/'latest';latest.symlink_to(self.repo,target_is_directory=True)
        environment=dict(self.env,BILI_RESTIC_REPOSITORY=str(latest))
        original=assets.Restic
        observed=[]
        def checked_constructor():
            with Path(environment['BILI_BACKUP_LOCK_FILE']).open('r+') as stream:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
            restic=original()
            self.assertEqual(restic.command[restic.command.index('-r')+1],str(self.repo.resolve()))
            observed.append(True)
            return restic
        with patch.dict(os.environ,environment),patch.object(assets,'Restic',checked_constructor):
            lock=Path(environment['BILI_BACKUP_LOCK_FILE']);lock.touch(mode=0o600)
            with lock.open('r+') as stream:
                fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
                with self.assertRaises(assets.BackupError):
                    with assets.locked_restic():
                        self.fail('共同副本锁已占用时不能进入Restic构造/解析latest')
                self.assertEqual(observed,[])
            with assets.locked_restic() as restic:
                self.assertEqual(json.loads(restic.run(['snapshots','--json'])),[])
        self.assertEqual(observed,[True])

    @unittest.skipUnless(sys.platform=='darwin' and hasattr(os,'lchmod'),'真实0777链接还原用例要求Darwin lchmod；不冒称Linux支持')
    def test_darwin_linux_link_modes_real_restic_normal_and_exact_restore(self):
        protected=self.base/'untouched-runtime-target';protected.mkdir(mode=0o710)
        target_file=protected/'entity.txt';target_file.write_text('ISOLATED_TARGET_ENTITY_MUST_NOT_CHANGE');target_file.chmod(0o640)
        (self.release/'data').unlink();(self.release/'data').symlink_to(protected,target_is_directory=True)
        (self.release/'dangling-runtime').symlink_to('missing-original-runtime')
        for entry in assets.scan(self.release):
            if entry['type']=='symlink':os.lchmod(self.release/entry['path'],0o777)
        before=assets.scan(self.release);protected_before=assets.scan(protected)
        link_target_before={'mode':stat.S_IMODE((self.release/'old-hotfix.py').stat().st_mode),'sha256':assets.sha(self.release/'old-hotfix.py')}
        self.archive()
        code_ref=json.loads((self.refs/'old-version/archive.json').read_text())
        # 显式保留未经修复的真实restic结果，证明当前平台确实重现权限差异。
        raw=self.base/'raw-restic'
        restored=subprocess.run([self.restic,'-r',str(self.repo),'restore',code_ref['snapshot_id'],'--target',str(raw)],env=self.env,capture_output=True,text=True)
        self.assertEqual(restored.returncode,0,restored.stdout+restored.stderr)
        payload=raw/'payload';manifest=json.loads((payload/'manifest.json').read_text())
        actual=assets.scan(payload/'tree')
        differences=[{'expected':wanted,'actual':found} for wanted,found in zip(manifest['entries'],actual) if wanted!=found]
        self.assertTrue(differences,'本机真实restic没有重现链接mode差异，不能把模拟当现场事实')
        for difference in differences:
            self.assertEqual(difference['expected']['type'],'symlink')
            self.assertEqual(dict(difference['actual'],mode=difference['expected']['mode']),difference['expected'])
        with self.assertRaises(assets.BackupError):assets.validate_payload(payload,code_ref['manifest_sha256'])
        assets.restore_symlink_modes(payload/'tree',manifest['entries'])
        assets.validate_payload(payload,code_ref['manifest_sha256'])
        self.assertEqual(assets.scan(payload/'tree'),manifest['entries'])
        normal=self.base/'normal-with-exact-link-modes'
        self.cli('restore','--archive-dir',self.refs/'old-version','--target',normal)
        expected_normal=[entry for entry in before if not(entry['path']=='web/node_modules' or entry['path'].startswith('web/node_modules/'))]
        self.assertEqual(assets.scan(normal),expected_normal)
        combined=self.base/'exact-with-bin-link-modes'
        self.cli('restore','--archive-dir',self.refs/'old-version','--dependency-archive',self.refs/'one-dependency','--target',combined)
        self.assertEqual(assets.scan(combined),before)
        self.assertEqual(stat.S_IMODE((combined/'web/node_modules/.bin/vite').lstat().st_mode),0o777)
        self.assertTrue((combined/'dangling-runtime').is_symlink())
        self.assertFalse((combined/'dangling-runtime').exists())
        self.assertEqual(os.readlink(combined/'data'),str(protected))
        copied=self.base/'explicit-copy';assets.copy_tree(self.release,copied)
        self.assertEqual(assets.scan(copied),before)
        self.assertEqual(assets.scan(self.release),before)
        self.assertEqual(assets.scan(protected),protected_before)
        self.assertEqual({'mode':stat.S_IMODE((self.release/'old-hotfix.py').stat().st_mode),'sha256':assets.sha(self.release/'old-hotfix.py')},link_target_before)
        evidence={'platform':sys.platform,'status':'pass','restic_version':subprocess.check_output([self.restic,'version'],text=True).strip(),
                  'source_entries':len(before),'raw_differences':differences,'normal_full_entries_equal':True,'combined_full_entries_equal':True,
                  'copy_full_entries_equal':True,'runtime_target_entries_unchanged':True,'ordinary_target_mode_and_sha_unchanged':True,
                  'normal_tree_sha256':assets.fingerprint(assets.scan(normal)),'combined_tree_sha256':assets.fingerprint(assets.scan(combined)),
                  'original_tree_sha256':assets.fingerprint(before)}
        log=REPORT/('symlink-metadata-local-'+str(os.getpid())+'.json');log.write_text(json.dumps(evidence,ensure_ascii=False,indent=2)+'\n')
        print('Darwin真实restic补项证据：'+str(log),flush=True)

    def test_link_mode_repair_preflight_rejects_other_corruption_without_chmod(self):
        protected=self.base/'protected-entity';protected.write_text('ENTITY_MUST_NOT_CHANGE');protected.chmod(0o640)
        untouched=(stat.S_IMODE(protected.stat().st_mode),assets.sha(protected))
        cases=('path','bytes','file-mode','directory-mode','link-target','link-type','extra-path','missing-path')
        for case in cases:
            with self.subTest(case=case):
                payload=self.base/('corrupt-'+case);tree=payload/'tree';tree.mkdir(parents=True)
                (tree/'child').mkdir()
                # umask 077 创建的目录本来就是 0700。明确初态，确保下面的 0700 确实篡改了权限。
                (tree/'child').chmod(0o750)
                (tree/'target.txt').write_text('original bytes');(tree/'target.txt').chmod(0o640)
                link=tree/'00-link';link.symlink_to(protected)
                expected=assets.scan(tree)
                if case=='path':(tree/'target.txt').rename(tree/'renamed.txt')
                elif case=='bytes':(tree/'target.txt').write_text('corrupted bytes')
                elif case=='file-mode':(tree/'target.txt').chmod(0o600)
                elif case=='directory-mode':(tree/'child').chmod(0o700)
                elif case=='link-target':link.unlink();link.symlink_to('different-target')
                elif case=='link-type':link.unlink();link.write_text('not a symlink')
                elif case=='extra-path':(tree/'extra').mkdir()
                else:(tree/'target.txt').unlink()
                wanted=copy.deepcopy(expected)
                for entry in wanted:
                    if entry['type']=='symlink':entry['mode']=0o755 if entry['mode']!=0o755 else 0o777
                manifest={'format':assets.FORMAT,'kind':'dependencies','entries':expected,'tree_sha256':assets.fingerprint(expected)}
                (payload/'manifest.json').write_text(json.dumps(manifest))
                with patch.object(assets,'set_symlink_mode',side_effect=AssertionError('必须先核全部非linkmode差异')) as chmod:
                    with self.assertRaises(assets.BackupError):assets.restore_symlink_modes(tree,wanted)
                    chmod.assert_not_called()
                with self.assertRaises(assets.BackupError):assets.validate_payload(payload)
                self.assertEqual((stat.S_IMODE(protected.stat().st_mode),assets.sha(protected)),untouched)

    def test_unsupported_symlink_mode_difference_fails_without_touching_target(self):
        root=self.base/'unsupported-link-platform';root.mkdir()
        target=self.base/'unsupported-target';target.write_text('target bytes stay');target.chmod(0o640)
        link=root/'link';link.symlink_to(target)
        original=assets.scan(root);wanted=copy.deepcopy(original)
        for entry in wanted:
            if entry['type']=='symlink':entry['mode']=0o755 if entry['mode']!=0o755 else 0o777
        before_target=(stat.S_IMODE(target.stat().st_mode),assets.sha(target))
        # Linux通常不能表达非0777链接mode；本机也独立模拟该系统能力，不冒称Linux实跑。
        with patch.object(assets.os,'lchmod',None,create=True),patch.object(assets.os,'supports_follow_symlinks',set()):
            with self.assertRaisesRegex(assets.BackupError,'平台不支持'):assets.restore_symlink_modes(root,wanted)
        self.assertEqual(assets.scan(root),original)
        self.assertEqual((stat.S_IMODE(target.stat().st_mode),assets.sha(target)),before_target)

    def test_data_backup_stays_separate_and_daily_retention_cannot_forget_code(self):
        self.archive()
        data=self.base/'business-data';config=self.base/'business-config';data.mkdir();config.mkdir()
        for name in ('app.db','llm_calls.db'):
            with sqlite3.connect(data/name) as db:db.execute('create table probe(value text)')
        for i in range(6):
            with sqlite3.connect(data/'app.db') as db:db.execute('insert into probe values(?)',(str(i),))
            result=subprocess.run(['python3',str(ROOT/'scripts/restic_backup.py'),'backup','--source-dir',str(data),'--config-dir',str(config),'--backup-root',str(self.base/'daily'),'--name','day-'+str(i)],env=self.env,capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        snapshots=json.loads(subprocess.check_output([self.restic,'-r',str(self.repo),'snapshots','--json'],env=self.env,text=True))
        daily=next(s for s in snapshots if 'daily' in s.get('tags',[]))
        daily_files=subprocess.check_output([self.restic,'-r',str(self.repo),'ls','--json',daily['id']],env=self.env,text=True)
        self.assertNotIn('node_modules',daily_files)
        result=subprocess.run(['python3',str(ROOT/'scripts/restic_backup.py'),'prune'],env=self.env,capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.cli('restore','--archive-dir',self.refs/'old-version','--dependency-archive',self.refs/'one-dependency','--target',self.base/'after-prune')
        self.assertTrue((self.base/'after-prune/web/dist/index.html').exists())

if __name__=='__main__':unittest.main(verbosity=2)
