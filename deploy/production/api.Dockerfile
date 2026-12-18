# =============================================================================
# biliup 生产 API 镜像（C1 开放注册 / SuperTokens）
# =============================================================================
# 正式 API 镜像构建方式：
#   - web 在镜像内 npm ci + build，不依赖宿主 node_modules
#   - 基于已验证的 SuperTokens Python 0.31.3 基础镜像
# 生产配置：
#   - 不设置本地 mailbox；SMTP 由环境变量注入
#   - 不设置宿主 HTTP 代理
#   - 业务数据只经挂载卷读写
# =============================================================================

FROM node:22-bookworm-slim AS web-build
WORKDIR /workspace/web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web ./
RUN npm run build

# 基础镜像沿用已验证的 Python 3.13 和 SuperTokens Python SDK 0.31.3。
# 若本地缺少基础镜像，在仓库根目录执行：
#   docker build -t biliup-c5-auth-poc-api:latest deploy/production/base
FROM biliup-c5-auth-poc-api:latest
WORKDIR /workspace
# 容器内直连 compose 服务名 core/postgres；不继承宿主代理。
ENV HTTP_PROXY= HTTPS_PROXY= http_proxy= https_proxy= \
    NO_PROXY=core,postgres,localhost,127.0.0.1 \
    no_proxy=core,postgres,localhost,127.0.0.1
COPY server /workspace/server
COPY --from=web-build /workspace/web/dist /workspace/web/dist
# C1：应用级 SMTP 使用 aiosmtplib。基础镜像提供 Python 运行依赖，
# 显式安装两个投递组件，避免重装整套应用依赖。
COPY requirements.txt /tmp/requirements.txt
RUN set -e; \
    pkg="$(grep -E '^aiosmtplib==' /tmp/requirements.txt | tr -d ' \r')"; \
    test -n "$pkg"; \
    sms="$(grep -E '^alibabacloud-dypnsapi20170525==' /tmp/requirements.txt | tr -d ' \r')"; \
    test -n "$sms"; \
    python -m pip install --no-cache-dir "$pkg" "$sms"; \
    python -c "import aiosmtplib; from alibabacloud_dypnsapi20170525.client import Client"
ENV PYTHONPATH=/workspace/server
EXPOSE 8765
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8765", "--log-level", "info"]
