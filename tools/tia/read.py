"""
Read tools — block reading, indexing, and searching.
"""

from __future__ import annotations

from typing import Annotated


def register(mcp, get_tia):
    """Attach read-related tools to the MCP server."""

    @mcp.tool(
        tags={"read", "block"},
        annotations={"readOnlyHint": True, "destructiveHint": False},
    )
    def tia_read(
        block_name: Annotated[str, "Exact block name in TIA Portal (e.g. 'core_mtcp')"],
        project: Annotated[str | None, "Project name. Auto-detected if omitted."] = None,
    ) -> str:
        """
        Read one PLC block and return its SCL source code.

        Pulls fresh from TIA Portal if available, falls back to local XML cache.
        """
        return get_tia().read(block_name, project=project)

    @mcp.tool(
        tags={"read", "block"},
        annotations={"readOnlyHint": True},
    )
    def tia_read_all(
        project: Annotated[str | None, "Project name. Auto-detected if omitted."] = None,
    ) -> dict[str, str]:
        """
        Read ALL blocks in the project. Returns {block_name: scl_text}.

        Warning: can be large. Use tia_index first to see what's available.
        """
        return get_tia().read_all(project=project)

    @mcp.tool(
        tags={"read", "index"},
        annotations={"readOnlyHint": True},
    )
    def tia_index(
        project: Annotated[str | None, "Project name. Auto-detected if omitted."] = None,
    ) -> list[dict]:
        """
        List all blocks in the project WITHOUT loading SCL.

        Returns [{name, type, number, language, group}, ...].
        Use this to discover what blocks exist before reading them.
        """
        return get_tia().index(project=project)

    @mcp.tool(
        tags={"read", "search"},
        annotations={"readOnlyHint": True},
    )
    def tia_search(
        pattern: Annotated[str, "Regex pattern to search for (e.g. 'snapshotReady', 'CALL\\\\s+rack')"],
        project: Annotated[str | None, "Project name. Auto-detected if omitted."] = None,
    ) -> dict[str, list[str]]:
        """
        Search for a regex pattern across all cached SCL files.

        Returns {block_name: [matching_lines]} for blocks with matches.
        Only searches local cache -- no TIA Portal connection needed.
        """
        return get_tia().search(pattern, project=project)

    @mcp.tool(
        tags={"read", "udt"},
        annotations={"readOnlyHint": True, "destructiveHint": False},
    )
    def tia_read_udt(
        type_name: Annotated[str, "Exact UDT name in TIA Portal (e.g. 'User_data_type_1')"],
        project: Annotated[str | None, "Project name. Auto-detected if omitted."] = None,
    ) -> str:
        """
        Read one UDT (PLC data type) and return its SCL definition.

        Pulls fresh from TIA Portal if available, falls back to local XML cache.
        Returns the UDT in standard SCL format: TYPE ... STRUCT ... END_TYPE.
        """
        return get_tia().read_udt(type_name, project=project)
