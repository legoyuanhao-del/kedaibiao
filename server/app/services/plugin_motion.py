"""Public, current v2 only. Original website/player policies are never modified."""
import json
import os
from urllib.parse import quote, urlsplit
from fastapi import HTTPException
from app.core.database import get_db
from app.core.video_key import parse_video_key, make_video_key
from app.services import motion_tasks, motion_packages
from app.services.motion_content_form import framework_supports


def v2_items(video_id):
    pins = {v['frameworkSha256'] for v in framework_supports() if v['framework'] == 'motion-picture-form/v2'}
    return [item for item in motion_tasks.visible_motions(video_id)['items']
            if isinstance(item.get('contentForm'), dict)
            and item['contentForm'].get('framework') == 'motion-picture-form/v2'
            and item['contentForm'].get('frameworkSha256') in pins]


def public_entry(video_key, artifact_id):
    from app.api.shared import _visible_video_condition
    try:
        bvid, page = parse_video_key(video_key)
        if page is None or make_video_key(bvid, page) != video_key:
            raise ValueError()
    except ValueError:
        raise HTTPException(404, '当前分 P 暂无重点动画') from None
    with get_db() as db:
        video = db.execute(f'SELECT v.id FROM videos v WHERE v.bvid=? AND v.page_number=? AND {_visible_video_condition("v")}', (bvid, page)).fetchone()
    if not video:
        raise HTTPException(404, '当前分 P 暂无重点动画')
    # M4 recomputes current public source, latest selection and validates package form.
    item = next((x for x in v2_items(video['id']) if x['artifactId'] == str(artifact_id)), None)
    if item is None:
        raise HTTPException(404, '当前分 P 暂无重点动画，或来源已更新')
    fields = ('artifactId','analysisId','articleSha256','components','title','playerPath','packageSha256','transport','presentation','contentForm')
    return {k: item[k] for k in fields if k in item}


def ancestors():
    allowed = ["'self'", 'https://www.bilibili.com']
    for raw in os.environ.get('BLIH_PLUGIN_EMBED_LOOPBACK_ORIGINS', '').split(','):
        raw = raw.strip()
        if not raw:
            continue
        try:
            u = urlsplit(raw)
            valid = (u.scheme in ('http','https') and u.hostname in ('127.0.0.1','localhost','::1')
                     and u.port is not None and u.port > 0 and not u.username and not u.password
                     and not u.path and not u.query and not u.fragment
                     and not any(c in raw for c in "'\"; \\*\r\n\t"))
        except ValueError:
            valid = False
        if not valid:
            raise HTTPException(503, '插件本机嵌入配置无效')
        if raw not in allowed:
            allowed.append(raw)
    return ' '.join(allowed)


def paths(video_key, artifact_id):
    key = quote(video_key, safe='')
    return (f'/embed/motion-player/{key}/{artifact_id}', f'/embed/motion-assets/{key}/{artifact_id}/')


def render_player(origin, video_key, artifact_id):
    # Reuse original trusted wrapper and exact nonce/protocol/sandbox. Only the
    # dedicated asset prefix and this chain's ancestor list differ.
    html, headers = motion_packages.render_player(origin, artifact_id)
    old = f'{origin}/api/motion-assets/{artifact_id}/'
    new = origin + paths(video_key, artifact_id)[1]
    html = html.replace(old, new)
    headers = {**headers, 'Content-Security-Policy': headers['Content-Security-Policy'].replace(old, new).replace("frame-ancestors 'self'", 'frame-ancestors ' + ancestors())}
    return html, headers


def asset_headers(origin, video_key, artifact_id):
    headers = motion_packages.security_headers(origin, artifact_id)
    old = f'{origin}/api/motion-assets/{artifact_id}/'
    new = origin + paths(video_key, artifact_id)[1]
    return {**headers, 'Content-Security-Policy': headers['Content-Security-Policy'].replace(old, new).replace("frame-ancestors 'self'", 'frame-ancestors ' + ancestors())}


def page_headers(video_key, artifact_id):
    # Page contains only prevalidated JSON + the shared Vue host: no account boot,
    # storage credentials, API fetch, model calls or write endpoints.
    return {'Content-Security-Policy': f"default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self'; font-src 'self'; frame-src 'self'; connect-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; worker-src 'none'; frame-ancestors {ancestors()}",
            'X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer','Cache-Control':'no-store'}


def bootstrap(entry, video_key):
    return json.dumps({'entry':entry,'videoKey':video_key}, ensure_ascii=False).replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
