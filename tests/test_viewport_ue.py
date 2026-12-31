"""Viewport transforms and explicit native surface-hit outputs."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from bk_unreal.core import viewport_ue
from bk_unreal.core.placement_transform import surface_basis


def _trace_api(*, blocking: bool = True) -> SimpleNamespace:
    point = SimpleNamespace(x=10.0, y=20.0, z=75.0)
    normal = SimpleNamespace(x=0.0, y=0.0, z=1.0)
    return SimpleNamespace(
        BlendkitViewportLibrary=SimpleNamespace(trace_placement_ray=Mock(return_value=(blocking, point, normal)))
    )


def test_local_to_world_rotates_about_z_and_translates() -> None:
    out = viewport_ue._local_to_world((10.0, 0.0, 5.0), (1.0, 2.0, 3.0), 90.0)

    assert out == pytest.approx((1.0, 12.0, 8.0))


def test_preview_points_align_to_wall_and_spin_in_surface_plane() -> None:
    transform = ((10.0, 20.0, 75.0), surface_basis((1.0, 0.0, 0.0), 90.0))

    assert viewport_ue._transform_point((0.0, 0.0, 0.0), transform) == pytest.approx((10.0, 20.0, 75.0))
    assert viewport_ue._transform_point((0.0, 0.0, 5.0), transform) == pytest.approx((15.0, 20.0, 75.0))
    assert viewport_ue._transform_point((5.0, 0.0, 0.0), transform) == pytest.approx((10.0, 25.0, 75.0))


@pytest.mark.parametrize("blocking", [False, True])
def test_line_trace_reads_native_out_parameters(blocking: bool) -> None:
    unreal = _trace_api(blocking=blocking)

    hit = viewport_ue._line_trace(unreal, "world", "start", "end")

    if blocking:
        assert hit is not None
        assert hit.location.z == 75.0
        assert hit.impact_normal.z == 1.0
    else:
        assert hit is None
    unreal.BlendkitViewportLibrary.trace_placement_ray.assert_called_once_with("start", "end")


@pytest.mark.parametrize("failure", [AttributeError("old binary"), TypeError("opaque HitResult")])
def test_native_trace_failure_logs_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, failure: Exception
) -> None:
    unreal = _trace_api()
    unreal.BlendkitViewportLibrary.trace_placement_ray.side_effect = failure
    monkeypatch.setattr(viewport_ue, "_warned_line_trace", False)

    assert viewport_ue._line_trace(unreal, "world", "start", "end") is None
    assert viewport_ue._line_trace(unreal, "world", "start", "end") is None
    assert caplog.text.count("rebuild BlendkitViewport") == 1


@pytest.mark.parametrize("blocking", [False, True])
def test_raycast_preserves_elevated_surface_or_falls_back_to_floor(
    monkeypatch: pytest.MonkeyPatch, blocking: bool
) -> None:
    unreal = _trace_api(blocking=blocking)
    monkeypatch.setattr(viewport_ue, "_unreal", lambda: unreal)
    monkeypatch.setattr(viewport_ue, "_editor_world", lambda _unreal: object())
    ray_start = SimpleNamespace(x=0.0, y=0.0, z=100.0)
    ray_end = SimpleNamespace(x=0.0, y=0.0, z=-100.0)

    result = viewport_ue.raycast(ray_start, ray_end)

    if blocking:
        assert result == (True, (10.0, 20.0, 75.0), (0.0, 0.0, 1.0), False)
    else:
        assert result == (True, (0.0, 0.0, 0.0), (0.0, 0.0, 1.0), True)


def _preview_state(**overrides: object) -> SimpleNamespace:
    state = {
        "proxor_mesh": [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 2.0)],
        "proxor_lines": [((0.0, 0.0, 0.0), (0.0, 0.0, 2.0))],
        "arrow_lines": [],
        "bbox_min": (-1.0, -1.0, 0.0),
        "bbox_max": (1.0, 1.0, 2.0),
        "location": (10.0, 0.0, 0.0),
        "surface_normal": (0.0, 0.0, 1.0),
        "rotation_z": 0.0,
        "has_hit": True,
        "hit_floor": False,
        "downloading": False,
        "download_progress": 0.0,
    }
    return SimpleNamespace(**{**state, **overrides})


@pytest.fixture
def preview_api(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    library = SimpleNamespace(
        show_placement_preview=Mock(),
        move_placement_preview=Mock(return_value=True),
        hide_placement_preview=Mock(),
    )
    unreal = SimpleNamespace(
        BlendkitViewportLibrary=library,
        Vector=lambda *xyz: xyz,
        LinearColor=lambda r, g, b, a: SimpleNamespace(r=r, g=g, b=b, a=a),
    )
    monkeypatch.setattr(viewport_ue, "_unreal", lambda: unreal)
    monkeypatch.setattr(viewport_ue, "_editor_world", lambda _unreal: "world")
    monkeypatch.setattr(viewport_ue, "_draw_asset_label", Mock())
    monkeypatch.setattr(viewport_ue, "_shown_preview", None)
    monkeypatch.setattr(viewport_ue, "_warned_no_preview", False)
    return library


def test_moving_the_cursor_moves_the_preview_instead_of_rebuilding_it(preview_api: SimpleNamespace) -> None:
    state = _preview_state()
    viewport_ue.update_preview_actor(None, state)
    state.location = (50.0, 0.0, 0.0)
    viewport_ue.update_preview_actor(None, state)

    preview_api.show_placement_preview.assert_called_once()
    world, location, *axes = preview_api.move_placement_preview.call_args.args
    assert (world, location) == ("world", (50.0, 0.0, 0.0))
    assert axes == [(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)]


@pytest.mark.parametrize(
    "change", [{"has_hit": False}, {"proxor_mesh": [(0.0, 0.0, 0.0)] * 3}, {"downloading": True}, {}]
)
def test_preview_is_sent_again_when_it_changed_or_is_gone(preview_api: SimpleNamespace, change: dict) -> None:
    viewport_ue.update_preview_actor(None, _preview_state())
    preview_api.move_placement_preview.return_value = bool(change)  # no change: the preview is gone
    viewport_ue.update_preview_actor(None, _preview_state(**change))

    assert preview_api.show_placement_preview.call_count == 2


def test_preview_is_hidden_when_the_drag_ends(preview_api: SimpleNamespace) -> None:
    viewport_ue.update_preview_actor(None, _preview_state())
    viewport_ue._unreal().BlendkitViewportLibrary.draw_debug_text_world = Mock()
    viewport_ue.destroy_preview_actor(None)

    preview_api.hide_placement_preview.assert_called_once_with()
    assert viewport_ue._shown_preview is None


def test_download_progress_reveals_the_preview_from_the_bottom() -> None:
    state = _preview_state(proxor_mesh=[(0.0, 0.0, 0.0)] * 3 + [(0.0, 0.0, 2.0)] * 3)

    assert viewport_ue._revealed_mesh(state.proxor_mesh, 1.0) == [(0.0, 0.0, 0.0)] * 3
    dark, bright = viewport_ue._preview_lines(state, 1.0)[-2:]
    assert dark[1] == (0.0, 0.0, 2.0) and dark[2] < 1.0
    assert bright[1] == (0.0, 0.0, 1.0) and bright[2] == 1.0


def test_preview_falls_back_to_lines_with_an_old_native_module(
    monkeypatch: pytest.MonkeyPatch, preview_api: SimpleNamespace
) -> None:
    del preview_api.show_placement_preview
    draw_line = Mock()
    monkeypatch.setattr(viewport_ue, "_units_per_pixel", lambda *_args: 1.0)
    monkeypatch.setattr(viewport_ue, "_draw_line", draw_line)

    viewport_ue.update_preview_actor(None, _preview_state())

    assert draw_line.call_count == 12 + 1 + 3  # box, proxor line, triangle
