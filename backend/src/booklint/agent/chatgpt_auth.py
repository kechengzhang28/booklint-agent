"""Single-user ChatGPT plan session for a local BookLint installation."""

import argparse
import base64
import hashlib
import json
import os
import secrets
import sys
import tempfile
import time
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt
from filelock import FileLock

ISSUER = "https://auth.openai.com"
API = "https://api.openai.com/v1"
ACCESS = "chatgpt.tokens.use.direct"
DYNAMIC = "dynamic_agent_client"
PORT = 14557


class PlanError(RuntimeError):
    pass


def exchange(**form):
    response = httpx.post(
        ISSUER + "/api/accounts/oauth/token", data={"resource": API, **form}, timeout=30
    )
    if response.status_code in (400, 401):
        raise PlanError("授权无效或已过期，请重新登录 ChatGPT")
    response.raise_for_status()
    return response.json()


def identity(tokens, client, nonce):
    raw = tokens["id_token"]
    keys = jwt.PyJWKSet.from_dict(
        httpx.get(ISSUER + "/.well-known/jwks.json", timeout=20)
        .raise_for_status()
        .json()
    )
    key = keys[jwt.get_unverified_header(raw)["kid"]]
    claims = jwt.decode(
        raw,
        key.key,
        algorithms=["RS256"],
        issuer=ISSUER,
        audience=client,
        leeway=5,
        options={"require": ["exp", "nonce", "sub"]},
    )
    if claims["nonce"] != nonce:
        raise PlanError("登录响应与本次请求不匹配")
    return claims["sub"]


def authorize(host, client):
    state, nonce, verifier = [secrets.token_urlsafe(48) for _ in range(3)]
    result = {}
    uri = f"http://127.0.0.1:{PORT}/auth/callback"
    params = dict(
        client_id=client,
        ext_agent_host_id=host,
        response_type="code",
        redirect_uri=uri,
        scope="openid profile email offline_access resource.invoke " + ACCESS,
        resource=API,
        state=state,
        nonce=nonce,
        code_challenge_method="S256",
        code_challenge=base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()
        )
        .decode()
        .rstrip("="),
    )
    if client == DYNAMIC:
        params["agent_name_hint"] = "BookLint Agent"

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):  # noqa: N802
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            if self.headers.get("Host") != f"127.0.0.1:{PORT}":
                self.send_error(400)
                return
            if url.path == "/":
                self.send_response(302)
                self.send_header(
                    "Location", ISSUER + "/api/accounts/authorize?" + urlencode(params)
                )
            elif url.path == "/auth/callback" and query.get("state") == [state]:
                result.update({k: v[0] for k, v in query.items() if len(v) == 1})
                self.send_response(200)
            else:
                self.send_error(400)
                return
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(b"Return to BookLint to check login status.")

    bind = "0.0.0.0" if os.getenv("BOOKLINT_PLAN_DOCKER") == "1" else "127.0.0.1"
    with HTTPServer((bind, PORT), Callback) as server:
        print(f"Continue with ChatGPT: http://127.0.0.1:{PORT}/", flush=True)
        server.timeout = 1
        end = time.monotonic() + 600
        while not result and time.monotonic() < end:
            server.handle_request()
    issued = result.get("client_id", client)
    if (
        not result.get("code")
        or "error" in result
        or issued == DYNAMIC
        or (client != DYNAMIC and issued != client)
    ):
        raise PlanError("登录超时、取消或客户端不匹配")
    tokens = exchange(
        grant_type="authorization_code",
        client_id=issued,
        code=result["code"],
        redirect_uri=uri,
        code_verifier=verifier,
    )
    return issued, identity(tokens, issued, nonce), tokens


def catalog(token):
    data = (
        httpx.get(
            API + "/models", headers={"Authorization": "Bearer " + token}, timeout=30
        )
        .raise_for_status()
        .json()
    )
    return [m["slug"] for m in data["models"] if m.get("visibility") == "list"]


class Session:
    def __init__(self, folder=None):
        self.folder = folder or Path(
            os.environ.get("BOOKLINT_PLAN_DIR", Path.home() / ".booklint" / "chatgpt")
        )
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.folder / "session.json"
        self.lock = FileLock(str(self.folder / "session.lock"), timeout=45)

    def read(self):
        return json.loads(self.path.read_text("utf8")) if self.path.exists() else {}

    def save(self, data):
        with tempfile.NamedTemporaryFile(
            dir=self.folder, delete=False, mode="w", encoding="utf8"
        ) as f:
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, self.path)

    def update(self, data, tokens):
        scopes = tokens.get("scope", data.get("scope", ""))
        if ACCESS not in scopes.split():
            raise PlanError("未授权使用 ChatGPT 订阅")
        data.update(
            access=tokens["access_token"],
            refresh=tokens["refresh_token"],
            expires=time.time() + tokens["expires_in"],
            scope=scopes,
        )
        self.save(data)

    def login(self):
        with self.lock:
            data = self.read()
            if "host" not in data:
                data["host"] = uuid.uuid4().urn
                self.save(data)
            client, sub, tokens = authorize(data["host"], data.get("client", DYNAMIC))
            if data.get("sub", sub) != sub:
                raise PlanError("账号不匹配，请先退出登录")
            self.update(dict(host=data["host"], client=client, sub=sub), tokens)
        print("已授权。调用将使用 ChatGPT 订阅额度，可在 ChatGPT 设置中管理用量。")

    def token(self):
        with self.lock:
            data = self.read()
            if not data.get("refresh"):
                raise PlanError("请先登录 ChatGPT")
            if data["expires"] <= time.time() + 60:
                tokens = exchange(
                    grant_type="refresh_token",
                    client_id=data["client"],
                    refresh_token=data["refresh"],
                )
                self.update(data, tokens)
            return data["access"]

    def logout(self):
        with self.lock:
            data = self.read()
            if "refresh" not in data:
                return
            try:
                url = (
                    httpx.get(ISSUER + "/.well-known/openid-configuration")
                    .raise_for_status()
                    .json()["revocation_endpoint"]
                )
                if not url.startswith(ISSUER + "/"):
                    raise PlanError("无效的撤销端点")
                httpx.post(
                    url,
                    data=dict(
                        token=data["refresh"],
                        token_type_hint="refresh_token",
                        client_id=data["client"],
                    ),
                    timeout=20,
                ).raise_for_status()
            finally:
                self.save({"host": data["host"]})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["login", "logout", "models", "status"])
    action = parser.parse_args().action
    session = Session()
    try:
        if action == "login":
            session.login()
        elif action == "logout":
            session.logout()
            print("已退出")
        elif action == "models":
            print(*catalog(session.token()), sep="\n")
        else:
            print("已保存授权" if "refresh" in session.read() else "未登录")
    except PlanError as exc:
        sys.exit(str(exc))
    except (KeyError, ValueError, jwt.PyJWTError, httpx.HTTPError, OSError) as exc:
        if action == "logout":
            print("未确认远端撤销，请检查 ChatGPT 设置。")
        sys.exit(type(exc).__name__)


if __name__ == "__main__":
    main()
