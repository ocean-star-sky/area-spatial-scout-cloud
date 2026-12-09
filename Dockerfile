FROM python:3.11-slim

# 日本語フォント (Noto Sans CJK JP) と curl、タイムゾーン定義のインストール
RUN apt-get update && apt-get install -y --no-install-recommends \
    fonts-noto-cjk \
    curl \
    tzdata \
    && rm -rf /var/lib/apt/lists/*

# 調査日・ファイル名の日付を日本時間にする (既定の UTC だと朝 9 時まで前日の日付になる)
ENV TZ=Asia/Tokyo

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Cloud Run 標準の PORT 環境変数に対応
ENV PORT=8080
ENV PYTHONUNBUFFERED=1

EXPOSE 8080

CMD exec uvicorn app:app --host 0.0.0.0 --port ${PORT}
