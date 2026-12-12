"""レポート生成の回帰テスト。

修正前は reviews_count が文字列だと ValueError: Cannot specify ',' with 's' で
Word 生成が丸ごと落ちていた (LLM は「350件」等を返しうる)。
"""

import copy

import pytest
from conftest import SAMPLE_DATA
from docx import Document

import report_engine
from report_engine import as_int, generate_full_report_pack


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """地図タイル取得と住所ジオコーディングを止め、テストを外部依存なしにする"""
    monkeypatch.setattr(report_engine, "geocode_address", lambda _addr: None)

    def _no_tiles(*args, **kwargs):
        raise OSError("network disabled in tests")

    monkeypatch.setattr(report_engine.urllib.request, "urlopen", _no_tiles)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(350, 350), ("350件", 350), ("約 1,200", 1200), ("", 0), (None, 0), (12.7, 12), (True, 0), ("不明", 0)],
)
def test_as_int_normalises_llm_values(raw, expected):
    assert as_int(raw) == expected


def test_string_reviews_count_does_not_crash(tmp_path):
    data = copy.deepcopy(SAMPLE_DATA)
    data["spots"][0]["reviews_count"] = "350件"
    data["spots"][1]["reviews_count"] = None
    pack = generate_full_report_pack(data, tmp_path)
    assert pack["docx_path"].exists()


def test_generates_every_artifact(tmp_path, monkeypatch):
    """住所を解決できる場合は地図を含む全成果物が揃うこと"""
    monkeypatch.setattr(report_engine, "geocode_address", lambda _addr: (35.6719, 139.7648))
    pack = generate_full_report_pack(copy.deepcopy(SAMPLE_DATA), tmp_path)
    for key in ("docx_path", "mobile_docx_path", "csv_path", "map_path"):
        assert pack[key] is not None and pack[key].exists(), f"{key} が生成されていない"
    assert len(list(tmp_path.glob("*.docx"))) == 2, "互換用の重複 docx が復活している"


def test_unresolvable_addresses_are_not_given_invented_coordinates(tmp_path):
    """ジオコーディングできないスポットに『それらしい座標』を与えて地図に載せないこと。

    修正前は黄金角の散布で架空の緯度経度を作り、実在店名を実在しない位置に
    『出典: 国土地理院標準地図』付きで描いていた。
    """
    data = copy.deepcopy(SAMPLE_DATA)
    pack = generate_full_report_pack(data, tmp_path)
    assert pack["map_path"] is None, "座標不明なのに地図を作っている"
    for s in data["spots"]:
        assert "lat" not in s and "lon" not in s, f"{s['name']} に架空座標が付与された"
        assert s.get("geocoded") is False


def test_map_includes_only_geocoded_spots(tmp_path, monkeypatch):
    """一部だけ解決できた場合、解決できた分だけが地図に載ること"""
    resolved = {"東京都中央区銀座1-1-1": (35.6719, 139.7648)}
    monkeypatch.setattr(report_engine, "geocode_address", lambda addr: resolved.get(addr))
    data = copy.deepcopy(SAMPLE_DATA)
    pack = generate_full_report_pack(data, tmp_path)
    assert pack["map_path"] is not None
    assert [s.get("geocoded") for s in data["spots"]] == [True, False]


def _spy_canvas_and_tiles(monkeypatch):
    from PIL import Image

    sizes, tiles = [], []
    real_new = Image.new

    def _new(mode, size, *args, **kwargs):
        sizes.append(size)
        return real_new(mode, size, *args, **kwargs)

    def _urlopen(req, *args, **kwargs):
        z, x, y = req.full_url.rsplit("/", 3)[1:]
        tiles.append((int(z), int(x), int(y.split(".")[0])))
        raise OSError("network disabled in tests")

    monkeypatch.setattr(report_engine.Image, "new", _new)
    monkeypatch.setattr(report_engine.urllib.request, "urlopen", _urlopen)
    limit = report_engine.MAP_MAX_TILES * 256
    return lambda: [s for s in sizes if s[0] % 256 == 0 and s[1] % 256 == 0], tiles, limit


def test_map_zooms_out_to_cover_spots_far_apart(tmp_path, monkeypatch):
    """遠く離れたスポットが混ざっても、地図は一定の大きさで全スポットを収めること。

    修正前は縮尺を 14 までしか下げず、東京と宮城にまたがる地図で数十億画素の
    キャンバスを確保しようとして 2 GiB のコンテナがメモリ不足で落ちた。
    """
    canvases, tiles, limit = _spy_canvas_and_tiles(monkeypatch)
    spots = [
        {"name": "新橋", "lat": 35.666, "lon": 139.756},
        {"name": "宮城", "lat": 38.438, "lon": 141.290},
    ]
    out = report_engine.generate_spots_map_image(spots, tmp_path / "map.jpg")
    assert out is not None and out.exists()
    assert canvases() and all(w <= limit and h <= limit for w, h in canvases())
    zoom = tiles[0][0]
    requested = {(x, y) for _, x, y in tiles}
    for s in spots:
        x, y = report_engine.deg2num(s["lat"], s["lon"], zoom)
        assert (int(x), int(y)) in requested, f"{s['name']} が地図の外にある"


def test_map_canvas_has_a_hard_size_limit(tmp_path, monkeypatch):
    """最小縮尺でも収まらない広がりでも、キャンバスは上限を超えない"""
    canvases, _, limit = _spy_canvas_and_tiles(monkeypatch)
    spots = [{"name": "北", "lat": 60.0, "lon": -150.0}, {"name": "南", "lat": -40.0, "lon": 170.0}]
    report_engine.generate_spots_map_image(spots, tmp_path / "map.jpg")
    assert canvases() and all(w <= limit and h <= limit for w, h in canvases())


def test_map_does_not_regeocode_positions_the_area_check_rejected(tmp_path, monkeypatch):
    """エリア照合で同名の別地点しか無いと分かった住所を、地図で引き直して描かないこと"""
    asked = []

    def _geocode(addr):
        asked.append(addr)
        return (38.438686, 141.290115)  # 宮城県 (先頭候補)

    monkeypatch.setattr(report_engine, "geocode_address", _geocode)
    spots = [
        {"name": "新橋", "lat": 35.666, "lon": 139.756},
        {"name": "同名の別地点のみ", "address": "新橋9-9-9", "position_unconfirmed": True},
    ]
    report_engine.generate_spots_map_image(spots, tmp_path / "map.jpg")
    assert asked == []
    assert spots[1]["geocoded"] is False
    assert "lat" not in spots[1]


@pytest.mark.parametrize(
    ("raw", "must_not_contain"),
    [("../../pwned", ".."), ("a/b", "/"), ("x\\y", "\\"), ("con:1", ":")],
)
def test_filename_component_is_sanitised(raw, must_not_contain):
    assert must_not_contain not in report_engine.safe_filename_component(raw)


def test_area_theme_cannot_escape_output_dir(tmp_path):
    """area/theme をファイル名に直結して出力先の外へ書けないこと (書き込み側の traversal)"""
    job = tmp_path / "job"
    job.mkdir()
    data = copy.deepcopy(SAMPLE_DATA)
    data["meta"]["area"] = "../../pwned"
    data["meta"]["theme"] = "../evil"
    pack = generate_full_report_pack(data, job)
    for key in ("docx_path", "mobile_docx_path", "csv_path"):
        assert pack[key].resolve().parent == job.resolve(), f"{key} が job_dir の外に出た"
    assert not list(tmp_path.glob("*pwned*")), "job_dir の外にファイルが生成された"


def test_spots_without_photos_render_cleanly(tmp_path):
    """写真が無いとき、空の写真枠や『写真準備中』を出さないこと"""
    pack = generate_full_report_pack(copy.deepcopy(SAMPLE_DATA), tmp_path)
    doc = Document(str(pack["docx_path"]))
    assert "写真準備中" not in "\n".join(p.text for p in doc.paragraphs)
    # 写真テーブル(2行×N列)が無いので、表は諸元テーブルとコールアウトのみ
    assert all(len(t.rows) != 2 or len(t.columns) != 2 or t.cell(0, 0).text for t in doc.tables)


def test_sources_are_cited_in_report(tmp_path):
    pack = generate_full_report_pack(copy.deepcopy(SAMPLE_DATA), tmp_path)
    text = "\n".join(p.text for p in Document(str(pack["docx_path"])).paragraphs)
    assert "調査の出典" in text
    assert "銀座 個室 鮨" in text


def test_key_topics_are_rendered(tmp_path):
    """CSV にしか出ていなかった特徴キーワードが Word にも載ること"""
    pack = generate_full_report_pack(copy.deepcopy(SAMPLE_DATA), tmp_path)
    for path in (pack["docx_path"], pack["mobile_docx_path"]):
        doc = Document(str(path))
        blob = "\n".join(p.text for p in doc.paragraphs)
        blob += "\n".join(c.text for t in doc.tables for r in t.rows for c in r.cells)
        assert "個室あり" in blob, f"{path.name} に key_topics が出ていない"


def test_review_heading_matches_actual_count(tmp_path):
    """『厳選8件』と書いておいて実際は少ない、という食い違いを作らないこと"""
    data = copy.deepcopy(SAMPLE_DATA)
    data["spots"][0]["reviews"] = ["口コミA", "口コミB"]
    pack = generate_full_report_pack(data, tmp_path)
    text = "\n".join(p.text for p in Document(str(pack["mobile_docx_path"])).paragraphs)
    assert "（2件）" in text
    assert "8件" not in text


def test_all_ten_reviews_reach_both_word_reports(tmp_path):
    """口コミは 1 施設 10 件まで集める。スマホ版で 8 件に切り詰めないこと"""
    data = copy.deepcopy(SAMPLE_DATA)
    data["spots"][0]["reviews"] = [f"口コミ{i:02d}の要約" for i in range(1, 11)]
    data["spots"][0]["review_sources"] = [f"https://example.com/r/{i}" for i in range(1, 11)]
    pack = generate_full_report_pack(data, tmp_path)
    for path in (pack["docx_path"], pack["mobile_docx_path"]):
        doc = Document(str(path))
        blob = "\n".join(p.text for p in doc.paragraphs)
        blob += "\n".join(c.text for t in doc.tables for r in t.rows for c in r.cells)
        assert "口コミ10の要約" in blob, f"{path.name} に 10 件目が出ていない"
        assert "（10件）" in blob


def test_csv_has_header_and_one_row_per_spot(tmp_path):
    pack = generate_full_report_pack(copy.deepcopy(SAMPLE_DATA), tmp_path)
    lines = pack["csv_path"].read_text(encoding="utf-8-sig").strip().splitlines()
    assert len(lines) == 1 + len(SAMPLE_DATA["spots"])
