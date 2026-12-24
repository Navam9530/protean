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

PING_URL = "/ping"
PING_RESPONSE = {"app": "protean"}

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
SKILL_MD_READ_BYTES = (
    64_000  # how much of a SKILL.md is read for its front matter and first line
)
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
