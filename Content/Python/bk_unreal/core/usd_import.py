"""Unreal USD stage import helpers.

Unreal is imported lazily so this module remains usable by the headless test
suite. The USD Importer plugin must be enabled in the target project.
"""

from __future__ import annotations

import logging
import os
from typing import Any

from .placement_transform import rotate_vector, surface_basis

log = logging.getLogger(__name__)

# Unreal's USD Stage import is expected to already convert the stage's
# authored up-axis/handedness (Blender exports Z-up right-handed) into
# Unreal's Z-up left-handed frame - the same reason ``placement._asset_bbox``
# only needs a Y mirror, not an extra rotation, to match. If a placed asset
# still comes in rotated wrong, adjust these constants (pitch/roll are the
# ones to try first if the model lies on its side or front-to-back - yaw is
# already the live placement spin, see ``rotation_z`` below) rather than
# guessing at the pivot/translation math - the two problems are independent.
_USD_BASIS_PITCH_DEG = 0.0  # rotation around Y (unreal.Rotator's "pitch")
# Confirmed in-editor: the imported USD stage faces 180 deg off from the
# (correctly-oriented) proxor/bbox preview on the same drag - Unreal's USD
# import evidently treats the stage's front axis oppositely from our own
# Blender-front convention. Correct with a fixed yaw offset, not a guess.
_USD_BASIS_YAW_DEG = 180.0  # extra rotation around Z, on top of the live placement yaw
_USD_BASIS_ROLL_DEG = 0.0  # rotation around X (unreal.Rotator's "roll")

# The stage actor merges an asset into one static mesh and enables Nanite above
# 1M triangles. Where Nanite does not render, Unreal draws its fallback mesh
# (8k triangles for a 2M-triangle car), so BlendKit assets stay regular meshes.
NANITE_TRIANGLE_THRESHOLD = 2**31 - 1


def disable_nanite(actor: Any) -> None:
    """Keep the meshes a stage actor generates out of Nanite; call before setting the root layer.

    Args:
        actor: The ``UsdStageActor``.
    """
    try:
        if hasattr(actor, "set_nanite_triangle_threshold"):
            actor.set_nanite_triangle_threshold(NANITE_TRIANGLE_THRESHOLD)
        else:
            actor.set_editor_property("nanite_triangle_threshold", NANITE_TRIANGLE_THRESHOLD)
    except Exception:
        log.warning("Could not turn off Nanite on %s", actor, exc_info=True)


def _pivot_corrected_location(
    location: tuple[float, float, float],
    pivot_offset: tuple[float, float, float],
    rotation_z_deg: float,
    normal: tuple[float, float, float] = (0.0, 0.0, 1.0),
    scale: float = 1.0,
) -> tuple[float, float, float]:
    """Translate so the asset's bottom-center pivot (not its raw origin) lands on *location*.

    The exported USD keeps the model's original (Blender) origin, which is
    usually not bottom-center. ``pivot_offset`` is the same value computed by
    ``placement._recenter_bottom_center`` for this asset's bbox: how far the
    model's own origin sits from the bottom-center pivot the drag preview
    showed. Placing the actor's origin at ``location - R(pivot_offset)``
    makes the bottom-center point - not the raw origin - land on the drop
    point, matching the green preview box. Apply the same surface alignment
    and uniform scale as the actor.
    """
    rx, ry, rz = rotate_vector(pivot_offset, surface_basis(normal, rotation_z_deg))
    return (location[0] - scale * rx, location[1] - scale * ry, location[2] - scale * rz)


def import_stage(
    usda_path: str,
    *,
    location: tuple[float, float, float],
    normal: tuple[float, float, float] = (0.0, 0.0, 1.0),
    rotation_z: float = 0.0,
    pivot_offset: tuple[float, float, float] = (0.0, 0.0, 0.0),
    scale: float = 1.0,
) -> Any:
    """Spawn a ``UsdStageActor`` and place it at the drag drop transform."""
    if not os.path.isfile(usda_path):
        raise FileNotFoundError(f"USD stage does not exist: {usda_path}")

    try:
        import unreal  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError("Unreal Python is required to import a USD stage.") from exc

    if hasattr(unreal, "UsdStageActor"):
        actor_class = unreal.UsdStageActor
    else:
        raise RuntimeError("USD Importer plugin is not enabled: unreal.UsdStageActor is unavailable.")

    actor_yaw = float(rotation_z) + _USD_BASIS_YAW_DEG
    # Pivot correction includes the same surface tilt and USD basis yaw as the actor.
    actor_location = _pivot_corrected_location(location, pivot_offset, actor_yaw, normal, scale)
    # unreal.Rotator's constructor is (roll, pitch, yaw), NOT (pitch, yaw,
    # roll) - always pass by keyword here to avoid silently rotating the
    # wrong axis (this exact positional mix-up previously sent the live
    # placement yaw into pitch instead).
    rotator = unreal.Rotator(
        roll=_USD_BASIS_ROLL_DEG,
        pitch=_USD_BASIS_PITCH_DEG,
        yaw=actor_yaw,
    )
    basis = surface_basis(normal, actor_yaw)
    if basis[2] != (0.0, 0.0, 1.0):
        rotator = unreal.MathLibrary.make_rot_from_xz(unreal.Vector(*basis[0]), unreal.Vector(*basis[2]))
    actor = unreal.EditorLevelLibrary.spawn_actor_from_class(
        actor_class,
        unreal.Vector(*actor_location),
        rotator,
    )
    if actor is None:
        raise RuntimeError("Unreal failed to spawn a UsdStageActor.")

    actor.set_render_context("mtlx")
    disable_nanite(actor)
    if hasattr(actor, "set_root_layer"):
        actor.set_root_layer(usda_path)
    else:
        actor.set_editor_property("root_layer", usda_path)
    actor.set_actor_scale3d(unreal.Vector(scale, scale, scale))
    log.info("Imported USD stage: %s", usda_path)
    return actor


MATERIAL_ROOT = "/Game/Blendkit/Materials"


def _content_name(value: str) -> str:
    """A Content Browser folder/asset-safe name."""
    cleaned = "".join(ch if ch.isalnum() else "_" for ch in value).strip("_")
    return cleaned or "Material"


def material_destination(asset_data: dict[str, Any]) -> str:
    """Content folder a material asset is imported into, one per asset version."""
    name = _content_name(str(asset_data.get("name") or asset_data.get("slug") or "Material"))
    version = _content_name(str(asset_data.get("id") or asset_data.get("assetBaseId") or ""))[:8]
    return f"{MATERIAL_ROOT}/{name}_{version}" if version else f"{MATERIAL_ROOT}/{name}"


def _materials_in(unreal: Any, folder: str) -> list[Any]:
    found = []
    for path in unreal.EditorAssetLibrary.list_assets(folder, recursive=True, include_folder=False):
        asset = unreal.EditorAssetLibrary.load_asset(path)
        if isinstance(asset, unreal.MaterialInterface):
            found.append(asset)
    return found


def _usd_import_options(unreal: Any, *, geometry: bool) -> Any:
    """USD Stage import options for a materials-only (or materials+geometry) import."""
    options_class = getattr(unreal, "UsdStageImportOptions", None)
    if options_class is None:
        return None
    options = options_class()
    for prop, value in (
        ("import_actors", False),
        ("import_geometry", geometry),
        ("import_materials", True),
        ("import_skeletal_animations", False),
        ("import_level_sequences", False),
        ("render_context", "mtlx"),
    ):
        try:
            options.set_editor_property(prop, value)
        except Exception:
            log.debug("UsdStageImportOptions has no %s", prop)
    return options


def import_material_asset(usd_path: str, asset_data: dict[str, Any]) -> Any:
    """Import the material of a material-asset USD into the Content Browser and return it.

    A version already imported is reused. Geometry is skipped; if the importer
    then yields no material (it only translates materials bound to meshes on
    some engine versions), it is re-run with the preview plane and every
    non-material asset it created is deleted again.
    """
    if not os.path.isfile(usd_path):
        raise FileNotFoundError(f"USD stage does not exist: {usd_path}")
    try:
        import unreal  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError("Unreal Python is required to import a material.") from exc

    folder = material_destination(asset_data)
    if unreal.EditorAssetLibrary.does_directory_exist(folder):
        existing = _materials_in(unreal, folder)
        if existing:
            log.info("Reusing imported material %s", existing[0].get_path_name())
            return existing[0]

    tools = unreal.AssetToolsHelpers.get_asset_tools()
    for geometry in (False, True):
        task = unreal.AssetImportTask()
        task.set_editor_property("filename", usd_path)
        task.set_editor_property("destination_path", folder)
        task.set_editor_property("automated", True)
        task.set_editor_property("replace_existing", True)
        task.set_editor_property("save", False)
        options = _usd_import_options(unreal, geometry=geometry)
        if options is not None:
            task.set_editor_property("options", options)
        tools.import_asset_tasks([task])
        materials = _materials_in(unreal, folder)
        if materials:
            if geometry:
                for path in unreal.EditorAssetLibrary.list_assets(folder, recursive=True, include_folder=False):
                    if not isinstance(unreal.EditorAssetLibrary.load_asset(path), unreal.MaterialInterface):
                        unreal.EditorAssetLibrary.delete_asset(path)
            # Prefer the asset's own material over helper materials the importer may add.
            wanted = _content_name(str(asset_data.get("name") or "")).lower()
            materials.sort(key=lambda m: (wanted not in m.get_name().lower(), m.get_name()))
            log.info("Imported material %s from %s", materials[0].get_path_name(), usd_path)
            return materials[0]
    raise RuntimeError(f"The USD importer produced no material from {os.path.basename(usd_path)}.")


def assign_material(component: Any, material: Any, slot: int = -1) -> None:
    """Assign *material* to *component*'s *slot* (every slot when -1) as one undoable step."""
    import unreal  # type: ignore[import-not-found]

    assigned = unreal.BlendkitViewportLibrary.assign_material_to_component(component, material, int(slot))
    if not assigned:
        raise RuntimeError(f"Could not assign {material.get_name()} to {component.get_name()}.")
    log.info("Assigned %s to %s (slot %s)", material.get_name(), component.get_name(), slot if slot >= 0 else "all")


__all__ = ["assign_material", "import_material_asset", "import_stage", "material_destination"]
