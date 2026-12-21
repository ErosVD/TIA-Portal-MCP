"""
Diff tools — SCL comparison via codediff integration.
"""

from __future__ import annotations

from typing import Annotated


def register(mcp, get_tia):
    """Attach diff-related tools to the MCP server."""

    @mcp.tool(
        tags={"diff", "read"},
        annotations={"readOnlyHint": True},
    )
    def tia_diff(
        block_name: Annotated[str, "Block name to diff"],
        project: Annotated[str | None, "Project name. Auto-detected if omitted."] = None,
        style: Annotated[str, "Output style: 'unified', 'compact', or 'side'"] = "unified",
    ) -> dict:
        """
        Diff a staged draft against the last committed version of a block.

        Compares raw SCL (draft vs raw/ cache) for an apples-to-apples diff.
        If no raw cache exists yet, falls back to the preprocessed SCL cache.

        Returns {name, has_changes, added, removed, stats, formatted}.
        """
        from codediff import diff_text, format_diff

        tia = get_tia()
        proj = tia._resolve_project(project)

        # New SCL = current draft
        new_scl = proj.get_draft(block_name)
        if new_scl is None:
            return {"error": f"No draft staged for '{block_name}'. Call tia_write first."}

        # Old SCL = last committed raw, or fall back to cache
        old_scl = proj.get_raw_scl(block_name)
        if old_scl is None:
            scl_path = proj.scl_dir / f"{block_name}.scl"
            if scl_path.exists():
                old_scl = scl_path.read_text(encoding="utf-8")
            else:
                old_scl = ""

        result = diff_text(old_scl, new_scl, name=block_name)
        result["formatted"] = format_diff(result, style=style)
        return result

    @mcp.tool(
        tags={"diff"},
        annotations={"readOnlyHint": True},
    )
    def tia_diff_text(
        old_text: Annotated[str, "Original text"],
        new_text: Annotated[str, "Modified text"],
        name: Annotated[str, "Label for the diff output"] = "diff",
        style: Annotated[str, "Output style: 'unified', 'compact', or 'side'"] = "unified",
    ) -> dict:
        """
        Diff any two text strings. General-purpose, not TIA-specific.

        Returns {name, has_changes, added, removed, stats, formatted}.
        """
        from codediff import diff_text, format_diff

        result = diff_text(old_text, new_text, name=name)
        result["formatted"] = format_diff(result, style=style)
        return result
