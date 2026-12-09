"""追加出力 (GeoJSON / KML / Markdown / 単体 HTML / 経路 URL) のテスト。

位置が確認できていない施設に座標を付けない、調査結果の文字列で出力を壊さない、の 2 点を固定する。
"""

import json
import urllib.parse
import xml.etree.ElementTree as ET

import exports

HOSTILE = '</script><script>alert(1)</script> & "引用" <b>太字</b>'


def _data(n_mapped=3, extra=None):
    spots = []
    for i in range(1, n_mapped + 1):
        spots.append(
            {
                "sid": f"s{i}",
                "name": f"店{i}",
                "category": "鮨",
                "address": f"東京都中央区銀座{i}-1-1",
                "rating": "3.5",
                "key_topics": ["個室あり"],
                "url": "https://example.com/" + str(i),
                "geocoded": True,
                "lat": 35.67 + i * 0.001,
                "lon": 139.76 + i * 0.001,
                "reviews": ["よかった"],
                "review_sources": ["https://example.com/review"],
            }
        )
    spots.append({"sid": "sx", "name": "位置未確認の店", "address": "", "lat": 35.0, "lon": 139.0, "geocoded": False})
    spots += extra or []
    return {
        "meta": {"area": "銀座", "theme": "個室鮨", "scouted_at": "2026-12-09", "summary_text": "概要", "findings": ["所見"]},
        "spots": spots,
    }


# ---------------------------------------------------------------- GeoJSON / KML
def test_geojson_only_contains_geocoded_spots_in_lon_lat_order():
    geo = exports.build_geojson(_data())
    assert geo["type"] == "FeatureCollection"
    assert [f["properties"]["name"] for f in geo["features"]] == ["店1", "店2", "店3"]
    lon, lat = geo["features"][0]["geometry"]["coordinates"]
    assert 139 < lon < 140 and 35 < lat < 36, "GeoJSON は [経度, 緯度] の順"
    assert geo["features"][2]["properties"]["rank"] == 3


def test_kml_is_well_formed_even_with_hostile_text():
    data = _data(extra=[{"name": HOSTILE, "address": HOSTILE, "geocoded": True, "lat": 35.6, "lon": 139.7}])
    root = ET.fromstring(exports.build_kml(data))
    ns = {"k": "http://www.opengis.net/kml/2.2"}
    names = [e.text for e in root.findall(".//k:Placemark/k:name", ns)]
    assert len(names) == 4 and names[-1].endswith(HOSTILE)
    assert not any("位置未確認" in n for n in names)
    assert root.find(".//k:Placemark/k:Point/k:coordinates", ns).text.startswith("139.761000,35.671000")


def test_non_http_urls_are_dropped_from_exports():
    data = _data(n_mapped=0, extra=[{"name": "店", "url": "javascript:alert(1)", "geocoded": True, "lat": 35.6, "lon": 139.7}])
    assert exports.build_geojson(data)["features"][0]["properties"]["url"] == ""
    assert "javascript:" not in exports.build_kml(data)
    assert "javascript:" not in exports.build_standalone_html(data)


# ---------------------------------------------------------------- 経路
def test_route_needs_at_least_two_mapped_spots():
    assert exports.build_route_urls(_data(n_mapped=1)["spots"]) == []


def test_route_is_split_into_legs_that_share_an_endpoint():
    spots = _data(n_mapped=9)["spots"]
    legs = exports.build_route_urls(spots)
    assert len(legs) == 2
    assert all(len(leg["ranks"]) <= exports.ROUTE_STOPS_PER_LEG for leg in legs)
    assert legs[0]["ranks"][-1] == legs[1]["ranks"][0], "前の到着地が次の出発地"
    assert sorted({r for leg in legs for r in leg["ranks"]}) == list(range(1, 10)), "位置未確認の店は経路に入れない"

    query = urllib.parse.parse_qs(urllib.parse.urlsplit(legs[0]["url"]).query)
    assert query["travelmode"] == ["walking"]
    assert query["origin"] == ["店1 東京都中央区銀座1-1-1"]
    assert len(query["waypoints"][0].split("|")) == exports.ROUTE_STOPS_PER_LEG - 2


def test_walking_order_starts_at_the_top_spot_and_goes_to_the_nearest():
    spots = [
        {"name": "起点", "geocoded": True, "lat": 35.0, "lon": 139.0},
        {"name": "遠い", "geocoded": True, "lat": 35.5, "lon": 139.0},
        {"name": "近い", "geocoded": True, "lat": 35.01, "lon": 139.0},
    ]
    assert [s["name"] for s in exports.order_for_walking(spots)] == ["起点", "近い", "遠い"]


def test_map_links_fall_back_to_search_when_not_geocoded():
    spot = {"name": "店", "address": "東京都中央区銀座1-1-1", "lat": 35.0, "lon": 139.0, "geocoded": False}
    assert "ll=" not in exports.apple_maps_url(spot)
    assert "query=" in exports.google_maps_url(spot)


# ---------------------------------------------------------------- Markdown
def test_markdown_has_frontmatter_and_does_not_break_tables():
    data = _data(n_mapped=1, extra=[{"name": "縦棒|のある店\n改行", "address": "住所|住所"}])
    md = exports.build_markdown(data)
    assert md.startswith("---\n")
    front = md.split("---\n")[1]
    assert 'area: "銀座"' in front and 'theme: "個室鮨"' in front
    table_rows = [line for line in md.splitlines() if line.startswith("|")]
    assert table_rows, "一覧表がある"
    assert len({line.count("|") for line in table_rows}) == 1, "セル内の | や改行で列がずれない"


# ---------------------------------------------------------------- 単体 HTML
def test_standalone_html_embeds_data_without_letting_it_escape_the_script():
    data = _data(n_mapped=2, extra=[{"name": HOSTILE, "category": HOSTILE, "reviews": [HOSTILE]}])
    data["meta"]["summary_text"] = HOSTILE
    html = exports.build_standalone_html(data)

    start = html.index('<script type="application/json" id="scout-data">') + len(
        '<script type="application/json" id="scout-data">'
    )
    end = html.index("</script>", start)
    embedded = html[start:end]
    assert "<" not in embedded and ">" not in embedded, "データ中の < > は必ずエスケープされる"
    payload = json.loads(embedded)
    assert payload["spots"][-1]["name"] == HOSTILE, "中身は欠けずに復元できる"
    assert "alert(1)" not in html.replace(embedded, ""), "データ以外の場所に調査結果の文字列を書き出さない"


def test_standalone_html_is_self_contained_except_for_map_tiles():
    html = exports.build_standalone_html(_data())
    assert "<script src=" not in html and '<link rel="stylesheet"' not in html
    assert "cyberjapandata.gsi.go.jp" in html, "地図タイルは国土地理院から読む"
    assert "国土地理院" in html, "出典表示がある"
    assert 'name="referrer" content="no-referrer"' in html


def test_standalone_payload_keeps_coordinates_only_for_geocoded_spots():
    payload = exports._standalone_payload(_data())
    by_name = {s["name"]: s for s in payload["spots"]}
    assert by_name["店1"]["lat"] is not None
    assert by_name["位置未確認の店"].get("lat") is None


def test_writers_create_files(tmp_path):
    data = _data()
    assert json.loads(exports.write_geojson(data, tmp_path / "a.geojson").read_text(encoding="utf-8"))["features"]
    assert exports.write_kml(data, tmp_path / "a.kml").read_text(encoding="utf-8").startswith("<?xml")
    assert exports.write_markdown(data, tmp_path / "a.md").stat().st_size > 0
    assert exports.write_standalone_html(data, tmp_path / "a.html").read_text(encoding="utf-8").startswith("<!DOCTYPE html>")
