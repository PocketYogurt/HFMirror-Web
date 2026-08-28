"""Auth for hfmirror-web: a seeded local admin account plus 'Sign in with
Jellyfin' SSO.

Login flow: try the local admin account first (username/password match against
the seeded hash), then fall back to Jellyfin's AuthenticateByName API. A
successful Jellyfin login auto-provisions a local user record and syncs the
admin flag from Jellyfin's IsAdministrator policy on every login.
"""
from __future__ import annotations

from functools import wraps
from typing import Optional

import requests
from flask import g, redirect, request, session, url_for
from werkzeug.security import check_password_hash

from . import db


def authenticate_jellyfin(jellyfin_url: str, username: str, password: str) -> Optional[dict]:
    """Returns the Jellyfin user dict on success, None on bad credentials.
    Raises requests.RequestException if Jellyfin itself is unreachable, so the
    caller can distinguish "wrong password" from "Jellyfin is down"."""
    if not jellyfin_url:
        return None

    url = jellyfin_url.rstrip("/") + "/Users/AuthenticateByName"
    headers = {
        "X-Emby-Authorization": (
            'MediaBrowser Client="hfmirror", Device="hfmirror-web", '
            'DeviceId="hfmirror-web", Version="1.0.0"'
        ),
        "Content-Type": "application/json",
    }
    resp = requests.post(
        url, headers=headers, json={"Username": username, "Pw": password}, timeout=10
    )
    if resp.status_code != 200:
        return None
    return resp.json()


def login_local(username: str, password: str):
    user = db.get_user_by_username(username)
    if not user or user["source"] != "local" or not user["password_hash"]:
        return None
    if not check_password_hash(user["password_hash"], password):
        return None
    return user


def login_jellyfin(jellyfin_url: str, username: str, password: str):
    try:
        jf = authenticate_jellyfin(jellyfin_url, username, password)
    except requests.RequestException:
        return None
    if not jf:
        return None

    jf_user = jf.get("User", {})
    jf_user_id = jf_user.get("Id")
    jf_username = jf_user.get("Name", username)
    is_admin = bool(jf_user.get("Policy", {}).get("IsAdministrator", False))
    if not jf_user_id:
        return None

    user = db.upsert_jellyfin_user(jf_username, jf_user_id, is_admin)
    return user


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            if request.path.startswith("/api/"):
                return {"error": "not authenticated"}, 401
            return redirect(url_for("login", next=request.path))
        g.user = db.get_user_by_id(session["user_id"])
        if g.user is None:
            session.clear()
            return redirect(url_for("login"))
        return view(*args, **kwargs)

    return wrapped


def admin_required(view):
    """Same as login_required, plus rejects non-admin accounts. Used for
    settings that affect the whole deployment (e.g. the webhook config),
    not just the requesting user's own session."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            if request.path.startswith("/api/"):
                return {"error": "not authenticated"}, 401
            return redirect(url_for("login", next=request.path))
        g.user = db.get_user_by_id(session["user_id"])
        if g.user is None:
            session.clear()
            return redirect(url_for("login"))
        if not g.user["is_admin"]:
            return {"error": "admin required"}, 403
        return view(*args, **kwargs)

    return wrapped
