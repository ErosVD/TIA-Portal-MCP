"""
Write tools — staging drafts, committing to TIA Portal, deleting blocks.
"""

from __future__ import annotations

from typing import Annotated


def register(mcp, get_tia):
    """Attach write-related tools to the MCP server."""

    @mcp.tool(
        tags={"write", "block"},
        annotations={"readOnlyHint": False, "destructiveHint": False},
    )
    def tia_write(
        scl: Annotated[str, "Full SCL source code for the block"],
        block_name: Annotated[str | None, "Block name. Inferred from SCL header if omitted."] = None,
        group: Annotated[str | None, "Target group path for NEW blocks (e.g. 'Modbus/Drivers'). Ignored for existing blocks."] = None,
        project: Annotated[str | None, "Project name. Auto-detected if omitted."] = None,
    ) -> str:
        """
        Stage an SCL block as a draft. Does NOT upload to TIA Portal yet.

        The draft is saved locally and will be uploaded when tia_commit is called.
        For existing blocks, the group is preserved from the index.
        For new blocks, use the group parameter to set the target folder.
        """
        get_tia().write(scl, block_name=block_name, group=group, project=project)
        name = block_name or "(inferred from SCL)"
        return f"Draft staged: {name}"

    @mcp.tool(
        tags={"write", "commit"},
        annotations={"readOnlyHint": False, "destructiveHint": False},
    )
    def tia_commit(
        project: Annotated[str | None, "Project name. Auto-detected if omitted."] = None,
    ) -> dict[str, dict]:
        """
        Upload all staged drafts to TIA Portal.

        4-phase process:
          1. Import: upload SCL to TIA Portal (lands in root group)
          2. Compile: only if blocks need to move to non-root groups
          3. Move: relocate blocks to their target group
          4. Pull: refresh local XML/SCL cache, clear drafts

        Returns {block_name: {status, errors?, warnings?, messages?, detail?}}.
        status is "ok" or "error".
        """
        return get_tia().commit(project=project)

    @mcp.tool(
        tags={"write", "draft"},
        annotations={"readOnlyHint": True},
    )
    def tia_drafts(
        project: Annotated[str | None, "Project name. Auto-detected if omitted."] = None,
    ) -> list[str]:
        """
        List block names currently staged as drafts (pending commit).
        """
        return get_tia().drafts(project=project)

    @mcp.tool(
        tags={"write", "block"},
        annotations={"readOnlyHint": False, "destructiveHint": True},
    )
    def tia_delete(
        block_name: Annotated[str, "Name of the block to delete"],
        project: Annotated[str | None, "Project name. Auto-detected if omitted."] = None,
    ) -> str:
        """
        Delete a block from TIA Portal and remove its local cache entry.

        This is destructive -- the block is removed from the live TIA project.
        """
        ok = get_tia().delete(block_name, project=project)
        return f"Deleted: {block_name}" if ok else f"Failed to delete: {block_name}"

    @mcp.tool(
        tags={"write", "block"},
        annotations={"readOnlyHint": False},
    )
    def tia_write_udt(
        scl: Annotated[str, "Full SCL source for the UDT (TYPE ... END_TYPE)"],
    ) -> str:
        """
        Import a UDT (PLC data type) into TIA Portal.
        """
        get_tia().write_udt(scl)
        return "UDT imported."

    @mcp.tool(
        tags={"write", "tags"},
        annotations={"readOnlyHint": False, "destructiveHint": False},
    )
    def tia_write_tags(
        table: Annotated[str, "Target tag table name (created automatically if missing)"],
        tags: Annotated[list[dict], "Tag specs: [{name, datatype?, address?, comment?}, ...]. "
                                    "Existing tags are updated field-by-field; missing tags are created. "
                                    "Pass an empty list to just create an empty table."],
        create_table: Annotated[bool, "Create the table if it does not exist"] = True,
    ) -> dict:
        """
        Create or update PLC tags in a tag table.

        Addresses use Siemens notation (%M10.0, %IW30, ...); datatypes are TIA
        names (Bool, Word, Int, ...). Returns {tag_name: "ok" | "error: ..."}.
        """
        return get_tia().write_tags(table, tags, create_table=create_table)

    @mcp.tool(
        tags={"write", "tags"},
        annotations={"readOnlyHint": False, "destructiveHint": True},
    )
    def tia_delete_tags(
        table: Annotated[str, "Tag table name"],
        names: Annotated[list[str], "Tag names to delete from the table"],
    ) -> dict:
        """
        Delete PLC tags from a tag table.

        Returns {tag_name: "deleted" | "not found"}.
        """
        return get_tia().delete_tags(table, names)

    @mcp.tool(
        tags={"write", "tags"},
        annotations={"readOnlyHint": False, "destructiveHint": True},
    )
    def tia_delete_tag_table(
        table: Annotated[str, "Tag table name to delete entirely"],
    ) -> str:
        """
        Delete an entire PLC tag table (TIA refuses on the default table).
        """
        get_tia().delete_tag_table(table)
        return f"Tag table deleted: {table}"

    @mcp.tool(
        tags={"read", "watch"},
        annotations={"readOnlyHint": True},
    )
    def tia_watch_tables(
        table: Annotated[str | None, "Restrict to one table by exact name"] = None,
    ) -> list[dict]:
        """
        Return watch and force tables with their entries.

        Each item: {table, kind: "watch"|"force", entries: [{name, address?,
        displayFormat?, modifyValue?, ...}]}. Live values / executing forces
        are online operations — not available offline.
        """
        return get_tia().watch_tables(table=table)

    @mcp.tool(
        tags={"write", "watch"},
        annotations={"readOnlyHint": False, "destructiveHint": False},
    )
    def tia_write_watch_table(
        table: Annotated[str, "Watch table name (created if missing)"],
        entries: Annotated[list[dict], "Entry specs in order: [{name, display_format?, modify_value?}, ...]. "
                                       "REPLACE semantics: the table ends up containing exactly this list."],
    ) -> dict:
        """
        Create or replace a WATCH table with the given entries.

        'name' is the tag/operand to watch (e.g. '\"BESS\".STOP' or a PLC tag
        name). Force tables are read-only via MCP (forcing is online-only).
        Returns {entry_name: "ok" | "error: ..."}.
        """
        return get_tia().write_watch_table(table, entries)

    @mcp.tool(
        tags={"write", "watch"},
        annotations={"readOnlyHint": False, "destructiveHint": True},
    )
    def tia_delete_watch_table(
        table: Annotated[str, "Watch table name to delete"],
    ) -> str:
        """
        Delete a watch table.
        """
        get_tia().delete_watch_table(table)
        return f"Watch table deleted: {table}"
