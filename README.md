# hfmirror-web

Browser UI for mirroring "best of" models from the Hugging Face Hub to your
NAS. Discover → review in a table → select → download, with a live per-file
log and progress bar. One container, models pull straight to your SMB/CIFS
share, no CLI needed on the host once it's deployed.

## Deploy

```bash
scp -r hfmirror-web/ user@<docker-host>:/path/to/hfmirror-web
ssh user@<docker-host>
cd /path/to/hfmirror-web
```

Create a `.env` file next to `docker-compose.yml` (never commit this — copy
`.env.example` as a starting point):

```
SECRET_KEY=<random string, e.g. `openssl rand -hex 32`>
ADMIN_USERNAME=admin
ADMIN_PASSWORD=<a real password — this is your break-glass account>
JELLYFIN_URL=http://<your-jellyfin-host>:8096
HF_TOKEN=hf_xxxxx

NAS_DEVICE=//<your-nas-host>/<share>/<path>
SMB_USER=<share username>
SMB_PASS=<share password>
```

`JELLYFIN_URL` and `HF_TOKEN` can be left blank if you don't need them yet.
`SECRET_KEY`, `ADMIN_PASSWORD`, `NAS_DEVICE`, `SMB_USER`, and `SMB_PASS` are
required — compose will refuse to start without them.

`NAS_DEVICE` is mounted directly by Docker's CIFS volume driver — no
host-level `fstab` entry needed.

Build and run:

```bash
docker compose up -d --build
```

Visit `http://<docker-host>:8743`.

## Putting it behind a reverse proxy

Drop the `ports:` block from `docker-compose.yml` if your proxy reaches the
container over the same Docker network, then point your reverse proxy at the
container. Example config block:

```
models.example.com {
    reverse_proxy <docker-host>:8743
}
```

If the proxy isn't on the same Docker network, keep the `ports:` mapping and
point it at `<docker-host>:8743` directly.

## Auth

A seeded local admin account plus "Sign in with Jellyfin" SSO.

- **Local admin** — the `ADMIN_USERNAME`/`ADMIN_PASSWORD` from your `.env`
  are seeded into the database on every container start (so rotating the
  password in `.env` and restarting the container takes effect immediately).
  This is your always-available fallback account, independent of Jellyfin
  being up.
- **Jellyfin SSO** — if `JELLYFIN_URL` is set, the login form also accepts
  any Jellyfin username/password. It's validated against Jellyfin's
  `AuthenticateByName` API; on first login a local account is
  auto-provisioned, and on every login the admin flag is re-synced from
  Jellyfin's `IsAdministrator` policy.

There's no self-serve local account creation — accounts come from either the
seeded admin or a Jellyfin login.

## Using it

1. **Discover tab** — pick a task (text-generation, text-to-image, etc.),
   sort by downloads/likes/trending, set a limit and optional min-download
   floor, hit Discover. Each result shows license, library, parameter count,
   context length, file size, and the opening line of the model card where
   available.
2. Check the boxes for models you want, optionally set a bandwidth limit
   (Mbps — leave blank for unlimited), then pick one of:
   - **Download to Server** — pulls to the NAS mount inside the container. A
     progress bar and a live log show each file as it downloads, not just
     silence until the whole repo finishes. A **Stop** button appears once a
     job starts — it kills the in-progress download within about half a
     second rather than waiting for the current file to finish. Files land
     at `<share>/<org>__<repo>/` as real files (safe for CIFS, no symlinks).
     **GGUF only** and **Force re-download** only apply to this path.
   - **Download to Browser** — lists every file in the selected repos with a
     direct link straight to Hugging Face's CDN. Your browser downloads it,
     the server never touches the bytes. Gated repos need you to be signed
     into huggingface.co in that browser with the license accepted — the
     server's `HF_TOKEN` doesn't carry over to a browser-direct download.
3. **Downloaded tab** — shows everything pulled *to the server*: size on
   disk, file count, who pulled it and when, plus a running total of NAS
   space used. Each row has a **Delete** button that removes both the files
   on the NAS and the tracking record. Backed by SQLite (`downloads` table in
   `/data/hfmirror.db`), so re-running Discover + Download-to-Server on the
   same models only re-fetches what actually changed upstream (matched on
   commit SHA). Browser downloads aren't tracked here since they never touch
   the NAS through this tool.
4. **Settings tab** (admin accounts only) — configure a webhook that fires
   when a server-download job finishes (done, error, or stopped). Supports
   ntfy, Discord, and Slack payload shapes, or a generic JSON fallback. A
   **Send test notification** button lets you check it works without waiting
   for a real download. This is stored in the database, not `.env` — no
   container restart needed to change or disable it.

## Integrity verification

Every LFS-tracked file (the large weight files — everything that matters
size-wise) is hashed with SHA256 as it downloads and checked against what
Hugging Face reports for that file. A mismatch is treated the same as a
network error: the corrupted download is discarded and the repo download
aborts, rather than silently leaving a bad file on your NAS. Non-LFS files
(small config/text files) aren't verified since the Hub doesn't report a
hash for them. A successful download logs a `verified X/Y files (sha256)`
summary line.

## Bandwidth limiting

If a large pull is saturating your LAN, set a limit (in Mbps) before hitting
**Download to Server**. This wraps the download in `trickle`, a Linux
bandwidth shaper, so it stays under whatever cap you set instead of trying
to use all available throughput. Leave it blank for no cap.

## Notes

- Job progress (the live pull log and progress bar) is in-memory and
  single-worker by design — it doesn't need to survive a restart. Download
  *history*, accounts, and settings all live in SQLite (`/data/hfmirror.db`)
  and do survive restarts.
- Downloads stream through plain HTTP rather than `hf_transfer`'s
  multi-connection accelerator — that's a deliberate tradeoff to get real
  per-file progress and live byte counts instead of silence until a whole
  repo finishes. Expect somewhat lower peak throughput than a bare
  `hf_transfer` download, especially without a bandwidth cap set.
- Gated models (Llama family, some Gemma releases) need `HF_TOKEN` set *and*
  the license accepted on the model's Hub page first — the pull log will show
  a clear skip/error if not.
- Sessions are signed cookies (Flask's default), so `SECRET_KEY` must stay
  constant across restarts or everyone gets logged out. Keep it in `.env`,
  not generated fresh each boot.
- The CIFS mount needs `vers=3.0` support on the NAS side (standard on
  anything reasonably current). If the mount fails on `docker compose up`,
  check `docker compose logs` first — a bad `SMB_USER`/`SMB_PASS`, wrong
  `NAS_DEVICE` path, or an SMB1-only NAS would show up there.
- Discover fetches file size, parameter count, context length, and a
  description per displayed model. Parameter count is free (comes off the
  same lookup used for size); context length and description each need one
  extra request per model, run in parallel — pushing the result limit high
  will noticeably slow down a search.
