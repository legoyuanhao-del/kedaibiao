"""Public share-text resolver. Redirects use pinned public DNS addresses, no cookies/proxy/body."""
import asyncio
import http.client
import ipaddress
import re
import socket
import ssl
import time
import threading
from collections import OrderedDict
from urllib.parse import urlsplit, urljoin, parse_qs
from fastapi import HTTPException
from app.core.video_key import make_video_key

SHORT_HOSTS = {'b23.tv', 'www.b23.tv'}
BV = r'BV[0-9A-Za-z]{10}'
MESSAGE = '该视频尚未收录，请用电脑端安装 B站课代表 浏览器插件打开原视频一键收录'
_rate = OrderedDict()
_lock = threading.Lock()


def rate_limit(address, now=None):
    now = time.monotonic() if now is None else now
    with _lock:
        # Small, bounded per-process abuse guard, independent of cookie/auth state.
        times = [t for t in _rate.pop(address, []) if t > now - 60]
        if len(times) >= 20:
            _rate[address] = times
            raise HTTPException(429, {'code': 'LINK_RATE_LIMIT', 'message': '查询太频繁，请稍后再试。'})
        _rate[address] = times + [now]
        while len(_rate) > 4096:
            _rate.popitem(last=False)


def checked_url(url):
    p = urlsplit(url)
    host = (p.hostname or '').lower()
    if (p.scheme not in ('http', 'https') or p.username is not None or p.password is not None
            or p.port not in (None, 80, 443) or '\\' in url or any(ord(c) < 33 for c in url)
            or not (host in SHORT_HOSTS or host == 'bilibili.com' or host.endswith('.bilibili.com'))):
        raise ValueError('invalid URL')
    return p


def extract(text):
    url = re.search(r'https?://[^\s<>"\u3000]+', text, re.I)
    if url:
        value = url[0].rstrip('，。；！!）)】]')
        checked_url(value)
        return value
    bare_short = re.search(r'(?<![\w.])(?:www\.)?b23\.tv/[A-Za-z0-9]+', text)
    if bare_short:
        return 'https://' + bare_short[0]
    if re.search(BV + r'(?:_p|\s+p)(?:0[0-9]*|-[0-9]+)(?![0-9])', text):
        raise ValueError('invalid page')
    m = re.search(r'(?<![A-Za-z0-9])(' + BV + r')(?:(?:_p|\s+p)([1-9][0-9]*))?(?![A-Za-z0-9_])', text)
    if not m:
        raise ValueError('invalid BV')
    return identity(m[1], m[2])


def identity(bvid, page):
    page = int(page) if page is not None else None
    make_video_key(bvid, page or 1)
    return bvid, page


def from_url(url):
    p = checked_url(url)
    m = re.search(r'/video/(' + BV + r')(?:/|$)', p.path)
    if not m:
        raise ValueError('invalid video URL')
    pages = parse_qs(p.query, keep_blank_values=True).get('p')
    if pages and (len(pages) != 1 or not re.fullmatch(r'[1-9][0-9]*', pages[0])):
        raise ValueError('invalid page')
    return identity(m[1], pages[0] if pages else None)


def public_addresses(host, port):
    addresses = list(dict.fromkeys(item[4][0] for item in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))
    if not addresses:
        raise ValueError('DNS empty')
    for address in addresses:
        ip = ipaddress.ip_address(address)
        ip = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped else ip
        if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            raise ValueError('non-public address')
    return addresses


def redirect_once(url, addresses, timeout):
    p = checked_url(url)
    port = p.port or (443 if p.scheme == 'https' else 80)
    conn = http.client.HTTPConnection(p.hostname, port, timeout=timeout)
    # Connect to the validated IP, never resolve the hostname again (DNS rebinding).
    sock = socket.create_connection((addresses[0], port), timeout=timeout)
    try:
        if p.scheme == 'https':
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=p.hostname)
        conn.sock = sock
        conn.request('GET', p.path + ('?' + p.query if p.query else ''), headers={'Host': p.netloc, 'User-Agent': 'Bili-Link-Resolver', 'Connection': 'close'})
        response = conn.getresponse()
        if response.status not in (301, 302, 303, 307, 308):
            raise ValueError('not a redirect')
        target = response.getheader('Location')
        if not target:
            raise ValueError('missing redirect')
        # Do not read or return the remote body; Set-Cookie is never used.
        return urljoin(url, target)
    finally:
        conn.close()
        sock.close()


async def resolve(text):
    try:
        value = extract(text)
    except (ValueError, OverflowError):
        return {'status': 'invalid', 'message': '请粘贴有效的 B 站视频链接或 BV 号。'}
    if isinstance(value, tuple):
        return value
    try:
        if checked_url(value).hostname not in SHORT_HOSTS:
            return from_url(value)
        async def follow():
            nonlocal value
            deadline = time.monotonic() + 3
            for _ in range(2):
                p = checked_url(value)
                addresses = await asyncio.to_thread(public_addresses, p.hostname, p.port or (443 if p.scheme == 'https' else 80))
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('redirect deadline')
                value = await asyncio.to_thread(redirect_once, value, addresses, remaining)
                dest = checked_url(value)
                if dest.hostname not in SHORT_HOSTS:
                    # Validate every redirect's DNS, including the final non-fetched destination.
                    await asyncio.to_thread(public_addresses, dest.hostname, dest.port or (443 if dest.scheme == 'https' else 80))
                    return from_url(value)
            raise ValueError('too many redirects')
        return await asyncio.wait_for(follow(), timeout=3)
    except (ValueError, OSError, http.client.HTTPException, asyncio.TimeoutError):
        return {'status': 'resolve_failed', 'message': '短链暂时无法解析，请重试或粘贴完整视频链接。'}


def lookup(db, bvid, page):
    from app.api.shared import _visible_video_condition, _non_knowledge_condition
    from app.services.creator_blocks import blocked_video, MESSAGE as BLOCKED_MESSAGE
    if blocked_video(db,bvid=bvid):
        return {"status":"blocked", "message":BLOCKED_MESSAGE}
    rows = db.execute(f'''SELECT v.id,v.bvid,v.page_number,v.title,v.part_title FROM videos v
        WHERE v.bvid=? AND {_visible_video_condition('v')} AND NOT {_non_knowledge_condition('v')}
        ORDER BY v.page_number''', (bvid,)).fetchall()
    items = [{**dict(row), 'video_key': make_video_key(row['bvid'], row['page_number']),
              'path': f"/video/{row['bvid']}?p={row['page_number']}"} for row in rows]
    if page is None and len(items) > 1:
        return {'status': 'choose_part', 'parts': items}
    hit = next((r for r in items if page is None or r['page_number'] == page), None)
    if hit:
        return {'status': 'found', **hit}
    return {'status': 'not_found', 'bvid': bvid, 'page_number': page, 'message': MESSAGE}
