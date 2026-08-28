"""Config loading for hfmirror-web. Pure environment-variable driven, since the
Docker container is the deployment unit and docker-compose.yml is where the
NAS mount and secrets live.

Note: webhook notification settings live in the database (see db.py's
settings table), not here — they're changed from the Settings tab in the UI
rather than requiring a container restart."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass
class Config:
    nas_path: str = "/models"
    data_dir: str = "/data"
    hf_token: Optional[str] = None

    secret_key: str = "dev-insecure-change-me"
    admin_username: str = "admin"
    admin_password: Optional[str] = None
    jellyfin_url: Optional[str] = None

    @staticmethod
    def from_env() -> "Config":
        return Config(
            nas_path=os.environ.get("NAS_PATH", "/models"),
            data_dir=os.environ.get("DATA_DIR", "/data"),
            hf_token=os.environ.get("HF_TOKEN") or None,
            secret_key=os.environ.get("SECRET_KEY", "dev-insecure-change-me"),
            admin_username=os.environ.get("ADMIN_USERNAME", "admin"),
            admin_password=os.environ.get("ADMIN_PASSWORD") or None,
            jellyfin_url=os.environ.get("JELLYFIN_URL") or None,
        )

    def resolve_nas_path(self) -> Path:
        p = Path(self.nas_path)
        p.mkdir(parents=True, exist_ok=True)
        return p
