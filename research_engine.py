#!/usr/bin/env python3
"""
research_engine.py
Google Gemini API (Google Search Grounding) でエリア×テーマのスポットを調査し、
構造化データ (JSON) を返すモジュール。

設計方針:
  リサーチが成立しなかった場合は ResearchUnavailable を送出する。
  架空のスポット・架空の口コミ・無関係なストック写真で「それらしい成果物」を
  作って返すことは行わない (調査レポートとしての信頼性を優先する)。
"""

import html
import ipaddress
import json
import os
import re
import socket
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from PIL import Image

from geocoding import geocode_candidates, haversine_km

# Gemini の無料枠は「モデル単位の 1 日あたりリクエスト数」で切られる
# (実測: 429 GenerateRequestsPerDayPerProjectPerModel-FreeTier)。
# そのため候補は必ず別モデルを並べ、1 モデルが枯渇しても次へ落ちるようにする。
# モデル ID は入れ替わりが速い (旧世代は予告のうえ廃止・別モデルへ転送される) ため、
# 再デプロイ無しで差し替えられるよう GEMINI_MODELS (カンマ区切り) で上書きできる。
_BUILTIN_MODELS = ("gemini-flash-latest", "gemini-2.5-flash", "gemini-2.5-flash-lite")


def _models_from_env() -> tuple:
    raw = os.environ.get("GEMINI_MODELS", "")
    names = tuple(m.strip() for m in raw.split(",") if re.fullmatch(r"[A-Za-z0-9._-]+", m.strip()))
    return names or _BUILTIN_MODELS


DEFAULT_MODELS = _models_from_env()
API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
REQUEST_TIMEOUT = 60.0
MAX_OUTPUT_TOKENS = 8192
PHOTOS_PER_SPOT = int(os.environ.get("PHOTOS_PER_SPOT", "3"))
# 写真を探すために 1 施設で開くページ数 (公式サイト + 口コミの出典ページ) と、画像の取得を試す回数
PHOTO_PAGE_LIMIT = 4
PHOTO_TRY_LIMIT = 6
# 公式サイトのページ本文から拾う <img> の数
PHOTO_INLINE_LIMIT = 8
# これより小さい画像はアイコン・ロゴ・サムネイルとみなして使わない
PHOTO_MIN_WIDTH, PHOTO_MIN_HEIGHT = 400, 250
PHOTO_MAX_BYTES = 15 * 1024 * 1024
# 64x64 に縮めて各色を 16 段階に丸めたときの色数。これ未満は文字だけのバナーやロゴの図柄とみなす
# (実測: 施設の写真 230〜610 色 / 予約バナー 59 色 / ロゴ 15 色)
PHOTO_MIN_COLORS = 100
# 白 (ほぼ白) の画素がこの割合以上なら、白地のロゴや案内画像とみなす
# (実測: 施設の写真 0〜26% / 白地のロゴ 55%)
PHOTO_MAX_WHITE = 0.45
# 写真は施設ごとに別サイトから取るので並列にできる。直列だと 1 件 5 秒のタイムアウトが
# 件数ぶん積み上がり、調査全体の待ち時間の大半を占めることがある。
PHOTO_WORKERS = int(os.environ.get("PHOTO_WORKERS", "6"))

# 指定エリアからこの距離を超えるスポットは「別エリア」として除外する。
# 実測 (新橋を基準): 銀座 0.5km / 虎ノ門 0.7km / 六本木 2.3km / 渋谷 5.2km /
# 新宿 5.6km / 池袋 8.0km / 横浜 26km。同一・隣接と別エリアはこの値で分離できる。
AREA_MATCH_RADIUS_KM = float(os.environ.get("AREA_MATCH_RADIUS_KM", "3.0"))

# 住所が空だったスポットについて、住所だけを聞き直す追加リクエストを行うか。
# 1リクエスト増えるため、Gemini のモデル別日次上限を使い切る環境では無効化できる。
ADDRESS_BACKFILL_ENABLED = os.environ.get("ADDRESS_BACKFILL", "1") != "0"
ADDRESS_BACKFILL_MAX = int(os.environ.get("ADDRESS_BACKFILL_MAX", "20"))

# クチコミの目標件数 (1 施設あたり)。アプリの「口コミ一覧」とレポートはこの件数まで載せる。
# 1回目の一括調査でここまで求めると JSON が maxOutputTokens で途切れてスポットごと落ちるため、
# 本調査とは別リクエストで集める (住所の backfill と同じ形)。
REVIEWS_TARGET = int(os.environ.get("REVIEWS_TARGET", "10"))
REVIEW_BACKFILL_ENABLED = os.environ.get("REVIEW_BACKFILL", "1") != "0"
REVIEW_BACKFILL_MAX = int(os.environ.get("REVIEW_BACKFILL_MAX", "20"))
# 1 リクエストで聞く施設数。実測 (12/9 10件を1回で依頼) では 1 施設あたり平均 2.5 件しか
# 返らず、10 施設 × 10 件 (≈1.5 万トークン) は maxOutputTokens=8192 にも収まらない。
# 3 施設ずつ (≈4,500 トークン) に分け、並列で聞く。
REVIEW_BACKFILL_BATCH = max(1, int(os.environ.get("REVIEW_BACKFILL_BATCH", "3")))
REVIEW_BACKFILL_WORKERS = max(1, int(os.environ.get("REVIEW_BACKFILL_WORKERS", "4")))

# Google 検索グラウンディングが返す出典は、Google の転送用 URL のことがある。
# 実測 (12/11 新橋×サウナ): 出典つきの声 39 件中 11 件がこの形で、一覧に「vertexaisearch」としか出ず、
# この URL は時間が経つと開けなくなることがある。収集時に転送先 (Location) を読み、実際のページに置き換える。
GROUNDING_REDIRECT_PREFIX = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/"
REDIRECT_RESOLVE_TIMEOUT = 5.0
REDIRECT_RESOLVE_WORKERS = 8

# 口コミの出典ページを実際に開いて、その施設のページかを確かめる。
# 実測 (12/11 新橋×サウナ): 出典つきの声 39 件中 13 件の出典が、存在しないページ (404) 5 件・
# 存在しないドメイン 3 件・画像 URL 4 件・別の施設のページ 1 件だった。出典 URL は Gemini が
# 応答の文章に自分で書いたもので、実際に読んだページとは限らないため。
REVIEW_SOURCE_CHECK_ENABLED = os.environ.get("REVIEW_SOURCE_CHECK", "1") != "0"
SOURCE_CHECK_TIMEOUT = 6.0
SOURCE_CHECK_MAX_BYTES = 768 * 1024
SOURCE_CHECK_WORKERS = 8
# 本文がこれより短い 2xx 応答は、自動アクセス向けの確認画面などとみなし「確認できない」扱いにする
SOURCE_CHECK_MIN_TEXT = 200
SOURCE_CHECK_LOG_LIMIT = 40

# 公式サイトから OGP 画像を拾うときの制限。HTML は先頭だけ読めば meta に届く。
OG_FETCH_TIMEOUT = 5.0
OG_HTML_MAX_BYTES = 512 * 1024

# JSON として読めない応答が返ったモデルを再試行する回数 (調査 1 回あたりの合計)。
# 実測 (9/20 18:14 阿佐ヶ谷): 検索は成立していたのに '{' を含まない散文が返り、
# 同じ条件の再実行では正常な JSON が返った = 間欠的。無料枠を食い潰さないよう 1 回。
PARSE_RETRY_BUDGET = int(os.environ.get("PARSE_RETRY_BUDGET", "1"))


class ResearchUnavailable(RuntimeError):
    """調査が成立しなかった。呼び出し元は捏造せず失敗として扱うこと。"""

    def __init__(self, message: str, reasons: list[str] | None = None):
        super().__init__(message)
        self.reasons = reasons or []


def is_public_http_url(url: str) -> bool:
    """外部から取得してよい URL か判定する。

    画像 URL は LLM 応答（=外部 Web の影響下にある untrusted 入力）なので、
    そのまま取得するとサーバ内部やクラウドのメタデータサーバへ要求を出せてしまう。
    http/https 以外と、名前解決先が内部アドレスになるホストを拒否する。
    """
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
    except (socket.gaierror, UnicodeError, ValueError):
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    return bool(infos)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """リダイレクト先で内部アドレスへ飛ばされるのを防ぐため、転送自体を許可しない"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _head_without_redirect(url: str):
    """転送を辿らずに HEAD を送り、(ステータス, Location) を返す。テストで差し替える。"""
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    try:
        with opener.open(req, timeout=REDIRECT_RESOLVE_TIMEOUT) as res:
            return res.status, res.headers.get("Location")
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Location") if e.headers else None


def resolve_grounding_redirect(url: str) -> str:
    """Google の転送用 URL なら転送先の URL を返す。それ以外・失敗時は元の URL のまま。

    問い合わせ先は Google の転送用ホストに限り、転送先そのものへはアクセスしない。
    """
    if not isinstance(url, str) or not url.startswith(GROUNDING_REDIRECT_PREFIX):
        return url
    try:
        status, location = _head_without_redirect(url)
    except Exception as e:
        print(f"[Source] 転送先を確認できません ({type(e).__name__})。元の URL のまま扱います")
        return url
    location = (location or "").strip()
    if 300 <= int(status or 0) < 400 and location.lower().startswith(("http://", "https://")):
        if not location.startswith(GROUNDING_REDIRECT_PREFIX):
            return location
    return url


def resolve_source_urls(spots: list[dict], sources: list[dict]) -> int:
    """口コミの出典と調査の出典にある転送用 URL を、実際のページの URL に置き換える。

    同じ URL は 1 回だけ問い合わせる。置き換えた件数 (延べ) を返す。
    """
    targets = set()
    for spot in spots:
        for url in spot.get("review_sources") or []:
            if isinstance(url, str) and url.startswith(GROUNDING_REDIRECT_PREFIX):
                targets.add(url)
    for src in sources:
        url = src.get("uri") if isinstance(src, dict) else None
        if isinstance(url, str) and url.startswith(GROUNDING_REDIRECT_PREFIX):
            targets.add(url)
    if not targets:
        return 0

    ordered = sorted(targets)
    with ThreadPoolExecutor(max_workers=min(REDIRECT_RESOLVE_WORKERS, len(ordered))) as pool:
        resolved = dict(zip(ordered, pool.map(resolve_grounding_redirect, ordered), strict=True))

    replaced = 0
    for spot in spots:
        urls = spot.get("review_sources")
        if not isinstance(urls, list):
            continue
        for i, url in enumerate(urls):
            new = resolved.get(url, url) if isinstance(url, str) else url
            if new != url:
                urls[i] = new
                replaced += 1
    for src in sources:
        if isinstance(src, dict) and isinstance(src.get("uri"), str):
            new = resolved.get(src["uri"], src["uri"])
            if new != src["uri"]:
                src["uri"] = new
                replaced += 1
    print(f"[Source] 転送用 URL {len(ordered)}種のうち {sum(1 for k, v in resolved.items() if k != v)}種を実際のページに置き換えました")
    return replaced


_NAME_PUNCT_RE = re.compile(r"[\s&・.,'’\"_/!?~〜()\[\]【】「」『』|:：;；\-–—#＃+＊*]+")
_PAREN_RE = re.compile(r"[（(【\[].*?[)）】\]]")
# 施設名の照合で、それだけでは決め手にならない語 (業態・地名・店舗の区別)
_GENERIC_NAME_TOKENS = {
    "sauna", "spa", "サウナ", "スパ", "温泉", "銭湯", "カフェ", "cafe", "coffee", "hotel", "ホテル",
    "ginza", "shinbashi", "shimbashi", "tokyo", "east", "west", "north", "south",
    "銀座", "新橋", "東京", "本店", "支店", "別館", "新館", "店",
}
_SCRIPT_STYLE_RE = re.compile(r"<(script|style|noscript)\b.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_CHARSET_ALIASES = {"windows-31j": "cp932", "shift_jis": "cp932", "shift-jis": "cp932", "sjis": "cp932", "x-sjis": "cp932", "ms932": "cp932"}
_META_CHARSET_RE = re.compile(rb"charset\s*=\s*[\"']?\s*([A-Za-z0-9_\-]+)", re.IGNORECASE)


def _name_fold(text: str) -> str:
    """施設名の照合用の正規化 (全角/半角・大小文字・記号と空白の揺れを吸収)"""
    return _NAME_PUNCT_RE.sub("", unicodedata.normalize("NFKC", str(text or "")).casefold())


def _name_keys(name: str) -> list[str]:
    """ページ本文に現れれば「その施設のページ」とみなす手がかりの一覧。"""
    raw = unicodedata.normalize("NFKC", str(name or ""))
    keys = []
    # 全体 / 括弧を全部除いたもの / 【旧 …】のような注記だけ除いたもの (「En（えん）」の読みは残す)
    for variant in (raw, _PAREN_RE.sub(" ", raw), re.sub(r"[【\[].*?[】\]]", " ", raw)):
        key = _name_fold(variant)
        if len(key) >= 3:
            keys.append(key)
    # 括弧の中 (旧店名など) と、空白で区切られた語のうち固有のもの
    pieces = re.split(r"[\s　/・()（）【】\[\]]+", raw)
    for piece in pieces:
        key = _name_fold(piece)
        if not key or key in _GENERIC_NAME_TOKENS:
            continue
        minimum = 5 if key.isascii() else 3
        if len(key) >= minimum:
            keys.append(key)
    # 「BAN SAUNA GINZA EAST.」のように語が全て一般語なら、先頭からの連結を手がかりにする
    words = [_name_fold(w) for w in pieces if _name_fold(w)]
    for n in range(len(words) - 1, 1, -1):
        joined = "".join(words[:n])
        if len(joined) >= 6:
            keys.append(joined)
    # 「91°」のように数字と記号だけの語は、温度や番地としてどのページにも出てくるので使わない
    keys = [k for k in keys if sum(unicodedata.category(c).startswith("L") for c in k) >= 2]
    return list(dict.fromkeys(keys))


_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def _page_title(doc: str) -> str:
    """ページの <title> と og:title (写真をその施設のものとみなしてよいかの判断に使う)"""
    parts = []
    m = _TITLE_RE.search(doc)
    if m:
        parts.append(html.unescape(_TAG_RE.sub(" ", m.group(1))).strip())
    for tag in _META_TAG_RE.finditer(doc):
        key = _META_KEY_RE.search(tag.group(0))
        if key and key.group(1).lower() == "og:title":
            val = _META_CONTENT_RE.search(tag.group(0))
            if val:
                parts.append(html.unescape(val.group(1)).strip())
            break
    return " ".join(p for p in parts if p)[:300]


def title_names_facility(name: str, title: str) -> bool:
    """ページの題名にその施設の名前が入っているか"""
    folded = _name_fold(title or "")
    return bool(folded) and any(key in folded for key in _name_keys(name))


def _fetch_source_page(url: str) -> tuple:
    """出典ページを取得し (ステータス, Content-Type, 本文テキスト, 代表画像URL, 題名) を返す。通信の失敗は 0。

    転送は 1 ホップずつ is_public_http_url に通す (内部アドレスへ誘導されたら止める)。
    代表画像 (og:image) はここで一緒に読み、写真の取得で同じページを開き直さない。
    口コミサイトは短時間に何度も開くと確認用のページしか返さなくなるため (サウナイキタイで実測)。
    """
    opener = urllib.request.build_opener(_ValidatedRedirect)
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "ja,en;q=0.5",
    })
    try:
        with opener.open(req, timeout=SOURCE_CHECK_TIMEOUT) as res:
            status = getattr(res, "status", 200) or 200
            ctype = (res.headers.get("Content-Type") or "").lower()
            if ctype and "html" not in ctype:
                return status, ctype, "", [], ""
            raw = res.read(SOURCE_CHECK_MAX_BYTES)
            charset = res.headers.get_content_charset()
            final_url = res.geturl() or url
    except urllib.error.HTTPError as e:
        return e.code, "", "", [], ""
    except Exception:
        return 0, "", "", [], ""
    if not charset:
        m = _META_CHARSET_RE.search(raw[:4096])
        charset = m.group(1).decode("ascii", "ignore") if m else "utf-8"
    # 実測: じゃらんは Content-Type で windows-31j を名乗る (Python の名前は cp932)。
    # Shift_JIS 宣言のページも機種依存文字 (①・髙 など) を含むことが多いので cp932 で読む。
    charset = _CHARSET_ALIASES.get(charset.strip().lower(), charset.strip())
    try:
        doc = raw.decode(charset, errors="ignore")
    except LookupError:
        doc = raw.decode("utf-8", errors="ignore")
    text = html.unescape(_TAG_RE.sub(" ", _SCRIPT_STYLE_RE.sub(" ", doc)))
    return status, ctype or "text/html", text, _og_image_urls(final_url, doc), _page_title(doc)


# 200 のまま「無い」と答えるページ (soft 404) の決まり文句。_name_fold 済みの形で持つ。
_GONE_PHRASES = tuple(
    _name_fold(p)
    for p in (
        "掲載終了しました", "掲載を終了しました", "ページが見つかりません", "ページは見つかりませんでした",
        "お探しのページは", "ページは存在しません", "ページが存在しません", "記事は削除されました",
        "page not found", "404 not found",
    )
)


_SEARCH_HOSTS = ("google.", "bing.com", "search.yahoo.", "duckduckgo.com")


def is_search_result_url(url: str) -> bool:
    """検索エンジンの検索結果ページか。検索語に施設名が入るので、開くと施設名が「見つかって」しまう。

    実測 (12/11 新橋×サウナ): 口コミ 4 件の出典が
    https://search.google.com/search/reviews?q=オアシスサウナ+アスティル+新橋+口コミ だった。
    """
    try:
        parsed = urllib.parse.urlsplit(str(url))
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if not any(h in host for h in _SEARCH_HOSTS):
        return False
    # Google マップの施設ページ (maps.google.com/?cid= など) は検索結果ではない
    if host.startswith("maps.") or parsed.path.startswith("/maps"):
        return False
    return "/search" in parsed.path or "q=" in parsed.query


def judge_review_source(name: str, page: tuple[int, str, str] | str | None) -> tuple[bool, str]:
    """取得した出典ページから、その口コミを載せてよいかを決める。(載せるか, 理由)。

    page が None は「URL として取得を許可できない」(存在しないドメイン・内部アドレスなど)。
    断られた・時間切れなど確かめられないときは載せる (確かめようがない大手サイトを一律に落とさない)。
    """
    if page is None:
        return False, "取得できないドメイン"
    if page == "search":
        return False, "検索結果の URL (出典ではない)"
    status, ctype, text = page[:3]
    if status in (404, 410):
        return False, "存在しないページ"
    if status == 0 or status >= 400:
        return True, "確認できない (アクセス拒否・時間切れ)"
    if ctype.startswith("image/"):
        return False, "画像 (ページではない)"
    if "html" not in ctype:
        return True, "確認できない (HTML 以外)"
    folded = _name_fold(text)
    if any(key in folded for key in _name_keys(name)):
        return True, "施設名を確認"
    # 実測 (12/11 楽天トラベル): 200 のまま「指定されたページは掲載終了しました。」だけを返す。
    # 本文が短いので確認画面と区別できず、そのまま載っていた。
    if any(phrase in folded for phrase in _GONE_PHRASES):
        return False, "存在しないページ (掲載終了など)"
    if len(folded) < SOURCE_CHECK_MIN_TEXT:
        return True, "確認できない (本文が読めない)"
    return False, "施設名がページにない (別の施設の可能性)"


def verify_review_sources(spots: list[dict]) -> int:
    """口コミの出典ページを開いて確かめ、載せられないものを外す。外した件数を返す。"""
    if not REVIEW_SOURCE_CHECK_ENABLED:
        return 0
    urls = sorted({u for s in spots for u in (s.get("review_sources") or []) if has_review_source(u)})
    if not urls:
        return 0

    def _load(url: str):
        if is_search_result_url(url):
            return url, "search"
        if not is_public_http_url(url):
            return url, None
        return url, _fetch_source_page(url)

    with ThreadPoolExecutor(max_workers=min(SOURCE_CHECK_WORKERS, len(urls))) as pool:
        pages = dict(pool.map(_load, urls))

    removed = 0
    reasons: dict[str, int] = {}
    dropped: list[str] = []
    for spot in spots:
        normalize_spot_reviews(spot)
        kept_texts, kept_sources = [], []
        for text, url in zip(spot["reviews"], spot["review_sources"], strict=True):
            ok, why = judge_review_source(spot.get("name", ""), pages.get(url)) if has_review_source(url) else (False, "出典なし")
            reasons[why] = reasons.get(why, 0) + 1
            if ok:
                kept_texts.append(text)
                kept_sources.append(url)
            else:
                removed += 1
                dropped.append(f"{spot.get('name', '')[:20]} | {why} | {str(url)[:120]}")
        spot["reviews"] = kept_texts
        spot["review_sources"] = kept_sources
        # 出典として残したページの代表画像 (写真の取得で使う。保存前に消す)。
        # 題名にその施設の名前があるページに限る。まとめ記事 (「新橋駅サウナおすすめ4選」) の
        # 見出し画像や、複数の施設を並べた画像を、その施設の写真として出さないため (実測)。
        spot["_source_images"] = {
            u: list(pages[u][3])
            for u in kept_sources
            if isinstance(pages.get(u), tuple) and len(pages[u]) > 4 and title_names_facility(spot.get("name", ""), pages[u][4])
        }
    summary = " / ".join(f"{k} {v}件" for k, v in sorted(reasons.items(), key=lambda kv: -kv[1]))
    print(f"[Source Check] 出典ページ {len(urls)}件を確認し、口コミ {removed}件を外しました ({summary})")
    # 外した出典は後から人が開いて確かめられるように残す (公開ページの URL だけで、本文は残さない)
    for line in dropped[:SOURCE_CHECK_LOG_LIMIT]:
        print(f"[Source Check] 外した出典: {line}")
    if len(dropped) > SOURCE_CHECK_LOG_LIMIT:
        print(f"[Source Check] ほか {len(dropped) - SOURCE_CHECK_LOG_LIMIT}件")
    return removed


def photo_color_count(img: Image.Image) -> int:
    """写真らしさの目安: 64x64 に縮め、各色を 16 段階に丸めたときの色の数"""
    small = img.convert("RGB").resize((64, 64)).point(lambda v: v >> 4 << 4)
    return len(small.getcolors(64 * 64) or [])


def photo_white_share(img: Image.Image) -> float:
    """ほぼ白 (各色 236 以上) の画素の割合 (64x64 に縮めて数える)"""
    raw = img.convert("RGB").resize((64, 64)).tobytes()  # Pillow の版に依らない読み方
    white = sum(1 for i in range(0, len(raw), 3) if raw[i] > 235 and raw[i + 1] > 235 and raw[i + 2] > 235)
    return white / (64 * 64)


def download_and_crop_image(url: str, output_path: Path, target_w: int = 1200, target_h: int = 800) -> bool:
    """Webから画像をダウンロードし、指定アスペクト比で高品質リサイズ"""
    if not is_public_http_url(url):
        print(f"[Warning] 取得を許可しないURLのためスキップ: {url[:80]}")
        return False
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    try:
        with opener.open(req, timeout=5) as res:
            body = res.read(PHOTO_MAX_BYTES + 1)
        if len(body) > PHOTO_MAX_BYTES:
            raise ValueError("画像が大きすぎます")
        with open(output_path, "wb") as f:
            f.write(body)

        with Image.open(output_path) as img:
            img = img.convert("RGB")
            target_ratio = target_w / target_h
            w, h = img.size
            if w < PHOTO_MIN_WIDTH or h < PHOTO_MIN_HEIGHT:
                # アイコン・ロゴ・小さなサムネイルを引き伸ばして「施設の写真」にしない
                raise ValueError(f"画像が小さすぎます ({w}x{h})")
            if w / h > target_ratio:
                new_w = int(h * target_ratio)
                left = (w - new_w) // 2
                img = img.crop((left, 0, left + new_w, h))
            else:
                new_h = int(w / target_ratio)
                top = (h - new_h) // 2
                img = img.crop((0, top, w, top + new_h))
            img = img.resize((target_w, target_h), Image.Resampling.LANCZOS)
            colors = photo_color_count(img)
            if colors < PHOTO_MIN_COLORS:
                raise ValueError(f"写真ではなく図柄のようです (色数 {colors})")
            white = photo_white_share(img)
            if white >= PHOTO_MAX_WHITE:
                raise ValueError(f"白地のロゴや案内画像のようです (白 {white:.0%})")
            img.save(output_path, "JPEG", quality=85)
        return True
    except Exception as e:
        print(f"[Warning] 画像ダウンロード失敗 ({url}): {e}")
        output_path.unlink(missing_ok=True)
        return False


class _ValidatedRedirect(urllib.request.HTTPRedirectHandler):
    """転送先を毎ホップ検証する。

    公式サイトは http->https や www 付与で転送するのが普通なので、画像直取得で使う
    _NoRedirect (転送全面禁止) をページ取得に流用すると大半が取れない。かわりに
    転送先URLを1ホップずつ is_public_http_url に通し、内部アドレスへ誘導されたら止める。
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_public_http_url(newurl):
            print(f"[OGP] 転送先が許可されないためたどりません: {newurl[:80]}")
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch_html_head(page_url: str) -> tuple[str, str] | None:
    """ページ HTML の先頭 (最大 OG_HTML_MAX_BYTES) を取得する。(最終URL, HTML) を返す。"""
    opener = urllib.request.build_opener(_ValidatedRedirect)
    req = urllib.request.Request(
        page_url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Accept": "text/html,application/xhtml+xml",
        },
    )
    try:
        with opener.open(req, timeout=OG_FETCH_TIMEOUT) as res:
            ctype = (res.headers.get("Content-Type") or "").lower()
            if ctype and "html" not in ctype:
                return None
            raw = res.read(OG_HTML_MAX_BYTES)
            charset = res.headers.get_content_charset() or "utf-8"
            final_url = res.geturl() or page_url
    except Exception as e:
        print(f"[OGP] ページを取得できません ({page_url[:60]}): {type(e).__name__}")
        return None
    try:
        return final_url, raw.decode(charset, errors="ignore")
    except LookupError:
        return final_url, raw.decode("utf-8", errors="ignore")


# og:image を優先し、無ければ twitter:image を使う。
_OG_IMAGE_KEYS = ("og:image", "og:image:secure_url", "og:image:url", "twitter:image", "twitter:image:src")
_META_TAG_RE = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
_META_KEY_RE = re.compile(r"(?:property|name)\s*=\s*[\"\']?\s*([a-zA-Z0-9:_-]+)", re.IGNORECASE)
_META_CONTENT_RE = re.compile(r"content\s*=\s*[\"\']([^\"\']+)[\"\']", re.IGNORECASE)


def _og_image_urls(final_url: str, html_text: str) -> list[str]:
    """ページが宣言している代表画像 (og:image → twitter:image の順)"""
    found: dict[str, str] = {}
    for tag in _META_TAG_RE.finditer(html_text):
        raw_tag = tag.group(0)
        m_key = _META_KEY_RE.search(raw_tag)
        if not m_key:
            continue
        key = m_key.group(1).lower()
        if key not in _OG_IMAGE_KEYS or key in found:
            continue
        m_val = _META_CONTENT_RE.search(raw_tag)
        if m_val and m_val.group(1).strip():
            found[key] = m_val.group(1).strip()

    urls: list[str] = []
    for key in _OG_IMAGE_KEYS:
        if key not in found:
            continue
        # OGP の content は相対パスでも規約違反ではないため絶対URLへ直す
        candidate = urllib.parse.urljoin(final_url, html.unescape(found[key]))
        if is_public_http_url(candidate):
            if candidate not in urls:
                urls.append(candidate)
            continue
        print(f"[OGP] 画像URLが許可されないため使いません: {candidate[:80]}")
    return urls


def fetch_og_image_url(page_url: str) -> str | None:
    """公式サイトの OGP 画像URLを返す。取得できなければ None。

    Gemini は photo_urls を空で返すことが多い (実測: 3ジョブ連続で 0件)。
    施設の公式サイトは本調査で既に取れているので、そのページが自ら宣言している
    代表画像 (og:image) を写真候補にする。追加の外部APIは使わない。
    """
    page_url = (page_url or "").strip()
    if not page_url or not is_public_http_url(page_url):
        return None
    fetched = _fetch_html_head(page_url)
    if not fetched:
        return None
    urls = _og_image_urls(*fetched)
    return urls[0] if urls else None


# 写真ではない画像 (ロゴ・アイコン・ボタン・バナー・アプリの案内など) のファイル名
_NON_PHOTO_RE = re.compile(
    r"logo|ロゴ|icon|favicon|sprite|btn|button|badge|bnr|appstore|app-store|googleplay|google-play"
    r"|arrow|loading|spacer|blank|no[-_]?image|avatar|profile|qr[-_.]"
    # 地図・フロア案内・SNS のボタン (実測: グランハマーの /img/map/8R.png、コリドーの湯の sns_twitter_b.png)
    r"|/maps?/|[-_]maps?[-_.]|floor|access[-_]?map|sns[-_]|twitter|facebook|instagram|line[-_]?(?:btn|icon)",
    re.IGNORECASE,
)
# 口コミサイトやブログが全ページ共通で使う代表画像 (施設の写真ではない)
_GENERIC_OG_RE = re.compile(r"/(?:og|ogp|og[-_]?image|ogimage|default|common|share|site)[-_.\w]*\.(?:jpe?g|png|webp)", re.I)
_IMG_TAG_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_IMG_ATTR_RES = tuple(
    re.compile(rf"\b{name}\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
    for name in ("data-src", "data-original", "data-lazy-src", "src")
)


def is_photo_like_url(url: str) -> bool:
    """URL から見て施設の写真になり得る画像か (ロゴ・アイコン・SVG・GIF を除く)"""
    path = urllib.parse.unquote(urllib.parse.urlparse(url or "").path)
    if not path or path.endswith("/") or path.lower().endswith((".svg", ".gif", ".ico")):
        return False
    return not _NON_PHOTO_RE.search(path)


def page_image_urls(page_url: str, inline: bool = False) -> list[str]:
    """ページから写真の候補 URL を集める (代表画像が先、inline なら本文の <img> も)。

    取得先は外部ページなので、画像 URL も 1 つずつ is_public_http_url で検証する。
    """
    page_url = (page_url or "").strip()
    if not page_url or not is_public_http_url(page_url):
        return []
    fetched = _fetch_html_head(page_url)
    if not fetched:
        return []
    final_url, html_text = fetched
    urls = _og_image_urls(final_url, html_text)
    if inline:
        picked = 0
        for tag in _IMG_TAG_RE.finditer(html_text):
            if picked >= PHOTO_INLINE_LIMIT:
                break
            for attr in _IMG_ATTR_RES:
                m = attr.search(tag.group(0))
                if not m or m.group(1).strip().startswith("data:"):
                    continue
                candidate = urllib.parse.urljoin(final_url, html.unescape(m.group(1).strip()))
                if is_public_http_url(candidate) and is_photo_like_url(candidate) and candidate not in urls:
                    urls.append(candidate)
                    picked += 1
                break
    return [u for u in urls if is_photo_like_url(u)]


def extract_json_from_text(text: str) -> dict:
    """LLM応答テキストからJSONオブジェクトを抽出する。抽出できなければ ValueError。"""
    text = text.strip()

    # 1. コードブロック抽出
    m = re.search(r"```(?:json)?\s*([\s\S]*?)(?:```|$)", text)
    if m:
        text = m.group(1).strip()

    fb = text.find("{")
    if fb == -1:
        raise ValueError("JSONの開始 '{' が見つかりません")
    text = text[fb:]

    # 2. そのままパース
    try:
        return json.loads(text, strict=False)
    except Exception:
        pass

    # 3. 末尾カンマ除去
    cleaned = re.sub(r",\s*([\]}])", r"\1", text)
    try:
        return json.loads(cleaned, strict=False)
    except Exception:
        pass

    # 4. 途切れ自動修復（未完了の括弧・文字列を補完）
    stack = []
    in_str = False
    esc = False
    for c in cleaned:
        if esc:
            esc = False
            continue
        if c == "\\":
            esc = True
            continue
        if c == '"':
            in_str = not in_str
            continue
        if not in_str:
            if c in "{[":
                stack.append("}" if c == "{" else "]")
            elif c in "}]":
                if stack and stack[-1] == c:
                    stack.pop()

    repaired = cleaned
    if in_str:
        repaired += '"'
    repaired = re.sub(r"[:,\s]+$", "", repaired)
    repaired += "".join(reversed(stack))
    try:
        return json.loads(repaired, strict=False)
    except Exception:
        pass

    # 5. 最後の完全なスポットで打ち切って閉じる
    last_spot_end = cleaned.rfind("},")
    if last_spot_end != -1:
        try:
            return json.loads(cleaned[: last_spot_end + 1] + "]}", strict=False)
        except Exception:
            pass

    raise ValueError("応答から有効なJSONを抽出できませんでした")


def classify_genre(text: str) -> str:
    """ジャンル判定 — 異ジャンルの混入を弾くために使用"""
    t = (text or "").lower()
    if any(k in t for k in ["サウナ", "スパ", "銭湯", "温泉", "風呂", "ロウリュ", "水風呂", "sauna"]):
        return "サウナ"
    if any(k in t for k in ["鮨", "寿司", "すし", "sushi"]):
        return "鮨"
    if any(k in t for k in ["コワーキング", "シェアオフィス", "オフィス", "ラウンジ", "作業", "ワークスペース", "coworking"]):
        return "コワーキング"
    if any(k in t for k in ["イベント", "展示", "ホール", "アリーナ", "ビッグサイト", "カンファレンス"]):
        return "イベント"
    return "その他"


def build_prompt(area: str, theme: str, count: int) -> str:
    """Gemini へ渡す調査プロンプトを組み立てる"""
    return f"""
あなたは商業空間・飲食・施設の調査コンサルタントです。
Google 検索を必ず使い、エリア「{area}」における「{theme}」の上位{count}件を調査してください。

【厳守事項】
1. 検索で実在が確認できた施設のみを挙げること。推測で店名・住所・料金を創作しないこと。
2. 確認できなかった項目は、値を空文字 "" にすること。埋め合わせの作り話をしないこと。
3. クチコミ (reviews) には、検索結果に実際に存在した利用者の声の要約のみを、1施設あたり最大2件入れること。
   各要素は {{"text": 要約, "source_url": その声を確認できたページのURL}} とし、URLを示せない声は入れないこと。
   店・運営者自身の紹介文や広告文は利用者の声ではないので入れないこと。見つからない場合は空配列 [] にすること。
4. テーマが「個室」「接待」を含む場合は、個室の有無を検索で確認できた施設を優先すること。
5. 住所は地図生成に使うため、検索で確認できた施設は必ず正式表記 (東京都…丁目…番…) で
   記載すること。ただし確認できない場合に住所を創作してはならない (空文字のままにする)。
6. 出力は ```json ... ``` のコードブロック内に、下記スキーマのJSONのみ。
   応答の最初の文字から ```json で始めること。調査の経過・前置き・要約文・謝辞を
   本文に書かないこと (実測: 散文だけを返して解析不能になる回がある)。

【出力JSONスキーマ】
{{
  "meta": {{
    "area": "{area}",
    "theme": "{theme}",
    "scouted_at": "{datetime.now().strftime('%Y-%m-%d')}",
    "summary_text": "調査概要 (300字程度、検索で分かった事実のみ)",
    "findings": ["事実に基づく所見1", "所見2", "所見3", "所見4"],
    "strategic_advice": "1. 【…】…\\n\\n2. 【…】…"
  }},
  "spots": [
    {{
      "id": "spot_1",
      "name": "施設・店舗名",
      "category": "業態・特徴",
      "rating": "評価 (確認できた場合のみ。例: 食べログ 3.65)",
      "reviews_count": 350,
      "address": "東京都…",
      "nearest_station": "最寄駅と徒歩分数 (例: 銀座駅 徒歩3分。確認できなければ空文字)",
      "hours": "営業時間・定休日 (確認できた場合のみ。40字以内)",
      "url": "公式サイトまたは予約URL",
      "key_topics": ["特徴1", "特徴2", "特徴3", "特徴4"],
      "pricing": "昼: … ｜ 夜: …",
      "popular_times": {{"peak_time": "", "quiet_time": ""}},
      "reviews": [{{"text": "実在する利用者のクチコミの要約", "source_url": "https://…"}}],
      "photo_urls": ["公式サイト等にある画像の直リンクURL (無ければ空配列)"]
    }}
  ]
}}
"""


def call_gemini(model: str, prompt: str, api_key: str, timeout: float = REQUEST_TIMEOUT) -> dict:
    """Gemini REST API を Google Search グラウンディング付きで1回呼ぶ。応答JSONを返す。"""
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        # 実測: google_search を付けると webSearchQueries が返り実際に検索が走る。
        "tools": [{"google_search": {}}],
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": MAX_OUTPUT_TOKENS,
            # 本プロジェクトの Gemini 運用既定。実測で検索の発火は阻害しない。
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }
    url = f"{API_BASE}/{model}:generateContent?key={urllib.parse.quote(api_key.strip())}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return json.loads(res.read().decode("utf-8"))


def _extract_text_and_sources(res_json: dict) -> tuple[str, list[dict], list[str]]:
    """Gemini 応答から本文テキスト・グラウンディング出典・検索クエリを取り出す"""
    candidates = res_json.get("candidates", [])
    if not candidates:
        return "", [], []
    cand = candidates[0]
    parts = cand.get("content", {}).get("parts", [])
    text = "".join(p.get("text", "") for p in parts if "text" in p).strip()

    gm = cand.get("groundingMetadata", {}) or {}
    sources = []
    for chunk in gm.get("groundingChunks", []) or []:
        web = chunk.get("web") or {}
        if web.get("uri"):
            sources.append({"title": web.get("title", ""), "uri": web["uri"]})
    queries = list(gm.get("webSearchQueries", []) or [])
    return text, sources, queries


def describe_empty_response(res_json) -> str:
    """本文が空だった Gemini 応答について、原因の手がかりを 1 行にまとめる (ログ用)。

    finishReason (SAFETY / RECITATION / MAX_TOKENS など)、promptFeedback.blockReason、
    部品の種類、トークン数を並べる。本文やキーは含めない。
    """
    if not isinstance(res_json, dict):
        return f"応答が辞書ではない ({type(res_json).__name__})"
    items = []
    feedback = res_json.get("promptFeedback") or {}
    if feedback.get("blockReason"):
        items.append(f"blockReason={feedback['blockReason']}")
    candidates = res_json.get("candidates") or []
    items.append(f"candidates={len(candidates)}")
    if candidates:
        cand = candidates[0] if isinstance(candidates[0], dict) else {}
        items.append(f"finishReason={cand.get('finishReason', '?')}")
        if cand.get("finishMessage"):
            items.append(f"finishMessage={str(cand['finishMessage'])[:120]}")
        parts = (cand.get("content") or {}).get("parts") or []
        kinds = sorted({k for part in parts if isinstance(part, dict) for k in part})
        items.append(f"parts={len(parts)}" + (f"[{','.join(kinds)}]" if kinds else ""))
        gm = cand.get("groundingMetadata") or {}
        items.append(f"検索クエリ={len(gm.get('webSearchQueries') or [])}")
    usage = res_json.get("usageMetadata") or {}
    if usage:
        items.append(
            "tokens(入力/出力/思考)="
            f"{usage.get('promptTokenCount', '?')}/{usage.get('candidatesTokenCount', 0)}/{usage.get('thoughtsTokenCount', 0)}"
        )
    if res_json.get("modelVersion"):
        items.append(f"modelVersion={res_json['modelVersion']}")
    return ", ".join(items)


def _normalize_name(name: str) -> str:
    """施設名の照合用キー。全角/半角・空白・大小文字の揺れを吸収する。"""
    return unicodedata.normalize("NFKC", str(name or "")).replace(" ", "").replace("　", "").casefold()


def build_address_backfill_prompt(names: list[str], area: str, theme: str) -> str:
    """住所が空のままの施設について、住所だけを問い合わせるプロンプト"""
    listing = "\n".join(f"- {n}" for n in names)
    return f"""Google検索を使い、次の施設 (「{area}」周辺の「{theme}」) それぞれの所在地を調べてください。

{listing}

【厳守】
- 住所は都道府県から始まる正式表記にすること。
- 検索で確認できなかった施設は address を空文字 "" にすること。推測で住所を書かないこと。
- 入力した施設名を name にそのまま使い、勝手に別施設へ置き換えないこと。
- 出力は ```json ... ``` の中に次の形のJSONのみ。前置き・解説は不要。

{{"results": [{{"name": "施設名", "address": "東京都…", "source_url": ""}}]}}"""


def backfill_addresses(
    spots: list[dict],
    area: str,
    theme: str,
    api_key: str,
    models: tuple = DEFAULT_MODELS,
) -> int:
    """住所が空のスポットについて、追加の1リクエストで住所だけを補完する。

    1回目の一括調査は 1 リクエストで全項目を埋めさせるため、住所が空で返ることが多い
    (実測: 新橋×サウナ 8件中 4件が空)。対象を絞って住所だけを聞き直すと埋まる
    (実測: 空だった 4件のうち 3件を補完)。

    補完できなかったものは空のまま残す。ここで推測住所を入れてはいけない。
    失敗しても例外を投げない (補完は付加価値であって、調査本体の成否ではない)。
    """
    if not ADDRESS_BACKFILL_ENABLED:
        return 0

    targets = [s for s in spots if not (s.get("address") or "").strip() and (s.get("name") or "").strip()]
    if not targets:
        return 0
    targets = targets[:ADDRESS_BACKFILL_MAX]

    prompt = build_address_backfill_prompt([s["name"] for s in targets], area, theme)
    text = ""
    for model in models:
        try:
            text, _sources, _queries = _extract_text_and_sources(call_gemini(model, prompt, api_key))
        except Exception as e:
            print(f"[Address Backfill] {model} で失敗: {type(e).__name__}")
            continue
        if text:
            break
    if not text:
        print("[Address Backfill] 住所の追加取得ができませんでした (空のまま扱います)")
        return 0

    try:
        rows = extract_json_from_text(text).get("results", [])
    except Exception as e:
        print(f"[Address Backfill] 応答を解析できません: {e}")
        return 0

    by_name = {_normalize_name(s["name"]): s for s in targets}
    filled = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        spot = by_name.get(_normalize_name(row.get("name")))
        address = (row.get("address") or "").strip()
        # 既に住所があるものは上書きしない (1回目の結果を後から薄い根拠で置き換えない)
        if not spot or not address or (spot.get("address") or "").strip():
            continue
        spot["address"] = address
        spot["address_source"] = "backfill"
        if row.get("source_url"):
            spot["address_source_url"] = row["source_url"]
        filled += 1

    print(f"[Address Backfill] {len(targets)}件中 {filled}件の住所を補完しました")
    return filled


def _review_key(text: str) -> str:
    """クチコミの重複判定キー。表記の揺れと空白を吸収する。"""
    return unicodedata.normalize("NFKC", str(text or "")).replace(" ", "").replace("　", "").casefold()


def normalize_spot_reviews(spot: dict) -> None:
    """spot["reviews"] を文字列の配列へ揃え、出典を review_sources に並置する。

    レポート側 (report_engine) は reviews の要素を文字列として扱う (safe_nfc に渡す) ため、
    LLM が {"text": ..., "source_url": ...} 形式で返した場合もここで平坦化しておく。
    """
    raw = spot.get("reviews")
    if not isinstance(raw, list):
        spot["reviews"] = []
        spot["review_sources"] = []
        return
    prior_sources = spot.get("review_sources")
    texts: list[str] = []
    sources: list[str] = []
    for i, item in enumerate(raw):
        if isinstance(item, dict):
            body = str(item.get("text") or item.get("review") or "").strip()
            source = str(item.get("source_url") or "").strip()
        else:
            body = str(item or "").strip()
            source = ""
            if isinstance(prior_sources, list) and i < len(prior_sources):
                source = str(prior_sources[i] or "").strip()
        if not body:
            continue
        texts.append(body)
        sources.append(source)
    spot["reviews"] = texts
    spot["review_sources"] = sources


def has_review_source(url) -> bool:
    return isinstance(url, str) and url.strip().lower().startswith(("http://", "https://"))


def drop_unsourced_reviews(spot: dict) -> int:
    """出典 URL の無いクチコミを外し、外した件数を返す。

    実測 (12/9 高田馬場×隠れ家イタリアン): 1 回目の応答の声 25 件中 10 件に出典が無く、
    「〜を承っております」のような店の紹介文が利用者の声として混ざっていた。
    出典を示せない声は実在の裏取りができないため、掲載しない。
    """
    normalize_spot_reviews(spot)
    kept = [(t, u) for t, u in zip(spot["reviews"], spot["review_sources"], strict=True) if has_review_source(u)]
    dropped = len(spot["reviews"]) - len(kept)
    spot["reviews"] = [t for t, _ in kept]
    spot["review_sources"] = [u.strip() for _, u in kept]
    return dropped


def merge_reviews(spot: dict, incoming) -> int:
    """出典付きのクチコミを既存へ追記する。既存は消さず、重複と出典無しは採らない。"""
    if not isinstance(incoming, list):
        return 0
    normalize_spot_reviews(spot)
    texts = spot["reviews"]
    sources = spot["review_sources"]
    seen = {_review_key(t) for t in texts}
    added = 0
    for item in incoming:
        if len(texts) >= REVIEWS_TARGET:
            break
        # 出典を言えないクチコミは採らない (実在の裏取りができないため)
        if not isinstance(item, dict):
            continue
        body = str(item.get("text") or "").strip()
        source = str(item.get("source_url") or "").strip()
        if not body or not source.startswith("http"):
            continue
        key = _review_key(body)
        if key in seen:
            continue
        seen.add(key)
        texts.append(body)
        sources.append(source)
        added += 1
    return added


def build_review_backfill_prompt(names: list[str], area: str, theme: str, target: int) -> str:
    """クチコミが足りない施設について、クチコミだけを問い合わせるプロンプト"""
    listing = "\n".join(f"- {n}" for n in names)
    return f"""Google検索を使い、次の施設 (「{area}」周辺の「{theme}」) それぞれの利用者のクチコミを調べてください。

{listing}

【厳守】
- 検索結果に実際に存在した利用者の声の要約のみを入れること。
  実在のクチコミが見つからない場合は reviews を空配列 [] にすること。創作は禁止。
- 1施設あたり最大{target}件。1件は60〜120字程度の要約にすること。
- text ごとに、その声を確認できたページの URL を source_url に必ず入れること。
  URL を示せない声は挙げないこと。
- 施設の運営者自身による紹介文や広告文 (「〜を承っております」など) は利用者の声ではないので入れないこと。
- official_url には、その施設自身が運営する公式サイト (店舗ページ) の URL を入れること。
  口コミサイト・予約サイト・地図・SNS・ブログは公式サイトではないので入れない。
  検索で確認できなければ空文字 "" にすること。推測で URL を書かないこと。
- 入力した施設名を name にそのまま使い、勝手に別施設へ置き換えないこと。
- 出力は ```json ... ``` の中に次の形のJSONのみ。前置き・解説は不要。

{{"results": [{{"name": "施設名", "official_url": "", "reviews": [{{"text": "クチコミの要約", "source_url": "https://…"}}]}}]}}"""


def _ask_reviews(batch: list[dict], area: str, theme: str, api_key: str, models: tuple) -> list:
    """1 バッチ分の施設についてクチコミを問い合わせ、results 配列を返す。失敗時は []。"""
    prompt = build_review_backfill_prompt([s["name"] for s in batch], area, theme, REVIEWS_TARGET)
    for model in models:
        try:
            text, _sources, _queries = _extract_text_and_sources(call_gemini(model, prompt, api_key))
        except Exception as e:
            print(f"[Review Backfill] {model} で失敗: {type(e).__name__}")
            continue
        if not text:
            continue
        try:
            rows = extract_json_from_text(text).get("results", [])
        except Exception as e:
            print(f"[Review Backfill] 応答を解析できません: {e}")
            continue
        return rows if isinstance(rows, list) else []
    print(f"[Review Backfill] {len(batch)}件分のクチコミを取得できませんでした (既存のまま扱います)")
    return []


def backfill_reviews(
    spots: list[dict],
    area: str,
    theme: str,
    api_key: str,
    models: tuple = DEFAULT_MODELS,
) -> int:
    """クチコミが目標件数に届かないスポットについて、少数ずつの追加リクエストで補完する。

    1回目の一括調査でクチコミまで求めると maxOutputTokens で JSON が途切れ、
    切り詰め修復でスポットごと落ちる。そのため住所と同じく対象を絞って聞き直す。
    失敗しても例外を投げない (補完は付加価値であって、調査本体の成否ではない)。
    """
    if not REVIEW_BACKFILL_ENABLED:
        return 0

    for s in spots:
        normalize_spot_reviews(s)

    targets = [s for s in spots if (s.get("name") or "").strip() and len(s["reviews"]) < REVIEWS_TARGET]
    if not targets:
        return 0
    targets = targets[:REVIEW_BACKFILL_MAX]

    batches = [targets[i:i + REVIEW_BACKFILL_BATCH] for i in range(0, len(targets), REVIEW_BACKFILL_BATCH)]
    workers = min(REVIEW_BACKFILL_WORKERS, len(batches))
    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            answers = list(pool.map(lambda b: _ask_reviews(b, area, theme, api_key, models), batches))
    else:
        answers = [_ask_reviews(b, area, theme, api_key, models) for b in batches]

    added = 0
    filled_spots = 0
    for batch, rows in zip(batches, answers, strict=True):
        by_name = {_normalize_name(s["name"]): s for s in batch}
        for row in rows:
            if not isinstance(row, dict):
                continue
            spot = by_name.get(_normalize_name(row.get("name")))
            if not spot:
                continue
            got = merge_reviews(spot, row.get("reviews"))
            official = str(row.get("official_url") or "").strip()
            # 公式サイトが分からなかった施設だけ、候補として控える (ページを開いて確かめてから使う)
            if official.startswith(("http://", "https://")) and not (spot.get("url") or "").strip():
                spot.setdefault("_official_url_candidate", official)
            added += got
            if got:
                filled_spots += 1

    print(f"[Review Backfill] {len(targets)}件中 {filled_spots}件にクチコミを合計 {added}件追加しました")
    return added


# 公式サイトではないサイト (口コミ・予約・地図・SNS・ブログ・まとめ)。施設名が載っていても公式とは扱わない
_NOT_OFFICIAL_HOSTS = (
    "sauna-ikitai.com", "saunatime.jp", "tabelog.com", "hotpepper.jp", "jalan.net", "rakuten.co.jp",
    "ikyu.com", "retty.me", "gnavi.co.jp", "tripadvisor.", "asoview.com", "onsen.nifty.com", "jorudan.co.jp",
    "google.", "goo.gl", "yahoo.", "bing.com", "instagram.com", "facebook.com", "twitter.com", "x.com",
    "tiktok.com", "youtube.com", "line.me", "note.com", "ameblo.jp", "hatenablog.", "livedoor.", "fc2.com",
    "wikipedia.org", "navitime.", "mapion.", "ekiten.jp", "booking.com", "expedia.", "agoda.",
)


def is_official_site_candidate(url: str) -> bool:
    """口コミサイト・予約サイト・SNS などではない、公式サイトになり得る URL か"""
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    if not host:
        return False
    return not any(host == h or host.endswith("." + h) or (h.endswith(".") and h in host) for h in _NOT_OFFICIAL_HOSTS)


def verify_official_urls(spots: list[dict]) -> int:
    """口コミの追加取得で得た公式サイトの候補を開き、施設名が載っていれば url に採る。採った件数を返す。

    公式サイトの URL は写真の取得元にもなる (実測: 吉祥寺×サウナ 5 施設中 4 施設で URL が空で、
    写真が 0 枚だった)。Gemini が書いた URL なので、ページを開いて施設名を確かめてから使う。
    """
    targets = [s for s in spots if s.get("_official_url_candidate") and not (s.get("url") or "").strip()]
    for s in spots:
        if s not in targets:
            s.pop("_official_url_candidate", None)
    if not targets or not REVIEW_SOURCE_CHECK_ENABLED:
        for s in targets:
            s.pop("_official_url_candidate", None)
        return 0

    def _check(spot: dict) -> str:
        url = spot.pop("_official_url_candidate")
        if url.startswith(GROUNDING_REDIRECT_PREFIX):
            url = resolve_grounding_redirect(url)
            if url.startswith(GROUNDING_REDIRECT_PREFIX):
                return ""
        if is_search_result_url(url) or not is_official_site_candidate(url) or not is_public_http_url(url):
            return ""
        ok, why = judge_review_source(spot.get("name", ""), _fetch_source_page(url))
        return url if ok and why == "施設名を確認" else ""

    with ThreadPoolExecutor(max_workers=min(SOURCE_CHECK_WORKERS, len(targets))) as pool:
        found = list(pool.map(_check, targets))
    adopted = 0
    for spot, url in zip(targets, found, strict=True):
        if url:
            spot["url"] = url
            spot["url_source"] = "backfill"
            adopted += 1
    print(f"[Official URL] 公式サイトの候補 {len(targets)}件を開き、施設名を確かめた {adopted}件を採りました")
    return adopted


def _area_tokens(area: str) -> list[str]:
    """エリア指定から住所照合に使う語を作る (「新橋駅」「新橋エリア」→「新橋」)"""
    base = (area or "").strip()
    tokens = {base}
    for suffix in ("駅周辺", "駅前", "駅", "エリア", "周辺", "近辺"):
        if base.endswith(suffix) and len(base) > len(suffix):
            tokens.add(base[: -len(suffix)])
    return [t for t in tokens if t]


def _nearest(cands: list[tuple[float, float]], ref: tuple[float, float]) -> tuple[tuple[float, float] | None, float]:
    """候補のうち基準に最も近いものと、その距離"""
    best, best_d = None, float("inf")
    for c in cands:
        d = haversine_km(ref, c)
        if d < best_d:
            best, best_d = c, d
    return best, best_d


def verify_area_match(
    spots: list[dict],
    area: str,
    radius_km: float = AREA_MATCH_RADIUS_KM,
) -> tuple[list[dict], list[dict]]:
    """指定エリアに実際に所在するスポットだけを残す。

    基準座標の求め方に注意: 「新橋」のような地名だけを国土地理院へ渡すと、全国の
    同名地点の先頭 (実測では宮城県) が返るため基準に使えない。そこで
    「住所にエリア名を含むスポット」を先に確定させ、その位置を基準座標とする。

    もう一つの落とし穴: 都道府県の無い住所 (「新橋2-15-5」) も全国の同名地点が返り、
    先頭は宮城県石巻市だった。これを 4 件の重心に混ぜると基準が約 84 km ずれ、
    本当に新橋にある施設が「別エリア」として落ち、地図も東京〜宮城に広がった。
    そのため住所ごとに候補をすべて取り、「多くの住所の候補が集まる地点」を基準にし、
    各住所は基準に最も近い候補を採る。基準から離れた候補しか無い住所は位置を使わない。

    判定は 3 通り:
      - address にエリア名を含む            -> 一致 (method="address")
      - 基準から radius_km 以内             -> 一致 (method="proximity")
      - 基準から radius_km より遠い          -> 除外 (別エリアと確認できた)
    住所が無い / 解決できない場合は「確認できない」として残し、フラグで示す。
    基準座標を 1 件も確定できない場合は、除外の根拠が無いため誰も落とさない。
    """
    tokens = _area_tokens(area)
    anchors: list[tuple[dict, list[tuple[float, float]]]] = []

    # 第1段: 住所にエリア名を含むものを基準の候補にする
    for s in spots:
        addr = (s.get("address") or "").strip()
        if addr and any(t in addr for t in tokens):
            s["area_match"] = "address"
            cands = geocode_candidates(addr)
            if cands:
                anchors.append((s, cands))

    # 最も多くの住所の候補が radius_km 以内に集まる地点を探す (同数なら検索結果の上位を優先)
    seed: tuple[float, float] | None = None
    seed_score = 0
    for _, cands in anchors:
        for c in cands:
            score = sum(1 for _, other in anchors if _nearest(other, c)[1] <= radius_km)
            if score > seed_score:
                seed, seed_score = c, score

    points: list[tuple[float, float]] = []
    if seed is not None:
        for s, cands in anchors:
            coord, distance = _nearest(cands, seed)
            if distance <= radius_km:
                s["lat"], s["lon"] = coord
                points.append(coord)
            else:
                # 住所にエリア名はあるが、同名の別の土地しか見つからない。残すが地図には載せない
                s["position_unconfirmed"] = True
                print(f"[Area Filter] 位置を確定できない住所 (同名の別地点のみ): {s.get('name', '?')} ({s.get('address', '')[:24]})")

    if not points:
        # 基準が作れない = 遠い近いを判断する根拠が無い。憶測で落とさない。
        for s in spots:
            s.setdefault("area_match", "unverified")
        print(f"[Area Filter] 「{area}」の基準座標を確定できないため、エリア判定は行いません")
        return spots, []

    ref = (
        sum(c[0] for c in points) / len(points),
        sum(c[1] for c in points) / len(points),
    )

    kept: list[dict] = []
    dropped: list[dict] = []
    for s in spots:
        if s.get("area_match") == "address":
            kept.append(s)
            continue

        addr = (s.get("address") or "").strip()
        coord, distance = _nearest(geocode_candidates(addr) if addr else [], ref)
        if not coord:
            s["area_match"] = "unverified"
            kept.append(s)
            continue

        s["distance_km"] = round(distance, 2)
        if distance <= radius_km:
            s["lat"], s["lon"] = coord
            s["area_match"] = "proximity"
            kept.append(s)
        else:
            s["area_match"] = "outside"
            dropped.append(s)
            print(f"[Area Filter] 別エリアのため除外: {s.get('name', '?')} ({distance:.1f}km, {addr[:24]})")

    return kept, dropped


def filter_by_genre(spots: list[dict], theme: str) -> list[dict]:
    """要求ジャンルと明確に矛盾するスポットを除外する"""
    user_genre = classify_genre(theme)
    if user_genre == "その他":
        return spots
    kept = []
    for s in spots:
        spot_genre = classify_genre(f"{s.get('name', '')} {s.get('category', '')}")
        if spot_genre in (user_genre, "その他"):
            kept.append(s)
        else:
            print(f"[Genre Filter] 異ジャンル排除: '{s.get('name', '?')}' (検出={spot_genre}, 要求={user_genre})")
    return kept


def safe_spot_slug(raw, fallback: str) -> str:
    """LLM が返した id をファイル名に使えるスラグへ正規化する。

    id は LLM 応答そのもの (= untrusted) なので、そのままパスへ連結すると
    出力ディレクトリの外にファイルを書けてしまう。
    """
    slug = re.sub(r"[^A-Za-z0-9_-]", "", str(raw or ""))[:40]
    return slug or fallback


def _photo_pages(spot: dict) -> list[tuple[str, str]]:
    """写真を探しに行くページ: 公式サイト、次に口コミの出典ページ (出典確認を通ったもの)"""
    pages: list[tuple[str, str]] = []
    official = (spot.get("url") or "").strip()
    if official:
        pages.append((official, "official"))
    for src in spot.get("review_sources") or []:
        if has_review_source(src) and not is_search_result_url(src) and all(src != u for u, _ in pages):
            pages.append((src, "review_source"))
    return pages[:PHOTO_PAGE_LIMIT]


def _photo_candidates(spot: dict):
    """(画像URL, 掲載ページURL, 由来) を優先順に返す。ページは必要になった分だけ開く。

    口コミの出典ページは、出典確認で開いたときに読んだ代表画像を使い、開き直さない。
    """
    llm = [u for u in (spot.get("photo_urls") or []) if isinstance(u, str) and u.startswith("http")]
    for url in llm:
        yield url, "", "llm"
    if len(llm) >= PHOTOS_PER_SPOT:
        # 調査応答が十分な数の画像URLを返したときは、外部ページを開かない
        return
    cached = spot.get("_source_images") if isinstance(spot.get("_source_images"), dict) else {}
    for page, origin in _photo_pages(spot):
        if origin == "review_source" and page in cached:
            found = [u for u in cached[page] if is_photo_like_url(u)]
        else:
            found = page_image_urls(page, inline=(origin == "official"))
        for url in found:
            if origin == "review_source" and _GENERIC_OG_RE.search(urllib.parse.urlparse(url).path):
                continue
            yield url, page, origin


def _photos_for_spot(spot: dict, slug: str, output_dir: Path) -> list[dict]:
    """1 スポット分の写真を取得する (並列実行される。spot は読むだけで書き換えない)

    写真ごとに、画像そのものの URL と、それが載っていたページの URL を残す。
    口コミの出典ページの画像は別の施設のものが混ざり得るので、画面で掲載ページを
    開いて確かめられるようにするため。
    """
    photos: list[dict] = []
    tried: set[str] = set()
    digests: set[str] = set()
    for url, page, origin in _photo_candidates(spot):
        if len(photos) >= PHOTOS_PER_SPOT or len(tried) >= PHOTO_TRY_LIMIT:
            break
        if url in tried:
            continue
        tried.add(url)
        target = output_dir / f"{slug}_photo_{len(photos) + 1}.jpg"
        if not download_and_crop_image(url, target):
            continue
        digest = sha256(target.read_bytes()).hexdigest()
        if digest in digests:
            # 同じ画像の別サイズ (large / medium など) は 1 枚として数える
            target.unlink(missing_ok=True)
            continue
        digests.add(digest)
        host = urllib.parse.urlparse(page or url).netloc
        photos.append(
            {
                "path": str(target),
                "caption": f"{spot.get('name', '')}（出典: {host}）",
                "source_url": url,
                "page_url": page,
                "photo_source": origin,
            }
        )
    return photos


def attach_photos(data: dict, output_dir: Path) -> int:
    """調査結果が示した実在画像URLのみを取得して添付する。取得できなければ写真なし。"""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    spots = [s for s in data.get("spots", []) if isinstance(s, dict)]

    # 保存名はスポットごとに必ず別にする。LLM が同じ id を 2 件に付けると、
    # 並列取得で同じファイルへ同時に書き込んで写真が入れ違うため。
    slugs: list[str] = []
    for i, s in enumerate(spots):
        slug = safe_spot_slug(s.get("id"), f"spot_{i + 1}")
        if slug in slugs:
            slug = f"spot_{i + 1}_{len(slugs)}"
        slugs.append(slug)

    if not spots:
        return 0
    with ThreadPoolExecutor(max_workers=max(1, min(PHOTO_WORKERS, len(spots)))) as pool:
        results = list(pool.map(lambda pair: _photos_for_spot(pair[0], pair[1], output_dir), zip(spots, slugs, strict=True)))

    attached = 0
    for s, photos in zip(spots, results, strict=True):
        if photos:
            s["photos"] = photos
            attached += len(photos)
    return attached


def _notify(progress, stage: str, detail: str = "") -> None:
    """進捗の通知。表示のための付加機能なので、通知側の失敗で調査を止めない。"""
    if progress is None:
        return
    try:
        progress(stage, detail)
    except Exception as e:
        print(f"[Warning] 進捗通知に失敗: {type(e).__name__}")


def run_autonomous_research(
    area: str,
    theme: str,
    count: int = 10,
    output_dir: Path = None,
    api_key: str = None,
    models: tuple = DEFAULT_MODELS,
    progress=None,
) -> dict:
    """
    Gemini + Google Search でエリア×テーマの Top N を調査する。
    成立しなかった場合は ResearchUnavailable を送出する (架空データは返さない)。

    progress(stage, detail) を渡すと、いまどの段階かを呼び出し元へ知らせる
    (stage: search / address / area / reviews / photos)。
    """
    key = api_key or os.environ.get("GEMINI_API_KEY", "")
    if not key.strip():
        raise ResearchUnavailable(
            "GEMINI_API_KEY が設定されていないため調査を実行できません",
            ["GEMINI_API_KEY 未設定"],
        )

    prompt = build_prompt(area, theme, count)
    print(f"[Research Engine] 調査開始: {area} × {theme} (Top {count})")

    reasons: list[str] = []
    # 応答は「テキストがある」だけでは使えない。JSON として読めて spots が入っている
    # ところまでを 1 モデル分の成否とし、駄目なら次のモデルへ落とす。
    # 修正前はパースをループの外で 1 回だけ行っていたため、散文が返った 1 回で
    # 候補モデルを 2 つ残したまま 502 になっていた (実測 9/20 18:14 阿佐ヶ谷)。
    parsed: tuple[dict, list, list] | None = None
    # 検索が走らなかった応答は捨てずに退避し、全モデルが未グラウンディングだった時だけ使う
    ungrounded: tuple[dict, list, list] | None = None

    # 不良応答は間欠的 (同じ条件の再実行では正常な JSON が返った) なので、パースに
    # 失敗したモデルと空の応答を返したモデルは 1 巡したあとに 1 度だけ再試行する。無料枠を食い潰さないよう
    # 再試行は全体で PARSE_RETRY_BUDGET 回まで。
    queue = list(models)
    retry_budget = PARSE_RETRY_BUDGET
    retried: set[str] = set()

    while queue:
        model = queue.pop(0)
        _notify(progress, "search", model)
        try:
            res_json = call_gemini(model, prompt, key)
        except urllib.error.HTTPError as he:
            body = he.read().decode("utf-8", errors="ignore")[:200]
            reasons.append(f"{model}: HTTP {he.code} {body}")
            print(f"[Warning] Gemini APIエラー ({model}): {he.code} {body}")
            continue
        except Exception as e:
            reasons.append(f"{model}: {type(e).__name__}: {e}")
            print(f"[Warning] Gemini 通信エラー ({model}): {e}")
            continue

        cand_text, cand_sources, cand_queries = _extract_text_and_sources(res_json)
        if not cand_text:
            # 実測 (12/11 プレビュー): flash-lite が 2 秒で空の応答を返し、理由がどこにも残らなかった
            detail = describe_empty_response(res_json)
            reasons.append(f"{model}: 応答テキストが空 ({detail})")
            print(f"[Warning] モデル '{model}' の応答テキストが空です ({detail})")
            # 実測 (12/11): finishReason=STOP のまま本文の部品が 0 個。同じ日の別の回では
            # 同じモデルが検索付きで正常に答えており、間欠的な不調とみて 1 度だけ再試行する
            if retry_budget > 0 and model not in retried:
                retried.add(model)
                retry_budget -= 1
                queue.append(model)
                print(f"[Research Engine] '{model}' は空の応答だったため後で再試行します")
            continue

        try:
            cand_data = extract_json_from_text(cand_text)
        except Exception as parse_err:
            finish = (res_json.get("candidates") or [{}])[0].get("finishReason", "?")
            reasons.append(f"{model}: JSONパース失敗: {parse_err} (finishReason={finish})")
            print(
                f"[Warning] モデル '{model}' の応答を JSON として読めません "
                f"(finishReason={finish}, {len(cand_text)}文字): {parse_err}"
            )
            if retry_budget > 0 and model not in retried:
                retried.add(model)
                retry_budget -= 1
                queue.append(model)
                print(f"[Research Engine] '{model}' は間欠的な不良応答の可能性があるため後で再試行します")
            continue

        if not isinstance(cand_data, dict) or not isinstance(cand_data.get("spots"), list):
            shape = type(cand_data).__name__ if not isinstance(cand_data, dict) else "spots 欠落"
            reasons.append(f"{model}: 調査結果にスポット一覧が含まれていない ({shape})")
            print(f"[Warning] モデル '{model}' の応答にスポット一覧がありません ({shape})")
            continue

        if not cand_queries:
            # 実測 (9/20 五反田): 検索クエリ 0件 = Google 検索を使わずに生成した応答。
            # 裏取りが無いので、他のモデルで検索付きの応答が取れないか先に試す。
            reasons.append(f"{model}: 検索が実行されていない (webSearchQueries 0件)")
            print(f"[Warning] モデル '{model}' は検索を使わずに応答しました。次のモデルを試します")
            if ungrounded is None:
                ungrounded = (cand_data, cand_sources, cand_queries)
            continue

        parsed = (cand_data, cand_sources, cand_queries)
        print(f"[Research Engine] モデル '{model}' で応答取得 (検索クエリ {len(cand_queries)}件 / 出典 {len(cand_sources)}件)")
        break

    grounded = parsed is not None
    if not grounded and ungrounded is not None:
        parsed = ungrounded
        print("[Warning] どのモデルも検索を使えませんでした。裏取り無しの応答を使いますが、クチコミは掲載しません")

    if parsed is None:
        raise ResearchUnavailable("Gemini から調査結果を取得できませんでした", reasons)

    data, sources, queries = parsed
    spots = data["spots"]

    by_genre = filter_by_genre([s for s in spots if isinstance(s, dict)], theme)
    # エリア判定より前に住所を補完する。住所が無いとエリアの確認も地図掲載もできないため。
    if ADDRESS_BACKFILL_ENABLED and any(not (s.get("address") or "").strip() for s in by_genre):
        _notify(progress, "address", "住所が空だった施設の所在地を確認しています")
    backfilled = backfill_addresses(by_genre, area, theme, key, models)
    _notify(progress, "area", f"候補 {len(by_genre)} 件の所在地を照合しています")
    in_area, out_of_area = verify_area_match(by_genre, area)
    data["spots"] = in_area[:count]
    if not data["spots"]:
        raise ResearchUnavailable(
            f"「{area} × {theme}」に該当するスポットを確認できませんでした",
            reasons
            + [
                f"取得 {len(spots)}件 → ジャンル一致 {len(by_genre)}件 → エリア一致 0件",
                *[f"別エリア: {s.get('name', '?')} ({s.get('distance_km')}km)" for s in out_of_area[:3]],
            ],
        )

    # クチコミの形を揃えてから確定させる (LLM は文字列と {text, source_url} の両方を返しうる)
    for s in data["spots"]:
        normalize_spot_reviews(s)

    unsourced_dropped = 0
    sources_resolved = 0
    sources_rejected = 0
    official_added = 0
    if grounded:
        unsourced_dropped = sum(drop_unsourced_reviews(s) for s in data["spots"])
        if unsourced_dropped:
            print(f"[Research Engine] 出典の無いクチコミ {unsourced_dropped}件を掲載対象から外しました")
        _notify(progress, "reviews", f"{len(data['spots'])} 件の利用者の声を出典つきで集めています")
        reviews_added = backfill_reviews(data["spots"], area, theme, key, models)
        sources_resolved = resolve_source_urls(data["spots"], sources)
        official_added = verify_official_urls(data["spots"])
        if REVIEW_SOURCE_CHECK_ENABLED and any(s.get("reviews") for s in data["spots"]):
            _notify(progress, "reviews", "口コミの出典ページを開いて、施設のページか確かめています")
        sources_rejected = verify_review_sources(data["spots"])
    else:
        # 検索が走っていない応答の「利用者の声」は実在の裏取りが無い。載せない。
        dropped = sum(len(s["reviews"]) for s in data["spots"])
        for s in data["spots"]:
            s["reviews"] = []
            s["review_sources"] = []
        reviews_added = 0
        print(f"[Research Engine] 未グラウンディングのためクチコミ {dropped}件を掲載対象から外しました")

    meta = data.setdefault("meta", {})
    meta.setdefault("area", area)
    meta.setdefault("theme", theme)
    meta.setdefault("scouted_at", datetime.now().strftime("%Y-%m-%d"))
    meta["sources"] = sources
    meta["search_queries"] = queries
    meta["requested_count"] = count
    meta["returned_count"] = len(data["spots"])
    meta["area_match_radius_km"] = AREA_MATCH_RADIUS_KM
    meta["address_backfilled_count"] = sum(1 for s in data["spots"] if s.get("address_source") == "backfill")
    meta["address_backfill_attempted"] = backfilled
    meta["grounding_status"] = "grounded" if grounded else "ungrounded"
    meta["reviews_backfilled_count"] = reviews_added
    meta["reviews_unsourced_dropped"] = unsourced_dropped
    meta["source_redirects_resolved"] = sources_resolved
    meta["reviews_source_rejected"] = sources_rejected
    meta["official_urls_backfilled"] = official_added
    meta["reviews_total"] = sum(len(s.get("reviews") or []) for s in data["spots"])
    meta["area_verified_count"] = sum(1 for s in data["spots"] if s.get("area_match") in ("address", "proximity"))
    meta["area_unverified_count"] = sum(1 for s in data["spots"] if s.get("area_match") == "unverified")
    meta["area_excluded"] = [
        {"name": s.get("name", ""), "address": s.get("address", ""), "distance_km": s.get("distance_km")}
        for s in out_of_area
    ]

    if output_dir:
        _notify(progress, "photos", "公式サイトなどの写真を取得しています")
        attached = attach_photos(data, Path(output_dir))
        print(f"[Research Engine] 実在画像の取得: {attached}枚")
    for s in data["spots"]:
        s.pop("_source_images", None)
        s.pop("_official_url_candidate", None)

    print(
        f"[Research Engine] 調査完了: {len(data['spots'])} 件 (要求 {count} 件 / "
        f"エリア確認済 {meta['area_verified_count']} 件 / 別エリア除外 {len(out_of_area)} 件)"
    )
    return data
