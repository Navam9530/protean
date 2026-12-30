"""Runtime configuration, read once at import.

Use as `from protean import config` and read `config.X` at call time, so tests can monkeypatch.
"""

import os
from importlib.metadata import metadata
from pathlib import Path

# Single source of truth: [project] in pyproject.toml (re-run `uv sync` after changing it).
_PROJECT = metadata("protean")
VERSION = _PROJECT["Version"]
DESCRIPTION = _PROJECT["Summary"]

HOME = Path(os.environ.get("PROTEAN_HOME", "~/.protean")).expanduser()
IMPORTS_DIR = HOME / "imports"  # downloaded repos (short-lived)
DRAFTS_DIR = HOME / "drafts"  # families being built; never deleted automatically
FAMILIES_DIR = HOME / "families"
KEYS_DIR = HOME / "keys"
CONFIGURATION_DIR = HOME / "configuration"  # this device's runtime settings, by family
CHATS_DIR = HOME / "chats"  # index.db, and a folder per family with one per chat
# One Protean per user, whatever its workspace or port, so not under HOME.
LOCK_FILE = Path("~/.protean/protean.lock").expanduser()
PROFILE_FILE = HOME / "profile.json"
PUBLISHED_FILE = HOME / "published.json"  # what was last published, by family name
GITHUB_TOKEN_FILE = KEYS_DIR / "github.json"
MODELS_FILE = KEYS_DIR / "models.json"  # the keys and sign-ins of the model providers
LOG_DIR = HOME / "logs"
LOG_FILE = LOG_DIR / "protean.log"
LOG_MAX_BYTES = 5_000_000  # 5 MB
LOG_BACKUPS = 5

HOST = "127.0.0.1"
PORT = int(os.environ.get("PROTEAN_PORT", "9530"))
PORT_TRIES = 10
OPEN_BROWSER = not os.environ.get("PROTEAN_NO_BROWSER")
ALLOWED_HOSTS = ("localhost", "127.0.0.1")
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


GITHUB_CLIENT_ID = "Ov23licFzZUlfSOQC8iY"
GITHUB_SCOPES = ("public_repo",)
GITHUB_MIN_POLL_INTERVAL = 1.0
GITHUB_REFRESH_MARGIN = 60  # seconds: an access token that ends sooner than this is renewed before it is used

SCHEMA_VERSION = 1  # the only family.json schema this Protean understands
SCHEMA_URL = "https://agentsmp.com/schemas/family/v1.json"

# Marketplace. The limits apply to importing and publishing, so both sides agree.
MARKETPLACE_TOPIC = "agents-marketplace"
PROTEAN_TOPIC = "protean"  # marks a repo that Protean created, so it may push to it
SEARCH_PAGE_SIZE = 20
SEARCH_CACHE_SECONDS = 60
MAX_ZIP_BYTES = 20_000_000  # ~20 MB
MAX_UNZIPPED_BYTES = 50_000_000  # ~50 MB
MAX_FILES = 500
# Left out of every skill, MCP server and hook folder at any depth, on top of its .gitignore
# files. Dependencies and caches are installed on the user's machine, never shipped.
IGNORED_NAMES = (".git", "node_modules", "__pycache__", ".venv", ".DS_Store")
MAX_README_CHARS = 200_000
DRAFT_DISK_FACTOR = 2  # a draft may hold removed items up to this many times the limits

# Readiness: starting a family's MCP servers and reading its hook commands before a save. The numbers
# are Claude Code's own defaults (MCP_TIMEOUT, and how many local and remote servers it connects at once).
MCP_START_TIMEOUT = 30  # seconds a server gets to start, answer and list its tools
LOCAL_PROBES_AT_ONCE = 3  # servers Protean starts, checked at the same time
REMOTE_PROBES_AT_ONCE = 20  # external servers, checked at the same time
STDERR_LINES = 20  # how much of a failed server's last output goes into the message
STOP_GRACE = (
    3  # seconds a server we started gets to exit after SIGTERM, before it is killed
)

# Signing in to MCP servers (OAuth). CLIENT_METADATA_URL is where Protean's client ID metadata
# document is published: https://navam9530.github.io/protean/oauth/client-metadata.json, in Phase 3
# with the docs. Until it is set, a server is signed in to by registering Protean with it (as
# Claude Code does when it has no document), or with the client id the person gives.
CLIENT_METADATA_URL: str | None = None
OAUTH_CALLBACK_PATH = (
    "/callback"  # the path of the local address the browser is sent back to
)
OAUTH_SIGNIN_TIMEOUT = 300  # seconds a person has to finish signing in, in the browser
HEADERS_HELPER_TIMEOUT = (
    10  # seconds a headersHelper command gets (Claude Code's limit)
)

# Signing in with ChatGPT (an OpenAI account's plan instead of an API key).
CHATGPT_APP_NAME = "Protean"  # what OpenAI is told the app is called: its terms ask for the app's own name
OPENAI_REFRESH_MARGIN = 300  # seconds: a ChatGPT access token that ends sooner than this is renewed before it is used
OPENAI_TIMEOUT = 15  # seconds a call to OpenAI's sign-in server gets
OPENAI_REVOKE_TIMEOUT = (
    5  # seconds signing out waits for OpenAI to end the sign-in, before it gives up
)

# Asking a model (providers/). Each try is kept in the chat; the SDKs do not retry by themselves.
MODEL_TRIES = 5
RETRY_DELAY = 1.0  # seconds before the second try, doubled for each one after
MAX_RETRY_DELAY = 30.0
MAX_RETRY_WAIT = 300  # seconds: a provider that asks for longer is not waited for
MODEL_CONNECT_TIMEOUT = 10.0
MODEL_READ_TIMEOUT = 600  # seconds a reply may stay silent
UNKNOWN_MODEL_OUTPUT = (
    32_000  # max_tokens for a Claude model the catalogue does not list
)
TOOL_OUTPUT_CHARS = 30_000  # of one tool result a model is sent: its head and its tail

# Running a family (runtime/, modules/chats).
OUTPUT_LIMIT = 5_000_000  # bytes of one command's output kept: its head and its tail
MEDIA_LIMIT = 5_000_000  # an image or PDF larger than this is not given to a model
JOB_LOG_LIMIT = 10_000_000  # bytes of a background command's output kept: its newest
JOB_LOG_SECONDS = 0.5  # its log gets what was printed this often
KEEP_TOKENS = (
    20_000  # of the last turns a compaction keeps as they are, and at most a quarter
)
# of the window
IMAGE_TOKENS = (
    1600  # what an image or PDF is counted as when a request's size is estimated
)
TRANSCRIPT_RESULT_CHARS = 2_000  # of each tool result, in a history summarized as text
UNKNOWN_WINDOW_CHARS = (
    100_000  # of a history summarized as text, a piece, with no known window
)
CHANGES_SECONDS = 5  # for the MCP servers to list their tools, when looking for changes
DRAIN_SECONDS = 0.2  # after a command's shell exits, for what is still in the pipes
SKILL_MD_READ_BYTES = 64_000  # of a SKILL.md, read for its front matter and first line
TITLE_CHARS = 60  # of a chat's first message, its title
PAGE_SIZE = 50  # entries of an agent's history sent at a time
MESSAGE_CHARS = 1_000_000  # the longest message a person can send
CHAT_UNLOAD_SECONDS = 600  # a chat nobody is using or watching is closed after this
# What a viewer of a chat is sent.
EVENT_QUEUE = 2000  # events a slow viewer may fall behind before its stream is closed
HEARTBEAT_SECONDS = 15
DELTA_SECONDS = 0.05  # the model's text goes out in batches this far apart
TOOL_OUTPUT_SECONDS = 0.1  # and a running command's output
LIVE_OUTPUT_CHARS = (
    10_000  # of a running command's output, sent at a time and on reconnect
)
SHUTDOWN_SECONDS = 5  # open streams are cut this long after Protean is told to stop

# What a new thing is until the person changes it: the editor copies these, it has none of its own.
ROOT_AGENT = {
    "id": "root",
    "name": "Root",
    "description": "Coordinates the family and delegates work to sub-agents.",
}
NEW_FAMILY_VERSION = "0.1.0"
NEW_AGENT = {"id": "agent", "name": "agent", "description": ""}  # ids get a number
NEW_MCP = {"id": "mcp", "managedBy": "external", "url": "", "clientHeaders": []}
NEW_HARNESS_MCP = {"transport": "http", "command": ""}  # when Protean is to run it
# An http server Protean runs is on this machine: at its "port", or at a free one passed as `--port N`
# (a serverEnv variable of this name renames the flag), with this path unless the entry has one.
MCP_PORT_FLAG = "port"
MCP_PATH = "/mcp"
# Who shares a server process; one with a fixed port can only be shared by "all".
DEFAULT_MCP_SCOPE = "chat"
NEW_HOOK = {"id": "hook", "event": "turnEnd", "action": ""}
# Seconds after which a hook is stopped: Claude Code's default for command hooks.
HOOK_TIMEOUT = 600
HOOK_ERROR_BYTES = 2000  # of what a hook wrote to stderr, kept: the end of it
DEFAULT_BUMP = "patch"  # of a saved family that is saved again

# What an agent's runtime settings are until the person changes them (see family/settings.py).
# The providers of model keys, in the order the Models screen lists them. `base_url`: a key can have
# the address of a compatible service; `sign_in`: the provider has a sign-in as well.
PROVIDERS = (
    {"id": "openai", "name": "OpenAI", "base_url": True, "sign_in": True},
    {"id": "google", "name": "Google", "base_url": False, "sign_in": False},
    {"id": "anthropic", "name": "Anthropic", "base_url": False, "sign_in": False},
)
EFFORTS = ("low", "medium", "high", "xhigh", "max")
DEFAULT_EFFORT = "medium"
DEFAULT_COMPACTION_PCT = 90.0  # of the model's window, capped by RESERVE_TOKENS below
RESERVE_TOKENS = (
    16_384  # headroom below the window that compaction never crosses (Pi's own default),
    # and at most half of a small window
)
DEFAULT_BASH = True
DEFAULT_BASH_TIMEOUT = 120  # seconds; Claude Code's, OpenCode's and FreeHand's default
DEFAULT_MCP_TIMEOUT = 120  # seconds per tool call
DEFAULT_TOOL_BUDGET_PCT = (
    10.0  # of the window, for all tool definitions (Claude Code's own mark)
)
DEFAULT_MAX_ACTIVE = 4
DEFAULT_MAX_BACKGROUND = 4

# 12 colours, spread round the hue wheel so neighbours in one family are easy to tell apart.
PALETTE: tuple[str, ...] = (
    "#5fa8ff",
    "#ff6b6b",
    "#4df0a8",
    "#ffd23f",
    "#c68bff",
    "#ff8a2b",
    "#5fe3ff",
    "#ff4fd1",
    "#8c97b8",
    "#6f86ff",
    "#f4a83c",
    "#3ddc97",
)

BUILTIN_SUMMARY_PROMPT = """Write a checkpoint of the conversation above, so that you can carry on exactly where you stopped, knowing what you have done, what you are doing now and what you must do next. The older messages will be replaced by this checkpoint.

Reply with text only and do not call any tools. Do not carry on with the task or answer anything in the conversation. "User" is whoever gives you your work: a person, or a parent agent. If there is an earlier checkpoint above, update it: keep what is still true, add what is new, move finished work to Done, drop what is resolved. Newer messages win.

Use exactly these sections. Write (none) for an empty one.

## Goal            What the user wants in one or two sentences, then their latest request quoted word for word.
## Requirements    Constraints, preferences and instructions that still apply.
## Done            - [x] Each finished piece of work, with exact paths, ids, commands, results.
## In progress     Exactly what you were doing at this moment, with the files, ids or commands involved.
## Next steps      1. In order; the first is what to do right now.
## Decisions       - What was decided, and why.
## Problems met    - Each error or dead end, and how it was solved or dropped, so it is not repeated.
## Waiting on      - Anything blocked, and for what.
## Agents and jobs Only if you have sub-agents: each live instance by id (asked what, returned what, idle or in background) and running jobs.
## Key facts       - Exact paths, ids, URLs, names, numbers you cannot easily find again.

Rules: terse single-line bullets. Keep exact paths, symbols, commands, error text and identifiers. Do not repeat what can be re-read from files. Keep unanswered user requests in their own words. Keep workflow state such as "edited but not saved". Never mention the summarizing or the compaction. Reply with the summary only."""
