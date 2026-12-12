"""口コミの出典ページを開いて、その施設のページかを確かめる。

実測 (12/11 新橋×サウナ): 出典つきの声 39 件を 1 件ずつ開いたところ 13 件が
  存在しないページ (404) 5 件 / 存在しないドメイン 3 件 / 画像 URL 4 件 / 別の施設のページ 1 件
だった (楽天トラベルの出典が「ニャー助のホテルん」という別のホテル)。出典 URL は Gemini が
応答の文章に自分で書いたもので、実際に読んだページとは限らない。
"""

import pytest

import research_engine
from research_engine import _name_keys, judge_review_source, verify_review_sources

LONG = "。" * 300  # 確認画面ではない、ふつうの長さの本文


def page(text="", status=200, ctype="text/html; charset=utf-8"):
    return status, ctype, text + LONG


@pytest.mark.parametrize(
    "name,page_text",
    [
        ("レンブラントキャビン＆スパ新橋", "レンブラントキャビン&スパ新橋のクチコミ・評判一覧"),
        ("オアシスサウナ アスティル", "オアシスサウナアスティル[港区]のサ活"),
        ("ライオンサウナ新橋", "ライオンサウナ新橋 (レンブラントキャビン&スパ新橋内)"),
        ("En（えん） 【旧 カーポラヴォーロ】", "En（えん）高田馬場のイタリアン"),
        ("BAN SAUNA GINZA EAST.", "BAN SAUNA GINZA / 超穴場のハイクオリティサウナ"),
        ("91° SAUNA", "91°SAUNA(東京都中央区) - サウナイキタイ"),
        ("ＯＬＤ ＲＯＯＫＩＥ", "Old Rookie Sauna 銀座"),
    ],
)
def test_facility_name_on_the_page_is_recognised(name, page_text):
    assert judge_review_source(name, page(page_text)) == (True, "施設名を確認")


def test_another_facilitys_page_is_rejected():
    """楽天トラベルの出典が別のホテルのページだった実例"""
    ok, why = judge_review_source(
        "レンブラントキャビン＆スパ新橋",
        page("ニャー助のホテルん【Vacation STAY提供】 クチコミ・感想・情報【楽天トラベル】"),
    )
    assert not ok and "別の施設" in why


@pytest.mark.parametrize("name", ["SPA&SAUNA コリドーの湯", "銀座 スパ&サウナ", "サウナ 新橋"])
def test_generic_words_alone_do_not_count_as_a_match(name):
    """「サウナ」「銀座」が載っているだけのページを、その施設のページとはみなさない"""
    keys = _name_keys(name)
    ok, _ = judge_review_source(name, page("銀座と新橋のサウナ・スパ・温泉まとめ"))
    assert "サウナ" not in keys and "銀座" not in keys
    if name != "SPA&SAUNA コリドーの湯":
        assert not ok


@pytest.mark.parametrize(
    "fetched,expected_ok,reason_part",
    [
        (None, False, "取得できないドメイン"),
        ((404, "", ""), False, "存在しない"),
        ((410, "", ""), False, "存在しない"),
        ((200, "image/jpeg", ""), False, "画像"),
        ((403, "", ""), True, "確認できない"),
        ((429, "", ""), True, "確認できない"),
        ((503, "", ""), True, "確認できない"),
        ((0, "", ""), True, "確認できない"),
        ((202, "text/html", "Please wait"), True, "確認できない"),
        ((200, "application/pdf", ""), True, "確認できない"),
    ],
)
def test_verdicts_by_kind_of_answer(fetched, expected_ok, reason_part):
    ok, why = judge_review_source("オアシスサウナ アスティル", fetched)
    assert ok is expected_ok
    assert reason_part in why


@pytest.fixture
def pages(monkeypatch):
    """出典ページの取得を差し替える。is_public_http_url は .invalid ドメインだけ拒否する。"""
    state = {"table": {}, "fetched": []}

    def _fake_fetch(url):
        state["fetched"].append(url)
        return state["table"].get(url, (404, "", ""))

    monkeypatch.setattr(research_engine, "_fetch_source_page", _fake_fetch)
    monkeypatch.setattr(research_engine, "is_public_http_url", lambda url: not url.split("/")[2].endswith(".invalid"))
    monkeypatch.setattr(research_engine, "REVIEW_SOURCE_CHECK_ENABLED", True)
    return state


def test_only_reviews_with_a_matching_or_unverifiable_page_are_kept(pages):
    pages["table"] = {
        "https://ok.example/astil": page("オアシスサウナ アスティルの口コミ"),
        "https://other.example/hotel": page("ニャー助のホテルん"),
        "https://blocked.example/x": (202, "text/html", ""),
        "https://img.example/a.jpg": (200, "image/jpeg", ""),
    }
    spot = {
        "name": "オアシスサウナ アスティル",
        "reviews": ["一致", "別施設", "確認できない", "画像", "404", "存在しないドメイン"],
        "review_sources": [
            "https://ok.example/astil",
            "https://other.example/hotel",
            "https://blocked.example/x",
            "https://img.example/a.jpg",
            "https://gone.example/404",
            "https://www.niftyonsen.invalid/r",
        ],
    }

    removed = verify_review_sources([spot])

    assert removed == 4
    assert spot["reviews"] == ["一致", "確認できない"]
    assert spot["review_sources"] == ["https://ok.example/astil", "https://blocked.example/x"]
    assert "https://www.niftyonsen.invalid/r" not in pages["fetched"], "取得を許可しない URL は開かない"


def test_each_url_is_fetched_once_but_judged_per_spot(pages):
    """同じページでも、施設名が載っている施設の口コミだけが残る"""
    pages["table"] = {"https://list.example/": page("アスティルの口コミ")}
    spots = [
        {"name": "アスティル", "reviews": ["A"], "review_sources": ["https://list.example/"]},
        {"name": "ライオンサウナ新橋", "reviews": ["B"], "review_sources": ["https://list.example/"]},
    ]

    assert verify_review_sources(spots) == 1
    assert pages["fetched"] == ["https://list.example/"]
    assert spots[0]["reviews"] == ["A"] and spots[1]["reviews"] == []


def test_can_be_disabled(pages, monkeypatch):
    monkeypatch.setattr(research_engine, "REVIEW_SOURCE_CHECK_ENABLED", False)
    spot = {"name": "X", "reviews": ["A"], "review_sources": ["https://gone.example/404"]}
    assert verify_review_sources([spot]) == 0
    assert spot["reviews"] == ["A"] and pages["fetched"] == []


def test_research_drops_reviews_whose_source_does_not_hold_up(monkeypatch, pages):
    import json

    pages["table"] = {"https://sauna.example/astil": page("オアシスサウナ アスティル")}
    body = json.dumps(
        {
            "spots": [
                {
                    "name": "オアシスサウナ アスティル",
                    "reviews": [
                        {"text": "本物", "source_url": "https://sauna.example/astil"},
                        {"text": "404 の出典", "source_url": "https://sauna.example/none"},
                    ],
                }
            ]
        },
        ensure_ascii=False,
    )
    monkeypatch.setattr(research_engine, "ADDRESS_BACKFILL_ENABLED", False)
    monkeypatch.setattr(research_engine, "REVIEW_BACKFILL_ENABLED", False)
    monkeypatch.setattr(research_engine, "call_gemini", lambda *a, **k: {})
    monkeypatch.setattr(
        research_engine, "_extract_text_and_sources", lambda _res: ("```json " + body + " ```", [], ["新橋 サウナ"])
    )

    data = research_engine.run_autonomous_research(area="新橋", theme="サウナ", count=3, api_key="k")

    assert data["spots"][0]["reviews"] == ["本物"]
    assert data["meta"]["reviews_source_rejected"] == 1
    assert data["meta"]["reviews_total"] == 1


@pytest.mark.parametrize("charset", ["windows-31j", "Shift_JIS", "MS932"])
def test_japanese_legacy_charsets_are_decoded(monkeypatch, charset):
    """じゃらんは windows-31j を名乗る。読み違えると本物のページを「別施設」と判定してしまう。"""
    html_bytes = "<html><title>レンブラントキャビン＆スパ新橋のクチコミ①</title></html>".encode("cp932")

    class _Res:
        status = 200
        headers = __import__("email.message", fromlist=["Message"]).Message()

        def __init__(self):
            self.headers["Content-Type"] = f"text/html;charset={charset}"

        def read(self, n):
            return html_bytes

        def geturl(self):
            return "https://www.jalan.example/yad/kuchikomi/"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class _Opener:
        def open(self, req, timeout=None):
            return _Res()

    monkeypatch.setattr(research_engine.urllib.request, "build_opener", lambda *a: _Opener())
    status, ctype, text, _images, _title = research_engine._fetch_source_page("https://www.jalan.example/yad/kuchikomi/")
    assert status == 200
    assert "レンブラントキャビン＆スパ新橋のクチコミ①" in text


@pytest.mark.parametrize(
    "body",
    [
        "楽天トラベル : 指定されたページは掲載終了しました。 楽天トラベルのトップページへ © Rakuten Group, Inc.",
        "お探しのページは見つかりませんでした。トップへ戻る",
        "404 Not Found",
    ],
)
def test_short_soft_404_page_is_rejected(body):
    """実測 (12/11): 楽天トラベルは 200 のまま掲載終了ページを返す。本文が短くても確認画面ではない。"""
    ok, why = judge_review_source("レンブラントキャビン＆スパ新橋", (200, "text/html", body))
    assert not ok and "存在しない" in why


def test_short_page_without_gone_phrase_is_still_unverifiable():
    assert judge_review_source("X施設", (200, "text/html", "Just a moment...")) == (
        True,
        "確認できない (本文が読めない)",
    )


def test_dropped_sources_are_logged_with_their_url(pages, capsys):
    pages["table"] = {"https://other.example/hotel": page("ニャー助のホテルん")}
    spot = {
        "name": "オアシスサウナ アスティル",
        "reviews": ["別施設"],
        "review_sources": ["https://other.example/hotel"],
    }

    verify_review_sources([spot])

    out = capsys.readouterr().out
    assert "外した出典: オアシスサウナ アスティル | 施設名がページにない" in out
    assert "https://other.example/hotel" in out


def test_digits_and_symbols_alone_are_not_a_name():
    """実測 (12/11): 「91° SAUNA」の照合語に「91°」が入り、温度を書いた別施設のページでも一致していた"""
    assert "91°" not in _name_keys("91° SAUNA")
    ok, _ = judge_review_source("91° SAUNA", page("当店の高温サウナは91°、水風呂は14°です。"))
    assert not ok
    assert judge_review_source("91° SAUNA", page("91° SAUNA (銀座) のサ活"))[0]


@pytest.mark.parametrize(
    "url,is_search",
    [
        ("https://search.google.com/search/reviews?q=オアシスサウナ+アスティル+新橋+口コミ", True),
        ("https://www.google.com/search?q=ライオンサウナ新橋", True),
        ("https://www.bing.com/search?q=x", True),
        ("https://search.yahoo.co.jp/search?p=x&q=x", True),
        ("https://www.google.com/maps/place/x", False),
        ("https://maps.google.com/?cid=123", False),
        ("https://sauna-ikitai.com/saunas/1889/posts", False),
        ("https://note.com/search?q=x", False),
    ],
)
def test_search_result_urls_are_recognised(url, is_search):
    assert research_engine.is_search_result_url(url) is is_search


def test_search_result_source_is_rejected_without_opening_it(pages):
    """検索語に施設名が入るので、開くと「施設名を確認」になってしまう"""
    url = "https://search.google.com/search/reviews?q=オアシスサウナ+アスティル+新橋+口コミ"
    pages["table"] = {url: page("オアシスサウナ アスティル 新橋 口コミ - Google 検索")}
    spot = {"name": "オアシスサウナ アスティル", "reviews": ["A"], "review_sources": [url]}

    assert verify_review_sources([spot]) == 1
    assert spot["reviews"] == [] and pages["fetched"] == []


# --------------------------------------------------------------------------- 出典ページの代表画像
def test_source_page_og_images_are_read_with_the_page(monkeypatch):
    """出典確認でページを開いたときに代表画像も読む (写真のために開き直さない)"""
    html_bytes = (
        '<html><head><title>オアシスサウナ アスティル | サ活</title>'
        '<meta property="og:image" content="/sauna/1889_large.jpg"></head>'
        "<body>オアシスサウナ アスティル</body></html>"
    ).encode()

    class _Res:
        status = 200
        headers = __import__("email.message", fromlist=["Message"]).Message()

        def __init__(self):
            self.headers["Content-Type"] = "text/html; charset=utf-8"

        def read(self, n):
            return html_bytes

        def geturl(self):
            return "https://img-site.example/saunas/1889"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class _Opener:
        def open(self, req, timeout=None):
            return _Res()

    monkeypatch.setattr(research_engine.urllib.request, "build_opener", lambda *a: _Opener())
    monkeypatch.setattr(research_engine, "is_public_http_url", lambda url: url.startswith("https://"))
    *_, images, title = research_engine._fetch_source_page("https://img-site.example/saunas/1889/posts?page=2")
    assert images == ["https://img-site.example/sauna/1889_large.jpg"]
    assert title == "オアシスサウナ アスティル | サ活"


def test_images_are_kept_only_for_sources_that_hold_up(pages):
    kept, gone = "https://sauna.example/astil", "https://sauna.example/other"
    pages["table"] = {
        kept: (*page("オアシスサウナ アスティル"), ["https://sauna.example/a.jpg"], "オアシスサウナ アスティル"),
        # 題名に施設名があっても、存在しないページとして外した出典の画像は使わない
        gone: (404, "text/html", "", ["https://sauna.example/b.jpg"], "オアシスサウナ アスティル"),
    }
    spot = {"name": "オアシスサウナ アスティル", "reviews": ["本物", "別施設"], "review_sources": [kept, gone]}
    verify_review_sources([spot])
    assert spot["_source_images"] == {kept: ["https://sauna.example/a.jpg"]}


def test_photos_reuse_source_page_images_without_reopening(monkeypatch, tmp_path):
    """口コミサイトは何度も開くと確認用ページしか返さなくなる。出典確認で読んだ画像を使う。"""
    src = "https://sauna-site.example/saunas/1/posts?page=6"

    def _must_not_open(url, inline=False):
        raise AssertionError(f"出典確認で開いたページを開き直した: {url}")

    monkeypatch.setattr(research_engine, "page_image_urls", _must_not_open)
    monkeypatch.setattr(
        research_engine, "download_and_crop_image", lambda url, path, **k: path.write_bytes(url.encode()) or True
    )
    spot = {
        "name": "X",
        "review_sources": [src],
        "_source_images": {src: ["https://img.sauna-site.example/1_large.jpg"]},
    }
    photos = research_engine._photos_for_spot(spot, "s1", tmp_path)
    assert [(p["source_url"], p["page_url"], p["photo_source"]) for p in photos] == [
        ("https://img.sauna-site.example/1_large.jpg", src, "review_source")
    ]


def test_cached_source_images_are_not_saved(monkeypatch, pages, tmp_path):
    import json

    src = "https://sauna.example/astil"
    pages["table"] = {src: (*page("オアシスサウナ アスティル"), ["https://sauna.example/a.jpg"], "アスティル")}
    body = json.dumps(
        {"spots": [{"name": "オアシスサウナ アスティル", "reviews": [{"text": "本物", "source_url": src}]}]},
        ensure_ascii=False,
    )
    monkeypatch.setattr(research_engine, "ADDRESS_BACKFILL_ENABLED", False)
    monkeypatch.setattr(research_engine, "REVIEW_BACKFILL_ENABLED", False)
    monkeypatch.setattr(research_engine, "call_gemini", lambda *a, **k: {})
    monkeypatch.setattr(
        research_engine, "_extract_text_and_sources", lambda _res: ("```json " + body + " ```", [], ["新橋 サウナ"])
    )
    monkeypatch.setattr(research_engine, "attach_photos", lambda data, out: 0)
    data = research_engine.run_autonomous_research(
        area="新橋", theme="サウナ", count=3, api_key="k", output_dir=tmp_path
    )
    assert "_source_images" not in data["spots"][0]


def test_images_of_roundup_articles_are_not_used(pages):
    """題名にその施設の名前が無いページ (まとめ記事など) の画像は、その施設の写真にしない。

    実測: 「新橋駅サウナおすすめ4選」の見出し画像や、複数の施設を並べた画像が載っていた。
    口コミの出典としては本文に施設名があるので残す。
    """
    src = "https://blog.example/shinbashi-sauna-review/"
    pages["table"] = {src: (*page("… オールドルーキーサウナ銀座中央通り店は …"), ["https://blog.example/header.png"], "新橋駅サウナおすすめ4選")}
    spot = {"name": "オールドルーキーサウナ銀座中央通り店", "reviews": ["声"], "review_sources": [src]}
    verify_review_sources([spot])
    assert spot["reviews"] == ["声"]
    assert spot["_source_images"] == {}


@pytest.mark.parametrize(
    ("title", "ok"),
    [
        ("オールドルーキーサウナ銀座中央通り店のサ活（サウナ記録・口コミ感想）｜サウナイキタイ", True),
        ("新橋駅サウナおすすめ4選", False),
        ("", False),
    ],
)
def test_title_names_facility(title, ok):
    assert research_engine.title_names_facility("オールドルーキーサウナ銀座中央通り店", title) is ok
