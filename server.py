"""
MCP Server — Plugin-based automation server
=============================================
Generic server that auto-discovers tool packages under tools/.

Each package in tools/ must define a `register(mcp)` function
in its __init__.py. The server finds and calls it at startup.

To add a new tool set:
  1. Create a package in tools/  (e.g. tools/modbus/)
  2. Define `def register(mcp): ...` in its __init__.py
  3. It gets auto-discovered — no changes to server.py needed.

Run
---
    fastmcp run server.py:mcp
"""

from __future__ import annotations

import importlib
import logging
import pkgutil
import sys
from pathlib import Path

from fastmcp import FastMCP

# ── Ensure the server root (for tools/) and libs/ are importable ──
# Insert both so the server works no matter the current working directory
# it is launched from (e.g. an MCP host launches it from an arbitrary cwd).
_SERVER_ROOT = Path(__file__).resolve().parent
_LIBS = _SERVER_ROOT / "libs"
for _p in (_SERVER_ROOT, _LIBS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

# ── FastMCP app ───────────────────────────────────────────────
mcp = FastMCP(
    name="MCP Server",
    instructions=(
        "Multi-tool MCP server for industrial automation. "
        "Tool sets are auto-discovered from the tools/ directory. "
        "Each tool set registers itself independently."
    ),
)

# ── Auto-discover and register tool packages ──────────────────
_tools_path = str(_SERVER_ROOT / "tools")


def _discover_tools():
    """Import every package/module under tools/ and call its register()."""
    log = logging.getLogger(__name__)
    for _finder, module_name, _is_pkg in pkgutil.iter_modules([_tools_path]):
        fqn = f"tools.{module_name}"
        try:
            mod = importlib.import_module(fqn)
            if hasattr(mod, "register"):
                mod.register(mcp)
                log.info("Registered tool set: %s", module_name)
            else:
                log.warning("Tool set %s has no register() — skipped.", module_name)
        except Exception as exc:
            log.warning("Failed to load tool set %s: %s", module_name, exc)


_discover_tools()

# ── Entry point ───────────────────────────────────────────────
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(name)s | %(message)s")
    mcp.run()
