#!/usr/bin/env python3
"""Small behavioural fixtures; temporary data stays in a supplied project path."""
import json
import os
import subprocess
from pathlib import Path
import tempfile
import unittest
import zipfile

from delivery_audit import audit, digest, subset


def tiny_font(path, *, ascii_only=False):
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    chars = ''.join(chr(c) for c in range(32, 127)) + ('' if ascii_only else '℃温度雪')
    names = ['.notdef'] + [f'uni{ord(c):04X}' for c in chars]
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(names)
    fb.setupCharacterMap({ord(c): n for c, n in zip(chars, names[1:])})
    glyphs = {}
    for name in names:
        pen = TTGlyphPen(None)
        pen.moveTo((100, 0)); pen.lineTo((300, 600)); pen.lineTo((500, 0)); pen.closePath()
        glyphs[name] = pen.glyph()
    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics({n: (600, 0) for n in names})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({'familyName': 'MotionTest', 'styleName': 'Medium', 'uniqueFontIdentifier': 'MotionTest', 'fullName': 'MotionTest', 'psName': 'MotionTest'})
    fb.setupOS2(usWeightClass=500)
    fb.setupPost(); fb.setupMaxp()
    fb.font.flavor = 'woff'
    fb.save(path)


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        parent = Path(os.environ['MOTION_TEST_ROOT']).resolve()
        parent.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='fixture-', dir=parent)
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / 'payload'; self.root.mkdir()
        tiny_font(self.base / 'original.woff')
        self.put('index.html', '<link rel="stylesheet" href="font.css"><script src="component.js"></script>')
        self.put('component.js', 'fetch("words.json"); /* 温度 */')
        self.put('words.json', '{"label":"温度"}')
        self.put('font.css', '@font-face{font-family:MotionTest;src:url("font.woff");font-weight:500}')
        self.put('licenses/test.txt', 'Fixture-owned font; no external licence.')
        (self.base / 'visible.txt').write_text('温度℃ 12.4')
        self.spec = {'schema': 'motion-delivery/v1', 'mode': 'offline', 'entry_kind': 'standalone',
                     'root': 'payload', 'archive': 'out.zip', 'entrypoints': ['index.html'],
                     'files': {}, 'budget': {'expanded_bytes': 20000, 'zip_bytes': 20000},
                     'font_groups': [{'usage': 'Fixture component decoded output, all bounded numeric states, 500', 'requested_weights': [500],
                                      'sources': [{'path': 'visible.txt', 'sha256': digest((self.base/'visible.txt').read_bytes())}],
                                      'dynamic': {'mode': 'bounded', 'characters': '0123456789 /.-℃', 'reason': 'temperature numeric formatter'},
                                      'faces': [{'path': 'font.woff', 'weight': 500, 'licenses': ['licenses/test.txt'], 'original': {'path': 'original.woff', 'sha256': digest((self.base/'original.woff').read_bytes())}}]}]}
        self.save()
        subset(self.base / 'delivery.json', self.base / 'subset')
        (self.root/'font.woff').write_bytes((self.base/'subset/font.woff').read_bytes())
        self.refresh()

    def put(self, name, text):
        p = self.root/name; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(text)

    def refresh(self):
        self.spec['files'] = {str(p.relative_to(self.root)): {'sha256': digest(p.read_bytes()), 'category': 'license' if 'licenses' in p.parts else ('scene' if p.suffix in ('.js', '.json', '.html') else 'shared'), 'reason': 'fixture runtime dependency'} for p in self.root.rglob('*') if p.is_file()}
        self.save()

    def save(self):
        (self.base/'delivery.json').write_text(json.dumps(self.spec, ensure_ascii=False))

    def run_audit(self):
        self.save()
        return audit(self.base/'delivery.json', create_zip=True)

    def test_bounded_component_and_subset(self):
        result = self.run_audit()
        self.assertTrue(result['pass'])
        self.assertLess((self.root/'font.woff').stat().st_size, (self.base/'original.woff').stat().st_size)

    def test_missing_glyph_after_text_change(self):
        p = self.base/'visible.txt'; p.write_text('温度雪')
        self.spec['font_groups'][0]['sources'][0]['sha256'] = digest(p.read_bytes())
        with self.assertRaisesRegex(ValueError, 'missing glyphs'):
            self.run_audit()

    def test_unicode_escape_is_checked(self):
        p = self.base/'visible.txt'; p.write_text(r'\u96ea')
        self.spec['font_groups'][0]['sources'][0]['sha256'] = digest(p.read_bytes())
        self.spec['font_groups'][0]['ranges'] = [[0x4e00, 0x9fff]]
        self.spec['font_groups'][0]['dynamic']['characters'] = ''
        with self.assertRaisesRegex(ValueError, r'missing glyphs.*U\+96EA'):
            self.run_audit()

    def entity_fixture(self, markup, *, dynamic=''):
        # A real font with no CJK/named-entity glyphs, not a mocked cmap.
        tiny_font(self.root/'font.woff', ascii_only=True)
        self.put('index.html', '<link rel="stylesheet" href="font.css"><script src="component.js"></script>'+markup)
        group = self.spec['font_groups'][0]
        group['sources'] = [{'path':'payload/index.html','sha256':digest((self.root/'index.html').read_bytes())}]
        group['dynamic']['characters'] = dynamic
        self.refresh()

    def audit_existing_entity_zip(self):
        from delivery_audit import font_info
        self.assertTrue(font_info((self.root/'font.woff').read_bytes())[0] <= set(range(32,127)))
        self.save()
        with zipfile.ZipFile(self.base/'out.zip', 'w', zipfile.ZIP_DEFLATED) as z:
            for name in self.spec['files']:
                z.writestr(name, (self.root/name).read_bytes())
        return audit(self.base/'delivery.json')

    def test_html_numeric_entity_with_real_ascii_font(self):
        for text in ('&#x96EA;', '&#38634;', '&#X96EA;'):
            with self.subTest(text=text):
                self.entity_fixture('<p style="font-family:MotionTest">'+text+'</p>')
                with self.assertRaisesRegex(ValueError, r'missing glyphs.*U\+96EA'):
                    self.audit_existing_entity_zip()

    def test_html_named_entity_with_real_ascii_font(self):
        for text in ('&eacute;', '&copy;', '&NotEqualTilde;'):
            with self.subTest(text=text):
                self.entity_fixture('<p>'+text+'</p>')
                with self.assertRaisesRegex(ValueError, 'missing glyphs'):
                    self.audit_existing_entity_zip()

    def test_html_spacing_entity_is_checked(self):
        self.entity_fixture('<p>a&nbsp;b&shy;c</p>')
        with self.assertRaisesRegex(ValueError, r'missing glyphs.*U\+00A0'):
            self.audit_existing_entity_zip()

    def test_subsetting_includes_decoded_html_glyph(self):
        from delivery_audit import font_info
        self.entity_fixture('<p style="font-family:MotionTest">&#x96EA;</p>')
        self.save()
        subset(self.base/'delivery.json', self.base/'entity-subset')
        raw = (self.base/'entity-subset/font.woff').read_bytes()
        self.assertIn(ord('雪'), font_info(raw)[0])
        (self.root/'font.woff').write_bytes(raw); self.refresh()
        self.assertTrue(self.run_audit()['pass'])

    def test_html_attribute_entity_with_real_ascii_font(self):
        self.entity_fixture('<span title="&#38634;" aria-label="&eacute;">label</span>')
        with self.assertRaisesRegex(ValueError, 'missing glyphs'):
            self.audit_existing_entity_zip()

    def test_dynamic_html_entity_with_real_ascii_font(self):
        self.entity_fixture('<p>label</p>', dynamic='&#x96EA;')
        with self.assertRaisesRegex(ValueError, r'missing glyphs.*U\+96EA'):
            self.audit_existing_entity_zip()

    def test_js_escape_then_html_entity_with_real_ascii_font(self):
        self.entity_fixture(r'<script>node.innerHTML="\x26#x96EA;";</script>')
        with self.assertRaisesRegex(ValueError, r'missing glyphs.*U\+96EA'):
            self.audit_existing_entity_zip()

    def test_escaped_entity_is_not_recursively_decoded(self):
        self.entity_fixture('<p>&amp;#x96EA;</p>')
        self.assertTrue(self.run_audit()['pass'])


    def test_extra_library(self):
        self.put('unused.js', 'window.unused = true;'); self.refresh()
        with self.assertRaisesRegex(ValueError, 'unreachable resources.*unused.js'):
            self.run_audit()

    def test_missing_runtime_dependency(self):
        (self.root/'words.json').unlink(); self.refresh()
        with self.assertRaisesRegex(ValueError, 'missing dependency'):
            self.run_audit()

    def test_source_change_requires_new_text_inventory(self):
        (self.base/'visible.txt').write_text('雪')
        with self.assertRaisesRegex(ValueError, 'text source changed'):
            self.run_audit()

    def test_unknown_dynamic_cannot_reuse_subset(self):
        self.spec['font_groups'][0]['dynamic']['mode'] = 'full-font'
        with self.assertRaisesRegex(ValueError, 'full original coverage'):
            self.run_audit()

    def test_full_font_dynamic_support(self):
        self.spec['font_groups'][0]['dynamic']['mode'] = 'full-font'
        (self.root/'font.woff').write_bytes((self.base/'original.woff').read_bytes()); self.refresh()
        self.assertTrue(self.run_audit()['pass'])

    def test_weight_mismatch(self):
        self.spec['font_groups'][0]['faces'][0]['weight'] = 700
        with self.assertRaisesRegex(ValueError, 'weight mismatch'):
            self.run_audit()

    def test_css_weight_mismatch(self):
        self.put('font.css', '@font-face{font-family:MotionTest;src:url("font.woff");font-weight:700}')
        self.refresh()
        with self.assertRaisesRegex(ValueError, 'CSS font weight'):
            self.run_audit()

    def test_unused_font_weight(self):
        self.spec['font_groups'][0]['requested_weights'] = [700]
        with self.assertRaisesRegex(ValueError, 'unused font weight'):
            self.run_audit()

    def test_symlink_resource(self):
        (self.root/'words.json').unlink()
        (self.root/'words.json').symlink_to(self.base/'visible.txt')
        self.refresh()
        with self.assertRaisesRegex(ValueError, 'symlink refused'):
            self.run_audit()

    def test_font_license_is_required(self):
        self.spec['font_groups'][0]['faces'][0]['licenses'] = []
        with self.assertRaisesRegex(ValueError, 'font license missing'):
            self.run_audit()

    def test_measured_download_receipt(self):
        receipt = {'environment': 'local', 'url': 'http://127.0.0.1/fixture', 'version': 'fixture',
                   'browser': 'fixture only, no live claims', 'measured_at': '2026-11-04',
                   'cache_conditions': 'synthetic unit fixture', 'metric': 'CDP.encodedDataLength',
                   'first': {'bytes': 100}, 'repeat': {'bytes': 0}}
        p = self.base/'network.json'; p.write_text(json.dumps(receipt))
        self.spec['download_measurements'] = {'local': {'path': 'network.json', 'sha256': digest(p.read_bytes())}}
        self.assertEqual(self.run_audit()['download_measurements']['local']['first']['bytes'], 100)

    def test_production_evidence_is_rejected(self):
        self.put('qa/screenshot.txt', 'not an upload asset'); self.refresh()
        with self.assertRaisesRegex(ValueError, 'production evidence'):
            self.run_audit()

    def test_shared_resources_are_separate(self):
        self.share_font()
        result = self.run_audit()
        self.assertEqual(result['shared_referenced_bytes'], (self.root/'font.woff').stat().st_size)
        with zipfile.ZipFile(self.base/'out.zip') as z:
            self.assertNotIn('font.woff', z.namelist())
            self.assertIn('shared-resources.json', z.namelist())

    def share_font(self):
        self.spec.update(mode='product-shared', public_prefix='/component-motion/', shared_version='fixture-v1')
        self.put('font.css', '@font-face{font-family:MotionTest;src:url("/component-motion/font.woff");font-weight:500}')
        self.refresh()
        self.spec['files']['font.woff']['shared'] = True
        mapping = {'schema': 'motion-shared-resources/v1', 'version': 'fixture-v1', 'resources': {
            'font.woff': {'url': '/component-motion/font.woff', 'sha256': self.spec['files']['font.woff']['sha256'], 'bytes': (self.root/'font.woff').stat().st_size}}}
        self.put('shared-resources.json', json.dumps(mapping))
        self.spec['files']['shared-resources.json'] = {'category': 'metadata', 'sha256': digest((self.root/'shared-resources.json').read_bytes()), 'reason': 'verified shared mapping'}

    def test_shared_entry_is_rejected(self):
        self.share_font()
        self.spec['files']['index.html'].update(shared=True, category='shared')
        for kind in ('standalone', 'hosted-scene'):
            with self.subTest(kind=kind):
                self.spec['entry_kind'] = kind
                with self.assertRaisesRegex(ValueError, 'scene and entry must be packaged'):
                    self.run_audit()

    def test_shared_mapping_missing(self):
        self.share_font()
        (self.root/'shared-resources.json').unlink()
        del self.spec['files']['shared-resources.json']
        with self.assertRaisesRegex(ValueError, 'shared resource mapping missing'):
            self.run_audit()

    def test_shared_mapping_false_sha(self):
        self.share_font()
        p = self.root/'shared-resources.json'
        value = json.loads(p.read_text()); value['resources']['font.woff']['sha256'] = '0'*64
        p.write_text(json.dumps(value)); self.spec['files']['shared-resources.json']['sha256'] = digest(p.read_bytes())
        with self.assertRaisesRegex(ValueError, 'shared resource mapping mismatch'):
            self.run_audit()

    def test_shared_reference_cannot_point_at_missing_private_copy(self):
        self.share_font()
        self.put('font.css', '@font-face{font-family:MotionTest;src:url("font.woff");font-weight:500}')
        self.spec['files']['font.css']['sha256'] = digest((self.root/'font.css').read_bytes())
        with self.assertRaisesRegex(ValueError, 'shared absolute URL'):
            self.run_audit()

    def test_chinese_cannot_be_filtered_out(self):
        self.spec['font_groups'][0]['dynamic']['characters'] = '0123456789'
        self.spec['font_groups'][0]['ranges'] = [[32, 126]]
        with self.assertRaisesRegex(ValueError, 'text excluded from every font responsibility'):
            self.run_audit()

    def test_dynamic_emoji_cannot_be_filtered_out(self):
        self.spec['font_groups'][0]['dynamic']['characters'] = '😀'
        self.spec['font_groups'][0]['ranges'] = [[32, 126]]
        with self.assertRaisesRegex(ValueError, 'dynamic characters excluded'):
            self.run_audit()

    def test_archive_inventory(self):
        self.run_audit()
        with zipfile.ZipFile(self.base/'out.zip', 'a') as z:
            z.writestr('extra.txt', 'extra')
        with self.assertRaisesRegex(ValueError, 'ZIP member set'):
            audit(self.base/'delivery.json')

    def test_size_needs_explanation(self):
        self.spec['budget']['zip_bytes'] = 1
        with self.assertRaisesRegex(ValueError, 'size threshold exceeded'):
            self.run_audit()

    def test_network_not_inferred_from_file_size(self):
        result = self.run_audit()
        self.assertEqual(result['download_measurements'], {'local': None, 'production': None})

    def bind_scene(self):
        from delivery_binding import identity
        data = {'id': '69', 'bvid': 'BV69', 'analysis_id': 477, 'article_sha256': 'a'*64}
        self.put('data.js', 'window.HUASHU_DATA=window.HUASHU_DATA||{};window.HUASHU_DATA["69"]='+json.dumps(data)+';')
        self.put('scene.js', 'window.HUASHU_SCENES={"69":{title:"温度"}};')
        self.put('index.html', (self.root/'index.html').read_text()+'<script src="data.js"></script><script src="scene.js"></script>')
        source = self.base/'source'; source.mkdir()
        group = self.spec['font_groups'][0]
        for name in ('index.html', 'data.js', 'scene.js'):
            p = source/name; p.write_bytes((self.root/name).read_bytes())
            group['sources'].append({'path': 'source/'+name, 'sha256': digest(p.read_bytes())})
        self.spec['article_binding'] = {'identity': identity((source/'data.js').read_bytes(), '69'),
            'source_files': {p.name: digest(p.read_bytes()) for p in source.iterdir()},
            'targets': {n: n for n in ('index.html', 'data.js', 'scene.js')}, 'index_transform': 'identity'}
        self.save(); subset(self.base/'delivery.json', self.base/'bound-subset')
        (self.root/'font.woff').write_bytes((self.base/'bound-subset/font.woff').read_bytes()); self.refresh()
        return source

    def bound_audit(self, source):
        self.save()
        return audit(self.base/'delivery.json', create_zip=True, source_scene=source, article='69')

    def test_actual_scene_bound_to_zip(self):
        source = self.bind_scene()
        self.assertTrue(self.bound_audit(source)['article_binding']['verified'])

    def test_other_article_delivery(self):
        source = self.bind_scene()
        self.spec['article_binding']['identity']['video_id'] = 70
        with self.assertRaisesRegex(ValueError, 'another article'):
            self.bound_audit(source)

    def test_valid_b_package_cannot_pass_as_a(self):
        from delivery_binding import identity
        source_a = self.bind_scene()
        source_b = self.base/'source-b'; source_b.mkdir()
        for p in source_a.iterdir():
            raw = p.read_bytes().replace(b'69', b'70')
            (source_b/p.name).write_bytes(raw); (self.root/p.name).write_bytes(raw)
        group = self.spec['font_groups'][0]
        group['sources'] = group['sources'][:1] + [{'path': 'source-b/'+p.name, 'sha256': digest(p.read_bytes())} for p in source_b.iterdir()]
        self.spec['article_binding']['identity'] = identity((source_b/'data.js').read_bytes(), '70')
        self.spec['article_binding']['source_files'] = {p.name:digest(p.read_bytes()) for p in source_b.iterdir()}
        self.refresh(); self.save()
        self.assertTrue(audit(self.base/'delivery.json', create_zip=True, source_scene=source_b, article='70')['article_binding']['verified'])
        with self.assertRaisesRegex(ValueError, 'another article'):
            audit(self.base/'delivery.json', source_scene=source_a, article='69')

    def test_complete_a_proof_cannot_hide_actual_b_root(self):
        import copy
        source_a = self.bind_scene()
        originals = {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        for name, raw in originals.items():
            p = self.root/'proof'/name; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(raw)
        for name in ('index.html', 'data.js', 'scene.js'):
            (self.root/name).write_bytes(originals[name].replace(b'69', b'70'))
        face = copy.deepcopy(self.spec['font_groups'][0]['faces'][0]); face['path'] = 'proof/font.woff'
        self.spec['font_groups'][0]['faces'].append(face)
        self.spec['entrypoints'] = ['index.html', 'proof/index.html']
        self.spec['article_binding']['targets'] = {n:'proof/'+n for n in ('index.html','data.js','scene.js')}
        self.spec['budget'] = {'expanded_bytes':200000,'zip_bytes':200000}
        self.refresh(); self.save()
        # Both entries and all resources really exist in a newly sealed ZIP.
        self.assertTrue(audit(self.base/'delivery.json', create_zip=True)['pass'])
        with zipfile.ZipFile(self.base/'out.zip') as z:
            self.assertIn(b'BV70', z.read('data.js'))
            self.assertIn(b'BV69', z.read('proof/data.js'))
        with self.assertRaisesRegex(ValueError, 'unique actual root'):
            audit(self.base/'delivery.json', source_scene=source_a, article='69')
        # Hiding the root from the declared entry list does not help either.
        self.spec['entrypoints'] = ['proof/index.html']; self.save()
        from delivery_binding import verify_binding
        with zipfile.ZipFile(self.base/'out.zip') as z:
            payload = {n:z.read(n) for n in z.namelist()}
        with self.assertRaisesRegex(ValueError, 'unique actual root'):
            verify_binding(self.spec, payload, source_a, '69')

    def test_additional_declared_entry_cannot_replace_unique_root(self):
        source = self.bind_scene()
        self.spec['entrypoints'] = ['index.html', 'component.js']
        with self.assertRaisesRegex(ValueError, 'unique actual root'):
            self.bound_audit(source)

    def test_source_data_cannot_relabel_another_video_key(self):
        from delivery_binding import identity
        source = self.bind_scene()
        raw = (source/'data.js').read_text().replace('"id": "69"', '"id": "70"')
        with self.assertRaisesRegex(ValueError, 'disagrees with batch article'):
            identity(raw.encode(), '69')

    def test_frozen_input_is_independent_of_delivery_assertions(self):
        from delivery_binding import verify_input_snapshot
        source = self.bind_scene()
        inputs = self.base/'inputs'; inputs.mkdir()
        (inputs/'video-69.extract.json').write_text(json.dumps({'id':69,'bvid':'BV70','analysis_id':477,'article_sha256':'a'*64}))
        (inputs/'video-69.analysis.md').write_text('温度')
        with self.assertRaisesRegex(ValueError, 'frozen batch input'):
            verify_input_snapshot(self.base, '69', source)

    def test_frozen_article_hash_is_measured(self):
        from delivery_binding import verify_input_snapshot
        source = self.bind_scene()
        inputs = self.base/'inputs'; inputs.mkdir()
        (inputs/'video-69.extract.json').write_text(json.dumps({'id':69,'bvid':'BV69','analysis_id':477,'article_sha256':'a'*64}))
        (inputs/'video-69.analysis.md').write_text('温度')
        with self.assertRaisesRegex(ValueError, 'source article bytes'):
            verify_input_snapshot(self.base, '69', source)

    def test_data_scene_cannot_be_marked_shared(self):
        self.bind_scene()
        self.spec.update(mode='product-shared', public_prefix='/component-motion/', shared_version='fixture')
        self.spec['files']['data.js'].update(shared=True, category='shared')
        with self.assertRaisesRegex(ValueError, 'scene and entry must be packaged'):
            self.run_audit()

    def test_synced_false_hashes_do_not_replace_actual_source(self):
        source = self.bind_scene()
        self.put('scene.js', 'window.HUASHU_SCENES={"70":{title:"雪"}};'); self.refresh()
        self.spec['article_binding']['source_files']['scene.js'] = digest((self.root/'scene.js').read_bytes())
        with self.assertRaisesRegex(ValueError, 'actual batch scene'):
            self.bound_audit(source)

    def test_other_zip_data_with_copied_identity_assertion(self):
        source = self.bind_scene()
        self.put('data.js', (self.root/'data.js').read_text().replace('BV69', 'BV70')); self.refresh()
        with self.assertRaisesRegex(ValueError, 'ZIP data.js differs'):
            self.bound_audit(source)

    def test_other_zip_scene_with_copied_hash_assertion(self):
        source = self.bind_scene()
        self.put('scene.js', 'window.HUASHU_SCENES={"70":{title:"雪"}};'); self.refresh()
        with self.assertRaisesRegex(ValueError, 'ZIP scene.js differs'):
            self.bound_audit(source)

    def test_index_cannot_use_an_asserted_rewrite_hash(self):
        source = self.bind_scene()
        self.put('index.html', (self.root/'index.html').read_text()+'<p>雪</p>'); self.refresh()
        with self.assertRaisesRegex(ValueError, 'ZIP index differs'):
            self.bound_audit(source)

    def test_scene_text_cannot_be_omitted_from_font_inventory(self):
        source = self.bind_scene()
        self.spec['font_groups'][0]['sources'] = self.spec['font_groups'][0]['sources'][:1]
        with self.assertRaisesRegex(ValueError, 'actual three scene sources'):
            self.bound_audit(source)


class CompactBindingTests(unittest.TestCase):
    def setUp(self):
        from delivery_binding import identity, replay_compact, COMPACT_V1
        self.temp = tempfile.TemporaryDirectory(prefix='compact-', dir=os.environ['MOTION_TEST_ROOT'])
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name)
        data = {'id':'69','bvid':'BV69','analysis_id':477,'article_sha256':'a'*64}
        self.raw = {
            'index.html': b'<html><head><script>window.a=1;</script></head><body><script>window.b=2;</script></body></html>',
            'data.js': ('window.HUASHU_DATA=window.HUASHU_DATA||{};window.HUASHU_DATA["69"]='+json.dumps(data)+';').encode(),
            'scene.js': b'function label(text){const sprite={};sprite.renderOrder=30;return sprite;}',
        }
        for name, raw in self.raw.items(): (self.source/name).write_bytes(raw)
        self.payload = {**self.raw, **replay_compact(self.raw['index.html'],self.raw['scene.js'],'69',v2=True)}
        assets = Path(__file__).resolve().parents[1]/'assets/runtime'
        self.payload['dynamic-player-bridge.js'] = subprocess.check_output(['git','show','a7e7be93867de3a5f390aa38bd79856bc2535a29:.agents/skills/component-motion/assets/runtime/dynamic-player-bridge.js'],cwd=Path(__file__).resolve().parents[4])
        self.payload['runtime/cm-compact-scene.js'] = subprocess.check_output(['git','show','b96c0fa7:.agents/skills/component-motion/assets/runtime/cm-compact-scene.js'],cwd=Path(__file__).resolve().parents[4])
        # The pre-existing fit is pinned separately and never copied from caller data.
        self.payload['fit.js']=subprocess.check_output(['git','show','b96c0fa7:.agents/skills/component-motion/assets/runtime/scene-fit.js'],cwd=Path(__file__).resolve().parents[4])
        actual=identity(self.raw['data.js'],'69')
        self.provenance={'schema':'motion-existing-provenance/v1','videoId':69,'bvid':'BV69','binding':{'analysisId':477,'articleSha256':'a'*64},'files':[
            {'source':'articles/69/'+n,'target':n,'sourceSha256':digest(raw),'packagedSha256':digest(self.payload[n]),'unchanged':n=='data.js'} for n,raw in self.raw.items()]}
        self.payload['provenance.json']=json.dumps(self.provenance).encode()
        self.spec={'entrypoints':['index.html'],'files':{n:{'category':'scene' if n in self.raw else 'shared','sha256':digest(raw)} for n,raw in self.payload.items()},'article_binding':{
            'identity':actual,'source_files':{n:digest(raw) for n,raw in self.raw.items()},'targets':{n:n for n in self.raw},'index_transform':'motion-compact-viewport-v2','provenance':'provenance.json'}}

    def verify(self):
        from delivery_binding import verify_binding
        return verify_binding(self.spec,self.payload,self.source,'69')

    def test_named_compact_replay_binds_source(self):
        self.assertTrue(self.verify()['verified'])

    def test_new_bridge_cannot_claim_old_version(self):
        self.spec['article_binding']['index_transform']='motion-compact-viewport-v1'
        with self.assertRaisesRegex(ValueError, 'unreviewed compact adapter|controlled compact transform'):
            self.verify()

    def test_known_legacy_compact_v1_remains_valid(self):
        from delivery_binding import replay_compact
        self.payload.update(replay_compact(self.raw['index.html'],self.raw['scene.js'],'69'))
        root=Path(__file__).resolve().parents[4]
        old=subprocess.check_output(['git','show','c0765b02:.agents/skills/component-motion/assets/runtime/dynamic-player-bridge.js'],cwd=root)
        self.payload['dynamic-player-bridge.js']=old
        self.payload['runtime/cm-compact-scene.js']=subprocess.check_output(['git','show','c0765b02:.agents/skills/component-motion/assets/runtime/cm-compact-scene.js'],cwd=root)
        self.spec['article_binding']['index_transform']='motion-compact-viewport-v1'
        self.assertTrue(self.verify()['verified'])

    def test_existing_v2_flat_replay_and_old_v1_are_both_strict(self):
        from delivery_binding import replay_index, verify_binding
        for version, old_ref in [('motion-existing-v2',None),('motion-existing-v1','f0daecc5:scripts/motion_transceiver/dynamic-player-bridge.js')]:
            with self.subTest(version=version):
                payload={**self.raw,**replay_index(self.raw['index.html'])}
                payload['fit.js']=self.payload['fit.js']
                payload['dynamic-player-bridge.js']=self.payload['dynamic-player-bridge.js'] if old_ref is None else subprocess.check_output(['git','show',old_ref],cwd=Path(__file__).resolve().parents[4])
                provenance=json.loads(json.dumps(self.provenance))
                for row in provenance['files']:
                    row['packagedSha256']=digest(payload[row['target']]);row['unchanged']=row['target']!='index.html'
                payload['provenance.json']=json.dumps(provenance).encode()
                spec=json.loads(json.dumps(self.spec));spec['article_binding']['index_transform']=version
                spec['files']={n:{'category':'scene' if n in self.raw else 'shared','sha256':digest(raw)} for n,raw in payload.items()}
                self.assertTrue(verify_binding(spec,payload,self.source,'69')['verified'])
                payload['dynamic-player-bridge.js']+=b'/*resealed*/'
                spec['files']['dynamic-player-bridge.js']['sha256']=digest(payload['dynamic-player-bridge.js'])
                with self.assertRaisesRegex(ValueError,'unreviewed adapter'):
                    verify_binding(spec,payload,self.source,'69')

    def test_resealed_compact_changes_are_rejected(self):
        for name in ['index.html','bootstrap-1.js','scene.js','data.js','compact-attach.js','dynamic-player-bridge.js','runtime/cm-compact-scene.js']:
            with self.subTest(name=name):
                old=self.payload[name]
                self.payload[name]=old+b'/*resealed*/';self.spec['files'][name]['sha256']=digest(self.payload[name])
                try:
                    with self.assertRaises(ValueError):self.verify()
                finally:self.payload[name]=old;self.spec['files'][name]['sha256']=digest(old)

    def test_v3_requires_real_observed_engine_and_rejects_resealed_or_v2_claims(self):
        from delivery_binding import replay_compact
        assets = Path(__file__).resolve().parents[1]/'assets/runtime'
        self.raw['index.html'] = self.raw['index.html'].replace(b'<head>', b'<head><script src="../../runtime/om-engine.js"></script>')
        (self.source/'index.html').write_bytes(self.raw['index.html'])
        self.payload.update(replay_compact(self.raw['index.html'], self.raw['scene.js'], '69', v2=True))
        self.payload['dynamic-player-bridge.js'] = (assets/'dynamic-player-bridge.js').read_bytes()
        self.payload['runtime/om-engine.js'] = (assets/'observed-om-engine.js').read_bytes()
        self.payload['runtime/cm-compact-scene.js'] = subprocess.check_output(['git','show','6330fa8b:.agents/skills/component-motion/assets/runtime/cm-compact-scene.js'],cwd=Path(__file__).resolve().parents[4])
        self.payload['fit.js'] = (assets/'scene-fit.js').read_bytes()
        self.spec['article_binding']['index_transform'] = 'motion-compact-viewport-v3'
        self.spec['article_binding']['source_files']['index.html'] = digest(self.raw['index.html'])
        for row in self.provenance['files']:
            row['sourceSha256'] = digest(self.raw[row['target']])
            row['packagedSha256'] = digest(self.payload[row['target']])
        self.payload['provenance.json'] = json.dumps(self.provenance).encode()
        self.spec['files'] = {n:{'category':'scene' if n in self.raw else 'shared','sha256':digest(raw)} for n,raw in self.payload.items()}
        self.assertTrue(self.verify()['verified'])
        self.spec['article_binding']['index_transform'] = 'motion-compact-viewport-v2'
        with self.assertRaisesRegex(ValueError, 'unreviewed compact adapter'): self.verify()
        self.spec['article_binding']['index_transform'] = 'motion-compact-viewport-v3'
        for name in ('runtime/om-engine.js','dynamic-player-bridge.js','fit.js'):
            old = self.payload[name]
            self.payload[name] += b'/* resealed */'
            self.spec['files'][name]['sha256'] = digest(self.payload[name])
            with self.assertRaisesRegex(ValueError, 'unreviewed compact adapter'): self.verify()
            self.payload[name] = old

    def test_compact_scene_cannot_claim_unchanged(self):
        row=next(r for r in self.provenance['files'] if r['target']=='scene.js');row['unchanged']=True
        self.payload['provenance.json']=json.dumps(self.provenance).encode()
        with self.assertRaisesRegex(ValueError,'false unchanged'):self.verify()

    def test_dark_scene_annotation_is_exact_and_v2_only(self):
        from delivery_binding import replay_compact
        scene = b'function sprite(lines,opt){const sp={};sp.renderOrder=20;return sp;}'
        result = replay_compact(self.raw['index.html'], scene, '32', v2=True)
        self.assertIn(b"(lines[0]&&lines[0].color)||opt.color||C.ink", result['scene.js'])
        self.assertIn(b"controlInsetBottom:52", result['compact-attach.js'])
        self.assertIn(b"height:203", result['compact-attach.js'])
        self.assertIn(b"responsive:true", result['compact-attach.js'])
        self.assertIn(b"narrowControlInsetBottom:64", result['compact-attach.js'])
        # Removing only the authorised annotation must restore every source byte.
        annotation = result['scene.js'].split(b'sp.renderOrder=20;')[1].split(b'return sp;')[0]
        self.assertEqual(result['scene.js'].replace(annotation, b''), scene)
        for raw, article, v2 in [(scene, '32', False), (scene*2, '32', True), (scene, 'other', True)]:
            with self.subTest(article=article, v2=v2, count=raw.count(b'renderOrder')):
                with self.assertRaisesRegex(ValueError, 'unsupported compact sprite-label'):
                    replay_compact(self.raw['index.html'], raw, article, v2=v2)

    def test_unrecognized_scene_structure_is_not_rewritten(self):
        from delivery_binding import replay_compact
        with self.assertRaisesRegex(ValueError,'unsupported compact sprite-label'):
            replay_compact(self.raw['index.html'],b'other scene', '69')


if __name__ == '__main__':
    unittest.main()
