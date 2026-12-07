#!/usr/bin/env python3
"""校验、同步或打包 component-motion 主源；只使用 Python 标准库。"""
import argparse, pathlib, shutil, zipfile

SKILL = pathlib.Path(__file__).resolve().parents[1]
ROOT = SKILL.parents[2]
MAPPINGS = {
    'references/vps-sync.md': '.claude/skills/component-motion/references/vps-sync.md',
    '../../../docs/motion-maker-interface.md': '.agents/skills/component-motion/references/maker-interface.md',
    'references/j28-maker-contract.md': '.claude/skills/component-motion/references/j28-maker-contract.md',
    'SKILL.md': '.claude/skills/component-motion/SKILL.md',
    'style-preferences.md': '.claude/skills/component-motion/style-preferences.md',
    'light-paper.md': '.claude/skills/component-motion/light-paper.md',
    'light-qa.md': '.claude/skills/component-motion/light-qa.md',
    'assets/player.html': 'data/reports/component-motion/review/player.html',
    'assets/runtime/cm-components.js': 'data/reports/component-motion/review/runtime/cm-components.js',
    'assets/runtime/cm-3d-fx.js': 'data/reports/component-motion/review/runtime/cm-3d-fx.js',
    'assets/runtime/cm-3d-inspect.js': 'data/reports/component-motion/review/runtime/cm-3d-inspect.js',
    'scripts/package_motion_batch.py': 'data/reports/component-motion/tools/package_motion_batch.py',
    'scripts/delivery_audit.py': 'data/reports/component-motion/tools/delivery_audit.py',
    'scripts/delivery_binding.py': 'data/reports/component-motion/tools/delivery_binding.py',
    'assets/runtime/observed-om-engine.js': 'data/reports/component-motion/review/runtime/observed-om-engine.js',
    'assets/runtime/scene-fit.js': 'data/reports/component-motion/review/runtime/scene-fit.js',
    'assets/runtime/cm-compact-scene.js': 'data/reports/component-motion/review/runtime/cm-compact-scene.js',
    'assets/runtime/cm-compact-svg-scene.js': 'data/reports/component-motion/review/runtime/cm-compact-svg-scene.js',
    'assets/runtime/dynamic-player-bridge.js': 'data/reports/component-motion/review/runtime/dynamic-player-bridge.js',
    'references/embedded-interaction.md': '.claude/skills/component-motion/references/embedded-interaction.md',
    'references/embedded-viewport.md': '.claude/skills/component-motion/references/embedded-viewport.md',
    'references/delivery.md': '.claude/skills/component-motion/references/delivery.md',
    'scripts/review-smoke.mjs': 'data/reports/component-motion/tools/review-smoke.mjs',
    'references/model-index.json': 'data/reports/component-motion/model-index/index.json',
}


# The same canonical bridge is also consumed by the existing package builder.
# Keep this explicit second destination rather than a second editable source.
EXTRA_MAPPINGS = [('../../../docs/motion-maker-interface.md', '.claude/skills/component-motion/references/maker-interface.md'),('assets/runtime/dynamic-player-bridge.js',
                   'scripts/motion_transceiver/dynamic-player-bridge.js')]


def mapping_items():
    templates = [(str(p.relative_to(SKILL)), 'scripts/motion_transceiver/j28_template/' + p.name)
                 for p in sorted((SKILL / 'assets/j28-template').iterdir()) if p.is_file()]
    return [*MAPPINGS.items(), *EXTRA_MAPPINGS, *templates]


def validate():
    text = (SKILL / 'SKILL.md').read_text()
    assert text.startswith('---\n') and '\nname: component-motion\n' in text and '\ndescription:' in text
    for source, _ in mapping_items():
        assert (SKILL / source).is_file(), source


def differences(items):
    changed = []
    for source, target in items:
        a, b = SKILL / source, ROOT / target
        if not b.exists() or a.read_bytes() != b.read_bytes():
            changed.append((source, target))
    return changed


def main():
    p = argparse.ArgumentParser()
    p.add_argument('action', choices=['check', 'apply', 'package'])
    p.add_argument('--only', action='append', default=[], help='只同步/校验明确主源路径；可重复')
    p.add_argument('--reports-root', type=pathlib.Path, help='review/tools等证据副本的项目根目录（不改变源码目标）')
    args = p.parse_args()
    validate()
    items = mapping_items()
    if args.only:
        unknown = set(args.only) - {source for source, _ in items}
        if unknown: p.error('未登记主源: ' + ', '.join(sorted(unknown)))
        items = [(source, target) for source, target in items if source in args.only]
    if args.reports_root:
        report_root = args.reports_root.resolve()
        if not (report_root / 'AGENTS.md').is_file(): p.error('reports-root必须是有AGENTS.md的项目根')
        items = [(source, str(report_root / target) if target.startswith('data/reports/') else target) for source, target in items]
    changed = differences(items)
    if args.action == 'check':
        if changed:
            for source, target in changed:
                print(f'[漂移] {source} -> {target}')
            raise SystemExit(1)
        print('[✅] 技能主源与现有工作流一致')
        return
    if args.action == 'apply':
        for source, target in items:
            dest = ROOT / target
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(SKILL / source, dest)
        print(f'[✅] 已同步 {len(items)} 个文件；请重新跑受影响的工作台验证')
        return
    out = ROOT / 'data/reports/component-motion/dist/component-motion.skill'
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        for path in sorted(SKILL.rglob('*')):
            if path.is_file() and '__pycache__' not in path.parts:
                info = zipfile.ZipInfo(str(path.relative_to(SKILL.parent)), (2020, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o100644 << 16
                z.writestr(info, path.read_bytes())
    print(f'[✅] 已打包 {out}')


if __name__ == '__main__':
    main()
