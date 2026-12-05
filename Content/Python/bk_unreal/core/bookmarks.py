"""Bookmarks for the Blendkit Unreal plugin, synced with the Blendkit account.

Logged in, bookmarks are the account's (shared with Blender and Maya): a toggle
sends a ``bookmarks`` rating through the Client and the full list is loaded
with ``ratings/get_bookmarks`` after login. Logged out, bookmarks are kept
locally in the prefs JSON, as before.

Bookmark ratings are keyed by the asset version ``id``; the asset bar keys its
tiles by ``assetBaseId``, so both ids are tracked for every bookmarked asset.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from . import client_lib
from .prefs import prefs

log = logging.getLogger(__name__)

_lock = threading.Lock()
_account_ids: set[str] = set()
_listeners: list[Callable[[], None]] = []


def _logged_in_key() -> str:
    try:
        from . import auth

        return auth.get_api_key() if auth.is_logged_in() else ""
    except Exception:
        return ""


def add_listener(cb: Callable[[], None]) -> None:
    """Call *cb* (on the report-poll thread) when the account's bookmarks load."""
    if cb not in _listeners:
        _listeners.append(cb)


def remove_listener(cb: Callable[[], None]) -> None:
    if cb in _listeners:
        _listeners.remove(cb)


def is_bookmarked(asset_id: str, *alt_ids: str) -> bool:
    """Return ``True`` when *asset_id* (or one of *alt_ids*) is bookmarked."""
    ids = {i for i in (asset_id, *alt_ids) if i}
    if not ids:
        return False
    if _logged_in_key():
        with _lock:
            return bool(ids & _account_ids)
    return bool(ids & prefs.bookmarks)


def toggle(asset_id: str, asset: dict[str, Any] | None = None) -> bool:
    """Add or remove a bookmark; return the new state.

    Args:
        asset_id: The asset bar's id for the asset (its ``assetBaseId``).
        asset: The asset's search data; its version ``id`` is sent to the account.

    Returns:
        ``True`` when the asset is now bookmarked.
    """
    if not asset_id:
        return False
    version_id = str((asset or {}).get("id") or "")
    api_key = _logged_in_key()
    if api_key and version_id:
        with _lock:
            marked = not bool({asset_id, version_id} & _account_ids)
            if marked:
                _account_ids.update((asset_id, version_id))
            else:
                _account_ids.difference_update((asset_id, version_id))
        try:
            client_lib.send_rating(version_id, "bookmarks", 1 if marked else 0, api_key)
        except Exception as exc:
            log.warning("Could not update the Blendkit bookmark: %s", exc)
        return marked
    if asset_id in prefs.bookmarks:
        prefs.bookmarks.discard(asset_id)
        marked = False
    else:
        prefs.bookmarks.add(asset_id)
        marked = True
    prefs.save()
    return marked


def refresh() -> None:
    """Load the account's bookmarks through the Client (no-op when logged out)."""
    api_key = _logged_in_key()
    if not api_key:
        return
    try:
        client_lib.ensure_running()
        client_lib.get_bookmarks(api_key)
    except Exception as exc:
        log.debug("Could not request bookmarks: %s", exc)


def on_bookmarks_task(task: dict[str, Any]) -> None:
    """Store the account's bookmarks from a ``ratings/get_bookmarks`` task."""
    if task.get("status") != "finished":
        return
    result = task.get("result")
    rows = result.get("results") if isinstance(result, dict) else None
    ids: set[str] = set()
    for asset in rows or []:
        if isinstance(asset, dict):
            ids.update(str(asset[key]) for key in ("id", "assetBaseId") if asset.get(key))
    with _lock:
        _account_ids.clear()
        _account_ids.update(ids)
    for cb in tuple(_listeners):
        try:
            cb()
        except Exception:
            log.exception("Bookmarks listener raised")


def clear() -> None:
    """Forget the account's bookmarks (called on logout)."""
    with _lock:
        _account_ids.clear()


client_lib.add_task_listener("ratings/get_bookmarks", on_bookmarks_task)
