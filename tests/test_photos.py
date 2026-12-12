"""施設の写真の集め方。

背景 (新橋×サウナ 10 施設の実測): 写真は 1 枚しか取れなかった。
  - 10 施設中 5 施設は公式サイトの URL が無かった
  - 残る 5 施設のうち 3 施設は公式サイトに og:image が無かった (本文には写真がある)
そこで公式サイトの本文の画像と、出典確認を通った口コミの出典ページの代表画像も候補にする。
口コミサイトの画像は別の施設のものが混ざり得るので、掲載ページの URL を必ず残す。
"""

import io

import pytest
from PIL import Image

import research_engine
from research_engine import _photos_for_spot, is_photo_like_url, page_image_urls

OFFICIAL = "https://shop.example/"


@pytest.fixture
def pages(monkeypatch):
    """ページ取得を辞書に差し替える。開いたページを記録する。"""
    table: dict[str, str] = {}
    opened: list[str] = []

    def _fetch(url):
        opened.append(url)
        return (url, table[url]) if url in table else None

    monkeypatch.setattr(research_engine, "_fetch_html_head", _fetch)
    monkeypatch.setattr(
        research_engine, "is_public_http_url", lambda url: url.startswith("http") and "169.254" not in url
    )
    table["__opened__"] = opened  # type: ignore[assignment]
    return table


@pytest.fixture
def downloads(monkeypatch):
    """画像の取得を差し替える。中身は URL (同じ URL = 同じ画像) にする。"""
    got: list[str] = []

    def _download(url, path, **k):
        got.append(url)
        if "broken" in url:
            return False
        path.write_bytes(url.split("?")[0].encode())
        return True

    monkeypatch.setattr(research_engine, "download_and_crop_image", _download)
    return got


# --------------------------------------------------------------------------- ページから候補を集める
def test_official_page_images_include_body_images_after_the_og_image(pages):
    pages[OFFICIAL] = (
        '<meta property="og:image" content="/og/hero.jpg">'
        '<img src="/img/common/logo.png"><img src="/img/icon_tel.png"><img src="/img/arrow.svg">'
        '<img src="data:image/gif;base64,R0lGOD" data-src="/img/sauna-room.jpg">'
        '<img src=\'/img/bath.webp\'><img src="/img/loading.gif"><img src="/img/main_bnr.png">'
    )
    assert page_image_urls(OFFICIAL, inline=True) == [
        "https://shop.example/og/hero.jpg",
        "https://shop.example/img/sauna-room.jpg",
        "https://shop.example/img/bath.webp",
    ]
    # inline でなければ代表画像だけ
    assert page_image_urls(OFFICIAL) == ["https://shop.example/og/hero.jpg"]


def test_body_images_pointing_at_internal_addresses_are_rejected(pages):
    pages[OFFICIAL] = '<img src="http://169.254.169.254/latest/a.jpg"><img src="/ok.jpg">'
    assert page_image_urls(OFFICIAL, inline=True) == ["https://shop.example/ok.jpg"]


def test_body_images_are_capped(pages, monkeypatch):
    monkeypatch.setattr(research_engine, "PHOTO_INLINE_LIMIT", 2)
    pages[OFFICIAL] = "".join(f'<img src="/p{i}.jpg">' for i in range(5))
    assert len(page_image_urls(OFFICIAL, inline=True)) == 2


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://a.example/uploads/sauna.jpg", True),
        ("https://a.example/img/logo02.svg", False),
        ("https://a.example/img/header_btn_contact.gif", False),
        ("https://a.example/wp/cropped-%E6%B9%BE%E5%B2%B8%E3%83%AD%E3%82%B4-04.png", False),  # 「湾岸ロゴ」
        ("https://a.example/assets/img/global/appstore.png", False),
        ("https://a.example/images/important_bnr.png", False),
        ("https://a.example/", False),
        ("https://grandhammer.example/themes/img/map/8R.png.webp", False),
        ("https://a.example/img/floor_guide_7f.jpg", False),
        ("https://corridor.example/img/common/sns_twitter_b.png", False),
        ("https://a.example/img/access-map.png", False),
        ("https://a.example/img/main_map.png", False),
        ("https://kudochi.example/img/main1.jpg", True),
        ("https://hotel.example/images/mapletree_lounge.jpg", True),  # map で始まる語は地図ではない
    ],
)
def test_photo_like_urls(url, ok):
    assert is_photo_like_url(url) is ok


# --------------------------------------------------------------------------- 施設ごとの写真
def _spot(**kw):
    return {"name": "テスト店", "photo_urls": [], **kw}


def test_review_source_page_is_used_when_there_is_no_official_site(pages, downloads, tmp_path):
    """公式サイトの URL が無い施設でも、口コミの出典ページ (施設のページ) から写真を取る"""
    src = "https://sauna-ikitai.com/saunas/1889"
    pages[src] = '<meta property="og:image" content="https://img.sauna-ikitai.com/sauna/1889_large.jpg">'
    photos = _photos_for_spot(_spot(review_sources=[src]), "s1", tmp_path)
    assert len(photos) == 1
    assert photos[0]["photo_source"] == "review_source"
    assert photos[0]["page_url"] == src
    assert photos[0]["source_url"] == "https://img.sauna-ikitai.com/sauna/1889_large.jpg"
    assert "sauna-ikitai.com" in photos[0]["caption"]


def test_site_wide_og_images_of_review_sites_are_skipped(pages, downloads, tmp_path):
    """口コミサイト・ブログが全ページ共通で使う代表画像は施設の写真ではない"""
    src = "https://koshitsu.example/articles/1"
    pages[src] = '<meta property="og:image" content="https://koshitsu.example/assets/og.jpg?v=1">'
    assert _photos_for_spot(_spot(review_sources=[src]), "s1", tmp_path) == []
    assert downloads == []


def test_search_result_urls_are_not_opened_for_photos(pages, downloads, tmp_path):
    search = "https://www.google.com/search?q=%E3%83%86%E3%82%B9%E3%83%88%E5%BA%97"
    _photos_for_spot(_spot(review_sources=[search]), "s1", tmp_path)
    assert search not in pages["__opened__"]


def test_official_site_comes_first_and_review_pages_are_opened_only_when_needed(pages, downloads, tmp_path):
    src = "https://reviews.example/shop/1"
    pages[OFFICIAL] = "".join(f'<img src="/room{i}.jpg">' for i in range(5))
    pages[src] = '<meta property="og:image" content="https://reviews.example/shop/1/photo.jpg">'
    photos = _photos_for_spot(_spot(url=OFFICIAL, review_sources=[src]), "s1", tmp_path)
    assert len(photos) == research_engine.PHOTOS_PER_SPOT
    assert {p["photo_source"] for p in photos} == {"official"}
    assert src not in pages["__opened__"], "写真が足りているのに口コミの出典ページを開いた"


def test_failed_and_duplicate_images_do_not_count(pages, downloads, tmp_path):
    pages[OFFICIAL] = (
        '<meta property="og:image" content="/broken.jpg">'
        '<img src="/a.jpg"><img src="/a.jpg?size=large"><img src="/b.jpg">'
    )
    photos = _photos_for_spot(_spot(url=OFFICIAL), "s1", tmp_path)
    assert [p["source_url"] for p in photos] == ["https://shop.example/a.jpg", "https://shop.example/b.jpg"]
    # 保存名は連番で、外した画像のファイルは残らない
    assert sorted(f.name for f in tmp_path.iterdir()) == ["s1_photo_1.jpg", "s1_photo_2.jpg"]


def test_download_attempts_are_capped(pages, downloads, tmp_path, monkeypatch):
    monkeypatch.setattr(research_engine, "PHOTO_TRY_LIMIT", 3)
    pages[OFFICIAL] = "".join(f'<img src="/broken{i}.jpg">' for i in range(8))
    assert _photos_for_spot(_spot(url=OFFICIAL), "s1", tmp_path) == []
    assert len(downloads) == 3


def test_pages_opened_per_spot_are_capped(pages, downloads, tmp_path, monkeypatch):
    monkeypatch.setattr(research_engine, "PHOTO_PAGE_LIMIT", 2)
    srcs = [f"https://reviews.example/{i}" for i in range(5)]
    _photos_for_spot(_spot(url=OFFICIAL, review_sources=srcs), "s1", tmp_path)
    assert pages["__opened__"] == [OFFICIAL, srcs[0]]


# --------------------------------------------------------------------------- 画像の取得
class _Opener:
    def __init__(self, body: bytes):
        self.body = body

    def open(self, req, timeout=None):
        body = self.body

        class _Res(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        return _Res(body)


def _png(w, h, flat=False):
    """写真の代わり: 縦横のグラデーションに雑音を重ねた画像 (flat=True なら単色の図柄)"""
    if flat:
        img = Image.new("RGB", (w, h), "#336699")
    else:
        grad = Image.linear_gradient("L")
        img = Image.merge("RGB", [grad.resize((w, h)), grad.rotate(90).resize((w, h)), Image.effect_noise((w, h), 60)])
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture
def serve(monkeypatch):
    monkeypatch.setattr(research_engine, "is_public_http_url", lambda url: True)
    return lambda body: monkeypatch.setattr(research_engine.urllib.request, "build_opener", lambda *a: _Opener(body))


def test_photo_sized_images_are_saved(serve, tmp_path):
    serve(_png(800, 600))
    out = tmp_path / "p.jpg"
    assert research_engine.download_and_crop_image("https://a.example/p.png", out)
    with Image.open(out) as img:
        assert img.size == (1200, 800)


@pytest.mark.parametrize("size", [(120, 120), (600, 90), (300, 600)])
def test_small_images_are_not_stretched_into_photos(serve, tmp_path, size):
    """アイコン・ロゴ・サムネイルを引き伸ばして施設の写真にしない"""
    serve(_png(*size))
    out = tmp_path / "p.jpg"
    assert research_engine.download_and_crop_image("https://a.example/p.png", out) is False
    assert not out.exists()


def test_oversized_downloads_are_rejected(serve, tmp_path, monkeypatch, capsys):
    """上限を超える応答は途中で読むのをやめ、大きすぎるとして捨てる (メモリを守る)"""
    monkeypatch.setattr(research_engine, "PHOTO_MAX_BYTES", 100)
    serve(_png(800, 600))
    out = tmp_path / "p.jpg"
    assert research_engine.download_and_crop_image("https://a.example/p.png", out) is False
    assert not out.exists()
    assert "大きすぎ" in capsys.readouterr().out


def test_flat_graphics_are_not_used_as_photos(serve, tmp_path):
    """文字だけの予約バナーやロゴの図柄は、大きくても施設の写真にしない"""
    serve(_png(1200, 800, flat=True))
    out = tmp_path / "p.jpg"
    assert research_engine.download_and_crop_image("https://a.example/banner.png", out) is False
    assert not out.exists()


def test_logos_on_white_are_not_used_as_photos(serve, tmp_path):
    """白地のロゴ (実測: グランハマーのロゴ、白 55%) は色数があっても写真にしない"""
    img = Image.new("RGB", (1200, 800), "white")
    grad = Image.merge(
        "RGB",
        [
            Image.linear_gradient("L").resize((500, 300)),
            Image.linear_gradient("L").rotate(90).resize((500, 300)),
            Image.effect_noise((500, 300), 60),
        ],
    )
    img.paste(grad, (350, 250))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    serve(buf.getvalue())
    out = tmp_path / "p.jpg"
    assert research_engine.download_and_crop_image("https://a.example/logo-like.png", out) is False
    assert not out.exists()
