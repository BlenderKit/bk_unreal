"""Placement transform helpers."""

from __future__ import annotations

import math

import pytest
from bk_unreal.core import placement
from bk_unreal.core.placement_transform import rotate_vector, surface_basis


def test_asset_bbox_is_unrotated_fallback() -> None:
    asset = {"bbox_min": [-1.0, -3.0, 0.0], "bbox_max": [1.0, 3.0, 2.0]}

    bbox_min, bbox_max = placement._asset_bbox(asset)

    assert bbox_min == pytest.approx((-100.0, -300.0, 0.0))
    assert bbox_max == pytest.approx((100.0, 300.0, 200.0))


def test_prepare_proxor_payload_uses_own_bounds_and_arrow() -> None:
    payload = {
        "mesh": [(-1.0, -3.0, 2.0), (1.0, 3.0, 6.0), (1.0, -3.0, 2.0)],
        "lines": [[(-1.0, -3.0, 2.0), (1.0, 3.0, 6.0)]],
        "arrow": [[(-1.0, 3.0, 2.0), (0.0, 4.0, 2.0)]],
    }

    placement._prepare_proxor_payload(payload)

    assert payload["bbox_min"] == pytest.approx((-1.0, -3.0, 0.0))
    assert payload["bbox_max"] == pytest.approx((1.0, 3.0, 4.0))
    expected_mesh = [(-1.0, -3.0, 0.0), (1.0, 3.0, 4.0), (1.0, -3.0, 0.0)]
    for point, expected in zip(payload["mesh"], expected_mesh, strict=True):
        assert point == pytest.approx(expected)
    arrow_points = [point for segment in payload["arrow"] for point in segment]
    for point, expected in zip(arrow_points, [(-1.0, 3.0, 0.0), (0.0, 4.0, 0.0)], strict=True):
        assert point == pytest.approx(expected)


@pytest.mark.parametrize("normal", [(0, 0, 1), (0, 1, 1), (1, 0, 0), (0, -1, 0), (0, 0, -1), (0.000001, 0, -1)])
@pytest.mark.parametrize("spin", [0.0, 45.0, 180.0, 725.0])
def test_surface_basis_aligns_up_and_preserves_orthonormal_frame(normal, spin) -> None:
    basis = surface_basis(normal, spin)
    assert rotate_vector((0.0, 0.0, 1.0), basis) == pytest.approx(tuple(v / math.hypot(*normal) for v in normal))
    for i in range(3):
        for j in range(3):
            assert sum(basis[i][k] * basis[j][k] for k in range(3)) == pytest.approx(float(i == j), abs=1e-12)
    x, y, z = basis
    assert (x[1] * y[2] - x[2] * y[1], x[2] * y[0] - x[0] * y[2], x[0] * y[1] - x[1] * y[0]) == pytest.approx(z)


@pytest.mark.parametrize("normal", [(0, 0, 0), (float("nan"), 0, 1), (float("inf"), 0, 1)])
def test_surface_basis_rejects_invalid_normals(normal) -> None:
    with pytest.raises(ValueError, match="Invalid placement surface normal"):
        surface_basis(normal, 0.0)


class _FakeViewport:
    """Records the viewport calls a material drag makes."""

    def __init__(self, target):
        self.target = target
        self.buttons = {}
        self.material_previews = []
        self.bbox_previews = 0

    def spawn_preview_actor(self):
        return None

    def destroy_preview_actor(self, actor):
        pass

    def set_placement_realtime_active(self, active):
        pass

    def set_wheel_capture_active(self, active):
        pass

    def reset_wheel_accum(self):
        pass

    def install_tick(self, callback):
        return "tick"

    def uninstall_tick(self, handle):
        pass

    def consume_mouse_buttons(self):
        buttons, self.buttons = self.buttons, {}
        return buttons

    def consume_wheel_delta(self):
        return 0

    def get_mouse_world_ray(self):
        return ("start", "end")

    def material_target(self, start, end):
        return self.target

    def update_material_preview(self, component, slot, location, label):
        self.material_previews.append((component, slot))

    def update_preview_actor(self, actor, state):
        self.bbox_previews += 1


class _Component:
    def get_name(self):
        return "Mesh_049"


def _material_session(monkeypatch, target):
    fake = _FakeViewport(target)
    monkeypatch.setattr(placement, "viewport_ue", fake)
    monkeypatch.setattr(placement, "_active_state", placement._State({}, "", (0, 0, 0), (0, 0, 0)))
    session = placement.DragSession()
    session.start({"assetType": "material", "name": "Mud"}, "")
    return session, fake


def test_material_drag_targets_mesh_without_bbox(monkeypatch) -> None:
    component = _Component()
    session, fake = _material_session(monkeypatch, (component, 2, (1.0, 2.0, 3.0)))
    assert placement._active_state.is_material
    session._poll_cursor()
    assert fake.material_previews == [(component, 2)]
    assert fake.bbox_previews == 0

    started = []

    class FakeController:
        def __init__(self, **kwargs):
            started.append(kwargs)

        def start(self):
            pass

    from bk_unreal.core import download

    monkeypatch.setattr(download, "DownloadController", FakeController)
    fake.buttons = {"lmb_up": True}
    session._poll_cursor()
    assert started[0]["material_target"] == (component, 2)
    assert placement._active_state.downloading


def test_material_drop_on_empty_space_is_ignored(monkeypatch) -> None:
    session, fake = _material_session(monkeypatch, (None, -1, (0.0, 0.0, 0.0)))
    session._poll_cursor()
    fake.buttons = {"lmb_up": True}
    session._poll_cursor()
    assert not placement._active_state.active
    assert not placement._active_state.downloading


def test_material_cache_lives_under_materials(monkeypatch, tmp_path) -> None:
    from bk_unreal.core import download

    monkeypatch.setattr(download.prefs.prefs, "global_dir_resolved", lambda: str(tmp_path))
    path = download.model_cache_dir({"assetType": "material", "name": "Mud", "id": "abc"}, "ORIGINAL")
    assert path.startswith(str(tmp_path / "materials"))


def _fake_controller(monkeypatch):
    started = []

    class FakeController:
        def __init__(self, **kwargs):
            started.append(kwargs)

        def start(self):
            started[-1]["started"] = True

    from bk_unreal.core import download

    monkeypatch.setattr(download, "DownloadController", FakeController)
    monkeypatch.setattr(placement, "_active_state", placement._State({}, "", (0, 0, 0), (0, 0, 0)))
    return started


def test_click_places_model_at_the_world_origin(monkeypatch) -> None:
    started = _fake_controller(monkeypatch)
    asset = {"assetType": "model", "name": "Car"}

    assert placement.place_at_origin(asset) is not None

    (job,) = started
    assert job["asset_data"] is asset
    assert job["drop_location"] == (0.0, 0.0, 0.0)
    assert job["drop_normal"] == (0.0, 0.0, 1.0)
    assert job["drop_rotation_z"] == 0.0
    assert job["drop_pivot_offset"] == placement._asset_bbox_with_pivot(asset)[2]
    assert job["started"]


def test_click_on_material_or_during_a_drag_places_nothing(monkeypatch) -> None:
    started = _fake_controller(monkeypatch)
    assert placement.place_at_origin({"assetType": "material"}) is None
    placement._active_state.active = True
    assert placement.place_at_origin({"assetType": "model"}) is None
    assert started == []
