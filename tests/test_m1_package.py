"""M1 插件安装包和服务端 Cookie 配置契约。"""

import asyncio
import io
import json
from pathlib import Path
import shutil
import zipfile

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "extension"


@pytest.fixture
def app_modules(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "server"))
    from app.api import routes_user
    from app.services import bilibili

    return routes_user, bilibili


def extension_client(routes_user):
    app = FastAPI()
    app.include_router(routes_user.router, prefix="/api")
    return TestClient(app)


def test_download_contains_only_chrome_runtime_files(app_modules, monkeypatch, tmp_path):
    routes_user, _ = app_modules
    staged = tmp_path / "extension"
    shutil.copytree(EXTENSION, staged)
    (staged / "extra-test.js").write_text("// 测试文件", encoding="utf-8")
    monkeypatch.setattr(routes_user, "EXTENSION_DIR", staged)

    with extension_client(routes_user) as client:
        download = client.get("/api/extension/download")
        health = client.get("/api/health")
    assert download.status_code == health.status_code == 200
    assert download.headers["content-type"] == "application/zip"
    assert "attachment" in download.headers["content-disposition"]

    with zipfile.ZipFile(io.BytesIO(download.content)) as package:
        manifest = json.loads(package.read("manifest.json"))
        expected = {
            "manifest.json",
            "options.js",  # options.html
            "site-links.js",  # options.html and help.html
            "help.html",  # background.js
            "_locales/zh_CN/messages.json",
            "_locales/en_US/messages.json",
            manifest["background"]["service_worker"],
            manifest["options_page"],
            manifest["action"]["default_popup"],
            manifest["action"]["default_icon"],
            *manifest["icons"].values(),
        }
        for script in manifest["content_scripts"]:
            expected.update(script["js"])
            expected.update(script.get("css", []))
        assert set(package.namelist()) == expected
        assert len(package.namelist()) == len(expected)
        assert package.testzip() is None
        assert all(package.read(name) == (staged / name).read_bytes() for name in expected)
        assert health.json()["extension_version"] == manifest["version"]


def test_download_rejects_incomplete_extension(app_modules, monkeypatch, tmp_path):
    routes_user, _ = app_modules
    staged = tmp_path / "extension"
    shutil.copytree(EXTENSION, staged)
    (staged / "reading-renderer.js").unlink()
    monkeypatch.setattr(routes_user, "EXTENSION_DIR", staged)

    with extension_client(routes_user) as client:
        response = client.get("/api/extension/download")
    assert response.status_code == 503
    assert "运行文件" in response.json()["detail"]


def write_fake_cookie(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f".bilibili.com\tTRUE\t/\tTRUE\t0\tFAKE_TEST\t{value}\n", encoding="utf-8")
    path.chmod(0o600)


def test_cookie_path_prefers_environment_then_data(app_modules, monkeypatch, tmp_path):
    _, bilibili = app_modules
    monkeypatch.setattr(bilibili, "ROOT_DIR", tmp_path)
    custom = tmp_path / "custom" / "fake.txt"
    default = tmp_path / "data" / "bilibili_cookies.txt"
    write_fake_cookie(custom, "custom")
    write_fake_cookie(default, "default")

    monkeypatch.setenv("BLIH_BILI_COOKIES_FILE", str(custom))
    assert bilibili.bilibili_cookie_header() == "FAKE_TEST=custom"
    custom.unlink()
    assert bilibili.bilibili_cookie_header() == "FAKE_TEST=default"
    monkeypatch.delenv("BLIH_BILI_COOKIES_FILE")
    assert bilibili.bilibili_cookie_header() == "FAKE_TEST=default"


def test_missing_cookie_reports_safe_hint_when_subtitle_requires_login(app_modules, monkeypatch, tmp_path):
    _, bilibili = app_modules
    monkeypatch.setattr(bilibili, "ROOT_DIR", tmp_path)
    monkeypatch.setenv("BLIH_BILI_COOKIES_FILE", str(tmp_path / "private-path" / "missing.txt"))
    assert bilibili.bilibili_cookie_header() == ""

    async def fake_view(_):
        return {"aid": 1, "pages": [{"page": 1, "cid": 11}, {"page": 2, "cid": 22}]}

    requests = []
    original_client = httpx.AsyncClient

    def fake_transport(request):
        requests.append(request)
        return httpx.Response(200, json={"code": 0, "data": {"need_login_subtitle": True}})

    def fake_client(**kwargs):
        return original_client(transport=httpx.MockTransport(fake_transport), **kwargs)

    monkeypatch.setattr(bilibili, "fetch_video_view", fake_view)
    monkeypatch.setattr(bilibili.httpx, "AsyncClient", fake_client)
    with pytest.raises(RuntimeError, match="需要 B 站登录 Cookie") as error:
        asyncio.run(bilibili.fetch_video_subtitle("BV1A12345678", 2))
    assert "private-path" not in str(error.value)
    assert requests[0].url.params["cid"] == "22"
    assert "cookie" not in requests[0].headers
    with pytest.raises(RuntimeError, match="指定分P"):
        asyncio.run(bilibili.fetch_video_subtitle("BV1A12345678", 3))
    assert len(requests) == 1


@pytest.mark.parametrize("route, page_param", [("subtitle", "page"), ("conclusion", "p")])
def test_bilibili_live_routes_require_explicit_page_for_multipart(app_modules, monkeypatch, route, page_param):
    _, bilibili = app_modules
    from app.api.routes_video import misc
    from app.services import bilibili_conclusion

    bvid = "BV1A12345678"
    requested_cids = []
    metadata = {
        "aid": 1,
        "cid": 11,
        "owner": {"mid": 42},
        "videos": 2,
        "pages": [{"page": 1, "cid": 11}, {"page": 2, "cid": 22}],
    }

    async def view(_):
        return metadata

    async def signed(params):
        return params

    def transport(request):
        cid = request.url.params.get("cid")
        if request.url.path == "/x/player/v2":
            requested_cids.append(cid)
            return httpx.Response(200, json={"code": 0, "data": {"subtitle": {"subtitles": [
                {"lan": "zh", "subtitle_url": f"https://subtitle.example.test/{cid}"},
            ]}}})
        if request.url.path.endswith("/conclusion/get"):
            requested_cids.append(cid)
            return httpx.Response(200, json={"code": 0, "data": {"model_result": {"outline": [{"title": "离线章节"}]}}})
        return httpx.Response(200, json={"body": [{"from": 0, "to": 1, "content": "离线字幕"}]})

    original_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original_client(transport=httpx.MockTransport(transport), **kwargs))
    monkeypatch.setattr(bilibili, "bilibili_cookie_header", lambda: "")
    monkeypatch.setattr(bilibili, "fetch_video_view", view)
    monkeypatch.setattr(bilibili_conclusion, "fetch_video_view", view)
    monkeypatch.setattr(bilibili_conclusion, "bilibili_cookie_header", lambda: "")
    monkeypatch.setattr(bilibili_conclusion, "_signed_params", signed)
    monkeypatch.setattr(misc, "_bybvid_row_for_viewer", lambda *_: None)

    app = FastAPI()
    app.include_router(misc.router, prefix="/api")
    with TestClient(app) as client:
        address = f"/api/bilibili/{route}"
        response = client.get(address, params={"bvid": bvid})
        assert response.status_code == 400 and "指定分P" in response.json()["detail"]
        for invalid in (0, -1, "1.5"):
            assert client.get(address, params={"bvid": bvid, page_param: invalid}).status_code == 422
        assert client.get(address, params={"bvid": bvid, page_param: 3}).status_code == 400
        assert requested_cids == []
        for page, cid in ((1, 11), (2, 22)):
            valid = client.get(address, params={"bvid": bvid, page_param: page})
            assert valid.status_code == 200, valid.text
            assert (valid.json()["page_number"], valid.json()["cid"]) == (page, cid)
        metadata["pages"] = metadata["pages"][:1]
        assert client.get(address, params={"bvid": bvid}).status_code == 400  # 总数已证明多 P。
        metadata["videos"] = 1
        single = client.get(address, params={"bvid": bvid})
        assert single.status_code == 200
        assert (single.json()["page_number"], single.json()["cid"]) == (1, 11)
    assert requested_cids == ["11", "22", "11"]
