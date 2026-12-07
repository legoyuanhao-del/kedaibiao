"""产物下载路由（routes_analysis 子模块）。端点：GET /videos/{video_key}/download/{format}、GET /artifacts/{artifact_id}/file。"""
from __future__ import annotations

from ..shared import *

router = APIRouter()

# M3.12: 按需现转下载（SRT/MD，不预存文件）

@router.get("/videos/{video_key}/download/{format}")
def download_video_transcript(video_key: str, format: str) -> Response:
    video_id = _resolve_video_id(video_key)
    if format not in ("srt", "md"):
        raise HTTPException(status_code=400, detail="仅支持 srt 或 md 格式")
    with get_db() as db:
        # P7：字幕是标准化材料——未转正多P 原料不提供（非导入者/admin 404）；
        # 非知识视频的字幕是判定依据，仅管理员可下载（普通用户只见状态）。
        visible = db.execute(
            f"SELECT 1 FROM videos v WHERE v.id = ? AND {_visible_video_condition('v')}",
            (video_id,),
        ).fetchone()
        if not visible:
            raise HTTPException(status_code=404, detail="视频不存在")
        if _is_non_knowledge_video(video_id) and not _is_admin():
            raise HTTPException(status_code=404, detail="视频不存在")
        video = db.execute("SELECT id, title, bvid, page_number FROM videos WHERE id = ?", (video_id,)).fetchone()
        if not video:
            raise HTTPException(status_code=404, detail="视频不存在")
        transcript = db.execute(
            "SELECT segments_json FROM transcripts WHERE video_id = ? ORDER BY id DESC LIMIT 1",
            (video_id,)
        ).fetchone()
    
    segments = []
    if transcript and transcript["segments_json"]:
        try:
            segments = json.loads(transcript["segments_json"])
        except json.JSONDecodeError:
            segments = []
    
    if format == "srt":
        content = _segments_to_srt(segments)
        media_type = "text/plain; charset=utf-8"
        filename = f"{video['title'][:30]}_{video['bvid']}_p{video['page_number']}.srt"
    else:
        content = _segments_to_markdown(video["title"], video["bvid"], segments)
        media_type = "text/markdown; charset=utf-8"
        filename = f"{video['title'][:30]}_{video['bvid']}_p{video['page_number']}.md"
    
    safe_filename = re.sub(r'[\r\n"]+', "_", filename)
    disposition = "attachment; filename*=UTF-8''" + quote(safe_filename)
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": disposition},
    )

@router.get("/artifacts/{artifact_id}/file")
def get_artifact_file(artifact_id: int) -> FileResponse:
    # P7：产物直链与资产可见性同口径——未转正多P 原料的产物非导入者/admin 404；
    # 非知识视频的产物（判定依据材料）仅管理员可读。
    with get_db() as db:
        artifact = db.execute("SELECT id, video_id FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
        if artifact and artifact["video_id"]:
            visible = db.execute(
                f"SELECT 1 FROM videos v WHERE v.id = ? AND {_visible_video_condition('v')}",
                (artifact["video_id"],),
            ).fetchone()
            if not visible:
                raise HTTPException(status_code=404, detail="artifact not found")
            if _is_non_knowledge_video(int(artifact["video_id"])) and not _is_admin():
                raise HTTPException(status_code=404, detail="artifact not found")
    artifact = _get_artifact_or_404(artifact_id)
    media_type = CONTENT_TYPES.get(artifact.get("format") or "", "application/octet-stream")
    return FileResponse(
        artifact["resolved_path"],
        media_type=media_type,
        filename=Path(artifact["resolved_path"]).name,
        content_disposition_type="inline",
    )
