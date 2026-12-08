"""Search query construction."""

from __future__ import annotations

import pytest
from bk_unreal.core import search


def test_build_query_defaults() -> None:
    query = search.build_query()
    assert query["asset_type"] == "model"
    assert query["page"] == 1
    assert query["page_size"] == search.PAGE_SIZE
    assert "query" not in query  # empty search text omitted


def test_build_query_with_text() -> None:
    query = search.build_query(asset_type="material", search_text="  wood  ", page=3)
    assert query["asset_type"] == "material"
    assert query["query"] == "wood"
    assert query["page"] == 3


def test_asset_types_nonempty() -> None:
    assert search.ASSET_TYPES
    assert all(len(pair) == 2 for pair in search.ASSET_TYPES)


@pytest.mark.parametrize(
    "order",
    [
        "-created",
        "created",
        "-bookmarks",
        "bookmarks",
        "-score",
        "score",
        "-working_hours",
        "working_hours",
        "-quality",
        "quality",
    ],
)
@pytest.mark.parametrize("text", ["", "chair"])
def test_explicit_order_overrides_default(order, text) -> None:
    query = search.build_query(search_text=text, extra={"order": order})
    assert f"+order:{order}&" in search.build_search_url(query)


@pytest.mark.parametrize(
    ("text", "expected"),
    [("", "-last_blend_upload,-last_zip_file_upload"), ("chair", "_score")],
)
def test_default_order_remains_dynamic(text, expected) -> None:
    query = search.build_query(search_text=text, extra={"order": ""})
    assert f"+order:{expected}&" in search.build_search_url(query)


def test_filter_params_match_maya_mapping() -> None:
    params = search.filter_params(
        {
            "quality_limit": 3,
            "license": "ROYALTY_FREE",
            "texture_resolution": True,
            "texture_resolution_min": 1024,
            "texture_resolution_max": 2048,
            "file_size": True,
            "file_size_min": 0,
            "file_size_max": 10,
            "poly_count": True,
            "poly_count_max_k": 50,
            "condition": "NEW",
            "geometry_nodes": True,
            "bookmarked_only": True,
        },
        "model",
    )
    assert params == {
        "quality_gte": 3,
        "license": "ROYALTY_FREE",
        "textureResolutionMax_gte": 1024,
        "textureResolutionMax_lte": 2048,
        "files_size_lte": 10 * 1024 * 1024,
        "faceCount_lte": 50000,
        "condition": "NEW",
        "modifiers": "nodes",
        "bookmarks_rating": 1,
    }


def test_filter_params_skip_disabled_and_model_only() -> None:
    assert search.filter_params({"texture_resolution": False, "style": "ANIME", "poly_count": True}, "material") == {}
    assert search.filter_params(None, "model") == {}
    assert search.filter_params({"my_assets_only": True}, "model") == {}  # logged out


def test_filters_reach_search_url() -> None:
    query = search.build_query(extra={"order": "", "filters": {"is_free": "true", "quality_gte": 3}})
    url = search.build_search_url(query)
    assert "+order:-is_free,-last_blend_upload,-last_zip_file_upload+" in url
    assert "+quality_gte:3&" in url
    assert "is_free:" not in url
    assert "verification_status:validated" in url


def test_author_filter_includes_unvalidated() -> None:
    url = search.build_search_url(search.build_query(extra={"filters": {"author_id": 77}}))
    assert "author_id:77" in url
    assert "verification_status" not in url
