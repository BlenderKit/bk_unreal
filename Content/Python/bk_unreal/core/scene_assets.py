"""Blendkit assets in the Unreal level: identity tags and usage reports.

Placed USD stage actors and HDRI Sky Lights carry actor tags with the asset's
ids, type and texture resolution; the asset's search data is kept next to the
download cache. The plugin uses them to swap an HDRI, reuse a converted
asset, change resolution and, when the level is saved, report the Blendkit
assets it contains to the server in the Blender add-on's format so creators
are credited for use.

Functions touching actors must run on the editor thread.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import uuid
from typing import Any

log = logging.getLogger(__name__)

TAG_MARKER = "blendkit"
TAG_PREFIX = "blendkit_"
KEY_BASE_ID = "asset_base_id"
KEY_VERSION_ID = "asset_id"
KEY_TYPE = "asset_type"
KEY_RESOLUTION = "resolution"

_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")

SAVE_REPORT_HEARTBEAT_SECONDS = 3600
"""An unchanged level is reported at most once per this many seconds."""

_last_reports: dict[tuple[str, str], tuple[float, dict[str, int]]] = {}
_save_handle: Any = None


# ── Tags (pure) ──────────────────────────────────────────────────────────────


def asset_tags(asset: dict[str, Any], resolution: str) -> list[str]:
    """Actor tags identifying *asset* at *resolution*."""
    values = {
        KEY_BASE_ID: asset.get("assetBaseId"),
        KEY_VERSION_ID: asset.get("id"),
        KEY_TYPE: asset.get("assetType"),
        KEY_RESOLUTION: resolution,
    }
    return [TAG_MARKER] + [f"{TAG_PREFIX}{key}:{value}" for key, value in values.items() if value]


def parse_tags(tags: list[Any]) -> dict[str, str]:
    """``{key: value}`` from an actor's Blendkit tags (empty when not an asset)."""
    texts = [str(tag) for tag in tags or []]
    if TAG_MARKER not in texts:
        return {}
    parsed: dict[str, str] = {}
    for text in texts:
        if text.startswith(TAG_PREFIX) and ":" in text:
            key, value = text[len(TAG_PREFIX) :].split(":", 1)
            parsed[key] = value
    return parsed


def merge_tags(existing: list[Any], asset: dict[str, Any], resolution: str) -> list[str]:
    """*existing* tags with the Blendkit ones replaced by those of *asset*."""
    kept = [str(t) for t in existing or [] if str(t) != TAG_MARKER and not str(t).startswith(TAG_PREFIX)]
    return kept + asset_tags(asset, resolution)


# ── Asset data cache ─────────────────────────────────────────────────────────


def is_asset_id(value: str) -> bool:
    """Whether *value* is a plain asset id that can be used in a file name."""
    return bool(_ID_RE.fullmatch(value))


def _data_dir() -> str:
    from .prefs import prefs

    return os.path.join(prefs.global_dir_resolved(), "unreal_assets")


def remember_asset(asset: dict[str, Any]) -> None:
    """Keep the asset's search data so placed actors can be re-downloaded later."""
    version_id = str(asset.get("id") or "")
    if not is_asset_id(version_id):
        return
    try:
        os.makedirs(_data_dir(), exist_ok=True)
        path = os.path.join(_data_dir(), f"{version_id}.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(asset, fh)
    except (OSError, TypeError, ValueError) as exc:
        log.debug("Could not store asset data for %s: %s", version_id, exc)


def load_asset(version_id: str) -> dict[str, Any]:
    """Search data stored by :func:`remember_asset`, or ``{}``."""
    if not is_asset_id(version_id):
        return {}
    try:
        with open(os.path.join(_data_dir(), f"{version_id}.json"), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# ── Actors (editor thread) ───────────────────────────────────────────────────


def _level_actors() -> list[Any]:
    try:
        import unreal  # type: ignore[import-not-found]
    except ImportError:  # outside the editor (tests)
        return []
    subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    return list(subsystem.get_all_level_actors() or [])


def actor_info(actor: Any) -> dict[str, str]:
    try:
        return parse_tags(list(actor.tags))
    except Exception:
        return {}


def tag_actor(actor: Any, asset: dict[str, Any], resolution: str) -> None:
    """Store the asset's identity on *actor* and remember its search data."""
    if actor is None:
        return
    try:
        actor.set_editor_property("tags", merge_tags(list(actor.tags), asset, resolution))
    except Exception as exc:
        log.debug("Could not tag actor %s: %s", actor, exc)
    remember_asset(asset)


def blendkit_actors() -> list[tuple[Any, dict[str, str]]]:
    """``(actor, info)`` for every tagged actor in the editor level."""
    found = []
    for actor in _level_actors():
        info = actor_info(actor)
        if info.get(KEY_BASE_ID):
            found.append((actor, info))
    return found


def find_hdri_actor() -> Any:
    """The Blendkit HDRI Sky Light already in the level, or ``None``."""
    for actor, info in blendkit_actors():
        if info.get(KEY_TYPE) in ("hdr", "hdri"):
            return actor
    return None


def existing_source(version_id: str, resolution: str) -> str:
    """Root layer of a stage actor already placed for this version and resolution."""
    for actor, info in blendkit_actors():
        if info.get(KEY_VERSION_ID) != version_id or info.get(KEY_RESOLUTION) != resolution:
            continue
        try:
            layer = actor.get_editor_property("root_layer")
            path = str(getattr(layer, "file_path", "") or "")
        except Exception:
            continue
        if path and os.path.isfile(path):
            return path
    return ""


def selected_asset_actor() -> tuple[Any, dict[str, str]]:
    """First selected tagged actor and its info, or ``(None, {})``."""
    import unreal  # type: ignore[import-not-found]

    subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    for actor in subsystem.get_selected_level_actors() or []:
        info = actor_info(actor)
        if info.get(KEY_BASE_ID):
            return actor, info
    return None, {}


# ── Usage reports ────────────────────────────────────────────────────────────


def collect_present_assets() -> dict[str, int]:
    """``{assetBaseId: count}`` of Blendkit actors in the editor level."""
    counts: dict[str, int] = {}
    for actor, info in blendkit_actors():
        try:
            if actor.is_hidden_ed():
                continue
        except Exception:
            pass
        base_id = info[KEY_BASE_ID]
        counts[base_id] = counts.get(base_id, 0) + 1
    return counts


def level_uuid(world: Any = None) -> str:
    """Stable id of a saved level, derived from its package path."""
    try:
        if world is None:
            import unreal  # type: ignore[import-not-found]

            world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
        path = str(world.get_path_name())
    except Exception:
        return ""
    if not path or path.startswith("/Temp/"):
        return ""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "unreal-level:" + path))


def build_report(scene_id: str, event: str, counts: dict[str, int], now: float | None = None) -> dict[str, Any] | None:
    """Usage report in the Blender add-on's format, or ``None`` when not due.

    A level whose asset counts did not change is reported again only after
    :data:`SAVE_REPORT_HEARTBEAT_SECONDS`.

    Args:
        scene_id: Stable level id.
        event: Report event, e.g. ``save``.
        counts: ``{assetBaseId: usage count}``.
        now: Monotonic time, for tests.

    Returns:
        The report dict, or ``None``.
    """
    if not scene_id:
        return None
    now = time.monotonic() if now is None else now
    last = _last_reports.get((event, scene_id))
    if last is not None and last[1] == counts and now - last[0] < SAVE_REPORT_HEARTBEAT_SECONDS:
        return None
    _last_reports[(event, scene_id)] = (now, dict(counts))
    return {
        "scene": scene_id,
        "event": event,
        "assetusageSet": [
            {"asset": asset_id, "usageCount": count, "proximitySet": []} for asset_id, count in sorted(counts.items())
        ],
    }


def report_usage(event: str = "save", world: Any = None) -> bool:
    """Send a usage report for the level if due; ``True`` when one was sent."""
    from . import client_lib
    from .prefs import prefs

    if not prefs.send_usage_data:
        return False
    try:
        counts = collect_present_assets()
        if not counts:
            return False
        report = build_report(level_uuid(world), event, counts)
        if report is None:
            return False
        # Send off the editor thread; the Client answers immediately.
        threading.Thread(target=client_lib.report_usages, args=(report,), name="bk-usage-report", daemon=True).start()
        return True
    except Exception as exc:
        log.warning("Blendkit usage report failed: %s", exc)
        return False


def _on_post_save_world(save_flags: int, world: Any, success: bool) -> None:
    if success:
        report_usage("save", world)


def register_callbacks() -> None:
    """Report usage after every level save (editor thread)."""
    global _save_handle
    if _save_handle is not None:
        return
    try:
        import unreal  # type: ignore[import-not-found]

        subsystem = unreal.get_editor_subsystem(unreal.LevelEditorSubsystem)
        subsystem.on_post_save_world.add_callable(_on_post_save_world)
        _save_handle = subsystem
    except Exception as exc:
        log.warning("Could not register the Blendkit level-save callback: %s", exc)


def unregister_callbacks() -> None:
    global _save_handle
    if _save_handle is None:
        return
    try:
        _save_handle.on_post_save_world.remove_callable(_on_post_save_world)
    except Exception as exc:
        log.debug("Could not remove the level-save callback: %s", exc)
    _save_handle = None
