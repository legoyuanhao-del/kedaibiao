import asyncio
import hmac
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

from app.api.routes import (
    _extension_authorization_scopes,
    _extension_scope_for_request,
    _enforce_extension_read_object,
    _has_invalid_extension_bearer,
    _set_request_auth_unavailable,
    _set_request_extension_authorization,
    _set_request_service_token,
    _set_request_user,
    router,
)
from app.api.prompts import router as prompts_router
from app.api.routes_motion import router as motion_router
from app.core.database import init_db
from app.services.jobs import ensure_jobs_columns
from app.services.library import ensure_default_prompt_templates

# K1.1: 服务端令牌认证 - 从环境变量读取，用于批量脚本在VPS本机运行
SERVICE_TOKEN = os.environ.get("BLIH_SERVICE_TOKEN", "")


SERVER_DIR = Path(__file__).resolve().parents[1]
RETIRED_AUTH_PATHS = frozenset({
    "/api/auth/login", "/api/auth/logout", "/api/auth/change-password",
})


# Vue SPA fallback：继承 StaticFiles，真实文件 404 时回退到 index.html
class VueStaticFiles(StaticFiles):
    async def get_response(self, path: str, scope):
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code == 404:
                # 真实静态资源（assets/ 下）找不到就 404，不交 fallback
                if path.startswith("assets/"):
                    raise
                index = self.directory / "index.html"
                if index.is_file():
                    return FileResponse(index)
            raise


def create_app() -> FastAPI:
    init_db()
    # E10-B：Web 重启**不得**把 queued/running job 标 failed——任务由独立 worker 承接，
    # 持久队列在 SQLite 里不受 Web 生命周期影响。这里只确保队列字段存在（幂等）。
    ensure_jobs_columns()
    ensure_default_prompt_templates()
    app = FastAPI(title="B站课代表", version="0.1.0")
    # 邮箱和短信验证码登录共用 SuperTokens 会话；缺 Core 时受保护业务返回 503。
    from app.services.mature_auth import configured as mature_auth_configured, initialise as initialise_mature_auth
    initialise_mature_auth()
    if mature_auth_configured():
        from supertokens_python.framework.fastapi import get_middleware
        app.add_middleware(get_middleware())
        from app.services.runtime_ops import SignupQuotaBoundary
        app.add_middleware(SignupQuotaBoundary)
    allowed_origins = [value.strip() for value in os.environ.get(
        "BLIH_ALLOWED_ORIGINS",
        os.environ.get("BLIH_WEBSITE_DOMAIN", "http://localhost:5173"),
    ).split(",") if value.strip()]
    app.add_middleware(
        CORSMiddleware,
        # Cookie 会话不能与任意 Origin 组合；生产必须明确写网站域名。
        allow_origins=allowed_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(GZipMiddleware, minimum_size=500, compresslevel=5)

    # EA-19：维护窗口期间，业务写请求必须在任何路由/认证处理之前被统一拒绝。
    # 不能只挂在 /api 聚合 router 上，因为 prompt 市场等有独立挂载；worker 不经过
    # HTTP，因此已入队/运行任务不会被中断。维护控制端点本身和 CORS OPTIONS 是仅有
    # 白名单，GET/HEAD（包括健康检查）保持正常读取。
    @app.middleware("http")
    async def maintenance_write_gate(request: Request, call_next):
        method = request.method.upper()
        path = request.url.path
        is_control = path == "/api/admin/maintenance" and method in ("GET", "POST")
        if method not in ("GET", "HEAD", "OPTIONS") and not is_control:
            from app.services.maintenance import get_maintenance_state, maintenance_rejection_detail
            state = get_maintenance_state()
            if state.get("enabled"):
                return JSONResponse(
                    status_code=503,
                    content={"detail": maintenance_rejection_detail(str(state.get("reason") or ""))},
                    headers={"Retry-After": "60"},
                )
        return await call_next(request)

    # Token 认证中间件：读取 Authorization: Bearer <token>，设置当前用户
    @app.middleware("http")
    async def token_auth(request: Request, call_next):
        _set_request_user(None)
        _set_request_auth_unavailable(False)
        _set_request_service_token(False)  # E2: 每请求重置服务令牌标记，避免跨请求泄漏
        _set_request_extension_authorization(None)
        from app.services import admin_auth
        admin_auth.clear()
        account_auth_unavailable = False
        # U13-T: a present motion header owns authentication; bad credentials never fall back to cookies.
        motion_token = request.headers.get("X-Motion-Agent-Token")
        if motion_token is not None:
            from app.services.motion_agent_auth import authenticate, allowed
            try:
                agent = authenticate(motion_token)
                if not allowed(request.method, request.url.path):
                    raise HTTPException(403, "motion credential cannot access this method/path")
                request.state.motion_agent = agent
            except HTTPException as exc:
                return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail}, headers={"Cache-Control": "no-store"})
            # call_next still enters maintenance_write_gate; no write-gate exemption.
            return await call_next(request)
        from app.services.public_account_mode import enabled as accounts_enabled, phone_trial, MESSAGE
        path = request.url.path
        # 在身份 SDK 之前阻止邮箱注册、找回和原生验证码接口。
        if phone_trial() and path.lower().startswith('/api/auth/') and not (
            request.method == "POST" and path in {
                "/api/auth/phone/send", "/api/auth/phone/verify", "/api/auth/session/refresh", "/api/auth/signout",
            }
        ):
            return JSONResponse(status_code=403, content={'detail': {'code': 'PHONE_TRIAL_ONLY', 'message': '当前仅开放手机号试用。'}},
                                headers={'Cache-Control': 'no-store'})
        if request.method == "POST" and path in RETIRED_AUTH_PATHS:
            return await call_next(request)
        if not accounts_enabled() and (path == '/api/auth' or path.startswith('/api/auth/') or path == '/api/me' or path.startswith('/api/me/')):
            return JSONResponse(status_code=403, content={'detail': {'code': 'PUBLIC_ACCOUNTS_CLOSED', 'message': MESSAGE}}, headers={'Cache-Control': 'no-store'})
        if ((path == '/api/admin/maintenance' and request.method in {'GET', 'POST'})
                or (path in {'/api/admin/session/login', '/api/admin/session/exchange'} and request.method == 'POST')):
            return await call_next(request)  # These exact routes verify their own narrow credentials.
        if path.startswith('/api/') and admin_auth.has_session(request):
            try:
                admin_auth.authenticate(request)
            except HTTPException as exc:
                return JSONResponse(status_code=exc.status_code, content={'detail': exc.detail}, headers={'Cache-Control': 'no-store'})
            return await call_next(request)  # Independent of public Core availability.
        if not accounts_enabled():
            # 不读取旧Cookie/插件码，不访问Core，也不把旧身份降权后再恢复。
            return await call_next(request)
        if not request.url.path.startswith("/api/") and not request.headers.get("authorization"):
            # 静态页面本来就是公开内容，不让认证Core停机拖住文章/样式资源。
            return await call_next(request)
        from app.services.extension_authorizations import TOKEN_PREFIX, resolve_authorization
        authorization = request.headers.get("authorization", "")
        token = authorization[7:] if authorization.startswith("Bearer ") else ""
        if token.startswith(TOKEN_PREFIX):
            # 有限码优先，不能被同浏览器网页Cookie升级，也不依赖邮件认证Core在线。
            grant = resolve_authorization(token)
            if grant:
                _set_request_extension_authorization(set(grant["extension_authorization"]["scopes"]), grant=grant)
                _set_request_user(grant)
            else:
                _set_request_extension_authorization(None, invalid_bearer=True)
        else:
            from app.services.mature_auth import AuthCoreUnavailable, resolve_user
            if not mature_auth_configured():
                _set_request_auth_unavailable(True)
                account_auth_unavailable = True
            try:
                # 只给认证读取设总时限，不取消注册/改密等Core写操作来假装回滚。
                user = await asyncio.wait_for(resolve_user(request), timeout=8)
                if user:
                    _set_request_user(user)
                elif token:
                    _set_request_extension_authorization(None, invalid_bearer=True)
            except AuthCoreUnavailable:
                _set_request_auth_unavailable(True)
                account_auth_unavailable = True
            except asyncio.TimeoutError:
                _set_request_auth_unavailable(True)
                account_auth_unavailable = True
            except HTTPException as exc:
                return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail}, headers={"Cache-Control": "no-store"})
        if (getattr(request.state, "account_session_needs_refresh", False)
                and request.url.path.startswith("/api/")
                and not request.url.path.startswith("/api/auth/")):
            from app.services.mature_auth import session_refresh_response
            response = await session_refresh_response(request)
            response.headers["Cache-Control"] = "no-store"
            return response
        if account_auth_unavailable and (request.url.path == "/api/me" or request.url.path.startswith(("/api/me/", "/api/auth/"))):
            return JSONResponse(status_code=503, content={"detail": "账号服务暂不可用，请稍后重试；文章和动画仍可阅读。"}, headers={"Cache-Control": "no-store"})
        if _has_invalid_extension_bearer():
            return JSONResponse(status_code=401, content={"detail": "插件授权码无效、已过期或已撤销"})
        if (getattr(request.state, "account_session_invalid", False)
                and (request.method not in {"GET", "HEAD", "OPTIONS"} or request.url.path == "/api/me")
                and request.url.path.startswith("/api/")
                and not request.url.path.startswith("/api/auth/")):
            # 无效旧Cookie不是一次主动匿名请求，交SDK恢复/退出后再重试。
            return JSONResponse(status_code=401, content={"detail": "登录会话已失效，请重新登录后操作。"}, headers={"Cache-Control": "no-store"})
        scopes = _extension_authorization_scopes()
        if scopes is not None:
            required_scope = _extension_scope_for_request(request.method, request.url.path)
            if not required_scope or required_scope not in scopes:
                return JSONResponse(status_code=403, content={"detail": "插件授权码无权访问此接口"})
            try:
                _enforce_extension_read_object(request.method, request.url.path)
            except HTTPException as exc:
                return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
        # 密码变更后的撤销若尚未完成，旧凭据不能继续执行业务。
        # 网站仅能读取自己的恢复状态、证明当前密码完成恢复或走SDK重新登录。
        # 公开阅读按匿名权限继续，插件凭据不降级为匿名以绕过限制。
        if request.url.path.startswith("/api/"):
            account_user = _current_user()
            # 未验证账号仍有可信会话身份；仅用来检查安全恢复，不能授予业务权限。
            account_user_id = account_user.get("id") or getattr(request.state, "account_identified_user_id", None)
            if account_user_id:
                from app.services.account_security import pending_security_operation
                pending = pending_security_operation(int(account_user_id))
                if pending:
                    recovery_routes = {
                        ("GET", "/api/me"),
                        ("GET", "/api/me/account"),
                        ("POST", "/api/me/security/password/recover"),
                    }
                    sdk_route = request.url.path.startswith("/api/auth/")
                    if scopes is None and (sdk_route or (request.method, request.url.path) in recovery_routes):
                        pass
                    elif scopes is None and request.method in {"GET", "HEAD"} and _is_public_read(request.method, request.url.path):
                        _set_request_user(None)
                    else:
                        return JSONResponse(status_code=409, content={"detail": {
                            **pending,
                            "code": "ACCOUNT_SECURITY_PENDING",
                            "message": "账号安全处理尚未完成，请到我的账号继续处理后再操作。",
                            "pending_security_operation": pending,
                        }}, headers={"Cache-Control": "no-store"})
        return await call_next(request)

    # 前端静态资源（首页/JS/CSS）禁用强缓存：浏览器每次带 ETag 校验，
    # 没变返回 304（省流量），变了立刻拿到新版——避免发版后旧 JS 卡缓存导致白屏。
    @app.middleware("http")
    async def no_cache_for_assets(request: Request, call_next):
        path = request.url.path
        # U13-T approval: exact canonical motion asset URLs must never be cached,
        # including dependency rejection and failures before a route response exists.
        import re
        motion_asset = bool(re.fullmatch(r"/api/motion-assets/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/.+", path))
        try:
            response = await call_next(request)
        except Exception:
            if motion_asset:
                return JSONResponse(status_code=500, content={"detail": "motion resource unavailable"}, headers={"Cache-Control": "no-store"})
            raise
        if motion_asset or path in {"/api/auth/phone/send", "/api/auth/phone/verify"}:
            response.headers["Cache-Control"] = "no-store"
        elif (
            request.method == "GET"
            and "cache-control" not in response.headers
            and (path.startswith(("/api/videos/", "/api/creators/", "/api/knowledge/videos/"))
                 or path == "/api/bilibili/conclusion")
        ):
            # 这些入口的素材和状态可按当前读者变化，避免缓存跨身份复用。
            response.headers["Cache-Control"] = "private, no-store"
        elif path == "/" or path.endswith((".html", ".js", ".css")):
            response.headers["Cache-Control"] = "no-cache"
        return response

    # M7.4.A: 三档门禁（公开读 / 需登录 / 需LLM凭证）
    from fastapi import Depends
    from app.api.routes import _require_auth as _api_require_auth, _current_user

    # ① 公开读：匿名可访问
    def _is_public_read(method: str, path: str) -> bool:
        # A批准R07：匿名只能读取精确状态端点，故障时也能显示明确反馈。
        if method == "GET" and path in {"/api/auth-status", "/api/ops-status"}:
            return True
        public_prefixes = [
            "/api/me", "/api/config/public", "/api/health", "/api/dashboard",
            "/api/jobs", "/api/jobs/",
        ]
        for p in public_prefixes:
            if path == p or (p.endswith("/") and path.startswith(p)):
                return True
        # GET 前缀匹配
        if method == "GET":
            get_public = [
                "/api/videos", "/api/artifacts/", "/api/bilibili/",
                "/api/creators", "/api/prompt-templates",
                "/api/knowledge",  # 阶段2：学科树/新分类/作者投影公开读（admin 端点仍走 _require_admin）
            ]
            for p in get_public:
                if path == p or path.startswith(p if p.endswith("/") else f"{p}/"):
                    return True
        # POST /videos/exists
        if method == "POST" and path == "/api/videos/exists":
            return True
        return False

    # ③' 匿名可写、但不消耗 LLM：仅存字幕原文/视频资料，不跑模型 → 登录或匿名都放行（匿名限速防刷）。
    #     capture/transcript 经核查不调用 LLM，之前误归到「需LLM凭证」档，导致匿名上传被 401。
    def _is_anon_writable(method: str, path: str) -> bool:
        return method == "POST" and path in ("/api/videos/capture", "/api/videos/transcript")

    # ③ 需LLM凭证：登录 或 匿名带 BYOK 头（真正消耗模型的接口）
    def _is_llm_operation(method: str, path: str) -> bool:
        if method != "POST":
            return False
        llm_paths = [
            "/api/videos/summary", "/api/videos/save", "/api/videos/save-async", "/api/merge/suggest",
        ]
        for p in llm_paths:
            if path == p:
                return True
        # 新增会调模型的入口时同步登记。
        # ⚠️ 这个白名单是按后缀**逐个枚举**的：新增此类端点必须同步登记，
        # 否则会掉进下面的"默认需登录"，服务端令牌用不了。
        # 2026-08-12 踩过：classify-async 漏登记，批量跑第一条就 401「请先登录」。
        for suffix in (
            "/reanalyze-async",
            "/restructure-async",
            "/generate-async",
            "/classify-async",
            "/analysis-chain/standardize-async",
            "/analysis-chain/typed-async",
            "/analysis-chain/both-async",
            "/paragraph-summary",
        ):
            if suffix in path and path.startswith("/api/videos/") and method == "POST":
                return True
        return False

    async def _api_auth_dependency(request: Request):
        from app.services.creator_blocks import check_write_request, check_read_request
        await check_write_request(request)
        check_read_request(request)
        path = request.url.path
        method = request.method

        # Dedicated motion identities and public isolated resources, exact methods and routes only.
        from app.services.motion_agent_auth import allowed as motion_agent_allowed
        if motion_agent_allowed(method, path):
            if not getattr(request.state, "motion_agent", None):
                raise HTTPException(401, "motion credential required")
            return
        import re
        if method == "GET" and (
            re.fullmatch(r"/api/motion-player/[0-9a-f-]{36}", path)
            or re.fullmatch(r"/api/motion-assets/[0-9a-f-]{36}/.+", path)
        ):
            return  # Route rechecks public source + three-key binding on every resource read.

        if (method == "POST" and path in RETIRED_AUTH_PATHS) or path == "/api/extension/download":
            return
        if method == "POST" and path in {"/api/auth/phone/send", "/api/auth/phone/verify"}:
            return  # 路由内单独检查开关、限流和 Core 挑战；入口允许匿名访问。

        # EA-19：发布脚本需要在没有浏览器 session 的情况下开/关维护闸门。
        # 仅把精确 GET/POST 交给维护路由验证其专用令牌；不使用后台会话代替它。
        if path == "/api/admin/maintenance" and method in ("GET", "POST"):
            return
        if path in ('/api/admin/session/login', '/api/admin/session/exchange') and method == 'POST':
            return

        from app.services import admin_auth
        from app.services.admin_permissions import requires_admin, is_admin_read
        if _is_llm_operation(method, path) and not admin_auth.current_user():
            # Existing public analysis requests remain closed. This does not block
            # explicitly authenticated private backend operations on the same path.
            from app.services.public_account_mode import require_enabled
            require_enabled()
        if requires_admin(request):
            if not admin_auth.current_user():
                # Public-mode admins retain their existing identity, but need the same
                # private owner proof. Closed mode never revives a legacy session.
                from app.services.public_account_mode import enabled as accounts_enabled
                if accounts_enabled() and _current_user().get('role') == 'admin':
                    from app.services.mature_auth import require_private_proxy_owner
                    require_private_proxy_owner(request, _current_user())
                else:
                    admin_auth.authenticate(request)
            return
        if admin_auth.current_user() and is_admin_read(request):
            return

        # 归宿决定由路由复核整组分P归属，独立后台可在公众账号关闭时继续操作。
        if admin_auth.current_user() and method == "POST" and path in {
            "/api/merge/commit", "/api/merge/decline", "/api/merge/suggest",
        }:
            return

        if method == 'POST' and path in {'/api/feedback', '/api/videos/resolve-link'}:
            return  # Dedicated atomic IP quota and schema validation in feedback route.

        # ① 公开读
        if _is_public_read(method, path):
            return

        if admin_auth.current_user():
            raise HTTPException(403, {'code': 'ADMIN_OPERATION_NOT_ALLOWED'})

        # 账号补全：旧身份仍可读取原资产和自己的账户，补名前不创建新的业务操作。
        # 仅精确允许自己的用户名/安全动作，不按/account前缀泛化放行。
        user = _current_user()
        account_actions = {
            ("POST", "/api/me/username"),
            ("POST", "/api/me/security/password"),
            ("POST", "/api/me/security/password/recover"),
            ("POST", "/api/me/security/email-change"),
            ("POST", "/api/me/security/email-change/confirm"),
        }
        if method not in {"GET", "HEAD", "OPTIONS"} and user.get("id") and not user.get("username") and (method, path) not in account_actions:
            raise HTTPException(status_code=409, detail={"code": "USERNAME_REQUIRED", "message": "请先到我的账号补齐唯一用户名，再继续此操作。"})

        # ③' 匿名可写但不烧 LLM（存字幕/原文）：登录或匿名都放行，匿名走限速防刷
        if _is_anon_writable(method, path):
            if not _current_user().get("id"):
                from app.api.routes import _check_anon_rate_limit
                _check_anon_rate_limit(request)
            return

        needs_llm_auth = _is_llm_operation(method, path)

        if needs_llm_auth:
            # 检查X-Service-Token头
            service_token = (request.headers.get("X-Service-Token") or "").strip()
            if service_token and SERVICE_TOKEN:
                # 安全比对：使用hmac.compare_digest防止时序攻击
                if hmac.compare_digest(service_token, SERVICE_TOKEN):
                    # K1.1硬要求：只接受来自127.0.0.1的请求
                    client_ip = request.client.host if request.client else ""
                    if client_ip == "127.0.0.1" or client_ip == "::1":
                        # E2: 服务令牌只放行、不授予身份；标记请求来源供落库时写 origin='system'
                        _set_request_service_token(True)
                        return  # 服务端令牌认证通过
                    # 非本地IP，继续检查其他认证方式
                # 令牌不匹配，继续检查其他认证方式

        # ③ 需LLM凭证
        if needs_llm_auth:
            from app.services.public_account_mode import require_enabled
            require_enabled()
            user = _current_user()
            if user.get("id"):
                return  # 已登录
            raise HTTPException(status_code=401, detail="请先注册登录后申请分析")

        # ② 默认：需登录
        _api_require_auth()

    from app.api.routes_plugin_motion import router as plugin_motion_router
    app.include_router(plugin_motion_router)

    app.include_router(motion_router, prefix="/api", dependencies=[Depends(_api_auth_dependency)])
    app.include_router(router, prefix="/api", dependencies=[Depends(_api_auth_dependency)])
    app.include_router(prompts_router, dependencies=[Depends(_api_auth_dependency)])  # 仅保留管理员账号治理

    @app.api_route("/api/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
    async def unknown_api(path: str):
        raise HTTPException(status_code=404, detail="接口不存在或已退出一期")

    @app.api_route('/component-motion/{path:path}', methods=['GET', 'HEAD'], include_in_schema=False)
    async def static_motion_asset(path: str, request: Request):
        import re
        from app.services.creator_blocks import blocked_video
        from app.core.database import get_db
        work = re.match(r"(?:articles/(\d+)(?:/|$)|presentations/(\d+)\.json$)", path)
        vid = next((x for x in work.groups() if x), None) if work else ("258" if path.startswith("standard-258/") else ("69" if path.startswith("pilot/") else request.query_params.get("article")))
        if vid and str(vid).isdigit():
            with get_db() as db:
                if blocked_video(db,int(vid)):
                    raise HTTPException(404, "动画资源未就绪")
        from app.services.static_motion_registry import served_file
        from fastapi.responses import FileResponse
        target = served_file(path)
        if target is None:
            raise HTTPException(404, '动画资源未就绪')
        return FileResponse(target, headers={'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-cache'})

    _vue_dist = SERVER_DIR.parent / "web" / "dist"
    @app.api_route("/legacy", methods=["GET", "HEAD"], include_in_schema=False)
    @app.api_route("/legacy/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def retired_legacy(path: str = ""):
        raise HTTPException(status_code=410, detail="旧版页面已退役，请访问新版视频库")

    if _vue_dist.is_dir():
        # /v2/ 老书签兼容：301 永久重定向到根路径，避免 base 切走后书签失效。
        # 显式注册 GET+HEAD，避免 StaticFiles 的 HEAD 处理抢在 route 前面。
        @app.api_route("/v2", methods=["GET", "HEAD"], include_in_schema=False)
        @app.api_route("/v2/", methods=["GET", "HEAD"], include_in_schema=False)
        async def _redirect_v2_root():
            return RedirectResponse(url="/", status_code=301)

        @app.api_route("/v2/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
        async def _redirect_v2_path(path: str):
            return RedirectResponse(url=f"/{path}", status_code=301)

        app.mount("/", VueStaticFiles(directory=_vue_dist, html=False), name="vue-root")
    else:
        @app.get("/", include_in_schema=False)
        async def frontend_not_built():
            return JSONResponse(status_code=503, content={"detail": "网页构建未就绪"})
    return app


app = create_app()
