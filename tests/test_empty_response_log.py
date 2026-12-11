"""Gemini が本文の空の応答を返したとき、理由の手がかりをログと失敗理由に残す。

実測 (12/11 プレビュー): gemini-2.5-flash-lite が 2 秒で空の応答を返し、ログには
何も残らなかった。前の 2 モデルは検索を使わず、口コミは 1 件も載らなかった。
"""

import json

import pytest

import research_engine
from research_engine import ResearchUnavailable, describe_empty_response


def test_finish_reason_parts_and_tokens_are_described():
    res = {
        "candidates": [{"finishReason": "STOP", "content": {"parts": [{"thought": True}]},
                        "groundingMetadata": {"webSearchQueries": ["新橋 サウナ"]}}],
        "usageMetadata": {"promptTokenCount": 1200, "candidatesTokenCount": 0},
        "modelVersion": "gemini-2.5-flash-lite",
    }
    d = describe_empty_response(res)
    for part in ("candidates=1", "finishReason=STOP", "parts=1[thought]", "検索クエリ=1",
                 "tokens(入力/出力/思考)=1200/0/0", "modelVersion=gemini-2.5-flash-lite"):
        assert part in d


@pytest.mark.parametrize(
    "res,expected",
    [
        ({"promptFeedback": {"blockReason": "SAFETY"}}, "blockReason=SAFETY"),
        ({"candidates": [{"finishReason": "RECITATION"}]}, "finishReason=RECITATION"),
        ({"candidates": []}, "candidates=0"),
        ([], "応答が辞書ではない"),
    ],
)
def test_block_and_stop_reasons(res, expected):
    assert expected in describe_empty_response(res)


def test_research_reports_why_each_empty_response_was_rejected(monkeypatch, capsys):
    monkeypatch.setattr(
        research_engine, "call_gemini",
        lambda model, *a, **k: {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": []}}]},
    )

    with pytest.raises(ResearchUnavailable) as err:
        research_engine.run_autonomous_research(area="新橋", theme="サウナ", count=3, api_key="k",
                                                models=("m1", "m2"))

    assert [r for r in err.value.reasons if "応答テキストが空" in r and "finishReason=MAX_TOKENS" in r]
    out = capsys.readouterr().out
    # m1, m2, そして再試行の m1 (再試行は全体で 1 回だけ)
    assert out.count("応答テキストが空です (") == 2 + research_engine.PARSE_RETRY_BUDGET
    assert "m1" in out and "m2" in out


GOOD = {
    "candidates": [{
        "finishReason": "STOP",
        "content": {"parts": [{"text": '```json {"spots": [{"name": "オアシスサウナ アスティル", "address": "東京都港区新橋"}]} ```'}]},
        "groundingMetadata": {"webSearchQueries": ["新橋 サウナ"]},
    }]
}
EMPTY = {"candidates": [{"finishReason": "STOP", "content": {}}], "usageMetadata": {"candidatesTokenCount": 63}}


@pytest.fixture
def quiet_pipeline(monkeypatch):
    for flag in ("ADDRESS_BACKFILL_ENABLED", "REVIEW_BACKFILL_ENABLED", "REVIEW_SOURCE_CHECK_ENABLED"):
        monkeypatch.setattr(research_engine, flag, False)
    monkeypatch.setattr(research_engine, "PARSE_RETRY_BUDGET", 1)


def test_empty_response_is_retried_once_and_the_retry_is_used(monkeypatch, quiet_pipeline, capsys):
    """実測 (12/11): flash-lite は同じ日に空の応答と検索付きの正常な応答の両方を返した"""
    answers = {"lite": [EMPTY, GOOD]}
    calls = []

    def _fake(model, *a, **k):
        calls.append(model)
        return answers[model].pop(0)

    monkeypatch.setattr(research_engine, "call_gemini", _fake)

    data = research_engine.run_autonomous_research(area="新橋", theme="サウナ", count=3, api_key="k", models=("lite",))

    assert calls == ["lite", "lite"]
    assert data["spots"][0]["name"] == "オアシスサウナ アスティル"
    assert "空の応答だったため後で再試行します" in capsys.readouterr().out


def test_empty_response_is_not_retried_more_than_once(monkeypatch, quiet_pipeline):
    calls = []
    monkeypatch.setattr(research_engine, "call_gemini", lambda model, *a, **k: calls.append(model) or EMPTY)

    with pytest.raises(ResearchUnavailable):
        research_engine.run_autonomous_research(area="新橋", theme="サウナ", count=3, api_key="k", models=("a", "b"))

    assert calls == ["a", "b", "a"], "再試行は全体で 1 回まで (無料枠を食い潰さない)"


def test_api_key_never_appears_in_the_description():
    res = {"candidates": [{"finishReason": "STOP"}], "usageMetadata": {"promptTokenCount": 5}}
    assert "key" not in json.dumps(describe_empty_response(res)).lower()
