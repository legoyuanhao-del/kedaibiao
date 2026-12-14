#!/usr/bin/env python3
"""One-shot local animation publisher. Validate the exact bytes before opening a server task."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile

import httpx

from export_component_motion_input import component_fingerprints

import motion_agent_selfcheck as checker
import motion_deliver as delivery
import motion_local_delivery as local
import motion_content_form as form
import motion_scene_interface as interface
from app.services.motion_packages import validate_local_source_paths


def checked_qa(ready):
    source_raw = interface.regular(ready/'input/input.json')
    submission = local.read(ready/'submission.json')
    report_raw = (ready/'check/selfcheck-result.json').read_bytes()
    report = interface.strict(report_raw)
    records = interface.file_records(interface.content_files(ready/'check/assembled', assembled=True))
    browser = report['browser']
    if (report.get('passed') is not True or browser.get('passed') is not True
            or report['files'] != records or report['sourceSha256'] != delivery.sha(source_raw)
            or report['sourceSha256'] != submission['sourceSha256']
            or report['formSha256'] != submission['maker']['content-form.json']['sha256']
            or report['sceneSha256'] != submission['maker']['scene.js']['sha256']
            or report['sceneSha256'] != records['assets/maker/scene.js']['sha256']):
        raise ValueError('机器检查报告与来源、场景或装配文件不一致')
    modes = ('desktop-light', 'desktop-dark', 'plugin-dark')
    steps = len(local.read(ready/'check/assembled/presentation.json')['steps'])
    actual = [(r['view'], r['step']) for r in browser['rows'] if r['naturalHeld'] is True]
    if actual != [(mode, n) for mode in modes for n in range(1, steps+1)]:
        raise ValueError('三种视图的逐步播放记录不完整')
    files = [{'path': name, **values} for name, values in records.items()]
    return {'schema': 'motion-qa/v1', 'passed': True,
            'articleSha256': interface.strict(source_raw)['binding']['articleSha256'],
            'filesSha256': delivery.sha(delivery.canonical(files)),
            'machineAudit': {'schema': 'motion-player-audit/v1',
                             'completedSteps': dict.fromkeys(modes, steps),
                             'sceneSha256': report['sceneSha256'],
                             'reportSha256': delivery.sha(report_raw)}}


def audit(directory, source_path, maker, video):
    raw = interface.regular(source_path)
    source = interface.strict(raw)
    if delivery.motion_identity(source['video']).get('videoKey') != video:
        raise ValueError('指定的 BV 和分 P 与离线输入不符')
    analysis = source['analysis']
    binding = source['binding']
    if (analysis['id'] != binding['analysisId']
            or delivery.sha(analysis['content_markdown'].encode()) != binding['articleSha256']
            or component_fingerprints(analysis['content_json']['structure']['components']) != binding['components']):
        raise ValueError('离线正文或组件与冻结指纹不一致')
    files = local.maker_files(maker, offline=True)
    validate_local_source_paths(interface.strict(files['content-form.json'])['steps'], source, binding)
    identity = {'sourceSha256': delivery.sha(raw), 'maker': interface.file_records(files)}
    ready = directory / 'auto-ready'
    if ready.exists():
        if local.read(ready/'submission.json') != identity:
            raise ValueError('此投递目录已绑定另一版本，请核对原任务')
        if local.read(ready/'qa.json') != checked_qa(ready):
            raise ValueError('已封存的审核摘要发生变化')
        return ready

    # Keep failed reports for correction. Only a completed audit is renamed to auto-ready.
    work = Path(tempfile.mkdtemp(prefix='audit-', dir=directory))
    inputs = work/'input'
    inputs.mkdir()
    (inputs/'input.json').write_bytes(raw)
    for name, content in files.items():
        path = work/'maker'/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    checker.run(inputs/'input.json', work/'maker', work/'check', keep_assembled=True)
    delivery.save(work/'submission.json', identity)
    delivery.save(work/'qa.json', checked_qa(work))
    work.rename(ready)
    return ready


async def publish(client, token, origin, directory, ready, video):
    snapshot = ready/'input/input.json'
    qa_sha = delivery.sha(interface.regular(ready/'qa.json'))
    receipt = await delivery.prepare_local(client, token, directory, origin, video, snapshot, audit_sha=qa_sha)
    if receipt['status'] == 'waiting_for_claim':
        return receipt
    _, current = local.state(directory)
    if current.get('machineAuditSha256') != qa_sha:
        raise ValueError('任务未绑定本次机器审核，请核对服务端版本')
    offline = local.read(snapshot)
    if (offline['binding'] != current['binding'] or offline['video'] != current['video']
            or offline['analysis']['content_markdown'] != current['analysis']['content_markdown']
            or offline['analysis']['content_json']['structure']['components'] !=
               current['analysis']['content_json']['structure']['components']):
        raise ValueError('服务器冻结来源与已检测版本不同，请核对原任务')
    assembled = ready/'check/assembled'
    expected = form.contract_api()['framework_support'](form.V2)
    if expected not in [receipt.get('contentFormSupport'), *(receipt.get('contentFormCompatibility') or [])]:
        raise ValueError('服务器尚未采用同版动画框架')
    title = local.read(assembled/'presentation.json')['title']
    result = await delivery.deliver(client, token, directory, assembled, ready/'qa.json', title,
                                    '结构化专题动画', {'name':'local-auto-publisher', 'version':'j28-standard-machine-v1'})
    if not result.get('selected') or result.get('status') != 'integrated':
        raise ValueError('已获取回执，但此作品未被选为当前版本')
    return result


async def publish_until_done(client, token, origin, directory, ready, video, wait_seconds):
    deadline = asyncio.get_running_loop().time() + wait_seconds
    delay = 2
    while True:
        try:
            result = await publish(client, token, origin, directory, ready, video)
            if result['status'] != 'waiting_for_claim':
                return result
        except (httpx.TransportError, httpx.HTTPStatusError) as exc:
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code not in {429,502,503,504}:
                raise
            result = {'status':'waiting_for_receipt', 'reason':type(exc).__name__}
        delivery.save(directory/'auto-result.json', result)
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return result
        await asyncio.sleep(min(delay, remaining))
        delay = min(delay * 2, 20)


def main():
    parser = argparse.ArgumentParser(description='本机机器审片。通过后按同一任务投递，结果保存到 STATE。')
    parser.add_argument('--video', required=True, type=delivery.checked_video)
    parser.add_argument('--input', required=True, type=Path)
    parser.add_argument('--maker', required=True, type=Path)
    parser.add_argument('--state-dir', required=True, type=Path)
    parser.add_argument('--base-url', default=os.getenv('PUBLIC_SITE_URL'))
    parser.add_argument('--token-file', type=Path, default=os.getenv('MOTION_TOKEN_FILE'))
    parser.add_argument('--check-only', action='store_true')
    parser.add_argument('--wait-seconds', type=int, default=180, help='排队或短暂网络中断时等待的秒数')
    args = parser.parse_args()
    if args.wait_seconds < 0:
        parser.error('等待秒数不能为负数')
    directory = args.state_dir.absolute()
    if not args.check_only and not (args.base_url and args.token_file):
        parser.error('发布需要 PUBLIC_SITE_URL 和 MOTION_TOKEN_FILE，或相应命令行选项')
    if any(p.is_symlink() for p in (directory, *directory.parents)):
        parser.error('STATE 路径不能是软链接')
    if directory.is_relative_to(args.maker.resolve()) or args.maker.resolve().is_relative_to(directory):
        parser.error('STATE 与 maker 目录必须分开')
    try:
        with delivery.transaction(directory):
            try:
                ready = audit(directory, args.input, args.maker, args.video)
                if args.check_only:
                    result = {'status':'machine_checked', 'uploaded':False}
                else:
                    origin = delivery.origin(args.base_url)
                    token = delivery.credential(args.token_file)
                    async def run():
                        async with httpx.AsyncClient(base_url=origin, timeout=60, follow_redirects=False) as client:
                            return await publish_until_done(client, token, origin, directory, ready, args.video, args.wait_seconds)
                    result = asyncio.run(run())
            except Exception as exc:
                message = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                if isinstance(exc, httpx.HTTPStatusError):
                    message = f'HTTP {exc.response.status_code} {exc.request.url.path}'
                delivery.save(directory/'auto-result.json', {'status':'stopped', 'reason':message})
                raise
            delivery.save(directory/'auto-result.json', result)
        print(json.dumps(result, ensure_ascii=False))
        return 3 if result['status'] in ('waiting_for_claim', 'waiting_for_receipt') else 0
    except BlockingIOError:
        print('同一 STATE 已有投递在执行', file=sys.stderr)
    except Exception:
        print('投递已停止，请查看 STATE/auto-result.json 和检查目录', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
