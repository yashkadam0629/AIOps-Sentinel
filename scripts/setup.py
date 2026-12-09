"""First-run helper.

    python scripts/setup.py

* creates `.env` from `.env.example` (never overwrites an existing one),
* fills in a random SECRET_KEY, random passwords for the four demo users and Grafana,
* prints the demo logins once so you can save them,
* checks the Python version and that the core packages import.
"""

from __future__ import annotations

import importlib
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
EXAMPLE_FILE = ROOT / ".env.example"

CORE_PACKAGES = ["fastapi", "sqlalchemy", "asyncpg", "alembic", "langgraph", "chromadb", "pydantic_settings"]
SEED_USERS = {
    "SEED_ADMIN_PASSWORD": "admin@aiops.local",
    "SEED_APPROVER_PASSWORD": "approver@aiops.local",
    "SEED_OPERATOR_PASSWORD": "operator@aiops.local",
    "SEED_VIEWER_PASSWORD": "viewer@aiops.local",
}


def check_python() -> None:
    if sys.version_info < (3, 11):
        sys.exit(f"Python 3.11+ is required (found {sys.version.split()[0]}).")
    print(f"[ok] Python {sys.version.split()[0]}")


def check_packages() -> None:
    missing = []
    for name in CORE_PACKAGES:
        try:
            importlib.import_module(name)
        except ImportError:
            missing.append(name)
    if missing:
        print(f"[!!] Missing packages: {', '.join(missing)}")
        print("     Run: pip install -r backend/requirements.txt")
    else:
        print("[ok] Core packages installed")


def create_env() -> None:
    if ENV_FILE.exists():
        print("[ok] .env already exists (left unchanged)")
        return
    lines = EXAMPLE_FILE.read_text(encoding="utf-8").splitlines()
    logins: list[tuple[str, str]] = []
    out: list[str] = []
    for line in lines:
        key = line.split("=", 1)[0].strip()
        if key == "SECRET_KEY":
            line = f"SECRET_KEY={secrets.token_urlsafe(48)}"
        elif key == "GRAFANA_ADMIN_PASSWORD":
            grafana = secrets.token_urlsafe(12)
            line = f"GRAFANA_ADMIN_PASSWORD={grafana}"
            logins.append(("grafana: admin", grafana))
        elif key in SEED_USERS:
            password = secrets.token_urlsafe(12)
            line = f"{key}={password}"
            logins.append((SEED_USERS[key], password))
        out.append(line)
    ENV_FILE.write_text("\n".join(out) + "\n", encoding="utf-8")
    print("[ok] Created .env with a random SECRET_KEY")
    print("\n   Demo logins (also stored in .env - save them now):")
    for email, password in logins:
        print(f"     {email:<24} {password}")
    print()


if __name__ == "__main__":
    check_python()
    check_packages()
    create_env()
    print("Next: docker compose -f infrastructure/docker-compose.yml up -d")
