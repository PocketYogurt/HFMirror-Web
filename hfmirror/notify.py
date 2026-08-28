"""Job-completion webhook notifications.

Supports a few common self-hosted/chat webhook shapes without requiring the
person to hand-craft a payload — set WEBHOOK_FORMAT to match whatever's on
the other end:
  generic  - JSON {"text": ..., "status": ..., "repos": [...]}  (default)
  ntfy     - plain-text POST body, with a Title header
  discord  - JSON {"content": ...}       (Discord incoming webhook)
  slack    - JSON {"text": ...}          (Slack incoming webhook)
"""
from __future__ import annotations

from typing import Optional

import requests


def build_message(status: str, repo_ids: list[str]) -> str:
    shown = repo_ids[:5]
    suffix = f" (+{len(repo_ids) - 5} more)" if len(repo_ids) > 5 else ""
    return f"hfmirror job {status}: {', '.join(shown)}{suffix}"


def send_webhook(url: str, fmt: str, status: str, repo_ids: list[str]) -> Optional[str]:
    """Fires the notification. Returns None on success, or an error string
    on failure — never raises, so a bad/unreachable webhook can't break the
    download job itself."""
    message = build_message(status, repo_ids)
    try:
        if fmt == "ntfy":
            requests.post(
                url,
                data=message.encode("utf-8"),
                headers={"Title": "hfmirror"},
                timeout=5,
            )
        elif fmt == "discord":
            requests.post(url, json={"content": message}, timeout=5)
        elif fmt == "slack":
            requests.post(url, json={"text": message}, timeout=5)
        else:
            requests.post(
                url,
                json={"text": message, "status": status, "repos": repo_ids},
                timeout=5,
            )
    except Exception as e:
        return str(e)
    return None
