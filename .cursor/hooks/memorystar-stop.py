#!/usr/bin/env python3
"""Cursor hook: flush pending MemoryStar file changes when agent stops."""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

WEBHOOK_HOST = os.environ.get("MEMORYSTAR_WEBHOOK_HOST", "127.0.0.1")


def _resolve_port(project_path: str) -> int:
    """Per-project webhook port from .memorystar/runtime.json (falls back to env, then 9120)."""
    if project_path:
        runtime = os.path.join(project_path, ".memorystar", "runtime.json")
        try:
            with open(runtime, encoding="utf-8") as fh:
                port = json.load(fh).get("webhook_port")
                if port:
                    return int(port)
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    return int(os.environ.get("MEMORYSTAR_WEBHOOK_PORT", "9120"))


def main() -> int:
    project_path = os.environ.get("MEMORYSTAR_PROJECT_PATH", "")
    if not project_path and len(sys.argv) > 1:
        project_path = sys.argv[1]

    if not project_path:
        try:
            payload = json.load(sys.stdin)
            project_path = (
                payload.get("workspace_root")
                or payload.get("workspaceRoot")
                or payload.get("cwd")
                or ""
            )
        except json.JSONDecodeError:
            project_path = ""

    if not project_path:
        project_path = os.getcwd()

    port = _resolve_port(project_path)
    body = json.dumps({"project_path": project_path}).encode("utf-8")
    req = urllib.request.Request(
        f"http://{WEBHOOK_HOST}:{port}/webhook/flush-changes",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            result = json.loads(resp.read().decode("utf-8"))
        status = result.get("status", "unknown")
        if status == "processed":
            msg = (
                f"MemoryStar auto-synced {result.get('files_processed', 0)} file(s) "
                f"(+{result.get('files_added', 0)} ~{result.get('files_modified', 0)} "
                f"-{result.get('files_deleted', 0)})."
            )
            print(json.dumps({"followup_message": msg}))
        else:
            print("{}")
    except (urllib.error.URLError, TimeoutError, OSError):
        print("{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
