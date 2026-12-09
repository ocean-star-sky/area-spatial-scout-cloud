#!/usr/bin/env python3
"""
store.py
調査レポートの保管・一覧・検索・注記 (ピン留め / お気に入り / メモ)。

保管先はただのディレクトリで、SCOUT_DATA_DIR で指定する。
  - 未指定        ... OS の一時領域 (Cloud Run ではメモリ上。再起動で消える = "ephemeral")
  - 指定あり      ... そのディレクトリ ("persistent")。Cloud Run では Cloud Storage バケットを
                     ボリュームマウントしたパスを指定すると、再起動・再デプロイ後も履歴が残る。

Cloud Storage のマウント (GCS FUSE) はファイルロックが無く後勝ちになるため、
  - ジョブごとのファイルは「一度書いたら書き換えない」
  - 書き換えが起きる注記だけを 1 ファイル (.annotations.json) に集約する
という形にしている。データベースは置かない。

ジョブディレクトリの中身:
  <成果物一式>   Word / CSV / 地図 / GeoJSON / KML / HTML / Markdown / ZIP
  data.json      調査結果の全文
  .job.json      一覧・検索用の要約 (ドット始まりなので ZIP と Drive 納品には含まれない)
"""

import json
import os
import re
import shutil
import tempfile
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# job_id の正規形 (これ以外は一切ディスクに触らせない)
JOB_ID_RE = re.compile(r"^[0-9]{8}_[0-9]{6}_[0-9a-f]{6}$")

SUMMARY_NAME = ".job.json"
ANNOTATIONS_NAME = ".annotations.json"

# 生成中 (.job.json がまだ無い) のディレクトリを掃除対象にするまでの猶予。
# 調査は最長でも数分なので、これより古い未完了ディレクトリは異常終了の残骸とみなす。
INCOMPLETE_GRACE_SECONDS = 30 * 60

MEMO_MAX_CHARS = 500
# 未読の要約を並列に読むときの同時数
WARM_WORKERS = 16


def data_dir_setting() -> str:
    return os.environ.get("SCOUT_DATA_DIR", "").strip()


def resolve_outputs_dir() -> Path:
    configured = data_dir_setting()
    base = Path(configured) if configured else Path(tempfile.gettempdir()) / "scout_outputs"
    base.mkdir(parents=True, exist_ok=True)
    return base


def storage_mode() -> str:
    """persistent = 再起動後も残る保管先が設定されている / ephemeral = 一時領域"""
    return "persistent" if data_dir_setting() else "ephemeral"


def default_max_reports() -> int:
    """保持するレポート数の上限。

    一時領域 (Cloud Run ではメモリ) に溜め込むとインスタンスのメモリを圧迫するため、
    永続先が無いときは少数に抑える。
    """
    raw = os.environ.get("SCOUT_MAX_REPORTS", "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    return 500 if storage_mode() == "persistent" else 10


# --------------------------------------------------------------------------
# 検索用の正規化
# --------------------------------------------------------------------------
_KATAKANA_TO_HIRAGANA = {code: code - 0x60 for code in range(0x30A1, 0x30F7)}


# よくある漢字・かなの書き分けだけを揃える (読みの解析はしない。辞書も足さない)。
# 「すし」で「鮨」「寿司」の店も見つかる、という程度の最小限の表。static/app.js と同じ内容にすること。
SPELLING_VARIANTS = (
    ("寿司", "すし"),
    ("寿し", "すし"),
    ("鮨", "すし"),
    ("鮓", "すし"),
    ("蕎麦", "そば"),
    ("饂飩", "うどん"),
    ("拉麺", "らーめん"),
    ("珈琲", "こーひー"),
    ("焼き肉", "焼肉"),
    ("焼き鳥", "焼鳥"),
    ("やきとり", "焼鳥"),
    ("やきにく", "焼肉"),
    ("天麩羅", "てんぷら"),
    ("天ぷら", "てんぷら"),
    ("鰻", "うなぎ"),
    ("銭湯", "せんとう"),
)


def fold(text) -> str:
    """検索照合用に表記の揺れを吸収する (全角/半角・大小文字・カタカナ/ひらがな・空白・よくある書き分け)。"""
    folded = unicodedata.normalize("NFKC", str(text or "")).casefold().translate(_KATAKANA_TO_HIRAGANA)
    for variant, canonical in SPELLING_VARIANTS:
        folded = folded.replace(variant, canonical)
    return re.sub(r"\s+", " ", folded).strip()


def query_tokens(query: str) -> list[str]:
    return [t for t in fold(query).split(" ") if t]


def matches(haystack: str, tokens: list[str]) -> bool:
    """すべての語を含むときに一致 (AND 検索)。haystack は fold 済みであること。"""
    return all(t in haystack for t in tokens)


# --------------------------------------------------------------------------
# 要約 (.job.json)
# --------------------------------------------------------------------------
def _spot_brief(spot: dict) -> dict:
    """一覧・横断検索に使う最小限のスポット情報"""
    topics = spot.get("key_topics")
    return {
        "sid": spot.get("sid", ""),
        "name": str(spot.get("name") or ""),
        "category": str(spot.get("category") or ""),
        "rating": str(spot.get("rating") or ""),
        "address": str(spot.get("address") or ""),
        "nearest_station": str(spot.get("nearest_station") or ""),
        "pricing": str(spot.get("pricing") or ""),
        "url": str(spot.get("url") or ""),
        "key_topics": [str(t) for t in topics if t] if isinstance(topics, list) else [],
        "lat": spot.get("lat") if spot.get("geocoded") else None,
        "lon": spot.get("lon") if spot.get("geocoded") else None,
        "area_match": str(spot.get("area_match") or ""),
    }


def build_summary(job_id: str, data: dict, extra: dict) -> dict:
    meta = data.get("meta") or {}
    spots = [s for s in data.get("spots") or [] if isinstance(s, dict)]
    summary = {
        "job_id": job_id,
        "area": str(meta.get("area") or ""),
        "theme": str(meta.get("theme") or ""),
        "scouted_at": str(meta.get("scouted_at") or ""),
        "requested_count": meta.get("requested_count", len(spots)),
        "spots_count": len(spots),
        "mapped_count": sum(1 for s in spots if s.get("geocoded")),
        "sources_count": len(meta.get("sources") or []),
        "reviews_total": sum(len(s.get("reviews") or []) for s in spots),
        "photos_total": sum(len(s.get("photos") or []) for s in spots),
        "grounding_status": str(meta.get("grounding_status") or ""),
        "area_verified_count": meta.get("area_verified_count", 0),
        "area_unverified_count": meta.get("area_unverified_count", 0),
        "area_excluded_count": len(meta.get("area_excluded") or []),
        "address_backfilled_count": meta.get("address_backfilled_count", 0),
        "spots": [_spot_brief(s) for s in spots],
    }
    summary.update(extra)
    return summary


def _write_json_atomic(path: Path, payload) -> None:
    """途中で落ちても壊れた JSON を残さないよう、別名で書いてから置き換える"""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class ReportStore:
    """ディレクトリ 1 つを保管先とするレポート置き場"""

    def __init__(self, base_dir: Path):
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        # .job.json は書いたら変えないので、一度読んだものは持ち続けてよい
        self._summaries: dict[str, dict] = {}
        self._annotations: dict | None = None
        self._annotations_mtime: float | None = None

    # ---------------------------------------------------------------- パス
    def job_dir(self, job_id: str) -> Path | None:
        """検証済みのジョブディレクトリ。保管先の外・不正な ID・存在しないものは None。"""
        if not JOB_ID_RE.match(job_id or ""):
            return None
        candidate = (self.base_dir / job_id).resolve()
        if not candidate.is_relative_to(self.base_dir.resolve()) or not candidate.is_dir():
            return None
        return candidate

    # ---------------------------------------------------------------- 要約
    def save_summary(self, job_id: str, summary: dict) -> None:
        job_dir = self.job_dir(job_id)
        if job_dir is None:
            raise FileNotFoundError(job_id)
        _write_json_atomic(job_dir / SUMMARY_NAME, summary)
        with self._lock:
            self._summaries[job_id] = summary

    def get_summary(self, job_id: str) -> dict | None:
        with self._lock:
            cached = self._summaries.get(job_id)
        if cached is not None:
            return cached
        job_dir = self.job_dir(job_id)
        if job_dir is None:
            return None
        try:
            with open(job_dir / SUMMARY_NAME, encoding="utf-8") as f:
                summary = json.load(f)
        except (OSError, ValueError):
            return None
        if not isinstance(summary, dict):
            return None
        with self._lock:
            self._summaries[job_id] = summary
        return summary

    def load_data(self, job_id: str) -> dict | None:
        job_dir = self.job_dir(job_id)
        if job_dir is None:
            return None
        try:
            with open(job_dir / "data.json", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def _job_ids(self) -> list[str]:
        """保管先にあるジョブ ID を新しい順に返す (ID が日時始まりなので名前順で足りる)"""
        try:
            names = [p.name for p in self.base_dir.iterdir() if JOB_ID_RE.match(p.name)]
        except OSError:
            return []
        return sorted(names, reverse=True)

    def _warm(self, job_ids: list[str]) -> None:
        """まだ読んでいない要約をまとめて読む。

        保管先がバケットのとき、1 件ずつ順に読むと件数に比例して待たされる
        (起動直後の履歴表示など)。並列に読んで待ち時間を抑える。
        """
        with self._lock:
            missing = [j for j in job_ids if j not in self._summaries]
        if len(missing) > 4:
            with ThreadPoolExecutor(max_workers=min(WARM_WORKERS, len(missing))) as pool:
                list(pool.map(self.get_summary, missing))

    def list_summaries(self) -> list[dict]:
        """完了済みレポートの要約を新しい順に返す。

        別インスタンスが書いた分も拾えるよう、毎回ディレクトリ一覧だけは取り直す。
        """
        ids = self._job_ids()
        with self._lock:
            for stale in set(self._summaries) - set(ids):
                del self._summaries[stale]
        self._warm(ids)
        out = []
        for job_id in ids:
            summary = self.get_summary(job_id)
            if summary is not None:
                out.append(summary)
        return out

    # ---------------------------------------------------------------- 注記
    def _annotations_path(self) -> Path:
        return self.base_dir / ANNOTATIONS_NAME

    def _load_annotations(self) -> dict:
        """注記ファイルを読む。別インスタンスの更新を拾うため更新時刻で読み直す。"""
        path = self._annotations_path()
        try:
            mtime = path.stat().st_mtime
        except OSError:
            self._annotations, self._annotations_mtime = {}, None
            return self._annotations
        if self._annotations is None or mtime != self._annotations_mtime:
            try:
                with open(path, encoding="utf-8") as f:
                    loaded = json.load(f)
            except (OSError, ValueError):
                loaded = {}
            self._annotations = loaded if isinstance(loaded, dict) else {}
            self._annotations_mtime = mtime
        return self._annotations

    def get_annotations(self, job_id: str) -> dict:
        with self._lock:
            entry = self._load_annotations().get(job_id)
        if not isinstance(entry, dict):
            return {"pinned": False, "spots": {}}
        spots = entry.get("spots")
        return {"pinned": bool(entry.get("pinned")), "spots": dict(spots) if isinstance(spots, dict) else {}}

    def all_annotations(self) -> dict:
        with self._lock:
            return json.loads(json.dumps(self._load_annotations()))

    def update_annotations(self, job_id: str, pinned: bool | None = None, spots: dict | None = None) -> dict:
        """ピン留めとスポット注記 (fav / memo) を更新する。指定した項目だけを書き換える。"""
        summary = self.get_summary(job_id)
        if summary is None:
            raise FileNotFoundError(job_id)
        known_sids = {s.get("sid") for s in summary.get("spots", [])}
        with self._lock:
            everything = dict(self._load_annotations())
            entry = everything.get(job_id)
            entry = dict(entry) if isinstance(entry, dict) else {}
            if pinned is not None:
                entry["pinned"] = bool(pinned)
            if spots:
                current = entry.get("spots")
                current = dict(current) if isinstance(current, dict) else {}
                for sid, patch in spots.items():
                    if sid not in known_sids or not isinstance(patch, dict):
                        continue
                    note = dict(current.get(sid) or {})
                    if "fav" in patch:
                        note["fav"] = bool(patch["fav"])
                    if "memo" in patch:
                        note["memo"] = str(patch["memo"] or "")[:MEMO_MAX_CHARS]
                    if note.get("fav") or note.get("memo"):
                        current[sid] = note
                    else:
                        current.pop(sid, None)
                entry["spots"] = current
            if entry.get("pinned") or entry.get("spots"):
                everything[job_id] = entry
            else:
                everything.pop(job_id, None)
            self._save_annotations(everything)
        return self.get_annotations(job_id)

    def _save_annotations(self, everything: dict) -> None:
        path = self._annotations_path()
        if everything:
            _write_json_atomic(path, everything)
            self._annotations = everything
            self._annotations_mtime = path.stat().st_mtime
        else:
            path.unlink(missing_ok=True)
            self._annotations, self._annotations_mtime = {}, None

    # ---------------------------------------------------------------- 削除・掃除
    def delete(self, job_id: str) -> bool:
        job_dir = self.job_dir(job_id)
        if job_dir is None:
            return False
        shutil.rmtree(job_dir, ignore_errors=True)
        with self._lock:
            self._summaries.pop(job_id, None)
            everything = dict(self._load_annotations())
            if everything.pop(job_id, None) is not None:
                self._save_annotations(everything)
        return True

    def cleanup(self, max_keep: int | None = None, protect: tuple[str, ...] = ()) -> list[str]:
        """上限を超えた古いレポートを削除する。ピン留めしたものと生成中のものは消さない。

        protect に渡した ID も消さない。ID の日時は秒までなので、同じ秒に出来たレポート同士では
        作った直後のものが「古い側」に並びうる。それを消してしまわないために使う。
        """
        max_keep = default_max_reports() if max_keep is None else max_keep
        protected = set(protect)
        removed: list[str] = []
        try:
            pinned = {k for k, v in self.all_annotations().items() if isinstance(v, dict) and v.get("pinned")}
            ids = self._job_ids()  # 新しい順
            self._warm(ids)
            completed: list[str] = []
            now = time.time()
            for job_id in ids:
                if self.get_summary(job_id) is not None:
                    completed.append(job_id)
                    continue
                # 要約がまだ無い = 生成中か、異常終了の残骸。猶予を過ぎたものだけ片付ける。
                try:
                    age = now - (self.base_dir / job_id).stat().st_mtime
                except OSError:
                    continue
                if age > INCOMPLETE_GRACE_SECONDS and job_id not in protected:
                    shutil.rmtree(self.base_dir / job_id, ignore_errors=True)
                    removed.append(job_id)
            removable = [j for j in completed if j not in pinned and j not in protected]
            # 守るもの (protect) も枠を使う。ピン留めは枠の外。
            slots = max(max_keep - sum(1 for j in completed if j in protected and j not in pinned), 0)
            for job_id in removable[slots:]:
                if self.delete(job_id):
                    removed.append(job_id)
        except Exception as e:
            print(f"[Warning] 保管領域のクリーンアップ失敗: {e}")
        return removed

    # ---------------------------------------------------------------- 検索
    def search_reports(self, query: str = "", pinned_only: bool = False) -> list[dict]:
        tokens = query_tokens(query)
        annotations = self.all_annotations()
        out = []
        for summary in self.list_summaries():
            entry = annotations.get(summary["job_id"]) or {}
            pinned = bool(entry.get("pinned"))
            if pinned_only and not pinned:
                continue
            if tokens:
                haystack = fold(
                    " ".join(
                        [summary.get("area", ""), summary.get("theme", ""), summary.get("scouted_at", "")]
                        + [f"{s.get('name', '')} {s.get('category', '')}" for s in summary.get("spots", [])]
                    )
                )
                if not matches(haystack, tokens):
                    continue
            spot_notes = entry.get("spots") if isinstance(entry.get("spots"), dict) else {}
            listed = {k: v for k, v in summary.items() if k != "spots"}
            listed["pinned"] = pinned
            listed["fav_count"] = sum(1 for n in spot_notes.values() if isinstance(n, dict) and n.get("fav"))
            listed["spot_names"] = [s.get("name", "") for s in summary.get("spots", [])]
            out.append(listed)
        return out

    def search_spots(self, query: str = "", fav_only: bool = False) -> list[dict]:
        """全レポートを横断してスポットを探す。

        同じ施設が複数の調査に出てくるため、施設名と住所が同じものは 1 件にまとめ、
        最新の調査の内容を代表として返す (どの調査に出たかは reports に残す)。
        """
        tokens = query_tokens(query)
        annotations = self.all_annotations()
        merged: dict[str, dict] = {}
        for summary in self.list_summaries():  # 新しい順
            job_id = summary["job_id"]
            entry = annotations.get(job_id) or {}
            spot_notes = entry.get("spots") if isinstance(entry.get("spots"), dict) else {}
            origin = {
                "job_id": job_id,
                "area": summary.get("area", ""),
                "theme": summary.get("theme", ""),
                "scouted_at": summary.get("scouted_at", ""),
            }
            for rank, spot in enumerate(summary.get("spots", []), start=1):
                note = spot_notes.get(spot.get("sid")) or {}
                key = fold(f"{spot.get('name', '')}|{spot.get('address', '')}")
                found = merged.get(key)
                if found is None:
                    found = dict(spot)
                    found.update({"rank": rank, "fav": False, "memo": "", "reports": []})
                    merged[key] = found
                found["reports"].append({**origin, "sid": spot.get("sid", ""), "rank": rank})
                found["fav"] = found["fav"] or bool(note.get("fav"))
                if note.get("memo") and not found["memo"]:
                    found["memo"] = str(note["memo"])
        out = []
        for spot in merged.values():
            if fav_only and not spot["fav"]:
                continue
            if tokens:
                haystack = fold(
                    " ".join(
                        [
                            spot.get("name", ""),
                            spot.get("category", ""),
                            spot.get("address", ""),
                            spot.get("nearest_station", ""),
                            spot.get("pricing", ""),
                            spot.get("memo", ""),
                            " ".join(spot.get("key_topics", [])),
                            " ".join(f"{r['area']} {r['theme']}" for r in spot["reports"]),
                        ]
                    )
                )
                if not matches(haystack, tokens):
                    continue
            out.append(spot)
        return out
