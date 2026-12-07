import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[4]
SPEC = importlib.util.spec_from_file_location('delivery_binding', ROOT/'.agents/skills/component-motion/scripts/delivery_binding.py')
binding = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(binding)
CANDIDATES = ROOT/'data/reports/component-motion/motion-online-iteration-20261108'
SOURCES = {
    '203': ('dbeaf9e38a426606b7bfe35c510d1119a7f9b586', 'data/reports/component-motion/batch-20261102-01-203t/portable/articles/203'),
    '98': ('22ce6f05de9c0b67ac010a7c47f94c90905f82bf', 'data/reports/component-motion/review/articles/98'),
}


class CompactV4Tests(unittest.TestCase):
    def original(self, article, name):
        commit, directory = SOURCES[article]
        return subprocess.check_output(['git', 'show', f'{commit}:{directory}/{name}'], cwd=ROOT)

    def candidate(self, article):
        root = CANDIDATES/article
        return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob('*') if p.is_file()}

    def test_replay_and_verify_real_candidates(self):
        temporary_root = Path(os.environ.get('MOTION_TEST_ROOT', ROOT/'data/reports/component-motion/test-runtime'))
        temporary_root.mkdir(parents=True, exist_ok=True)
        for article in ('203', '98'):
            with self.subTest(article=article), tempfile.TemporaryDirectory(dir=temporary_root) as temporary:
                scene_root = Path(temporary)
                originals = {}
                for name in ('index.html', 'data.js', 'scene.js'):
                    originals[name] = self.original(article, name)
                    (scene_root/name).write_bytes(originals[name])
                replay = binding.replay_compact_v4(originals['index.html'], article)
                archive = self.candidate(article)
                for name, raw in replay.items():
                    self.assertEqual(archive[name], raw)
                identity = binding.identity(originals['data.js'], article)
                source_hashes = {name: binding.sha(raw) for name, raw in originals.items()}
                spec = {
                    'entrypoints': ['index.html'],
                    'files': {name: {'category': 'scene'} for name in originals},
                    'article_binding': {
                        'identity': identity,
                        'source_files': source_hashes,
                        'targets': {name: name for name in originals},
                        'index_transform': 'motion-compact-viewport-v4',
                        'provenance': 'provenance.json',
                    },
                }
                result = binding.verify_binding(spec, archive, scene_root, article)
                self.assertTrue(result['verified'])

    def test_runtime_pins_and_old_adapter_remain(self):
        assets = ROOT/'.agents/skills/component-motion/assets/runtime'
        self.assertEqual(binding.sha((assets/'cm-compact-scene.js').read_bytes()), binding.COMPACT_V4['runtime/cm-compact-scene.js'])
        self.assertEqual(binding.sha((assets/'cm-compact-svg-scene.js').read_bytes()), binding.COMPACT_SVG_V4['runtime/cm-compact-svg-scene.js'])
        self.assertEqual(binding.COMPACT_V3['runtime/cm-compact-scene.js'], '3969d67bac8f1ecfce1499828ea8d19da7f1cc4b170ca3811c9ded55ee985b18')
        self.assertEqual(binding.ADAPTER_V3, binding.ADAPTER_V4)

    def test_unreviewed_article_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'only reviewed'):
            binding.replay_compact_v4(self.original('203', 'index.html'), '69')


if __name__ == '__main__':
    unittest.main()
