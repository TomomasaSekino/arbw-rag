#!/usr/bin/env python3
"""Strict owner-comment command parser. No GitHub API calls or secret handling."""
from __future__ import annotations

import os
import re
from pathlib import Path

COMMAND = re.compile(r"^/arbw-run (sync|search-check|article-api-check|article-list-export|keyword-register|keyword-register-incremental)( .{1,200})?$")


def parse_command(body: str) -> tuple[str, str] | None:
    if not isinstance(body, str):
        return None
    stripped = body.strip()
    if "\r" in stripped or "\n" in stripped:
        return None
    command = COMMAND.fullmatch(stripped)
    if command is None:
        return None
    workflow = command.group(1)
    query = (command.group(2) or "").removeprefix(" ")
    if query and workflow != "search-check":
        return None
    return workflow, query


def main() -> None:
    parsed = parse_command(os.environ.get("ARBW_COMMENT_BODY", ""))
    output = Path(os.environ["GITHUB_OUTPUT"])
    with output.open("a", encoding="utf-8") as file:
        if parsed is None:
            file.write("accepted=false\n")
        else:
            workflow, query = parsed
            file.write("accepted=true\n")
            file.write(f"workflow={workflow}\n")
            file.write(f"query={query}\n")


if __name__ == "__main__":
    main()
