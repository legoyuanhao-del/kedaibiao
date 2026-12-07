"""Reviewed single-component work is a strict view of the full assigned source."""
import copy
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'scripts'))
import motion_local_delivery as local

class ReviewedSource(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="reviewed-view-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        allowed_root = patch.object(local, "REPORT_ROOTS", (self.root,))
        allowed_root.start()
        self.addCleanup(allowed_root.stop)

    def fixture(self, n):
        article = "隔离专题正文，供单组件审阅。"
        components = [{"componentId": name, "sha256": digit * 64}
                      for name, digit in (("selected", "b"), ("other", "c"))]
        source = {
            "schema": "component-motion-input/v1",
            "video": {"id": n, "bvid": "BV1234567890", "page_number": 1,
                      "title": "隔离视频", "creator_name": "测试UP", "published_at": "2026-01-01"},
            "binding": {"analysisId": n + 1000, "articleSha256": local.delivery.sha(article.encode()),
                        "components": components},
            "analysis": {"content_markdown": article},
        }
        view = {"kind": "reviewed fixture", "video": {**source["video"], "description": "审阅附带字段"},
                "binding": {**source["binding"], "components": [components[0]]},
                "analysis": source["analysis"], "quoteChoices": [article]}
        old = self.root / f"reviewed-{n}"
        local.save(old / "local-source.json", view)
        state = self.root / f"state-{n}"
        local.save(state / "input.json", source)
        local.save(state / "state.json", {"videoId": n, "origin": "https://example.invalid",
            "uploadKey": str(uuid.uuid4()), "claim": {"taskId": str(uuid.uuid4()), "attempt": 1,
            "inputSha256": local.delivery.sha((state / "input.json").read_bytes())}})
        request = self.root / f"request-{n}"
        local.request(state, request,framework=local.form.V1)
        maker = self.root / f"maker-{n}"
        maker.mkdir()
        shutil.copyfile(request / "job.json", maker / "job.json")
        scene = maker / "scene.js"
        scene.write_text("export default {prepareFrame(){},resize(){}};\n")
        form = local.form.blank(old / "local-source.json")
        form["theme"] = "审阅测试"
        form["steps"][0].update(name="第一步", summary="显示正文", fieldPaths=["structure.components[0]"],
            start=0, boundaryEnd=3, motionEnd=2, timeSource="authored")
        local.save(maker / "content-form.json", form)
        handoff = self.root / f"handoff-{n}"
        local.submit(maker, handoff)
        return state, handoff, old, view, source

    def test_reviewed_packages_normalize_only_video_and_receipt_is_idempotent(self):
        for n in (258, 26):
            state, handoff, old, view, source = self.fixture(n)
            view_path = old / "local-source.json"
            previous = old / "assembled"
            local.form.compile_input(view_path, handoff / "content-form.json",
                                     handoff / "scene.js", old / "compiled", previous)
            result = local.receive(state, handoff, view_path)
            self.assertEqual(result, local.receive(state, handoff, view_path))
            assets = state / "accepted/assembled"
            before = {p.relative_to(previous).as_posix(): p.read_bytes()
                      for p in previous.rglob("*") if p.is_file()}
            after = {p.relative_to(assets).as_posix(): p.read_bytes()
                     for p in assets.rglob("*") if p.is_file()}
            self.assertEqual(before.keys(), after.keys())
            changed = {name for name in before if before[name] != after[name]}
            self.assertEqual(changed, {"assets/content-slots.json", "assets/content-slots.js",
                                      "assets/form-declaration.json", "interface-lock.json"})
            before_slots = json.loads(before["assets/content-slots.json"])
            after_slots = json.loads(after["assets/content-slots.json"])
            self.assertEqual({**before_slots, "video": source["video"]}, after_slots)
            self.assertEqual(after_slots["binding"], view["binding"])
            local.form.contract_api()["validate"](local.read(assets / "assets/form-declaration.json"),
                local.read(assets / "presentation.json"), after.__getitem__, source)
            self.assertEqual(result["taskBinding"]["inputSha256"], local.delivery.sha((state / "input.json").read_bytes()))
            rows = [{"path": name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
                    for name, raw in sorted(before.items())]
            evidence = []
            for kind in ("visual", "interaction", "source"):
                record = old / f"{kind}.txt"
                record.write_text(f"synthetic evidence reference for {kind}")
                evidence.append({"kind": kind, "path": str(record),
                                 "sha256": hashlib.sha256(record.read_bytes()).hexdigest()})
            qa = old / "qa.json"
            local.save(qa, {"schema": "motion-qa/v1", "passed": True, "binding": view["binding"],
                "articleSha256": view["binding"]["articleSha256"],
                "filesSha256": local.delivery.sha(local.delivery.canonical(rows)), "evidence": evidence})
            with self.assertRaisesRegex(ValueError, "QA is absent, failed, stale"):
                local.qa_ready(state, qa)

    def test_invalid_views_rejected(self):
        state,handoff,old,view,source=self.fixture(258)
        bad=[]
        x=copy.deepcopy(view);x['video']['title']='wrong';bad.append(x)
        x=copy.deepcopy(view);x['analysis']['content_markdown']+='wrong';bad.append(x)
        x=copy.deepcopy(view);x['binding']['articleSha256']='0'*64;bad.append(x)
        x=copy.deepcopy(view);x['binding']['components'][0]['sha256']='0'*64;bad.append(x)
        x=copy.deepcopy(view);x['binding']['components']*=2;bad.append(x)
        x=copy.deepcopy(view);x['quoteChoices']=['a fabricated quotation'];bad.append(x)
        x=copy.deepcopy(view);x['video']['unrecognizedOutputField']='wrong';bad.append(x)
        x=copy.deepcopy(view);x['presentation']={};bad.append(x)
        for i,value in enumerate(bad):
            path=self.root/('bad-'+str(i)+'.json');local.save(path,value)
            with self.subTest(i=i),self.assertRaises(ValueError):local.receive(state,handoff,path)

    def test_parent_and_recovery_cannot_change_view(self):
        state,handoff,old,view,source=self.fixture(258)
        local.receive(state,handoff,old/'local-source.json')
        changed=copy.deepcopy(view);changed['kind']+=' different inert view'
        path=self.root/'changed.json';local.save(path,changed)
        with self.assertRaisesRegex(ValueError,'RECEIVE_ALREADY_DIFFERENT'):local.receive(state,handoff,path)
        (state/'local-receive.json').unlink()
        with self.assertRaisesRegex(ValueError,'ACCEPTED_VIEW_CHANGED'):local.receive(state,handoff,path)
        self.assertEqual(local.receive(state,handoff,old/'local-source.json')['status'],'awaiting_real_qa')
        snapshot=state/'accepted/normalized-source.json';raw=snapshot.read_bytes();snapshot.write_bytes(raw+b' ')
        with self.assertRaisesRegex(ValueError,'ACCEPTED_VIEW_CHANGED'):local.receive(state,handoff,old/'local-source.json')
        snapshot.write_bytes(raw)
        info=local.read(state/'state.json');info['packageSha256']='f'*64;local.save(state/'state.json',info)
        with self.assertRaisesRegex(ValueError,'SEALED_ATTEMPT'):local.receive(state,handoff,old/'local-source.json')
        info.pop('packageSha256');local.save(state/'state.json',info)
        info=local.read(state/'state.json');info['claim']['inputSha256']='0'*64;local.save(state/'state.json',info)
        with self.assertRaisesRegex(ValueError,'frozen input changed'):local.receive(state,handoff,old/'local-source.json')

if __name__=='__main__':unittest.main()
