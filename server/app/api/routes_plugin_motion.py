"""Three exact read-only plugin endpoints; all resource reads recheck current v2."""
from pathlib import Path
from uuid import UUID
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, FileResponse
from app.services import plugin_motion, motion_tasks

router = APIRouter()
DIST = Path(__file__).resolve().parents[3] / 'web' / 'dist'


def denied(exc, headers):
    # No source text, paths or private state in cross-site error pages.
    text = '当前分 P 暂无可播放的重点动画，或作品来源已更新。'
    return HTMLResponse('<meta charset="utf-8"><p role="status">' + text + '</p>', status_code=exc.status_code, headers=headers)


@router.get('/embed/motion/{video_key}')
def page(video_key: str, artifact: UUID, mode: str = 'plugin'):
    headers = plugin_motion.page_headers(video_key, str(artifact))
    if mode != 'plugin':
        return denied(HTTPException(400), headers)
    try:
        entry = plugin_motion.public_entry(video_key, str(artifact))
        template = DIST / 'motion-embed.html'
        if not template.is_file():
            raise HTTPException(503, '插件播放页构建未就绪')
        text = template.read_text()
        if text.count('<!--MOTION_EMBED_DATA-->') != 1:
            raise HTTPException(503, '插件播放页构建不匹配')
        data = '<script type="application/json" id="motion-embed-data">' + plugin_motion.bootstrap(entry, video_key) + '</script>'
        return HTMLResponse(text.replace('<!--MOTION_EMBED_DATA-->', data), headers=headers)
    except HTTPException as exc:
        return denied(exc, headers)


@router.get('/embed/motion-player/{video_key}/{artifact_id}')
def player(video_key: str, artifact_id: UUID, request: Request):
    plugin_motion.public_entry(video_key, str(artifact_id))
    motion_tasks.asset_record(str(artifact_id), 'index.html')
    html, headers = plugin_motion.render_player(str(request.base_url).rstrip('/'), video_key, str(artifact_id))
    return HTMLResponse(html, headers=headers)


@router.get('/embed/motion-assets/{video_key}/{artifact_id}/{asset_path:path}')
def asset(video_key: str, artifact_id: UUID, asset_path: str, request: Request):
    if request.headers.get('sec-fetch-dest') == 'document':
        raise HTTPException(403, '请通过插件专用播放页打开')
    plugin_motion.public_entry(video_key, str(artifact_id))
    path, mime = motion_tasks.asset_record(str(artifact_id), asset_path)
    return FileResponse(path, media_type=mime, headers=plugin_motion.asset_headers(str(request.base_url).rstrip('/'), video_key, str(artifact_id)))
