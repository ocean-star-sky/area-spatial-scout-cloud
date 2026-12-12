#!/usr/bin/env python3
"""
app.py
Area Spatial Scout - Cloud Run サーバーアプリケーション (FastAPI)

スマホからのリクエストを受け、Gemini (Google Search グラウンディング) で調査 →
地図合成 → Word/CSV/HTML/GeoJSON/KML/Markdown 生成 → 保管 → Google ドライブ納品 を実行する。

設計方針:
  - 調査が成立しなかった場合は 200 の偽成功を返さず、失敗として返す。
  - 認証は全 API 共通の依存関数に一本化し、SCOUT_PASSWORD 未設定なら全拒否 (fail-closed)。
  - 完了したレポートは保管先 (store.py) に残し、履歴・検索・共有リンクから開き直せる。
"""

import hmac
import json
import os
import queue
import re
import secrets
import shutil
import tempfile
import threading
import time
import traceback
import uuid
import zipfile
from collections import OrderedDict
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from hashlib import sha256
from pathlib import Path
from urllib.parse import quote

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import exports
import store
from drive_uploader import DriveUploadError, upload_report_directory
from report_engine import generate_full_report_pack
from research_engine import ResearchUnavailable, run_autonomous_research

app = FastAPI(title="Area Spatial Scout Cloud", version="4.0.0")

# CORS: allow_credentials=True と allow_origins=["*"] の併用は仕様上無効なため
# 資格情報は送らない前提 (認証はパスワード/トークン) で credentials=False とする。
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["*"],
)


class SecurityHeadersMiddleware:
    """全応答に付ける保護ヘッダ。

    共有リンクとダウンロード URL は署名トークンをクエリに持つ。レポート内の外部リンク
    (公式サイト・出典) を踏んだときに Referer でそのトークンが外へ出ないよう、
    Referrer-Policy: no-referrer を必ず付ける。
    ストリーミング応答を溜め込まないよう、素の ASGI ミドルウェアとして実装している。
    """

    HEADERS = (
        (b"x-content-type-options", b"nosniff"),
        (b"referrer-policy", b"no-referrer"),
    )

    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                present = {k.lower() for k, _ in message.get("headers", [])}
                message.setdefault("headers", [])
                message["headers"] = list(message["headers"]) + [h for h in self.HEADERS if h[0] not in present]
            await send(message)

        await self.app(scope, receive, send_with_headers)


app.add_middleware(SecurityHeadersMiddleware)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

# アクセスキー。未設定の場合は全 API を拒否する (fail-closed)。
SCOUT_PASSWORD = os.environ.get("SCOUT_PASSWORD", "")

# ダウンロードトークンの署名鍵。アクセスキーとは別の秘密にする。
# 同じ鍵を使うと、URL に載るトークンとジョブIDの組から
# アクセスキー自体をオフラインで総当たりできる検証オラクルになるため。
SCOUT_TOKEN_SECRET = os.environ.get("SCOUT_TOKEN_SECRET", "")

# 診断エンドポイントは明示的に有効化したときのみ公開 (Gemini 課金を焼くため)
SCOUT_DEBUG_ENABLED = os.environ.get("SCOUT_DEBUG_ENABLED", "") == "1"

# レポートの保管先。SCOUT_DATA_DIR があればそこ (永続)、無ければ一時領域。
OUTPUTS_DIR = store.resolve_outputs_dir()
STORE = store.ReportStore(OUTPUTS_DIR)
# 永続保管 (バケットをマウントした場所など) のときは、成果物をまずインスタンス内で作り、
# 出来上がってから保管先へ写す。Word や ZIP は書きながら前へ戻って書き直すため、
# そうした書き込みが苦手な保管先へ直接は書かない。
WORK_DIR = Path(tempfile.gettempdir()) / "scout_work"

# job_id の正規形 (これ以外は一切ディスクに触らせない)
JOB_ID_RE = store.JOB_ID_RE

# 写真ファイル名の正規形 (research_engine.attach_photos が付ける名前だけを配信する)
PHOTO_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,60}_photo_[0-9]{1,2}\.jpg$")
# 写真の由来 (research_engine の photo_source) を画面向けの区分に直す
PHOTO_ORIGINS = {"official": "official", "ogp": "official", "review_source": "review_source", "llm": "search"}

MAX_TRACKED_JOBS = 100
JOBS: "OrderedDict[str, dict]" = OrderedDict()
JOBS_LOCK = threading.Lock()

MAX_INPUT_CHARS = 80
STREAM_HEARTBEAT_SECONDS = 5.0
STATUS_WAIT_MAX_SECONDS = 25.0

# 画面に出す進捗段階 (順番どおりに進む。該当しない段階は飛ばされる)
STAGES = (
    ("search", "Web検索で候補を調査"),
    ("address", "住所を追加確認"),
    ("area", "エリア内かを照合"),
    ("reviews", "利用者の声を収集"),
    ("photos", "写真を取得"),
    ("documents", "地図とレポートを作成"),
    ("package", "ZIPにまとめて保管"),
    ("drive", "Google ドライブへ納品"),
)
STAGE_LABELS = dict(STAGES)

# 画面 (index.html) にだけ付ける CSP。/docs は外部 CDN を使うため対象外。
INDEX_CSP = (
    "default-src 'self'; "
    "img-src 'self' data: blob: https://cyberjapandata.gsi.go.jp; "
    "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
# 単体 HTML レポートは同一オリジンとして実行させない (保存済みアクセスキーに触れさせない)
REPORT_HTML_CSP = "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox"


# --------------------------------------------------------------------------
# 認証・パス安全性
# --------------------------------------------------------------------------
def require_auth(password: str = "") -> None:
    """全 API 共通の認証。SCOUT_PASSWORD 未設定なら全拒否。"""
    if not SCOUT_PASSWORD:
        raise HTTPException(
            status_code=503,
            detail="SCOUT_PASSWORD が未設定のためサービスを提供できません（管理者設定が必要です）",
        )
    if not password or not secrets.compare_digest(password.encode("utf-8"), SCOUT_PASSWORD.encode("utf-8")):
        raise HTTPException(status_code=401, detail="アクセスキー（パスワード）が正しくありません")


def header_key(raw: str) -> str:
    """ヘッダで届いたアクセスキーを元の文字列へ戻す。

    HTTP ヘッダは Latin-1 しか運べないので、画面は UTF-8 のバイト列として送ってくる。
    ASCII のキーはそのまま、日本語などを含むキーはここで UTF-8 として読み直す。
    """
    try:
        return raw.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return raw


def require_auth_header(x_scout_key: str = Header("")) -> None:
    """ヘッダ経由の認証 (GET 用)。

    クエリ文字列に載せるとアクセスログ (Cloud Logging の httpRequest.requestUrl) に
    平文で残るため、管理系 GET はヘッダのみ受け付ける。
    """
    require_auth(header_key(x_scout_key))


def _token_key() -> bytes:
    """トークン署名鍵。未設定時はアクセスキーから派生するが、用途を分離する。"""
    if SCOUT_TOKEN_SECRET:
        return SCOUT_TOKEN_SECRET.encode("utf-8")
    return sha256(b"area-spatial-scout/download-token/v1|" + SCOUT_PASSWORD.encode("utf-8")).digest()


def download_token(job_id: str) -> str:
    """ジョブ単位のダウンロード用トークン。リンクを踏むだけで開けるが推測はできない。"""
    return hmac.new(_token_key(), job_id.encode("utf-8"), sha256).hexdigest()[:32]


def token_is_valid(job_id: str, token: str) -> bool:
    return bool(token) and secrets.compare_digest(token.encode("utf-8"), download_token(job_id).encode("utf-8"))


def resolve_job_dir(job_id: str) -> Path:
    """job_id を検証し OUTPUTS_DIR 配下の実ディレクトリだけを返す。"""
    job_dir = STORE.job_dir(job_id)
    if job_dir is None:
        raise HTTPException(status_code=404, detail="ファイルが見つかりません")
    return job_dir


def new_job_id() -> str:
    return f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"


def remember_job(job_id: str, payload: dict) -> None:
    with JOBS_LOCK:
        JOBS[job_id] = payload
        JOBS.move_to_end(job_id)
        while len(JOBS) > MAX_TRACKED_JOBS:
            JOBS.popitem(last=False)


def job_state(job_id: str) -> dict | None:
    with JOBS_LOCK:
        state = JOBS.get(job_id)
        return dict(state) if state else None


# --------------------------------------------------------------------------
# 成果物ユーティリティ
# --------------------------------------------------------------------------
def create_report_zip(job_dir: Path, folder_name: str) -> Path:
    """
    成果物のみをZIP化する。job_dir 内で直接 make_archive すると生成中のZIP自身を
    再帰的に取り込んで膨張するため、job_dir の外で作ってから移動する。
    """
    zip_path = job_dir / f"{folder_name}_一括納品パック.zip"
    temp_zip = job_dir.parent / f"temp_{uuid.uuid4().hex[:8]}.zip"
    try:
        with zipfile.ZipFile(temp_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in sorted(job_dir.glob("*")):
                if f.is_file() and not f.name.endswith(".zip") and not f.name.startswith("."):
                    zf.write(f, arcname=f"{folder_name}/{f.name}")
        shutil.move(str(temp_zip), str(zip_path))
    except Exception:
        temp_zip.unlink(missing_ok=True)
        raise
    return zip_path


def cleanup_old_jobs(max_keep: int | None = None, protect: tuple[str, ...] = ()) -> None:
    """上限を超えた古いレポートを削除する (ピン留め・生成中・protect に挙げたものは残す)"""
    STORE.cleanup(max_keep, protect=protect)


def drive_configured() -> bool:
    return bool(os.environ.get("DRIVE_PARENT_FOLDER_ID", "").strip())


def deliver_to_drive(job_dir: Path, folder_name: str) -> tuple[str | None, str]:
    """共有ドライブへ納品する。(url, status) を返す。失敗は理由を残す。"""
    try:
        url = upload_report_directory(job_dir, folder_name)
        return url, "uploaded"
    except DriveUploadError as e:
        print(f"[Notice] 共有ドライブ納品に失敗: {e}")
        return None, f"failed: {e}"
    except Exception as e:  # 想定外も理由を残す (握り潰さない)
        traceback.print_exc()
        return None, f"failed: {type(e).__name__}: {e}"


# file_type -> (glob, 含んではいけない語, MIME, ブラウザ内で開くか)
_DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
ARTIFACTS: dict[str, tuple[str, tuple[str, ...], str, bool]] = {
    "map": ("*_plot_map.png", (), "image/png", True),
    "mobile_docx": ("*スマホ閲覧用*.docx", (), _DOCX_MIME, False),
    "pc_docx": ("*.docx", ("スマホ閲覧用", "area_scout_report"), _DOCX_MIME, False),
    "csv": ("*.csv", ("spots_ledger",), "text/csv; charset=utf-8", False),
    "zip": ("*.zip", (), "application/zip", False),
    "html": ("*.html", (), "text/html; charset=utf-8", True),
    "geojson": ("*.geojson", (), "application/geo+json", False),
    "kml": ("*.kml", (), "application/vnd.google-earth.kml+xml", False),
    "md": ("*.md", (), "text/markdown; charset=utf-8", False),
    "json": ("data.json", (), "application/json", False),
}


def _file_names(job_dir: Path) -> list[str]:
    """ジョブディレクトリ直下のファイル名 (1 回の一覧取得で済ませる。保管先がバケットでも遅くならない)"""
    try:
        with os.scandir(job_dir) as entries:
            return sorted(e.name for e in entries if not e.name.startswith(".") and e.is_file())
    except OSError:
        return []


def find_artifact(job_dir: Path, file_type: str, names: list[str] | None = None) -> Path | None:
    spec = ARTIFACTS.get(file_type)
    if spec is None:
        return None
    pattern, excluded, _mime, _inline = spec
    for name in _file_names(job_dir) if names is None else names:
        if fnmatchcase(name, pattern) and not any(word in name for word in excluded):
            return job_dir / name
    return None


def artifact_urls(job_id: str, job_dir: Path) -> dict:
    """実在する成果物だけの URL を返す (無いファイルへのリンクは出さない)"""
    token = download_token(job_id)
    names = _file_names(job_dir)
    urls = {
        f"{file_type}_url": f"/api/download/{job_id}/{file_type}?t={token}"
        for file_type in ARTIFACTS
        if find_artifact(job_dir, file_type, names) is not None
    }
    urls["share_url"] = f"/r/{job_id}?t={token}"
    return urls


# --------------------------------------------------------------------------
# 調査ジョブ
# --------------------------------------------------------------------------
class ScoutRequest(BaseModel):
    area: str
    theme: str
    count: int = 10
    password: str = ""


def validated_inputs(req: ScoutRequest) -> tuple[str, str, int]:
    area = req.area.strip()
    theme = req.theme.strip()
    count = min(max(req.count, 3), 20)
    if not area or not theme:
        raise HTTPException(status_code=400, detail="エリアとテーマを指定してください")
    if len(area) > MAX_INPUT_CHARS or len(theme) > MAX_INPUT_CHARS:
        raise HTTPException(status_code=400, detail=f"エリアとテーマは {MAX_INPUT_CHARS} 文字以内で指定してください")
    return area, theme, count


def run_scout_job(area: str, theme: str, count: int, job_id: str, progress=None) -> dict:
    """調査 → 成果物生成 → 保管 → ドライブ納品。結果の要約 (API 応答) を返す。

    調査が成立しなければ ResearchUnavailable をそのまま送出する。
    どの段階で失敗しても、途中まで作った成果物は残さない。
    """
    final_dir = OUTPUTS_DIR / job_id
    # 保管先に場所だけ先に作る (別インスタンスからも「生成中」と分かる)
    final_dir.mkdir(parents=True, exist_ok=True)
    staged = store.storage_mode() == "persistent"
    job_dir = WORK_DIR / job_id if staged else final_dir
    job_dir.mkdir(parents=True, exist_ok=True)
    t_start = datetime.now()
    created_at = datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    state = {
        "status": "running",
        "area": area,
        "theme": theme,
        "count": count,
        "stage": "search",
        "detail": "",
        "started_at": t_start.isoformat(timespec="seconds"),
    }
    remember_job(job_id, dict(state))

    def note(stage: str, detail: str = "") -> None:
        state.update({"stage": stage, "detail": detail})
        remember_job(job_id, dict(state))
        if progress is not None:
            try:
                progress(stage, detail)
            except Exception as e:
                print(f"[Warning] 進捗通知に失敗: {type(e).__name__}")

    try:
        # 1. 調査。失敗したら架空データで埋めず、そのまま失敗として返す。
        data = run_autonomous_research(area=area, theme=theme, count=count, output_dir=job_dir, progress=note)

        # 画面・注記で使うスポットの識別子。LLM が返す id は重複・欠落しうるので別に振る。
        for i, spot in enumerate(data.get("spots", []), start=1):
            if isinstance(spot, dict):
                spot["sid"] = f"s{i}"

        # 2. 成果物生成
        note("documents", "地図・Word・CSV・地図つきHTMLなどを作成しています")
        pack = generate_full_report_pack(data, job_dir)
        folder_name = pack["folder_name"]

        # 3. 構造化JSON保存 (地図生成で付与された緯度経度を含めるため成果物生成の後)
        #    写真の場所はファイル名だけにする (サーバー内の絶対パスを残さない。保管先が変わっても開ける)。
        for spot in data.get("spots", []):
            for photo in spot.get("photos") or [] if isinstance(spot, dict) else []:
                if isinstance(photo, dict) and photo.get("path"):
                    photo["path"] = Path(str(photo["path"])).name
        with open(job_dir / "data.json", "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

        # 4. ZIP
        note("package", "成果物をZIPにまとめています")
        create_report_zip(job_dir, folder_name)

        # 5. 共有ドライブ納品 (納品先が未設定なら試みない)
        if drive_configured():
            note("drive", "Google ドライブへアップロードしています")
            drive_url, drive_status = deliver_to_drive(job_dir, folder_name)
        else:
            drive_url, drive_status = None, "disabled"

        # 6. 保管先へ写す (中身をそのまま順に書くだけ)
        if staged:
            note("package", "保管先へ保存しています")
            shutil.copytree(job_dir, final_dir, dirs_exist_ok=True, copy_function=shutil.copyfile)

        elapsed = round((datetime.now() - t_start).total_seconds(), 2)

        # 7. 一覧・検索用の要約を保存 (これが書かれて初めて「完了したレポート」として扱う)
        summary = store.build_summary(
            job_id,
            data,
            {
                # 画面側で利用者の時刻に直せるよう、タイムゾーンつき (UTC) で残す
                "created_at": created_at,
                "folder_name": folder_name,
                "drive_url": drive_url,
                "drive_status": drive_status,
                "elapsed_seconds": elapsed,
                "requested_count": count,
                "app_version": app.version,
            },
        )
        STORE.save_summary(job_id, summary)
    except BaseException as e:
        shutil.rmtree(job_dir, ignore_errors=True)
        shutil.rmtree(final_dir, ignore_errors=True)
        failure = {"message": str(e) or type(e).__name__}
        if isinstance(e, ResearchUnavailable):
            failure["reasons"] = e.reasons[:5]
        state.update({"status": "failed", "error": failure})
        remember_job(job_id, dict(state))
        raise

    if staged:
        shutil.rmtree(job_dir, ignore_errors=True)
    cleanup_old_jobs(protect=(job_id,))

    print(f"[Scout] 生成完了: {elapsed:.2f}秒 (スポット {summary['spots_count']}件 / Drive {drive_status})")

    result = {
        "status": "success",
        "folder_name": folder_name,
        "drive_url": drive_url,
        "drive_status": drive_status,
        "job_id": job_id,
        "area": area,
        "theme": theme,
        "spots_count": summary["spots_count"],
        "requested_count": count,
        "sources_count": summary["sources_count"],
        "mapped_count": summary["mapped_count"],
        "area_verified_count": summary["area_verified_count"],
        "area_unverified_count": summary["area_unverified_count"],
        "area_excluded_count": summary["area_excluded_count"],
        "address_backfilled_count": summary["address_backfilled_count"],
        "grounding_status": summary["grounding_status"],
        "elapsed_seconds": elapsed,
        "storage": store.storage_mode(),
        **artifact_urls(job_id, final_dir),
    }
    state.update({"status": "completed", "stage": "done", "detail": "", "result": result})
    remember_job(job_id, dict(state))
    return result


def friendly_reasons(reasons: list[str]) -> list[str]:
    """失敗理由に、利用者が次に何をすればよいかの手がかりを添える"""
    hints = []
    joined = " ".join(reasons)
    if "429" in joined:
        hints.append("Gemini API の利用上限に達しています。しばらく待つか、翌日に再実行してください。")
    if "GEMINI_API_KEY" in joined:
        hints.append("サーバーに Gemini API キーが設定されていません（管理者設定が必要です）。")
    if "timed out" in joined or "TimeoutError" in joined:
        hints.append("検索に時間がかかりすぎました。件数を減らすか、時間をおいて再実行してください。")
    if "エリア一致 0件" in joined:
        hints.append("候補は見つかりましたが指定エリア内と確認できませんでした。エリア名を駅名や町名で具体的にしてみてください。")
    return hints


# --------------------------------------------------------------------------
# 画面・静的ファイル
# --------------------------------------------------------------------------
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

_INDEX_CACHE: dict[str, object] = {}
_INDEX_SOURCES = (
    BASE_DIR / "templates" / "index.html",
    STATIC_DIR / "app.js",
    STATIC_DIR / "app.css",
)


def render_index() -> HTMLResponse:
    """画面本体。資産の URL に版数を付け、デプロイ直後に古いキャッシュを掴ませない。"""
    # 更新時刻が変わったら作り直す (開発中の編集が再起動なしで反映される。本番では 1 回だけ)。
    stamp = tuple(path.stat().st_mtime_ns for path in _INDEX_SOURCES)
    if _INDEX_CACHE.get("stamp") != stamp:
        template = _INDEX_SOURCES[0].read_text(encoding="utf-8")
        # 資産の版は中身のハッシュにする。版数を上げ忘れた修正でも URL が変わり、
        # Service Worker やブラウザが古い JS/CSS を出し続けることがない。
        digest = sha256()
        for path in _INDEX_SOURCES[1:]:
            digest.update(path.read_bytes())
        _INDEX_CACHE["html"] = template.replace("__ASSET_VERSION__", digest.hexdigest()[:12]).replace(
            "__APP_VERSION__", app.version
        )
        _INDEX_CACHE["stamp"] = stamp
    return HTMLResponse(
        _INDEX_CACHE["html"],
        headers={"Cache-Control": "no-cache", "Content-Security-Policy": INDEX_CSP},
    )


@app.get("/")
async def get_index():
    """スマートフォン最適化 Web UI"""
    return render_index()


@app.get("/sw.js")
async def service_worker():
    # Service Worker はサイト全体を対象にするためルート直下から配信する
    return FileResponse(
        str(STATIC_DIR / "sw.js"),
        media_type="text/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/manifest.webmanifest")
@app.get("/manifest.json")
async def web_manifest():
    return FileResponse(str(STATIC_DIR / "manifest.webmanifest"), media_type="application/manifest+json")


@app.get("/health")
async def health_check():
    """Cloud Run 用ヘルスチェック (認証不要)"""
    return {
        "status": "ok",
        "service": "area-spatial-scout-cloud",
        "version": app.version,
        "auth_configured": bool(SCOUT_PASSWORD),
        "storage": store.storage_mode(),
    }


@app.get("/api/session", dependencies=[Depends(require_auth_header)])
def session_info():
    """アクセスキーの確認と、画面に出す運用状態"""
    return {
        "ok": True,
        "version": app.version,
        "storage": store.storage_mode(),
        "max_reports": store.default_max_reports(),
        "reports_count": len(STORE.list_summaries()),
        "drive_configured": drive_configured(),
        "stages": [{"key": k, "label": v} for k, v in STAGES],
    }


# --------------------------------------------------------------------------
# 調査の実行
# --------------------------------------------------------------------------
@app.post("/api/scout/instant")
def scout_instant_endpoint(req: ScoutRequest):
    """調査 → 成果物生成 → 保管 → 納品 を同期実行し、完了してから 1 回で応答する。"""
    require_auth(req.password)
    area, theme, count = validated_inputs(req)
    try:
        result = run_scout_job(area, theme, count, new_job_id())
    except ResearchUnavailable as e:
        raise HTTPException(
            status_code=502,
            detail={"message": str(e), "reasons": e.reasons[:5], "hints": friendly_reasons(e.reasons)},
        ) from e
    return JSONResponse(result)


@app.post("/api/scout/stream")
def scout_stream_endpoint(req: ScoutRequest):
    """調査を実行し、進捗を 1 行 1 JSON (NDJSON) で逐次返す。

    最初の行で job_id を返すので、通信が途中で切れても、完了後に
    /api/scout/jobs/{job_id} や履歴からレポートを開き直せる。
    調査そのものは応答とは別スレッドで走り、画面側が切断しても止めない。
    """
    require_auth(req.password)
    area, theme, count = validated_inputs(req)
    job_id = new_job_id()
    events: queue.Queue = queue.Queue()

    def worker():
        try:
            result = run_scout_job(
                area,
                theme,
                count,
                job_id,
                progress=lambda stage, detail="": events.put(
                    {"type": "stage", "stage": stage, "label": STAGE_LABELS.get(stage, stage), "detail": detail}
                ),
            )
            events.put({"type": "done", "result": result})
        except ResearchUnavailable as e:
            events.put(
                {
                    "type": "error",
                    "message": str(e),
                    "reasons": e.reasons[:5],
                    "hints": friendly_reasons(e.reasons),
                }
            )
        except Exception as e:
            traceback.print_exc()
            events.put(
                {
                    "type": "error",
                    "message": "レポートの生成中にエラーが発生しました",
                    "reasons": [f"{type(e).__name__}: {e}"[:300]],
                    "hints": [],
                }
            )
        finally:
            events.put(None)

    threading.Thread(target=worker, name=f"scout-{job_id}", daemon=True).start()

    def stream():
        yield json.dumps({"type": "start", "job_id": job_id, "area": area, "theme": theme}, ensure_ascii=False) + "\n"
        while True:
            try:
                event = events.get(timeout=STREAM_HEARTBEAT_SECONDS)
            except queue.Empty:
                # 無通信が続くと途中の中継やスマホ側が接続を切るため、定期的に 1 行流す
                yield '{"type": "ping"}\n'
                continue
            if event is None:
                break
            yield json.dumps(event, ensure_ascii=False) + "\n"

    return StreamingResponse(
        stream(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@app.get("/api/scout/jobs", dependencies=[Depends(require_auth_header)])
def list_scout_jobs():
    """管理・監視用: このインスタンスが扱った直近ジョブの一覧 (要アクセスキー)"""
    with JOBS_LOCK:
        return JSONResponse({k: dict(v) for k, v in JOBS.items()})


@app.get("/api/scout/jobs/{job_id}", dependencies=[Depends(require_auth_header)])
def scout_job_status(job_id: str, wait: float = Query(0.0, ge=0.0, le=STATUS_WAIT_MAX_SECONDS)):
    """ジョブの状態。wait 秒までは実行中のあいだ応答を保留する (通信が切れた画面の再接続用)。

    応答を保留しているあいだはリクエストが継続しているので、Cloud Run が
    CPU を絞らず、裏で走っている調査が進む。
    """
    if not JOB_ID_RE.match(job_id):
        raise HTTPException(status_code=404, detail="ジョブが見つかりません")
    deadline = time.monotonic() + wait
    while True:
        state = job_state(job_id)
        if state is None or state.get("status") != "running" or time.monotonic() >= deadline:
            break
        time.sleep(0.5)

    if state is not None and state.get("status") != "completed":
        return JSONResponse({"job_id": job_id, **state, "label": STAGE_LABELS.get(state.get("stage", ""), "")})

    # 完了済み、または別インスタンスが処理したジョブは保管先から確認する
    job_dir = STORE.job_dir(job_id)
    summary = STORE.get_summary(job_id)
    if job_dir is not None and summary is not None:
        return JSONResponse({"job_id": job_id, "status": "completed", "result": _result_from_summary(summary, job_dir)})
    if job_dir is not None:
        return JSONResponse({"job_id": job_id, "status": "running", "stage": "", "label": "", "detail": ""})
    return JSONResponse({"job_id": job_id, "status": "unknown"})


def _result_from_summary(summary: dict, job_dir: Path) -> dict:
    job_id = summary["job_id"]
    keys = (
        "folder_name", "drive_url", "drive_status", "area", "theme", "spots_count", "requested_count",
        "sources_count", "mapped_count", "area_verified_count", "area_unverified_count",
        "area_excluded_count", "address_backfilled_count", "grounding_status", "elapsed_seconds",
    )  # fmt: skip
    return {
        "status": "success",
        "job_id": job_id,
        **{k: summary.get(k) for k in keys},
        "storage": store.storage_mode(),
        **artifact_urls(job_id, job_dir),
    }


# --------------------------------------------------------------------------
# 履歴・検索・レポート詳細
# --------------------------------------------------------------------------
@app.get("/api/reports", dependencies=[Depends(require_auth_header)])
def list_reports(q: str = Query("", max_length=100), pinned: bool = False):
    """保管済みレポートの一覧 (新しい順)。q はエリア・テーマ・施設名の AND 検索。"""
    reports = STORE.search_reports(q, pinned_only=pinned)
    for report in reports:
        report["share_url"] = f"/r/{report['job_id']}?t={download_token(report['job_id'])}"
    return {
        "reports": reports,
        "total": len(reports),
        "storage": store.storage_mode(),
        "max_reports": store.default_max_reports(),
    }


@app.get("/api/spots", dependencies=[Depends(require_auth_header)])
def list_spots(q: str = Query("", max_length=100), fav: bool = False):
    """全レポートを横断したスポット検索。同じ施設は 1 件にまとめる。"""
    spots = STORE.search_spots(q, fav_only=fav)
    for spot in spots:
        spot["google_maps_url"] = exports.google_maps_url(spot)
    return {"spots": spots, "total": len(spots)}


_SPOT_FIELDS = (
    "sid", "name", "category", "rating", "reviews_count", "address", "nearest_station", "hours",
    "pricing", "key_topics", "popular_times", "area_match", "distance_km", "address_source",
)  # fmt: skip


def _public_spot(job_id: str, token: str, rank: int, spot: dict) -> dict:
    """画面へ返すスポット情報。サーバー内のパスは出さず、URL は http(s) だけを通す。"""
    out = {k: spot.get(k) for k in _SPOT_FIELDS if spot.get(k) not in (None, "", [], {})}
    out["rank"] = rank
    out["sid"] = spot.get("sid") or f"s{rank}"
    out["name"] = str(spot.get("name") or "")
    url = spot.get("url")
    out["url"] = url if isinstance(url, str) and url.startswith(("http://", "https://")) else ""
    mapped = exports.has_coords(spot)
    out["lat"] = float(spot["lat"]) if mapped else None
    out["lon"] = float(spot["lon"]) if mapped else None
    out["google_maps_url"] = exports.google_maps_url(spot)
    out["apple_maps_url"] = exports.apple_maps_url(spot)

    sources = spot.get("review_sources") if isinstance(spot.get("review_sources"), list) else []
    reviews = []
    for i, text in enumerate(spot.get("reviews") or []):
        if not str(text or "").strip():
            continue
        src = sources[i] if i < len(sources) else ""
        reviews.append({"text": str(text), "source": src if str(src).startswith(("http://", "https://")) else ""})
    out["reviews"] = reviews

    photos = []
    for photo in spot.get("photos") or []:
        name = Path(str(photo.get("path", ""))).name if isinstance(photo, dict) else ""
        if PHOTO_NAME_RE.match(name):
            # 掲載ページと画像の元 URL を出し、利用者が開いて確かめられるようにする (http(s) だけ)
            page = str(photo.get("page_url") or "")
            image = str(photo.get("source_url") or "")
            origin = str(photo.get("photo_source") or "")
            photos.append(
                {
                    "url": f"/api/download/{job_id}/photo?name={quote(name)}&t={token}",
                    "caption": str(photo.get("caption") or ""),
                    "page_url": page if page.startswith(("http://", "https://")) else "",
                    "image_url": image if image.startswith(("http://", "https://")) else "",
                    # 旧形式の "ogp" は公式サイトの代表画像
                    "origin": PHOTO_ORIGINS.get(origin, "other"),
                }
            )
    out["photos"] = photos
    return out


@app.get("/api/reports/{job_id}")
def get_report(job_id: str, t: str = Query(""), x_scout_key: str = Header("")):
    """レポートの全文。アクセスキー、またはそのレポート専用の共有トークンで開ける。"""
    if not SCOUT_PASSWORD:
        raise HTTPException(status_code=503, detail="SCOUT_PASSWORD が未設定のためサービスを提供できません")
    # 認証を先に確かめる。存在確認を先にすると、未認証でレポートの有無を言い当てられる。
    can_edit = bool(x_scout_key) and secrets.compare_digest(
        header_key(x_scout_key).encode("utf-8"), SCOUT_PASSWORD.encode("utf-8")
    )
    if not can_edit and not token_is_valid(job_id, t):
        raise HTTPException(status_code=403, detail="このレポートへのアクセス権がありません")

    job_dir = STORE.job_dir(job_id)
    summary = STORE.get_summary(job_id)
    data = STORE.load_data(job_id)
    if job_dir is None or summary is None or data is None:
        raise HTTPException(status_code=404, detail="レポートが見つかりません（保管期限を過ぎたか、削除されました）")

    token = download_token(job_id)
    meta = data.get("meta") or {}
    raw_spots = [s for s in data.get("spots") or [] if isinstance(s, dict)]
    return {
        "job": {k: v for k, v in summary.items() if k != "spots"},
        "meta": {
            "area": meta.get("area", ""),
            "theme": meta.get("theme", ""),
            "scouted_at": meta.get("scouted_at", ""),
            "summary_text": meta.get("summary_text", ""),
            "findings": [str(f) for f in meta.get("findings") or [] if f],
            "strategic_advice": meta.get("strategic_advice", ""),
            "grounding_status": meta.get("grounding_status", ""),
            "search_queries": [str(q) for q in meta.get("search_queries") or []][:12],
            "sources": [
                {"title": str(s.get("title") or s.get("uri")), "uri": s["uri"]}
                for s in meta.get("sources") or []
                if isinstance(s, dict) and str(s.get("uri", "")).startswith(("http://", "https://"))
            ][:40],
            "area_excluded": meta.get("area_excluded") or [],
            "area_match_radius_km": meta.get("area_match_radius_km"),
        },
        "spots": [_public_spot(job_id, token, rank, s) for rank, s in enumerate(raw_spots, start=1)],
        "routes": exports.build_route_urls(raw_spots),
        "urls": artifact_urls(job_id, job_dir),
        "annotations": STORE.get_annotations(job_id) if can_edit else {"pinned": False, "spots": {}},
        "can_edit": can_edit,
        "storage": store.storage_mode(),
    }


class SpotNote(BaseModel):
    fav: bool | None = None
    memo: str | None = None


class ReportPatch(BaseModel):
    pinned: bool | None = None
    spots: dict[str, SpotNote] | None = None


@app.patch("/api/reports/{job_id}", dependencies=[Depends(require_auth_header)])
def patch_report(job_id: str, patch: ReportPatch):
    """ピン留め・お気に入り・メモの更新"""
    spots = None
    if patch.spots:
        spots = {sid: note.model_dump(exclude_none=True) for sid, note in patch.spots.items()}
    try:
        annotations = STORE.update_annotations(job_id, pinned=patch.pinned, spots=spots)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail="レポートが見つかりません") from e
    return {"annotations": annotations}


@app.delete("/api/reports/{job_id}", dependencies=[Depends(require_auth_header)])
def delete_report(job_id: str):
    """レポートと成果物を保管先から削除する (Google ドライブへ納品済みの分は消さない)"""
    if STORE.get_summary(job_id) is None or not STORE.delete(job_id):
        raise HTTPException(status_code=404, detail="レポートが見つかりません")
    with JOBS_LOCK:
        JOBS.pop(job_id, None)
    return {"deleted": job_id}


# --------------------------------------------------------------------------
# 成果物の配信
# --------------------------------------------------------------------------
@app.get("/api/download/{job_id}/{file_type}")
async def download_file(job_id: str, file_type: str, t: str = Query(""), name: str = Query("")):
    """成果物の配信。job_id 単位の署名付きトークンを必須とする。"""
    if not SCOUT_PASSWORD:
        raise HTTPException(status_code=503, detail="SCOUT_PASSWORD が未設定のためサービスを提供できません")
    # トークン検証を先に行う。ディレクトリ解決を先にすると、404 と 403 の差で
    # 「そのジョブが存在するか」を未認証で言い当てられてしまう。
    if not token_is_valid(job_id, t):
        raise HTTPException(status_code=403, detail="このファイルへのアクセス権がありません")
    job_dir = resolve_job_dir(job_id)

    if file_type == "photo":
        # 写真は attach_photos が付けた名前だけを通す (任意のファイル名を受け付けない)
        if PHOTO_NAME_RE.match(name):
            photo = job_dir / name
            if photo.is_file():
                return FileResponse(
                    str(photo),
                    media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=86400"},
                )
        raise HTTPException(status_code=404, detail="対象ファイルが見つかりません")

    found = find_artifact(job_dir, file_type)
    if found is None:
        raise HTTPException(status_code=404, detail="対象ファイルが見つかりません")
    _pattern, _excluded, mime, inline = ARTIFACTS[file_type]
    headers = {"Content-Security-Policy": REPORT_HTML_CSP} if file_type == "html" else {}
    return FileResponse(
        str(found),
        media_type=mime,
        filename=found.name,
        content_disposition_type="inline" if inline else "attachment",
        headers=headers,
    )


if SCOUT_DEBUG_ENABLED:

    @app.get("/api/scout/debug", dependencies=[Depends(require_auth_header)])
    def scout_debug_endpoint(area: str = "銀座", theme: str = "鮨"):
        """各処理フェーズの所要時間を計測する診断用 (SCOUT_DEBUG_ENABLED=1 のときのみ)"""
        timings = {}
        t0 = time.time()
        job_id = new_job_id()
        job_dir = OUTPUTS_DIR / job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        timings["01_init"] = round(time.time() - t0, 3)

        t1 = time.time()
        data = run_autonomous_research(area=area, theme=theme, count=3, output_dir=job_dir)
        timings["02_research"] = round(time.time() - t1, 3)

        t2 = time.time()
        pack = generate_full_report_pack(data, job_dir)
        timings["03_report_pack"] = round(time.time() - t2, 3)

        t3 = time.time()
        create_report_zip(job_dir, pack["folder_name"])
        timings["04_zip"] = round(time.time() - t3, 3)

        # 診断用の成果物は履歴に残さない
        shutil.rmtree(job_dir, ignore_errors=True)
        timings["total_elapsed_seconds"] = round(time.time() - t0, 3)
        return JSONResponse({"status": "ok", "timings": timings, "spots_count": len(data.get("spots", []))})


@app.get("/{full_path:path}")
async def catch_all_fallback(full_path: str):
    """未登録URLはトップページを表示する。ただし API・静的ファイルのパスは 404 を隠さない。"""
    if full_path.startswith(("api/", "static/")):
        raise HTTPException(status_code=404, detail="そのAPIは存在しません")
    return render_index()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))
