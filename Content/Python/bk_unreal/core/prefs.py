"""Minimal user-preferences shim for the Blendkit Unreal plugin.

Mirrors the subset of the Blender add-on / Maya plugin ``prefs`` object that the
client integration relies on (global data dir, API key, SSL verification). Later
this can be backed by an Unreal ``USavedConfig`` / project settings surface; for
now it reads environment variables and a simple JSON file under the Blendkit
global directory so behaviour matches the other ports.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

log = logging.getLogger(__name__)


def _default_global_dir() -> str:
    """Return the default Blendkit global data directory (per-user)."""
    override = os.environ.get("BLENDKIT_GLOBAL_DIR")
    if override:
        return os.path.abspath(override)
    return os.path.join(os.path.expanduser("~"), "blenderkit_data")


RESOLUTIONS: tuple[str, ...] = ("512", "1024", "2048", "4096", "8192", "ORIGINAL")
# Asset bar thumbnail size in pixels; same range and default as Maya and Houdini.
THUMBNAIL_SIZE_MIN = 48
THUMBNAIL_SIZE_MAX = 256
THUMBNAIL_SIZE_DEFAULT = 128


def clamp_thumbnail_size(value: Any) -> int:
    """Return *value* as a thumbnail size in range, or the default when it is not a number.

    Args:
        value: A saved or entered size.

    Returns:
        The size clamped to ``THUMBNAIL_SIZE_MIN``..``THUMBNAIL_SIZE_MAX``.
    """
    if isinstance(value, bool):
        return THUMBNAIL_SIZE_DEFAULT
    try:
        size = int(value)
    except (TypeError, ValueError):
        return THUMBNAIL_SIZE_DEFAULT
    return max(THUMBNAIL_SIZE_MIN, min(THUMBNAIL_SIZE_MAX, size))


class Prefs:
    """Lazily-loaded preferences with the fields client_lib expects."""

    def __init__(self) -> None:
        self._global_dir = _default_global_dir()
        self.ssl_verification: bool = True
        self.proxy_which: str = "SYSTEM"
        self.proxy_address: str = ""
        self.trusted_ca_certs: str = ""
        self._api_key: str = os.environ.get("API_KEY", "")
        self.resolution: str = "ORIGINAL"
        self.blender_exe: str = ""
        self.blender_version_cache: dict[str, str] = {}
        self.bookmarks: set[str] = set()
        self.show_on_start: bool = False
        self.thumbnail_size: int = THUMBNAIL_SIZE_DEFAULT
        # Asset-bar Filters panel state, keyed like ``FBlendkitSearchFilters`` (snake_case).
        self.search_filters: dict[str, Any] = {}
        self._send_usage_data = True
        self._loaded = False

    # ── Global dir ───────────────────────────────────────────

    def global_dir_resolved(self) -> str:
        """Absolute, guaranteed-to-exist global data directory."""
        self._load()
        os.makedirs(self._global_dir, exist_ok=True)
        return self._global_dir

    @property
    def global_dir(self) -> str:
        self._load()
        return self._global_dir

    @global_dir.setter
    def global_dir(self, value: str) -> None:
        self._global_dir = os.path.abspath(value) if value else _default_global_dir()

    # ── API key ───────────────────────────────────────────────────────────────

    def _prefs_file(self) -> str:
        return os.path.join(self._global_dir, "bk_unreal_prefs.json")

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            with open(self._prefs_file(), encoding="utf-8") as fh:
                data: dict[str, Any] = json.load(fh)
        except (OSError, ValueError):
            return
        self._api_key = self._api_key or data.get("api_key", "")
        self.ssl_verification = bool(data.get("ssl_verification", self.ssl_verification))
        self.proxy_which = str(data.get("proxy_which", self.proxy_which) or "SYSTEM").upper()
        self.proxy_address = str(data.get("proxy_address", self.proxy_address) or "")
        self.trusted_ca_certs = str(data.get("trusted_ca_certs", self.trusted_ca_certs) or "")
        self.resolution = str(data.get("resolution", self.resolution))
        self.blender_exe = str(data.get("blender_exe", self.blender_exe))
        send_usage_data = data.get("send_usage_data")
        if isinstance(send_usage_data, bool):
            self._send_usage_data = send_usage_data
        cache = data.get("blender_version_cache")
        if isinstance(cache, dict):
            self.blender_version_cache = {str(k): str(v) for k, v in cache.items()}
        self.show_on_start = bool(data.get("show_on_start", self.show_on_start))
        self.thumbnail_size = clamp_thumbnail_size(data.get("thumbnail_size", self.thumbnail_size))
        filters = data.get("search_filters")
        if isinstance(filters, dict):
            self.search_filters = dict(filters)
        marks = data.get("bookmarks")
        if isinstance(marks, list):
            self.bookmarks = {str(m) for m in marks}
        stored_dir = data.get("global_dir", "")
        if stored_dir:
            self._global_dir = os.path.abspath(stored_dir)

    @property
    def api_key(self) -> str:
        self._load()
        return self._api_key

    @api_key.setter
    def api_key(self, value: str) -> None:
        self._api_key = value or ""

    @property
    def send_usage_data(self) -> bool:
        """Return the Client's shared usage-data preference."""
        self._load()
        return self._send_usage_data

    @send_usage_data.setter
    def send_usage_data(self, value: bool) -> None:
        self._load()
        self._send_usage_data = value

    def save(self) -> None:
        """Persist the mutable prefs to the global dir (best-effort)."""
        try:
            os.makedirs(self._global_dir, exist_ok=True)
            with open(self._prefs_file(), "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "api_key": self._api_key,
                        "ssl_verification": self.ssl_verification,
                        "proxy_which": self.proxy_which,
                        "proxy_address": self.proxy_address,
                        "trusted_ca_certs": self.trusted_ca_certs,
                        "resolution": self.resolution,
                        "blender_exe": self.blender_exe,
                        "send_usage_data": self._send_usage_data,
                        "blender_version_cache": self.blender_version_cache,
                        "bookmarks": sorted(self.bookmarks),
                        "show_on_start": self.show_on_start,
                        "thumbnail_size": self.thumbnail_size,
                        "search_filters": self.search_filters,
                        "global_dir": self._global_dir,
                    },
                    fh,
                )
        except OSError:
            log.exception("Could not save preferences")


prefs = Prefs()
"""Process-wide singleton, imported as ``from ..core.prefs import prefs``."""
