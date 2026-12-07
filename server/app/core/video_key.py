"""唯一业务身份：BV（含历史合成BV）+ 分P。只映射，不修改内部主外键。"""
from __future__ import annotations
import re

MAX_PAGE = 9007199254740991  # 与浏览器 Number 的安全整数范围一致。
BVID = re.compile(r'BV[0-9A-Za-z]{10}(?:::[0-9A-Za-z_-]+)?', re.I)


def make_video_key(bvid: str, page_number: int) -> str:
    if not BVID.fullmatch(str(bvid)) or not re.fullmatch(r'[1-9][0-9]*', str(page_number)) or len(str(page_number)) > 16 or int(page_number) > MAX_PAGE:
        raise ValueError('invalid BV/page identity')
    return f'{bvid}_p{page_number}'


def parse_video_key(value) -> tuple[str, int | None]:
    """精确新键与旧BV::pN；裸BV只有确定单P才由数据库解析。"""
    value = str(value).strip()
    match = re.fullmatch(r'(.+)_p([1-9][0-9]*)', value)
    if match and BVID.fullmatch(match[1]) and len(match[2]) <= 16 and int(match[2]) <= MAX_PAGE:
        return match[1], int(match[2])
    legacy = re.fullmatch(r'(BV[0-9A-Za-z]{10})::p([1-9][0-9]*)', value, re.I)
    if legacy and len(legacy[2]) <= 16 and int(legacy[2]) <= MAX_PAGE:
        return legacy[1], int(legacy[2])
    if BVID.fullmatch(value) and not re.search(r'(?:_p|::p)[0-9]+$', value):
        return value, None
    raise ValueError('invalid video key')


def video_identity(row) -> dict:
    """API附加字段；未知身份不猜P1，不把job.id当video.id。"""
    bvid = row.get('bvid') or row.get('video_bvid')
    page = row.get('page_number')
    if not bvid or page is None:
        return {}
    return {'video_key': make_video_key(bvid, page), 'bvid': bvid, 'page_number': page}


def motion_identity(row) -> dict:
    result = video_identity(row)
    return {**result, **({'videoKey': result['video_key'], 'pageNumber': result['page_number']} if result else {})}
