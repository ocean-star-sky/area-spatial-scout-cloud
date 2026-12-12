#!/usr/bin/env python3
"""画面確認用のローカルサーバー (Gemini API キー不要)。

調査部分だけを固定のデモデータに差し替えて、進捗表示・レポート・履歴・検索・
各種ダウンロードを手元のブラウザで確かめるためのもの。本番イメージには含めない
(.dockerignore / .gcloudignore で tools/ を除外している)。

    SCOUT_PASSWORD=<任意のテスト用キー> python tools/dev_server.py

施設名はすべて「デモ」と分かる架空の名前。住所は地図表示を確かめるために実在の
町名を使うが、その場所に該当の店があるわけではない。
"""

import copy
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("SCOUT_DATA_DIR", str(Path(__file__).resolve().parents[1] / "outputs" / "dev-data"))

import app as app_module  # noqa: E402

STEP_DELAY = float(os.environ.get("DEV_STEP_DELAY", "1.2"))

_ADDRESSES = [
    "東京都中央区銀座4-6-16", "東京都中央区銀座5-8-1", "東京都中央区銀座6-10-1", "東京都中央区銀座7-9-15",
    "東京都中央区銀座8-8-5", "東京都中央区銀座3-2-1", "東京都中央区銀座2-6-12", "東京都中央区銀座1-8-19",
    "東京都港区新橋1-12-9", "",
]



# 口コミ一覧の見え方を確かめるため、10 件ある施設・少ない施設・無い施設を混ぜる
DEMO_REVIEW_COUNTS = (10, 7, 2, 0, 10)
DEMO_VOICES = (
    "静かな個室で落ち着いて話ができた、という趣旨の声。",
    "駐車場が近く車で行きやすい、という声。",
    "週末の昼は混むが平日夜は空いている、という声。",
    "店員の説明が丁寧で初めてでも安心できた、という声。",
    "価格は高めだが満足度は高い、という声。",
)

def _demo_spot(i: int, theme: str) -> dict:
    address = _ADDRESSES[i % len(_ADDRESSES)]
    return {
        "id": f"spot_{i + 1}",
        "name": f"【デモ】{theme} {chr(0x3042 + i * 2)}の店",
        "category": f"{theme}（画面確認用の架空データ）",
        "rating": f"デモ評価 {3.9 - i * 0.07:.2f}" if i != 3 else "",
        "reviews_count": 420 - i * 37 if i != 3 else "",
        "address": address,
        "nearest_station": f"銀座駅 徒歩{2 + i}分" if i % 4 != 3 else "",
        "hours": "17:30〜23:00（日曜定休）" if i % 3 != 2 else "",
        "url": "https://example.com/" if i % 2 == 0 else "",
        "key_topics": ["個室あり", "カウンター", "接待向き", "駅近"][: 2 + i % 3],
        "pricing": "昼: 8,000円〜 ｜ 夜: 22,000円〜" if i % 5 != 4 else "",
        "popular_times": {"peak_time": "19:00〜21:00", "quiet_time": "17:30〜18:30"} if i % 2 == 0 else {},
        "reviews": [f"デモのクチコミ要約 {n + 1}。{DEMO_VOICES[(i + n) % len(DEMO_VOICES)]}" for n in range(DEMO_REVIEW_COUNTS[i % len(DEMO_REVIEW_COUNTS)])],
        # 2 件の施設は「以前の調査で出典なしに記録された文章」の見え方を確かめる用
        "review_sources": [
            "" if DEMO_REVIEW_COUNTS[i % len(DEMO_REVIEW_COUNTS)] == 2 else f"https://example.com/reviews/{i}/{n}"
            for n in range(DEMO_REVIEW_COUNTS[i % len(DEMO_REVIEW_COUNTS)])
        ],
        "photo_urls": [],
    }


# 写真の見え方を確かめるため、3 枚・1 枚・なし・2 枚 (公式サイトと口コミの出典ページ) を混ぜる
DEMO_PHOTO_COUNTS = (3, 1, 0, 2)


def _demo_photos(i: int, output_dir) -> list[dict]:
    from PIL import Image, ImageDraw

    photos = []
    for n in range(DEMO_PHOTO_COUNTS[i % len(DEMO_PHOTO_COUNTS)]):
        origin = "official" if n == 0 and i % 2 == 0 else "review_source"
        page = "https://example.com/" if origin == "official" else f"https://example.com/reviews/{i}/{n}"
        path = Path(output_dir) / f"spot_{i + 1}_photo_{n + 1}.jpg"
        img = Image.new("RGB", (1200, 800), ((40 + i * 23) % 256, (90 + n * 60) % 256, 150))
        ImageDraw.Draw(img).text((40, 40), f"DEMO PHOTO {i + 1}-{n + 1}", fill=(255, 255, 255))
        img.save(path, "JPEG")
        photos.append(
            {
                "path": str(path),
                "caption": "デモ（出典: example.com）",
                "source_url": f"https://example.com/img/{i}_{n}.jpg",
                "page_url": page,
                "photo_source": origin,
            }
        )
    return photos


def fake_research(area, theme, count=10, output_dir=None, progress=None, **_kwargs):
    def step(stage, detail):
        if progress:
            progress(stage, detail)
        time.sleep(STEP_DELAY)

    if "失敗" in theme:
        step("search", "demo-model")
        raise app_module.ResearchUnavailable(
            "Gemini から調査結果を取得できませんでした", ["demo-model: HTTP 429 quota exceeded (デモ)"]
        )
    step("search", "demo-model")
    step("address", "住所が空だった施設の所在地を確認しています")
    spots = [_demo_spot(i, theme) for i in range(count)]
    step("area", f"候補 {len(spots)} 件の所在地を照合しています")
    for s in spots:
        s["area_match"] = "address" if area in s["address"] else ("proximity" if s["address"] else "unverified")
        if s["area_match"] == "proximity":
            s["distance_km"] = 0.8
    step("reviews", f"{len(spots)} 件の利用者の声を出典つきで集めています")
    step("photos", "公式サイトなどの写真を取得しています")
    if output_dir:
        for i, s in enumerate(spots):
            s["photos"] = _demo_photos(i, output_dir)
    return copy.deepcopy(
        {
            "meta": {
                "area": area,
                "theme": theme,
                "scouted_at": time.strftime("%Y-%m-%d"),
                "summary_text": "【デモ】画面確認用の架空データです。実際の調査では、ここに検索で分かった事実だけの概要が入ります。",
                "findings": ["デモ所見 1: 個室を備えた店が中心部に集まっている", "デモ所見 2: 夜の価格帯は 2 万円前後が多い"],
                "strategic_advice": "1. 【デモ】接待なら個室の有無を先に確認する\n\n2. 【デモ】混雑のピークを避けて予約する",
                "sources": [{"title": "デモ出典 A", "uri": "https://example.com/a"}, {"title": "デモ出典 B", "uri": "https://example.com/b"}],
                "search_queries": [f"{area} {theme}", f"{area} {theme} 個室"],
                "grounding_status": "grounded",
                "requested_count": count,
                "area_verified_count": sum(1 for s in spots if s["area_match"] != "unverified"),
                "area_unverified_count": sum(1 for s in spots if s["area_match"] == "unverified"),
                "area_excluded": [{"name": "【デモ】エリア外の店", "address": "東京都渋谷区道玄坂1-1-1", "distance_km": 5.2}],
                "address_backfilled_count": 1,
                "area_match_radius_km": 3.0,
            },
            "spots": spots,
        }
    )


app_module.run_autonomous_research = fake_research

if __name__ == "__main__":
    import uvicorn

    if not os.environ.get("SCOUT_PASSWORD"):
        sys.exit("SCOUT_PASSWORD に任意のテスト用キーを設定して起動してください")
    uvicorn.run(app_module.app, host="127.0.0.1", port=int(os.environ.get("PORT", "8765")))
