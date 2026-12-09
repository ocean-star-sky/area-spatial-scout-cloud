#!/usr/bin/env python3
"""
exports.py
調査結果を「他のアプリへ持ち出せる形」に書き出す。

  - GeoJSON   ... 地理院地図・QGIS・geojson.io などへそのまま読み込める
  - KML       ... Google マイマップ / Google Earth に取り込める
  - Markdown  ... Obsidian 等のノートに貼れる (フロントマター付き)
  - HTML      ... 1 ファイルで開ける対話地図つきレポート (Leaflet を同梱)
  - 経路 URL  ... Google マップの複数地点ルート

どの形式も、座標は「住所を実際にジオコーディングできたスポット」だけに付ける。
座標を確認できなかったスポットを地図系の出力に載せることはしない (一覧には残す)。
"""

import base64
import io
import json
import urllib.parse
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

from PIL import Image

from geocoding import haversine_km

BASE_DIR = Path(__file__).resolve().parent
LEAFLET_DIR = BASE_DIR / "static" / "vendor" / "leaflet"

GSI_TILE_URL = "https://cyberjapandata.gsi.go.jp/xyz/pale/{z}/{x}/{y}.png"
GSI_ATTRIBUTION_URL = "https://maps.gsi.go.jp/development/ichiran.html"

# Google マップの経路 URL は経由地が多いと開けない (モバイルブラウザは 3 件まで)。
# 出発 + 経由 3 + 到着 = 5 地点ごとに分割する。
ROUTE_STOPS_PER_LEG = 5

AREA_MATCH_LABELS = {
    "address": "住所がエリアに一致",
    "proximity": "エリア近接を確認",
    "unverified": "エリア未確認",
}


def _text(val) -> str:
    return str(val).strip() if val is not None else ""


def _is_http_url(url) -> bool:
    return isinstance(url, str) and url.startswith(("http://", "https://"))


def has_coords(spot: dict) -> bool:
    return bool(spot.get("geocoded")) and spot.get("lat") is not None and spot.get("lon") is not None


def google_maps_url(spot: dict) -> str:
    query = f"{_text(spot.get('name'))} {_text(spot.get('address'))}".strip()
    return f"https://www.google.com/maps/search/?api=1&query={urllib.parse.quote(query)}"


def apple_maps_url(spot: dict) -> str:
    """Apple マップで開く URL。座標があれば位置を指定し、無ければ名称と住所で検索する。"""
    name = _text(spot.get("name"))
    if has_coords(spot):
        return f"https://maps.apple.com/?ll={spot['lat']:.6f},{spot['lon']:.6f}&q={urllib.parse.quote(name)}"
    query = f"{name} {_text(spot.get('address'))}".strip()
    return f"https://maps.apple.com/?q={urllib.parse.quote(query)}"


def _spot_properties(rank: int, spot: dict) -> dict:
    topics = spot.get("key_topics")
    return {
        "rank": rank,
        "name": _text(spot.get("name")),
        "category": _text(spot.get("category")),
        "rating": _text(spot.get("rating")),
        "address": _text(spot.get("address")),
        "nearest_station": _text(spot.get("nearest_station")),
        "hours": _text(spot.get("hours")),
        "pricing": _text(spot.get("pricing")),
        "key_topics": [_text(t) for t in topics if t] if isinstance(topics, list) else [],
        "url": _text(spot.get("url")) if _is_http_url(spot.get("url")) else "",
        "google_maps_url": google_maps_url(spot),
        "area_match": _text(spot.get("area_match")),
    }


# --------------------------------------------------------------------------
# GeoJSON
# --------------------------------------------------------------------------
def build_geojson(data: dict) -> dict:
    meta = data.get("meta") or {}
    features = []
    for rank, spot in enumerate(data.get("spots") or [], start=1):
        if not has_coords(spot):
            continue
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [float(spot["lon"]), float(spot["lat"])]},
                "properties": _spot_properties(rank, spot),
            }
        )
    return {
        "type": "FeatureCollection",
        "name": f"{_text(meta.get('area'))} × {_text(meta.get('theme'))}",
        "features": features,
    }


def write_geojson(data: dict, output_path: Path) -> Path:
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(build_geojson(data), f, ensure_ascii=False, indent=2)
    return output_path


# --------------------------------------------------------------------------
# KML (Google マイマップ / Google Earth)
# --------------------------------------------------------------------------
def build_kml(data: dict) -> str:
    meta = data.get("meta") or {}
    title = f"{_text(meta.get('area'))} × {_text(meta.get('theme'))}"
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<kml xmlns="http://www.opengis.net/kml/2.2">',
        "<Document>",
        f"<name>{xml_escape(title)}</name>",
        f"<description>{xml_escape('Area Spatial Scout / 調査日 ' + _text(meta.get('scouted_at')))}</description>",
    ]
    for rank, spot in enumerate(data.get("spots") or [], start=1):
        if not has_coords(spot):
            continue
        props = _spot_properties(rank, spot)
        detail = [
            ("カテゴリー", props["category"]),
            ("評価", props["rating"]),
            ("住所", props["address"]),
            ("最寄駅", props["nearest_station"]),
            ("営業時間", props["hours"]),
            ("料金", props["pricing"]),
            ("特徴", " / ".join(props["key_topics"])),
            ("公式サイト", props["url"]),
        ]
        description = "\n".join(f"{label}: {value}" for label, value in detail if value)
        lines += [
            "<Placemark>",
            f"<name>{xml_escape(str(rank) + '. ' + props['name'])}</name>",
            f"<description>{xml_escape(description)}</description>",
            f"<Point><coordinates>{float(spot['lon']):.6f},{float(spot['lat']):.6f},0</coordinates></Point>",
            "</Placemark>",
        ]
    lines += ["</Document>", "</kml>"]
    return "\n".join(lines) + "\n"


def write_kml(data: dict, output_path: Path) -> Path:
    output_path.write_text(build_kml(data), encoding="utf-8")
    return output_path


# --------------------------------------------------------------------------
# 経路 URL
# --------------------------------------------------------------------------
def order_for_walking(spots: list[dict]) -> list[dict]:
    """座標のあるスポットを、先頭 (最上位) から近い順につないで並べる。

    掲載順のまま結ぶと行ったり来たりになるため、最近傍で順路を作る。
    厳密な最短経路ではないが、10 件前後の徒歩ルートには十分。
    """
    remaining = [s for s in spots if has_coords(s)]
    if not remaining:
        return []
    route = [remaining.pop(0)]
    while remaining:
        here = (float(route[-1]["lat"]), float(route[-1]["lon"]))
        nearest = min(remaining, key=lambda s: haversine_km(here, (float(s["lat"]), float(s["lon"]))))
        remaining.remove(nearest)
        route.append(nearest)
    return route


def _route_stop(spot: dict) -> str:
    # 座標はピンの重なり回避で数十 m ずらしてあるため、経路の地点指定には名称と住所を使う
    return f"{_text(spot.get('name'))} {_text(spot.get('address'))}".strip()


def build_route_urls(spots: list[dict]) -> list[dict]:
    """Google マップの徒歩ルート URL を、開ける地点数ごとに分割して返す。"""
    ordered = order_for_walking(spots)
    if len(ordered) < 2:
        return []
    rank_of = {id(s): i for i, s in enumerate(spots, start=1)}
    legs = []
    start = 0
    while start < len(ordered) - 1:
        chunk = ordered[start : start + ROUTE_STOPS_PER_LEG]
        params = {
            "api": "1",
            "origin": _route_stop(chunk[0]),
            "destination": _route_stop(chunk[-1]),
            "travelmode": "walking",
        }
        if len(chunk) > 2:
            params["waypoints"] = "|".join(_route_stop(s) for s in chunk[1:-1])
        legs.append(
            {
                "url": "https://www.google.com/maps/dir/?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote),
                "ranks": [rank_of[id(s)] for s in chunk],
                "names": [_text(s.get("name")) for s in chunk],
            }
        )
        start += ROUTE_STOPS_PER_LEG - 1  # 前の到着地を次の出発地にする
    return legs


# --------------------------------------------------------------------------
# Markdown
# --------------------------------------------------------------------------
def _md_cell(val) -> str:
    return _text(val).replace("|", "｜").replace("\n", " ") or "—"


def _yaml_str(val) -> str:
    return json.dumps(_text(val), ensure_ascii=False)


def build_markdown(data: dict) -> str:
    meta = data.get("meta") or {}
    spots = data.get("spots") or []
    area, theme = _text(meta.get("area")), _text(meta.get("theme"))
    out = [
        "---",
        f"title: {_yaml_str(f'{area} × {theme} 調査レポート')}",
        f"area: {_yaml_str(area)}",
        f"theme: {_yaml_str(theme)}",
        f"scouted_at: {_yaml_str(meta.get('scouted_at'))}",
        f"spots: {len(spots)}",
        "tags: [area-spatial-scout]",
        "---",
        "",
        f"# {area} × {theme}（{len(spots)}件）",
        "",
    ]
    if meta.get("grounding_status") == "ungrounded":
        out += ["> ⚠️ この調査は Google 検索による裏取りができていません。内容は必ず確認してください。", ""]
    if _text(meta.get("summary_text")):
        out += ["## 概要", "", _text(meta.get("summary_text")), ""]
    findings = [f for f in meta.get("findings") or [] if _text(f)]
    if findings:
        out += ["## 所見", ""] + [f"- {_text(f)}" for f in findings] + [""]
    if _text(meta.get("strategic_advice")):
        out += ["## 提言", "", _text(meta.get("strategic_advice")), ""]

    out += ["## 一覧", "", "| No | 名称 | カテゴリー | 評価 | 最寄駅 | 料金 |", "|---|---|---|---|---|---|"]
    for rank, s in enumerate(spots, start=1):
        out.append(
            f"| {rank} | {_md_cell(s.get('name'))} | {_md_cell(s.get('category'))} | {_md_cell(s.get('rating'))} "
            f"| {_md_cell(s.get('nearest_station'))} | {_md_cell(s.get('pricing'))} |"
        )
    out.append("")

    for rank, s in enumerate(spots, start=1):
        out += [f"## {rank}. {_text(s.get('name'))}", ""]
        rows = [
            ("カテゴリー", s.get("category")),
            ("評価", s.get("rating")),
            ("住所", s.get("address")),
            ("最寄駅", s.get("nearest_station")),
            ("営業時間", s.get("hours")),
            ("料金", s.get("pricing")),
        ]
        out += [f"- **{label}**: {_text(value)}" for label, value in rows if _text(value)]
        topics = [_text(t) for t in s.get("key_topics") or [] if _text(t)]
        if topics:
            out.append(f"- **特徴**: {' / '.join(topics)}")
        links = [f"[Googleマップ]({google_maps_url(s)})"]
        if _is_http_url(s.get("url")):
            links.append(f"[公式サイト]({s['url']})")
        out.append(f"- **リンク**: {' ・ '.join(links)}")
        if s.get("area_match") == "unverified":
            out.append("- **注意**: 住所を確認できず、指定エリア内かどうかは未確認です")
        reviews = [_text(r) for r in s.get("reviews") or [] if _text(r)]
        if reviews:
            sources = s.get("review_sources") if isinstance(s.get("review_sources"), list) else []
            out += ["", "**利用者の声（要約）**", ""]
            for i, review in enumerate(reviews):
                src = sources[i] if i < len(sources) and _is_http_url(sources[i]) else ""
                out.append(f"- {review}" + (f" （[出典]({src})）" if src else ""))
        out.append("")

    sources = [s for s in meta.get("sources") or [] if isinstance(s, dict) and _is_http_url(s.get("uri"))]
    if sources:
        out += ["## 出典", ""]
        out += [f"{i}. [{_text(s.get('title')) or s['uri']}]({s['uri']})" for i, s in enumerate(sources, start=1)]
        out.append("")
    out += ["---", f"Area Spatial Scout / 調査日 {_text(meta.get('scouted_at'))} / 地図出典: 国土地理院", ""]
    return "\n".join(out)


def write_markdown(data: dict, output_path: Path) -> Path:
    output_path.write_text(build_markdown(data), encoding="utf-8")
    return output_path


# --------------------------------------------------------------------------
# 単体 HTML レポート
# --------------------------------------------------------------------------
def _thumbnail_data_uri(path: str, width: int = 480) -> str:
    """写真を小さくして HTML に埋め込む。読めなければ空文字 (写真なしとして扱う)。"""
    try:
        with Image.open(path) as img:
            img = img.convert("RGB")
            ratio = width / img.width
            img = img.resize((width, max(1, int(img.height * ratio))), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=70)
    except Exception:
        return ""
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _json_for_script(payload) -> str:
    """<script> 内へ安全に埋め込める JSON 文字列 (</script> や HTML コメント開始を無害化)"""
    return (
        json.dumps(payload, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _standalone_payload(data: dict) -> dict:
    meta = data.get("meta") or {}
    spots = []
    for rank, s in enumerate(data.get("spots") or [], start=1):
        props = _spot_properties(rank, s)
        sources = s.get("review_sources") if isinstance(s.get("review_sources"), list) else []
        reviews = []
        for i, review in enumerate(s.get("reviews") or []):
            if not _text(review):
                continue
            src = sources[i] if i < len(sources) and _is_http_url(sources[i]) else ""
            reviews.append({"text": _text(review), "source": src})
        photos = []
        for p in (s.get("photos") or [])[:1]:
            uri = _thumbnail_data_uri(p.get("path", "")) if isinstance(p, dict) else ""
            if uri:
                photos.append({"src": uri, "caption": _text(p.get("caption"))})
        props.update(
            {
                "lat": float(s["lat"]) if has_coords(s) else None,
                "lon": float(s["lon"]) if has_coords(s) else None,
                "reviews": reviews,
                "photos": photos,
                "area_match_label": AREA_MATCH_LABELS.get(_text(s.get("area_match")), ""),
            }
        )
        spots.append(props)
    return {
        "area": _text(meta.get("area")),
        "theme": _text(meta.get("theme")),
        "scouted_at": _text(meta.get("scouted_at")),
        "summary": _text(meta.get("summary_text")),
        "findings": [_text(f) for f in meta.get("findings") or [] if _text(f)],
        "advice": _text(meta.get("strategic_advice")),
        "ungrounded": meta.get("grounding_status") == "ungrounded",
        "sources": [
            {"title": _text(s.get("title")) or s["uri"], "uri": s["uri"]}
            for s in meta.get("sources") or []
            if isinstance(s, dict) and _is_http_url(s.get("uri"))
        ][:40],
        "routes": build_route_urls(data.get("spots") or []),
        "spots": spots,
        "tile_url": GSI_TILE_URL,
        "tile_attribution_url": GSI_ATTRIBUTION_URL,
    }


_STANDALONE_CSS = """
:root{--paper:#f6f3ec;--card:#fffdf8;--ink:#1c2227;--muted:#5d666e;--line:#dcd6c8;--pin:#d4472a;--sea:#1f5a6b;--warn:#8a5a00}
@media (prefers-color-scheme:dark){:root{--paper:#14181b;--card:#1c2226;--ink:#ecebe6;--muted:#a3abb1;--line:#333c42;--pin:#f0633f;--sea:#7fc4d6;--warn:#e0b25a}}
*{box-sizing:border-box}
body{margin:0;background:var(--paper);color:var(--ink);font-family:-apple-system,BlinkMacSystemFont,"Hiragino Sans","Noto Sans JP","Yu Gothic UI",sans-serif;line-height:1.7;-webkit-text-size-adjust:100%}
a{color:var(--sea)}
header{padding:20px 16px 12px;max-width:1180px;margin:0 auto}
h1{font-size:22px;line-height:1.35;margin:0 0 4px;text-wrap:balance}
.sub{color:var(--muted);font-size:13px}
.layout{max-width:1180px;margin:0 auto;padding:0 16px 48px;display:grid;gap:16px}
#map{height:46vh;min-height:260px;border-radius:12px;border:1px solid var(--line);position:sticky;top:8px;z-index:1;background:#e8e4d8}
@media (min-width:920px){.layout{grid-template-columns:minmax(0,1fr) minmax(0,1fr);align-items:start}#map{height:calc(100vh - 32px);top:16px;order:2}}
.note{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px;font-size:14px}
.note h2{font-size:14px;margin:0 0 6px;letter-spacing:.04em}
.note ul{margin:0;padding-left:1.2em}
.warn{border-color:var(--warn);color:var(--warn)}
.spot{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px 16px;margin-top:12px;scroll-margin-top:12px}
.spot.on{border-color:var(--pin);box-shadow:0 0 0 2px color-mix(in srgb,var(--pin) 35%,transparent)}
.spot h3{margin:0;font-size:17px;line-height:1.4;display:flex;gap:10px;align-items:flex-start}
.no{flex:none;width:28px;height:28px;border-radius:50%;background:var(--pin);color:#fff;font-size:14px;font-weight:700;display:grid;place-items:center;font-variant-numeric:tabular-nums;border:0;cursor:pointer}
.no.off{background:var(--muted)}
.cat{color:var(--muted);font-size:13px;margin:2px 0 8px 38px}
dl{display:grid;grid-template-columns:5em 1fr;gap:2px 10px;margin:8px 0;font-size:14px}
dt{color:var(--muted)}dd{margin:0;overflow-wrap:anywhere}
.tags{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0}
.tags span{font-size:12px;border:1px solid var(--line);border-radius:999px;padding:1px 9px}
.links{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px}
.links a{font-size:13px;text-decoration:none;border:1px solid var(--sea);border-radius:8px;padding:5px 11px}
.spot img{width:100%;border-radius:8px;margin-top:10px;display:block}
.cap{font-size:11px;color:var(--muted)}
details{margin-top:8px;font-size:14px}summary{cursor:pointer;color:var(--sea)}
details li{margin:4px 0}
.pin{background:var(--pin);color:#fff;border:2px solid #fff;border-radius:50%;width:26px;height:26px;display:grid;place-items:center;font:700 13px/1 -apple-system,sans-serif;box-shadow:0 1px 4px rgba(0,0,0,.45)}
footer{max-width:1180px;margin:0 auto;padding:0 16px 40px;color:var(--muted);font-size:12px}
ol.src{padding-left:1.4em;font-size:13px}ol.src li{overflow-wrap:anywhere}
@media print{#map{position:static;height:320px}.links,details summary{display:none}}
"""

_STANDALONE_JS = """
(function(){
  var D = JSON.parse(document.getElementById('scout-data').textContent);
  function el(tag, attrs){
    var n = document.createElement(tag), i, k;
    for (k in (attrs||{})) { if (k === 'text') n.textContent = attrs[k]; else n.setAttribute(k, attrs[k]); }
    for (i = 2; i < arguments.length; i++) { if (arguments[i]) n.appendChild(arguments[i]); }
    return n;
  }
  function link(href, text){ return el('a', {href: href, target: '_blank', rel: 'noopener noreferrer', text: text}); }
  document.title = D.area + ' × ' + D.theme + ' 調査レポート';
  document.getElementById('title').textContent = D.area + ' × ' + D.theme;
  document.getElementById('sub').textContent = '調査日 ' + D.scouted_at + ' ・ ' + D.spots.length + '件 ・ Area Spatial Scout';
  var list = document.getElementById('list');
  if (D.ungrounded) list.appendChild(el('div', {class: 'note warn', text: 'この調査は Google 検索による裏取りができていません。内容は必ず確認してください。'}));
  if (D.summary || D.findings.length) {
    var note = el('div', {class: 'note'}, el('h2', {text: '概要'}));
    if (D.summary) note.appendChild(el('p', {text: D.summary, style: 'margin:0 0 6px'}));
    if (D.findings.length) { var ul = el('ul'); D.findings.forEach(function(f){ ul.appendChild(el('li', {text: f})); }); note.appendChild(ul); }
    list.appendChild(note);
  }
  var markers = {}, map = null;
  function focus(rank, scroll){
    document.querySelectorAll('.spot.on').forEach(function(n){ n.classList.remove('on'); });
    var card = document.getElementById('spot-' + rank);
    if (card) { card.classList.add('on'); if (scroll) card.scrollIntoView({behavior: 'smooth', block: 'start'}); }
    if (map && markers[rank]) { map.setView(markers[rank].getLatLng(), Math.max(map.getZoom(), 16), {animate: true}); markers[rank].openTooltip(); }
  }
  D.spots.forEach(function(s){
    var no = el('button', {class: 'no' + (s.lat === null ? ' off' : ''), type: 'button', title: s.lat === null ? '住所を確認できず地図にはありません' : '地図で見る', text: String(s.rank)});
    no.addEventListener('click', function(){ focus(s.rank, false); });
    var card = el('article', {class: 'spot', id: 'spot-' + s.rank}, el('h3', null, no, el('span', {text: s.name})));
    if (s.category) card.appendChild(el('div', {class: 'cat', text: s.category}));
    var dl = el('dl');
    [['評価', s.rating], ['最寄駅', s.nearest_station], ['営業時間', s.hours], ['料金', s.pricing], ['住所', s.address]].forEach(function(r){
      if (r[1]) { dl.appendChild(el('dt', {text: r[0]})); dl.appendChild(el('dd', {text: r[1]})); }
    });
    if (s.area_match === 'unverified') { dl.appendChild(el('dt', {text: '注意'})); dl.appendChild(el('dd', {text: '住所を確認できず、指定エリア内かは未確認です'})); }
    card.appendChild(dl);
    if (s.key_topics.length) { var tags = el('div', {class: 'tags'}); s.key_topics.forEach(function(t){ tags.appendChild(el('span', {text: t})); }); card.appendChild(tags); }
    if (s.photos.length) { card.appendChild(el('img', {src: s.photos[0].src, alt: s.name, loading: 'lazy'})); card.appendChild(el('div', {class: 'cap', text: s.photos[0].caption})); }
    if (s.reviews.length) {
      var det = el('details', null, el('summary', {text: '利用者の声（要約）' + s.reviews.length + '件'})), rl = el('ul');
      s.reviews.forEach(function(r){ var li = el('li', {text: r.text + ' '}); if (r.source) li.appendChild(link(r.source, '出典')); rl.appendChild(li); });
      det.appendChild(rl); card.appendChild(det);
    }
    var links = el('div', {class: 'links'}, link(s.google_maps_url, 'Googleマップ'));
    if (s.url) links.appendChild(link(s.url, '公式サイト'));
    card.appendChild(links);
    list.appendChild(card);
  });
  if (D.routes.length) {
    var rn = el('div', {class: 'note', style: 'margin-top:12px'}, el('h2', {text: '近い順に巡るルート（徒歩）'})), rl2 = el('div', {class: 'links'});
    D.routes.forEach(function(r){ rl2.appendChild(link(r.url, 'No.' + r.ranks.join(' → '))); });
    rn.appendChild(rl2); list.appendChild(rn);
  }
  if (D.advice) list.appendChild(el('div', {class: 'note', style: 'margin-top:12px;white-space:pre-wrap'}, el('h2', {text: '提言'}), document.createTextNode(D.advice)));
  if (D.sources.length) {
    var sn = el('div', {class: 'note', style: 'margin-top:12px'}, el('h2', {text: '調査の出典'})), ol = el('ol', {class: 'src'});
    D.sources.forEach(function(s){ ol.appendChild(el('li', null, link(s.uri, s.title))); });
    sn.appendChild(ol); list.appendChild(sn);
  }
  var pts = D.spots.filter(function(s){ return s.lat !== null; });
  var mapEl = document.getElementById('map');
  if (!pts.length || typeof L === 'undefined') { mapEl.style.display = 'none'; return; }
  map = L.map(mapEl, {scrollWheelZoom: true});
  L.tileLayer(D.tile_url, {maxZoom: 18, attribution: '<a href="' + D.tile_attribution_url + '" target="_blank" rel="noopener">地理院タイル</a>'}).addTo(map);
  pts.forEach(function(s){
    var m = L.marker([s.lat, s.lon], {icon: L.divIcon({className: '', html: '<div class="pin">' + s.rank + '</div>', iconSize: [26, 26], iconAnchor: [13, 13]}), title: s.name}).addTo(map);
    m.bindTooltip(s.rank + '. ' + s.name, {direction: 'top', offset: [0, -12]});
    m.on('click', function(){ focus(s.rank, true); });
    markers[s.rank] = m;
  });
  map.fitBounds(L.latLngBounds(pts.map(function(s){ return [s.lat, s.lon]; })).pad(0.2), {maxZoom: 17});
})();
"""


def build_standalone_html(data: dict) -> str:
    """Leaflet とデータを同梱した 1 ファイルの HTML。地図タイルだけはオンラインで読む。"""
    try:
        leaflet_js = (LEAFLET_DIR / "leaflet.js").read_text(encoding="utf-8")
        leaflet_css = (LEAFLET_DIR / "leaflet.css").read_text(encoding="utf-8")
    except OSError:
        # 同梱ライブラリが無くても一覧は読めるようにする (地図は非表示になる)
        leaflet_js, leaflet_css = "", ""
    payload = _standalone_payload(data)
    return "".join(
        [
            '<!DOCTYPE html>\n<html lang="ja">\n<head>\n<meta charset="UTF-8">\n',
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n',
            '<meta name="referrer" content="no-referrer">\n',
            "<title>Area Spatial Scout 調査レポート</title>\n",
            "<style>", leaflet_css, "</style>\n",
            "<style>", _STANDALONE_CSS, "</style>\n</head>\n<body>\n",
            '<header><h1 id="title"></h1><div class="sub" id="sub"></div></header>\n',
            '<div class="layout"><div id="map"></div><main id="list"></main></div>\n',
            "<footer>地図: 国土地理院（地理院タイル）。"
            "検索で確認できなかった項目は空欄のままにしています。掲載内容は訪問前に公式情報でご確認ください。</footer>\n",
            '<script type="application/json" id="scout-data">', _json_for_script(payload), "</script>\n",
            "<script>", leaflet_js.replace("</script", "<\\/script"), "</script>\n",
            "<script>", _STANDALONE_JS, "</script>\n</body>\n</html>\n",
        ]
    )


def write_standalone_html(data: dict, output_path: Path) -> Path:
    output_path.write_text(build_standalone_html(data), encoding="utf-8")
    return output_path
