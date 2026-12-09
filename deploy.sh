#!/bin/bash
set -euo pipefail

# ==============================================================================
# Area Spatial Scout - Google Cloud Run 自動デプロイスクリプト
#
# 秘密情報 (Gemini APIキー / アクセスキー) は Secret Manager に置き、
# Cloud Run には --set-secrets で渡す。平文の環境変数には入れない。
#
# 調査レポート (履歴・お気に入り・メモ) は Cloud Storage のバケットに保管する。
# Cloud Run のインスタンスは使い捨てなので、バケットが無いと再起動のたびに履歴が消える。
#
# 任意の環境変数:
#   PERSIST=0            バケットを使わず、従来どおり一時保管だけにする
#   DATA_BUCKET=<name>   保管に使うバケット名 (既定: <プロジェクトID>-area-scout-data)
#   SCOUT_MAX_REPORTS=n  保管する件数の上限 (既定: 500。ピン留めは対象外)
#   GEMINI_MODELS=a,b,c  試すモデルの順番 (既定はアプリ内の値)
#   PREVIEW=1            新しい版を「お試し用 URL」にだけ出す。いまの利用者には旧版を出し続ける。
#                        問題なければ、完了時に表示されるコマンドで切り替える。
# ==============================================================================

SERVICE_NAME="${SERVICE_NAME:-area-spatial-scout}"
REGION="${REGION:-asia-northeast1}"
SA_NAME="${SA_NAME:-area-spatial-scout}"
GEMINI_SECRET="${GEMINI_SECRET:-gemini-api-key}"
PASSWORD_SECRET="${PASSWORD_SECRET:-scout-password}"
TOKEN_SECRET="${TOKEN_SECRET:-scout-token-secret}"
OAUTH_SECRET="${OAUTH_SECRET:-gdrive-oauth}"
PERSIST="${PERSIST:-1}"
PREVIEW="${PREVIEW:-0}"
PREVIEW_TAG="${PREVIEW_TAG:-next}"
DATA_VOLUME="scout-data"
DATA_MOUNT="/data"

echo "=========================================================="
echo "🚀 Area Spatial Scout: Cloud Run へのデプロイを開始します"
echo "=========================================================="

if ! command -v gcloud &> /dev/null; then
    echo "❌ gcloud コマンドが見つかりません。Google Cloud Shell で実行してください。"
    exit 1
fi

PROJECT_ID=$(gcloud config get-value project 2>/dev/null || true)
if [ -z "$PROJECT_ID" ]; then
    echo "❌ GCP プロジェクトが未選択です。gcloud config set project <PROJECT_ID> を実行してください。"
    exit 1
fi
if [[ "$PROJECT_ID" =~ ^[0-9]+$ ]]; then
    PROJECT_ID=$(gcloud projects describe "$PROJECT_ID" --format="value(projectId)")
    gcloud config set project "$PROJECT_ID"
fi
SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"

echo "✅ プロジェクト: $PROJECT_ID / リージョン: $REGION"

echo "📦 必要な API を有効化しています..."
gcloud services enable \
    run.googleapis.com cloudbuild.googleapis.com drive.googleapis.com \
    secretmanager.googleapis.com artifactregistry.googleapis.com storage.googleapis.com \
    --project="$PROJECT_ID"

# ---------------------------------------------------------------- サービスアカウント
if ! gcloud iam service-accounts describe "$SA_EMAIL" --project="$PROJECT_ID" &>/dev/null; then
    echo "👤 サービスアカウントを作成します: $SA_EMAIL"
    gcloud iam service-accounts create "$SA_NAME" \
        --display-name="Area Spatial Scout" --project="$PROJECT_ID"
else
    echo "👤 既存のサービスアカウントを使用します: $SA_EMAIL"
fi

# ---------------------------------------------------------------- シークレット
ensure_secret() {
    local name="$1" value="$2"
    if ! gcloud secrets describe "$name" --project="$PROJECT_ID" &>/dev/null; then
        gcloud secrets create "$name" --replication-policy=automatic --project="$PROJECT_ID"
    fi
    if [ -n "$value" ]; then
        printf '%s' "$value" | gcloud secrets versions add "$name" --data-file=- --project="$PROJECT_ID" >/dev/null
        echo "🔐 $name を更新しました"
    fi
    if ! gcloud secrets versions describe latest --secret="$name" --project="$PROJECT_ID" &>/dev/null; then
        echo "❌ シークレット '$name' に値がありません。環境変数を設定して再実行してください。"
        exit 1
    fi
    gcloud secrets add-iam-policy-binding "$name" \
        --member="serviceAccount:${SA_EMAIL}" --role="roles/secretmanager.secretAccessor" \
        --project="$PROJECT_ID" >/dev/null
}

# Gemini APIキー: 環境変数があれば新バージョンを追加、無ければ既存を使う
if [ -z "${GEMINI_API_KEY:-}" ] && ! gcloud secrets describe "$GEMINI_SECRET" --project="$PROJECT_ID" &>/dev/null; then
    read -r -s -p "Gemini API キーを入力してください (https://aistudio.google.com/app/apikey): " GEMINI_API_KEY
    echo
fi
ensure_secret "$GEMINI_SECRET" "${GEMINI_API_KEY:-}"

# アクセスキー: 未設定かつ未作成なら自動生成して表示する (認証なし公開を避けるため必須)
if [ -z "${SCOUT_PASSWORD:-}" ] && ! gcloud secrets describe "$PASSWORD_SECRET" --project="$PROJECT_ID" &>/dev/null; then
    SCOUT_PASSWORD=$(python3 -c "import secrets; print(secrets.token_urlsafe(12))")
    echo "🔑 アクセスキーを自動生成しました: $SCOUT_PASSWORD"
    echo "   （スマホの「アクセスキー」欄に入力します。控えてください）"
fi
ensure_secret "$PASSWORD_SECRET" "${SCOUT_PASSWORD:-}"

# ダウンロードトークンの署名鍵: アクセスキーとは別の秘密を必ず持たせる
if [ -z "${SCOUT_TOKEN_SECRET:-}" ] && ! gcloud secrets describe "$TOKEN_SECRET" --project="$PROJECT_ID" &>/dev/null; then
    SCOUT_TOKEN_SECRET=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
    echo "🔐 ダウンロードトークン署名鍵を自動生成しました（表示しません）"
fi
ensure_secret "$TOKEN_SECRET" "${SCOUT_TOKEN_SECRET:-}"

# ---------------------------------------------------------------- Drive の OAuth 資格情報 (任意)
# サービスアカウントはマイドライブに保存容量を持たないため、マイドライブへ納品するには
# ユーザーの OAuth リフレッシュトークンが要る。GDRIVE_OAUTH_JSON があれば登録する。
DRIVE_OAUTH_ARG=""
if [ -n "${GDRIVE_OAUTH_JSON:-}" ]; then
    ensure_secret "$OAUTH_SECRET" "$GDRIVE_OAUTH_JSON"
    DRIVE_OAUTH_ARG=",GDRIVE_OAUTH_JSON=${OAUTH_SECRET}:latest"
elif gcloud secrets describe "$OAUTH_SECRET" --project="$PROJECT_ID" &>/dev/null; then
    ensure_secret "$OAUTH_SECRET" ""
    DRIVE_OAUTH_ARG=",GDRIVE_OAUTH_JSON=${OAUTH_SECRET}:latest"
    echo "🔐 既存の $OAUTH_SECRET を使用します"
fi

# ---------------------------------------------------------------- 納品先
DRIVE_PARENT_FOLDER_ID="${DRIVE_PARENT_FOLDER_ID:-}"
if [ -z "$DRIVE_PARENT_FOLDER_ID" ]; then
    EXISTING_FOLDER=$(gcloud run services describe "$SERVICE_NAME" --region="$REGION" --project="$PROJECT_ID" \
        --format='value(spec.template.spec.containers[0].env.filter("name:DRIVE_PARENT_FOLDER_ID").extract("value"))' 2>/dev/null || true)
    DRIVE_PARENT_FOLDER_ID="${EXISTING_FOLDER//[\[\]\']/}"
fi
if [ -z "$DRIVE_PARENT_FOLDER_ID" ]; then
    echo "ℹ️  DRIVE_PARENT_FOLDER_ID が未設定のため、Google ドライブ納品は無効で起動します"
    echo "   （成果物は ZIP / Word の直接ダウンロードで取得できます）"
fi

# ---------------------------------------------------------------- 保管先 (Cloud Storage)
# バケットを Cloud Run にボリュームとしてマウントし、アプリには SCOUT_DATA_DIR で場所を伝える。
# 公開アクセスは禁止し、読み書きできるのはこのサービスのサービスアカウントだけにする。
DATA_BUCKET="${DATA_BUCKET:-${PROJECT_ID//[:.]/-}-area-scout-data}"
VOLUME_ARGS=()
ENV_VARS="DRIVE_PARENT_FOLDER_ID=${DRIVE_PARENT_FOLDER_ID}"
STORAGE_NOTE="一時保管のみ（再起動で履歴が消えます）"
if [ "$PERSIST" != "0" ]; then
    BUCKET_READY=1
    if ! gcloud storage buckets describe "gs://${DATA_BUCKET}" --project="$PROJECT_ID" &>/dev/null; then
        echo "🗄️  保管用バケットを作成します: gs://${DATA_BUCKET} (${REGION})"
        if ! gcloud storage buckets create "gs://${DATA_BUCKET}" \
            --location="$REGION" --uniform-bucket-level-access --public-access-prevention \
            --project="$PROJECT_ID"; then
            BUCKET_READY=0
        fi
    else
        echo "🗄️  既存の保管用バケットを使用します: gs://${DATA_BUCKET}"
    fi
    if [ "$BUCKET_READY" = "1" ] && ! gcloud storage buckets add-iam-policy-binding "gs://${DATA_BUCKET}" \
        --member="serviceAccount:${SA_EMAIL}" --role="roles/storage.objectUser" \
        --project="$PROJECT_ID" >/dev/null; then
        BUCKET_READY=0
    fi
    if [ "$BUCKET_READY" = "1" ]; then
        # ボリュームのマウントには第 2 世代の実行環境が必要
        VOLUME_ARGS=(
            --execution-environment gen2
            --add-volume "name=${DATA_VOLUME},type=cloud-storage,bucket=${DATA_BUCKET}"
            --add-volume-mount "volume=${DATA_VOLUME},mount-path=${DATA_MOUNT}"
        )
        ENV_VARS="${ENV_VARS}@SCOUT_DATA_DIR=${DATA_MOUNT}/reports"
        STORAGE_NOTE="gs://${DATA_BUCKET}/reports に保管"
    else
        echo "⚠️  保管用バケットを用意できませんでした。今回は一時保管のみでデプロイします。"
        echo "   （バケット名が他で使われている場合は DATA_BUCKET=<別の名前> を指定して再実行してください）"
    fi
fi
if [ "${#VOLUME_ARGS[@]}" -eq 0 ]; then
    # 以前のデプロイでマウントしていたら外す (SCOUT_DATA_DIR を渡さないのにマウントだけ残さない)
    EXISTING_VOLUMES=$(gcloud run services describe "$SERVICE_NAME" --region="$REGION" --project="$PROJECT_ID" \
        --format='value(spec.template.spec.volumes)' 2>/dev/null || true)
    if [ -n "$EXISTING_VOLUMES" ]; then
        VOLUME_ARGS=(--clear-volume-mounts --clear-volumes)
    fi
fi
if [ -n "${SCOUT_MAX_REPORTS:-}" ]; then
    ENV_VARS="${ENV_VARS}@SCOUT_MAX_REPORTS=${SCOUT_MAX_REPORTS}"
fi
if [ -n "${GEMINI_MODELS:-}" ]; then
    ENV_VARS="${ENV_VARS}@GEMINI_MODELS=${GEMINI_MODELS}"
fi

# ---------------------------------------------------------------- 切り替え方
# PREVIEW=1 のときは新しい版に通信を流さず、タグ付きの URL でだけ開けるようにする。
TRAFFIC_ARGS=()
if [ "$PREVIEW" = "1" ]; then
    TRAFFIC_ARGS=(--no-traffic --tag "$PREVIEW_TAG")
    echo "🧪 お試しデプロイ: 新しい版は '${PREVIEW_TAG}' の URL でだけ開けます（いまの利用者には旧版のまま）"
fi

# ---------------------------------------------------------------- デプロイ
# 環境変数は値にカンマを含むもの (GEMINI_MODELS) があるため、区切りを @ にして渡す (gcloud topic escaping)。
echo "🚀 ビルドおよびデプロイを実行中..."
gcloud run deploy "$SERVICE_NAME" \
    --source . \
    --region "$REGION" \
    --platform managed \
    --allow-unauthenticated \
    --service-account "$SA_EMAIL" \
    --memory 2Gi \
    --cpu 1 \
    --timeout 600 \
    --min-instances 0 \
    --max-instances 10 \
    --concurrency 20 \
    --set-secrets "GEMINI_API_KEY=${GEMINI_SECRET}:latest,SCOUT_PASSWORD=${PASSWORD_SECRET}:latest,SCOUT_TOKEN_SECRET=${TOKEN_SECRET}:latest${DRIVE_OAUTH_ARG}" \
    --set-env-vars "^@^${ENV_VARS}" \
    ${VOLUME_ARGS[@]+"${VOLUME_ARGS[@]}"} \
    ${TRAFFIC_ARGS[@]+"${TRAFFIC_ARGS[@]}"} \
    --project "$PROJECT_ID"

SERVICE_URL=$(gcloud run services describe "$SERVICE_NAME" --platform managed --region "$REGION" \
    --format 'value(status.url)' --project "$PROJECT_ID")

CHECK_URL="$SERVICE_URL"
if [ "$PREVIEW" = "1" ]; then
    CHECK_URL=$(gcloud run services describe "$SERVICE_NAME" --platform managed --region "$REGION" \
        --format "value(status.traffic.filter(\"tag:${PREVIEW_TAG}\").extract(\"url\"))" --project "$PROJECT_ID" 2>/dev/null || true)
    CHECK_URL="${CHECK_URL//[\[\]\']/}"
fi

echo "=========================================================="
echo "🎉 デプロイ完了"
echo "🌐 URL: $SERVICE_URL"
if [ "$PREVIEW" = "1" ]; then
    echo "🧪 お試し用 URL: ${CHECK_URL:-（取得できませんでした。Cloud Run の画面の「リビジョン」で確認してください）}"
    echo "   確認できたら、次のコマンドで全員を新しい版へ切り替えます:"
    echo "     gcloud run services update-traffic $SERVICE_NAME --region $REGION --to-latest --project $PROJECT_ID"
    echo "   （切り替えるまで、以後の通常デプロイも旧版に通信が向いたままになります）"
fi
if [ -n "$CHECK_URL" ] && command -v curl &> /dev/null; then
    echo "🩺 稼働確認 (${CHECK_URL}/health):"
    echo "   $(curl -fsS -m 20 "${CHECK_URL}/health" 2>/dev/null || echo '⚠️ 応答がありません。Cloud Run のログを確認してください')"
    echo "   version が新しい版になっていること、保管を有効にした場合は storage が persistent であることを確認してください。"
fi
echo "👤 サービスアカウント: $SA_EMAIL"
echo "🗄️  レポートの保管: $STORAGE_NOTE"
echo "----------------------------------------------------------"
echo "📂 Google ドライブ納品を使う場合（初回のみ）:"
echo "   ■ マイドライブへ納品する（共有ドライブを作れない場合はこちら）"
echo "     OAuth ユーザー資格情報が必要です。サービスアカウントはマイドライブに"
echo "     保存容量を持たず、空フォルダしか作れません。"
echo "       GDRIVE_OAUTH_JSON='{\"client_id\":\"...\",\"client_secret\":\"...\",\"refresh_token\":\"...\"}' \\"
echo "       DRIVE_PARENT_FOLDER_ID=<フォルダID> ./deploy.sh"
echo "   ■ 共有ドライブへ納品する"
echo "     1. 共有ドライブ内に納品先フォルダを作る"
echo "     2. そのフォルダに $SA_EMAIL を『コンテンツ管理者』として追加"
echo "     3. DRIVE_PARENT_FOLDER_ID=<フォルダID> ./deploy.sh"
echo "=========================================================="
