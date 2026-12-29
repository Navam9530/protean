"""A fake MCP server that wants a sign-in, and its authorization server, for tests. Standard library
only, in threads of the test process, on two ports (so the token endpoint is not at the server's own
address, as with real servers).

The MCP server answers at /mcp. Without a valid token it answers 401 with the address of its
metadata; with one that lacks `needs` it answers 403 `insufficient_scope`. The authorization server
registers clients (/register), accepts a client id that is the address of a metadata document
(`cimd`), checks PKCE and the redirect address, rotates refresh tokens and notices when an old one is
used again, and revokes.

`browser(url)` is the person: it opens the sign-in address and follows what the server answers,
which ends at the address Protean listens on.
"""

import base64
import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Self
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx2


def _json(
    self, status: int, body: dict | None = None, headers: dict | None = None
) -> None:
    data = json.dumps(body).encode() if body is not None else b""
    self.send_response(status)
    for name, value in (headers or {}).items():
        self.send_header(name, value)
    if body is not None:
        self.send_header("content-type", "application/json")
    self.send_header("content-length", str(len(data)))
    self.end_headers()
    self.wfile.write(data)


class Quiet(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False


class Fake:
    def __init__(
        self,
        *,
        dcr: bool = True,
        cimd: bool = False,
        pkce: bool = True,
        scopes: list[str] | None = None,
        resource_scopes: bool = False,
        challenge_scope: str | None = None,
        needs: str | None = None,
        ttl: int = 3600,
        rotate: bool = True,
        iss: str | None = "good",
        revoke: bool = True,
        secret: str | None = None,
        open_access: bool = False,
        mcp_port: int = 0,
        auth_port: int = 0,
        metadata_path: str | None = None,
        host: str = "127.0.0.1",  # the name the MCP server calls itself
    ) -> None:
        self.dcr, self.cimd, self.pkce = dcr, cimd, pkce
        self.scopes = scopes if scopes is not None else ["read", "write", "admin"]
        self.resource_scopes = (
            resource_scopes  # the metadata of the MCP server lists its scopes
        )
        self.challenge_scope = challenge_scope  # the scope its 401 asks for
        self.needs = needs  # a scope the token must have (else 403)
        self.ttl, self.rotate, self.iss, self.revoke = ttl, rotate, iss, revoke
        self.secret = secret  # a client secret the token endpoint wants
        self.open_access = open_access  # the MCP server asks for no sign-in at all
        self.metadata_path = (
            metadata_path  # the metadata is only here, not at the usual address
        )
        self.seen: list[
            tuple[str, str, str, str | None]
        ] = []  # (server, method, path, the X-Proxy header) of what either server was asked
        self.denied = False  # the person says no
        self.clients: dict[str, list[str]] = {}  # client id -> redirect addresses
        self.codes: dict[str, dict] = {}
        self.tokens: dict[str, dict] = {}  # access token -> {expires, scope, client}
        self.refresh: dict[str, dict] = {}  # refresh token -> {scope, client, used}
        self.reused = False  # an old refresh token was presented again
        self.revoked: list[str] = []
        self.log: list[tuple[str, str]] = []  # (method, path) of everything asked
        self.authorize_asked: list[dict[str, str]] = []
        self.token_asked: list[dict[str, str]] = []
        self.refreshes = 0
        self.mcp_calls = 0
        self._n = 0
        self._lock = threading.Lock()
        self.auth_server = Quiet(("127.0.0.1", auth_port), self._auth_class())
        self.mcp_server = Quiet(("127.0.0.1", mcp_port), self._mcp_class())
        for server in (self.auth_server, self.mcp_server):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        self.issuer = f"http://127.0.0.1:{self.auth_server.server_address[1]}"
        self.origin = f"http://{host}:{self.mcp_server.server_address[1]}"
        self.url = f"{self.origin}/mcp"
        self.document = (
            f"{self.issuer}/client.json"  # a client metadata document, when `cimd`
        )

    def close(self) -> None:
        for server in (self.auth_server, self.mcp_server):
            server.shutdown()
            server.server_close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_) -> None:
        self.close()

    def count(self, prefix: str) -> str:
        with self._lock:
            self._n += 1
            return f"{prefix}-{self._n}"

    # ---- the person ----------------------------------------------------------------------------------

    def browser(self, url: str) -> httpx2.Response:
        """Open the sign-in address and follow it to where it ends (Protean's listener)."""
        return httpx2.get(url, follow_redirects=True, timeout=10)

    def last_asked(self) -> dict[str, str]:
        return self.authorize_asked[-1]

    # ---- the authorization server --------------------------------------------------------------------

    def metadata(self) -> dict:
        found = {
            "issuer": self.issuer,
            "authorization_endpoint": f"{self.issuer}/authorize",
            "token_endpoint": f"{self.issuer}/oauth/token",
            "scopes_supported": self.scopes,
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_methods_supported": ["none", "client_secret_post"],
            "authorization_response_iss_parameter_supported": self.iss is not None,
        }
        if self.pkce:
            found["code_challenge_methods_supported"] = ["S256"]
        if self.dcr:
            found["registration_endpoint"] = f"{self.issuer}/register"
        if self.cimd:
            found["client_id_metadata_document_supported"] = True
        if self.revoke:
            found["revocation_endpoint"] = f"{self.issuer}/revoke"
        return found

    def _auth_class(self):
        fake = self

        class Auth(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def _body(self) -> dict[str, str]:
                raw = self.rfile.read(int(self.headers.get("content-length") or 0))
                return {k: v[0] for k, v in parse_qs(raw.decode()).items()}

            def do_GET(self) -> None:
                parts = urlsplit(self.path)
                fake.log.append(("GET", parts.path))
                fake.seen.append(
                    ("auth", "GET", parts.path, self.headers.get("x-proxy"))
                )
                if parts.path == (
                    fake.metadata_path or "/.well-known/oauth-authorization-server"
                ):
                    return _json(self, 200, fake.metadata())
                if parts.path == "/client.json":
                    doc = {
                        "client_id": fake.document,
                        "client_name": "Protean",
                        "redirect_uris": [
                            "http://localhost/callback",
                            "http://127.0.0.1/callback",
                        ],
                        "token_endpoint_auth_method": "none",
                    }
                    return _json(self, 200, doc)
                if parts.path == "/authorize":
                    return fake.authorize(
                        self, {k: v[0] for k, v in parse_qs(parts.query).items()}
                    )
                _json(self, 404, {"error": "not found"})

            def do_POST(self) -> None:
                fake.log.append(("POST", self.path))
                fake.seen.append(
                    ("auth", "POST", self.path, self.headers.get("x-proxy"))
                )
                if self.path == "/register":
                    meta = json.loads(
                        self.rfile.read(int(self.headers.get("content-length") or 0))
                    )
                    client = fake.count("client")
                    fake.clients[client] = meta.get("redirect_uris", [])
                    return _json(self, 201, {**meta, "client_id": client})
                if self.path == "/oauth/token":
                    return fake.token(self, self._body())
                if self.path == "/revoke":
                    body = self._body()
                    fake.revoked.append(body.get("token", ""))
                    return _json(self, 200, {})
                _json(self, 404, {"error": "not found"})

        return Auth

    def _redirect_allowed(self, client: str, redirect: str) -> bool:
        if (
            client == self.document
        ):  # a metadata document: any port on a loopback address
            parts = urlsplit(redirect)
            return (
                parts.hostname in ("localhost", "127.0.0.1")
                and parts.path == "/callback"
            )
        return redirect in self.clients.get(client, [])

    def authorize(self, h, q: dict[str, str]) -> None:
        self.authorize_asked.append(q)
        client, redirect = q.get("client_id", ""), q.get("redirect_uri", "")
        if client != self.document and client not in self.clients:
            return _json(h, 400, {"error": "invalid_client"})
        if client == self.document and not self.cimd:
            return _json(h, 400, {"error": "invalid_client"})
        if not self._redirect_allowed(client, redirect):
            return _json(h, 400, {"error": "invalid_redirect_uri", "got": redirect})
        if q.get("code_challenge_method") != "S256" or not q.get("code_challenge"):
            return _json(h, 400, {"error": "invalid_request"})
        answer: dict[str, str] = {"state": q.get("state", "")}
        if self.denied:
            answer["error"] = "access_denied"
        else:
            code = self.count("code")
            self.codes[code] = {
                "challenge": q["code_challenge"],
                "redirect": redirect,
                "client": client,
                "scope": q.get("scope", ""),
                "resource": q.get("resource"),
            }
            answer["code"] = code
        if self.iss == "good":
            answer["iss"] = self.issuer
        elif self.iss == "bad":
            answer["iss"] = "https://elsewhere.example"
        h.send_response(302)
        h.send_header("location", f"{redirect}?{urlencode(answer)}")
        h.send_header("content-length", "0")
        h.end_headers()

    def token(self, h, body: dict[str, str]) -> None:
        self.token_asked.append(body)
        if self.secret and body.get("client_secret") != self.secret:
            return _json(h, 401, {"error": "invalid_client"})
        grant = body.get("grant_type")
        if grant == "authorization_code":
            info = self.codes.pop(body.get("code", ""), None)
            verifier = body.get("code_verifier", "")
            made = (
                base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
                .rstrip(b"=")
                .decode()
            )
            if (
                info is None
                or info["challenge"] != made
                or info["redirect"] != body.get("redirect_uri")
            ):
                return _json(h, 400, {"error": "invalid_grant"})
            return _json(h, 200, self._issue(info["scope"], info["client"]))
        if grant == "refresh_token":
            self.refreshes += 1
            old = self.refresh.get(body.get("refresh_token", ""))
            if old is None or old["used"]:
                self.reused = old is not None
                return _json(h, 400, {"error": "invalid_grant"})
            if self.rotate:
                old["used"] = True
            return _json(
                h,
                200,
                self._issue(
                    old["scope"], old["client"], previous=body["refresh_token"]
                ),
            )
        _json(h, 400, {"error": "unsupported_grant_type"})

    def _issue(self, scope: str, client: str, previous: str | None = None) -> dict:
        access = self.count("at")
        self.tokens[access] = {
            "expires": time.time() + self.ttl,
            "scope": scope,
            "client": client,
        }
        out: dict = {
            "access_token": access,
            "token_type": "Bearer",
            "expires_in": self.ttl,
        }
        if scope:
            out["scope"] = scope
        if self.rotate or previous is None:
            refresh = self.count("rt")
            self.refresh[refresh] = {"scope": scope, "client": client, "used": False}
            out["refresh_token"] = refresh
        return out

    # ---- the MCP server --------------------------------------------------------------------------------

    def _mcp_class(self):
        fake = self

        class Mcp(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_GET(self) -> None:
                fake.seen.append(("mcp", "GET", self.path, self.headers.get("x-proxy")))
                if self.path.startswith("/.well-known/oauth-protected-resource"):
                    found = {
                        "resource": fake.url,
                        "authorization_servers": [fake.issuer],
                    }
                    if fake.resource_scopes:
                        found["scopes_supported"] = ["read"]
                    return _json(self, 200, found)
                _json(self, 405)

            do_DELETE = do_GET

            def do_POST(self) -> None:
                fake.mcp_calls += 1
                raw = self.rfile.read(int(self.headers.get("content-length") or 0))
                if self.path != "/mcp":
                    return _json(self, 404)
                where = f'resource_metadata="{fake.origin}/.well-known/oauth-protected-resource/mcp"'
                header = self.headers.get("authorization", "")
                token = (
                    fake.tokens.get(header.removeprefix("Bearer "))
                    if header.startswith("Bearer ")
                    else None
                )
                if not fake.open_access and (
                    token is None or token["expires"] < time.time()
                ):
                    scope = (
                        f', scope="{fake.challenge_scope}"'
                        if fake.challenge_scope
                        else ""
                    )
                    challenge = {"www-authenticate": f"Bearer {where}{scope}"}
                    return _json(self, 401, {"error": "unauthorized"}, challenge)
                if (
                    fake.needs
                    and not fake.open_access
                    and fake.needs not in token["scope"].split()
                ):
                    challenge = {
                        "www-authenticate": f'Bearer error="insufficient_scope", scope="{fake.needs}", {where}'
                    }
                    return _json(self, 403, {"error": "insufficient_scope"}, challenge)
                message = json.loads(raw)
                method, id_ = message.get("method"), message.get("id")
                if id_ is None:
                    return _json(self, 202)
                if method == "initialize":
                    result = {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "fake", "version": "1.0"},
                    }
                elif method == "tools/list":
                    result = {
                        "tools": [{"name": "alpha", "inputSchema": {"type": "object"}}]
                    }
                else:
                    error = {"code": -32601, "message": f"Method not found: {method}"}
                    return _json(
                        self, 200, {"jsonrpc": "2.0", "id": id_, "error": error}
                    )
                _json(self, 200, {"jsonrpc": "2.0", "id": id_, "result": result})

        return Mcp
