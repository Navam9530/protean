"""The sample families in samples/ stay valid and keep the shape the phase 2 work relies on."""

import importlib.util
import json
import shutil
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

import pytest

from protean.family.hook_events import EVENT_NAMES

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = sorted(p.parent for p in (ROOT / "samples").glob("*/family.json"))

_spec = importlib.util.spec_from_file_location(
    "upload_sample_families", ROOT / "scripts" / "upload_sample_families.py"
)
assert _spec and _spec.loader
upload = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(upload)


def agents(family: dict) -> list[dict]:
    found, stack = [], [family["agents"]]
    while stack:
        agent = stack.pop()
        found.append(agent)
        stack += agent["sub-agents"]
    return found


def servers(folder: Path) -> list[tuple[dict, dict]]:
    """(agent, harness-managed MCP server) for every one the sample has."""
    family = json.loads((folder / "family.json").read_text())
    return [
        (a, m) for a in agents(family) for m in a["mcps"] if m["managedBy"] == "harness"
    ]


def test_there_are_samples() -> None:
    assert SAMPLES


@pytest.mark.parametrize("folder", SAMPLES, ids=lambda p: p.name)
def test_a_sample_is_ready_to_upload(folder: Path) -> None:
    assert upload.problems(folder) == []


def test_together_the_samples_hook_every_event() -> None:
    events = {
        hook["event"]
        for folder in SAMPLES
        for hook in json.loads((folder / "family.json").read_text())["hooks"]
    }
    assert events == set(EVENT_NAMES)


def test_the_http_servers_use_the_port_their_url_names_and_no_two_share_one() -> None:
    ports = []
    for folder in SAMPLES:
        for _, mcp in servers(folder):
            if mcp["transport"] == "http":
                port = int(mcp["args"][mcp["args"].index("--port") + 1])
                assert mcp["url"] == f"http://127.0.0.1:{port}/mcp"
                ports.append(port)
    assert ports and len(ports) == len(set(ports))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def rpc(url: str, message: dict) -> dict:
    req = urllib.request.Request(
        url,
        json.dumps(message).encode(),
        {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read())


INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18"},
}
LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}


def cases() -> list:
    return [
        pytest.param(folder, agent["id"], mcp, id=f"{folder.name}-{mcp['id']}")
        for folder in SAMPLES
        for agent, mcp in servers(folder)
    ]


@pytest.mark.parametrize(("folder", "agent_id", "mcp"), cases())
def test_every_harness_server_starts_as_declared_and_lists_its_tools(
    folder: Path, agent_id: str, mcp: dict, tmp_path: Path
) -> None:
    if shutil.which(mcp["command"]) is None:
        pytest.skip(f"{mcp['command']} is not installed")
    where = tmp_path / "server"  # a copy: servers may write next to themselves
    shutil.copytree(folder / "mcps" / agent_id / mcp["id"], where)
    command = [mcp["command"], *mcp["args"]]
    if mcp["transport"] == "stdio":
        lines = "\n".join(json.dumps(m) for m in (INIT, LIST)) + "\n"
        done = subprocess.run(  # a server that crashes fails the test; it ends cleanly at EOF
            command,
            check=True,
            cwd=where,
            input=lines,
            capture_output=True,
            text=True,
            timeout=20,
        )
        first, second = (json.loads(line) for line in done.stdout.splitlines())
    else:
        port = free_port()
        command[command.index("--port") + 1] = str(port)
        proc = subprocess.Popen(command, cwd=where, stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                with socket.socket() as s:
                    if s.connect_ex(("127.0.0.1", port)) == 0:
                        break
                time.sleep(0.1)
            first = rpc(f"http://127.0.0.1:{port}/mcp", INIT)
            second = rpc(f"http://127.0.0.1:{port}/mcp", LIST)
        finally:
            proc.terminate()
            proc.wait(timeout=5)
    assert first["result"]["serverInfo"]["name"] == mcp["id"]
    assert first["result"]["protocolVersion"] == "2025-06-18"
    tools = second["result"]["tools"]
    assert tools and all(
        t["name"] and t["inputSchema"]["type"] == "object" for t in tools
    )


# ---- the checks themselves catch what they are for --------------------------------------------


@pytest.fixture
def copy(tmp_path: Path) -> Path:
    shutil.copytree(SAMPLES[0], tmp_path / "sample")
    return tmp_path / "sample"


def test_a_parent_with_one_sub_agent_is_flagged(copy: Path) -> None:
    family = json.loads((copy / "family.json").read_text())
    family["agents"]["sub-agents"] = family["agents"]["sub-agents"][:1]
    (copy / "family.json").write_text(json.dumps(family))
    assert any("has 1 sub-agent" in p for p in upload.problems(copy))


def test_a_file_a_run_would_leave_behind_is_flagged(copy: Path) -> None:
    (copy / "hooks" / "audit" / "audit.jsonl").write_text("{}\n")
    assert "left-over file: hooks/audit/audit.jsonl" in upload.problems(copy)


def test_a_missing_hook_folder_is_flagged(copy: Path) -> None:
    shutil.rmtree(copy / "hooks" / "notify")
    assert any("missing: hooks/notify/" in p for p in upload.problems(copy))


def test_a_shallow_family_is_flagged(copy: Path) -> None:
    family = json.loads((copy / "family.json").read_text())
    for child in family["agents"]["sub-agents"]:
        child["sub-agents"] = []
    (copy / "family.json").write_text(json.dumps(family))
    assert any("only 2 layers" in p for p in upload.problems(copy))
