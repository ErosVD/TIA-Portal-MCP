"""
Project tools — project management, status, sync, compile, tags.
"""

from __future__ import annotations

from typing import Annotated


def register(mcp, get_tia):
    """Attach project-management tools to the MCP server."""

    @mcp.tool(
        tags={"project"},
        annotations={"readOnlyHint": False},
    )
    def tia_use(
        project_name: Annotated[str, "Project name to set as active (e.g. 'TEST_01')"],
    ) -> str:
        """
        Set the active project context for this session.

        Subsequent tool calls that omit project= will use this project.
        Call this first, or let tools auto-detect from TIA Portal.
        """
        get_tia().use(project_name)
        return f"Active project: {project_name}"

    @mcp.tool(
        tags={"project"},
        annotations={"readOnlyHint": True},
    )
    def tia_projects() -> list[str]:
        """List all locally known project names."""
        return get_tia().projects()

    @mcp.tool(
        tags={"project", "status"},
        annotations={"readOnlyHint": True},
    )
    def tia_status() -> dict:
        """
        Return TIA Portal connection status for the ATTACHED instance.

        {connected, process_id, pinned, instances, project, devices}.
        If "instances" > 1 there are other TIA Portals open that this does not
        describe — use tia_instances to see them all.
        """
        return get_tia().status()

    @mcp.tool(
        tags={"project", "status"},
        annotations={"readOnlyHint": True},
    )
    def tia_instances() -> list[dict]:
        """
        List every RUNNING TIA Portal instance and the project each has open.

        Use this when more than one TIA Portal is open — tia_status only shows
        the instance this session is attached to. Nothing is attached or
        modified by this call.

        Each entry: {process_id, project_name, project_path, mode, started,
                     attached}. Pass process_id to tia_attach to switch.
        """
        return get_tia().instances()

    @mcp.tool(
        tags={"project", "status"},
        annotations={"readOnlyHint": False},
    )
    def tia_attach(
        process_id: Annotated[int | None, "PID from tia_instances. Omit to unpin and use the first instance found."] = None,
        use_project: Annotated[bool, "Also switch the local cache to the attached project. Keep True."] = True,
    ) -> dict:
        """
        Attach this session to a specific running TIA Portal instance.

        The choice is pinned: later reconnects go back to this same instance
        instead of drifting to whichever one Openness lists first. By default
        the local project cache is switched to the attached project too, so
        reads/writes cannot land in the wrong project's index.

        Returns the new status plus "active_project".
        """
        return get_tia().attach(process_id=process_id, use_project=use_project)

    @mcp.tool(
        tags={"project", "status"},
        annotations={"readOnlyHint": True},
    )
    def tia_check(
        project: Annotated[str | None, "Project name. Auto-detected if omitted."] = None,
    ) -> dict:
        """
        Health-check for TIA Portal + local project state. Never raises.

        Returns {portal, project_live, project_local, project_match,
                 blocks_live, blocks_local, drafts, last_sync, ready}.
        """
        return get_tia().check(project=project)

    @mcp.tool(
        tags={"project", "info"},
        annotations={"readOnlyHint": True},
    )
    def tia_project_info() -> dict:
        """
        Return the full TIA Portal project structure.

        Includes hardware tree, all block groups, tag tables, UDTs.
        Returns {"error": "..."} if TIA Portal is unavailable.
        """
        return get_tia().project_info()

    @mcp.tool(
        tags={"project", "tags"},
        annotations={"readOnlyHint": True},
    )
    def tia_tags(
        filter: Annotated[str, "Tag filter: 'all', 'i' (inputs), 'q' (outputs), 'm' (memory), 'io'"] = "all",
        table: Annotated[str | None, "Restrict to one tag table by exact name (e.g. 'DI_IN')"] = None,
    ) -> list[dict]:
        """
        Return PLC tag table entries (tags and user constants).

        Each entry: {name, datatype, address, table, comment?}; user constants
        carry {value, kind: "constant"} instead of an address.
        Addresses use Siemens notation: %I0.0, %QB4, %MW100, etc.
        """
        return get_tia().tags(filter=filter, table=table)

    @mcp.tool(
        tags={"project", "sync"},
        annotations={"readOnlyHint": False},
    )
    def tia_sync(
        block_name: Annotated[str | None, "Single block to sync. Omit for full sync."] = None,
        project: Annotated[str | None, "Project name. Auto-detected if omitted."] = None,
    ) -> str:
        """
        Re-export from TIA Portal and rebuild the local cache.

        tia_sync()                 -- full export of all blocks
        tia_sync("core_mtcp")      -- re-export one block only
        """
        summary = get_tia().sync(block_name=block_name, project=project)
        if summary:
            return summary
        return f"Synced: {block_name or 'all blocks'}"

    @mcp.tool(
        tags={"project", "compile"},
        annotations={"readOnlyHint": False},
    )
    def tia_compile() -> dict:
        """
        Compile the active device in TIA Portal.

        Returns {state, errors, warnings, messages}.
        state is "Success" or "Error".
        """
        return get_tia().compile()

    @mcp.tool(
        tags={"project", "device"},
        annotations={"readOnlyHint": False},
    )
    def tia_create_group(
        group_name: Annotated[str, "Group path: all parents must exist; only the LAST segment is created (e.g. 'Comm/NewSub')"],
    ) -> str:
        """
        Explicitly create ONE new block group (folder) under Program blocks.

        Parent segments are resolved against existing groups (names with a
        literal '/' are matched correctly); only the final segment is created.
        This is the only way the MCP ever creates groups — tia_write/tia_commit
        never auto-create.
        """
        return get_tia().create_group(group_name)

    @mcp.tool(
        tags={"project"},
        annotations={"readOnlyHint": False, "destructiveHint": True},
    )
    def tia_remove_project(
        project_name: Annotated[str, "Name of the local project data to delete"],
    ) -> str:
        """
        Delete a project's local folder and all cached data.

        This only removes the local cache -- does NOT touch TIA Portal.
        """
        get_tia().remove(project_name)
        return f"Removed local data for: {project_name}"
