"""Collections tab of the native asset bar, driven through a fake bridge."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest
from bk_unreal.core import auth
from bk_unreal.core.prefs import Prefs
from bk_unreal.ui_native import asset_bar_native

COLLECTIONS = [
    {"assetType": "collection", "id": "u1", "assetBaseId": "u1", "name": "Sofas", "itemCount": 3, "ownerName": "Ann"},
    {"assetType": "collection", "id": "u2", "assetBaseId": "u2", "name": "Lamps", "itemCount": 1},
]


class Item:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


@pytest.fixture
def native(monkeypatch, tmp_path):
    """Isolate the asset bar state; run worker threads and game-thread hops inline."""
    filters = SimpleNamespace(**asset_bar_native.bk_search.FILTER_DEFAULTS)
    results, statuses, thumbs, queries, listings = [], [], [], [], []
    bridge = SimpleNamespace(
        search_order="",
        search_filters=filters,
        open_collection_id="",
        set_status=statuses.append,
        set_results=results.append,
        set_thumbnail=lambda asset_id, path: thumbs.append((asset_id, path)),
    )
    preferences = Prefs()
    preferences._loaded = True
    preferences.global_dir = str(tmp_path)
    for name in (
        "_asset_type",
        "_search_text",
        "_search_order",
        "_search_filters",
        "_next_url",
        "_loading",
        "_listing",
    ):
        monkeypatch.setattr(asset_bar_native, name, getattr(asset_bar_native, name))
    monkeypatch.setattr(asset_bar_native, "_active_generation", 0)
    monkeypatch.setattr(asset_bar_native, "_assets", {})
    monkeypatch.setattr(asset_bar_native, "_covers", {})
    monkeypatch.setattr(asset_bar_native, "prefs", preferences)
    monkeypatch.setattr(asset_bar_native, "_bridge", lambda: bridge)
    monkeypatch.setattr(asset_bar_native, "_run_on_game_thread", lambda func: func())
    monkeypatch.setattr(asset_bar_native.client_lib, "clear_thumbnail_cache", lambda: None)
    monkeypatch.setattr(asset_bar_native, "_run_query", lambda query, **kwargs: queries.append(query))
    monkeypatch.setattr(asset_bar_native._cover_pool, "submit", lambda func, *args: func(*args))
    monkeypatch.setitem(sys.modules, "unreal", SimpleNamespace(BlendkitAssetItem=Item))
    monkeypatch.setattr(auth, "is_logged_in", lambda: False)
    monkeypatch.setattr(auth, "get_api_key", lambda: "")

    class InlineThread:
        def __init__(self, target, **kwargs):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr("threading.Thread", InlineThread)

    def fetch_listing(url, api_key=""):
        listings.append(url)
        return list(COLLECTIONS), 2, ""

    monkeypatch.setattr(asset_bar_native.bk_collections, "fetch_listing", fetch_listing)
    monkeypatch.setattr(
        asset_bar_native.bk_collections,
        "fetch_cover",
        lambda uuid, cache_dir, types, api_key: f"{cache_dir}/{uuid}.png",
    )
    return SimpleNamespace(
        bridge=bridge,
        filters=filters,
        results=results,
        statuses=statuses,
        thumbs=thumbs,
        queries=queries,
        listings=listings,
    )


def test_collections_tab_lists_collections(native):
    asset_bar_native._on_search("", "collection")

    assert native.queries == []
    assert "scope=all" in native.listings[-1]
    items = native.results[-1]
    assert [item.asset_id for item in items] == ["u1", "u2"]
    assert items[0].asset_type == "collection"
    assert items[0].name == "Sofas"
    assert items[0].item_count == 3
    assert items[0].author_name == ""
    assert "by Ann" in items[0].description
    assert native.statuses[-1] == "2 collections"
    assert [asset_id for asset_id, _ in native.thumbs] == ["u1", "u2"]


def test_open_collection_searches_its_placeable_assets(native):
    native.bridge.open_collection_id = "u1"
    asset_bar_native._on_search("red", "collection")

    query = native.queries[-1]
    assert query["asset_type"] == "model,material,scene,hdr,printable"
    assert query["filters"] == {"collection": "u1"}
    assert query["query"] == "red"
    assert not asset_bar_native._listing

    asset_bar_native._apply_page([], "", replace=True)
    assert native.statuses[-1] == "0 results"
    native.statuses.clear()
    asset_bar_native._search_text = ""
    asset_bar_native._push_results()
    assert native.statuses[-1] == "This collection has no assets that can be used in Unreal."


def test_other_tabs_ignore_the_collection_filter(native):
    native.bridge.open_collection_id = "u1"
    asset_bar_native._on_search("", "model")
    assert native.queries[-1]["asset_type"] == "model"
    assert "collection" not in native.queries[-1]["filters"]


def test_bookmarked_collections_need_login(native, monkeypatch):
    native.filters.bookmarked_only = True
    asset_bar_native._on_search("", "collection")
    assert native.listings == []
    assert native.statuses[-1] == "Log in to see your collections."

    monkeypatch.setattr(auth, "is_logged_in", lambda: True)
    asset_bar_native._on_search("", "collection")
    assert "scope=bookmarked" in native.listings[-1]


def test_collection_activation_opens_its_web_page(native, monkeypatch):
    opened = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    asset_bar_native._on_search("", "collection")
    asset_bar_native._on_activated("u1")
    assert opened == [asset_bar_native.bk_collections.page_on_website("u1")]


@pytest.fixture
def checklist(native, monkeypatch):
    """The "Add to collection" checklist; jobs run when ``run`` is called."""
    shown, jobs, calls = [], [], []
    native.bridge.set_collections = lambda asset_id, items, message: shown.append((asset_id, items, message))
    sys.modules["unreal"].BlendkitCollectionEntry = Item
    membership = asset_bar_native.bk_membership
    entries = [{"id": "c1", "title": "Ropes", "count": 2, "contains": True}]
    monkeypatch.setattr(auth, "is_logged_in", lambda: True)
    monkeypatch.setattr(asset_bar_native, "_membership_jobs", 0)
    monkeypatch.setattr(asset_bar_native._membership_pool, "submit", jobs.append)
    monkeypatch.setattr(membership, "load", lambda asset_id, api_key: entries)
    monkeypatch.setattr(membership, "set_in_collection", lambda *args: calls.append(args))
    monkeypatch.setattr(membership, "create", lambda *args: calls.append(args))
    return SimpleNamespace(shown=shown, jobs=jobs, calls=calls)


def test_checklist_shows_the_users_collections(checklist):
    asset_bar_native._on_collections_requested("a1")
    checklist.jobs.pop()()
    ((asset_id, items, message),) = checklist.shown
    assert (asset_id, message) == ("a1", "")
    assert (items[0].collection_id, items[0].title, items[0].item_count, items[0].contains) == ("c1", "Ropes", 2, True)


def test_checklist_needs_login(checklist, monkeypatch):
    monkeypatch.setattr(auth, "is_logged_in", lambda: False)
    asset_bar_native._on_collections_requested("a1")
    assert checklist.jobs == []
    assert checklist.shown == [("a1", [], "Log in to add assets to collections.")]


def test_checklist_changes_show_once_all_are_saved(checklist):
    asset_bar_native._on_collection_toggled("a1", "c1", False)
    asset_bar_native._on_collection_create("a1", "Castle")
    for job in checklist.jobs:
        job()
    assert checklist.calls == [("c1", "a1", False, ""), ("Castle", "a1", "")]
    assert [message for _, _, message in checklist.shown] == ["Added to Castle"]


def test_refused_change_shows_why(checklist, monkeypatch):
    def refuse(*args):
        raise asset_bar_native.bk_membership.CollectionError("Too many assets")

    monkeypatch.setattr(asset_bar_native.bk_membership, "set_in_collection", refuse)
    asset_bar_native._on_collection_toggled("a1", "c1", True)
    checklist.jobs.pop()()
    _, items, message = checklist.shown[-1]
    assert len(items) == 1
    assert message == "Too many assets"


def test_known_collections_show_at_once(checklist, monkeypatch):
    known = [{"id": "c1", "title": "Ropes", "count": 2, "contains": False}]
    monkeypatch.setattr(asset_bar_native.bk_membership, "cached", lambda *args: known)
    asset_bar_native._on_collections_requested("a1")
    assert [item.contains for item in checklist.shown[0][1]] == [False]
    checklist.jobs.pop()()
    assert [item.contains for item in checklist.shown[1][1]] == [True]
