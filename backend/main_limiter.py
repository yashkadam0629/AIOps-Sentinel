"""Shared rate limiter (kept separate from main.py so routers can import it without cycles)."""

from __future__ import annotations

from slowapi import Limiter
from slowapi.util import get_remote_address

from backend.config import get_settings

limiter = Limiter(key_func=get_remote_address, default_limits=["240/minute"],
                  enabled=not get_settings().is_test)
