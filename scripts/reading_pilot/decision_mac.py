"""显式选择的 Mac 试读客户端。仅用于获准交给外部模型的公开材料。

with MacDecisions(key_file=protected_path, proxy=loopback_url, token_budget=budget) as decide:
    result = await run_light(..., manual=True, decide=decide)

不读取环境变量，不自动启动，不改变服务端模型路由。预算按单个串行批次计算。
"""
import json
import os
import stat
import sys
import threading

import httpx


class MacDecisions:
    def __init__(self, *, key_file, proxy, token_budget):
        if sys.platform != "darwin" or proxy not in ("http://127.0.0.1:7897", "http://127.0.0.1:8118"):
            raise ValueError("仅限本机 Mac 代理")
        if type(token_budget) is not int or token_budget < 1:
            raise ValueError("必须明确本批次输入预算")
        self._path = key_file
        self._lock = threading.Lock()
        self._http = httpx.Client(proxy=proxy, trust_env=False, follow_redirects=False, timeout=55)
        self.remaining = token_budget
        self.tokens = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self._http.close()

    def _credential(self):
        with os.fdopen(os.open(self._path, os.O_RDONLY | os.O_NOFOLLOW)) as f:
            info = os.fstat(f.fileno())
            if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_uid != os.getuid()):
                raise PermissionError("需本人所有的 0600 凭据文件")
            key = json.load(f)["google"]["key"].strip()
            if not key or not key.isascii() or not key.isprintable():
                raise ValueError("凭据不可用")
            return key

    def __call__(self, text, questions):
        payload = json.dumps({"model": "gemini-decision-2", "input": text,
                              "questions": questions}, ensure_ascii=False).encode()
        # 用 UTF-8 字节数保守预留，成功按实际用量替换，失败不再次投递。
        reserve = len(payload) + 1024
        with self._lock:
            if self.remaining < reserve:
                raise ValueError("本轮可用额度不足")
            key = self._credential()
            self.remaining -= reserve
            try:
                response = self._http.post(
                    "https://generativelanguage.googleapis.com/v1beta/decisions",
                    content=payload, headers={"Content-Type": "application/json", "x-goog-api-key": key})
            except httpx.HTTPError:
                raise RuntimeError("本机判定请求未完成") from None
            if response.status_code != 200:
                raise RuntimeError(f"判定不可用，HTTP {response.status_code}")
            body = response.json()
            used = body["usage"]["total_input_tokens"]
            if type(used) is not int or used <= 0 or set(body["answers"]) != set(questions):
                raise ValueError("判定响应不完整")
            self.tokens += used
            self.remaining += reserve - used
            return body["answers"]
