"""Glue between the native Slate asset bar and the Blendkit Python core.

The Slate widget (``SBlendkitAssetBar``) and the ``UBlendkitBridge`` UObject live
in the C++ ``BlendkitViewport`` module. This module binds the bridge's delegates
and drives them with the engine-agnostic core
(:mod:`bk_unreal.core.search`, ``client_lib``, ``placement``, ``bookmarks``):

    Slate ─▶ bridge delegate ─▶ (here) ─▶ core  (search / drag / bookmark)
    core  ─▶ background callback ─▶ (here, marshaled to game thread) ─▶ bridge ─▶ Slate

``unreal`` and ``UBlendkitBridge`` are game-thread only, but ``client_lib``
callbacks arrive on background threads, so everything that touches the bridge is
hopped onto Slate's post-tick via :func:`_run_on_game_thread`.
"""

from __future__ import annotations

import logging
import os
import urllib.parse
from typing import Any

from ..core import bookmarks as bk_bookmarks
from ..core import client_lib, editor_thread, placement
from ..core import search as bk_search
from ..core.prefs import prefs

log = logging.getLogger(__name__)

_WEB_DETAIL = "https://www.blendkit.com/asset-gallery-detail/{slug}/"

# Module state (all mutated on the game thread only).
_installed = False
_tempdir = ""
_assets: dict[str, dict[str, Any]] = {}
_asset_type = "model"
_search_text = ""
_search_order = ""
_search_filters: dict[str, Any] = {}
_next_url = ""
_loading = False
_active_generation = 0
_bridge_ref: Any = None
_bound_delegates: list[tuple[Any, Any]] = []

# ── game-thread marshaling ────────────────────────────────────────────────────


def _run_on_game_thread(func) -> None:
    """Queue *func* to run on the next Slate post-tick (the game thread)."""
    if _installed:
        editor_thread.run_on_editor_thread(func)


# ── helpers ───────────────────────────────────────────────────────────────────


def _bridge():
    global _bridge_ref
    if _bridge_ref is not None:
        return _bridge_ref
    try:
        import unreal

        _bridge_ref = unreal.BlendkitBridge.get()
        return _bridge_ref
    except Exception:
        return None


def _thumb_for(asset: dict[str, Any]) -> str:
    """Return a decoded-friendly thumbnail path for *asset*, or ''.

    Prefers non-webp images (png/jpg) because Slate's ImageWrapper cannot decode
    webp on every engine build; falls back to whatever the client downloaded.
    """
    candidates: list[str] = []
    for key in (
        "thumbnailMiddleUrl",
        "thumbnailSmallUrl",
        "thumbnailMiddleUrlWebp",
        "thumbnailSmallUrlWebp",
    ):
        url = asset.get(key) or ""
        if not url:
            continue
        raw = url.rsplit("/", 1)[-1].split("?", 1)[0]
        if not raw:
            continue
        candidates.append(raw)
        quoted = urllib.parse.quote(raw, safe="")
        if quoted != raw:
            candidates.append(quoted)
    for name in candidates:
        path = os.path.join(_tempdir, name)
        if os.path.isfile(path):
            return path

    asset_id = str(asset.get("assetBaseId") or asset.get("id") or "")
    return client_lib.get_thumbnail_path(asset_id) or ""


def _make_item(asset: dict[str, Any]):
    import unreal

    asset_id = str(asset.get("assetBaseId") or asset.get("id") or "")
    author = asset.get("author") or {}
    if not isinstance(author, dict):
        author = {}
    author_name = str(author.get("fullName") or asset.get("authorUsername") or "")
    author_id = str(author.get("id") or "")

    is_free = bool(asset.get("isFree", False))
    price_val = asset.get("priceExVatFormatted") or asset.get("price")
    price_str = "FREE" if is_free else (str(price_val) if price_val else "")

    rat_avg = asset.get("ratingsAverage") or {}
    avg_q = rat_avg.get("quality") if isinstance(rat_avg, dict) else rat_avg
    rat_cnt = asset.get("ratingsCount") or {}
    cnt_q = rat_cnt.get("quality") if isinstance(rat_cnt, dict) else rat_cnt
    try:
        rating_str = f"{float(avg_q):.1f} ({cnt_q or 0})" if avg_q else ""
    except (ValueError, TypeError):
        rating_str = ""

    tags = ", ".join(str(t) for t in (asset.get("tags") or [])[:15])

    return unreal.BlendkitAssetItem(
        asset_id=asset_id,
        name=str(asset.get("name") or ""),
        asset_type=str(asset.get("assetType") or _asset_type),
        can_download=bool(asset.get("canDownload", True)),
        bookmarked=bk_bookmarks.is_bookmarked(asset_id, str(asset.get("id") or "")),
        thumbnail_path=_thumb_for(asset),
        description=str(asset.get("description") or ""),
        author_name=author_name,
        author_id=author_id,
        license=str(asset.get("license") or ""),
        price=price_str,
        rating=rating_str,
        download_count=str(asset.get("downloadCount") or ""),
        tags=tags,
    )


def _push_results() -> None:
    """Push the accumulated result set to the bridge (game thread only)."""
    bridge = _bridge()
    if bridge is None:
        return
    bridge.set_results([_make_item(a) for a in _assets.values()])
    suffix = " — loading more…" if _loading else ""
    bridge.set_status(f"{len(_assets)} results{suffix}")


def _apply_page(assets: list[dict[str, Any]], next_url: str, *, replace: bool) -> None:
    """Merge a search page into the model and refresh the grid (game thread)."""
    global _next_url, _loading
    if replace:
        _assets.clear()
    for asset in assets:
        asset_id = str(asset.get("assetBaseId") or asset.get("id") or "")
        if asset_id and asset_id not in _assets:
            _assets[asset_id] = asset
    _next_url = next_url or ""
    _loading = False
    _push_results()


def _run_query(query: dict[str, Any], *, replace: bool, failed_msg: str) -> None:
    """Dispatch a search query; callbacks marshal back to the game thread."""
    generation = _active_generation

    def _on_task(task: dict[str, Any]) -> None:
        # Runs on the report-poll thread — marshal before touching the bridge.
        if generation != _active_generation:
            return
        status = task.get("status", "")
        if status == "error":

            def _err() -> None:
                global _loading
                if generation != _active_generation:
                    return
                _loading = False
                bridge = _bridge()
                if bridge is not None:
                    bridge.set_status(task.get("message") or "Search failed")

            _run_on_game_thread(_err)
            return
        if status != "finished":
            return
        result = task.get("result") or {}
        assets = result.get("results") or task.get("results") or []
        next_url = result.get("next") or ""

        def _apply() -> None:
            if generation != _active_generation:
                return
            _apply_page(assets, next_url, replace=replace)

        _run_on_game_thread(_apply)

    def _on_failed() -> None:
        def _fail() -> None:
            global _loading
            if generation != _active_generation:
                return
            _loading = False
            bridge = _bridge()
            if bridge is not None and failed_msg:
                bridge.set_status(failed_msg)

        _run_on_game_thread(_fail)

    client_lib.asset_search_async(query, _tempdir, _on_task, on_failed=_on_failed)


def _read_filters(bridge: Any) -> dict[str, Any]:
    """Filters-panel state from the bridge as a plain dict (prefs on failure)."""
    struct = getattr(bridge, "search_filters", None)
    if struct is None:
        return bk_search.normalize_filters(prefs.search_filters)
    return bk_search.normalize_filters({key: getattr(struct, key, None) for key in bk_search.FILTER_DEFAULTS})


def _seed_filters(bridge: Any) -> None:
    """Restore the saved Filters-panel state into the bridge before Slate builds the panel."""
    try:
        import unreal

        bridge.search_filters = unreal.BlendkitSearchFilters(**bk_search.normalize_filters(prefs.search_filters))
    except Exception:
        log.debug("native asset bar: could not seed search filters", exc_info=True)


def _filter_params(asset_type: str, filters: dict[str, Any]) -> dict[str, Any]:
    user_id = None
    if filters.get("my_assets_only"):
        try:
            from ..core import auth

            user_id = auth.get_user_id()
        except Exception:
            log.debug("native asset bar: user id unavailable for My assets only", exc_info=True)
    return bk_search.filter_params(filters, asset_type, user_id)


# ── bridge delegate handlers ──────────────────────────────────────────────────


def _on_search(query_text: str, asset_type: str) -> None:
    """Slate requested a search (already on the game thread)."""
    global _asset_type, _search_text, _search_order, _search_filters, _next_url, _loading, _active_generation
    _active_generation += 1
    _asset_type = asset_type or "model"
    _search_text = query_text or ""
    _assets.clear()
    _next_url = ""
    _loading = True
    client_lib.clear_thumbnail_cache()

    bridge = _bridge()
    _search_order = getattr(bridge, "search_order", "") or ""
    filters = _read_filters(bridge)
    if filters != bk_search.normalize_filters(prefs.search_filters):
        prefs.search_filters = filters
        prefs.save()
    _search_filters = _filter_params(_asset_type, filters)
    if bridge is not None:
        bridge.set_status("Searching…")

    query = bk_search.build_query(
        asset_type=_asset_type,
        search_text=_search_text,
        extra={"order": _search_order, "filters": _search_filters},
    )
    _run_query(
        query,
        replace=True,
        failed_msg="Blendkit client not available. Build it with `python dev.py build`.",
    )


def _on_load_more() -> None:
    """Grid scrolled near the end — fetch the next page (game thread)."""
    global _loading
    if _loading or not _next_url:
        return
    _loading = True
    query = bk_search.build_query(
        asset_type=_asset_type,
        search_text=_search_text,
        extra={"order": _search_order, "filters": _search_filters},
    )
    query["next"] = _next_url
    _run_query(query, replace=False, failed_msg="")


def _on_thumbnail(asset_id: str, path: str) -> None:
    """Client downloaded a thumbnail (report-poll thread)."""
    _run_on_game_thread(lambda: _bridge() and _bridge().set_thumbnail(asset_id, path))


def _on_drag(asset_id: str) -> None:
    """Slate tile drag crossed the threshold (game thread)."""
    asset = _assets.get(asset_id)
    if asset is None:
        return
    thumb = _thumb_for(asset)
    try:
        placement.start_drag(asset, thumb)
    except Exception:
        log.debug("native asset bar: start_drag failed", exc_info=True)


def _on_activated(asset_id: str) -> None:
    """Double-click / "Open on website" (game thread)."""
    import webbrowser

    asset = _assets.get(asset_id)
    if asset is None:
        return
    slug = asset.get("slug") or asset.get("assetBaseId") or asset_id
    try:
        webbrowser.open(_WEB_DETAIL.format(slug=slug))
    except Exception:
        log.debug("native asset bar: open website failed", exc_info=True)


def _on_bookmarks_loaded() -> None:
    """The account's bookmarks arrived (report-poll thread): refresh the stars."""
    _run_on_game_thread(lambda: _assets and _push_results())


def _on_login_changed() -> None:
    """Login or logout (report-poll thread): load the account's bookmarks."""
    bk_bookmarks.refresh()
    _run_on_game_thread(lambda: _assets and _push_results())


def _on_bookmark_toggled(asset_id: str) -> None:
    """Bookmark badge / context menu toggle (game thread)."""
    bk_bookmarks.toggle(asset_id, _assets.get(asset_id))
    # Re-push current results so the star reflects the new state.
    _push_results()


# ── public entry point ────────────────────────────────────────────────────────


def install() -> None:
    """Install native asset-bar bindings once on the editor thread."""
    global _installed, _tempdir, _bridge_ref, _bound_delegates

    bridge = _bridge()
    if bridge is None:
        log.error("Cannot open native asset bar: BlendkitBridge is unavailable.")
        return

    if not _installed:
        import tempfile

        _tempdir = tempfile.mkdtemp(prefix="bk_unreal_native_")
        editor_thread.install()
        _seed_filters(bridge)
        _bound_delegates = [
            (bridge.on_search_requested, _on_search),
            (bridge.on_asset_drag_started, _on_drag),
            (bridge.on_asset_activated, _on_activated),
            (bridge.on_bookmark_toggled, _on_bookmark_toggled),
            (bridge.on_load_more_requested, _on_load_more),
        ]
        for delegate, callback in _bound_delegates:
            delegate.add_callable(callback)
        client_lib.register_thumbnail_callback(_on_thumbnail)
        bk_bookmarks.add_listener(_on_bookmarks_loaded)
        try:
            from ..core import auth

            auth.add_login_listener(_on_login_changed)
        except Exception:
            log.debug("native asset bar: login listener unavailable", exc_info=True)
        bk_bookmarks.refresh()
        _installed = True


def open_native_asset_bar() -> None:
    """Open or focus the native asset browser."""
    install()
    client_lib.warm_up(force=True)
    bridge = _bridge()
    if bridge is not None:
        bridge.open_tab()
    if not _assets:
        _on_search("", _asset_type or "model")


def shutdown() -> None:
    """Unbind native asset events and stop delivering thumbnail callbacks."""
    global _installed, _loading, _next_url, _active_generation, _bridge_ref, _bound_delegates
    if not _installed:
        return
    _installed = False
    _active_generation += 1
    for delegate, callback in _bound_delegates:
        try:
            delegate.remove_callable(callback)
        except Exception:
            pass
    _bound_delegates.clear()
    _bridge_ref = None
    client_lib.register_thumbnail_callback(None)
    bk_bookmarks.remove_listener(_on_bookmarks_loaded)
    try:
        from ..core import auth

        auth.remove_login_listener(_on_login_changed)
    except Exception:
        pass
    _assets.clear()
    _loading = False
    _next_url = ""
