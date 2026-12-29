"""The fake MCP server that wants a sign-in (tests/oauth_fake.py), as a program a family starts:

python oauth_server.py MCP_PORT AUTH_PORT
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from oauth_fake import Fake

Fake(mcp_port=int(sys.argv[1]), auth_port=int(sys.argv[2]), host="localhost")
time.sleep(600)
