"""Client integration path/version helpers (no client process required)."""

from __future__ import annotations

import io
import os
from unittest.mock import Mock

import pytest
from bk_unreal import _version
from bk_unreal.core import client_lib, global_vars, search
from bk_unreal.core.prefs import Prefs


@pytest.mark.parametrize(
    ("display_version", "api_version"),
    [
        ("0.1.dev", "0.1"),
        ("0.1", "0.1"),
        ("0.1.2611031733", "0.1.2611031733"),
        ("0.1.2611031733-alpha", "0.1.2611031733"),
    ],
)
def test_addon_version_uses_api_compatible_numeric_format(monkeypatch, display_version, api_version) -> None:
    monkeypatch.setattr(_version, "get_version", lambda: display_version)

    assert client_lib.get_addon_version() == api_version
    assert _version.get_version() == display_version


def test_asset_search_sends_numeric_dev_version(monkeypatch, tmp_path) -> None:
    captured = {}

    def fake_request(method, url, body=None, **kwargs):
        captured.update(body or {})
        return {"task_id": "search-1"}

    monkeypatch.setattr(_version, "get_version", lambda: "0.1.dev")
    monkeypatch.setattr(client_lib, "ensure_running", lambda: "62485")
    monkeypatch.setattr(client_lib, "_effective_api_key", lambda: "")
    monkeypatch.setattr(client_lib, "_http_request", fake_request)
    monkeypatch.setattr(client_lib, "register_task_callback", lambda *args: None)
    monkeypatch.setattr(client_lib, "_start_poller", lambda: None)

    assert client_lib.asset_search({"asset_type": "model"}, str(tmp_path), lambda task: None) == "search-1"
    assert captured["addon_version"] == "0.1"


def test_api_version_is_minor() -> None:
    # "/vX.Y" prefix is derived from global_vars.CLIENT_VERSION, whatever it
    # currently is - asserting against a literal would break on every bump.
    assert client_lib._api_version() == global_vars.CLIENT_VERSION


def test_requests_carry_token_of_the_client(monkeypatch, tmp_path) -> None:
    requests = []

    def fake_urlopen(req, timeout):
        requests.append(req)
        return io.BytesIO(b"[]")

    monkeypatch.setattr(client_lib.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(client_lib, "token_paths", lambda port: [str(tmp_path / f"{name}{port}") for name in "ab"])

    def sent_token():
        client_lib._http_request("POST", "http://127.0.0.1:1234/v1.14/report", body={})
        return requests[-1].get_header(client_lib.TOKEN_HEADER.capitalize())

    client_lib._activity.clear()
    assert sent_token() is None
    (tmp_path / "b1234").write_text("fallback")
    assert sent_token() == "fallback"
    (tmp_path / "a1234").write_text("new")
    assert sent_token() == "new"
    assert not client_lib._activity.is_set()  # Polling reports is not an activity.


def test_binary_name_platform_suffix() -> None:
    name = client_lib._binary_name()
    assert name.startswith("bk_client-")
    if os.name == "nt":
        assert name.endswith(".exe")


def test_addon_root_points_at_plugin() -> None:
    root = client_lib._addon_root()
    # The plugin root holds the .uplugin descriptor.
    assert os.path.isfile(os.path.join(root, "Blendkit.uplugin"))


def test_client_ports_are_strings() -> None:
    assert client_lib.CLIENT_PORTS
    assert all(isinstance(p, str) and p.isdigit() for p in client_lib.CLIENT_PORTS)


def test_run_blender_script_nests_recipe_params(monkeypatch) -> None:
    captured = {}

    def fake_request(method, url, body=None, **kwargs):
        captured.update(body or {})
        return {"task_id": "task-1"}

    monkeypatch.setattr(client_lib, "ensure_running", lambda: "62485")
    monkeypatch.setattr(client_lib, "_http_request", fake_request)

    result = client_lib.run_blender_script(
        script_id="export_usd",
        blender_exe_path="C:/Blender/blender.exe",
        blend_path="C:/cache/model.blend",
        output_path="C:/cache/model.usd",
        out_usd="C:/cache/model.usd",
        max_resolution="ORIGINAL",
    )

    assert result["task_id"] == "task-1"
    assert captured["blend_path"] == "C:/cache/model.blend"
    assert captured["output_path"] == "C:/cache/model.usd"
    assert captured["params"] == {
        "blend_path": "C:/cache/model.blend",
        "out_usd": "C:/cache/model.usd",
        "max_resolution": "ORIGINAL",
    }


def test_blocking_file_download_uses_download_timeout(monkeypatch, tmp_path) -> None:
    captured = {}

    def fake_request(method, url, body=None, **kwargs):
        captured.update(kwargs)
        return "File downloaded successfully"

    monkeypatch.setattr(client_lib, "ensure_running", lambda: "62485")
    monkeypatch.setattr(client_lib, "_effective_api_key", lambda: "")
    monkeypatch.setattr(client_lib, "_http_request", fake_request)

    assert client_lib.blocking_file_download("https://example.test/model.blend", str(tmp_path / "model.blend"))
    assert captured["read_timeout"] == client_lib.BLOCKING_DOWNLOAD_TIMEOUT


def test_minimal_report_data_includes_unreal_software_name() -> None:
    data = client_lib._minimal_report_data(api_key="test-key", use_auth=False)
    assert data["software"] == "Unreal"
    assert data["api_key"] == "test-key"
    assert "app_id" in data
    assert data["addon_version"] == client_lib.get_addon_version()


def test_prefs_block_includes_unreal_software_name() -> None:
    prefs = client_lib._prefs_block()
    assert prefs["software"] == "Unreal"
    assert prefs["addon_module_name"] == "bk_unreal"


def test_settings_report_updates_server_and_usage_without_echo(monkeypatch, tmp_path) -> None:
    preferences = Prefs()
    preferences._global_dir = str(tmp_path)
    monkeypatch.setattr(client_lib._prefs_mod, "prefs", preferences)
    monkeypatch.setattr(global_vars, "SERVER", "https://www.blendkit.com")
    save = Mock(wraps=preferences.save)
    monkeypatch.setattr(preferences, "save", save)
    requests = []
    monkeypatch.setattr(client_lib, "_http_request", lambda *args, **kwargs: requests.append((args, kwargs)))
    task = {
        "task_type": "settings",
        "status": "finished",
        "result": {"shared": {"server": " https://devel.example.test/ ", "usage_data_opt_out": True}},
    }

    client_lib._drain_report([task, task])

    assert global_vars.SERVER == "https://devel.example.test"
    assert search.build_search_url({}).startswith("https://devel.example.test/api/v1/search/")
    assert preferences.send_usage_data is False
    save.assert_called_once_with()
    assert requests == []
    reloaded = Prefs()
    reloaded._global_dir = str(tmp_path)
    assert reloaded.send_usage_data is False


def test_settings_report_invalid_server_does_not_block_usage(monkeypatch, tmp_path, caplog) -> None:
    preferences = Prefs()
    preferences._global_dir = str(tmp_path)
    monkeypatch.setattr(client_lib._prefs_mod, "prefs", preferences)
    monkeypatch.setattr(global_vars, "SERVER", "https://www.blendkit.com")
    client_lib._drain_report(
        [
            {
                "task_type": "settings",
                "status": "finished",
                "result": {"shared": {"server": "https://example.test?bad=1", "usage_data_opt_out": True}},
            }
        ]
    )
    assert global_vars.SERVER == "https://www.blendkit.com"
    assert preferences.send_usage_data is False
    assert "invalid Client server" in caplog.text

    client_lib._drain_report(
        [
            {
                "task_type": "settings",
                "status": "finished",
                "result": {"shared": {"server": "https://example.test", "usage_data_opt_out": "false"}},
            }
        ]
    )
    assert global_vars.SERVER == "https://example.test"
    assert preferences.send_usage_data is False
    assert "non-boolean" in caplog.text


@pytest.mark.parametrize(
    ("resolution", "expected"),
    [
        ("512", "resolution_0_5K"),
        ("2048", "resolution_2K"),
        ("resolution_4K", "resolution_4K"),
        ("ORIGINAL", "ORIGINAL"),
    ],
)
def test_download_url_uses_shared_client_resolution_tokens(monkeypatch, resolution, expected) -> None:
    captured = {}

    def fake_request(method, url, body=None, **kwargs):
        captured.update(body)
        return {"can_download": True, "download_url": "https://example.test/sky.exr", "filename": "sky.exr"}

    monkeypatch.setattr(client_lib, "ensure_running", lambda: "62485")
    monkeypatch.setattr(client_lib, "_effective_api_key", lambda: "")
    monkeypatch.setattr(client_lib, "_http_request", fake_request)
    asset = {
        "id": "sky",
        "assetType": "hdr",
        "files": [{"fileType": "blend", "downloadUrl": "https://example.test/file"}],
    }
    client_lib.get_download_url(asset, resolution)

    assert captured["resolution"] == expected
    assert captured["asset_data"]["resolution"] == expected
    assert captured["PREFS"]["resolution"] == expected
    assert captured["asset_data"]["assetType"] == "hdr"
