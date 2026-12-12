#!/usr/bin/env python3
"""回帰テストが実際に効いているかを変異テストで実証する。

各ガードを1つずつ「修正前の壊れた状態」に戻し、対応するテストが RED になることを確認する。
RED にならない変異は『素通りテスト』なので失敗として報告する。
リポジトリ本体は触らず、毎回 mktemp のコピー上で実行する。
"""

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

# (名前, 対象ファイル, 置換前, 置換後, そのミューテーションを殺すはずのテスト)
MUTATIONS = [
    (
        "job_id の書式検証を撤去 (単独では 2段目のガードが残る=inert のはず)",
        "store.py",
        'JOB_ID_RE = re.compile(r"^[0-9]{8}_[0-9]{6}_[0-9a-f]{6}$")',
        'JOB_ID_RE = re.compile(r"^.*$")',
        "tests/test_security.py::test_encoded_parent_traversal_is_rejected",
        True,  # inert を許容 (多層防御)
    ),
    (
        "パスガードを両方撤去 (パストラバーサル完全復活)",
        "store.py",
        "        if not candidate.is_relative_to(self.base_dir.resolve()) or not candidate.is_dir():",
        "        if not candidate.is_dir():",
        "tests/test_security.py::test_encoded_parent_traversal_is_rejected",
    ),
    (
        "認証を無効化 (誰でも実行可)",
        "app.py",
        '    if not password or not secrets.compare_digest(password.encode("utf-8"), SCOUT_PASSWORD.encode("utf-8")):',
        "    if False:",
        "tests/test_security.py::test_jobs_listing_requires_password",
    ),
    (
        "ダウンロードトークン検証を撤去",
        "app.py",
        '    return bool(token) and secrets.compare_digest(token.encode("utf-8"), download_token(job_id).encode("utf-8"))',
        "    return True",
        "tests/test_security.py::test_download_requires_valid_token",
    ),
    (
        "SCOUT_PASSWORD 未設定でも通す (fail-open 化)",
        "app.py",
        '    if not SCOUT_PASSWORD:\n        raise HTTPException(\n            status_code=503,',
        '    if False:\n        raise HTTPException(\n            status_code=503,',
        "tests/test_security.py::test_fail_closed_when_password_unset",
    ),
    (
        "catch-all が API の 404 を隠す",
        "app.py",
        '    if full_path.startswith(("api/", "static/")):',
        "    if False:",
        "tests/test_security.py::test_unknown_api_path_returns_404_not_html",
    ),
    (
        "調査失敗を 200 の偽成功にすり替える",
        "app.py",
        "        raise HTTPException(\n            status_code=502,",
        "        raise HTTPException(\n            status_code=200,",
        "tests/test_no_fabrication.py::test_research_failure_is_not_reported_as_success",
    ),
    (
        "reviews_count を素通し (書式指定でクラッシュ)",
        "report_engine.py",
        '    digits = re.sub(r"[^0-9]", "", str(val or ""))\n    return int(digits) if digits else default',
        "    return val",
        "tests/test_report_engine.py::test_string_reviews_count_does_not_crash",
    ),
    (
        "廃止済みモデルを候補に戻す",
        "research_engine.py",
        '_BUILTIN_MODELS = ("gemini-flash-latest", "gemini-2.5-flash", "gemini-2.5-flash-lite")',
        '_BUILTIN_MODELS = ("gemini-1.5-flash", "gemini-2.0-flash")',
        "tests/test_research_engine.py::test_models_are_distinct_so_per_model_quota_can_fall_through",
    ),
    (
        "Google 検索グラウンディングを外す",
        "research_engine.py",
        '        "tools": [{"google_search": {}}],',
        "",
        "tests/test_research_engine.py::test_payload_enables_google_search_grounding",
    ),
    (
        "APIキーを平文 env でデプロイ",
        "deploy.sh",
        '    --set-secrets "GEMINI_API_KEY=${GEMINI_SECRET}:latest',
        '    --set-env-vars "DRIVE_PARENT_FOLDER_ID=x,GEMINI_API_KEY=${GEMINI_API_KEY}" \\\n    --set-secrets "SCOUT_PASSWORD=${PASSWORD_SECRET}:latest',
        "tests/test_deploy_hygiene.py::test_deploy_script_uses_secret_manager",
    ),
    (
        "ジオコーディング失敗時も地図に載せる (架空座標の復活)",
        "report_engine.py",
        "            if not geo:",
        "            if False:",
        "tests/test_report_engine.py::test_unresolvable_addresses_are_not_given_invented_coordinates",
    ),
    (
        "ファイル名サニタイズを撤去 (書き込み側 traversal)",
        "report_engine.py",
        '    text = _UNSAFE_FILENAME_RE.sub("_", text)',
        "    return text or default",
        "tests/test_report_engine.py::test_area_theme_cannot_escape_output_dir",
    ),
    (
        "LLM の id をそのままパスに使う",
        "research_engine.py",
        '    slug = re.sub(r"[^A-Za-z0-9_-]", "", str(raw or ""))[:40]',
        '    slug = str(raw or "")',
        "tests/test_research_engine.py::test_llm_supplied_id_cannot_escape_output_dir",
    ),
    (
        "SSRF ガードを撤去 (内部アドレスへ取得しに行く)",
        "research_engine.py",
        "    if not is_public_http_url(url):\n        print(f\"[Warning] 取得を許可しないURLのためスキップ",
        "    if False:\n        print(f\"[Warning] 取得を許可しないURLのためスキップ",
        "tests/test_research_engine.py",
    ),
    (
        "トークン鍵をアクセスキーそのものに戻す",
        "app.py",
        '    return sha256(b"area-spatial-scout/download-token/v1|" + SCOUT_PASSWORD.encode("utf-8")).digest()',
        '    return SCOUT_PASSWORD.encode("utf-8")',
        "tests/test_security.py::test_download_token_is_not_derived_from_password_directly",
    ),
    (
        "存在オラクル復活 (トークン検証より先にディレクトリ解決)",
        "app.py",
        "    if not token_is_valid(job_id, t):\n"
        '        raise HTTPException(status_code=403, detail="このファイルへのアクセス権がありません")\n'
        "    job_dir = resolve_job_dir(job_id)",
        "    job_dir = resolve_job_dir(job_id)\n"
        "    if not token_is_valid(job_id, t):\n"
        '        raise HTTPException(status_code=403, detail="このファイルへのアクセス権がありません")',
        "tests/test_security.py::test_job_existence_is_not_leaked_without_token",
    ),
    (
        "管理APIでクエリ文字列の資格情報も受理",
        "app.py",
        'def require_auth_header(x_scout_key: str = Header("")) -> None:',
        'def require_auth_header(x_scout_key: str = Header(""), password: str = Query("")) -> None:\n'
        "    if password:\n"
        "        return require_auth(password)",
        "tests/test_security.py::test_admin_key_is_not_accepted_in_query_string",
    ),
    (
        "コンテナイメージから秘密を除外しない",
        "__DELETE_FILE__:.dockerignore",
        "",
        "",
        "tests/test_deploy_hygiene.py::test_secrets_are_excluded_from_container_image",
    ),
    (
        "距離判定を素通しにする (別エリア混入の復活)",
        "research_engine.py",
        '        if distance <= radius_km:\n            s["lat"], s["lon"] = coord\n            s["area_match"] = "proximity"',
        '        if True:\n            s["lat"], s["lon"] = coord\n            s["area_match"] = "proximity"',
        "tests/test_area_match.py::test_far_away_spots_are_excluded",
    ),
    (
        "エリア判定の半径を実質無制限にする",
        "research_engine.py",
        'AREA_MATCH_RADIUS_KM = float(os.environ.get("AREA_MATCH_RADIUS_KM", "3.0"))',
        'AREA_MATCH_RADIUS_KM = float(os.environ.get("AREA_MATCH_RADIUS_KM", "9999.0"))',
        "tests/test_area_match.py::test_far_away_spots_are_excluded",
    ),
    (
        "住所不明のスポットを黙って落とす",
        "research_engine.py",
        '            s["area_match"] = "unverified"\n            kept.append(s)',
        '            s["area_match"] = "unverified"\n            dropped.append(s)',
        "tests/test_area_match.py::test_spots_without_address_are_kept_but_flagged",
    ),
    (
        "エリア名だけを基準座標に使う (全国の同名地点を掴む)",
        "research_engine.py",
        "    anchors: list[tuple[dict, list[tuple[float, float]]]] = []",
        "    anchors: list[tuple[dict, list[tuple[float, float]]]] = [({}, c) for c in [geocode_candidates(area)] if c]",
        "tests/test_area_match.py::test_area_name_alone_is_never_geocoded",
    ),
    (
        "住所補完で既存の住所を上書きする",
        "research_engine.py",
        'if not spot or not address or (spot.get("address") or "").strip():',
        "if not spot or not address:",
        "tests/test_address_backfill.py::test_duplicate_rows_do_not_overwrite_the_first_answer",
    ),
    (
        "住所補完の失敗を致命的にする (調査本体を巻き込む)",
        "research_engine.py",
        '            print(f"[Address Backfill] {model} で失敗: {type(e).__name__}")\n            continue',
        "            raise",
        "tests/test_address_backfill.py::test_api_failure_is_not_fatal",
    ),
    (
        "入力していない施設名の回答も取り込む",
        "research_engine.py",
        "    by_name = {_normalize_name(s[\"name\"]): s for s in targets}",
        '    by_name = {}\n    for _s in targets:\n        by_name[_normalize_name(_s["name"])] = _s\n    by_name = type("D", (dict,), {"get": lambda self, k, d=None: next(iter(targets), d)})(by_name)',
        "tests/test_address_backfill.py::test_unknown_names_in_response_are_ignored",
    ),
    (
        "住所補完をエリア判定の後ろへ動かす",
        "research_engine.py",
        "    backfilled = backfill_addresses(by_genre, area, theme, key, models)\n"
        '    _notify(progress, "area", f"候補 {len(by_genre)} 件の所在地を照合しています")\n'
        "    in_area, out_of_area = verify_area_match(by_genre, area)",
        "    in_area, out_of_area = verify_area_match(by_genre, area)\n"
        "    backfilled = backfill_addresses(by_genre, area, theme, key, models)",
        "tests/test_address_backfill.py::test_backfill_runs_before_area_verification",
    ),
    (
        "アップロード0件でも空フォルダを残す (旧版の汚染が復活)",
        "drive_uploader.py",
        "        _delete_folder_quietly(service, folder_id)\n        raise DriveUploadError",
        "        raise DriveUploadError",
        "tests/test_drive_uploader.py::test_empty_directory_does_not_leave_a_folder",
    ),
    (
        "OAuth より サービスアカウントを優先する",
        "drive_uploader.py",
        'return "oauth_user" if os.environ.get("GDRIVE_OAUTH_JSON", "").strip() else "service_account"',
        'return "service_account"',
        "tests/test_drive_uploader.py::test_oauth_credentials_are_preferred_over_service_account",
    ),
    (
        "自己展開デプロイスクリプトを復活",
        "__NEW_FILE__:update_and_deploy.sh",
        "",
        # 検出対象の文字列を分割して組み立てる。このファイル自身も
        # tests/test_deploy_hygiene.py の走査対象なので、リテラルで書くと
        # 「ハーネスが自分の検査に引っかかる」だけで実態の検出にならない。
        "#!/bin/bash\nb64 = '" + "H4s" + "I" + "A" * 220 + "'\nt." + "extract" + "all('.')\n",
        "tests/test_deploy_hygiene.py",
    ),
    (
        "検索が走らなかった応答も即採用する (裏取り無しの素通り復活)",
        "research_engine.py",
        "        if not cand_queries:",
        "        if False:",
        "tests/test_research_engine.py::test_grounded_response_wins_over_an_earlier_ungrounded_one",
    ),
    (
        "未グラウンディングでもクチコミを載せる",
        "research_engine.py",
        '    if grounded:\n        unsourced_dropped = sum(',
        '    if True:\n        unsourced_dropped = sum(',
        "tests/test_no_fabrication.py::test_ungrounded_response_carries_no_reviews",
    ),
    (
        "空の応答の理由をログに残さない",
        "research_engine.py",
        "            print(f\"[Warning] モデル '{model}' の応答テキストが空です ({detail})\")\n",
        "",
        "tests/test_empty_response_log.py",
    ),
    (
        "空の応答の finishReason を記録しない",
        "research_engine.py",
        "        items.append(f\"finishReason={cand.get('finishReason', '?')}\")\n",
        "",
        "tests/test_empty_response_log.py",
    ),
    (
        "掲載終了ページ (soft 404) の出典を残す",
        "research_engine.py",
        "    if any(phrase in folded for phrase in _GONE_PHRASES):\n        return False,",
        "    if False:\n        return False,",
        "tests/test_source_check.py",
    ),
    (
        "外した出典の URL をログに残さない",
        "research_engine.py",
        "        print(f\"[Source Check] 外した出典: {line}\")\n",
        "        pass\n",
        "tests/test_source_check.py",
    ),
    (
        "数字と記号だけの語 (91° など) を施設名の手がかりにする",
        "research_engine.py",
        "    keys = [k for k in keys if sum(unicodedata.category(c).startswith(\"L\") for c in k) >= 2]\n",
        "",
        "tests/test_source_check.py",
    ),
    (
        "検索結果の URL を出典として残す",
        "research_engine.py",
        "        if is_search_result_url(url):\n            return url, \"search\"\n",
        "",
        "tests/test_source_check.py::test_search_result_source_is_rejected_without_opening_it",
    ),
    (
        "空の応答を再試行しない",
        "research_engine.py",
        "                queue.append(model)\n                print(f\"[Research Engine] '{model}' は空の応答だったため後で再試行します\")",
        "                print(f\"[Research Engine] '{model}' は空の応答だったため後で再試行します\")",
        "tests/test_empty_response_log.py::test_empty_response_is_retried_once_and_the_retry_is_used",
    ),
    (
        "出典ページを確かめない",
        "research_engine.py",
        "        sources_rejected = verify_review_sources(data[\"spots\"])",
        "        sources_rejected = 0",
        "tests/test_source_check.py::test_research_drops_reviews_whose_source_does_not_hold_up",
    ),
    (
        "存在しないページ (404) の出典を残す",
        "research_engine.py",
        "    if status in (404, 410):\n        return False, \"存在しないページ\"",
        "    if status in (404, 410):\n        return True, \"存在しないページ\"",
        "tests/test_source_check.py",
    ),
    (
        "施設名が無いページ (別の施設) の出典を残す",
        "research_engine.py",
        "    return False, \"施設名がページにない (別の施設の可能性)\"",
        "    return True, \"施設名がページにない (別の施設の可能性)\"",
        "tests/test_source_check.py",
    ),
    (
        "画像 URL の出典を残す",
        "research_engine.py",
        "        return False, \"画像 (ページではない)\"",
        "        return True, \"画像 (ページではない)\"",
        "tests/test_source_check.py",
    ),
    (
        "取得を許可しない URL (内部アドレス・存在しないドメイン) も開く",
        "research_engine.py",
        "        if not is_public_http_url(url):\n            return url, None\n",
        "",
        "tests/test_source_check.py",
    ),
    (
        "windows-31j のページを読み違える",
        "research_engine.py",
        "    charset = _CHARSET_ALIASES.get(charset.strip().lower(), charset.strip())\n",
        "",
        "tests/test_source_check.py",
    ),
    (
        "出典の転送用 URL を置き換えない",
        "research_engine.py",
        "        sources_resolved = resolve_source_urls(data[\"spots\"], sources)",
        "        sources_resolved = 0",
        "tests/test_source_redirects.py::test_research_result_carries_resolved_sources",
    ),
    (
        "転送用ホスト以外の URL にも問い合わせる",
        "research_engine.py",
        "    if not isinstance(url, str) or not url.startswith(GROUNDING_REDIRECT_PREFIX):\n        return url",
        "    if not isinstance(url, str):\n        return url",
        "tests/test_source_redirects.py::test_other_urls_are_left_alone_without_any_request",
    ),
    (
        "http(s) 以外の転送先も採る",
        "research_engine.py",
        "    if 300 <= int(status or 0) < 400 and location.lower().startswith((\"http://\", \"https://\")):",
        "    if 300 <= int(status or 0) < 400 and location:",
        "tests/test_source_redirects.py",
    ),
    (
        "1 回目の応答の出典なしクチコミを外さない",
        "research_engine.py",
        "        unsourced_dropped = sum(drop_unsourced_reviews(s) for s in data[\"spots\"])",
        "        unsourced_dropped = 0",
        "tests/test_research_engine.py::test_grounded_reviews_without_a_source_are_not_kept",
    ),
    (
        "画面で出典なしの記述も口コミとして数える",
        "static/app.js",
        "const sourcedReviews = (spot) => (spot.reviews || []).filter((r) => isHttp(r.source));",
        "const sourcedReviews = (spot) => (spot.reviews || []);",
        "tests/test_reports_api.py",
    ),
    (
        "出典の無いクチコミも採る (件数合わせの創作が通る)",
        "research_engine.py",
        '        if not body or not source.startswith("http"):',
        "        if not body:",
        "tests/test_no_fabrication.py::test_reviews_without_a_source_are_not_merged",
    ),
    (
        "クチコミ補完で既存の声を捨てて置き換える",
        "research_engine.py",
        "    normalize_spot_reviews(spot)\n    texts = spot[\"reviews\"]\n    sources = spot[\"review_sources\"]",
        "    normalize_spot_reviews(spot)\n    texts = spot[\"reviews\"]\n    del texts[:]\n    sources = spot[\"review_sources\"]\n    del sources[:]",
        "tests/test_review_backfill.py::test_existing_reviews_are_kept_and_duplicates_are_skipped",
    ),
    (
        "クチコミの重複判定を撤去 (同じ声で枠を埋める)",
        "research_engine.py",
        "        if key in seen:\n            continue",
        "        if False:\n            continue",
        "tests/test_review_backfill.py::test_existing_reviews_are_kept_and_duplicates_are_skipped",
    ),
    (
        "公式サイトの OGP 画像を使わない (写真ゼロの状態へ巻き戻し)",
        "research_engine.py",
        '            found = page_image_urls(page, inline=(origin == "official"))',
        "            found = []",
        "tests/test_research_engine.py::test_og_image_is_used_when_the_response_has_no_photo_urls",
    ),
    (
        "OGP 画像URLを検証せず取得する (外部ページ由来の SSRF)",
        "research_engine.py",
        "        candidate = urllib.parse.urljoin(final_url, html.unescape(found[key]))\n        if is_public_http_url(candidate):",
        "        candidate = urllib.parse.urljoin(final_url, html.unescape(found[key]))\n        if True:",
        "tests/test_research_engine.py::test_og_image_pointing_at_an_internal_address_is_rejected",
    ),
    (
        "OGP 取得前の URL 検証を撤去 (file:// や内部アドレスを開く)",
        "research_engine.py",
        "    if not page_url or not is_public_http_url(page_url):\n        return None",
        "    if not page_url:\n        return None",
        "tests/test_research_engine.py::test_og_fetch_is_skipped_for_urls_we_must_not_open",
    ),
    (
        "JSON を読めない応答で即座に落ちる (候補モデルを残したまま 502)",
        "research_engine.py",
        "            continue\n\n        if not isinstance(cand_data, dict) or not isinstance(cand_data.get(\"spots\"), list):",
        "            raise ResearchUnavailable(\"調査結果の解析に失敗しました\", reasons)\n\n        if not isinstance(cand_data, dict) or not isinstance(cand_data.get(\"spots\"), list):",
        "tests/test_research_engine.py::test_unparsable_response_falls_through_to_the_next_model",
    ),
    (
        "間欠的な不良応答の再試行を撤去",
        "research_engine.py",
        "            if retry_budget > 0 and model not in retried:\n                retried.add(model)\n                retry_budget -= 1\n                queue.append(model)\n                print(f\"[Research Engine] '{model}' は間欠的な",
        "            if False:\n                retried.add(model)\n                retry_budget -= 1\n                queue.append(model)\n                print(f\"[Research Engine] '{model}' は間欠的な",
        "tests/test_research_engine.py::test_a_model_that_returned_prose_is_retried_once",
    ),
    (
        "再試行の上限を外す (1ジョブで無料枠を食い潰す)",
        "research_engine.py",
        'PARSE_RETRY_BUDGET = int(os.environ.get("PARSE_RETRY_BUDGET", "1"))',
        'PARSE_RETRY_BUDGET = int(os.environ.get("PARSE_RETRY_BUDGET", "99"))',
        "tests/test_research_engine.py::test_parse_retries_are_capped",
    ),
    (
        "spots が無い応答も採用する",
        "research_engine.py",
        '        if not isinstance(cand_data, dict) or not isinstance(cand_data.get("spots"), list):',
        "        if False:",
        "tests/test_research_engine.py::test_response_without_a_spots_list_falls_through",
    ),
    (
        "パース失敗の理由から finishReason を落とす (次の切り分けができない)",
        "research_engine.py",
        'reasons.append(f"{model}: JSONパース失敗: {parse_err} (finishReason={finish})")',
        'reasons.append(f"{model}: JSONパース失敗")',
        "tests/test_research_engine.py::test_unparsable_failure_reasons_name_the_model_and_finish_reason",
    ),
    (
        "プロンプトから前置き禁止を外す",
        "research_engine.py",
        "   応答の最初の文字から ```json で始めること。調査の経過・前置き・要約文・謝辞を",
        "   なるべく簡潔に書くこと。",
        "tests/test_research_engine.py::test_prompt_forbids_a_prose_preamble",
    ),
    # ---------------------------------------------------------------- v4: 保管・共有・出力
    (
        "共有リンクにメモと★を出す (閲覧専用リンクから私的なメモが漏れる)",
        "app.py",
        '        "annotations": STORE.get_annotations(job_id) if can_edit else {"pinned": False, "spots": {}},',
        '        "annotations": STORE.get_annotations(job_id),',
        "tests/test_reports_api.py::test_share_token_is_read_only_and_hides_private_notes",
    ),
    (
        "レポート表示の認証を撤去 (鍵もトークンも無しで読める)",
        "app.py",
        "    if not can_edit and not token_is_valid(job_id, t):",
        "    if False:",
        "tests/test_reports_api.py::test_report_access_is_checked_before_existence",
    ),
    (
        "ピン留め・メモの更新を鍵なしで受け付ける",
        "app.py",
        '@app.patch("/api/reports/{job_id}", dependencies=[Depends(require_auth_header)])',
        '@app.patch("/api/reports/{job_id}")',
        "tests/test_reports_api.py::test_new_endpoints_require_the_access_key_in_a_header",
    ),
    (
        "レポート削除を鍵なしで受け付ける",
        "app.py",
        '@app.delete("/api/reports/{job_id}", dependencies=[Depends(require_auth_header)])',
        '@app.delete("/api/reports/{job_id}")',
        "tests/test_reports_api.py::test_new_endpoints_require_the_access_key_in_a_header",
    ),
    (
        "HTML レポートを自サイトの権限で開かせる (保存済みアクセスキーを読める)",
        "app.py",
        '    headers = {"Content-Security-Policy": REPORT_HTML_CSP} if file_type == "html" else {}',
        "    headers = {}",
        "tests/test_reports_api.py::test_html_report_is_served_sandboxed",
    ),
    (
        "写真の配信で任意のファイル名を通す (data.json や要約を写真として配る)",
        "app.py",
        "        if PHOTO_NAME_RE.match(name):\n            photo = job_dir / name",
        "        if True:\n            photo = job_dir / name",
        "tests/test_reports_api.py::test_photo_download_only_accepts_generated_names",
    ),
    (
        "失敗した調査の場所を保管先に残す",
        "app.py",
        "        shutil.rmtree(final_dir, ignore_errors=True)\n",
        "",
        "tests/test_reports_api.py::test_persistent_storage_failure_leaves_nothing_in_either_place",
    ),
    (
        "成果物を保管先へ直接書く (作業場所を使わない)",
        "app.py",
        '    staged = store.storage_mode() == "persistent"',
        "    staged = False",
        "tests/test_reports_api.py::test_persistent_storage_builds_locally_then_publishes",
    ),
    (
        "ピン留めしたレポートも上限超過で消す",
        "store.py",
        "            removable = [j for j in completed if j not in pinned and j not in protected]",
        "            removable = [j for j in completed if j not in protected]",
        "tests/test_store.py::test_cleanup_keeps_pinned_reports_beyond_the_limit",
    ),
    (
        "生成中のレポートを掃除で消す",
        "store.py",
        "                if age > INCOMPLETE_GRACE_SECONDS and job_id not in protected:",
        "                if True:",
        "tests/test_store.py::test_cleanup_leaves_reports_that_are_still_being_generated",
    ),
    (
        "作ったばかりのレポートを掃除から守らない",
        "store.py",
        "        protected = set(protect)",
        "        protected = set()",
        "tests/test_store.py::test_cleanup_never_removes_the_report_that_was_just_created",
    ),
    (
        "存在しないスポットにも注記を付けられる",
        "store.py",
        "                    if sid not in known_sids or not isinstance(patch, dict):",
        "                    if not isinstance(patch, dict):",
        "tests/test_store.py::test_annotations_ignore_unknown_spots_and_cap_memo_length",
    ),
    (
        "位置を確認していない施設の座標を一覧に出す",
        "store.py",
        '        "lat": spot.get("lat") if spot.get("geocoded") else None,',
        '        "lat": spot.get("lat"),',
        "tests/test_store.py::test_summary_never_exposes_coordinates_of_ungeocoded_spots",
    ),
    (
        "検索でカタカナとひらがなを区別する",
        "store.py",
        '.casefold().translate(_KATAKANA_TO_HIRAGANA)',
        ".casefold()",
        "tests/test_store.py::test_fold_absorbs_spelling_variation",
    ),
    (
        "位置を確認していない施設を GeoJSON に載せる",
        "exports.py",
        "        if not has_coords(spot):\n            continue\n        features.append(",
        "        features.append(",
        "tests/test_exports.py::test_geojson_only_contains_geocoded_spots_in_lon_lat_order",
    ),
    (
        "単体 HTML で調査結果の < を素通しする (スクリプトから抜け出せる)",
        "exports.py",
        '        .replace("<", "\\\\u003c")\n',
        "",
        "tests/test_exports.py::test_standalone_html_embeds_data_without_letting_it_escape_the_script",
    ),
    (
        "http(s) 以外の URL も出力に載せる (javascript: リンク)",
        "exports.py",
        '    return isinstance(url, str) and url.startswith(("http://", "https://"))',
        "    return isinstance(url, str)",
        "tests/test_exports.py::test_non_http_urls_are_dropped_from_exports",
    ),
    (
        "基準の住所で検索結果の先頭候補をそのまま使う (宮城県の新橋を掴む)",
        "research_engine.py",
        "            coord, distance = _nearest(cands, seed)",
        "            coord, distance = cands[0], haversine_km(seed, cands[0])",
        "tests/test_area_match.py::test_prefectureless_anchor_does_not_shift_the_reference",
    ),
    (
        "基準を多数決で決めず、最初の住所の先頭候補にする",
        "research_engine.py",
        "            if score > seed_score:",
        "            if seed is None:",
        "tests/test_area_match.py::test_prefectureless_anchor_does_not_shift_the_reference",
    ),
    (
        "同名の別地点しか無い住所にも位置を付ける",
        "research_engine.py",
        '                s["position_unconfirmed"] = True',
        '                s["lat"], s["lon"] = coord',
        "tests/test_area_match.py::test_anchor_with_only_far_candidates_is_kept_without_a_position",
    ),
    (
        "周辺スポットの判定で先頭候補だけを見る",
        "research_engine.py",
        "        coord, distance = _nearest(geocode_candidates(addr) if addr else [], ref)",
        "        coord, distance = _nearest((geocode_candidates(addr) if addr else [])[:1], ref)",
        "tests/test_area_match.py::test_ambiguous_nearby_address_uses_the_candidate_near_the_area",
    ),
    (
        "市区町村の代表点を施設の位置として使う",
        "geocoding.py",
        "        if is_coarse_match(title) or coord in found:",
        "        if coord in found:",
        "tests/test_geocoding.py::test_municipality_fallback_is_not_used_as_a_position",
    ),
    (
        "地図で位置未確定の住所を引き直す",
        "report_engine.py",
        'geo = geocode_address(addr) if addr and not s.get("position_unconfirmed") else None',
        "geo = geocode_address(addr) if addr else None",
        "tests/test_report_engine.py::test_map_does_not_regeocode_positions_the_area_check_rejected",
    ),
    (
        "地図の縮尺を下げない (遠いスポットが地図の外に出る)",
        "report_engine.py",
        "        if fits or zoom <= MAP_MIN_ZOOM:",
        "        if True:",
        "tests/test_report_engine.py::test_map_zooms_out_to_cover_spots_far_apart",
    ),
    (
        "地図キャンバスの上限を撤去 (メモリ不足の再発)",
        "report_engine.py",
        "    tile_x_end = min(tile_x_end, tile_x_start + MAP_MAX_TILES - 1)",
        "    tile_x_end = tile_x_end",
        "tests/test_report_engine.py::test_map_canvas_has_a_hard_size_limit",
    ),
    (
        "小さな画像 (アイコン・ロゴ) も写真として引き伸ばす",
        "research_engine.py",
        "            if w < PHOTO_MIN_WIDTH or h < PHOTO_MIN_HEIGHT:",
        "            if False:",
        "tests/test_photos.py::test_small_images_are_not_stretched_into_photos",
    ),
    (
        "文字だけのバナーやロゴの図柄も写真にする",
        "research_engine.py",
        "            if colors < PHOTO_MIN_COLORS:",
        "            if False:",
        "tests/test_photos.py::test_flat_graphics_are_not_used_as_photos",
    ),
    (
        "画像の大きさの上限を撤去",
        "research_engine.py",
        "        if len(body) > PHOTO_MAX_BYTES:",
        "        if False:",
        "tests/test_photos.py::test_oversized_downloads_are_rejected",
    ),
    (
        "本文の画像 URL を検証せず取得する (外部ページ由来の SSRF)",
        "research_engine.py",
        "                if is_public_http_url(candidate) and is_photo_like_url(candidate) and candidate not in urls:",
        "                if is_photo_like_url(candidate) and candidate not in urls:",
        "tests/test_photos.py::test_body_images_pointing_at_internal_addresses_are_rejected",
    ),
    (
        "ロゴ・アイコンの画像を除かない",
        "research_engine.py",
        "    return not _NON_PHOTO_RE.search(path)",
        "    return True",
        "tests/test_photos.py::test_official_page_images_include_body_images_after_the_og_image",
    ),
    (
        "口コミサイト共通の代表画像を施設の写真にする",
        "research_engine.py",
        '            if origin == "review_source" and _GENERIC_OG_RE.search(urllib.parse.urlparse(url).path):',
        "            if False:",
        "tests/test_photos.py::test_site_wide_og_images_of_review_sites_are_skipped",
    ),
    (
        "公式サイトの URL が無い施設では写真を探さない (口コミの出典ページを使わない)",
        "research_engine.py",
        '            pages.append((src, "review_source"))',
        "            pass",
        "tests/test_photos.py::test_review_source_page_is_used_when_there_is_no_official_site",
    ),
    (
        "検索結果の URL も写真探しで開く",
        "research_engine.py",
        "        if has_review_source(src) and not is_search_result_url(src) and all(src != u for u, _ in pages):",
        "        if has_review_source(src) and all(src != u for u, _ in pages):",
        "tests/test_photos.py::test_search_result_urls_are_not_opened_for_photos",
    ),
    (
        "写真の枚数上限を無視して取り続ける",
        "research_engine.py",
        "        if len(photos) >= PHOTOS_PER_SPOT or len(tried) >= PHOTO_TRY_LIMIT:",
        "        if len(tried) >= PHOTO_TRY_LIMIT:",
        "tests/test_photos.py::test_official_site_comes_first_and_review_pages_are_opened_only_when_needed",
    ),
    (
        "同じ画像の別サイズを別の写真として数える",
        "research_engine.py",
        "        if digest in digests:",
        "        if False:",
        "tests/test_photos.py::test_failed_and_duplicate_images_do_not_count",
    ),
    (
        "写真の掲載ページに http(s) 以外のリンクを返す",
        "app.py",
        '                    "page_url": page if page.startswith(("http://", "https://")) else "",',
        '                    "page_url": page,',
        "tests/test_reports_api.py::test_photos_carry_their_source_page_and_origin",
    ),
    (
        "確かめられないページも公式サイトにする",
        "research_engine.py",
        '        return url if ok and why == "施設名を確認" else ""',
        '        return url if ok else ""',
        "tests/test_official_url.py::test_candidate_is_adopted_only_when_the_page_names_the_facility",
    ),
    (
        "口コミサイト・予約サイトも公式サイトにする",
        "research_engine.py",
        "        if is_search_result_url(url) or not is_official_site_candidate(url) or not is_public_http_url(url):",
        "        if is_search_result_url(url) or not is_public_http_url(url):",
        "tests/test_official_url.py::test_review_and_booking_sites_are_not_taken_as_official",
    ),
    (
        "既にある公式サイトを補完で差し替える",
        "research_engine.py",
        '            if official.startswith(("http://", "https://")) and not (spot.get("url") or "").strip():',
        '            if official.startswith(("http://", "https://")):',
        "tests/test_official_url.py::test_backfill_keeps_a_candidate_only_for_spots_without_a_url",
    ),
    (
        "出典確認で読んだ画像を使わず、口コミサイトを開き直す",
        "research_engine.py",
        '        if origin == "review_source" and page in cached:',
        "        if False:",
        "tests/test_source_check.py::test_photos_reuse_source_page_images_without_reopening",
    ),
    (
        "外した出典ページの画像も写真の候補にする",
        "research_engine.py",
        "            for u in kept_sources\n            if isinstance(pages.get(u), tuple)",
        "            for u in urls\n            if isinstance(pages.get(u), tuple)",
        "tests/test_source_check.py::test_images_are_kept_only_for_sources_that_hold_up",
    ),
    (
        "写真用に控えた画像 URL を保存データに残す",
        "research_engine.py",
        '        s.pop("_source_images", None)\n',
        "",
        "tests/test_source_check.py::test_cached_source_images_are_not_saved",
    ),
    (
        "まとめ記事の見出し画像もその施設の写真にする",
        "research_engine.py",
        'and len(pages[u]) > 4 and title_names_facility(spot.get("name", ""), pages[u][4])',
        "and len(pages[u]) > 4",
        "tests/test_source_check.py::test_images_of_roundup_articles_are_not_used",
    ),
    (
        "白地のロゴも写真にする",
        "research_engine.py",
        "            if white >= PHOTO_MAX_WHITE:",
        "            if False:",
        "tests/test_photos.py::test_logos_on_white_are_not_used_as_photos",
    ),
    (
        "地図・フロア案内・SNS ボタンも写真にする",
        "research_engine.py",
        '    r"|/maps?/|[-_]maps?[-_.]|floor|access[-_]?map|sns[-_]|twitter|facebook|instagram|line[-_]?(?:btn|icon)",',
        '    r"",',
        "tests/test_photos.py::test_photo_like_urls",
    ),
]


def run_pytest(cwd: Path, target: str) -> int:
    return subprocess.run(
        [sys.executable, "-m", "pytest", target, "-q", "--no-header", "-x"],
        cwd=cwd,
        capture_output=True,
        text=True,
    ).returncode


def main() -> int:
    # 1. ベースライン: 変異なしで全部 GREEN であること
    base = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "--no-header"],
        cwd=REPO,
        capture_output=True,
        text=True,
    )
    if base.returncode != 0:
        print("❌ ベースラインが GREEN ではありません。変異テストの前に修正が必要です。")
        print(base.stdout[-2000:])
        return 1
    print(f"✅ ベースライン GREEN: {base.stdout.strip().splitlines()[-1]}\n")

    killed, survived = 0, []
    for i, mut in enumerate(MUTATIONS, start=1):
        name, rel, old, new, target = mut[:5]
        allow_inert = mut[5] if len(mut) > 5 else False
        work = Path(tempfile.mkdtemp(prefix="mut_"))
        dst = work / "repo"
        shutil.copytree(REPO, dst, ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".venv", "outputs"))

        if name.startswith("パスガードを両方撤去"):
            # 書式検証だけ残っていると到達しないので、こちらも同時に緩める
            ap = dst / "store.py"
            ap.write_text(
                ap.read_text(encoding="utf-8").replace(
                    'JOB_ID_RE = re.compile(r"^[0-9]{8}_[0-9]{6}_[0-9a-f]{6}$")',
                    'JOB_ID_RE = re.compile(r"^.*$")',
                ),
                encoding="utf-8",
            )

        if rel.startswith("__DELETE_FILE__:"):
            (dst / rel.split(":", 1)[1]).unlink(missing_ok=True)
        elif rel.startswith("__NEW_FILE__:"):
            (dst / rel.split(":", 1)[1]).write_text(new, encoding="utf-8")
        else:
            path = dst / rel
            body = path.read_text(encoding="utf-8")
            if old not in body:
                print(f"[{i:2d}] ⚠️  変異を適用できません（対象文字列が見つからない）: {name}")
                survived.append(f"{name} (適用不能)")
                shutil.rmtree(work, ignore_errors=True)
                continue
            path.write_text(body.replace(old, new, 1), encoding="utf-8")

        rc = run_pytest(dst, target)
        if rc != 0:
            print(f"[{i:2d}] ✅ KILLED   {name}")
            killed += 1
        else:
            if allow_inert:
                print(f"[{i:2d}] ➖ INERT    {name} (多層防御のため単独では再現しない・確認済み)")
            else:
                print(f"[{i:2d}] ❌ SURVIVED {name}  -> {target} が素通りしている")
                survived.append(name)
        shutil.rmtree(work, ignore_errors=True)

    print(f"\n検証した変異: {len(MUTATIONS)} 件 / KILLED {killed} 件 / SURVIVED {len(survived)} 件")
    for s in survived:
        print(f"  - SURVIVED: {s}")
    return 0 if not survived else 1


if __name__ == "__main__":
    sys.exit(main())
