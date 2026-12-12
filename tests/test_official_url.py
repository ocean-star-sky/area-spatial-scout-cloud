"""公式サイトの URL の補完。

背景 (吉祥寺×サウナの実測): 5 施設中 4 施設で公式サイトの URL が空で、写真が 0 枚だった。
公式サイトは写真の主な取得元なので、口コミの追加取得 (もともと走るリクエスト) で一緒に聞く。
Gemini が書いた URL なので、ページを開いて施設名が載っていることを確かめてから使う。
"""

import json

import pytest

import research_engine
from research_engine import (
    backfill_reviews,
    build_review_backfill_prompt,
    is_official_site_candidate,
    verify_official_urls,
)

LONG = "。" * 300


@pytest.fixture
def gemini(monkeypatch):
    state = {"rows": []}

    def _fake_call(model, prompt, api_key, timeout=None):
        body = "```json\n" + json.dumps({"results": state["rows"]}, ensure_ascii=False) + "\n```"
        return {"candidates": [{"content": {"parts": [{"text": body}]}}]}

    monkeypatch.setattr(research_engine, "call_gemini", _fake_call)
    monkeypatch.setattr(research_engine, "REVIEW_BACKFILL_ENABLED", True)
    return state


@pytest.fixture
def pages(monkeypatch):
    state = {"table": {}, "fetched": []}

    def _fetch(url):
        state["fetched"].append(url)
        return state["table"].get(url, (404, "", "", []))

    monkeypatch.setattr(research_engine, "_fetch_source_page", _fetch)
    monkeypatch.setattr(research_engine, "is_public_http_url", lambda url: url.startswith("http"))
    monkeypatch.setattr(research_engine, "REVIEW_SOURCE_CHECK_ENABLED", True)
    return state


def _page(text, status=200):
    return status, "text/html", text + LONG, []


def test_prompt_asks_for_the_official_site_without_guessing():
    prompt = build_review_backfill_prompt(["ROOFTOP sauna"], "吉祥寺", "サウナ", 10)
    assert "official_url" in prompt
    assert "推測で URL を書かない" in prompt
    assert "口コミサイト・予約サイト・地図・SNS・ブログは公式サイトではない" in prompt


def test_backfill_keeps_a_candidate_only_for_spots_without_a_url(gemini):
    gemini["rows"] = [
        {"name": "ROOFTOP sauna", "official_url": "https://rooftop.example/", "reviews": []},
        {"name": "MONSTER", "official_url": "https://other.example/", "reviews": []},
        {"name": "秀の湯", "official_url": "javascript:alert(1)", "reviews": []},
    ]
    spots = [
        {"name": "ROOFTOP sauna", "url": ""},
        {"name": "MONSTER", "url": "https://monstersauna.example/"},
        {"name": "秀の湯", "url": ""},
    ]
    backfill_reviews(spots, "吉祥寺", "サウナ", "k")
    assert spots[0]["_official_url_candidate"] == "https://rooftop.example/"
    assert "_official_url_candidate" not in spots[1], "既にある公式サイトを差し替えようとしている"
    assert "_official_url_candidate" not in spots[2]


def test_candidate_is_adopted_only_when_the_page_names_the_facility(pages):
    pages["table"] = {
        "https://rooftop.example/": _page("ROOFTOP sauna 吉祥寺の屋上サウナ"),
        "https://wrong.example/": _page("まったく別の店のページ"),
        "https://blocked.example/": (403, "", "", []),
    }
    spots = [
        {"name": "ROOFTOP sauna", "_official_url_candidate": "https://rooftop.example/"},
        {"name": "FLOBA", "_official_url_candidate": "https://wrong.example/"},
        {"name": "秀の湯", "_official_url_candidate": "https://blocked.example/"},
    ]
    assert verify_official_urls(spots) == 1
    assert spots[0]["url"] == "https://rooftop.example/" and spots[0]["url_source"] == "backfill"
    assert "url" not in spots[1], "別の店のページを公式サイトにしている"
    assert "url" not in spots[2], "確かめられないページを公式サイトにしている"
    assert all("_official_url_candidate" not in s for s in spots)


def test_review_and_booking_sites_are_not_taken_as_official(pages):
    url = "https://sauna-ikitai.com/saunas/12818"
    pages["table"] = {url: _page("ROOFTOP sauna のサ活")}
    spots = [{"name": "ROOFTOP sauna", "_official_url_candidate": url}]
    assert verify_official_urls(spots) == 0
    assert "url" not in spots[0]
    assert pages["fetched"] == [], "公式サイトになり得ない URL を開いている"


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://rooftop-sauna.example/", True),
        ("https://www.hidenoyu.example/index.html", True),
        ("https://sauna-ikitai.com/saunas/1", False),
        ("https://tabelog.com/tokyo/A1/", False),
        ("https://www.instagram.com/rooftop/", False),
        ("https://beauty.hotpepper.jp/slnH0001/", False),
        ("https://travel.rakuten.co.jp/HOTEL/1/", False),
        ("https://www.google.com/maps/place/x", False),
        ("https://note.com/a/n/n1", False),
        ("https://x.com/rooftop", False),
        ("https://box.example/", True),  # x.com で終わらない
    ],
)
def test_official_site_candidates(url, ok):
    assert is_official_site_candidate(url) is ok


def test_nothing_is_adopted_when_page_checks_are_disabled(pages, monkeypatch):
    monkeypatch.setattr(research_engine, "REVIEW_SOURCE_CHECK_ENABLED", False)
    pages["table"] = {"https://rooftop.example/": _page("ROOFTOP sauna")}
    spots = [{"name": "ROOFTOP sauna", "_official_url_candidate": "https://rooftop.example/"}]
    assert verify_official_urls(spots) == 0
    assert "url" not in spots[0] and "_official_url_candidate" not in spots[0]
    assert pages["fetched"] == []


def test_search_result_urls_are_not_taken_as_official(pages):
    url = "https://www.bing.com/search?q=ROOFTOP+sauna"
    spots = [{"name": "ROOFTOP sauna", "_official_url_candidate": url}]
    assert verify_official_urls(spots) == 0
    assert pages["fetched"] == []
