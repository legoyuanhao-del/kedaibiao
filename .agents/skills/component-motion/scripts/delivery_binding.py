"""Bind the actual batch scene to verified ZIP bytes, never to asserted hashes alone."""
import hashlib
import json
import pathlib
import re


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def unique(pairs):
    out = {}
    for key, value in pairs:
        require(key not in out, f'duplicate identity key: {key}')
        out[key] = value
    return out


def identity(raw, article):
    # JSON-only frozen data contract; never run data.js to discover identity.
    pattern = r'''\s*window\.HUASHU_DATA\s*=\s*window\.HUASHU_DATA\s*\|\|\s*\{\}\s*;\s*window\.HUASHU_DATA\[['"]([^'"]+)['"]\]\s*=\s*(\{.*\})\s*;\s*'''
    match = re.fullmatch(pattern, raw.decode('utf-8'), re.S)
    require(match is not None and match[1] == article, 'source data article identity mismatch or unsupported JSON wrapper')
    data = json.loads(match[2], object_pairs_hook=unique,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError('nonfinite identity JSON')))
    video = data.get('video_id', data.get('id'))
    require(type(video) is int or (isinstance(video, str) and video.isdecimal()), 'source video identity missing')
    video = int(video)
    key = re.fullmatch(r'([0-9]+)(?:[A-Za-z][A-Za-z0-9_-]*)?', article)
    require(key is not None and video == int(key[1]) and str(data.get('id', article)) in (article, str(video)), 'data video identity disagrees with batch article key')
    require(video > 0 and type(data.get('analysis_id')) is int and data['analysis_id'] > 0, 'invalid source video/analysis identity')
    require(isinstance(data.get('bvid'), str) and re.fullmatch(r'BV[A-Za-z0-9]+', data['bvid']), 'source BV identity missing')
    require(isinstance(data.get('article_sha256'), str) and re.fullmatch(r'[0-9a-f]{64}', data['article_sha256']), 'source article hash missing')
    return {'article': article, 'video_id': video, 'bvid': data['bvid'],
            'analysis_id': data['analysis_id'], 'article_sha256': data['article_sha256']}


def verify_input_snapshot(batch, article, scene_root):
    actual = identity((scene_root/'data.js').read_bytes(), article)
    extract_path = batch/'inputs'/f'video-{actual["video_id"]}.extract.json'
    article_path = batch/'inputs'/f'video-{actual["video_id"]}.analysis.md'
    extract_raw, article_raw = extract_path.read_bytes(), article_path.read_bytes()
    extract = json.loads(extract_raw, object_pairs_hook=unique)
    expected = {'article': article, 'video_id': extract.get('video_id', extract.get('id')),
                'bvid': extract.get('bvid'), 'analysis_id': extract.get('analysis_id'),
                'article_sha256': extract.get('article_sha256')}
    require(actual == expected, 'scene identity differs from frozen batch input')
    require(sha(article_raw) == actual['article_sha256'], 'frozen source article bytes differ from declared source hash')
    return {'identity': actual, 'extract_sha256': sha(extract_raw), 'article_sha256': sha(article_raw)}


# Independent trusted adapter pins: C f0daecc5, not caller-supplied values.
# Other entry normalization/bridge versions need a reviewed new adapter kind.
ADAPTER_V1 = {
    'fit.js': '83d9e4aafcb10d170adceb28cb7776d899ee99612122b00bdf6e6479f893c195',
    'dynamic-player-bridge.js': '38d3bdb7f63dacb1aaf7216db407c727e1f03bcc0746721894f63ed9a0ba7877',
}


def replay_index(raw):
    """Replay C's reviewed standard adapter, excluding special legacy normalizers."""
    html = raw.decode('utf-8')
    html = re.sub(r'<script\s+src="../../runtime/player-bridge.js"\s*></script>', '', html)
    html = html.replace('../../', '')
    outputs = {}

    def externalize(match):
        attrs, body = match.groups()
        if re.search(r'\bsrc\s*=', attrs):
            return match[0]
        require(not attrs.strip(), 'unsupported inline script attributes')
        name = f'bootstrap-{len(outputs)}.js'
        outputs[name] = body.encode('utf-8')
        return f'<script src="{name}"></script>'

    html = re.sub(r'<script([^>]*)>(.*?)</script>', externalize, html, flags=re.S)
    require(len(outputs) == 2 and html.count('</body>') == 1, 'unsupported entry adapter structure')
    html = html.replace('</body>', '<script src="fit.js"></script><script src="dynamic-player-bridge.js"></script></body>')
    outputs['index.html'] = html.encode('utf-8')
    return outputs


# Reviewed compact-layout adapter. Pins are source-owned, never supplied by recipe.
COMPACT_V1 = {
    'fit.js': ADAPTER_V1['fit.js'],
    'dynamic-player-bridge.js': '281b3363dfc0b9a5d38bf0d8ff2271edcd467447b7a183e23e050b035d1a093c',
    'runtime/cm-compact-scene.js': '0c86e8bb4f1ee98681bc8895db9db769401fd977ab73ba318235e652fc3b079d',
}


# v2 preserves authored colors unless explicitly opted in and preserves the
# selected step at an exact seek endpoint. v1 hashes remain immutable.
ADAPTER_V2 = {**ADAPTER_V1,
    'dynamic-player-bridge.js': '233a2826e136b653bca1fbdc461094ea1b724e28a385268840c4d1b7841a9239',
}
COMPACT_V2 = {**COMPACT_V1,
    'dynamic-player-bridge.js': ADAPTER_V2['dynamic-player-bridge.js'],
    'runtime/cm-compact-scene.js': 'dafac6351ce386179226e9dcbccff3a38b802e4722ddfc2311267ce5201906ac',
}


# v3 adds stepState/finishStep/suspend and observation-only lexical seek probes.
# Neither historical pins nor source artwork change. See derive_observed_engine.py.
ADAPTER_V3 = {**ADAPTER_V2,
    'fit.js': '73320f468ead4a0819c837fdf7548b99a138febf16356952e6312cc7736cc216',
    'dynamic-player-bridge.js': '436c52c95d6159a28222478b4ec44d5127482579476caf848e849da9b5e5e494',
    'runtime/om-engine.js': '4e465e73c40d623d675e3a5db5cee0833f970cbc23517feab1ca53bc44f8b22a',
}
COMPACT_V3 = {**COMPACT_V2, **ADAPTER_V3,
    'runtime/cm-compact-scene.js': '3969d67bac8f1ecfce1499828ea8d19da7f1cc4b170ca3811c9ded55ee985b18',
}
ADAPTER_V4 = dict(ADAPTER_V3)
COMPACT_V4 = {**COMPACT_V3,
    'runtime/cm-compact-scene.js': '6491fb6ef3e79f0773d9d98bbc412744352d14b641a5922add9298a1491ffc50',
}
COMPACT_SVG_V4 = {
    'runtime/cm-compact-svg-scene.js': '3ff094a287f246606d20de77d203e9b51ef6190a31762b2278cf51939ea51731',
}
COMPACT_KINDS = ('motion-compact-viewport-v1', 'motion-compact-viewport-v2', 'motion-compact-viewport-v3', 'motion-compact-viewport-v4')
EXISTING_KINDS = ('motion-existing-v1', 'motion-existing-v2', 'motion-existing-v3', 'motion-existing-v4')


def replay_compact(index_raw, scene_raw, article, *, v2=False):
    """Only the reviewed label annotation and entry adapter; not arbitrary scene rewrites."""
    outputs = replay_index(index_raw)
    old = b'sprite.renderOrder=30;return sprite;'
    new = b'sprite.renderOrder=30;sprite.userData.cmLabel=text;return sprite;'
    compact_options = ('responsive:true,minimum:{width:320,height:203},controlInsetBottom:52,narrowControlInsetBottom:64'
                       if v2 else 'minimum:{width:627,height:132}')
    if v2 and article == '32' and scene_raw.count(old) == 0:
        old = b'sp.renderOrder=20;return sp;'
        new = (b'sp.renderOrder=20;sp.userData.cmLabel=lines.map(function(l){return l.t}).join(\'\\n\');'
               b'sp.userData.cmLabelColor=(lines[0]&&lines[0].color)||opt.color||C.ink;return sp;')
    require(scene_raw.count(old) == 1, 'unsupported compact sprite-label source structure')
    outputs['scene.js'] = scene_raw.replace(old, new)
    bridge = b'<script src="dynamic-player-bridge.js"></script>'
    outputs['index.html'] = outputs['index.html'].replace(bridge,
        b'<script src="runtime/cm-compact-scene.js"></script><script src="compact-attach.js"></script>' + bridge)
    outputs['compact-attach.js'] = (
        "window.cmViewportAdapter=CMCompactScene.attach({host:document.querySelector('[data-composition-id]'),"
        + "data:HUASHU_DATA['" + article + "'],scene:HUASHU_CURRENT," + compact_options + ("});" if v2 else "});\n")).encode()
    return outputs


def replay_compact_v4(index_raw, article):
    """Reviewed 203/98 responsive adapters; scene and data bytes stay unchanged."""
    outputs = replay_index(index_raw)
    bridge = b'<script src="dynamic-player-bridge.js"></script>'
    if article == '203':
        runtime = b'<script src="runtime/cm-compact-scene.js"></script>'
        attach = "window.cmViewportAdapter=CMCompactScene.attach({host:document.querySelector('[data-composition-id]'),data:HUASHU_DATA['203'],scene:HUASHU_CURRENT,responsive:true,minimum:{width:320,height:140},controlInsetBottom:52,narrowControlInsetBottom:64});\n"
    elif article == '98':
        runtime = b'<script src="runtime/cm-compact-svg-scene.js"></script>'
        attach = "window.cmViewportAdapter=CMCompactSvgScene.attach({host:document.querySelector('[data-composition-id]'),data:HUASHU_DATA['98'],scene:HUASHU_CURRENT,responsive:true,minimum:{width:320,height:140},controlInsetBottom:52,narrowControlInsetBottom:64,worldViewBox:{landscape:'160 0 800 720',portrait:'-40 185 800 800'},captions:['内因，而非外因','关核电 · 断俄气 · 绿能不足','要求脱离市场 → 产品失败','过时昂贵 vs 精良便宜','过去 → 现在 → 进行中','政治意愿不足是关键阻碍']});\n"
    else:
        raise ValueError('v4 compact adapter only reviewed for articles 203 and 98')
    outputs['index.html'] = outputs['index.html'].replace(bridge, runtime + b'<script src="compact-attach.js"></script>' + bridge)
    outputs['compact-attach.js'] = attach.encode()
    return outputs


def verify_binding(spec, zip_files, scene_root, article):
    require(isinstance(article, str) and re.fullmatch(r'[A-Za-z0-9_-]+', article), 'invalid batch article')
    scene_root = pathlib.Path(scene_root).resolve()
    originals = {}
    for name in ('index.html', 'data.js', 'scene.js'):
        path = scene_root/name
        require(path.is_file() and not path.is_symlink(), f'missing real scene source: {name}')
        originals[name] = path.read_bytes()
    actual_identity = identity(originals['data.js'], article)
    binding = spec.get('article_binding', {})
    require(binding.get('identity') == actual_identity, 'delivery belongs to another article/source identity')
    source_hashes = {n: sha(raw) for n, raw in originals.items()}
    require(binding.get('source_files') == source_hashes, 'declared source hashes differ from actual batch scene')
    if spec.get('font_groups'):
        text_sources = {s['sha256'] for group in spec['font_groups'] for s in group.get('sources', [])}
        require(set(source_hashes.values()) <= text_sources, 'font text inventory must include actual three scene sources')
    targets = binding.get('targets', {})
    # motion_packages consumes the ZIP root index.html. A caller-selected
    # proof/ entry cannot substitute for the bytes the product actually runs.
    require(targets == {name: name for name in originals}
            and spec.get('entrypoints') == ['index.html'],
            'article binding requires the unique actual root index.html/data.js/scene.js entry')
    index = targets['index.html']
    parent = pathlib.PurePosixPath(index).parent
    for name, target in targets.items():
        require(target == str(parent/name), 'source mappings must target actual sibling entry/data/scene files')
        require(target in zip_files and spec['files'][target]['category'] == 'scene', 'bound scene missing from ZIP or wrong category')
    require(index in spec['entrypoints'], 'bound scene entry must be an explicit entrypoint')
    kind = binding.get('index_transform')
    unchanged = ('data.js', 'scene.js') if kind == 'motion-compact-viewport-v4' or kind not in COMPACT_KINDS else ('data.js',)
    for name in unchanged:
        require(originals[name] == zip_files[targets[name]], f'ZIP {name} differs from actual batch source')
    require(identity(zip_files[targets['data.js']], article) == actual_identity, 'ZIP data identity mismatch')
    kind = binding.get('index_transform')
    if kind == 'identity':
        require(originals['index.html'] == zip_files[index], 'ZIP index differs from unchanged source entry')
    elif kind in COMPACT_KINDS:
        replay = replay_compact_v4(originals['index.html'], article) if kind == 'motion-compact-viewport-v4' else replay_compact(originals['index.html'], originals['scene.js'], article, v2=kind != 'motion-compact-viewport-v1')
        for name, expected in replay.items():
            require(zip_files.get(name) == expected, f'controlled compact transform mismatch: {name}')
        pins = {'motion-compact-viewport-v1': COMPACT_V1, 'motion-compact-viewport-v2': COMPACT_V2, 'motion-compact-viewport-v3': COMPACT_V3, 'motion-compact-viewport-v4': COMPACT_V4}[kind]
        if kind == 'motion-compact-viewport-v4':
            pins = {**ADAPTER_V4, **(COMPACT_SVG_V4 if article == '98' else {'runtime/cm-compact-scene.js': COMPACT_V4['runtime/cm-compact-scene.js']})}
        for name, expected in pins.items():
            require(name in zip_files and sha(zip_files[name]) == expected, f'unreviewed compact adapter bytes: {name}')
    elif kind in EXISTING_KINDS:
        require(parent == pathlib.PurePosixPath('.'), 'adapter v1 only supports flat scene entries')
        for name, expected in replay_index(originals['index.html']).items():
            require(zip_files.get(name) == expected, f'controlled index transform mismatch: {name}')
        for name, expected in {'motion-existing-v1': ADAPTER_V1, 'motion-existing-v2': ADAPTER_V2, 'motion-existing-v3': ADAPTER_V3, 'motion-existing-v4': ADAPTER_V4}[kind].items():
            require(name in zip_files and sha(zip_files[name]) == expected, f'unreviewed adapter bytes: {name}')
    else:
        raise ValueError('unsupported index transform; cannot trust a self-reported rewrite hash')
    if kind in ('motion-existing-v3', 'motion-compact-viewport-v3', 'motion-existing-v4', 'motion-compact-viewport-v4'):
        require(zip_files[index].count(b'<script src="runtime/om-engine.js"></script>') == 1,
                'v3/v4 requires the pinned observed engine at the actual entry')
    provenance_name = binding.get('provenance')
    require(kind == 'identity' or provenance_name, 'adapted entry requires ZIP provenance')
    if provenance_name:
        require(provenance_name in zip_files, 'provenance must be inside verified ZIP')
        provenance = json.loads(zip_files[provenance_name], object_pairs_hook=unique)
        require(provenance.get('schema') == 'motion-existing-provenance/v1', 'unsupported provenance')
        require((provenance.get('videoId'), provenance.get('bvid'), provenance.get('binding', {}).get('analysisId'), provenance.get('binding', {}).get('articleSha256')) ==
                (actual_identity['video_id'], actual_identity['bvid'], actual_identity['analysis_id'], actual_identity['article_sha256']), 'ZIP provenance identity mismatch')
        for name, target in targets.items():
            rows = [r for r in provenance.get('files', []) if r.get('target') == target]
            require(len(rows) == 1, f'ambiguous provenance: {target}')
            row = rows[0]
            require(row.get('source') == f'articles/{article}/{name}' and row.get('sourceSha256') == source_hashes[name]
                    and row.get('packagedSha256') == sha(zip_files[target]), f'false source-to-ZIP provenance: {target}')
            changed = {'index.html'} if kind == 'motion-compact-viewport-v4' or kind not in COMPACT_KINDS else {'index.html', 'scene.js'}
            require(row.get('unchanged') is (kind == 'identity' or name not in changed), f'false unchanged flag: {target}')
    return {'identity': actual_identity, 'source_files': source_hashes, 'targets': targets,
            'index_transform': kind, 'verified_against': str(scene_root), 'verified': True}
