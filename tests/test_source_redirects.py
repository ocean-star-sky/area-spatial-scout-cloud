"""出典の転送用 URL (Google 検索グラウンディング) を実際のページの URL に置き換える。

実測 (12/11 新橋×サウナ): 出典つきの声 39 件中 11 件が
https://vertexaisearch.cloud.google.com/grounding-api-redirect/... で、一覧には「vertexaisearch」
としか出なかった。この URL は時間が経つと開けなくなることがあるため、収集時に転送先へ置き換える。
"""

import json

import pytest

import research_engine
from research_engine import GROUNDING_REDIRECT_PREFIX, resolve_grounding_redirect, resolve_source_urls

R1 = GROUNDING_REDIRECT_PREFIX + "AAA"
R2 = GROUNDING_REDIRECT_PREFIX + "BBB"


@pytest.fixture
def heads(monkeypatch):
    """HEAD の応答を差し替え、問い合わせた URL を記録する"""
    state = {"calls": [], "table": {}}

    def _fake(url):
        state["calls"].append(url)
        answer = state["table"].get(url)
        if isinstance(answer, Exception):
            raise answer
        return answer or (404, None)

    monkeypatch.setattr(research_engine, "_head_without_redirect", _fake)
    return state


def test_redirect_is_replaced_by_its_location(heads):
    heads["table"][R1] = (302, "https://saunatime.jp/saunas/4745/")
    assert resolve_grounding_redirect(R1) == "https://saunatime.jp/saunas/4745/"


def test_other_urls_are_left_alone_without_any_request(heads):
    """転送用ホスト以外へは問い合わせない (任意の URL へのアクセスに使わせない)"""
    for url in ("https://sauna-ikitai.com/saunas/1", "http://example.com", "", None, "javascript:alert(1)"):
        assert resolve_grounding_redirect(url) == url
    assert heads["calls"] == []


@pytest.mark.parametrize(
    "answer",
    [
        (404, None),                                   # 期限切れ
        (200, None),                                   # 転送しない
        (302, None),                                   # Location なし
        (302, "javascript:alert(1)"),                  # http(s) 以外
        (302, "/relative/path"),                       # 相対パス
        (302, GROUNDING_REDIRECT_PREFIX + "loop"),     # 転送用 URL への転送
        TimeoutError("slow"),                          # 通信の失敗
    ],
)
def test_unusable_answers_keep_the_original_url(heads, answer):
    heads["table"][R1] = answer
    assert resolve_grounding_redirect(R1) == R1


def test_review_and_report_sources_are_replaced_once_per_url(heads):
    heads["table"][R1] = (302, "https://saunatime.jp/a")
    heads["table"][R2] = (301, "https://www.jalan.net/b")
    spots = [
        {"reviews": ["声1", "声2"], "review_sources": [R1, "https://sauna-ikitai.com/x"]},
        {"reviews": ["声3"], "review_sources": [R1]},
        {"reviews": [], "review_sources": []},
    ]
    sources = [{"title": "saunatime.jp", "uri": R1}, {"title": "jalan.net", "uri": R2}, {"title": "x", "uri": "https://x.example"}]

    replaced = resolve_source_urls(spots, sources)

    assert spots[0]["review_sources"] == ["https://saunatime.jp/a", "https://sauna-ikitai.com/x"]
    assert spots[1]["review_sources"] == ["https://saunatime.jp/a"]
    assert [s["uri"] for s in sources] == ["https://saunatime.jp/a", "https://www.jalan.net/b", "https://x.example"]
    assert replaced == 4
    assert sorted(heads["calls"]) == [R1, R2], "同じ URL は 1 回だけ問い合わせる"


def test_nothing_to_resolve_makes_no_request(heads):
    spots = [{"reviews": ["声"], "review_sources": ["https://a.example/1"]}]
    assert resolve_source_urls(spots, [{"title": "a", "uri": "https://a.example"}]) == 0
    assert heads["calls"] == []


def test_research_result_carries_resolved_sources(monkeypatch, heads):
    """調査の結果 (口コミの出典・調査の出典) に転送用 URL を残さない"""
    heads["table"][R1] = (302, "https://saunatime.jp/saunas/4745/")
    body = json.dumps({"spots": [{"name": "検索済みサウナ", "reviews": [{"text": "水風呂が良い", "source_url": R1}]}]}, ensure_ascii=False)
    monkeypatch.setattr(research_engine, "ADDRESS_BACKFILL_ENABLED", False)
    monkeypatch.setattr(research_engine, "REVIEW_BACKFILL_ENABLED", False)
    monkeypatch.setattr(research_engine, "REVIEW_SOURCE_CHECK_ENABLED", False)
    monkeypatch.setattr(research_engine, "call_gemini", lambda *a, **k: {})
    monkeypatch.setattr(
        research_engine,
        "_extract_text_and_sources",
        lambda _res: ("```json " + body + " ```", [{"title": "saunatime.jp", "uri": R1}], ["新橋 サウナ"]),
    )

    data = research_engine.run_autonomous_research(area="新橋", theme="サウナ", count=3, api_key="k")

    assert data["spots"][0]["review_sources"] == ["https://saunatime.jp/saunas/4745/"]
    assert data["meta"]["sources"] == [{"title": "saunatime.jp", "uri": "https://saunatime.jp/saunas/4745/"}]
    assert data["meta"]["source_redirects_resolved"] == 2
