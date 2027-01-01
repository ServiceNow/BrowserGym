import subprocess
import sys
from pathlib import Path

import browsergym.core

MCP_SERVER = Path(browsergym.core.__file__).parents[1] / "utils" / "mcp_server.py"


def test_mcp_server_starts():
    # the server reads its arguments on import, so it runs in its own process
    result = subprocess.run(
        [sys.executable, str(MCP_SERVER), "--help"], capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stderr
    assert "BrowserGym MCP server" in result.stdout
