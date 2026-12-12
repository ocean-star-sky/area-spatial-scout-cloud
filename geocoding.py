#!/usr/bin/env python3
"""
geocoding.py
住所 → 緯度経度の解決と距離計算。調査エンジン (エリア一致の検証) と
レポートエンジン (地図描画) の両方から使うため独立させている。

注意: 国土地理院の住所検索に「新橋」「有明」のような地名だけを渡してはいけない。
全国の同名地点のうち先頭が返るため、実測では
  新橋 -> (38.44, 141.29) 宮城県 / 有明 -> (43.03, 144.85) 北海道 / 梅田 -> 青森県
となる。エリアの基準座標は、必ず「都道府県から始まる完全な住所」から求めること。
"""

import json
import math
import re
import urllib.parse
import urllib.request

GSI_ENDPOINT = "https://msearch.gsi.go.jp/address-search/AddressSearch"
USER_AGENT = "AreaSpatialScout/3.1"
GEOCODE_TIMEOUT = 3.0

# 国土地理院は、住所の途中までしか一致しないと「東京都港区」「東京都新宿区」のような
# 市区町村の代表点を返す (実測: 「東京都港区銀座8-7-6」-> 港区の代表点)。
# これは施設の位置ではないので、位置として使わない。
_PREFECTURE = r"(?:東京都|北海道|(?:京都|大阪)府|.{2,3}県)"
# 市区町村名は短い (郡+町村 / 市+区 / 区 / 市 / 町村)。町名の「人形町」「有楽町」まで
# 粗い一致と見なさないよう、長さで区切る。
_COARSE_TITLE = re.compile(rf"{_PREFECTURE}?(?:(?:.{{1,5}}郡)?.{{1,5}}[町村]|.{{1,5}}市(?:.{{1,4}}区)?|.{{1,4}}区)?")


def is_coarse_match(title: str) -> bool:
    """検索結果が市区町村 (またはそれより粗い) 単位でしか一致していないか"""
    return bool(_COARSE_TITLE.fullmatch((title or "").strip()))


def geocode_candidates(address: str, timeout: float = GEOCODE_TIMEOUT) -> list[tuple[float, float]]:
    """国土地理院の住所検索の候補を、市区町村単位の粗い一致を除いて返す (順序は検索結果のまま)。

    都道府県の無い住所は全国の同名地点が返る。実測では「新橋2-15-5」に対し
    宮城県石巻市 / 山形県酒田市 / 東京都港区 の順だった。どれを採るかは呼び出し側が
    周辺の情報 (エリアの基準位置) で決める。
    """
    if not address or not address.strip():
        return []
    url = f"{GSI_ENDPOINT}?q={urllib.parse.quote(address.strip())}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            data = json.loads(res.read().decode("utf-8"))
    except Exception as e:
        print(f"[Geocode] 解決できません ({address[:30]}): {type(e).__name__}")
        return []
    found: list[tuple[float, float]] = []
    for item in data or []:
        try:
            title = (item.get("properties") or {}).get("title") or ""
            lon, lat = item["geometry"]["coordinates"][:2]
            coord = (float(lat), float(lon))
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if is_coarse_match(title) or coord in found:
            continue
        found.append(coord)
    return found


def geocode_address(address: str, timeout: float = GEOCODE_TIMEOUT) -> tuple[float, float] | None:
    """住所から緯度経度を 1 つ返す (先頭の候補)。解決できなければ None。

    同名地点が複数ある住所では別の県を返し得るので、エリアの中での位置合わせには
    geocode_candidates と基準位置を使うこと。
    """
    found = geocode_candidates(address, timeout=timeout)
    return found[0] if found else None


def haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """2地点間の大円距離 (km)"""
    radius = 6371.0
    lat1, lat2 = math.radians(a[0]), math.radians(b[0])
    d_lat = lat2 - lat1
    d_lon = math.radians(b[1] - a[1])
    h = math.sin(d_lat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(d_lon / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(h))
