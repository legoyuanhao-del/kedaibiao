#!/usr/bin/env python3
"""轻量 review 冒烟与机械封包；不读取图片正文，不调用模型。"""
import argparse, hashlib, json, os, pathlib, subprocess, sys, time
from delivery_audit import audit as audit_delivery
from delivery_binding import verify_input_snapshot


def sha(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def load(path, default=None):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text())
    except Exception:
        return default


def main():
    p = argparse.ArgumentParser()
    p.add_argument('command', choices=['smoke', 'pack'])
    p.add_argument('batch', type=pathlib.Path)
    p.add_argument('article')
    p.add_argument('--review', type=pathlib.Path, required=True)
    p.add_argument('--node', default='/opt/homebrew/opt/node@22/bin/node')
    p.add_argument('--chrome', default=os.environ.get('OM_CHROME', ''))
    p.add_argument('--cdp', default=os.environ.get('OM_CDP', ''))
    p.add_argument('--port', type=int, default=8921)
    p.add_argument('--delivery', type=pathlib.Path, help='按篇交付清单；pack 默认读取 batch/delivery.json')
    args = p.parse_args()
    batch, article = args.batch.resolve(), args.article
    portable = batch / 'portable' / 'articles' / article
    target = args.review / 'articles' / article
    names = sorted({str(x.relative_to(portable)) for x in portable.rglob('*') if x.is_file()} | {str(x.relative_to(target)) for x in target.rglob('*') if x.is_file()})
    if not names or not {'index.html', 'data.js', 'scene.js'}.issubset(names):
        raise SystemExit('缺少完整场景，不能对空目录报告一致')
    comparisons = []
    for name in names:
        a, b = portable / name, target / name
        same = a.exists() and b.exists() and sha(a) == sha(b)
        comparisons.append({'file': name, 'same': same})
        if not same:
            raise SystemExit(f'文件不一致，禁止用冒烟代替场景 QA: {name}')
    if args.command == 'smoke':
        env = os.environ.copy()
        env.update({'ARTICLE': article, 'BASE_URL': f'http://127.0.0.1:{args.port}', 'OUT': str(batch / 'qa' / f'K-{article}-light-review.json'), 'OM_CHROME': args.chrome, 'OM_CDP': args.cdp})
        log = (batch / 'qa' / f'K-{article}-light-review.log').open('w')
        server = subprocess.Popen([sys.executable, '-m', 'http.server', str(args.port), '--bind', '127.0.0.1'], cwd=args.review, stdout=log, stderr=subprocess.STDOUT)
        try:
            time.sleep(.7)
            result = subprocess.run([args.node, str(pathlib.Path(__file__).with_name('review-smoke.mjs'))], cwd=args.review.parent, env=env, stdout=log, stderr=subprocess.STDOUT)
            if result.returncode:
                raise SystemExit(result.returncode)
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill(); server.wait()
        log.close()
        print(f'[✅] {article} 文件逐字节一致；播放器冒烟通过（加载/翻一步/seek/横竖切换）')
        return
    # Upload checks are mandatory for pack; smoke remains a scene reuse check.
    try:
        source_input = verify_input_snapshot(batch, article, portable)
        delivery = audit_delivery(args.delivery or batch / 'delivery.json', source_scene=portable, article=article)
    except (ValueError, KeyError, OSError) as exc:
        raise SystemExit(f'交付检查失败（尚未生成新封包摘要）: {exc}')
    delivery['article_binding']['frozen_input'] = source_input
    (batch / 'delivery-audit.json').write_text(json.dumps(delivery, ensure_ascii=False, indent=2))
    timing = load(batch / 'timing.json', {})
    qa = load(batch / 'qa' / f'K-{article}-scene-qa.json', {})
    files = []
    for path in sorted(portable.rglob('*')):
        if path.is_file():
            files.append({'path': str(path.relative_to(portable)), 'bytes': path.stat().st_size, 'sha256': sha(path)})
    summary = {
        'batch_id': batch.name, 'article': article, 'scene_files_byte_identical': comparisons,
        'timing': {'started_at': timing.get('started_at'), 'finished_at': timing.get('finished_at'), 'total_duration_seconds': timing.get('total_duration_seconds'), 'tokens': timing.get('tokens')},
        'qa_summary': {'revision': qa.get('revision'), 'gate_a': qa.get('gate_a_syntax'), 'gate_b': qa.get('gate_b_om_check'), 'gate_d': qa.get('gate_d_parking_pixels'), 'gate_e': qa.get('gate_e_real_browser')},
        'files': files, 'file_count': len(files), 'total_bytes': sum(x['bytes'] for x in files),
        'delivery': delivery,
        'note': '场景体积与上传包分列；已检查依赖清单、字体覆盖、ZIP成员和容量。未替代浏览器交互或生产验收。'
    }
    (batch / 'package-summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    lines = [f"# {article} 轻量封包摘要", '', f"- 场景文件：{len(files)} 个，共 {summary['total_bytes']} 字节", f"- 交付形态：{delivery['mode']}；上传 ZIP {delivery['zip_bytes']} 字节；展开 {delivery['upload_expanded_bytes']} 字节", f"- 分项：{delivery['categories_bytes']}", f"- 复用公共资源：{delivery['shared_referenced_bytes']} 字节；制作证据：{delivery['evidence_bytes']}", f"- 下载实测（本机/生产，首访/重复分别记录）：{delivery['download_measurements']}", f"- 总耗时：{summary['timing']['total_duration_seconds']} 秒", f"- Token：{summary['timing']['tokens']}", '- 场景文件逐字节一致：是；技能封包通过不代表已部署。']
    (batch / '封包摘要.md').write_text('\n'.join(lines) + '\n')
    print(f'[✅] {article} package-summary.json 与封包摘要.md 已生成')


if __name__ == '__main__':
    main()
