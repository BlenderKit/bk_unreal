"""Headless tests for native Slate settings actions."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest
from bk_unreal.core.prefs import Prefs
from bk_unreal.ui_native import settings


class Delegate:
    """Minimal reflected delegate stand-in."""

    def __init__(self):
        self.callbacks = []

    def add_callable(self, callback):
        self.callbacks.append(callback)

    def remove_callable(self, callback):
        self.callbacks.remove(callback)


@pytest.fixture
def native_settings(monkeypatch, tmp_path):
    """Provide an isolated bridge, preferences and editor callback queue."""
    snapshots = []
    queue = []
    bridge = SimpleNamespace(
        set_settings=snapshots.append,
        open_settings_tab=lambda: None,
        **{
            name: Delegate()
            for name in (
                "on_settings_requested",
                "on_settings_saved",
                "on_login_requested",
                "on_logout_requested",
                "on_manual_key_requested",
                "on_blender_detect_requested",
            )
        },
    )
    monkeypatch.setitem(
        sys.modules,
        "unreal",
        SimpleNamespace(BlendkitBridge=SimpleNamespace(get=lambda: bridge), BlendkitSettings=SimpleNamespace),
    )
    preferences = Prefs()
    preferences._loaded = True
    preferences.global_dir = str(tmp_path)
    monkeypatch.setattr(settings, "prefs", preferences)
    monkeypatch.setattr(settings, "_installed", False)
    monkeypatch.setattr(settings, "_state", {})
    monkeypatch.setattr(settings.editor_thread, "run_on_editor_thread", queue.append)
    monkeypatch.setattr(settings.auth, "is_logged_in", lambda: False)
    monkeypatch.setattr(settings.auth, "add_login_listener", lambda callback: None)
    monkeypatch.setattr(settings.auth, "remove_login_listener", lambda callback: None)
    detect_blender = settings._on_detect_blender
    monkeypatch.setattr(settings, "_on_detect_blender", lambda path: None)
    settings.install()
    yield SimpleNamespace(
        bridge=bridge, snapshots=snapshots, queue=queue, prefs=preferences, detect_blender=detect_blender
    )
    settings.shutdown()


def test_native_settings_lifecycle(native_settings):
    """Bind each native event once and remove bindings during shutdown."""
    settings.install()
    assert len(native_settings.bridge.on_login_requested.callbacks) == 1
    assert native_settings.snapshots[-1].account_status == "Not logged in"
    settings.shutdown()
    assert native_settings.bridge.on_login_requested.callbacks == []


def _saved(native_settings, **overrides):
    values = {
        "global_dir": native_settings.prefs.global_dir,
        "blender_executable": "",
        "resolution": "ORIGINAL",
        "verify_ssl": True,
        "proxy_which": "SYSTEM",
        "proxy_address": "",
        "trusted_ca_certs": "",
        "send_usage_data": True,
        "show_on_start": False,
        "thumbnail_size": 128,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_native_settings_save(native_settings):
    """Persist the same preferences without a Qt dialog."""
    settings._on_settings_saved(_saved(native_settings, resolution="2048"))
    assert native_settings.prefs.resolution == "2048"
    assert native_settings.snapshots[-1].message == "Settings saved."


def test_native_settings_save_parity_fields(native_settings):
    """Persist the networking, usage-data and startup settings the Maya plugin offers."""
    settings._on_settings_saved(
        _saved(
            native_settings,
            verify_ssl=False,
            proxy_which="custom",
            proxy_address=" http://proxy:8080 ",
            trusted_ca_certs="C:/certs.pem",
            send_usage_data=False,
            show_on_start=True,
        )
    )
    prefs = native_settings.prefs
    assert (prefs.proxy_which, prefs.proxy_address, prefs.trusted_ca_certs) == (
        "CUSTOM",
        "http://proxy:8080",
        "C:/certs.pem",
    )
    assert prefs.ssl_verification is False
    assert prefs.send_usage_data is False
    assert prefs.show_on_start is True
    snapshot = native_settings.snapshots[-1]
    assert snapshot.proxy_which == "CUSTOM"
    assert snapshot.show_on_start is True
    assert "Restart the editor" in snapshot.message
    reloaded = Prefs()
    reloaded.global_dir = prefs.global_dir
    reloaded._load()
    assert (reloaded.proxy_which, reloaded.show_on_start) == ("CUSTOM", True)


@pytest.mark.parametrize(("entered", "saved"), [(192, 192), (8, 48), (999, 256), ("x", 128), (True, 128)])
def test_native_settings_saves_thumbnail_size(native_settings, entered, saved):
    """The asset bar thumbnail size is saved in range and published to the bridge."""
    assert native_settings.snapshots[-1].thumbnail_size == 128
    settings._on_settings_saved(_saved(native_settings, thumbnail_size=entered))
    assert native_settings.prefs.thumbnail_size == saved
    assert native_settings.snapshots[-1].thumbnail_size == saved
    reloaded = Prefs()
    reloaded.global_dir = native_settings.prefs.global_dir
    reloaded._load()
    assert reloaded.thumbnail_size == saved


def test_native_settings_rejects_custom_proxy_without_address(native_settings):
    """A custom proxy needs an address; keep the previous mode."""
    settings._on_settings_saved(_saved(native_settings, proxy_which="CUSTOM"))
    assert native_settings.prefs.proxy_which == "SYSTEM"
    assert "proxy address" in native_settings.snapshots[-1].message


def test_native_settings_rejects_invalid_resolution(native_settings):
    """Reject malformed bridge input without changing preferences."""
    settings._on_settings_saved(SimpleNamespace(resolution="bad"))
    assert native_settings.prefs.resolution == "ORIGINAL"
    assert native_settings.snapshots[-1].message == "Invalid import resolution."


def test_login_result_is_marshaled(native_settings, monkeypatch):
    """Update account state on the editor tick, not the OAuth worker."""
    pending = []
    monkeypatch.setattr(settings.auth, "login_async", pending.append)
    settings._on_login()
    settings._on_login()
    assert len(pending) == 1
    assert native_settings.snapshots[-1].login_pending
    pending[0](False)
    assert native_settings.snapshots[-1].login_pending
    native_settings.queue.pop()()
    assert not native_settings.snapshots[-1].login_pending
    assert "failed" in native_settings.snapshots[-1].message


def test_late_login_result_is_ignored(native_settings, monkeypatch):
    """Discard queued account updates when the plugin is unregistered."""
    pending = []
    monkeypatch.setattr(settings.auth, "login_async", pending.append)
    settings._on_login()
    pending[0](True)
    settings.shutdown()
    snapshots = len(native_settings.snapshots)
    native_settings.queue.pop()()
    assert len(native_settings.snapshots) == snapshots


def test_manual_key_and_logout(native_settings, monkeypatch):
    """Forward account commands without exposing credentials in bridge state."""
    applied = []
    logged_out = []
    monkeypatch.setattr(settings.auth, "set_manual_api_key", applied.append)
    monkeypatch.setattr(settings.auth, "logout", lambda: logged_out.append(True))
    settings._on_manual_key("  test-key  ")
    assert applied == ["test-key"]
    assert "test-key" not in repr(native_settings.snapshots[-1])
    settings._on_logout()
    assert logged_out == [True]


@pytest.mark.parametrize(
    ("executable", "version", "expected"),
    [
        ("", None, "No Blender found"),
        ("blender", None, "Could not read Blender version"),
        ("blender", (4, 5, 0), "too old"),
        ("blender", (5, 0, 0), "detected"),
    ],
)
def test_blender_detection_runs_off_editor_thread(native_settings, monkeypatch, executable, version, expected):
    """Defer Blender probing and deliver only its result on the editor tick."""
    workers = []
    monkeypatch.setattr(
        settings,
        "threading",
        SimpleNamespace(Thread=lambda target, **kwargs: SimpleNamespace(start=lambda: workers.append(target))),
    )
    monkeypatch.setattr(settings.blender_runner, "find_blender_executable", lambda: executable)
    monkeypatch.setattr(settings.blender_runner, "query_blender_version", lambda path: version)
    native_settings.detect_blender("")
    assert native_settings.snapshots[-1].blender_pending
    workers.pop()()
    assert native_settings.snapshots[-1].blender_pending
    native_settings.queue.pop()()
    assert not native_settings.snapshots[-1].blender_pending
    assert expected in native_settings.snapshots[-1].blender_status


def test_login_result_from_previous_registration_is_ignored(native_settings, monkeypatch):
    """Do not let an old OAuth worker change a newly registered settings tab."""
    pending = []
    monkeypatch.setattr(settings.auth, "login_async", pending.append)
    settings._on_login()
    settings.shutdown()
    settings.install()
    pending[0](True)
    assert native_settings.queue == []


def test_login_worker_reports_exceptions(monkeypatch):
    """Restore login controls when client startup fails in the OAuth worker."""

    def fail(timeout):
        raise RuntimeError("Client unavailable")

    monkeypatch.setattr(settings.auth, "login", fail)
    monkeypatch.setattr(
        settings.auth,
        "threading",
        SimpleNamespace(Thread=lambda target, **kwargs: SimpleNamespace(start=target)),
    )
    results = []
    settings.auth.login_async(results.append)
    assert results == [False]


def test_make_item_extracts_metadata(monkeypatch):
    """Ensure _make_item populates author, license, price, rating, and description."""
    from bk_unreal.ui_native import asset_bar_native

    created_items = []

    class MockItem:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)
            created_items.append(self)

    monkeypatch.setitem(sys.modules, "unreal", SimpleNamespace(BlendkitAssetItem=MockItem))

    asset = {
        "assetBaseId": "asset-123",
        "name": "Cozy Armchair",
        "assetType": "model",
        "description": "A very comfortable armchair.",
        "author": {"fullName": "Jane Doe", "id": 42},
        "isFree": True,
        "license": "CC-BY",
        "ratingsAverage": {"quality": 4.8},
        "ratingsCount": {"quality": 10},
        "downloadCount": 1500,
        "tags": ["chair", "furniture", "living room"],
    }

    item = asset_bar_native._make_item(asset)
    assert item.asset_id == "asset-123"
    assert item.name == "Cozy Armchair"
    assert item.author_name == "Jane Doe"
    assert item.author_id == "42"
    assert item.price == "FREE"
    assert item.license == "CC-BY"
    assert "4.8" in item.rating
    assert item.download_count == "1500"
    assert "furniture" in item.tags
    assert item.description == "A very comfortable armchair."


def test_native_search_preserves_order_for_pagination(monkeypatch):
    """Forward native ordering and retain it across cursor pages."""
    from bk_unreal.ui_native import asset_bar_native

    bridge = SimpleNamespace(search_order="-quality", set_status=lambda text: None)
    queries = []
    for name in ("_asset_type", "_search_text", "_search_order", "_next_url", "_loading", "_active_generation"):
        monkeypatch.setattr(asset_bar_native, name, getattr(asset_bar_native, name))
    monkeypatch.setattr(asset_bar_native, "_assets", {})
    monkeypatch.setattr(asset_bar_native, "_bridge", lambda: bridge)
    monkeypatch.setattr(asset_bar_native.client_lib, "clear_thumbnail_cache", lambda: None)
    monkeypatch.setattr(asset_bar_native, "_run_query", lambda query, **kwargs: queries.append(query))

    asset_bar_native._on_search("wood", "material")
    assert queries[-1]["order"] == "-quality"
    assert queries[-1]["query"] == "wood"
    assert queries[-1]["asset_type"] == "material"
    assert asset_bar_native._next_url == ""
    generation = asset_bar_native._active_generation

    asset_bar_native._loading = False
    asset_bar_native._next_url = "https://example.com/next"
    asset_bar_native._on_load_more()
    assert queries[-1]["order"] == "-quality"
    assert queries[-1]["next"] == "https://example.com/next"

    bridge.search_order = ""
    asset_bar_native._on_search("wood", "material")
    assert queries[-1]["order"] == ""
    assert "next" not in queries[-1]
    assert asset_bar_native._active_generation == generation + 1


def test_native_search_applies_filters(monkeypatch, tmp_path):
    """Send the Filters panel state with the search and keep it for the next page."""
    from bk_unreal.ui_native import asset_bar_native

    filters = SimpleNamespace(**asset_bar_native.bk_search.FILTER_DEFAULTS)
    filters.free_only = True
    filters.style = "LOWPOLY"
    filters.my_assets_only = True
    bridge = SimpleNamespace(search_order="", search_filters=filters, set_status=lambda text: None)
    preferences = Prefs()
    preferences._loaded = True
    preferences.global_dir = str(tmp_path)
    queries = []
    for name in ("_asset_type", "_search_text", "_search_order", "_search_filters", "_next_url", "_loading"):
        monkeypatch.setattr(asset_bar_native, name, getattr(asset_bar_native, name))
    monkeypatch.setattr(asset_bar_native, "_active_generation", 0)
    monkeypatch.setattr(asset_bar_native, "_assets", {})
    monkeypatch.setattr(asset_bar_native, "prefs", preferences)
    monkeypatch.setattr(asset_bar_native, "_bridge", lambda: bridge)
    monkeypatch.setattr(asset_bar_native.client_lib, "clear_thumbnail_cache", lambda: None)
    monkeypatch.setattr(asset_bar_native, "_run_query", lambda query, **kwargs: queries.append(query))
    from bk_unreal.core import auth

    monkeypatch.setattr(auth, "get_user_id", lambda: 77)

    asset_bar_native._on_search("", "model")
    assert queries[-1]["filters"] == {"is_free": "true", "modelStyle": "LOWPOLY", "author_id": 77}
    assert preferences.search_filters["style"] == "LOWPOLY"

    asset_bar_native._on_search("", "material")
    assert "modelStyle" not in queries[-1]["filters"]

    asset_bar_native._loading = False
    asset_bar_native._next_url = "https://example.com/next"
    asset_bar_native._on_load_more()
    assert queries[-1]["filters"]["author_id"] == 77


@pytest.mark.parametrize(
    ("asset", "expected"),
    [
        ({}, ""),
        ({"canDownload": None}, ""),
        ({"isFree": False, "canDownload": True}, ""),
        ({"isFree": False, "canDownload": False}, "Full Plan"),
        ({"isFree": False, "canDownload": 0}, "Full Plan"),
        ({"isForSale": True, "canDownload": False}, "purchased"),
        ({"isPrivate": True, "canDownload": False}, "private"),
        ({"isFree": True, "canDownload": False}, "Log in"),
    ],
)
def test_access_denied_reason(asset, expected):
    """Only an explicit refusal by the server locks an asset."""
    from bk_unreal.core import download

    reason = download.access_denied_reason(asset)
    assert expected in reason
    assert bool(reason) is bool(expected)


@pytest.mark.parametrize("can_download", [True, False])
def test_unavailable_asset_is_neither_dragged_nor_placed(monkeypatch, can_download):
    """Dragging or clicking a locked tile explains why instead of starting a placement."""
    from bk_unreal.ui_native import asset_bar_native

    placed, dialogs = [], []
    asset = {"assetBaseId": "truck", "isFree": False, "canDownload": can_download}
    monkeypatch.setattr(asset_bar_native, "_assets", {"truck": asset})
    monkeypatch.setattr(asset_bar_native, "_thumb_for", lambda asset: "")
    monkeypatch.setattr(asset_bar_native, "_run_on_game_thread", lambda func: func())
    monkeypatch.setattr(asset_bar_native.placement, "start_drag", lambda *args: placed.append("drag"))
    monkeypatch.setattr(asset_bar_native.placement, "place_at_origin", lambda *args: placed.append("click"))
    monkeypatch.setattr(asset_bar_native.download, "show_dialog", lambda title, text: dialogs.append(text))

    asset_bar_native._on_drag("truck")
    asset_bar_native._on_clicked("truck")

    assert placed == (["drag", "click"] if can_download else [])
    assert len(dialogs) == (0 if can_download else 2)


@pytest.mark.parametrize(
    ("asset_type", "listing", "expected"),
    [("model", False, "model"), ("collection", True, "collection"), (None, False, "collection")],
)
def test_login_change_reloads_results(monkeypatch, asset_type, listing, expected):
    """Permissions belong to the account, so a login or logout searches again."""
    from bk_unreal.ui_native import asset_bar_native

    searches = []
    monkeypatch.setattr(asset_bar_native, "_assets", {"truck": {}})
    monkeypatch.setattr(asset_bar_native, "_search_text", "truck")
    monkeypatch.setattr(asset_bar_native, "_listing", listing)
    monkeypatch.setattr(asset_bar_native, "_asset_type", asset_type or ",".join(asset_bar_native.PLACEABLE_TYPES))
    monkeypatch.setattr(asset_bar_native.bk_bookmarks, "refresh", lambda: None)
    monkeypatch.setattr(asset_bar_native, "_run_on_game_thread", lambda func: func())
    monkeypatch.setattr(asset_bar_native, "_on_search", lambda *args: searches.append(args))

    asset_bar_native._on_login_changed()
    assert searches == [("truck", expected)]
