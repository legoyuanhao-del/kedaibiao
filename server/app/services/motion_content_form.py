"""Optional picture-text contract. Pure validation; no app, DB or network effects."""
import hashlib
import json
import re
import html
from pathlib import Path

SCHEMA = 'motion-content-form/v1'
SLOTS = 'motion-content-slots/v1'
LEGACY_FRAMEWORK = 'motion-picture-form/v1'
FRAMEWORK = 'motion-picture-form/v2'
CONTRACT = Path(__file__).with_name('motion_content_framework.json')

def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()

def sha(raw):
    return hashlib.sha256(raw).hexdigest()

def require(ok, code):
    if not ok:
        raise ValueError('CONTENT_FORM_' + code)

def contract(framework=FRAMEWORK, fingerprint=None):
    require(framework in (LEGACY_FRAMEWORK, FRAMEWORK), 'FRAMEWORK_UNSUPPORTED')
    path = CONTRACT if framework == LEGACY_FRAMEWORK else CONTRACT.with_name('motion_content_framework_v2.json')
    current = json.loads(path.read_bytes())
    if fingerprint is None or fingerprint == sha(encoded(current)):
        return current
    history = json.loads(CONTRACT.with_name('motion_content_framework_history.json').read_bytes())
    for item in history:
        if item['framework'] == framework and sha(encoded(item)) == fingerprint:
            return item
    require(False, 'DECLARATION_CHANGED')

def framework_support(framework=FRAMEWORK):
    return {'framework':framework,'frameworkSha256':sha(encoded(contract(framework)))}

def framework_supports():
    current = [framework_support(v) for v in (LEGACY_FRAMEWORK, FRAMEWORK)]
    history = json.loads(CONTRACT.with_name('motion_content_framework_history.json').read_bytes())
    return current + [{'framework':v['framework'],'frameworkSha256':sha(encoded(v))} for v in history
                      if {'framework':v['framework'],'frameworkSha256':sha(encoded(v))} not in current]

def declaration(slots_raw, framework=FRAMEWORK, fingerprint=None):
    return {'schema': SCHEMA, 'framework': framework,
            'frameworkSha256': sha(encoded(contract(framework, fingerprint))),
            'slotsPath': 'assets/content-slots.json', 'slotsSha256': sha(slots_raw)}

def source_sections(markdown):
    """Literal Markdown headings, excluding fenced examples. Display text only, no URL/HTML."""
    if not isinstance(markdown, str): return []
    headings, fence, previous = [], None, ''
    for line in markdown.splitlines():
        marker = re.match(r'^ {0,3}(`{3,}|~{3,})', line)
        if marker:
            value = marker.group(1)
            if fence is None: fence = value
            elif value[0] == fence[0] and len(value) >= len(fence) and not line[marker.end():].strip(): fence = None
            previous = ''; continue
        if fence: continue
        match = re.match(r'^ {0,3}#{1,6}[ \t]+(.+?)(?:[ \t]+#+[ \t]*)?$', line)
        text = match.group(1) if match else previous if re.fullmatch(r' {0,3}(?:=+|-+)\s*', line) else ''
        # Do not turn indented code, list markers or block quotes into Setext headings.
        previous = line.strip() if line.strip() and not re.match(r'^(?: {4}|\t)|^ {0,3}(?:[>#]|[-+*]\s|\d+[.)]\s)', line) and not match else ''
        if text:
            text = re.sub(r'!?\[([^\]]+)\]\([^)]*\)', r'\1', text)
            text = re.sub(r'<[^>]*>', '', text)
            text = html.unescape(re.sub(r'[*_`]', '', text)).strip()
            if text: headings.append(text)
    return headings

def validate(value, presentation, read, source):
    """read(name) returns already size/hash checked same-package bytes."""
    require(isinstance(value, dict), 'DECLARATION_INVALID')
    slots_raw = read('assets/content-slots.json')
    framework = value.get('framework')
    require(framework in (LEGACY_FRAMEWORK, FRAMEWORK), 'DECLARATION_CHANGED')
    require(value == declaration(slots_raw, framework, value.get('frameworkSha256')), 'DECLARATION_CHANGED')
    require(json.loads(read('assets/form-declaration.json')) == value, 'DECLARATION_FILE_CHANGED')
    frozen = contract(framework, value.get('frameworkSha256'))
    for name, expected in frozen['files'].items():
        require(sha(read(name)) == expected, 'FRAMEWORK_CHANGED:' + name)
    slots = json.loads(slots_raw)
    require(isinstance(slots, dict) and slots.get('schema') == SLOTS, 'SLOTS_SCHEMA')
    require(slots.get('binding') == presentation['binding'], 'BINDING')
    require(slots.get('theme') == presentation['title'], 'THEME')
    require(slots.get('video') == source['video'], 'VIDEO')
    require(read('assets/content-slots.js') == b'export default ' + encoded(slots) + b';\n', 'SLOT_MODULE_CHANGED')
    rows = slots.get('steps')
    require(isinstance(rows, list) and len(rows) == len(presentation['steps']), 'STEPS')
    for row, step in zip(rows, presentation['steps']):
        require(isinstance(row, dict), 'ROW')
        if framework == FRAMEWORK:
            section = row.get('sourceSection', '')
            require(isinstance(section, str) and len(section) <= 60 and section == section.strip() and not re.search(r'[\x00-\x1f\x7f]', section), 'SECTION_INVALID')
            require(not section or section in source_sections(source.get('analysis', {}).get('content_markdown', '')), 'SECTION_NOT_FROZEN_SOURCE')
            require(isinstance(row.get('note'), str) and len(row['note']) <= 30, 'NOTE_LENGTH')
        for name in ('name', 'summary', 'explanation', 'quote', 'speaker', 'note'):
            require(isinstance(row.get(name), str) and len(row[name]) <= 20000, 'TEXT')
        require(row['name'] == step['title'] and '\n'.join(v for v in (row['summary'], row['explanation']) if v) == step['text']
                and row['quote'] == step['sourceQuote'], 'PRESENTATION')
        for key in ('start', 'boundaryEnd', 'motionEnd', 'timeSource', 'fieldPaths'):
            require(row.get(key) == step.get(key), 'TIMING_OR_SOURCE')
        if row['quote']:
            corpus = source.get('analysis', {}).get('content_markdown', '')
            require(isinstance(corpus, str) and row['quote'] in corpus, 'QUOTE_NOT_FROZEN_SOURCE')
    config = {'adapter': 'j28-standard-v1',
              'steps': [{k:s[k] for k in ('start','boundaryEnd','motionEnd','timeSource')} for s in presentation['steps']],
              'capabilities': presentation['capabilities']}
    require(read('runtime-config.js') == (frozen['configPrefix'] + encoded(config).decode() + frozen['configSuffix']).encode(), 'CONFIG')
    return value
