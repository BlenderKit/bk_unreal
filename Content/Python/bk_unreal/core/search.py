"""Search query building for Blendkit.

Turns UI state (asset type, search text, page) into the ``urlquery`` dict the Go
client expects, mirroring the Blender add-on's query construction.
"""

from __future__ import annotations

import logging
import urllib.parse
from typing import Any

from . import global_vars

log = logging.getLogger(__name__)

PAGE_SIZE = 24

ASSET_TYPES: tuple[tuple[str, str], ...] = (
    ("model", "Models"),
    ("material", "Materials"),
    ("scene", "Scenes"),
    ("hdr", "HDRIs"),
    ("printable", "Printables"),
)


# Defaults of the asset-bar Filters panel (snake_case of ``FBlendkitSearchFilters``).
FILTER_DEFAULTS: dict[str, Any] = {
    "free_only": False,
    "my_assets_only": False,
    "bookmarked_only": False,
    "quality_limit": 0,
    "license": "ANY",
    "animated_only": False,
    "texture_resolution": False,
    "texture_resolution_min": 256,
    "texture_resolution_max": 4096,
    "poly_count": False,
    "poly_count_min_k": 0,
    "poly_count_max_k": 0,
    "file_size": False,
    "file_size_min": 0,
    "file_size_max": 500,
    "style": "ANY",
    "condition": "UNSPECIFIED",
    "design_year": False,
    "design_year_min": 1950,
    "design_year_max": 2030,
    "geometry_nodes": False,
}

# Filters the server only understands for models (hidden in the panel for other types).
_MODEL_ONLY = ("poly_count", "style", "condition", "design_year", "geometry_nodes")


def normalize_filters(filters: dict[str, Any] | None) -> dict[str, Any]:
    """Return *filters* over :data:`FILTER_DEFAULTS`, dropping unknown keys and coercing types."""
    out = dict(FILTER_DEFAULTS)
    for key, default in FILTER_DEFAULTS.items():
        if not filters or key not in filters:
            continue
        value = filters[key]
        try:
            out[key] = (
                bool(value) if isinstance(default, bool) else int(value) if isinstance(default, int) else str(value)
            )
        except (TypeError, ValueError):
            log.debug("ignoring invalid filter %s=%r", key, value)
    return out


def filter_params(filters: dict[str, Any] | None, asset_type: str, user_id: int | str | None = None) -> dict[str, Any]:
    """Map Filters-panel state to search API parameters (same mapping as the Maya plugin).

    Args:
        filters: Panel state; missing keys take :data:`FILTER_DEFAULTS`.
        asset_type: Current asset type; model-only filters are ignored for others.
        user_id: Logged-in user id, used by "My assets only".

    Returns:
        Extra search parameters, e.g. ``{"is_free": "true", "quality_gte": 3}``.
    """
    f = normalize_filters(filters)
    model = asset_type == "model"
    extra: dict[str, Any] = {}
    if f["free_only"]:
        extra["is_free"] = "true"
    if f["quality_limit"] > 0:
        extra["quality_gte"] = f["quality_limit"]
    if f["license"] != "ANY":
        extra["license"] = f["license"]
    if f["animated_only"]:
        extra["animated"] = "True"
    if f["texture_resolution"]:
        if f["texture_resolution_min"] > 0:
            extra["textureResolutionMax_gte"] = f["texture_resolution_min"]
        if f["texture_resolution_max"] > 0:
            extra["textureResolutionMax_lte"] = f["texture_resolution_max"]
    if f["file_size"]:
        if f["file_size_min"] > 0:
            extra["files_size_gte"] = f["file_size_min"] * 1024 * 1024
        if f["file_size_max"] > 0:
            extra["files_size_lte"] = f["file_size_max"] * 1024 * 1024
    if model and f["poly_count"]:
        if f["poly_count_min_k"] > 0:
            extra["faceCount_gte"] = f["poly_count_min_k"] * 1000
        if f["poly_count_max_k"] > 0:
            extra["faceCount_lte"] = f["poly_count_max_k"] * 1000
    if model and f["style"] != "ANY":
        extra["modelStyle"] = f["style"]
    if model and f["condition"] != "UNSPECIFIED":
        extra["condition"] = f["condition"]
    if model and f["design_year"]:
        if f["design_year_min"] > 0:
            extra["designYear_gte"] = f["design_year_min"]
        if f["design_year_max"] > 0:
            extra["designYear_lte"] = f["design_year_max"]
    if model and f["geometry_nodes"]:
        extra["modifiers"] = "nodes"
    if f["bookmarked_only"]:
        extra["bookmarks_rating"] = 1
    if f["my_assets_only"] and user_id:
        extra["author_id"] = user_id
    return extra


def build_query(
    asset_type: str = "model",
    search_text: str = "",
    page: int = 1,
    page_size: int = PAGE_SIZE,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the search ``urlquery`` dict for the client's ``asset_search``."""
    query: dict[str, Any] = {
        "asset_type": asset_type,
        "page_size": page_size,
        "page": page,
    }
    if search_text.strip():
        query["query"] = search_text.strip()
    if extra:
        query.update(extra)
    return query


def build_search_url(query: dict[str, Any], next_url: str = "") -> str:
    """Return the full ``$SERVER/api/v1/search/?...`` URL for the Go client.

    The client GETs this string verbatim as the ``urlquery`` field of an
    ``/blender/asset_search`` request, so it must be an absolute URL. When
    *next_url* is given (cursor pagination) it is returned unchanged.
    """
    if next_url:
        return next_url

    asset_type = str(query.get("asset_type", "model"))
    search_text = str(query.get("query", "") or "").strip()
    page_size = int(query.get("page_size", PAGE_SIZE))
    order = str(query.get("order", "") or "")
    params = dict(query.get("filters") or {})
    free_first = str(params.pop("is_free", "")).lower() not in ("", "false", "0")

    if order:
        effective_order = order
    elif not search_text:
        effective_order = "-last_blend_upload,-last_zip_file_upload"
    else:
        effective_order = "_score"
    if free_first:
        # Same as Blender/Maya: free assets sort first rather than hiding paid ones.
        effective_order = "-is_free," + effective_order

    q_tokens: list[str] = []
    if search_text:
        q_tokens.append(urllib.parse.quote_plus(search_text))
    q_tokens.append(f"asset_type:{asset_type}")
    q_tokens.append("sexualizedContent:")
    # An author filter must also show that author's unvalidated uploads.
    if "author_id" not in params:
        q_tokens.append("verification_status:validated")
    q_tokens.append(f"order:{effective_order}")
    q_tokens.extend(f"{key}:{urllib.parse.quote_plus(str(value))}" for key, value in params.items())

    query_str = "+".join(q_tokens)
    if not search_text:  # server expects a leading separator when query is empty
        query_str = "+" + query_str

    try:
        from .. import _version

        ver = _version.get_version()
    except Exception:
        ver = "0.1.dev"

    other = {
        "dict_parameters": 1,
        "page_size": page_size,
        "addon_version": ver,
        "addon_type": "unreal",
    }
    return f"{global_vars.SERVER}/api/v1/search/?query={query_str}&{urllib.parse.urlencode(other)}"
