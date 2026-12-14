import asyncio
import copy
from pathlib import Path
import sys
from unittest.mock import AsyncMock

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
import motion_auto_publish as auto
from app.services.motion_packages import validate_local_audit


def test_server_rechecks_precommitted_audit():
    scene = {'path':'assets/maker/scene.js', 'sha256':'a'*64}
    report = {'schema':'motion-player-audit/v1', 'sceneSha256':scene['sha256'],
              'reportSha256':'b'*64, 'completedSteps':dict.fromkeys(
                  ('desktop-light','desktop-dark','plugin-dark'), 2)}
    manifest = {'qa':{'machineAudit':report}, 'presentation':{'steps':[{}, {}]},
                'contentForm':{'framework':'motion-picture-form/v2'}}
    sha = auto.delivery.sha(auto.delivery.canonical(manifest['qa']))
    validate_local_audit(manifest, [scene], sha)
    with pytest.raises(ValueError, match='changed since task creation'):
        validate_local_audit(manifest, [scene], '0'*64)
    with pytest.raises(ValueError, match='scene or framework'):
        validate_local_audit(manifest, [{**scene, 'sha256':'c'*64}], sha)
    missing = copy.deepcopy(manifest)
    del missing['qa']['machineAudit']['completedSteps']['plugin-dark']
    with pytest.raises(ValueError, match='coverage'):
        validate_local_audit(missing, [scene], None)


def test_field_references_resolve_to_the_frozen_component():
    source = {'analysis': {'content_json': {'structure': {'components': [
        {'component_id':'first', 'items':[{'指标':'42'}]}, {'component_id':'other'}]}}}}
    binding = {'components':[{'componentId':'first'}]}
    check = lambda value: auto.validate_local_source_paths([{'fieldPaths':[value]}], source, binding)
    check('analysis.content_json.structure.components[0].items[0].指标')
    for path in ['components[1]', 'structure.components[0].items[3]', 'components[0].missing']:
        with pytest.raises(ValueError, match='未命中冻结组件'):
            check(path)


def test_wrong_source_stops_before_browser_or_upload(tmp_path, monkeypatch):
    source = {'video':{'bvid':'BV1234567890', 'page_number':1},
              'binding':{'analysisId':1, 'articleSha256':'0'*64},
              'analysis':{'id':1, 'content_markdown':'正文已改'}}
    path = tmp_path/'input.json'
    auto.delivery.save(path, source)
    monkeypatch.setattr(auto.checker, 'run', lambda *a, **kw: pytest.fail('browser ran'))
    with pytest.raises(ValueError, match='冻结指纹'):
        auto.audit(tmp_path, path, tmp_path/'maker', 'BV1234567890_p1')
    assert not (tmp_path/'local-intake.json').exists()


def test_unconfirmed_network_result_resumes_original_state(tmp_path, monkeypatch):
    transient = httpx.ReadTimeout('simulated lost receipt')
    result = {'status':'integrated', 'selected':True}
    publish = AsyncMock(side_effect=[transient, result])
    monkeypatch.setattr(auto, 'publish', publish)
    monkeypatch.setattr(auto.asyncio, 'sleep', AsyncMock())
    args = (None, 'unused', 'http://localhost', tmp_path, tmp_path/'auto-ready', 'BV1234567890_p1')
    assert asyncio.run(auto.publish_until_done(*args, 10)) == result
    assert [call.args for call in publish.await_args_list] == [args, args]
