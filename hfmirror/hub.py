"""Discovery and download helpers built on huggingface_hub."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import threading
from pathlib import Path
from typing import Callable, Iterable, Optional
from urllib.parse import quote

from huggingface_hub import HfApi
from huggingface_hub.utils import GatedRepoError, HfHubHTTPError

from . import db

# Speeds up large file downloads substantially when the hf_transfer package is installed.
os.environ.setdefault("HF_HUB_ENABLE_HF_TRANSFER", "1")

LogFn = Callable[[str], None]

_UNEXPECTED_KWARG_RE = re.compile(r"unexpected keyword argument '([^']+)'")


def _list_models_compat(api: HfApi, kwargs: dict):
    """Calls list_models(**kwargs), dropping any keyword the installed
    huggingface_hub version doesn't recognize and retrying, instead of
    failing outright. huggingface_hub's list_models() signature has changed
    across versions (e.g. `direction` was removed, `task` isn't accepted by
    every version) — this keeps discover() working across those without
    needing to chase each renamed/removed param individually."""
    kwargs = dict(kwargs)
    while True:
        try:
            return list(api.list_models(**kwargs))
        except TypeError as e:
            m = _UNEXPECTED_KWARG_RE.search(str(e))
            if not m or m.group(1) not in kwargs:
                raise
            kwargs.pop(m.group(1))


def _repo_size_bytes(info) -> Optional[int]:
    total = sum((getattr(s, "size", None) or 0) for s in (getattr(info, "siblings", None) or []))
    return total or None


def _param_count_str(info) -> Optional[str]:
    """Parameter count, if the repo has safetensors weights — this comes off
    the same model_info() call used for file size, no extra request."""
    safetensors = getattr(info, "safetensors", None)
    total = getattr(safetensors, "total", None) if safetensors else None
    if not total:
        return None
    if total >= 1_000_000_000:
        return f"{total / 1_000_000_000:.1f}B params"
    if total >= 1_000_000:
        return f"{total / 1_000_000:.0f}M params"
    return f"{total:,} params"


_CONTEXT_LENGTH_KEYS = (
    "max_position_embeddings",
    "n_positions",
    "seq_length",
    "max_sequence_length",
    "context_length",
    "sliding_window",
)


def _fetch_context_length(repo_id: str, revision: str, token: Optional[str]) -> Optional[int]:
    """Reads config.json off the Hub directly — this is a separate small file
    per repo, not something list_models()/model_info() returns."""
    import requests

    url = f"https://huggingface.co/{repo_id}/resolve/{revision}/config.json"
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        resp = requests.get(url, headers=headers, timeout=5)
        if resp.status_code != 200:
            return None
        cfg = resp.json()
    except Exception:
        return None
    for key in _CONTEXT_LENGTH_KEYS:
        val = cfg.get(key)
        if isinstance(val, int) and val > 0:
            return val
    return None


def _fetch_description(repo_id: str, revision: str, token: Optional[str]) -> Optional[str]:
    """Pulls the first real paragraph out of the repo's README.md (the model
    card) — skipping YAML frontmatter, headings, badges, and raw HTML."""
    import requests

    url = f"https://huggingface.co/{repo_id}/resolve/{revision}/README.md"
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        resp = requests.get(url, headers=headers, timeout=5)
        if resp.status_code != 200:
            return None
        text = resp.text
    except Exception:
        return None

    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            text = parts[2]

    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "![", "[![", "<", "|", "-")):
            continue
        if len(line) > 220:
            line = line[:220].rsplit(" ", 1)[0] + "…"
        return line
    return None


def _enrich_model(api: HfApi, repo_id: str, token: Optional[str], revision: str = "main") -> dict:
    """One model_info() call (size + param count come off it for free) plus
    two small parallel-friendly raw file fetches (context length, description).
    Any piece that fails just comes back None — a single model's missing
    metadata never fails the whole Discover request."""
    try:
        info = api.model_info(repo_id, revision=revision, files_metadata=True)
        size_bytes = _repo_size_bytes(info)
        param_count = _param_count_str(info)
    except (GatedRepoError, HfHubHTTPError, Exception):
        size_bytes = None
        param_count = None

    return {
        "size_bytes": size_bytes,
        "size_human": _human_size(size_bytes),
        "param_count": param_count,
        "context_length": _fetch_context_length(repo_id, revision, token),
        "description": _fetch_description(repo_id, revision, token),
    }


def _human_size(n: Optional[int]) -> Optional[str]:
    if not n:
        return None
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024:
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} PB"


def discover(
    task: Optional[str],
    sort: str,
    limit: int,
    exclude_gated: bool,
    min_downloads: int,
    search: Optional[str],
    token: Optional[str],
) -> list[dict]:
    """Query the Hub and return a list of candidate model dicts, best-first.

    Sorts locally and filters by task locally rather than relying on
    server-side `sort`/`direction`/`task` support — those kwargs have shifted
    across huggingface_hub versions, and doing the sort/filter ourselves from
    fields we already capture per model keeps this correct regardless of
    which version ends up installed (see _list_models_compat for the kwarg
    side of the same problem).
    """
    api = HfApi(token=token)
    # Task filtering happens client-side below, so over-fetch more heavily
    # when a task is set — the server can't narrow it down for us.
    base_n = max(limit * 4, 100) if (exclude_gated or min_downloads) else max(limit * 2, 50)
    fetch_n = base_n * 5 if task else base_n

    kwargs = {"sort": sort, "limit": fetch_n}
    if search:
        kwargs["search"] = search

    sort_field_map = {
        "downloads": "downloads",
        "likes": "likes",
        "trending_score": "trending_score",
        "createdAt": "created_ts",
    }
    sort_field = sort_field_map.get(sort, "downloads")

    candidates = []
    for m in _list_models_compat(api, kwargs):
        pipeline_tag = getattr(m, "pipeline_tag", None)
        if task and pipeline_tag != task:
            continue
        created = getattr(m, "created_at", None)
        created_ts = created.timestamp() if hasattr(created, "timestamp") else 0

        last_modified = getattr(m, "last_modified", None)
        last_modified_str = last_modified.isoformat() if hasattr(last_modified, "isoformat") else None

        all_tags = list(getattr(m, "tags", []) or [])
        license_tag = next((t.split(":", 1)[1] for t in all_tags if t.startswith("license:")), None)
        # Drop the license/dataset/arxiv/base_model housekeeping tags from the
        # display list — they're surfaced separately (license) or add noise.
        display_tags = [t for t in all_tags if ":" not in t][:6]

        author = m.id.split("/", 1)[0] if "/" in m.id else None

        candidates.append(
            {
                "id": m.id,
                "author": author,
                "downloads": getattr(m, "downloads", 0) or 0,
                "likes": getattr(m, "likes", 0) or 0,
                "trending_score": getattr(m, "trending_score", 0) or 0,
                "created_ts": created_ts,
                "gated": bool(getattr(m, "gated", False)),
                "pipeline_tag": pipeline_tag,
                "library_name": getattr(m, "library_name", None),
                "license": license_tag,
                "last_modified": last_modified_str,
                "tags": display_tags,
            }
        )

    candidates.sort(key=lambda c: c[sort_field], reverse=True)

    results = []
    for c in candidates:
        if c["downloads"] < min_downloads:
            continue
        if exclude_gated and c["gated"]:
            continue
        c.pop("created_ts", None)
        results.append(c)
        if len(results) >= limit:
            break

    # Only the models actually being shown get enriched — not the whole
    # over-fetched candidate pool — since each one costs 2-3 extra requests.
    # Run them concurrently since these are small, latency-bound HTTP calls.
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=8) as pool:
        enrichments = list(pool.map(lambda c: _enrich_model(api, c["id"], token), results))
    for c, extra in zip(results, enrichments):
        c.update(extra)

    return results


def list_files(
    repo_ids: Iterable[str],
    token: Optional[str],
    revision: str = "main",
) -> list[dict]:
    """Returns per-repo file listings with direct CDN download URLs, for the
    'Download to Browser' path — the browser pulls straight from the Hub's
    CDN, the server never touches the bytes."""
    api = HfApi(token=token)
    results = []
    for repo_id in repo_ids:
        try:
            info = api.model_info(repo_id, revision=revision, files_metadata=True)
        except (GatedRepoError, HfHubHTTPError) as e:
            results.append({"repo_id": repo_id, "error": str(e), "gated": True, "files": []})
            continue

        files = []
        for sib in info.siblings or []:
            encoded_name = quote(sib.rfilename)
            url = f"https://huggingface.co/{repo_id}/resolve/{revision}/{encoded_name}"
            files.append(
                {
                    "name": sib.rfilename,
                    "size": getattr(sib, "size", None) or 0,
                    "url": url,
                }
            )
        results.append(
            {
                "repo_id": repo_id,
                "gated": bool(getattr(info, "gated", False)),
                "files": files,
            }
        )
    return results


def _dir_stats(path: Path) -> tuple[int, int]:
    """Returns (total_size_bytes, file_count) for a downloaded model directory."""
    total = 0
    count = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            fp = Path(root) / name
            try:
                total += fp.stat().st_size
                count += 1
            except OSError:
                pass
    return total, count


def pull(
    repo_ids: Iterable[str],
    nas_path: Path,
    token: Optional[str],
    gguf_only: bool,
    skip_existing: bool,
    pulled_by: str,
    log: LogFn,
    revision: str = "main",
    cancel_event: Optional["threading.Event"] = None,
    max_mbps: Optional[int] = None,
    progress: Optional[Callable[[dict], None]] = None,
) -> None:
    """Downloads each repo in its own subprocess (see download_worker.py) so
    a stop request can kill an in-progress download almost immediately —
    within the ~0.5s poll interval below — rather than waiting for whatever
    file is mid-transfer to finish. Cancellation is checked both between
    repos and while a repo's subprocess is running; the fast metadata check
    (model_info) just before each download is not interruptible, but that
    call is small and should normally return quickly.

    The worker streams its own downloads (see download_worker.py) rather
    than using huggingface_hub's snapshot_download/hf_transfer, specifically
    so it can report per-file and byte-level progress on stdout — a
    background reader thread here parses that and calls `log()` for
    file-start/file-done events and `progress()` for the numeric state a
    progress bar needs. This trades hf_transfer's peak multi-connection
    speed for actual visibility into whether a download is still moving.

    max_mbps, if set, wraps the download in `trickle` to cap its network
    throughput — otherwise a single stream can still use as much bandwidth
    as it can get, which can saturate the whole LAN, not just the WAN link.
    Repos download one at a time (not concurrently), so this cap is
    effectively the cap for the whole job, not per-file.

    Note: trickle shapes the HTTP fetch from the Hub (ordinary userspace
    socket calls). The write to the CIFS-mounted NAS share happens inside the
    kernel's CIFS client, which trickle can't see directly — but since this
    is a streaming download, the process can't write data it hasn't received
    yet, so capping the fetch rate paces the NAS write too.
    """
    api = HfApi(token=token)
    repo_ids = list(repo_ids)

    def _handle_worker_line(line: str, i: int, n: int, repo_id: str) -> None:
        parts = line.split("|")
        tag = parts[0] if parts else ""
        try:
            if tag == "FILE_START":
                _, idx, count, name, size = parts
                size_i = int(size)
                log(f"[{i}/{n}] {repo_id} :: downloading {name} ({_human_size(size_i) or 'unknown size'})")
                if progress:
                    progress(
                        {
                            "repo_id": repo_id,
                            "file_index": int(idx),
                            "file_count": int(count),
                            "file_name": name,
                            "file_bytes_done": 0,
                            "file_bytes_total": size_i,
                            "job_bytes_done": None,
                            "job_bytes_total": None,
                        }
                    )
            elif tag == "PROGRESS":
                _, idx, count, name, fdone, ftotal, jdone, jtotal = parts
                if progress:
                    progress(
                        {
                            "repo_id": repo_id,
                            "file_index": int(idx),
                            "file_count": int(count),
                            "file_name": name,
                            "file_bytes_done": int(fdone),
                            "file_bytes_total": int(ftotal),
                            "job_bytes_done": int(jdone),
                            "job_bytes_total": int(jtotal),
                        }
                    )
            elif tag == "FILE_DONE":
                _, idx, count, name = parts
                log(f"[{i}/{n}] {repo_id} :: {name} done")
            elif tag == "FILE_ERROR":
                _, idx, count, name, msg = parts
                log(f"[{i}/{n}] {repo_id} :: ERROR downloading {name}: {msg}")
            elif tag == "MANIFEST":
                _, count, total = parts
                if progress:
                    progress(
                        {
                            "repo_id": repo_id,
                            "file_index": 0,
                            "file_count": int(count),
                            "file_name": None,
                            "file_bytes_done": 0,
                            "file_bytes_total": 0,
                            "job_bytes_done": 0,
                            "job_bytes_total": int(total),
                        }
                    )
            elif tag == "ALL_DONE":
                if len(parts) == 3:
                    _, count, verified = parts
                    if int(verified) > 0:
                        log(f"[{i}/{n}] {repo_id} :: verified {verified}/{count} files (sha256)")
            # Anything else unrecognized is ignored.
        except (ValueError, IndexError):
            pass  # malformed/unexpected line — ignore rather than crash the job

    for i, repo_id in enumerate(repo_ids, start=1):
        if cancel_event is not None and cancel_event.is_set():
            remaining = len(repo_ids) - i + 1
            log(f"stopped by user before {repo_id} — {remaining} model(s) not started")
            return

        dest = nas_path / repo_id.replace("/", "__")
        log(f"[{i}/{len(repo_ids)}] checking {repo_id}")
        try:
            latest_sha = api.model_info(repo_id, revision=revision).sha
        except (GatedRepoError, HfHubHTTPError) as e:
            log(f"[{i}/{len(repo_ids)}] SKIP {repo_id}: {e}")
            continue

        existing = db.get_download(repo_id)
        if skip_existing and existing and existing["sha"] == latest_sha:
            log(f"[{i}/{len(repo_ids)}] up to date: {repo_id}")
            continue

        env = dict(os.environ)
        if token:
            env["HF_TOKEN"] = token

        cmd = [sys.executable, "-m", "hfmirror.download_worker", repo_id, str(dest), "--revision", revision]
        if gguf_only:
            cmd.append("--gguf-only")

        if max_mbps:
            # Mbps -> KB/s for trickle's -d/-u flags (~125 KB/s per Mbps).
            kbps = max(1, int(max_mbps * 1000 / 8))
            cmd = ["trickle", "-s", "-d", str(kbps), "-u", str(kbps)] + cmd
            log(f"[{i}/{len(repo_ids)}] pulling {repo_id} -> {dest} (capped at {max_mbps} Mbps)")
        else:
            log(f"[{i}/{len(repo_ids)}] pulling {repo_id} -> {dest}")

        try:
            proc = subprocess.Popen(
                cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1
            )
        except FileNotFoundError:
            log(
                f"[{i}/{len(repo_ids)}] ERROR {repo_id}: 'trickle' isn't installed in this image — "
                "rebuild the container (it's in the Dockerfile) or clear the bandwidth limit and retry"
            )
            continue

        def _drain_stdout(p=proc, idx=i, total=len(repo_ids), rid=repo_id):
            for raw_line in p.stdout:
                _handle_worker_line(raw_line.rstrip("\n"), idx, total, rid)

        reader = threading.Thread(target=_drain_stdout, daemon=True)
        reader.start()

        stopped_mid_download = False
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                stopped_mid_download = True
                break
            time.sleep(0.5)

        reader.join(timeout=2)

        if stopped_mid_download:
            log(f"[{i}/{len(repo_ids)}] stopped: {repo_id} (partial files may remain on disk)")
            return

        if proc.returncode != 0:
            stderr = (proc.stderr.read() if proc.stderr else "").strip()[:300]
            log(f"[{i}/{len(repo_ids)}] ERROR {repo_id}: {stderr or 'download failed'}")
            continue

        size_bytes, file_count = _dir_stats(dest)
        db.record_download(
            repo_id=repo_id,
            sha=latest_sha,
            path=str(dest),
            size_bytes=size_bytes,
            file_count=file_count,
            pulled_by=pulled_by,
        )
        log(f"[{i}/{len(repo_ids)}] done: {repo_id} ({file_count} files, {size_bytes / 1e9:.2f} GB)")

    log("job complete")
