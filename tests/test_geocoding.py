"""国土地理院の住所検索の結果の扱い。

実測で分かった 2 つの落とし穴を固定する。
  1. 都道府県の無い住所は全国の同名地点が返る (「新橋2-15-5」-> 宮城県, 山形県, 東京都)
  2. 住所の途中までしか一致しないと市区町村の代表点が返る
     (「東京都港区銀座8-7-6」-> 「東京都港区」)。施設の位置ではない
"""

import io
import json

import pytest

import geocoding


def _gsi(*rows):
    body = json.dumps(
        [{"geometry": {"coordinates": [lon, lat]}, "properties": {"title": title}} for title, lat, lon in rows]
    ).encode("utf-8")

    class _Res(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    return lambda *a, **k: _Res(body)


@pytest.mark.parametrize(
    "title",
    ["東京都港区", "東京都新宿区", "東京都新島村", "大阪府大阪市北区", "北海道虻田郡ニセコ町", "東京都", "横浜市", ""],
)
def test_municipality_level_titles_are_coarse(title):
    assert geocoding.is_coarse_match(title)


@pytest.mark.parametrize(
    "title",
    [
        "東京都港区新橋",
        "東京都港区新橋二丁目１５番",
        "東京都中央区日本橋人形町",
        "東京都千代田区有楽町",
        "宮城県石巻市新橋２番１５号",
        "東京都中央区銀座八丁目７番６号",
    ],
)
def test_town_level_titles_are_not_coarse(title):
    assert not geocoding.is_coarse_match(title)


def test_candidates_keep_every_same_name_place_in_order(monkeypatch):
    monkeypatch.setattr(
        geocoding.urllib.request,
        "urlopen",
        _gsi(
            ("宮城県石巻市新橋２番１５号", 38.438686, 141.290115),
            ("山形県酒田市新橋二丁目１５番", 38.917286, 139.855957),
            ("東京都港区新橋二丁目１５番", 35.666443, 139.756134),
        ),
    )
    assert geocoding.geocode_candidates("新橋2-15-5") == [
        (38.438686, 141.290115),
        (38.917286, 139.855957),
        (35.666443, 139.756134),
    ]


def test_municipality_fallback_is_not_used_as_a_position(monkeypatch):
    monkeypatch.setattr(geocoding.urllib.request, "urlopen", _gsi(("東京都港区", 35.658054, 139.751663)))
    assert geocoding.geocode_candidates("東京都港区銀座8-7-6") == []
    assert geocoding.geocode_address("東京都港区銀座8-7-6") is None


def test_geocode_address_returns_the_first_precise_candidate(monkeypatch):
    monkeypatch.setattr(
        geocoding.urllib.request,
        "urlopen",
        _gsi(("東京都新宿区", 35.69389, 139.703613), ("東京都中央区銀座八丁目７番６号", 35.668453, 139.761292)),
    )
    assert geocoding.geocode_address("銀座8-7-6") == (35.668453, 139.761292)


def test_network_failure_returns_nothing(monkeypatch):
    def _boom(*a, **k):
        raise OSError("down")

    monkeypatch.setattr(geocoding.urllib.request, "urlopen", _boom)
    assert geocoding.geocode_candidates("東京都港区新橋2-15-5") == []
    assert geocoding.geocode_address("東京都港区新橋2-15-5") is None
