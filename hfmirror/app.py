"""hfmirror web UI.

Single-container Flask app: discover models on the Hub, review a manifest in
the browser, then pull selected repos to a NAS path mounted into the container.

Auth: a seeded local admin account plus 'Sign in with Jellyfin' SSO.

Config is via environment variables (set in docker-compose.yml):
  NAS_PATH        - where models land inside the container (mount your NAS volume here)
  DATA_DIR        - where the SQLite db persists (mount a small volume here too)
  HF_TOKEN        - optional, needed for gated models / higher rate limits
  SECRET_KEY      - Flask session signing key, set a real random value
  ADMIN_USERNAME  - local admin username (default 'admin')
  ADMIN_PASSWORD  - local admin password, required to enable the local account
  JELLYFIN_URL    - base URL of your Jellyfin server, enables SSO login if set
"""
from __future__ import annotations

import shutil
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, g, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import generate_password_hash

from . import auth, db, hub, notify
from .config import Config

app = Flask(__name__)
cfg = Config.from_env()
app.secret_key = cfg.secret_key

db.init_db(cfg.data_dir)
if cfg.admin_password:
    db.seed_local_admin(cfg.admin_username, generate_password_hash(cfg.admin_password))

# In-memory job store. Fine for a single-container homelab tool; jobs don't need
# to survive a container restart, only the downloads table does.
JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()


def _job_log(job_id: str, line: str) -> None:
    with JOBS_LOCK:
        JOBS[job_id]["logs"].append(line)


def _job_progress(job_id: str, data: dict) -> None:
    with JOBS_LOCK:
        if job_id in JOBS:
            JOBS[job_id]["progress"] = data


def _human_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024:
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} PB"


# --- auth routes -----------------------------------------------------------

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template(
            "login.html", jellyfin_enabled=bool(cfg.jellyfin_url), error=None
        )

    username = (request.form.get("username") or "").strip()
    password = request.form.get("password") or ""
    error = None

    user = auth.login_local(username, password)
    if not user and cfg.jellyfin_url:
        user = auth.login_jellyfin(cfg.jellyfin_url, username, password)

    if not user:
        error = "Invalid username or password."
        return render_template("login.html", jellyfin_enabled=bool(cfg.jellyfin_url), error=error), 401

    session["user_id"] = user["id"]
    db.touch_last_login(user["id"])
    next_url = request.args.get("next") or url_for("index")
    return redirect(next_url)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


# --- app routes (all behind login) -----------------------------------------

@app.route("/")
@auth.login_required
def index():
    return render_template("index.html", nas_path=cfg.nas_path, user=g.user)


@app.route("/api/discover", methods=["POST"])
@auth.login_required
def api_discover():
    body = request.get_json(force=True) or {}
    task = (body.get("task") or "").strip() or None
    sort = body.get("sort") or "downloads"
    limit = int(body.get("limit") or 25)
    min_downloads = int(body.get("min_downloads") or 0)
    search = (body.get("search") or "").strip() or None
    exclude_gated = bool(body.get("exclude_gated"))

    try:
        results = hub.discover(
            task=task,
            sort=sort,
            limit=limit,
            exclude_gated=exclude_gated,
            min_downloads=min_downloads,
            search=search,
            token=cfg.hf_token,
        )
    except Exception as e:  # surfaced directly in the UI, not just a 500 page
        return jsonify({"error": str(e)}), 400

    return jsonify({"models": results})


@app.route("/api/files", methods=["POST"])
@auth.login_required
def api_files():
    body = request.get_json(force=True) or {}
    repo_ids = body.get("repo_ids") or []
    if not repo_ids:
        return jsonify({"error": "No repos selected"}), 400
    try:
        results = hub.list_files(repo_ids, token=cfg.hf_token)
    except Exception as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"repos": results})


@app.route("/api/pull", methods=["POST"])
@auth.login_required
def api_pull():
    body = request.get_json(force=True) or {}
    repo_ids = body.get("repo_ids") or []
    gguf_only = bool(body.get("gguf_only"))
    force = bool(body.get("force"))
    pulled_by = g.user["username"]

    max_mbps = body.get("max_mbps")
    try:
        max_mbps = int(max_mbps) if max_mbps not in (None, "") else None
        if max_mbps is not None and max_mbps <= 0:
            max_mbps = None
    except (TypeError, ValueError):
        return jsonify({"error": "max_mbps must be a positive number"}), 400

    if not repo_ids:
        return jsonify({"error": "No repos selected"}), 400

    job_id = uuid.uuid4().hex[:12]
    cancel_event = threading.Event()
    with JOBS_LOCK:
        JOBS[job_id] = {
            "id": job_id,
            "repo_ids": repo_ids,
            "status": "running",
            "logs": [],
            "progress": None,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "started_by": pulled_by,
            "cancel_event": cancel_event,
        }

    def run():
        final_status = "error"
        try:
            hub.pull(
                repo_ids=repo_ids,
                nas_path=cfg.resolve_nas_path(),
                token=cfg.hf_token,
                gguf_only=gguf_only,
                skip_existing=not force,
                pulled_by=pulled_by,
                log=lambda line: _job_log(job_id, line),
                cancel_event=cancel_event,
                max_mbps=max_mbps,
                progress=lambda data: _job_progress(job_id, data),
            )
            final_status = "cancelled" if cancel_event.is_set() else "done"
            with JOBS_LOCK:
                JOBS[job_id]["status"] = final_status
        except Exception as e:
            _job_log(job_id, f"FATAL: {e}")
            with JOBS_LOCK:
                JOBS[job_id]["status"] = "error"

        webhook_url = db.get_setting("webhook_url")
        if webhook_url:
            webhook_format = db.get_setting("webhook_format", "generic")
            err = notify.send_webhook(webhook_url, webhook_format, final_status, repo_ids)
            _job_log(job_id, f"webhook notification failed: {err}" if err else "webhook notified")

    threading.Thread(target=run, daemon=True).start()
    return jsonify({"job_id": job_id})


@app.route("/api/jobs/<job_id>/cancel", methods=["POST"])
@auth.login_required
def api_job_cancel(job_id: str):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return jsonify({"error": "unknown job"}), 404
        if job["status"] not in ("running",):
            return jsonify({"status": job["status"]})
        job["cancel_event"].set()
        job["status"] = "cancelling"
    return jsonify({"status": "cancelling"})


@app.route("/api/jobs/<job_id>")
@auth.login_required
def api_job_status(job_id: str):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return jsonify({"error": "unknown job"}), 404
        # cancel_event is a threading.Event, not JSON-serializable — strip it
        safe = {k: v for k, v in job.items() if k != "cancel_event"}
        return jsonify(safe)


@app.route("/api/downloaded")
@auth.login_required
def api_downloaded():
    rows = db.list_downloads()
    models = [
        {
            "repo_id": r["repo_id"],
            "sha": r["sha"],
            "path": r["path"],
            "size_bytes": r["size_bytes"],
            "size_human": _human_size(r["size_bytes"] or 0),
            "file_count": r["file_count"],
            "pulled_at": r["pulled_at"],
            "pulled_by": r["pulled_by"],
        }
        for r in rows
    ]
    total = db.total_size_bytes()
    return jsonify({"models": models, "total_size_bytes": total, "total_size_human": _human_size(total)})


@app.route("/api/downloaded/<path:repo_id>", methods=["DELETE"])
@auth.login_required
def api_delete_downloaded(repo_id: str):
    row = db.delete_download(repo_id)
    if not row:
        return jsonify({"error": "not found"}), 404
    shutil.rmtree(row["path"], ignore_errors=True)
    return jsonify({"deleted": repo_id})


_VALID_WEBHOOK_FORMATS = {"generic", "ntfy", "discord", "slack"}


@app.route("/api/settings", methods=["GET"])
@auth.admin_required
def api_get_settings():
    return jsonify(
        {
            "webhook_url": db.get_setting("webhook_url", "") or "",
            "webhook_format": db.get_setting("webhook_format", "generic"),
        }
    )


@app.route("/api/settings", methods=["POST"])
@auth.admin_required
def api_save_settings():
    body = request.get_json(force=True) or {}
    webhook_url = (body.get("webhook_url") or "").strip()
    webhook_format = (body.get("webhook_format") or "generic").strip()

    if webhook_format not in _VALID_WEBHOOK_FORMATS:
        return jsonify({"error": f"webhook_format must be one of {sorted(_VALID_WEBHOOK_FORMATS)}"}), 400

    db.set_setting("webhook_url", webhook_url)
    db.set_setting("webhook_format", webhook_format)
    return jsonify({"saved": True})


@app.route("/api/settings/test-webhook", methods=["POST"])
@auth.admin_required
def api_test_webhook():
    webhook_url = db.get_setting("webhook_url")
    if not webhook_url:
        return jsonify({"error": "No webhook URL saved yet"}), 400
    webhook_format = db.get_setting("webhook_format", "generic")
    err = notify.send_webhook(webhook_url, webhook_format, "test", ["example/test-repo"])
    if err:
        return jsonify({"error": err}), 502
    return jsonify({"sent": True})


if __name__ == "__main__":
    Path(cfg.data_dir).mkdir(parents=True, exist_ok=True)
    cfg.resolve_nas_path()
    app.run(host="0.0.0.0", port=8420)
