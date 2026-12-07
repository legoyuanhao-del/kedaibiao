#!/usr/bin/env python3
"""Per-delivery resource, glyph and size gate. No network or deployment.

fontTools is needed only for font inspection/subsetting. Missing tooling fails
explicitly; it is never installed by this script. See references/delivery.md.
"""
import argparse
import hashlib
import io
import json
import pathlib
import posixpath
import re
import zipfile
from html.parser import HTMLParser
from html import unescape
from urllib.parse import unquote, urlsplit
from delivery_binding import verify_binding

VERSION = 'motion-delivery/v1'
CATEGORIES = {'scene', 'shared', 'asset', 'license', 'metadata'}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def safe_name(name):
    require(isinstance(name, str) and name and '\\' not in name
            and not name.startswith('/') and all(p not in ('', '.', '..') for p in name.split('/')),
            f'unsafe path: {name}')
    return name


def read_local(base, name):
    path = base / safe_name(name)
    require(not any(p.is_symlink() for p in [path, *path.parents] if p != base and base in p.parents),
            f'symlink refused: {name}')
    require(path.is_file() and path.resolve().is_relative_to(base.resolve()), f'missing file: {name}')
    return path.read_bytes()


def pinned_text(base, item):
    # Text input may be outside the upload root, but always pinned in the recipe.
    path = (base / item['path']).resolve()
    raw = path.read_bytes()
    require(digest(raw) == item['sha256'], f'text source changed: {path}')
    return raw.decode('utf-8')


def text_points(text):
    # Preserve the complete decoded string, so JS "\x26#x96EA;" subsequently
    # parsed as HTML is checked as 雪, not as an isolated ampersand.
    pattern = r'\\u\{([0-9a-fA-F]{1,6})\}|\\u([0-9a-fA-F]{4})|\\x([0-9a-fA-F]{2})'
    decoded = re.sub(pattern, lambda m: chr(int(next(x for x in m.groups() if x), 16)), text)
    decoded = decoded.encode('utf-16', 'surrogatepass').decode('utf-16', 'replace')
    # One HTML parse layer, never recursive unescape. Include raw characters as
    # well: a source may feed textContent instead of innerHTML. This conservative
    # set covers text, attributes, JS strings and declared dynamic text equally.
    views = (text, decoded, unescape(text), unescape(decoded))
    # NBSP/narrow NBSP affect advance widths; soft hyphen may paint on wrap.
    # Line breaks, tabs and invisible control characters are layout, not glyphs.
    return {ord(c) for view in views for c in view if c.isprintable() or c in '\u00a0\u202f\u00ad'}


def glyphs(base, group):
    require(group.get('sources'), 'font group needs pinned scene/component/player text sources')
    points = set().union(*(text_points(pinned_text(base, source)) for source in group['sources']))
    dynamic = group.get('dynamic', {})
    require(dynamic.get('mode') in ('bounded', 'full-font'), 'declare dynamic text strategy')
    require(dynamic.get('reason'), 'dynamic text strategy needs a reason')
    dynamic_points = text_points(dynamic.get('characters', ''))
    # Source mode conservatively includes comments and identifiers. Do not delete
    # missing glyphs to pass: use pinned rendered-text captures for those sources.
    points |= dynamic_points
    ranges = group.get('ranges')
    if ranges:
        require(all(len(r) == 2 and 0 <= r[0] <= r[1] <= 0x10ffff for r in ranges), 'invalid font ranges')
        points = {c for c in points if any(a <= c <= b for a, b in ranges)}
    require(dynamic_points <= points, 'dynamic characters excluded by font ranges')
    require(points, 'empty glyph set')
    return points


def font_info(raw):
    try:
        from fontTools.ttLib import TTFont
    except ImportError as exc:
        raise ValueError('fontTools unavailable; use an existing configured Python with fontTools') from exc
    with TTFont(io.BytesIO(raw)) as font:
        weight = font['OS/2'].usWeightClass
        axis = next((a for a in font['fvar'].axes if a.axisTag == 'wght'), None) if 'fvar' in font else None
        return set(font.getBestCmap() or {}), weight, (axis.minValue, axis.maxValue) if axis else (weight, weight)


class References(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        # Navigational <a> links are not runtime resource requests.
        for attr in ('src', 'poster'):
            if attrs.get(attr):
                self.urls.append(attrs[attr])
        if tag == 'link' and attrs.get('href'):
            self.urls.append(attrs['href'])
        if attrs.get('srcset'):
            raise ValueError('srcset needs normalization into explicit local resources before packaging')


def resource_refs(name, raw):
    urls = []
    text = raw.decode('utf-8')
    if name.endswith('.html'):
        parser = References()
        parser.feed(text)
        urls += parser.urls
    if name.endswith(('.html', '.css')):
        urls += re.findall(r'url\(\s*[\'"]?([^\)\'"\s]+)', text)
        urls += re.findall(r'@import\s+[\'"]([^\'"]+)', text)
    if name.endswith(('.html', '.js', '.mjs')):
        # Static literals only. Runtime concatenation/loaders must be explicit
        # edges in the recipe and verified by the existing browser request gate.
        urls += re.findall(r'(?:fetch|import|\.load)\s*\(\s*[\'"]([^\'"]+)[\'"]', text)
    return urls


def resolve_ref(source, url, prefix):
    if url.startswith(('data:', 'blob:', '#')):
        return None
    parsed = urlsplit(url)
    require(not parsed.scheme and not parsed.netloc, f'external runtime URL: {url}')
    path = unquote(parsed.path)
    if path.startswith('/'):
        require(prefix and path.startswith(prefix), f'unmapped absolute resource: {url}')
        path = path[len(prefix):]
    else:
        path = posixpath.normpath(posixpath.join(posixpath.dirname(source), path))
    return safe_name(path)


def audit(recipe_path, *, create_zip=False, source_scene=None, article=None):
    recipe_path = pathlib.Path(recipe_path).resolve()
    base = recipe_path.parent
    spec = json.loads(recipe_path.read_text())
    require(spec.get('schema') == VERSION, 'unsupported delivery schema')
    require(spec.get('mode') in ('offline', 'product-shared'), 'choose offline or product-shared')
    require(spec.get('entry_kind') in ('standalone', 'hosted-scene'), 'declare standalone player or hosted scene payload')
    require(spec['entry_kind'] != 'standalone' or not spec.get('host_dependencies'), 'standalone package cannot rely on an absent hosting player')
    root = (base / spec['root']).resolve()
    files = spec['files']
    require(isinstance(files, dict) and files, 'empty delivery')
    actual = {str(p.relative_to(root)) for p in root.rglob('*') if p.is_file()}
    require(actual == set(files), f'root inventory mismatch missing={sorted(set(files)-actual)} extra={sorted(actual-set(files))}')
    raws, totals, fonts = {}, {c: 0 for c in sorted(CATEGORIES)}, []
    for name, record in files.items():
        raw = read_local(root, name)
        require(record.get('category') in CATEGORIES, f'unknown category: {name}')
        require(digest(raw) == record.get('sha256'), f'resource changed: {name}')
        require(not any(part in ('qa', 'inputs', '__pycache__', 'logs') for part in pathlib.PurePosixPath(name).parts)
                and not name.endswith(('.log', '.pyc')), f'production evidence in delivery: {name}')
        require(record.get('reason'), f'usage reason missing: {name}')
        if record.get('shared'):
            require(spec['mode'] == 'product-shared' and spec.get('shared_version') and spec.get('public_prefix'),
                    'shared resources need product mode, immutable version and same-origin prefix')
            require(record['category'] == 'shared' and name not in spec.get('entrypoints', [])
                    and pathlib.PurePosixPath(name).name not in ('index.html', 'data.js', 'scene.js')
                    and pathlib.PurePosixPath(name).suffix in ('.js', '.mjs', '.css', '.woff', '.woff2', '.ttf', '.otf'),
                    f'only runtime/font resources may be shared; scene and entry must be packaged: {name}')
        raws[name] = raw
        totals[record['category']] += len(raw)
    entries = spec.get('entrypoints', [])
    require(entries, 'entrypoint missing')
    graph = {name: set() for name in files}
    for name, raw in raws.items():
        if files[name]['category'] in ('license', 'metadata'):
            continue
        if name.endswith(('.html', '.css', '.js', '.mjs')):
            for url in resource_refs(name, raw):
                target = resolve_ref(name, url, spec.get('public_prefix'))
                if target:
                    require(target in files, f'missing dependency: {name} -> {target}')
                    if files[target].get('shared') and not files[name].get('shared'):
                        require(urlsplit(url).path == spec['public_prefix'] + target,
                                f'private resource must reference shared absolute URL: {name} -> {url}')
                    if files[name].get('shared') and not files[target].get('shared'):
                        raise ValueError(f'shared resource references private delivery file: {name} -> {target}')
                    graph[name].add(target)
    for edge in spec.get('dynamic_dependencies', []):
        require(edge.get('reason') and edge['from'] in graph and edge['to'] in files, f'invalid dynamic dependency: {edge}')
        graph[edge['from']].add(edge['to'])
    # A hosting player can require an inspector without being included in a
    # scene-only server payload. Pin that player as a separate context source.
    for item in spec.get('host_dependencies', []):
        require(item.get('reason') and item['path'] in files, 'invalid host dependency')
        pinned_text(base, item['host'])
        entries = entries + [item['path']]
    reached, todo = set(), list(entries)
    while todo:
        name = todo.pop()
        require(name in files, f'entrypoint missing: {name}')
        if name not in reached:
            reached.add(name)
            todo.extend(graph[name])
    extra = sorted(name for name in files if name not in reached and files[name]['category'] not in ('license', 'metadata'))
    require(not extra, f'unreachable resources (remove or declare real dynamic use): {extra}')
    covered_fonts = set()
    text_required, text_covered = {}, {}
    css_weights = {}
    for name, raw in raws.items():
        if name.endswith(('.css', '.html')):
            for block in re.findall(r'@font-face\s*\{([^}]+)\}', raw.decode('utf-8'), re.I):
                weight = re.search(r'font-weight\s*:\s*([^;]+)', block, re.I)
                values = re.findall(r'\d+', weight.group(1)) if weight else ['400']
                if weight and weight.group(1).strip() in ('normal', 'bold'):
                    values = ['400' if weight.group(1).strip() == 'normal' else '700']
                require(1 <= len(values) <= 2, f'unsupported font-weight declaration: {name}')
                for url in re.findall(r'url\(\s*[\'"]?([^\)\'"\s]+)', block):
                    target = resolve_ref(name, url, spec.get('public_prefix'))
                    css_weights.setdefault(target, []).append((int(values[0]), int(values[-1])))
    for group in spec.get('font_groups', []):
        required = glyphs(base, group)
        for source in group['sources']:
            key = source['sha256']
            all_points = text_points(pinned_text(base, source))
            text_required.setdefault(key, set()).update(all_points)
            text_covered.setdefault(key, set()).update(all_points & required)
        require(group.get('usage'), 'font family/weight usage must be explained')
        requested = group.get('requested_weights', [])
        require(requested and all(type(w) is int and 1 <= w <= 1000 for w in requested), 'declare actual CSS/Canvas requested font weights')
        supported = set()
        for face in group['faces']:
            name = face['path']
            require(name in raws, f'font not packaged: {name}')
            require(face.get('licenses') and all(p in raws and files[p]['category'] == 'license' for p in face['licenses']),
                    f'font license missing: {name}')
            available, weight, axis = font_info(raws[name])
            missing = required - available
            require(not missing, f'missing glyphs {name}: ' + ' '.join(f'U+{c:04X}' for c in sorted(missing)))
            require(weight == face['weight'], f'font weight mismatch: {name}')
            require(name in css_weights and all(lo <= weight <= hi for lo, hi in css_weights[name]),
                    f'CSS font weight does not match font: {name}')
            require(all(axis[0] <= lo <= hi <= axis[1] for lo, hi in css_weights[name]), f'CSS claims unavailable font weights: {name}')
            used = {w for w in requested if any(lo <= w <= hi for lo, hi in css_weights[name])}
            # CSS 400 normally resolves to the bundled 500 in legacy scenes.
            used |= set(face.get('fallback_for_weights', [])) & set(requested)
            require(not face.get('fallback_for_weights') or face.get('fallback_reason'), f'font fallback needs browser-verified reason: {name}')
            require(used or face.get('retention_reason'), f'unused font weight: {name}')
            supported |= used
            if group['dynamic']['mode'] == 'full-font':
                original = (base / face['original']['path']).read_bytes()
                require(digest(original) == face['original']['sha256'], 'original font changed')
                original_cmap, _, _ = font_info(original)
                require(original_cmap <= available, f'unknown dynamic text requires full original coverage: {name}')
            covered_fonts.add(name)
            fonts.append({'path': name, 'weight': weight, 'requested_weights': sorted(used), 'retention_reason': face.get('retention_reason'), 'required_codepoints': len(required), 'available_codepoints': len(available), 'bytes': len(raws[name])})
        require(set(requested) <= supported, f'requested font weights not covered: {sorted(set(requested)-supported)}')
    all_fonts = {n for n in files if n.endswith(('.woff', '.woff2', '.ttf', '.otf'))}
    require(covered_fonts == all_fonts, f'font policy missing: {sorted(all_fonts-covered_fonts)}')
    for source, points in text_required.items():
        missing = points - text_covered[source]
        require(not missing, f'text excluded from every font responsibility {source}: ' + ' '.join(f'U+{c:04X}' for c in sorted(missing)))
    package_files = {n: raw for n, raw in raws.items() if not files[n].get('shared')}
    require(all(name in package_files for name in spec['entrypoints']), 'ZIP entrypoint cannot be shared')
    shared = {n for n in files if files[n].get('shared')}
    if spec['mode'] == 'product-shared':
        prefix = spec.get('public_prefix', '')
        require(prefix.startswith('/') and not prefix.startswith('//') and prefix.endswith('/') and '..' not in prefix.split('/'), 'invalid shared same-origin prefix')
        mapping = {'schema': 'motion-shared-resources/v1', 'version': spec.get('shared_version'),
                   'resources': {n: {'url': prefix+n, 'sha256': files[n]['sha256'], 'bytes': len(raws[n])} for n in sorted(shared)}}
        name = 'shared-resources.json'
        require(name in package_files and files[name]['category'] == 'metadata', 'ZIP shared resource mapping missing')
        require(json.loads(package_files[name]) == mapping, 'ZIP shared resource mapping mismatch')
    archive = (base / spec['archive']).resolve()
    require(not archive.is_relative_to(root), 'archive must be outside delivery root')
    require((source_scene is None) == (article is None), 'article binding needs both real scene path and article')
    binding = verify_binding(spec, package_files, source_scene, article) if source_scene is not None else None
    if create_zip:
        require(not archive.exists(), 'refusing to overwrite existing archive')
        archive.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive, 'x', zipfile.ZIP_DEFLATED) as z:
            for name, raw in sorted(package_files.items()):
                info = zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o100644 << 16
                z.writestr(info, raw)
    require(archive.is_file(), 'archive missing; use --create-zip for a new offline candidate')
    archive_bytes = archive.read_bytes()
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as z:
        require(len(z.namelist()) == len(set(z.namelist())) and set(z.namelist()) == set(package_files), 'ZIP member set differs from delivery list')
        for name, raw in package_files.items():
            require(z.read(name) == raw, f'ZIP content differs: {name}')
    expanded, zipped = sum(map(len, package_files.values())), len(archive_bytes)
    budget = spec.get('budget', {})
    require(all(type(budget.get(k)) is int and budget[k] > 0 for k in ('expanded_bytes', 'zip_bytes')), 'set per-delivery size review thresholds')
    exceeded = expanded > budget['expanded_bytes'] or zipped > budget['zip_bytes']
    require(not exceeded or budget.get('exception_reason'), 'size threshold exceeded; explain actual assets before delivery')
    evidence = {}
    for item in spec.get('evidence_roots', []):
        path = (base / item).resolve()
        require(path.is_dir(), f'evidence directory missing: {item}')
        require(not path.is_relative_to(root) and not root.is_relative_to(path), 'evidence must be separate from delivery root')
        evidence[item] = sum(p.stat().st_size for p in path.rglob('*') if p.is_file())
    measurements = {'local': None, 'production': None}
    for environment, receipt in spec.get('download_measurements', {}).items():
        require(environment in measurements, 'download environment must be local or production')
        if receipt is not None:
            measured = json.loads(pinned_text(base, receipt))
            require(measured.get('environment') == environment and all(measured.get(k) for k in ('url', 'version', 'browser', 'measured_at', 'cache_conditions', 'metric')), 'network receipt context missing')
            require(measured['metric'] in ('ResourceTiming.transferSize', 'CDP.encodedDataLength'), 'network metric must be explicit')
            for phase in ('first', 'repeat'):
                require(isinstance(measured.get(phase), dict) and type(measured[phase].get('bytes')) is int and measured[phase]['bytes'] >= 0, 'network first/repeat measurements missing')
            measurements[environment] = measured
    return {'schema': VERSION, 'mode': spec['mode'], 'entry_kind': spec['entry_kind'], 'recipe_sha256': digest(recipe_path.read_bytes()),
            'categories_bytes': totals, 'upload_expanded_bytes': expanded, 'zip_bytes': zipped,
            'zip_sha256': digest(archive_bytes), 'article_binding': binding, 'scope': 'article-bound' if binding else 'resources-only',
            'shared_referenced_bytes': sum(len(raws[n]) for n in files if files[n].get('shared')),
            'evidence_bytes': evidence, 'fonts': fonts, 'size_exception': budget.get('exception_reason') if exceeded else None,
            'largest_files': sorted([{'path': n, 'bytes': len(r)} for n, r in raws.items()], key=lambda r: r['bytes'], reverse=True)[:10],
            'download_measurements': measurements,
            'limits': 'Static closure + explicit dynamic edges; browser all-step/orientation requests, Canvas text and interactions remain required. ZIP bytes are not network transfer bytes.',
            'pass': True}


def subset(recipe_path, output):
    """Build new fonts only; never mutate approved scenes or a source font."""
    from fontTools import subset as ft_subset
    from fontTools.ttLib import TTFont
    recipe_path, output = pathlib.Path(recipe_path).resolve(), pathlib.Path(output).resolve()
    require(not output.exists(), 'font output must be a new directory')
    spec = json.loads(recipe_path.read_text())
    base = recipe_path.parent
    prepared = {}
    for group in spec['font_groups']:
        points = glyphs(base, group)
        for face in group['faces']:
            source = face['original']
            raw = (base / source['path']).read_bytes()
            require(digest(raw) == source['sha256'], 'original font changed')
            cmap, weight, _ = font_info(raw)
            require(points <= cmap, f'original lacks glyphs: {face["path"]}')
            require(weight == face['weight'], 'original weight mismatch')
            if group['dynamic']['mode'] == 'full-font':
                prepared[safe_name(face['path'])] = raw
                continue
            font = TTFont(io.BytesIO(raw), recalcTimestamp=False)
            options = ft_subset.Options()
            options.name_IDs = ['*']
            options.name_languages = ['*']
            options.name_legacy = True
            sub = ft_subset.Subsetter(options=options)
            sub.populate(unicodes=points)
            sub.subset(font)
            out = io.BytesIO()
            font.save(out)
            prepared[safe_name(face['path'])] = out.getvalue()
            font.close()
    require(prepared, 'no font faces')
    for name, raw in prepared.items():
        target = output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
    return {name: {'bytes': len(raw), 'sha256': digest(raw)} for name, raw in prepared.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['audit', 'subset'])
    parser.add_argument('recipe', type=pathlib.Path)
    parser.add_argument('--output', type=pathlib.Path, required=True)
    parser.add_argument('--create-zip', action='store_true')
    parser.add_argument('--scene', type=pathlib.Path, help='actual batch portable/articles/<id>, independent of delivery assertions')
    parser.add_argument('--article', help='actual batch article key')
    args = parser.parse_args()
    try:
        if args.command == 'subset':
            print(json.dumps(subset(args.recipe, args.output), ensure_ascii=False, indent=2))
        else:
            report = audit(args.recipe, create_zip=args.create_zip, source_scene=args.scene, article=args.article)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
            print(f'[✅] delivery audit: {report["zip_bytes"]} ZIP bytes')
    except (ValueError, KeyError, OSError, zipfile.BadZipFile) as exc:
        raise SystemExit(f'[失败] {exc}')


if __name__ == '__main__':
    main()
