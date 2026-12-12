"""v4 で増えた API (履歴・横断検索・共有・注記・進捗ストリーム・画面配信) のテスト。

「鍵なしで見えない」「共有リンクでは書き換えられない」「失敗した調査は何も残さない」を固定する。
"""

import json
import re

import pytest
from conftest import TEST_PASSWORD
from PIL import Image

AUTH = {"X-Scout-Key": TEST_PASSWORD}
BODY = {"area": "銀座", "theme": "個室鮨", "password": TEST_PASSWORD}


def _run(client, **overrides):
    res = client.post("/api/scout/instant", json={**BODY, **overrides})
    assert res.status_code == 200, res.text
    return res.json()


def _token(result):
    return re.search(r"[?&]t=([0-9a-f]+)", result["share_url"]).group(1)


# ---------------------------------------------------------------- 認証
@pytest.mark.parametrize(
    "method, path",
    [
        ("GET", "/api/session"),
        ("GET", "/api/reports"),
        ("GET", "/api/spots"),
        ("GET", "/api/scout/jobs/20261209_000000_aaaaaa"),
        ("PATCH", "/api/reports/20261209_000000_aaaaaa"),
        ("DELETE", "/api/reports/20261209_000000_aaaaaa"),
    ],
)
def test_new_endpoints_require_the_access_key_in_a_header(client, method, path):
    kwargs = {"json": {"pinned": True}} if method == "PATCH" else {}
    assert client.request(method, path, **kwargs).status_code == 401
    assert client.request(method, path, headers={"X-Scout-Key": "wrong"}, **kwargs).status_code == 401
    # クエリ文字列の鍵は受け付けない (URL はログや履歴に残るため)
    assert client.request(method, f"{path}?password={TEST_PASSWORD}", **kwargs).status_code == 401


@pytest.mark.parametrize(
    "method, path",
    [
        ("GET", "/api/session"),
        ("GET", "/api/reports"),
        ("GET", "/api/spots"),
        ("GET", "/api/reports/20261209_000000_aaaaaa"),
        ("PATCH", "/api/reports/20261209_000000_aaaaaa"),
        ("DELETE", "/api/reports/20261209_000000_aaaaaa"),
        ("POST", "/api/scout/stream"),
    ],
)
def test_new_endpoints_fail_closed_when_password_unset(unconfigured_client, method, path):
    kwargs = {"json": {**BODY, "pinned": True}} if method in ("PATCH", "POST") else {}
    res = unconfigured_client.request(method, path, headers={"X-Scout-Key": ""}, **kwargs)
    assert res.status_code == 503


def test_japanese_access_key_works_in_header(monkeypatch, tmp_path):
    """ブラウザは非 ASCII のヘッダー値を UTF-8 バイト列のまま送る (latin-1 として届く)"""
    from conftest import _reload_app
    from fastapi.testclient import TestClient

    client = TestClient(_reload_app(monkeypatch, tmp_path, "合言葉123").app)
    assert client.get("/api/session", headers={"X-Scout-Key": "合言葉123".encode()}).status_code == 200
    assert client.get("/api/session", headers={"X-Scout-Key": "合言葉124".encode()}).status_code == 401


def test_session_reports_storage_state(client, stub_research):
    session = client.get("/api/session", headers=AUTH).json()
    assert session["storage"] == "ephemeral" and session["reports_count"] == 0
    assert [s["key"] for s in session["stages"]][0] == "search"
    _run(client)
    assert client.get("/api/session", headers=AUTH).json()["reports_count"] == 1


# ---------------------------------------------------------------- 履歴・検索
def test_reports_are_listed_and_searchable(client, stub_research):
    result = _run(client)
    listing = client.get("/api/reports", headers=AUTH).json()
    assert [r["job_id"] for r in listing["reports"]] == [result["job_id"]]
    assert listing["reports"][0]["spots_count"] == 2
    assert listing["storage"] == "ephemeral"

    assert len(client.get("/api/reports", params={"q": "ぎんざ"}, headers=AUTH).json()["reports"]) == 0
    assert len(client.get("/api/reports", params={"q": "銀座 すし"}, headers=AUTH).json()["reports"]) == 1
    assert len(client.get("/api/reports", params={"q": "サウナ"}, headers=AUTH).json()["reports"]) == 0


def test_spots_are_searchable_across_reports(client, stub_research):
    _run(client)
    _run(client, theme="接待")
    spots = client.get("/api/spots", headers=AUTH).json()["spots"]
    assert len(spots) == 2, "同じ施設は 1 件にまとめる"
    assert len(spots[0]["reports"]) == 2
    hits = client.get("/api/spots", params={"q": "二番"}, headers=AUTH).json()["spots"]
    assert [s["name"] for s in hits] == ["テスト鮨 二番"]


# ---------------------------------------------------------------- レポート表示・共有
def test_report_opens_with_key_or_share_token(client, stub_research):
    result = _run(client)
    job_id = result["job_id"]

    full = client.get(f"/api/reports/{job_id}", headers=AUTH).json()
    assert full["can_edit"] is True
    assert [s["sid"] for s in full["spots"]] == ["s1", "s2"]
    assert full["meta"]["summary_text"] == "テスト用の調査概要。"
    assert full["spots"][0]["lat"] == pytest.approx(35.674, abs=0.01)
    assert full["spots"][1]["lat"] is None, "位置を確認していない施設に座標を付けない"
    assert full["job"]["mapped_count"] == 1
    assert "path" not in json.dumps(full["spots"]), "サーバー内のパスを画面へ出さない"

    shared = client.get(f"/api/reports/{job_id}", params={"t": _token(result)}).json()
    assert shared["can_edit"] is False
    assert len(shared["spots"]) == 2


def test_report_access_is_checked_before_existence(client, stub_research):
    result = _run(client)
    missing = "20200101_000000_abcdef"
    assert client.get(f"/api/reports/{result['job_id']}").status_code == 403
    assert client.get(f"/api/reports/{missing}").status_code == 403, "未認証で存在の有無を言い当てられない"
    assert client.get(f"/api/reports/{missing}", params={"t": _token(result)}).status_code == 403
    assert client.get(f"/api/reports/{missing}", headers=AUTH).status_code == 404


def test_share_token_is_read_only_and_hides_private_notes(client, stub_research):
    result = _run(client)
    job_id, token = result["job_id"], _token(result)
    patch = {"pinned": True, "spots": {"s1": {"fav": True, "memo": "社内メモ"}}}
    assert client.patch(f"/api/reports/{job_id}", json=patch, headers=AUTH).status_code == 200

    shared = client.get(f"/api/reports/{job_id}", params={"t": token})
    assert "社内メモ" not in shared.text, "共有リンクにメモを出さない"
    assert shared.json()["annotations"] == {"pinned": False, "spots": {}}

    assert client.patch(f"/api/reports/{job_id}", params={"t": token}, json={"pinned": False}).status_code == 401
    assert client.delete(f"/api/reports/{job_id}", params={"t": token}).status_code == 401
    assert client.get("/api/reports", params={"t": token}).status_code == 401


# ---------------------------------------------------------------- 注記・削除
def test_pin_favorite_and_memo_roundtrip(client, stub_research):
    job_id = _run(client)["job_id"]
    res = client.patch(
        f"/api/reports/{job_id}",
        json={"pinned": True, "spots": {"s2": {"fav": True, "memo": "予約済み"}, "s99": {"fav": True}}},
        headers=AUTH,
    )
    assert res.json()["annotations"] == {"pinned": True, "spots": {"s2": {"fav": True, "memo": "予約済み"}}}

    assert client.get("/api/reports", params={"pinned": "true"}, headers=AUTH).json()["reports"][0]["fav_count"] == 1
    favs = client.get("/api/spots", params={"fav": "true"}, headers=AUTH).json()["spots"]
    assert [(s["name"], s["memo"]) for s in favs] == [("テスト鮨 二番", "予約済み")]
    assert client.get(f"/api/reports/{job_id}", headers=AUTH).json()["annotations"]["pinned"] is True


def test_patch_and_delete_of_missing_report_are_404(client):
    missing = "20200101_000000_abcdef"
    assert client.patch(f"/api/reports/{missing}", json={"pinned": True}, headers=AUTH).status_code == 404
    assert client.delete(f"/api/reports/{missing}", headers=AUTH).status_code == 404
    for bad in ("..", "not-a-job", "20200101_000000_ABCDEF"):
        assert client.patch(f"/api/reports/{bad}", json={"pinned": True}, headers=AUTH).status_code in (404, 405), bad
        assert client.delete(f"/api/reports/{bad}", headers=AUTH).status_code in (404, 405), bad


def test_delete_removes_report_files_and_listing(client, app_module, stub_research):
    result = _run(client)
    job_id = result["job_id"]
    assert client.delete(f"/api/reports/{job_id}", headers=AUTH).json() == {"deleted": job_id}
    assert not (app_module.OUTPUTS_DIR / job_id).exists()
    assert client.get("/api/reports", headers=AUTH).json()["reports"] == []
    assert client.get(result["csv_url"]).status_code == 404


def test_pinned_reports_survive_cleanup(client, app_module, stub_research, monkeypatch):
    monkeypatch.setenv("SCOUT_MAX_REPORTS", "1")
    first = _run(client)["job_id"]
    client.patch(f"/api/reports/{first}", json={"pinned": True}, headers=AUTH)
    second = _run(client, theme="接待")["job_id"]
    third = _run(client, theme="ランチ")["job_id"]
    remaining = {r["job_id"] for r in client.get("/api/reports", headers=AUTH).json()["reports"]}
    assert first in remaining and third in remaining and second not in remaining


# ---------------------------------------------------------------- 成果物
@pytest.mark.parametrize(
    "key, content_type",
    [
        ("html_url", "text/html"),
        ("geojson_url", "application/geo+json"),
        ("kml_url", "application/vnd.google-earth.kml+xml"),
        ("md_url", "text/markdown"),
        ("json_url", "application/json"),
        ("csv_url", "text/csv"),
        ("zip_url", "application/zip"),
    ],
)
def test_every_listed_artifact_downloads(client, stub_research, key, content_type):
    result = _run(client)
    assert result.get(key), f"{key} が応答に無い"
    res = client.get(result[key])
    assert res.status_code == 200
    assert res.headers["content-type"].startswith(content_type)
    assert len(res.content) > 0


def test_html_report_is_served_sandboxed(client, stub_research):
    """調査結果を含む HTML を自サイトの権限で動かさない (localStorage の鍵を読ませない)"""
    res = client.get(_run(client)["html_url"])
    csp = res.headers["content-security-policy"]
    assert csp.startswith("sandbox") and "allow-same-origin" not in csp


def test_photo_download_only_accepts_generated_names(client, app_module, stub_research):
    result = _run(client)
    job_id, token = result["job_id"], _token(result)
    job_dir = app_module.OUTPUTS_DIR / job_id
    (job_dir / "spot1_photo_1.jpg").write_bytes(b"\xff\xd8\xff\xd9")

    ok = client.get(f"/api/download/{job_id}/photo", params={"t": token, "name": "spot1_photo_1.jpg"})
    assert ok.status_code == 200 and ok.headers["content-type"] == "image/jpeg"
    for name in ("data.json", ".job.json", "../.annotations.json", "spot1_photo_1.jpg/..", "x_photo_1.png"):
        res = client.get(f"/api/download/{job_id}/photo", params={"t": token, "name": name})
        assert res.status_code == 404, name
    assert client.get(f"/api/download/{job_id}/photo", params={"name": "spot1_photo_1.jpg"}).status_code == 403


def test_photos_carry_their_source_page_and_origin(client, app_module, stub_research):
    """写真ごとに掲載ページと由来を返し、画面で開いて確かめられるようにする"""
    import json

    result = _run(client)
    job_id = result["job_id"]
    job_dir = app_module.OUTPUTS_DIR / job_id
    data = json.loads((job_dir / "data.json").read_text(encoding="utf-8"))
    data["spots"][0]["photos"] = [
        {
            "path": "s1_photo_1.jpg",
            "caption": "テスト（出典: shop.example）",
            "source_url": "https://shop.example/img/room.jpg",
            "page_url": "https://shop.example/",
            "photo_source": "official",
        },
        {"path": "s1_photo_2.jpg", "caption": "旧形式", "source_url": "https://shop.example/og.jpg", "photo_source": "ogp"},
        {
            "path": "s1_photo_3.jpg",
            "caption": "口コミの出典",
            "source_url": "javascript:alert(1)",
            "page_url": "javascript:alert(1)",
            "photo_source": "review_source",
        },
    ]
    (job_dir / "data.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    photos = client.get(f"/api/reports/{job_id}", headers=AUTH).json()["spots"][0]["photos"]
    assert [p["origin"] for p in photos] == ["official", "official", "review_source"]
    assert photos[0]["page_url"] == "https://shop.example/"
    assert photos[0]["image_url"] == "https://shop.example/img/room.jpg"
    assert photos[1]["page_url"] == ""
    assert photos[2]["page_url"] == "" and photos[2]["image_url"] == "", "http(s) 以外のリンクを返さない"


def test_csv_has_map_columns(client, stub_research):
    header = client.get(_run(client)["csv_url"]).content.decode("utf-8-sig").splitlines()[0]
    for column in ("最寄駅", "営業時間", "緯度", "経度", "GoogleマップURL"):
        assert column in header


# ---------------------------------------------------------------- 進捗ストリーム
def _events(res):
    return [json.loads(line) for line in res.text.splitlines() if line.strip()]


def test_stream_reports_progress_and_finishes_with_the_result(client, app_module, stub_research, monkeypatch):
    import copy

    from conftest import SAMPLE_DATA

    def fake(area, theme, count=10, output_dir=None, progress=None, **kwargs):
        for stage in ("search", "address", "area", "reviews", "photos"):
            if progress:
                progress(stage, "")
        return copy.deepcopy(SAMPLE_DATA)

    monkeypatch.setattr(app_module, "run_autonomous_research", fake)
    res = client.post("/api/scout/stream", json=BODY)
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("application/x-ndjson")
    events = _events(res)

    assert events[0]["type"] == "start" and events[-1]["type"] == "done"
    job_id = events[0]["job_id"]
    stages = [e["stage"] for e in events if e["type"] == "stage"]
    known = [key for key, _label in app_module.STAGES]
    assert stages[0] == "search" and set(stages) <= set(known)
    assert [known.index(s) for s in stages] == sorted(known.index(s) for s in stages), "段階は後戻りしない"
    assert all(e["label"] for e in events if e["type"] == "stage")
    assert events[-1]["result"]["job_id"] == job_id

    # 通信が切れても、後から同じ結果を取り直せる
    status = client.get(f"/api/scout/jobs/{job_id}", headers=AUTH).json()
    assert status["status"] == "completed" and status["result"]["share_url"].startswith(f"/r/{job_id}")


def test_stream_failure_reports_reasons_and_leaves_nothing_behind(client, app_module, monkeypatch):
    def unavailable(area, theme, count=10, output_dir=None, **kwargs):
        raise app_module.ResearchUnavailable("調査できませんでした", ["gemini-x: HTTP 429 quota"])

    monkeypatch.setattr(app_module, "run_autonomous_research", unavailable)
    events = _events(client.post("/api/scout/stream", json=BODY))

    assert events[-1]["type"] == "error"
    assert events[-1]["reasons"] == ["gemini-x: HTTP 429 quota"]
    assert events[-1]["hints"], "利用者が次に何をすればよいかを返す"
    assert list(app_module.OUTPUTS_DIR.glob("*")) == [], "失敗した調査の成果物を残さない"
    assert client.get("/api/reports", headers=AUTH).json()["reports"] == []
    status = client.get(f"/api/scout/jobs/{events[0]['job_id']}", headers=AUTH).json()
    assert status["status"] == "failed"


def test_stream_rejects_bad_key_before_starting_work(client, app_module, monkeypatch):
    called = []
    monkeypatch.setattr(app_module, "run_autonomous_research", lambda *a, **k: called.append(1))
    assert client.post("/api/scout/stream", json={**BODY, "password": "wrong"}).status_code == 401
    assert called == []


def test_unknown_job_status(client):
    assert client.get("/api/scout/jobs/20200101_000000_abcdef", headers=AUTH).json()["status"] == "unknown"
    assert client.get("/api/scout/jobs/not-a-job", headers=AUTH).status_code == 404


# ---------------------------------------------------------------- 画面の配信
def test_index_uses_content_hashed_assets_and_csp(client):
    res = client.get("/")
    assert res.status_code == 200
    assert "__ASSET_VERSION__" not in res.text and "__APP_VERSION__" not in res.text
    assert re.search(r'/static/app\.js\?v=[0-9a-f]{12}"', res.text)
    assert re.search(r'/static/app\.css\?v=[0-9a-f]{12}"', res.text)
    csp = res.headers["content-security-policy"]
    assert "default-src 'self'" in csp and "'unsafe-eval'" not in csp
    assert res.headers["referrer-policy"] == "no-referrer", "共有リンクのトークンを外部サイトへ漏らさない"
    assert res.headers["x-content-type-options"] == "nosniff"
    assert "cdn.tailwindcss.com" not in res.text, "実行時に外部 CDN へ依存しない"


@pytest.mark.parametrize("path", ["/history", "/spots", "/r/20261209_000000_aaaaaa"])
def test_app_routes_serve_the_shell(client, path):
    res = client.get(path)
    assert res.status_code == 200 and 'id="view"' in res.text


def test_static_assets_and_pwa_files_are_served(client):
    for path, kind in [
        ("/static/app.js", "javascript"),
        ("/static/app.css", "text/css"),
        ("/static/vendor/leaflet/leaflet.js", "javascript"),
        ("/sw.js", "javascript"),
        ("/manifest.webmanifest", "application/manifest+json"),
        ("/static/icon-192.png", "image/png"),
    ]:
        res = client.get(path)
        assert res.status_code == 200, path
        assert kind in res.headers["content-type"], path
    manifest = client.get("/manifest.webmanifest").json()
    assert manifest["start_url"] == "/" and manifest["icons"]
    assert client.get("/static/missing.js").status_code == 404


def test_service_worker_never_caches_api_responses(client):
    assert "/api/" in client.get("/sw.js").text, "API を素通しする分岐がある"


def test_frontend_never_injects_report_text_as_html():
    """調査結果 (LLM の出力) を innerHTML で差し込まない。差し込むのは固定のアイコンだけ。"""
    from conftest import REPO_ROOT

    source = (REPO_ROOT / "static" / "app.js").read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/", "", source, flags=re.DOTALL)  # コメントは除く
    uses = [line.strip() for line in code.splitlines() if "innerHTML" in line and not line.strip().startswith("//")]
    assert uses == ["svg.innerHTML = ICONS[name] || '';"], uses
    assert "insertAdjacentHTML" not in source and "document.write" not in source
    assert "eval(" not in source


def test_search_spelling_table_is_identical_in_python_and_javascript():
    from conftest import REPO_ROOT

    import store

    source = (REPO_ROOT / "static" / "app.js").read_text(encoding="utf-8")
    block = re.search(r"const SPELLING_VARIANTS = \[(.*?)\];", source, flags=re.DOTALL).group(1)
    pairs = tuple(re.findall(r"\['([^']+)', '([^']+)'\]", block))
    assert pairs == store.SPELLING_VARIANTS


def test_frontend_counts_only_sourced_reviews_as_reviews():
    """出典 URL の無い文章 (以前の調査で店の紹介文が混ざっていた) を口コミとして数えない。
    件数・カードのプレビュー・絞り込み・施設の選択肢は sourcedReviews を通すこと。"""
    from conftest import REPO_ROOT

    source = (REPO_ROOT / "static" / "app.js").read_text(encoding="utf-8")
    assert "const sourcedReviews = (spot) => (spot.reviews || []).filter((r) => isHttp(r.source));" in source
    assert "const unsourcedReviews = (spot) => (spot.reviews || []).filter((r) => !isHttp(r.source));" in source
    # 生の reviews 配列から件数を取る箇所が残っていないこと
    assert "(s.reviews || []).length" not in source
    assert "const reviews = spot.reviews" not in source
    assert "job.reviews_total" not in source


def test_review_api_marks_unsourced_text_with_an_empty_source(client, stub_research):
    """画面が出典の有無で振り分けられるよう、API は出典の無い文章の source を空で返す。
    SAMPLE_DATA の口コミは review_sources の無い以前の形式 (出典なし) で保存されている。"""
    job_id = _run(client)["job_id"]
    report = client.get(f"/api/reports/{job_id}", headers=AUTH).json()
    assert report["spots"][0]["reviews"] == [{"text": "静かな個室で接待に使えた。", "source": ""}]


# ---------------------------------------------------------------- 永続保管
@pytest.fixture
def persistent_app(app_module, monkeypatch, tmp_path):
    """SCOUT_DATA_DIR を指定した状態 (本番でバケットをマウントしたときと同じ経路)"""
    import importlib

    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path / "bucket"))
    module = importlib.reload(app_module)
    assert module.OUTPUTS_DIR == tmp_path / "bucket"
    return module


def _stub_offline(module, monkeypatch, research):
    import report_engine

    def _no_tiles(*args, **kwargs):
        raise OSError("network disabled in tests")

    monkeypatch.setattr(module, "run_autonomous_research", research)
    monkeypatch.setattr(report_engine, "geocode_address", lambda _addr: None)
    monkeypatch.setattr(report_engine.urllib.request, "urlopen", _no_tiles)


def test_persistent_storage_builds_locally_then_publishes(persistent_app, monkeypatch):
    import copy

    from conftest import SAMPLE_DATA
    from fastapi.testclient import TestClient

    built_in = []

    def research(area, theme, count=10, output_dir=None, **kwargs):
        built_in.append(output_dir)
        data = copy.deepcopy(SAMPLE_DATA)
        photo = output_dir / "spot_1_photo_1.jpg"
        Image.new("RGB", (40, 30), "#888888").save(photo, "JPEG")
        data["spots"][0]["photos"] = [{"path": str(photo), "caption": "外観"}]
        return data

    _stub_offline(persistent_app, monkeypatch, research)
    client = TestClient(persistent_app.app)
    result = _run(client)
    job_id = result["job_id"]

    assert built_in[0].parent == persistent_app.WORK_DIR, "成果物は保管先ではなく作業場所で作る"
    assert not built_in[0].exists(), "作業場所は片付ける"
    published = {p.name for p in (persistent_app.OUTPUTS_DIR / job_id).iterdir()}
    assert {"data.json", ".job.json"} <= published
    assert any(name.endswith(".zip") for name in published) and any(name.endswith(".html") for name in published)

    assert client.get("/api/session", headers=AUTH).json()["storage"] == "persistent"
    assert client.get(result["zip_url"]).status_code == 200
    saved = (persistent_app.OUTPUTS_DIR / job_id / "data.json").read_text(encoding="utf-8")
    assert str(persistent_app.WORK_DIR) not in saved, "保存データにサーバー内の作業パスを残さない"

    photos = client.get(f"/api/reports/{job_id}", headers=AUTH).json()["spots"][0]["photos"]
    assert len(photos) == 1 and client.get(photos[0]["url"]).status_code == 200, "写真も保管先から配信できる"

    # 再起動 (別インスタンス) しても履歴・メモが残る
    client.patch(f"/api/reports/{job_id}", json={"spots": {"s1": {"memo": "残るメモ"}}}, headers=AUTH)
    import importlib

    restarted = TestClient(importlib.reload(persistent_app).app)
    assert [r["job_id"] for r in restarted.get("/api/reports", headers=AUTH).json()["reports"]] == [job_id]
    assert restarted.get(f"/api/reports/{job_id}", headers=AUTH).json()["annotations"]["spots"]["s1"]["memo"] == "残るメモ"


def test_persistent_storage_failure_leaves_nothing_in_either_place(persistent_app, monkeypatch):
    from fastapi.testclient import TestClient

    def research(area, theme, count=10, output_dir=None, **kwargs):
        (output_dir / "partial.txt").write_text("x", encoding="utf-8")
        raise persistent_app.ResearchUnavailable("調査できませんでした", ["HTTP 503"])

    _stub_offline(persistent_app, monkeypatch, research)
    res = TestClient(persistent_app.app).post("/api/scout/instant", json=BODY)
    assert res.status_code == 502
    assert list(persistent_app.OUTPUTS_DIR.glob("*")) == []
    assert not persistent_app.WORK_DIR.exists() or list(persistent_app.WORK_DIR.glob("*")) == []
