"""
TIA Portal tools — read, write, compile, and diff PLC blocks.
==============================================================
Self-contained tool package. Manages its own TIA instance.
Add new tool modules here and import them in register().
"""

from __future__ import annotations

import logging

# ── Lazy TIA singleton (owned by this package) ────────────────
_tia_instance = None


def _get_tia():
    """Lazy-initialize and return the shared TIA instance."""
    global _tia_instance
    if _tia_instance is None:
        from tia_tool import TIA

        _tia_instance = TIA()
        logging.getLogger(__name__).info("TIA instance created.")
    return _tia_instance


def register(mcp):
    """Register all TIA Portal tools with the MCP server."""
    from . import read, write, project, diff

    for mod in (read, write, project, diff):
        mod.register(mcp, _get_tia)
