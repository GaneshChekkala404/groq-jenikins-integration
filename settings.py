"""Shared configuration helpers for the Jenkins AI services."""
from __future__ import annotations

import os
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
SECRETS_DIR = BASE_DIR / "secrets"


def load_env_file(path: Path) -> None:
    """Load KEY=VALUE entries without overriding variables injected by the process."""
    if not path.is_file():
        return

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def load_project_environment() -> None:
    """Load supported secret files in a deterministic precedence order."""
    for filename in ("jenkins.env", "groq.env", "slack.env"):
        load_env_file(SECRETS_DIR / filename)


def required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Required environment variable is not set: {name}")
    return value


def csv_env(name: str, default: str = "") -> set[str]:
    return {
        item.strip()
        for item in os.getenv(name, default).split(",")
        if item.strip()
    }


def jenkins_credentials() -> tuple[str, str, str]:
    """Return Jenkins URL, user and API token without logging any secret."""
    base_url = required_env("JENKINS_URL").rstrip("/")
    user = required_env("JENKINS_USER")
    token = (os.getenv("JENKINS_API_TOKEN") or os.getenv("JENKINS_TOKEN") or "").strip()
    if not token:
        raise RuntimeError("Set JENKINS_API_TOKEN (or the legacy JENKINS_TOKEN).")
    if not base_url.startswith(("http://", "https://")):
        raise RuntimeError("JENKINS_URL must start with http:// or https://")
    return base_url, user, token
