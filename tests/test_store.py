"""保管 (store.py) のテスト。

履歴・横断検索・ピン留め・メモは「消えない／勝手に消さない／外へ出ない」が要件なので、
検索の表記ゆれ・掃除の対象・パスの検証をここで固定する。
"""

import json
import os
import time

import pytest

import store


def _make_job(report_store, job_id, area="銀座", theme="個室鮨", spots=None, with_summary=True):
    job_dir = report_store.base_dir / job_id
    job_dir.mkdir()
    spots = spots or [
        {"sid": "s1", "name": "テスト鮨 一番", "category": "江戸前鮨", "address": "東京都中央区銀座1-1-1",
         "key_topics": ["個室あり"], "nearest_station": "銀座駅 徒歩2分", "geocoded": True, "lat": 35.67, "lon": 139.76},
        {"sid": "s2", "name": "サウナ ととのい", "category": "サウナ", "address": "東京都港区新橋2-2-2"},
    ]
    data = {"meta": {"area": area, "theme": theme, "scouted_at": "2026-12-09"}, "spots": spots}
    (job_dir / "data.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    if with_summary:
        report_store.save_summary(job_id, store.build_summary(job_id, data, {"created_at": "2026-12-09T00:00:00Z"}))
    return job_dir


@pytest.fixture
def report_store(tmp_path):
    return store.ReportStore(tmp_path / "reports")


# ---------------------------------------------------------------- 表記ゆれ
@pytest.mark.parametrize(
    "query, text",
    [
        ("さうな", "サウナ ととのい"),  # ひらがな → カタカナ
        ("ｻｳﾅ", "サウナ ととのい"),  # 半角カナ
        ("ＧＩＮＺＡ", "ginza six"),  # 全角英字・大文字
        ("すし", "個室で接待できる鮨"),  # 漢字の書き分け
        ("寿司", "鮨 あの店"),
        ("やきとり", "焼き鳥 とり平"),
        ("銀座　個室", "個室あり 銀座駅"),  # 全角空白区切りの AND
    ],
)
def test_fold_absorbs_spelling_variation(query, text):
    assert store.matches(store.fold(text), store.query_tokens(query))


def test_search_is_and_not_or():
    assert not store.matches(store.fold("サウナ 新橋"), store.query_tokens("サウナ 銀座"))


# ---------------------------------------------------------------- 保管と一覧
def test_summaries_are_listed_newest_first_and_survive_a_new_instance(report_store):
    _make_job(report_store, "20261201_000000_aaaaaa", area="新橋", theme="サウナ")
    _make_job(report_store, "20261209_000000_bbbbbb")
    assert [s["job_id"] for s in report_store.list_summaries()] == ["20261209_000000_bbbbbb", "20261201_000000_aaaaaa"]

    # 別インスタンス (再起動後・別コンテナ) からも同じ内容が読める
    reopened = store.ReportStore(report_store.base_dir)
    assert [s["area"] for s in reopened.list_summaries()] == ["銀座", "新橋"]


def test_summary_never_exposes_coordinates_of_ungeocoded_spots(report_store):
    _make_job(
        report_store,
        "20261209_000000_cccccc",
        spots=[{"sid": "s1", "name": "未確認の店", "address": "", "lat": 35.0, "lon": 139.0, "geocoded": False}],
    )
    brief = report_store.get_summary("20261209_000000_cccccc")["spots"][0]
    assert brief["lat"] is None and brief["lon"] is None


@pytest.mark.parametrize("bad", ["", "..", "../etc", "20261209_000000_zzzzzz", "20261209_000000_aaaaaa/..", "a" * 40])
def test_job_dir_rejects_anything_but_a_real_job_id(report_store, bad):
    assert report_store.job_dir(bad) is None


def test_job_dir_rejects_symlink_escaping_the_store(report_store, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, report_store.base_dir / "20261209_000000_dddddd")
    assert report_store.job_dir("20261209_000000_dddddd") is None


# ---------------------------------------------------------------- 注記
def test_annotations_roundtrip_and_persist(report_store):
    job_id = "20261209_000000_aaaaaa"
    _make_job(report_store, job_id)
    report_store.update_annotations(job_id, pinned=True, spots={"s1": {"fav": True, "memo": "予約済み"}})
    assert report_store.get_annotations(job_id) == {"pinned": True, "spots": {"s1": {"fav": True, "memo": "予約済み"}}}

    reopened = store.ReportStore(report_store.base_dir)
    assert reopened.get_annotations(job_id)["spots"]["s1"]["memo"] == "予約済み"


def test_annotation_patch_only_touches_named_fields(report_store):
    job_id = "20261209_000000_aaaaaa"
    _make_job(report_store, job_id)
    report_store.update_annotations(job_id, pinned=True, spots={"s1": {"fav": True, "memo": "メモ"}})
    report_store.update_annotations(job_id, spots={"s1": {"fav": False}})
    assert report_store.get_annotations(job_id) == {"pinned": True, "spots": {"s1": {"fav": False, "memo": "メモ"}}}


def test_annotations_ignore_unknown_spots_and_cap_memo_length(report_store):
    job_id = "20261209_000000_aaaaaa"
    _make_job(report_store, job_id)
    result = report_store.update_annotations(
        job_id, spots={"s999": {"fav": True}, "s2": {"memo": "あ" * (store.MEMO_MAX_CHARS + 50)}}
    )
    assert "s999" not in result["spots"]
    assert len(result["spots"]["s2"]["memo"]) == store.MEMO_MAX_CHARS


def test_clearing_every_annotation_removes_the_file(report_store):
    job_id = "20261209_000000_aaaaaa"
    _make_job(report_store, job_id)
    report_store.update_annotations(job_id, pinned=True)
    assert (report_store.base_dir / store.ANNOTATIONS_NAME).exists()
    report_store.update_annotations(job_id, pinned=False)
    assert not (report_store.base_dir / store.ANNOTATIONS_NAME).exists()


def test_annotating_a_missing_report_fails(report_store):
    with pytest.raises(FileNotFoundError):
        report_store.update_annotations("20261209_000000_aaaaaa", pinned=True)


def test_corrupt_annotation_file_does_not_break_listing(report_store):
    _make_job(report_store, "20261209_000000_aaaaaa")
    (report_store.base_dir / store.ANNOTATIONS_NAME).write_text("{ not json", encoding="utf-8")
    assert len(store.ReportStore(report_store.base_dir).search_reports()) == 1


# ---------------------------------------------------------------- 掃除
def test_cleanup_keeps_pinned_reports_beyond_the_limit(report_store):
    ids = [f"2026120{i}_000000_aaaaaa" for i in range(1, 6)]
    for job_id in ids:
        _make_job(report_store, job_id)
    report_store.update_annotations(ids[0], pinned=True)  # 最も古いものをピン留め

    removed = report_store.cleanup(max_keep=2)

    remaining = {s["job_id"] for s in report_store.list_summaries()}
    assert remaining == {ids[0], ids[3], ids[4]}
    assert sorted(removed) == [ids[1], ids[2]]


def test_cleanup_leaves_reports_that_are_still_being_generated(report_store):
    running = _make_job(report_store, "20261209_000000_aaaaaa", with_summary=False)
    stale = _make_job(report_store, "20261201_000000_bbbbbb", with_summary=False)
    old = time.time() - store.INCOMPLETE_GRACE_SECONDS - 60
    os.utime(stale, (old, old))

    report_store.cleanup(max_keep=0)

    assert running.is_dir(), "生成中のレポートを掃除で消してはいけない"
    assert not stale.exists(), "異常終了の残骸は猶予後に片付ける"


def test_delete_removes_files_and_annotations(report_store):
    job_id = "20261209_000000_aaaaaa"
    job_dir = _make_job(report_store, job_id)
    report_store.update_annotations(job_id, pinned=True)
    assert report_store.delete(job_id) is True
    assert not job_dir.exists()
    assert report_store.all_annotations() == {}
    assert report_store.delete(job_id) is False


# ---------------------------------------------------------------- 検索
def test_search_reports_matches_area_theme_and_spot_names(report_store):
    _make_job(report_store, "20261201_000000_aaaaaa", area="新橋", theme="サウナ")
    _make_job(report_store, "20261209_000000_bbbbbb", area="銀座", theme="個室鮨")
    assert [r["area"] for r in report_store.search_reports("しんばし")] == []  # 読みの解析はしない (漢字はそのまま)
    assert [r["area"] for r in report_store.search_reports("新橋")] == ["新橋"]
    assert [r["area"] for r in report_store.search_reports("ととのい")] == ["銀座", "新橋"]  # スポット名でも当たる
    assert "spots" not in report_store.search_reports()[0], "一覧に全スポットの詳細を載せない (軽さのため)"


def test_search_reports_pinned_only(report_store):
    _make_job(report_store, "20261201_000000_aaaaaa")
    _make_job(report_store, "20261209_000000_bbbbbb")
    report_store.update_annotations("20261201_000000_aaaaaa", pinned=True)
    assert [r["job_id"] for r in report_store.search_reports(pinned_only=True)] == ["20261201_000000_aaaaaa"]


def test_search_spots_merges_the_same_place_across_reports(report_store):
    _make_job(report_store, "20261201_000000_aaaaaa", theme="接待")
    _make_job(report_store, "20261209_000000_bbbbbb", theme="個室鮨")
    report_store.update_annotations("20261201_000000_aaaaaa", spots={"s1": {"fav": True, "memo": "大将が親切"}})

    spots = report_store.search_spots()
    assert len(spots) == 2, "同じ施設は 1 件にまとめる"
    first = next(s for s in spots if s["name"] == "テスト鮨 一番")
    assert [r["job_id"] for r in first["reports"]] == ["20261209_000000_bbbbbb", "20261201_000000_aaaaaa"]
    assert first["fav"] is True and first["memo"] == "大将が親切"

    assert [s["name"] for s in report_store.search_spots(fav_only=True)] == ["テスト鮨 一番"]
    assert [s["name"] for s in report_store.search_spots("すし 個室あり")] == ["テスト鮨 一番"]
    assert len(report_store.search_spots("個室鮨")) == 2, "調査テーマでも当たる (その調査で出た施設をまとめて出す)"
    assert [s["name"] for s in report_store.search_spots("親切")] == ["テスト鮨 一番"], "メモの中身でも探せる"
    assert report_store.search_spots("存在しない語") == []


# ---------------------------------------------------------------- 設定
def test_storage_mode_follows_data_dir(monkeypatch, tmp_path):
    monkeypatch.delenv("SCOUT_DATA_DIR", raising=False)
    monkeypatch.delenv("SCOUT_MAX_REPORTS", raising=False)
    assert store.storage_mode() == "ephemeral"
    assert store.default_max_reports() == 10

    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path / "data"))
    assert store.storage_mode() == "persistent"
    assert store.resolve_outputs_dir() == tmp_path / "data"
    assert store.default_max_reports() == 500

    monkeypatch.setenv("SCOUT_MAX_REPORTS", "42")
    assert store.default_max_reports() == 42


def test_cleanup_never_removes_the_report_that_was_just_created(report_store):
    """ID の日時は秒単位。同じ秒に出来たレポート同士では、作った直後のものが「古い側」に並びうる。"""
    older = "20261209_120000_ffffff"  # 名前順では後ろ = 新しい側に見える
    newest = "20261209_120000_000000"
    _make_job(report_store, older)
    _make_job(report_store, newest)

    removed = report_store.cleanup(max_keep=1, protect=(newest,))

    assert removed == [older]
    assert [s["job_id"] for s in report_store.list_summaries()] == [newest]


def test_many_reports_are_loaded_once_and_then_served_from_memory(report_store, monkeypatch):
    ids = [f"202612{d:02d}_000000_aaaaaa" for d in range(1, 21)]
    for job_id in ids:
        _make_job(report_store, job_id)
    reopened = store.ReportStore(report_store.base_dir)
    assert [s["job_id"] for s in reopened.list_summaries()] == sorted(ids, reverse=True)

    # 2 回目以降は要約ファイルを開かない (バケット保管でも履歴が遅くならない)
    opened = []
    real_open = open

    def spy(path, *args, **kwargs):
        opened.append(str(path))
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", spy)
    assert len(reopened.list_summaries()) == 20
    reopened.cleanup(max_keep=100)
    assert not [p for p in opened if p.endswith(store.SUMMARY_NAME)]
