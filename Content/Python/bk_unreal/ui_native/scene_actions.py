"""Menu actions on Blendkit assets already placed in the Unreal level."""

from __future__ import annotations

import logging
from typing import Any

from ..core import scene_assets

log = logging.getLogger(__name__)

RESOLUTIONS: tuple[tuple[str, str], ...] = (
    ("512", "0.5K"),
    ("1024", "1K"),
    ("2048", "2K"),
    ("4096", "4K"),
    ("8192", "8K"),
    ("ORIGINAL", "Original"),
)


def _message(text: str) -> None:
    try:
        import unreal

        unreal.EditorDialog.show_message("Blendkit", text, unreal.AppMsgType.OK)
    except Exception:
        log.warning(text)


def change_selected_resolution(resolution: str) -> None:
    """Download *resolution* of the selected Blendkit actor's asset and swap it in (editor thread)."""
    from ..core import download

    actor, info = scene_assets.selected_asset_actor()
    if actor is None:
        _message("Select an actor placed from Blendkit first.")
        return
    if info.get(scene_assets.KEY_RESOLUTION) == resolution:
        _message(f"The selected asset already uses the {resolution} resolution.")
        return
    asset: dict[str, Any] = scene_assets.load_asset(info.get(scene_assets.KEY_VERSION_ID, ""))
    if not asset:
        _message("No stored Blendkit data for the selected actor. Drag the asset in again.")
        return
    location = actor.get_actor_location()
    controller = download.DownloadController(
        asset_data=asset,
        drop_location=(location.x, location.y, location.z),
        drop_normal=(0.0, 0.0, 1.0),
        drop_rotation_z=0.0,
        resolution=resolution,
        replace_actor=actor,
    )
    log.info("Changing %s to the %s resolution.", asset.get("name", "asset"), resolution)
    controller.start()
