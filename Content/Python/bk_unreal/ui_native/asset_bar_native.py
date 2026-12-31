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
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from ..core import asset_collections as bk_collections
from ..core import bookmarks as bk_bookmarks
from ..core import client_lib, download, editor_thread, placement
from ..core import collection_membership as bk_membership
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
# Collections tab: True while the grid lists collections (not assets).
_listing = False
# Collection uuid -> downloaded cover path.
_covers: dict[str, str] = {}
_cover_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="bk_unreal-collection-cover")
# One worker, so changes reach the server in the order they were made.
_membership_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bk_unreal-membership")
_membership_jobs = 0

PLACEABLE_TYPES = ("model", "material", "scene", "hdr", "printable")
"""Asset types an open collection's assets are searched in (the asset bar's tabs)."""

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


def _make_collection_item(collection: dict[str, Any]):
    import unreal

    uuid = collection["id"]
    return unreal.BlendkitAssetItem(
        asset_id=uuid,
        name=collection["name"],
        asset_type=bk_collections.ASSET_TYPE,
        can_download=True,
        bookmarked=False,
        thumbnail_path=_covers.get(uuid, ""),
        description=bk_collections.tooltip(collection),
        author_name="",  # owner is in the tooltip; "More by" would search collections
        author_id="",
        license="",
        price=bk_collections.price_label(collection),
        rating="",
        download_count="",
        tags="",
        item_count=int(collection.get("itemCount") or 0),
    )


def _make_item(asset: dict[str, Any]):
    import unreal

    if asset.get("assetType") == bk_collections.ASSET_TYPE:
        return _make_collection_item(asset)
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
        can_download=not download.access_denied_reason(asset),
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
    if _listing:
        bridge.set_status(f"{len(_assets)} collections{suffix}" if _assets else "No collections found.")
    elif not _assets and _asset_type == ",".join(PLACEABLE_TYPES) and not _search_text:
        bridge.set_status("This collection has no assets that can be used in Unreal.")
    else:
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
    if _listing:
        for asset in assets:
            uuid = asset.get("id", "")
            if uuid and uuid not in _covers:
                _cover_pool.submit(_fetch_cover, uuid, _active_generation)


def _fetch_cover(uuid: str, generation: int) -> None:
    """Worker thread: download a collection cover, then show it on its tile."""
    if generation != _active_generation:
        return  # the user moved on; skip the download
    try:
        from ..core import auth

        path = bk_collections.fetch_cover(uuid, _covers_dir(), PLACEABLE_TYPES, auth.get_api_key())
    except Exception as exc:
        log.warning("native asset bar: collection cover failed for %s: %s", uuid, exc)
        return
    if not path:
        return

    def _show() -> None:
        _covers[uuid] = path
        bridge = _bridge()
        if bridge is not None:
            bridge.set_thumbnail(uuid, path)

    _run_on_game_thread(_show)


def _covers_dir() -> str:
    return os.path.join(prefs.global_dir_resolved(), "collection_search")


def _list_collections(url: str, *, replace: bool) -> None:
    """Fetch a page of collections on a worker thread (game thread caller)."""
    import threading

    from ..core import auth

    generation = _active_generation
    api_key = auth.get_api_key()

    def _worker() -> None:
        try:
            results, _total, next_url = bk_collections.fetch_listing(url, api_key)
        except Exception as exc:
            log.warning("native asset bar: listing collections failed: %s", exc)
            message = str(exc)

            def _fail() -> None:
                global _loading
                if generation != _active_generation:
                    return
                _loading = False
                bridge = _bridge()
                if bridge is not None:
                    bridge.set_status(f"Could not load collections: {message}")

            _run_on_game_thread(_fail)
            return

        def _apply() -> None:
            if generation == _active_generation:
                _apply_page(results, next_url, replace=replace)

        _run_on_game_thread(_apply)

    threading.Thread(target=_worker, name="bk_unreal-collections", daemon=True).start()


def _start_collections(bridge: Any, filters: dict[str, Any]) -> bool:
    """Handle a search on the Collections tab; False when it searches assets.

    Without an open collection the tab lists collections: all of them, the
    user's own ("My assets only") or bookmarked ones ("Bookmarked only").
    """
    global _listing, _loading
    _listing = not (getattr(bridge, "open_collection_id", "") if bridge is not None else "")
    if not _listing:
        return False
    scope = "bookmarked" if filters.get("bookmarked_only") else "mine" if filters.get("my_assets_only") else "all"
    from ..core import auth

    if scope != "all" and not auth.is_logged_in():
        _loading = False
        _push_results()
        if bridge is not None:
            bridge.set_status("Log in to see your collections.")
        return True
    if bridge is not None:
        bridge.set_status("Loading collections…")
    _list_collections(bk_collections.list_url(scope, _search_text), replace=True)
    return True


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
    global _asset_type, _search_text, _search_order, _search_filters, _next_url, _loading, _active_generation, _listing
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
    if _asset_type == bk_collections.ASSET_TYPE:
        if _start_collections(bridge, filters):
            return
        # An open collection: search its assets of every type Unreal can place.
        _asset_type = ",".join(PLACEABLE_TYPES)
        _search_filters = _filter_params(_asset_type, filters)
        _search_filters.update(bk_collections.search_filters(bridge.open_collection_id))
    else:
        _listing = False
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
    if _listing:
        _list_collections(bk_collections.page_url(_next_url), replace=False)
        return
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


def _explain_denied_access(asset: dict[str, Any]) -> bool:
    """Tell the user why *asset* cannot be placed; ``False`` when it can (game thread)."""
    reason = download.access_denied_reason(asset)
    if not reason:
        return False
    log.info("Placement of %s blocked: %s", asset.get("name", "?"), reason)
    # A modal dialog must not open inside the tile's own mouse event.
    _run_on_game_thread(lambda: download.show_dialog("Asset access", reason))
    return True


def _on_drag(asset_id: str) -> None:
    """Slate tile drag crossed the threshold (game thread)."""
    asset = _assets.get(asset_id)
    if asset is None or _explain_denied_access(asset):
        return
    thumb = _thumb_for(asset)
    try:
        placement.start_drag(asset, thumb)
    except Exception:
        log.debug("native asset bar: start_drag failed", exc_info=True)


def _on_clicked(asset_id: str) -> None:
    """Plain click on an asset tile: place it at the world origin (game thread)."""
    asset = _assets.get(asset_id)
    if asset is None or asset.get("assetType") == bk_collections.ASSET_TYPE:
        return
    if _explain_denied_access(asset):
        return
    try:
        placement.place_at_origin(asset)
    except Exception:
        log.exception("native asset bar: placing %s at the origin failed", asset_id)


def _on_activated(asset_id: str) -> None:
    """Double-click / "Open on website" (game thread)."""
    import webbrowser

    asset = _assets.get(asset_id)
    if asset is None:
        return
    if asset.get("assetType") == bk_collections.ASSET_TYPE:
        webbrowser.open(bk_collections.page_on_website(asset_id))
        return
    slug = asset.get("slug") or asset.get("assetBaseId") or asset_id
    try:
        webbrowser.open(_WEB_DETAIL.format(slug=slug))
    except Exception:
        log.debug("native asset bar: open website failed", exc_info=True)


def _on_bookmarks_loaded() -> None:
    """The account's bookmarks arrived (report-poll thread): refresh the badges."""
    _run_on_game_thread(lambda: _assets and _push_results())


def _reload_results() -> None:
    """Search again: what can be downloaded depends on the account (game thread)."""
    if not _assets and not _loading:
        return
    in_collections = _listing or _asset_type == ",".join(PLACEABLE_TYPES)
    _on_search(_search_text, bk_collections.ASSET_TYPE if in_collections else _asset_type)


def _on_login_changed() -> None:
    """Login or logout (report-poll thread): load the account's bookmarks and results."""
    bk_bookmarks.refresh()
    _run_on_game_thread(_reload_results)


def _on_bookmark_toggled(asset_id: str) -> None:
    """Bookmark badge / context menu toggle (game thread)."""
    bk_bookmarks.toggle(asset_id, _assets.get(asset_id))
    # Re-push current results so the badge reflects the new state.
    _push_results()


# ── adding assets to the user's collections ───────────────────────────────────


def _membership_job(asset_id: str, change: Callable[[str], str] | None = None) -> None:
    """Run *change* on the worker thread, then show the user's collections.

    Args:
        asset_id: Asset the checklist is for.
        change: Called with the API key; returns the message to show.
    """
    global _membership_jobs
    from ..core import auth

    if not auth.is_logged_in():
        _show_collections(asset_id, [], "Log in to add assets to collections.")
        return
    api_key = auth.get_api_key()
    _membership_jobs += 1

    def _worker() -> None:
        entries: list[dict[str, Any]] = []
        message = ""
        try:
            if change is not None:
                message = change(api_key)
        except bk_membership.CollectionError as exc:
            message = str(exc)
        try:
            entries = bk_membership.load(asset_id, api_key)
            if not entries and not message:
                message = "You have no collections yet."
        except bk_membership.CollectionError as exc:
            message = message or str(exc)

        def _apply() -> None:
            global _membership_jobs
            _membership_jobs -= 1
            if not _membership_jobs:  # else a later change is not in the list yet
                _show_collections(asset_id, entries, message)

        _run_on_game_thread(_apply)

    _membership_pool.submit(_worker)


def _show_collections(asset_id: str, entries: list[dict[str, Any]], message: str) -> None:
    import unreal

    bridge = _bridge()
    if bridge is None:
        return
    items = [
        unreal.BlendkitCollectionEntry(
            collection_id=entry["id"], title=entry["title"], item_count=entry["count"], contains=entry["contains"]
        )
        for entry in entries
    ]
    bridge.set_collections(asset_id, items, message)


def _on_collections_requested(asset_id: str) -> None:
    """The card or the checklist of an asset opened (game thread)."""
    from ..core import auth

    if not _membership_jobs and auth.is_logged_in():
        known = bk_membership.cached(asset_id, auth.get_api_key())
        if known:  # show it at once, then bring it up to date
            _show_collections(asset_id, known, "")
    _membership_job(asset_id)


def _on_collection_toggled(asset_id: str, collection_id: str, wanted: bool) -> None:
    """A collection was ticked or unticked (game thread)."""

    def _change(api_key: str) -> str:
        bk_membership.set_in_collection(collection_id, asset_id, wanted, api_key)
        return "Added to the collection" if wanted else "Removed from the collection"

    _membership_job(asset_id, _change)


def _on_collection_create(asset_id: str, title: str) -> None:
    """The user named a new collection for the asset (game thread)."""

    def _change(api_key: str) -> str:
        bk_membership.create(title, asset_id, api_key)
        return f"Added to {title}"

    _membership_job(asset_id, _change)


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
            (bridge.on_asset_clicked, _on_clicked),
            (bridge.on_bookmark_toggled, _on_bookmark_toggled),
            (bridge.on_collections_requested, _on_collections_requested),
            (bridge.on_collection_toggled, _on_collection_toggled),
            (bridge.on_collection_create_requested, _on_collection_create),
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
    global _installed, _loading, _next_url, _active_generation, _bridge_ref, _bound_delegates, _membership_jobs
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
    _membership_jobs = 0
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
