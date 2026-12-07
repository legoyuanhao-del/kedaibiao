"""J28纯文本步骤合同；展示内容与不可变成品/专题身份一起校验。"""
from __future__ import annotations
import math
import re

SCHEMA = 'motion-presentation/v1'
ADAPTERS = frozenset(('j28-standard-v1', 'j28-om-v1'))

def _text(value, maximum, required=False):
    return (isinstance(value, str) and len(value) <= maximum
            and (not required or bool(value.strip()))
            and not re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', value))

def _time(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 86400

def validate(value, binding):
    """Raises ValueError on new malformed packages; never rewrites historical assets."""
    if (not isinstance(value, dict) or value.get('schema') != SCHEMA
            or value.get('binding') != binding or not _text(value.get('title'), 200, True)):
        raise ValueError('presentation/source binding mismatch')
    steps = value.get('steps')
    caps = value.get('capabilities')
    if (not isinstance(steps, list) or not 1 <= len(steps) <= 256
            or not isinstance(caps, dict)
            or set(caps) != {'inspect', 'theme', 'accent'}
            or any(type(caps[k]) is not bool for k in caps)):
        raise ValueError('presentation steps/capabilities invalid')
    ids, result, previous_end = set(), [], 0
    for s in steps:
        if (not isinstance(s, dict) or 'motionEnd' not in s or not _text(s.get('id'), 200, True)
                or s['id'] in ids or not _text(s.get('title'), 500, True)
                or not _text(s.get('text'), 20000, True)
                or not _text(s.get('sourceQuote'), 20000)
                or not isinstance(s.get('fieldPaths'), list) or not 1 <= len(s['fieldPaths']) <= 256
                or any(not _text(p, 500, True) for p in s['fieldPaths'])
                or not _time(s.get('start')) or not _time(s.get('boundaryEnd'))
                or s['start'] < previous_end or s['boundaryEnd'] <= s['start']):
            raise ValueError('presentation step invalid')
        end, source = s.get('motionEnd'), s.get('timeSource')
        if (source == 'unknown' and end is not None
                or source != 'unknown' and (source not in ('authored', 'timeline')
                   or not _time(end) or not s['start'] <= end <= s['boundaryEnd'])):
            raise ValueError('presentation movement range invalid')
        ids.add(s['id'])
        previous_end = s['boundaryEnd']
        result.append({k: s[k] for k in ('id', 'title', 'text', 'sourceQuote', 'fieldPaths',
                                        'start', 'boundaryEnd', 'motionEnd', 'timeSource')})
    return {'schema': SCHEMA, 'binding': binding, 'title': value['title'],
            'steps': result, 'capabilities': caps}
