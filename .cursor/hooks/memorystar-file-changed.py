#!/usr/bin/env python3
"""Cursor hook: queue MemoryStar file sync after agent edits a file."""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

WEBHOOK_PORT = int(os.environ.get("MEMORYSTAR_WEBHOOK_PORT", "9120"))
WEBHOOK_HOST = os.environ.get("MEMORYSTAR_WEBHOOK_HOST", "127.0.0.1")


def _extract_paths(payload: dict) -> tuple[str, str]:
    """Best-effort path extraction from Cursor hook JSON."""
    file_path = (
        payload.get("file_path")
        or payload.get("path")
        or payload.get("filePath")
        or ""
    )
    project_path = (
        payload.get("project_path")
        or payload.get("workspace_root")
        or payload.get("workspaceRoot")
        or payload.get("cwd")
        or os.environ.get("MEMORYSTAR_PROJECT_PATH", "")
    )
    if not project_path and file_path:
        project_path = os.path.dirname(os.path.abspath(file_path))
    if not project_path:
        project_path = os.getcwd()
    return project_path, file_path


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        payload = {}

    project_path, file_path = _extract_paths(payload)
    if not project_path:
        print("{}")
        return 0

    body = json.dumps(
        {"project_path": project_path, "file_path": file_path}
    ).encode("utf-8")
    req = urllib.request.Request(
        f"http://{WEBHOOK_HOST}:{WEBHOOK_PORT}/webhook/file-changed",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=2) as resp:
            json.loads(resp.read().decode("utf-8"))
        print("{}")
    except (urllib.error.URLError, TimeoutError, OSError):
        # MCP server not running — fail open
        print("{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
