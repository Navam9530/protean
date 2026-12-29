"""Reaching a family's MCP servers: they answer, or the person is told exactly why not.

The servers are real: a stdlib one of the old era and one built with the SDK that speaks the new
era (tests/runtime/servers/), and small failing ones. The remote cases talk to a server on a local
port, as a family's own server does, rather than to a mock: what they check is what really arrives.
"""

import asyncio
import datetime
import os
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx2
import pytest
from helpers import alive, free_port

from protean import config
from protean.family.schemas import McpEntry
from protean.runtime import processes
from protean.runtime.environment import child_env
from protean.runtime.mcp import client as mcp

SERVERS = Path(__file__).parent / "servers"
LEGACY, MODERN = str(SERVERS / "legacy.py"), str(SERVERS / "modern.py")


def entry(**fields) -> McpEntry:
    base = {
        "id": "srv",
        "managedBy": "harness",
        "transport": "stdio",
        "command": sys.executable,
        "args": [LEGACY],
    }
    return McpEntry.model_validate({**base, **fields})


def over_http(script: str, port: int, path: str = "/mcp", **fields) -> McpEntry:
    """A server Protean starts, on a fixed port, as it is started."""
    http = {
        "transport": "http",
        "args": [script, "--port", str(port)],
        "port": port,
        "path": path,
    }
    return mcp.started(entry(**{**http, **fields}), {})


def external(url: str, **fields) -> McpEntry:
    return McpEntry.model_validate(
        {"id": "ext", "managedBy": "external", "url": url, **fields}
    )


def probe(
    server: McpEntry,
    folder: Path,
    env: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> mcp.Probed:
    return asyncio.run(mcp.probe(server, folder, env or child_env(), headers or {}))


def failure(server: McpEntry, folder: Path, **kwargs) -> mcp.Failure:
    with pytest.raises(mcp.Failure) as caught:
        probe(server, folder, **kwargs)
    return caught.value


@pytest.fixture(autouse=True)
def nothing_is_left_running():
    yield
    assert not processes._live


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """A server that does not answer is given up on after 1 second, not 30."""
    monkeypatch.setattr(config, "MCP_START_TIMEOUT", 1)


@contextmanager
def serving(script: str, port: int, **env: str) -> Iterator[None]:
    """A server run by the test itself: the 'someone else's server' of an external entry."""
    proc = subprocess.Popen(
        [sys.executable, script, "--port", str(port)],
        env={**os.environ, **env},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with socket.socket() as s:
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.05)
        yield
    finally:
        proc.terminate()
        proc.wait(timeout=5)


# ---- a server that answers, in either era, over either transport ---------------------------------------


def test_a_stdio_server_of_the_old_era(tmp_path: Path) -> None:
    probed = probe(entry(), tmp_path)
    assert (probed.era, probed.server, probed.tools) == (
        "legacy 2025-06-18",
        "legacy 1.0",
        ["alpha", "beta"],
    )
    assert [(t.name, t.description) for t in probed.described] == [
        ("alpha", "Does alpha."),
        ("beta", "Does beta."),
    ]


def test_a_stdio_server_of_the_new_era(tmp_path: Path) -> None:
    probed = probe(entry(args=[MODERN]), tmp_path)
    assert probed.era == "modern 2026-07-28" and probed.server == "modern 2.0"
    assert probed.tools == ["add", "echo"]


def test_a_stdio_server_gets_the_values_the_family_declares(tmp_path: Path) -> None:
    env = child_env({"TOOLS": "one,two,three"})
    assert probe(entry(), tmp_path, env=env).tools == ["one", "two", "three"]


def test_a_stdio_server_runs_in_its_own_folder_and_is_gone_afterwards(
    tmp_path: Path,
) -> None:
    pidfile = tmp_path / "pid"
    probe(entry(), tmp_path, env=child_env({"PIDFILE": str(pidfile)}))
    time.sleep(0.2)
    assert not alive(int(pidfile.read_text()))


@pytest.mark.parametrize("script", [LEGACY, MODERN], ids=["old era", "new era"])
def test_an_http_server_the_harness_starts(tmp_path: Path, script: str) -> None:
    port = free_port()
    probed = probe(over_http(script, port), tmp_path)
    assert probed.tools and probed.note is None
    with socket.socket() as s:  # it was stopped again
        assert s.connect_ex(("127.0.0.1", port)) != 0


def test_an_external_server(tmp_path: Path) -> None:
    port = free_port()
    with serving(LEGACY, port):
        probed = probe(external(f"http://127.0.0.1:{port}/mcp"), tmp_path)
    assert probed.era == "legacy 2025-06-18" and probed.tools == ["alpha", "beta"]


def test_a_server_that_is_slow_to_start_still_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "MCP_START_TIMEOUT", 8)
    probed = probe(entry(), tmp_path, env=child_env({"START_DELAY": "1.5"}))
    assert probed.tools == ["alpha", "beta"]


def test_a_long_list_of_tools_is_read_page_by_page(tmp_path: Path) -> None:
    env = child_env({"TOOLS": "a,b,c,d,e", "PAGE": "2"})
    assert probe(entry(), tmp_path, env=env).tools == ["a", "b", "c", "d", "e"]


def test_a_server_with_no_tools_capability_lists_none(tmp_path: Path) -> None:
    code = (
        "import json,sys\n"
        "for line in sys.stdin:\n"
        "    m = json.loads(line)\n"
        "    if m.get('id') is None: continue\n"
        "    if m['method'] == 'initialize':\n"
        "        r = {'result': {'protocolVersion': '2025-06-18', 'capabilities': {},"
        " 'serverInfo': {'name': 'bare', 'version': '1'}}}\n"
        "    else:\n"
        "        r = {'error': {'code': -32601, 'message': 'no'}}\n"
        "    print(json.dumps({'jsonrpc': '2.0', 'id': m['id'], **r}), flush=True)\n"
    )
    probed = probe(entry(args=["-c", code]), tmp_path)
    assert probed.tools is None and probed.server == "bare 1"


# ---- a stdio server that does not --------------------------------------------------------------


def test_a_command_that_is_not_installed(tmp_path: Path) -> None:
    failed = failure(entry(command="no-such-program-xyz"), tmp_path)
    assert (failed.field, failed.message) == (
        "command",
        "`no-such-program-xyz` was not found on PATH.",
    )


def test_a_command_that_is_not_executable(tmp_path: Path) -> None:
    (tmp_path / "run.sh").write_text("#!/bin/sh\n")
    failed = failure(entry(command="./run.sh", args=[]), tmp_path)
    assert failed.field == "command" and "is not executable" in failed.message


def test_a_file_that_is_not_a_program(tmp_path: Path) -> None:
    (tmp_path / "program").write_bytes(b"\x00\x01garbage")
    (tmp_path / "program").chmod(0o755)
    failed = failure(entry(command="./program", args=[]), tmp_path)
    assert failed.field == "command" and "could not be started" in failed.message


def test_a_server_that_crashes_shows_its_last_output(tmp_path: Path) -> None:
    code = (
        "import sys\n"
        "print('Traceback (most recent call last):', file=sys.stderr)\n"
        "print(\"ModuleNotFoundError: No module named 'yaml'\", file=sys.stderr)\n"
        "sys.exit(3)\n"
    )
    failed = failure(entry(args=["-c", code]), tmp_path)
    assert failed.field == "command"
    assert failed.message == (
        "The server stopped before it answered.\nLast output:\n"
        "Traceback (most recent call last):\n"
        "ModuleNotFoundError: No module named 'yaml'"
    )


def test_a_server_that_never_answers(tmp_path: Path, quick: None) -> None:
    failed = failure(entry(args=["-c", "import time; time.sleep(60)"]), tmp_path)
    assert failed.field == "command"
    assert failed.message.startswith("No answer within 1 s.")
    assert "run the command once in a terminal" in failed.message


def test_a_server_that_never_answers_is_stopped_too(
    tmp_path: Path, quick: None
) -> None:
    pidfile = tmp_path / "pid"
    code = f"import os, time; open({str(pidfile)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    failure(entry(args=["-c", code]), tmp_path)
    deadline = time.monotonic() + 3
    while alive(int(pidfile.read_text())) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not alive(int(pidfile.read_text()))


def test_a_banner_on_stdout_is_shown_as_the_reason(tmp_path: Path, quick: None) -> None:
    code = "import time; print('Welcome to my server v1.0', flush=True); time.sleep(60)"
    failed = failure(entry(args=["-c", code]), tmp_path)
    assert (
        "It printed something that is not MCP on stdout: Welcome to my server v1.0"
        in failed.message
    )


def test_a_header_with_a_line_break_is_refused_before_anything_is_sent(
    tmp_path: Path,
) -> None:
    failed = failure(
        external("http://127.0.0.1:1/mcp"),
        tmp_path,
        headers={"Authorization": "Bearer abc\n"},
    )
    assert failed.field == "clientHeaders" and "Authorization" in failed.message


# ---- a server the harness starts that is reached by an address ------------------------------------------


def test_a_port_that_is_taken_before_the_server_starts(tmp_path: Path) -> None:
    port = free_port()
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", port))
        taken.listen()
        failed = failure(over_http(LEGACY, port), tmp_path)
    assert failed.field == "port"
    assert failed.message.startswith(
        f"Something is already listening on localhost:{port}"
    )


def test_a_server_with_no_port_is_given_a_free_one(tmp_path: Path) -> None:
    launched = mcp.started(entry(transport="http", args=[LEGACY]), {})
    script, flag, port = launched.args or []
    assert (script, flag) == (LEGACY, "--port") and port.isdigit()
    assert launched.url == f"http://localhost:{port}/mcp"
    assert probe(launched, tmp_path).tools


def test_a_port_variable_renames_the_flag(tmp_path: Path) -> None:
    code = (  # a server that takes its port as --my_port
        "import runpy, sys\n"
        f"sys.argv = [{LEGACY!r}, '--port', sys.argv[sys.argv.index('--my_port') + 1]]\n"
        f"runpy.run_path({LEGACY!r}, run_name='__main__')\n"
    )
    server = entry(transport="http", args=["-c", code], serverEnv=["port"])
    launched = mcp.started(server, {"port": "my_port"})
    assert (launched.args or [])[-2] == "--my_port"
    assert probe(launched, tmp_path, env=child_env({"port": "my_port"})).tools


def test_a_fixed_port_adds_nothing_to_the_arguments() -> None:
    server = entry(transport="http", args=["server.js"], port=8000, path="/api/mcp")
    launched = mcp.started(server, {"port": "my_port"})
    assert launched.args == ["server.js"]
    assert launched.url == "http://localhost:8000/api/mcp"


def test_a_stdio_or_external_server_is_started_as_it_is() -> None:
    external_one = McpEntry.model_validate(
        {"id": "x", "managedBy": "external", "url": "https://x/mcp"}
    )
    for server in (entry(), external_one):
        assert mcp.started(server, {}) is server


def test_a_server_that_exits_before_it_listens(tmp_path: Path) -> None:
    code = "import sys; print('bad config', file=sys.stderr); sys.exit(3)"
    port = free_port()
    failed = failure(over_http("-c", port, args=["-c", code]), tmp_path)
    assert failed.field == "command"
    assert failed.message == (
        "The server exited with code 3 before it started listening.\nLast output:\nbad config"
    )


def test_a_server_that_runs_but_never_listens(tmp_path: Path, quick: None) -> None:
    port = free_port()
    failed = failure(
        over_http("-c", port, args=["-c", "import time; time.sleep(60)"]), tmp_path
    )
    assert failed.field == "port"
    assert (
        f"Nothing answered at http://localhost:{port}/mcp within 1 s, though the server is running."
        in failed.message
    )


def test_a_url_with_the_wrong_path_is_a_404(tmp_path: Path) -> None:
    failed = failure(over_http(LEGACY, free_port(), path="/wrong"), tmp_path)
    assert failed.field == "path" and failed.message.startswith(
        "Answered 404: nothing is at "
    )


def test_a_launcher_that_leaves_the_server_running_is_noted(tmp_path: Path) -> None:
    port, pidfile = free_port(), tmp_path / "pid"
    launcher = (
        "import os, subprocess, sys\n"
        f"env = {{**os.environ, 'PIDFILE': {str(pidfile)!r}}}\n"
        f"subprocess.Popen([sys.executable, {LEGACY!r}, '--port', '{port}'], env=env,\n"
        "    start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,\n"
        "    stderr=subprocess.DEVNULL)\n"
    )
    try:
        probed = probe(over_http("-c", port, args=["-c", launcher]), tmp_path)
        assert probed.note and "left running" in probed.note
    finally:
        if pidfile.exists():
            os.kill(int(pidfile.read_text()), signal.SIGKILL)


def test_a_server_stopped_with_its_whole_group_even_when_it_started_others(
    tmp_path: Path,
) -> None:
    port, pidfile = free_port(), tmp_path / "pid"
    code = (  # a wrapper that starts the real server and waits for it, as `sh -c` or npx do
        "import os, subprocess, sys\n"
        f"env = {{**os.environ, 'PIDFILE': {str(pidfile)!r}}}\n"
        f"sys.exit(subprocess.call([sys.executable, {LEGACY!r}, '--port', '{port}'], env=env))\n"
    )
    probe(over_http("-c", port, args=["-c", code]), tmp_path)
    deadline = time.monotonic() + 3
    while alive(int(pidfile.read_text())) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not alive(int(pidfile.read_text()))


# ---- an external server that does not answer -------------------------------------------------------------

ANSWERS: dict[str, tuple[int, dict[str, str], bytes]] = {
    "/401-oauth": (
        401,
        {"WWW-Authenticate": 'Bearer resource_metadata="https://x/.well-known"'},
        b"",
    ),
    "/401": (401, {}, b'{"error": "Bad credentials"}'),
    "/401-known": (401, {}, b""),
    "/.well-known/oauth-protected-resource/401-known": (
        200,
        {"Content-Type": "application/json"},
        b'{"resource": "https://x/401-known", "authorization_servers": ["https://auth.example"]}',
    ),
    # what the Notion MCP server answers; -32001 is also the code the SDK uses for "timed out"
    "/401-rpc": (
        401,
        {"Content-Type": "application/json"},
        b'{"jsonrpc":"2.0","error":{"code":-32001,"message":"Unauthorized: Missing bearer token"},"id":null}',
    ),
    "/403-rpc": (
        403,
        {"Content-Type": "application/json"},
        b'{"jsonrpc":"2.0","error":{"code":-32002,"message":"Forbidden: Invalid bearer token"},"id":null}',
    ),
    "/403": (403, {}, b""),
    "/404": (404, {}, b"not here"),
    "/405": (405, {}, b""),
    "/400-auth": (400, {}, b"bad request: Authorization header is badly formatted"),
    "/407": (407, {}, b""),
    "/429": (429, {}, b""),
    "/500": (500, {}, b"<html>oops</html>"),
    "/302": (302, {"Location": "https://elsewhere.example/mcp"}, b""),
    "/html": (200, {"Content-Type": "text/html"}, b"<html><body>Hello</body></html>"),
    "/json": (200, {"Content-Type": "application/json"}, b'{"hello": "world"}'),
}


class Answers(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("content-length") or 0))
        if self.path == "/silent":
            time.sleep(10)
            return
        status, headers, body = ANSWERS[self.path]
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_DELETE = do_POST


class Quiet(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False


@pytest.fixture
def answers() -> Iterator[str]:
    server = Quiet(("127.0.0.1", 0), Answers)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize(
    ("path", "headers", "field", "message"),
    [
        (
            "/401",
            {"Authorization": "Bearer x"},
            "clientHeaders",
            'Answered 401: the Authorization value was not accepted. It said: “{"error": "Bad credentials"}”',
        ),
        (
            "/401-oauth",
            {},
            "oauth",
            "Answered 401: this server needs a sign-in. Use Sign in on the server.",
        ),
        (  # no pointer in the answer, but the metadata is where the spec says it is
            "/401-known",
            {},
            "oauth",
            "Answered 401: this server needs a sign-in. Use Sign in on the server.",
        ),
        (
            "/401",
            {"X-Other": "1"},
            "clientHeaders",
            'Answered 401: the server wants credentials (an Authorization header?). It said: “{"error": "Bad credentials"}”',
        ),
        (
            "/401-rpc",
            {},
            "url",
            "Answered 401: the server wants credentials (an Authorization header?). It said: “Unauthorized: Missing bearer token”",
        ),
        (
            "/401-rpc",
            {"Authorization": "no-bearer-word"},
            "clientHeaders",
            "Answered 401: the Authorization value was not accepted. It said: “Unauthorized: Missing bearer token”",
        ),
        (
            "/403-rpc",
            {"Authorization": "Bearer x"},
            "clientHeaders",
            "Answered 403: the credentials are not allowed to use this server. It said: “Forbidden: Invalid bearer token”",
        ),
        (
            "/403",
            {"Authorization": "Bearer x"},
            "clientHeaders",
            "Answered 403: the credentials are not allowed to use this server.",
        ),
        (
            "/404",
            {},
            "url",
            "Answered 404: nothing is at {url} (is the path right?). It said: “not here”",
        ),
        (
            "/405",
            {},
            "url",
            "Answered 405: this address does not take MCP requests. An old HTTP+SSE endpoint is not supported.",
        ),
        (
            "/400-auth",
            {"Authorization": "nonsense"},
            "clientHeaders",
            "Answered 400. It said: “bad request: Authorization header is badly formatted”",
        ),
        ("/407", {}, "url", "Answered 407: a proxy wants credentials."),
        ("/429", {}, "url", "Answered 429: too many requests. Try again later."),
        ("/500", {}, "url", "Answered 500: the server has a problem. Try again later."),
        (
            "/302",
            {},
            "url",
            "Redirected to https://elsewhere.example/mcp. Only a redirect within the same address is followed: use the final address.",
        ),
        ("/html", {}, "url", "{url} answers with text/html, not MCP (a web page?)."),
        ("/json", {}, "url", "{url} answers with JSON that is not an MCP message."),
    ],
)
def test_what_a_remote_server_says_is_turned_into_a_reason(
    tmp_path: Path,
    answers: str,
    path: str,
    headers: dict[str, str],
    field: str,
    message: str,
) -> None:
    url = answers + path
    failed = failure(
        external(url, clientHeaders=list(headers)), tmp_path, headers=headers
    )
    assert (failed.field, failed.message) == (field, message.replace("{url}", url))


def test_a_remote_server_that_connects_but_never_answers(
    tmp_path: Path, answers: str, quick: None
) -> None:
    failed = failure(external(answers + "/silent"), tmp_path)
    assert failed.field == "url" and failed.message.startswith("No answer from ")


def test_nothing_listening_at_the_address(tmp_path: Path) -> None:
    port = free_port()
    failed = failure(external(f"http://127.0.0.1:{port}/mcp"), tmp_path)
    assert (failed.field, failed.message) == (
        "url",
        f"Nothing is listening at 127.0.0.1:{port}: the connection was refused.",
    )


def explain(error: BaseException) -> mcp.Failure:
    return asyncio.run(mcp._explain_http(error, "https://tools.example/mcp", {}, []))


def test_a_name_that_cannot_be_found() -> None:
    error = httpx2.ConnectError("[Errno -2] Name or service not known")
    error.__cause__ = socket.gaierror(-2, "Name or service not known")
    assert explain(error).message == (
        "The name tools.example was not found: check the address, and that you are online."
    )


def test_a_certificate_that_is_not_trusted() -> None:
    error = httpx2.ConnectError("certificate verify failed")
    error.__cause__ = ssl.SSLCertVerificationError(1, "certificate verify failed")
    error.__cause__.verify_message = "self-signed certificate"
    assert explain(error).message == (
        "The certificate of tools.example is not trusted: self-signed certificate."
    )


def test_a_server_with_a_self_signed_certificate(tmp_path: Path) -> None:
    pytest.importorskip("cryptography")
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    (tmp_path / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "key.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "cert.pem", tmp_path / "key.pem")
    server = Quiet(("127.0.0.1", 0), Answers)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"https://localhost:{server.server_address[1]}/404"
        failed = failure(external(url), tmp_path)
    finally:
        server.shutdown()
        server.server_close()
    assert failed.field == "url"
    assert failed.message.startswith("The certificate of localhost is not trusted: ")


# ---- the tool names ---------------------------------------------------------------------------------------


def issues(**fields) -> list[tuple[str, str, str]]:
    return mcp.tool_issues(
        entry(**fields), ["list_issues", "create_issue", "delete_repo"]
    )


def test_names_that_match_the_tools_are_fine() -> None:
    assert (
        issues(disabledTools=["delete_repo"], toolAliases={"list_issues": "issues"})
        == []
    )


def test_a_disabled_tool_the_server_does_not_have_is_a_warning() -> None:
    assert issues(disabledTools=["delete_repository"]) == [
        (
            "warning",
            "disabledTools",
            "The server has no tool called “delete_repository”, so disabling it does nothing.",
        )
    ]


def test_an_alias_for_a_tool_the_server_does_not_have_is_a_warning() -> None:
    assert issues(toolAliases={"nope": "x"}) == [
        (
            "warning",
            "toolAliases",
            "The server has no tool called “nope”, so this alias does nothing.",
        )
    ]


def test_two_tools_that_would_end_up_with_one_name_are_an_error() -> None:
    assert issues(toolAliases={"list_issues": "create_issue"}) == [
        (
            "error",
            "toolAliases",
            "“list_issues” and “create_issue” would both be called “create_issue”.",
        )
    ]


def test_two_aliases_with_one_name_are_an_error() -> None:
    found = issues(toolAliases={"list_issues": "x", "create_issue": "x"})
    assert [(s, f) for s, f, _ in found] == [("error", "toolAliases")]


def test_an_alias_that_takes_the_name_of_a_disabled_tool_is_fine() -> None:
    assert (
        issues(
            disabledTools=["create_issue"], toolAliases={"list_issues": "create_issue"}
        )
        == []
    )
