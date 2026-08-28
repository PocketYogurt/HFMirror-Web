"""Standalone worker: downloads one repo's files, reporting per-file and
byte-level progress on stdout as simple pipe-delimited lines, so the parent
process (hub.pull) can show a live progress bar and a real per-file log
instead of silence until the whole repo finishes.

Run as a separate OS process (not a thread) via `python -m
hfmirror.download_worker`, so a stop request from the web UI can kill an
in-progress download with SIGTERM/SIGKILL.

Downloads use plain `requests` streaming rather than huggingface_hub's
snapshot_download/hf_transfer — that's a deliberate tradeoff. hf_transfer's
multi-connection accelerator gives no hook for reporting progress mid-file,
so using it would mean going back to "silent until the whole repo is done".
A single streamed connection per file is slower at the top end, but gives
real, live progress instead of a guess.

Integrity: for LFS-tracked files (the large weight files — everything that
actually matters size-wise), the Hub reports a SHA256 alongside the file
listing. Each file is hashed as it streams down and compared against that
before being accepted; a mismatch is treated the same as a network error —
the partial file is discarded and the repo download aborts. Non-LFS files
(small text/config files) don't carry a SHA256 in this metadata and aren't
verified.

stdout protocol (one line per event, pipe-delimited, always flushed):
  MANIFEST|<file_count>|<total_bytes>
  FILE_START|<index>|<count>|<filename>|<file_size_bytes>
  PROGRESS|<index>|<count>|<filename>|<file_bytes_done>|<file_bytes_total>|<job_bytes_done>|<job_bytes_total>
  FILE_DONE|<index>|<count>|<filename>
  FILE_ERROR|<index>|<count>|<filename>|<message>
  ALL_DONE|<count>|<verified_count>
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import os
import sys
import time
from pathlib import Path
from urllib.parse import quote

import requests
from huggingface_hub import HfApi

CHUNK_SIZE = 1024 * 1024  # 1 MB
PROGRESS_INTERVAL = 1.0  # seconds between PROGRESS lines for one file, to avoid flooding stdout


def _emit(*parts) -> None:
    print("|".join(str(p) for p in parts), flush=True)


def _expected_sha256(sibling) -> str | None:
    """LFS-tracked files carry a `.lfs` dict/object with a sha256 field in
    the files_metadata=True response. Non-LFS files have no `.lfs` at all."""
    lfs = getattr(sibling, "lfs", None)
    if not lfs:
        return None
    if isinstance(lfs, dict):
        return lfs.get("sha256")
    return getattr(lfs, "sha256", None)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("repo_id")
    parser.add_argument("dest")
    parser.add_argument("--revision", default="main")
    parser.add_argument("--gguf-only", action="store_true")
    args = parser.parse_args()

    token = os.environ.get("HF_TOKEN") or None
    headers = {"Authorization": f"Bearer {token}"} if token else {}

    api = HfApi(token=token)
    try:
        info = api.model_info(args.repo_id, revision=args.revision, files_metadata=True)
    except Exception as e:
        print(f"ERROR: could not read file list: {e}", file=sys.stderr)
        return 1

    siblings = info.siblings or []
    if args.gguf_only:
        patterns = ["*.gguf", "*.md", "*.json"]
        siblings = [s for s in siblings if any(fnmatch.fnmatch(s.rfilename, p) for p in patterns)]

    files = [(s.rfilename, getattr(s, "size", None) or 0, _expected_sha256(s)) for s in siblings]
    n = len(files)
    total_bytes = sum(size for _, size, _ in files)
    _emit("MANIFEST", n, total_bytes)

    dest = Path(args.dest)
    job_bytes_done = 0
    verified_count = 0

    for i, (name, size, expected_sha256) in enumerate(files, start=1):
        _emit("FILE_START", i, n, name, size)

        local_path = dest / name
        local_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = local_path.with_suffix(local_path.suffix + ".part")

        url = f"https://huggingface.co/{args.repo_id}/resolve/{args.revision}/{quote(name)}"
        try:
            hasher = hashlib.sha256() if expected_sha256 else None
            with requests.get(url, headers=headers, stream=True, timeout=30) as resp:
                resp.raise_for_status()
                file_bytes_done = 0
                last_emit = time.monotonic()
                with open(tmp_path, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=CHUNK_SIZE):
                        if not chunk:
                            continue
                        f.write(chunk)
                        if hasher:
                            hasher.update(chunk)
                        file_bytes_done += len(chunk)
                        now = time.monotonic()
                        if now - last_emit >= PROGRESS_INTERVAL:
                            _emit(
                                "PROGRESS", i, n, name,
                                file_bytes_done, size,
                                job_bytes_done + file_bytes_done, total_bytes,
                            )
                            last_emit = now

            if expected_sha256:
                actual = hasher.hexdigest()
                if actual != expected_sha256:
                    raise ValueError(
                        f"checksum mismatch (expected {expected_sha256[:10]}…, got {actual[:10]}…)"
                    )
                verified_count += 1

            tmp_path.replace(local_path)
            job_bytes_done += size
        except Exception as e:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
            print(f"ERROR: {name}: {e}", file=sys.stderr)
            _emit("FILE_ERROR", i, n, name, str(e))
            return 1

        _emit("FILE_DONE", i, n, name)

    _emit("ALL_DONE", n, verified_count)
    return 0


if __name__ == "__main__":
    sys.exit(main())
