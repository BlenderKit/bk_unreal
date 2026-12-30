"""Blender add-on parity: Client options, shared login, bookmarks, level assets."""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
from bk_unreal.core import auth, bookmarks, client_lib, download, editor_thread, hdri_import, prefs, scene_assets
from bk_unreal.core.prefs import Prefs

# ── Client launch and polling ─────────────────────────────────────────────────


def _launch(tmp_path, **values) -> dict[str, str]:
    p = Prefs()
    p.global_dir = str(tmp_path)
    for key, value in values.items():
        setattr(p, key, value)
    args = client_lib.launch_arguments("client.exe", "62485", p)
    return dict(zip(args[1::2], args[2::2]))


def test_launch_passes_blender_options(tmp_path) -> None:
    args = _launch(tmp_path, trusted_ca_certs="/ca.pem")
    assert args["--global_dir"] == str(tmp_path)
    assert args["--proxy_which"] == "SYSTEM"
    assert args["--proxy_address"] == ""
    assert args["--trusted_ca_certs"] == "/ca.pem"
    assert args["--ssl_context"] == "ENABLED"
    assert args["--software"] == "Unreal"


def test_launch_custom_proxy_and_disabled_ssl(tmp_path) -> None:
    args = _launch(tmp_path, proxy_which="CUSTOM", proxy_address="http://proxy:8080", ssl_verification=False)
    assert (args["--proxy_which"], args["--proxy_address"], args["--ssl_context"]) == (
        "CUSTOM",
        "http://proxy:8080",
        "DISABLED",
    )
    bad = _launch(tmp_path, proxy_which="bogus", proxy_address="http://proxy:8080")
    assert (bad["--proxy_which"], bad["--proxy_address"]) == ("SYSTEM", "")


def test_network_prefs_round_trip(tmp_path) -> None:
    p = Prefs()
    p.global_dir = str(tmp_path)
    p.proxy_which, p.proxy_address, p.trusted_ca_certs = "CUSTOM", "http://proxy:1", "/ca.pem"
    p.save()
    loaded = Prefs()
    loaded.global_dir = str(tmp_path)
    loaded._load()
    assert (loaded.proxy_which, loaded.proxy_address, loaded.trusted_ca_certs) == (
        "CUSTOM",
        "http://proxy:1",
        "/ca.pem",
    )


def test_poll_slows_when_idle() -> None:
    assert client_lib.poll_interval(0) == client_lib.ACTIVE_POLL_SECONDS
    assert client_lib.poll_interval(client_lib.IDLE_AFTER_POLLS) == client_lib.IDLE_POLL_SECONDS


def test_post_merges_report_data_and_marks_activity(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(client_lib, "_start_poller", lambda: None)
    monkeypatch.setattr(
        client_lib, "_http_request", lambda method, url, body=None, **kw: calls.append((method, url, body))
    )
    client_lib.send_rating("v1", "bookmarks", 1, "key")
    method, url, body = calls[0]
    assert method == "POST"
    assert url.endswith("/ratings/send_rating")
    assert (body["asset_id"], body["rating_type"], body["rating_value"], body["api_key"]) == (
        "v1",
        "bookmarks",
        1.0,
        "key",
    )
    assert body["software"] == "Unreal"


def test_unsubscribe_on_shutdown(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(client_lib, "_client_ready", True)
    monkeypatch.setattr(client_lib, "_process", None)
    monkeypatch.setattr(client_lib, "_http_request", lambda method, url, body=None, **kw: calls.append(url))
    client_lib.shutdown()
    assert calls and calls[0].endswith("/addons/unsubscribe")


# ── Shared login ──────────────────────────────────────────────────────────────


def _prefs_file(tmp_path, data) -> str:
    path = tmp_path / "preferences.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def test_loads_blender_login(tmp_path) -> None:
    path = _prefs_file(tmp_path, {"api_key": "a", "api_key_refresh": "r", "api_key_timeout": 2000})
    assert auth.load_blender_tokens(path, now=1000) == {"access_token": "a", "refresh_token": "r", "expires_at": 2000.0}


@pytest.mark.parametrize("data", [{"api_key": "a", "api_key_timeout": 5}, {"api_key": 3}, [1, 2]])
def test_ignores_expired_or_malformed_blender_login(tmp_path, data) -> None:
    assert auth.load_blender_tokens(_prefs_file(tmp_path, data), now=10) == {}


def test_authorize_url_and_signup() -> None:
    url = auth.authorize_url("https://www.blendkit.com/", "62485", "st", "ch", "123")
    query = parse_qs(urlsplit(url).query)
    assert query["system_id"] == ["123"]
    assert query["redirect_uri"] == ["http://localhost:62485/consumer/exchange/"]
    signup = auth.authorize_url("https://www.blendkit.com", "62485", "st", "ch", "123", signup=True)
    assert signup.startswith("https://www.blendkit.com/accounts/register/?next=")
    assert unquote(signup.split("next=", 1)[1]) == url[len("https://www.blendkit.com") :]


def test_system_id_reads_client_file(tmp_path) -> None:
    (tmp_path / "client").mkdir()
    (tmp_path / "client" / "system_id").write_text("4242\n", encoding="utf-8")
    assert auth.system_id(str(tmp_path)) == "4242"


def test_logout_broadcast_clears_session(monkeypatch) -> None:
    monkeypatch.setattr(auth, "_tokens", {"access_token": "a"})
    monkeypatch.setattr(auth.secret_store, "delete_secret", lambda name: None)
    monkeypatch.setattr(auth.secret_store, "get_secret", lambda name: "")
    monkeypatch.setattr(auth, "_import_blender_login", dict)
    listener = MagicMock()
    auth.add_login_listener(listener)
    try:
        client_lib._drain_report([{"task_type": "oauth2/logout", "status": "finished"}])
    finally:
        auth.remove_login_listener(listener)
    assert not auth.is_logged_in()
    listener.assert_called_once()


# ── Bookmarks ─────────────────────────────────────────────────────────────────


def test_account_bookmarks_sync(monkeypatch) -> None:
    sent = []
    monkeypatch.setattr(bookmarks, "_logged_in_key", lambda: "key")
    monkeypatch.setattr(bookmarks.client_lib, "send_rating", lambda *args: sent.append(args))
    bookmarks.clear()
    client_lib._drain_report(
        [
            {
                "task_type": "ratings/get_bookmarks",
                "status": "finished",
                "result": {"results": [{"id": "v1", "assetBaseId": "b1"}]},
            }
        ]
    )
    assert bookmarks.is_bookmarked("b1")
    assert bookmarks.toggle("b1", {"id": "v1"}) is False
    assert sent == [("v1", "bookmarks", 0, "key")]
    assert not bookmarks.is_bookmarked("b1")
    assert bookmarks.toggle("b2", {"id": "v2"}) is True
    assert bookmarks.is_bookmarked("b2", "v2")


def test_logged_out_bookmarks_stay_local(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(bookmarks, "_logged_in_key", lambda: "")
    monkeypatch.setattr(prefs.prefs, "bookmarks", set())
    monkeypatch.setattr(prefs.prefs, "save", lambda: None)
    monkeypatch.setattr(bookmarks.client_lib, "send_rating", lambda *args: pytest.fail("must stay local"))
    assert bookmarks.toggle("b1", {"id": "v1"}) is True
    assert bookmarks.is_bookmarked("b1")


# ── Level assets and usage reports ───────────────────────────────────────────


def test_tags_round_trip() -> None:
    asset = {"assetBaseId": "b1", "id": "v1", "assetType": "hdr"}
    tags = scene_assets.merge_tags(["keep", "blendkit_resolution:512"], asset, "2048")
    assert tags[0] == "keep"
    info = scene_assets.parse_tags(tags)
    assert info == {"asset_base_id": "b1", "asset_id": "v1", "asset_type": "hdr", "resolution": "2048"}
    assert scene_assets.parse_tags(["blendkit_asset_id:x"]) == {}


def test_report_format_and_heartbeat() -> None:
    scene_assets._last_reports.clear()
    report = scene_assets.build_report("level", "save", {"b": 2, "a": 1}, now=0)
    assert report == {
        "scene": "level",
        "event": "save",
        "assetusageSet": [
            {"asset": "a", "usageCount": 1, "proximitySet": []},
            {"asset": "b", "usageCount": 2, "proximitySet": []},
        ],
    }
    assert scene_assets.build_report("level", "save", {"b": 2, "a": 1}, now=10) is None
    assert scene_assets.build_report("level", "save", {"a": 1}, now=20) is not None
    assert scene_assets.build_report("level", "save", {"a": 1}, now=20 + 3600) is not None
    assert scene_assets.build_report("", "save", {"a": 1}) is None


def test_level_uuid_is_stable_and_skips_unsaved() -> None:
    world = SimpleNamespace(get_path_name=lambda: "/Game/Maps/Main.Main")
    assert scene_assets.level_uuid(world) == scene_assets.level_uuid(world)
    assert scene_assets.level_uuid(SimpleNamespace(get_path_name=lambda: "/Temp/Untitled_1")) == ""


def test_report_usage_respects_opt_out(monkeypatch) -> None:
    monkeypatch.setattr(prefs.prefs, "_send_usage_data", False)
    monkeypatch.setattr(prefs.prefs, "_loaded", True)
    monkeypatch.setattr(scene_assets, "collect_present_assets", lambda: pytest.fail("opted out"))
    assert scene_assets.report_usage() is False


def test_asset_data_is_remembered(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(prefs.prefs, "global_dir_resolved", lambda: str(tmp_path))
    scene_assets.remember_asset({"id": "v1", "name": "Oak"})
    assert scene_assets.load_asset("v1") == {"id": "v1", "name": "Oak"}
    assert scene_assets.load_asset("missing") == {}
    (tmp_path / "other.json").write_text('{"id": "v1"}', encoding="utf-8")
    assert scene_assets.load_asset("../other") == {}
    assert scene_assets.load_asset(str(tmp_path / "other")) == {}


def test_hdri_replaces_existing_sky_light(tmp_path, monkeypatch) -> None:
    image = tmp_path / "sky_v" / "sky_2K.hdr"
    image.parent.mkdir()
    image.write_bytes(b"hdr")

    class TextureCube:
        pass

    texture = TextureCube()
    existing = MagicMock()
    component = existing.get_component_by_class.return_value
    unreal = SimpleNamespace(
        BlendkitViewportLibrary=SimpleNamespace(import_hdri_cubemap=MagicMock(return_value=texture)),
        TextureCube=TextureCube,
        EditorAssetLibrary=SimpleNamespace(
            does_asset_exist=MagicMock(return_value=False),
            load_asset=MagicMock(),
            save_loaded_asset=MagicMock(return_value=True),
        ),
        ScopedEditorTransaction=MagicMock(),
        EditorLevelLibrary=SimpleNamespace(spawn_actor_from_class=MagicMock()),
        SkyLightComponent=object,
    )
    monkeypatch.setitem(sys.modules, "unreal", unreal)
    assert hdri_import.import_hdri(str(image), rotation_z=15.0, existing=existing) is existing
    unreal.EditorLevelLibrary.spawn_actor_from_class.assert_not_called()
    component.set_cubemap.assert_called_once_with(texture)
    component.set_source_cubemap_angle.assert_called_once_with(15.0)


def _inline_editor(monkeypatch) -> None:
    monkeypatch.setattr(editor_thread, "run_on_editor_thread", lambda callback: callback())


def test_model_already_in_level_is_reused(monkeypatch, tmp_path) -> None:
    from bk_unreal.core import usd_import

    monkeypatch.setattr(prefs.prefs, "global_dir_resolved", lambda: str(tmp_path))
    _inline_editor(monkeypatch)
    controller = download.DownloadController(
        asset_data={"assetBaseId": "b1", "id": "v1", "assetType": "model", "name": "Oak"},
        drop_location=(0.0, 0.0, 0.0),
        drop_normal=(0.0, 0.0, 1.0),
        drop_rotation_z=0.0,
        resolution="2048",
    )
    lookups = []
    monkeypatch.setattr(
        scene_assets, "existing_source", lambda version, res: lookups.append((version, res)) or "/cache/oak.usda"
    )
    monkeypatch.setattr(download, "export_is_current", lambda path: True)
    monkeypatch.setattr(controller, "_download_model", lambda: pytest.fail("must reuse"))
    monkeypatch.setattr(controller, "_export_model", lambda: pytest.fail("must reuse"))
    actor = MagicMock()
    imported = []
    monkeypatch.setattr(usd_import, "import_stage", lambda path, **kwargs: imported.append(path) or actor)
    tagged = []
    monkeypatch.setattr(scene_assets, "tag_actor", lambda a, asset, res: tagged.append((a, res)))
    controller._run()
    assert controller.error is None
    assert lookups == [("v1", "2048")]
    assert imported == ["/cache/oak.usda"]
    assert tagged == [(actor, "2048")]


def test_resolution_change_repoints_actor(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(prefs.prefs, "global_dir_resolved", lambda: str(tmp_path))
    _inline_editor(monkeypatch)
    actor = MagicMock()
    controller = download.DownloadController(
        asset_data={"assetBaseId": "b1", "id": "v1", "assetType": "model"},
        drop_location=(0.0, 0.0, 0.0),
        drop_normal=(0.0, 0.0, 1.0),
        drop_rotation_z=0.0,
        resolution="512",
        replace_actor=actor,
    )
    assert controller.resolution == "512"
    monkeypatch.setattr(controller, "_download_model", lambda: None)
    monkeypatch.setattr(controller, "_export_model", lambda: "/cache/oak_512.usda")
    monkeypatch.setattr(scene_assets, "existing_source", lambda *a: pytest.fail("no reuse on resolution change"))
    monkeypatch.setattr(scene_assets, "tag_actor", lambda *a: None)
    controller._run()
    assert controller.error is None
    actor.set_root_layer.assert_called_once_with("/cache/oak_512.usda")
    actor.set_nanite_triangle_threshold.assert_called_once_with(2**31 - 1)


# ── Stale cached exports ──────────────────────────────────────────────────────


def test_unstamped_cached_export_is_discarded(tmp_path) -> None:
    usd = tmp_path / "oak_unreal.usd"
    usd.write_text("x")
    (tmp_path / "oak_unreal.usda").write_text("x")
    assert download.discard_stale_export(str(usd)) is True
    assert list(tmp_path.iterdir()) == []
    assert download.discard_stale_export(str(usd)) is False


def test_current_cached_export_is_kept(tmp_path) -> None:
    usd = tmp_path / "oak_unreal.usd"
    usd.write_text("x")
    stamp = tmp_path / "oak_unreal.export.json"
    stamp.write_text(json.dumps({"export_format_version": 1}))
    assert download.export_is_current(str(tmp_path / "oak_unreal.usda")) is False
    stamp.write_text(json.dumps({"export_format_version": download.EXPORT_FORMAT_VERSION}))
    assert download.export_is_current(str(tmp_path / "oak_unreal.usda")) is True
    assert download.discard_stale_export(str(usd)) is False
    assert usd.is_file()


def test_stale_stage_in_level_is_not_reused(monkeypatch) -> None:
    _inline_editor(monkeypatch)
    controller = download.DownloadController(
        asset_data={"assetBaseId": "b1", "id": "v1", "assetType": "model"},
        drop_location=(0.0, 0.0, 0.0),
        drop_normal=(0.0, 0.0, 1.0),
        drop_rotation_z=0.0,
        resolution="2048",
    )
    monkeypatch.setattr(scene_assets, "existing_source", lambda *a: "/cache/old_unreal.usda")
    assert controller._existing_source() == ""
