/* Area Spatial Scout — 画面ロジック (ビルド工程なしの素の JavaScript)
 *
 * 調査結果の文字列は LLM と外部 Web に由来するため、DOM へは必ず textContent / 属性設定で入れる。
 * innerHTML に渡すのは、このファイル内の定数 (アイコンの SVG パス) だけ。
 */
(() => {
  'use strict';

  // ------------------------------------------------------------------ 小道具
  const view = document.getElementById('view');
  const SVG_NS = 'http://www.w3.org/2000/svg';

  function h(tag, props, ...kids) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props || {})) {
      if (value === null || value === undefined || value === false) continue;
      if (key === 'class') node.className = value;
      else if (key === 'text') node.textContent = value;
      else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
      else if (value === true) node.setAttribute(key, '');
      else node.setAttribute(key, value);
    }
    for (const kid of kids.flat(3)) {
      if (kid === null || kid === undefined || kid === false) continue;
      node.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
    }
    return node;
  }

  const ICONS = {
    star: '<path d="m12 3 2.7 5.6 6.1.8-4.5 4.3 1.1 6.1L12 16.9 6.6 19.8l1.1-6.1L3.2 9.4l6.1-.8z"/>',
    pin: '<path d="M9 4h6l-1 6 3 3H7l3-3z"/><path d="M12 13v7"/>',
    share: '<path d="M12 15V4"/><path d="m8 8 4-4 4 4"/><path d="M5 12v6a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-6"/>',
    copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6a2 2 0 0 1 2-2h9"/>',
    redo: '<path d="M21 12a9 9 0 1 1-3-6.7"/><path d="M21 4v5h-5"/>',
    trash: '<path d="M4 7h16"/><path d="M9 7V4h6v3"/><path d="M6 7l1 13h10l1-13"/>',
    back: '<path d="m14 6-6 6 6 6"/>',
    map: '<path d="M9 4 3 6v14l6-2 6 2 6-2V4l-6 2z"/><path d="M9 4v14"/><path d="M15 6v14"/>',
    doc: '<path d="M7 3h7l5 5v13H7z"/><path d="M14 3v5h5"/><path d="M10 13h6"/><path d="M10 17h6"/>',
    table: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 10h18"/><path d="M9 5v14"/>',
    box: '<path d="m3 8 9-5 9 5v8l-9 5-9-5z"/><path d="m3 8 9 5 9-5"/><path d="M12 13v8"/>',
    globe: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18"/><path d="M12 3a14 14 0 0 1 0 18a14 14 0 0 1 0-18z"/>',
    check: '<path d="m5 12 5 5 9-10"/>',
    route: '<circle cx="6" cy="18" r="2.5"/><circle cx="18" cy="6" r="2.5"/><path d="M8.5 18H15a3 3 0 0 0 0-6H9a3 3 0 0 1 0-6h6.5"/>',
    quote: '<path d="M4 5h16v11H10l-4 4v-4H4z"/><path d="M8 9h8"/><path d="M8 12h5"/>',
    close: '<path d="M6 6l12 12"/><path d="M18 6 6 18"/>',
    photo: '<rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="9" cy="10" r="1.8"/><path d="m21 16-5-5-8 8"/>',
    out: '<path d="M14 5h5v5"/><path d="m19 5-8 8"/><path d="M19 14v4a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2h4"/>',
  };

  function icon(name, filled) {
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('class', 'icon' + (filled ? ' filled' : ''));
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    svg.innerHTML = ICONS[name] || '';
    return svg;
  }

  const isHttp = (url) => typeof url === 'string' && /^https?:\/\//i.test(url);

  function ext(href, label, cls, iconName) {
    if (!isHttp(href)) return null;
    return h('a', { class: cls || '', href, target: '_blank', rel: 'noopener noreferrer' }, iconName ? icon(iconName) : null, label);
  }

  /** 検索照合用の正規化 (サーバー側 store.fold と同じ規則) */
  // よくある漢字・かなの書き分け (store.py の SPELLING_VARIANTS と同じ内容にすること)
  const SPELLING_VARIANTS = [
    ['寿司', 'すし'], ['寿し', 'すし'], ['鮨', 'すし'], ['鮓', 'すし'],
    ['蕎麦', 'そば'], ['饂飩', 'うどん'], ['拉麺', 'らーめん'], ['珈琲', 'こーひー'],
    ['焼き肉', '焼肉'], ['焼き鳥', '焼鳥'], ['やきとり', '焼鳥'], ['やきにく', '焼肉'],
    ['天麩羅', 'てんぷら'], ['天ぷら', 'てんぷら'], ['鰻', 'うなぎ'], ['銭湯', 'せんとう'],
  ];
  function fold(text) {
    let folded = String(text || '')
      .normalize('NFKC')
      .toLowerCase()
      .replace(/[ァ-ヶ]/g, (c) => String.fromCharCode(c.charCodeAt(0) - 0x60));
    for (const [variant, canonical] of SPELLING_VARIANTS) folded = folded.split(variant).join(canonical);
    return folded.replace(/\s+/g, ' ').trim();
  }
  const tokensOf = (query) => fold(query).split(' ').filter(Boolean);
  const hit = (haystack, tokens) => tokens.every((t) => haystack.includes(t));

  let toastTimer = null;
  function toast(message) {
    const el = document.getElementById('toast');
    el.textContent = message;
    el.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove('show'), 2600);
  }

  async function copyText(text, done) {
    try {
      await navigator.clipboard.writeText(text);
      toast(done || 'コピーしました');
    } catch (e) {
      window.prompt('コピーしてください', text);
    }
  }

  function formatWhen(iso) {
    const d = new Date(iso);
    if (!iso || Number.isNaN(d.getTime())) return '';
    const pad = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}/${pad(d.getMonth() + 1)}/${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function confirmDialog(title, body, okLabel) {
    return new Promise((resolve) => {
      const dialog = document.getElementById('confirmDialog');
      document.getElementById('confirmTitle').textContent = title;
      document.getElementById('confirmBody').textContent = body;
      const ok = document.getElementById('confirmOk');
      const cancel = document.getElementById('confirmCancel');
      ok.textContent = okLabel;
      const finish = (answer) => {
        ok.onclick = cancel.onclick = dialog.onclose = null;
        if (dialog.open) dialog.close();
        resolve(answer);
      };
      ok.onclick = () => finish(true);
      cancel.onclick = () => finish(false);
      dialog.onclose = () => finish(false);
      dialog.showModal();
    });
  }

  // ------------------------------------------------------------------ アクセスキー
  const LS_KEY = 'scout.accessKey';
  let memoryKey = '';
  const keyStore = {
    get() {
      if (memoryKey) return memoryKey;
      try { return localStorage.getItem(LS_KEY) || ''; } catch (e) { return ''; }
    },
    isRemembered() {
      try { return Boolean(localStorage.getItem(LS_KEY)); } catch (e) { return false; }
    },
    set(key, remember) {
      memoryKey = key;
      try {
        if (remember) localStorage.setItem(LS_KEY, key);
        else localStorage.removeItem(LS_KEY);
      } catch (e) { /* 保存できない環境ではこのタブの間だけ覚える */ }
    },
    clear() {
      memoryKey = '';
      try { localStorage.removeItem(LS_KEY); } catch (e) { /* noop */ }
    },
  };

  // HTTP ヘッダは Latin-1 しか運べないため、UTF-8 のバイト列として送る (ASCII のキーはそのまま)
  const headerSafe = (key) => unescape(encodeURIComponent(key));

  // ------------------------------------------------------------------ API
  function detailMessage(payload, status) {
    const detail = payload && payload.detail;
    if (typeof detail === 'string') return detail;
    if (detail && typeof detail === 'object' && detail.message) return detail.message;
    return `通信に失敗しました (HTTP ${status})`;
  }

  async function api(path, options) {
    const { method = 'GET', body, key } = options || {};
    const headers = {};
    const useKey = key !== undefined ? key : keyStore.get();
    if (useKey) headers['X-Scout-Key'] = headerSafe(useKey);
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    const res = await fetch(path, { method, headers, body: body !== undefined ? JSON.stringify(body) : undefined });
    let payload = null;
    try { payload = await res.json(); } catch (e) { /* JSON でない応答 */ }
    if (!res.ok) {
      const err = new Error(detailMessage(payload, res.status));
      err.status = res.status;
      err.detail = payload && payload.detail;
      throw err;
    }
    return payload;
  }

  // ------------------------------------------------------------------ 状態
  const DEFAULT_STAGES = [
    { key: 'search', label: 'Web検索で候補を調査' },
    { key: 'address', label: '住所を追加確認' },
    { key: 'area', label: 'エリア内かを照合' },
    { key: 'reviews', label: '利用者の声を収集' },
    { key: 'photos', label: '写真を取得' },
    { key: 'documents', label: '地図とレポートを作成' },
    { key: 'package', label: 'ZIPにまとめて保管' },
    { key: 'drive', label: 'Google ドライブへ納品' },
  ];
  const THEME_IDEAS = ['個室で接待できる鮨', 'サウナ', 'コワーキングスペース', '静かなカフェ', 'ランチ 定食', '隠れ家イタリアン'];

  const state = {
    session: null,       // /api/session の応答 (キーが有効なときだけ)
    reports: null,       // 履歴のキャッシュ
    spots: null,         // 横断スポットのキャッシュ
    form: { area: '', theme: '', count: 10 },
    job: null,           // 実行中の調査
    timer: null,
  };

  function invalidateLists() {
    state.reports = null;
    state.spots = null;
  }

  // 同時に複数の画面部品から呼ばれるため、問い合わせ中の Promise を共有する
  // (結果が出る前に「未ログイン」と判定してしまわないように)。
  let sessionPromise = null;
  function ensureSession(force) {
    if (!sessionPromise || force) {
      sessionPromise = (async () => {
        state.session = null;
        if (keyStore.get()) {
          try {
            state.session = await api('/api/session');
          } catch (e) {
            state.session = null;
          }
        }
        renderStorageChip();
        return state.session;
      })();
    }
    return sessionPromise;
  }

  function renderStorageChip() {
    const chip = document.getElementById('storageChip');
    if (!state.session) { chip.hidden = true; return; }
    const persistent = state.session.storage === 'persistent';
    chip.hidden = false;
    chip.className = 'status-chip' + (persistent ? ' persistent' : '');
    chip.textContent = persistent ? '保管: 永続' : '保管: 一時';
    chip.title = persistent
      ? `レポートは保管先に残ります（最大 ${state.session.max_reports} 件。ピン留めは対象外）`
      : `サーバーの再起動で履歴は消えます（直近 ${state.session.max_reports} 件まで）`;
  }

  async function loadReports(force) {
    if (!state.reports || force) state.reports = (await api('/api/reports')).reports;
    return state.reports;
  }

  // ------------------------------------------------------------------ ルーティング
  function currentRoute() {
    const path = location.pathname.replace(/\/+$/, '') || '/';
    const report = path.match(/^\/r\/([0-9]{8}_[0-9]{6}_[0-9a-f]{6})$/);
    if (report) return { name: 'report', id: report[1], token: new URLSearchParams(location.search).get('t') || '' };
    if (path === '/history') return { name: 'history' };
    if (path === '/spots') return { name: 'spots' };
    return { name: 'home' };
  }

  function navigate(path, replace) {
    if (replace) history.replaceState(null, '', path);
    else history.pushState(null, '', path);
    render();
    window.scrollTo(0, 0);
  }

  document.addEventListener('click', (event) => {
    const link = event.target.closest('a[data-link]');
    if (!link || event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
    event.preventDefault();
    navigate(link.getAttribute('href'));
  });
  window.addEventListener('popstate', () => render());

  let renderSeq = 0;
  function render() {
    renderSeq += 1;
    clearInterval(state.timer);
    teardownMap();
    const route = currentRoute();
    const tab = route.name === 'report' ? 'history' : route.name;
    document.querySelectorAll('.tab').forEach((el) => {
      if (el.dataset.tab === tab) el.setAttribute('aria-current', 'page');
      else el.removeAttribute('aria-current');
    });
    if (route.name === 'home') renderHome();
    else if (route.name === 'history') renderHistory();
    else if (route.name === 'spots') renderSpots();
    else renderReport(route);
  }
  const stale = (seq) => seq !== renderSeq;

  function mount(...nodes) {
    view.replaceChildren(...nodes.flat().filter(Boolean));
  }

  function keyGate(message) {
    return h('div', { class: 'page' },
      h('div', { class: 'empty' },
        h('strong', { text: 'アクセスキーが必要です' }),
        h('p', { text: message || '履歴やスポットを見るには、アクセスキーを設定してください。' }),
        h('button', { class: 'btn', type: 'button', onclick: openSettings }, 'アクセスキーを設定')));
  }

  // ------------------------------------------------------------------ 調べる
  function renderHome() {
    document.title = 'Area Spatial Scout';
    if (state.job && state.job.status !== 'done') { renderProgress(); return; }

    const params = new URLSearchParams(location.search);
    if (params.get('area') || params.get('theme')) {
      state.form.area = params.get('area') || '';
      state.form.theme = params.get('theme') || '';
      const count = parseInt(params.get('count') || '', 10);
      if ([5, 10, 15].includes(count)) state.form.count = count;
      history.replaceState(null, '', '/');
    }

    const seq = renderSeq;
    const hasKey = Boolean(keyStore.get());
    const areaInput = h('input', { class: 'input', id: 'area', type: 'text', required: true, maxlength: '80', autocomplete: 'off', enterkeyhint: 'next', placeholder: '例: 銀座、阿佐ヶ谷駅周辺', value: state.form.area });
    const themeInput = h('input', { class: 'input', id: 'theme', type: 'text', required: true, maxlength: '80', autocomplete: 'off', enterkeyhint: 'go', placeholder: '例: 個室で接待できる鮨', value: state.form.theme });
    areaInput.addEventListener('input', () => { state.form.area = areaInput.value; });
    themeInput.addEventListener('input', () => { state.form.theme = themeInput.value; });

    const areaChips = h('div', { class: 'chips under-input' });
    const themeChips = h('div', { class: 'chips under-input' });
    const fillChips = (box, values, input, field) => {
      box.replaceChildren(...values.map((value) => h('button', {
        class: 'chip', type: 'button', text: value,
        onclick: () => { input.value = value; state.form[field] = value; input.focus(); },
      })));
    };
    fillChips(themeChips, THEME_IDEAS, themeInput, 'theme');

    const counts = [[5, '5件', '早い'], [10, '10件', '標準'], [15, '15件', '広く']];
    const segmented = h('div', { class: 'segmented', role: 'group', 'aria-label': '件数' });
    const drawCounts = () => segmented.replaceChildren(...counts.map(([value, label, note]) => h('button', {
      type: 'button', 'aria-pressed': String(state.form.count === value),
      onclick: () => { state.form.count = value; drawCounts(); },
    }, label, h('small', { text: note }))));
    drawCounts();

    const keyInput = h('input', { class: 'input', id: 'homeKey', type: 'password', autocomplete: 'current-password', placeholder: '合言葉を入力', required: !hasKey });
    const remember = h('input', { type: 'checkbox', checked: true });
    const keyBlock = hasKey
      ? h('p', { class: 'small muted', style: 'margin:14px 0 0' }, icon('check'), ' アクセスキー設定済み ',
          h('button', { class: 'btn quiet sm', type: 'button', onclick: openSettings }, '変更'))
      : h('div', null,
          h('label', { class: 'field', for: 'homeKey' }, 'アクセスキー', h('span', { class: 'hint', text: '自分だけが使うための合言葉' })),
          keyInput,
          h('label', { class: 'check' }, remember, ' この端末に保存する（次回から入力不要）'));

    const message = h('p', { class: 'small', role: 'alert', style: 'color:var(--danger);margin:10px 0 0', hidden: true });
    const form = h('form', { class: 'card', novalidate: true,
      onsubmit: async (event) => {
        event.preventDefault();
        const area = areaInput.value.trim();
        const theme = themeInput.value.trim();
        const fail = (text, focusEl) => { message.textContent = text; message.hidden = false; if (focusEl) focusEl.focus(); };
        if (!area) return fail('エリアを入力してください。', areaInput);
        if (!theme) return fail('テーマを入力してください。', themeInput);
        if (!keyStore.get()) {
          const key = keyInput.value;
          if (!key) return fail('アクセスキーを入力してください。', keyInput);
          try {
            await api('/api/session', { key });
          } catch (e) {
            return fail(e.status === 401 ? 'アクセスキーが違います。' : e.message, keyInput);
          }
          keyStore.set(key, remember.checked);
          await ensureSession(true);
        }
        state.form = { area, theme, count: state.form.count };
        startScout({ area, theme, count: state.form.count });
      },
    },
      h('label', { class: 'field', for: 'area', style: 'margin-top:0' }, 'エリア', h('span', { class: 'hint', text: '駅名・町名など' })),
      areaInput, areaChips,
      h('label', { class: 'field', for: 'theme' }, 'テーマ', h('span', { class: 'hint', text: '業態や条件を自由に' })),
      themeInput, themeChips,
      h('label', { class: 'field' }, '件数'),
      segmented,
      keyBlock,
      message,
      h('div', { style: 'margin-top:18px' },
        h('button', { class: 'btn primary', type: 'submit' }, '調査を始める'),
        h('p', { class: 'small muted', style: 'margin:8px 0 0;text-align:center', text: '通常 30秒〜2分。Google 検索で実在を確認できた施設だけを載せます。' })));

    const yields = h('ul', { class: 'yield-list' },
      h('li', null, icon('map'), h('div', null, h('b', { text: '地図つきレポート' }), h('span', { text: '番号つきのピンと一覧が連動。そのまま共有リンクにもなります。' }))),
      h('li', null, icon('doc'), h('div', null, h('b', { text: 'Word（A4 印刷用・スマホ用）' }), h('span', { text: '出典つきの調査レポート。提出や回覧に。' }))),
      h('li', null, icon('table'), h('div', null, h('b', { text: 'CSV・KML・GeoJSON・Markdown' }), h('span', { text: 'Excel、Google マイマップ、Obsidian などへ持ち出せます。' }))),
      h('li', null, icon('check'), h('div', null, h('b', { text: '確認できないことは空欄のまま' }), h('span', { text: '推測で店名・住所・クチコミを埋めません。出典は巻末に載ります。' }))));

    const recentBox = h('div');
    const aside = h('div', null,
      h('h2', { class: 'section', style: 'margin-top:0', text: 'できあがるもの' }), yields, recentBox);

    mount(h('div', { class: 'page wide' },
      h('h1', { class: 'title', text: 'エリアとテーマで、実在の店・施設を調べる' }),
      h('p', { class: 'lede', text: '入力は 2 つだけ。検索で裏取りした結果を、地図つきレポートと各種ファイルにまとめます。' }),
      h('div', { class: 'home-grid' }, form, aside)));

    if (!state.form.area) areaInput.focus({ preventScroll: true });

    // 過去の調査から、エリアの候補と「最近の調査」を出す
    ensureSession().then((session) => {
      if (stale(seq) || !session) return null;
      return loadReports();
    }).then((reports) => {
      if (stale(seq) || !reports || !reports.length) return;
      const uniq = (values) => [...new Set(values.filter(Boolean))];
      fillChips(areaChips, uniq(reports.map((r) => r.area)).slice(0, 6), areaInput, 'area');
      const pastThemes = uniq(reports.map((r) => r.theme)).slice(0, 4);
      fillChips(themeChips, uniq([...pastThemes, ...THEME_IDEAS]).slice(0, 8), themeInput, 'theme');
      recentBox.replaceChildren(
        h('h2', { class: 'section', text: '最近の調査' }),
        h('div', { class: 'list' }, reports.slice(0, 3).map((r) => reportItem(r, { compact: true }))),
        h('p', { style: 'margin:10px 0 0' }, h('a', { href: '/history', 'data-link': true, class: 'small', text: `履歴をすべて見る（${reports.length}件）` })));
    }).catch(() => { /* 履歴が取れなくても調査は始められる */ });
  }

  // ------------------------------------------------------------------ 調査の実行と進捗
  function startScout({ area, theme, count }) {
    state.job = {
      area, theme, count, status: 'running', stage: 'search', detail: '', seen: new Set(['search']),
      startedAt: Date.now(), jobId: null, error: null, reconnecting: false,
    };
    if (currentRoute().name !== 'home') navigate('/'); else render();
    runStream(state.job);
  }

  function applyStage(job, stage, detail) {
    if (!stage) return;
    job.stage = stage;
    job.detail = detail || '';
    job.seen.add(stage);
    if (state.job === job && currentRoute().name === 'home') drawProgress();
  }

  function finishJob(job, result) {
    job.status = 'done';
    invalidateLists();
    if (state.job === job) state.job = null;
    const url = `/r/${result.job_id}`;
    if (currentRoute().name === 'home') navigate(url, true);
    else toast('調査が完了しました。履歴から開けます');
  }

  function failJob(job, error) {
    job.status = 'error';
    job.error = error;
    if (state.job === job && currentRoute().name === 'home') render();
    else if (state.job === job) toast('調査を完了できませんでした');
  }

  async function runStream(job) {
    let finished = false;
    try {
      const res = await fetch('/api/scout/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ area: job.area, theme: job.theme, count: job.count, password: keyStore.get() }),
      });
      if (!res.ok) {
        let payload = null;
        try { payload = await res.json(); } catch (e) { /* noop */ }
        if (res.status === 401) keyStore.clear();
        failJob(job, {
          message: res.status === 401 ? 'アクセスキーが違います。設定し直してください。' : detailMessage(payload, res.status),
          reasons: [], hints: [], needKey: res.status === 401,
        });
        return;
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let newline;
        while ((newline = buffer.indexOf('\n')) >= 0) {
          const line = buffer.slice(0, newline).trim();
          buffer = buffer.slice(newline + 1);
          if (!line) continue;
          let event;
          try { event = JSON.parse(line); } catch (e) { continue; }
          if (event.type === 'start') job.jobId = event.job_id;
          else if (event.type === 'stage') applyStage(job, event.stage, event.detail);
          else if (event.type === 'done') { finished = true; finishJob(job, event.result); }
          else if (event.type === 'error') { finished = true; failJob(job, event); }
        }
      }
    } catch (e) {
      // 通信が途中で切れた (スマホの画面オフ・電波切れなど)。下の再接続へ進む。
    }
    if (finished) return;
    if (job.jobId) await resumeByPolling(job);
    else failJob(job, { message: 'サーバーに接続できませんでした。電波の良い場所でもう一度お試しください。', reasons: [], hints: [] });
  }

  /** 進捗の受信が切れたあと、ジョブの状態を問い合わせて続きを追う */
  async function resumeByPolling(job) {
    job.reconnecting = true;
    if (state.job === job && currentRoute().name === 'home') drawProgress();
    const giveUpAt = Date.now() + 8 * 60 * 1000;
    let unknown = 0;
    while (Date.now() < giveUpAt && state.job === job) {
      try {
        const status = await api(`/api/scout/jobs/${job.jobId}?wait=20`);
        if (status.status === 'completed') { finishJob(job, status.result); return; }
        if (status.status === 'failed') { failJob(job, { reasons: [], hints: [], ...(status.error || { message: '調査を完了できませんでした' }) }); return; }
        if (status.status === 'running') { unknown = 0; job.reconnecting = false; applyStage(job, status.stage, status.detail); }
        else if (++unknown >= 3) break;
      } catch (e) {
        await new Promise((r) => setTimeout(r, 3000));
      }
      await new Promise((r) => setTimeout(r, 1000));
    }
    if (state.job === job) {
      failJob(job, {
        message: '調査の状態を確認できなくなりました。',
        hints: ['サーバーが再起動した可能性があります。完了していれば「履歴」に表示されます。無ければもう一度お試しください。'],
        reasons: [],
      });
    }
  }

  function renderProgress() {
    const job = state.job;
    document.title = `調査中: ${job.area} × ${job.theme}`;
    if (job.status === 'error') { renderJobError(job); return; }
    mount(h('div', { class: 'page' },
      h('p', { class: 'small muted', style: 'margin:0', text: '調査中' }),
      h('h1', { class: 'title' }, job.area, h('span', { style: 'color:var(--pin);margin:0 .25em', text: '×' }), job.theme),
      h('div', { class: 'card', style: 'margin-top:14px' },
        h('div', { class: 'row' },
          h('div', { class: 'timer', id: 'jobTimer', 'aria-label': '経過時間' }),
          h('span', { class: 'grow' }),
          h('span', { class: 'small muted', id: 'jobNote' })),
        h('ol', { class: 'steps', id: 'jobSteps' })),
      h('p', { class: 'small muted', style: 'margin-top:14px', text: 'この画面を開いたままにしておくのが確実です。通信が切れても自動でつなぎ直し、完了したレポートは「履歴」に残ります。' }),
      h('button', { class: 'btn sm', type: 'button', style: 'margin-top:4px', onclick: () => {
        // サーバー側の調査は止められないため、画面の追跡だけをやめる
        state.job = null; render(); toast('画面を戻しました。調査が完了すれば履歴に残ります');
      } }, '入力画面に戻る')));
    drawProgress();
    clearInterval(state.timer);
    state.timer = setInterval(drawTimer, 1000);
  }

  function drawTimer() {
    const el = document.getElementById('jobTimer');
    if (!el || !state.job) return;
    const sec = Math.floor((Date.now() - state.job.startedAt) / 1000);
    el.textContent = `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, '0')}`;
  }

  function drawProgress() {
    const job = state.job;
    const list = document.getElementById('jobSteps');
    if (!job || !list) return;
    drawTimer();
    const session = state.session;
    let stages = (session && session.stages) || DEFAULT_STAGES;
    if (session && !session.drive_configured) stages = stages.filter((s) => s.key !== 'drive');
    const activeIndex = stages.findIndex((s) => s.key === job.stage);
    list.replaceChildren(...stages.map((stage, index) => {
      let cls = '';
      if (index < activeIndex) cls = job.seen.has(stage.key) ? 'done' : 'skipped';
      else if (index === activeIndex) cls = 'active';
      return h('li', { class: cls, 'aria-current': cls === 'active' ? 'step' : null },
        h('div', null, stage.label,
          cls === 'active' && job.detail ? h('span', { class: 'detail', text: job.detail }) : null,
          cls === 'skipped' ? h('span', { class: 'detail', text: '不要のため省略' }) : null));
    }));
    document.getElementById('jobNote').textContent = job.reconnecting ? '再接続しています…' : '通常 30秒〜2分';
  }

  function renderJobError(job) {
    const error = job.error || {};
    const back = () => { state.job = null; render(); };
    mount(h('div', { class: 'page' },
      h('p', { class: 'small muted', style: 'margin:0', text: `${job.area} × ${job.theme}` }),
      h('h1', { class: 'title', text: '調査を完了できませんでした' }),
      h('div', { class: 'notice error', style: 'margin-top:12px' },
        h('p', { style: 'margin:0;font-weight:700', text: error.message || '原因不明のエラーです。' }),
        (error.hints || []).length ? h('ul', { class: 'prose-list' }, error.hints.map((hint) => h('li', { text: hint }))) : null),
      (error.reasons || []).length
        ? h('details', { class: 'fold' }, h('summary', { text: '技術的な詳細' }),
            h('ul', { class: 'small muted' }, error.reasons.map((r) => h('li', { text: r }))))
        : null,
      h('p', { class: 'small muted', text: '推測で作った架空のレポートは生成しません。' }),
      h('div', { class: 'row', style: 'margin-top:12px' },
        error.needKey
          ? h('button', { class: 'btn', type: 'button', onclick: () => { back(); openSettings(); } }, 'アクセスキーを設定')
          : h('button', { class: 'btn', type: 'button', style: 'border-color:var(--pin);color:var(--pin)', onclick: () => startScout(job) }, icon('redo'), 'もう一度試す'),
        h('button', { class: 'btn', type: 'button', onclick: back }, '条件を変える'))));
  }

  // ------------------------------------------------------------------ 履歴
  function reportItem(report, options) {
    const { compact, tokens, onChange } = options || {};
    const facts = [`${report.spots_count}件`];
    if (report.mapped_count) facts.push(`地図 ${report.mapped_count}`);
    if (report.fav_count) facts.push(`★ ${report.fav_count}`);
    let names = report.spot_names || [];
    if (tokens && tokens.length) {
      const matched = names.filter((n) => hit(fold(n), tokens));
      names = [...matched, ...names.filter((n) => !matched.includes(n))];
    }
    const main = h('a', { class: 'item-main', href: `/r/${report.job_id}`, 'data-link': true },
      h('div', { class: 'item-title' }, report.area, h('span', { class: 'x', text: '×' }), report.theme),
      h('div', { class: 'item-meta', text: `${formatWhen(report.created_at) || report.scouted_at} ・ ${facts.join(' ・ ')}` }),
      compact ? null : h('div', { class: 'item-names', text: names.join(' / ') }));
    if (compact) return h('div', { class: 'item' }, main);

    const pinBtn = h('button', {
      class: 'icon-btn' + (report.pinned ? ' on' : ''), type: 'button',
      'aria-label': report.pinned ? 'ピン留めを外す' : 'ピン留めする（自動削除の対象外にする）',
      'aria-pressed': String(Boolean(report.pinned)), title: 'ピン留め',
      onclick: async () => {
        try {
          await api(`/api/reports/${report.job_id}`, { method: 'PATCH', body: { pinned: !report.pinned } });
          report.pinned = !report.pinned;
          toast(report.pinned ? 'ピン留めしました' : 'ピン留めを外しました');
          if (onChange) onChange();
        } catch (e) { toast(e.message); }
      },
    }, icon('pin', report.pinned));
    return h('div', { class: 'item' }, main, h('div', { class: 'item-actions' }, pinBtn));
  }

  async function renderHistory() {
    document.title = '履歴 | Area Spatial Scout';
    const seq = renderSeq;
    mount(h('div', { class: 'page' }, h('h1', { class: 'title', text: '履歴' }), h('div', { class: 'list' }, h('div', { class: 'skeleton' }), h('div', { class: 'skeleton' }))));
    const session = await ensureSession();
    if (stale(seq)) return;
    if (!session) { mount(keyGate()); return; }
    let reports;
    try {
      reports = await loadReports(true);
    } catch (e) {
      if (!stale(seq)) mount(h('div', { class: 'page' }, h('div', { class: 'notice error', text: e.message })));
      return;
    }
    if (stale(seq)) return;

    const filters = { q: '', pinned: false };
    const listBox = h('div', { class: 'list' });
    const countLine = h('p', { class: 'small muted', style: 'margin:0' });
    const draw = () => {
      const tokens = tokensOf(filters.q);
      const shown = reports.filter((r) => {
        if (filters.pinned && !r.pinned) return false;
        if (!tokens.length) return true;
        return hit(fold([r.area, r.theme, r.scouted_at, ...(r.spot_names || [])].join(' ')), tokens);
      });
      countLine.textContent = shown.length === reports.length ? `${reports.length}件` : `${reports.length}件中 ${shown.length}件`;
      if (!shown.length) {
        listBox.replaceChildren(h('div', { class: 'empty' },
          h('strong', { text: reports.length ? '条件に合う調査がありません' : 'まだ調査がありません' }),
          h('p', { text: reports.length ? '言葉を減らすか、別の言い方で探してみてください。' : '「調べる」から最初の調査を始めましょう。' })));
        return;
      }
      listBox.replaceChildren(...shown.map((r) => reportItem(r, { tokens, onChange: draw })));
    };

    const search = h('input', { class: 'input search', type: 'search', placeholder: 'エリア・テーマ・店名で探す', 'aria-label': '履歴を検索', autocomplete: 'off' });
    search.addEventListener('input', () => { filters.q = search.value; draw(); });
    const pinnedChip = h('button', { class: 'chip', type: 'button', 'aria-pressed': 'false' }, icon('pin'), 'ピン留めのみ');
    pinnedChip.addEventListener('click', () => {
      filters.pinned = !filters.pinned;
      pinnedChip.setAttribute('aria-pressed', String(filters.pinned));
      draw();
    });

    const persistent = session.storage === 'persistent';
    mount(h('div', { class: 'page' },
      h('h1', { class: 'title', text: '履歴' }),
      h('div', { class: 'toolbar' }, search, h('div', { class: 'row' }, pinnedChip, h('span', { class: 'grow' }), countLine)),
      listBox,
      h('div', { class: 'notice' + (persistent ? '' : ' warn'), style: 'margin-top:18px' },
        persistent
          ? `レポートは保管先に残ります。${session.max_reports} 件を超えると古いものから削除されます（ピン留めしたものは残ります）。`
          : `いまは一時保管です。サーバーが再起動すると履歴は消え、残るのは直近 ${session.max_reports} 件までです。残したいレポートは ZIP で保存するか、Google ドライブ納品をご利用ください。`)));
    draw();
  }

  // ------------------------------------------------------------------ スポット横断検索
  async function renderSpots() {
    document.title = 'スポット | Area Spatial Scout';
    const seq = renderSeq;
    mount(h('div', { class: 'page' }, h('h1', { class: 'title', text: 'スポット' }), h('div', { class: 'list' }, h('div', { class: 'skeleton' }), h('div', { class: 'skeleton' }))));
    const session = await ensureSession();
    if (stale(seq)) return;
    if (!session) { mount(keyGate()); return; }
    let spots;
    try {
      spots = (await api('/api/spots')).spots;
    } catch (e) {
      if (!stale(seq)) mount(h('div', { class: 'page' }, h('div', { class: 'notice error', text: e.message })));
      return;
    }
    if (stale(seq)) return;
    spots.forEach((s) => {
      s._hay = fold([s.name, s.category, s.address, s.nearest_station, s.pricing, s.memo, (s.key_topics || []).join(' '),
        s.reports.map((r) => `${r.area} ${r.theme}`).join(' ')].join(' '));
    });

    const filters = { q: '', fav: false };
    const listBox = h('div', { class: 'list' });
    const countLine = h('p', { class: 'small muted', style: 'margin:0' });
    const draw = () => {
      const tokens = tokensOf(filters.q);
      const shown = spots.filter((s) => (!filters.fav || s.fav) && (!tokens.length || hit(s._hay, tokens)));
      countLine.textContent = shown.length === spots.length ? `${spots.length}件` : `${spots.length}件中 ${shown.length}件`;
      if (!shown.length) {
        listBox.replaceChildren(h('div', { class: 'empty' },
          h('strong', { text: spots.length ? '条件に合うスポットがありません' : 'まだスポットがありません' }),
          h('p', { text: spots.length ? '店名の一部、駅名、「個室」などの特徴でも探せます。' : '調査をすると、見つかった施設がここに集まります。' })));
        return;
      }
      listBox.replaceChildren(...shown.slice(0, 200).map((s) => {
        const first = s.reports[0];
        const where = [s.nearest_station, s.address].filter(Boolean).join(' ・ ');
        return h('div', { class: 'item' },
          h('a', { class: 'item-main', href: `/r/${first.job_id}#${first.sid}`, 'data-link': true },
            h('div', { class: 'item-title', style: 'font-family:var(--gothic);font-size:16px' }, s.fav ? h('span', { style: 'color:var(--pin)', text: '★ ' }) : null, s.name),
            h('div', { class: 'item-meta', text: [s.category, s.rating].filter(Boolean).join(' ・ ') }),
            where ? h('div', { class: 'item-meta', text: where }) : null,
            s.memo ? h('div', { class: 'item-names', text: `メモ: ${s.memo}` }) : null,
            h('div', { class: 'item-names', text: '調査: ' + s.reports.map((r) => `${r.area}×${r.theme}（No.${r.rank}）`).join(' / ') })),
          h('div', { class: 'item-actions' }, ext(s.google_maps_url, null, 'icon-btn', 'out')));
      }));
      if (shown.length > 200) listBox.append(h('p', { class: 'small muted', text: `ほか ${shown.length - 200} 件。検索語で絞り込んでください。` }));
    };

    const search = h('input', { class: 'input search', type: 'search', placeholder: '店名・駅・特徴（例: 個室）で探す', 'aria-label': 'スポットを検索', autocomplete: 'off' });
    search.addEventListener('input', () => { filters.q = search.value; draw(); });
    const favChip = h('button', { class: 'chip', type: 'button', 'aria-pressed': 'false' }, icon('star'), 'お気に入りのみ');
    favChip.addEventListener('click', () => {
      filters.fav = !filters.fav;
      favChip.setAttribute('aria-pressed', String(filters.fav));
      draw();
    });
    mount(h('div', { class: 'page' },
      h('h1', { class: 'title', text: 'スポット' }),
      h('p', { class: 'lede', text: 'これまでの調査で見つかった施設を、まとめて探せます。' }),
      h('div', { class: 'toolbar' }, search, h('div', { class: 'row' }, favChip, h('span', { class: 'grow' }), countLine)),
      listBox));
    draw();
  }

  // ------------------------------------------------------------------ レポート
  const TILE_LAYERS = {
    pale: { label: '淡色', url: 'https://cyberjapandata.gsi.go.jp/xyz/pale/{z}/{x}/{y}.png', maxNativeZoom: 18 },
    std: { label: '標準', url: 'https://cyberjapandata.gsi.go.jp/xyz/std/{z}/{x}/{y}.png', maxNativeZoom: 18 },
    photo: { label: '写真', url: 'https://cyberjapandata.gsi.go.jp/xyz/seamlessphoto/{z}/{x}/{y}.jpg', maxNativeZoom: 18 },
  };
  const GSI_ATTRIBUTION = '<a href="https://maps.gsi.go.jp/development/ichiran.html" target="_blank" rel="noopener noreferrer">地理院タイル</a>';
  let mapState = null;

  function teardownMap() {
    if (mapState && mapState.map) mapState.map.remove();
    mapState = null;
  }

  const REVIEW_PREVIEW = 2; // カードに直接見せる口コミの件数 (残りは「口コミ一覧」で読む)
  // 出典 URL のある声だけを「口コミ」として数える。以前の調査で出典なしに記録された文章
  // (店の紹介文が混ざっていた) は「出典のない記述」として分けて見せる。
  const sourcedReviews = (spot) => (spot.reviews || []).filter((r) => isHttp(r.source));
  const unsourcedReviews = (spot) => (spot.reviews || []).filter((r) => !isHttp(r.source));
  const ratingNumber = (spot) => {
    const m = String(spot.rating || '').match(/([0-9]+(?:\.[0-9]+)?)/);
    return m ? parseFloat(m[1]) : -1;
  };
  const reviewsNumber = (spot) => {
    const n = parseInt(String(spot.reviews_count || '').replace(/[^0-9]/g, ''), 10);
    return Number.isFinite(n) ? n : -1;
  };

  async function renderReport(route) {
    const seq = renderSeq;
    document.title = 'レポート | Area Spatial Scout';
    mount(h('div', { class: 'page wide' }, h('div', { class: 'skeleton', style: 'height:120px' }), h('div', { class: 'skeleton', style: 'margin-top:12px;height:240px' })));
    let report;
    try {
      report = await api(`/api/reports/${route.id}` + (route.token ? `?t=${encodeURIComponent(route.token)}` : ''));
    } catch (e) {
      if (stale(seq)) return;
      if (e.status === 401 || e.status === 403) {
        mount(keyGate('このレポートを開くには、アクセスキーか共有リンクが必要です。'));
      } else {
        mount(h('div', { class: 'page' }, h('div', { class: 'empty' },
          h('strong', { text: 'レポートを開けません' }), h('p', { text: e.message }),
          h('a', { class: 'btn', href: '/history', 'data-link': true }, '履歴へ'))));
      }
      return;
    }
    if (stale(seq)) return;
    drawReport(report);
  }

  function drawReport(report) {
    const { job, meta, spots, urls, routes, can_edit: canEdit } = report;
    const notes = report.annotations.spots || {};
    let pinned = Boolean(report.annotations.pinned);
    const noteOf = (sid) => notes[sid] || {};
    document.title = `${meta.area} × ${meta.theme} | Area Spatial Scout`;

    const ui = { filter: 'all', sort: 'rank', q: '', active: null };
    const reviewTotal = spots.reduce((n, s) => n + sourcedReviews(s).length, 0);
    const photosOf = (s) => (Array.isArray(s.photos) ? s.photos : []);
    const photoTotal = spots.reduce((n, s) => n + photosOf(s).length, 0);
    const absolute = (path) => new URL(path, location.origin).href;

    // ---- 見出しと操作
    const pinBtn = h('button', { class: 'btn sm', type: 'button' });
    const drawPin = () => {
      pinBtn.replaceChildren(icon('pin', pinned), pinned ? 'ピン留め中' : 'ピン留め');
      pinBtn.setAttribute('aria-pressed', String(pinned));
      pinBtn.title = '自動削除の対象から外し、履歴で絞り込めるようにします';
    };
    drawPin();
    pinBtn.addEventListener('click', async () => {
      try {
        await api(`/api/reports/${job.job_id}`, { method: 'PATCH', body: { pinned: !pinned } });
        pinned = !pinned; invalidateLists(); drawPin();
        toast(pinned ? 'ピン留めしました' : 'ピン留めを外しました');
      } catch (e) { toast(e.message); }
    });

    const shareBtn = h('button', { class: 'btn sm', type: 'button', title: 'このリンクを知っている人は、アクセスキーなしでこのレポートだけを見られます',
      onclick: async () => {
        const url = absolute(urls.share_url);
        const title = `${meta.area} × ${meta.theme}（${spots.length}件）`;
        if (navigator.share) {
          try { await navigator.share({ title, url }); return; } catch (e) { if (e.name === 'AbortError') return; }
        }
        copyText(url, '共有リンクをコピーしました（このレポートだけを見られるリンクです）');
      } }, icon('share'), '共有');

    const textBtn = h('button', { class: 'btn sm', type: 'button', title: 'LINE やメールに貼れる一覧をコピーします',
      onclick: () => {
        const lines = [`【${meta.area} × ${meta.theme}】${spots.length}件（${meta.scouted_at} 調査）`];
        spots.forEach((s) => {
          lines.push(`${s.rank}. ${[s.name, s.category, s.nearest_station].filter(Boolean).join('｜')}`);
          lines.push(`   ${s.google_maps_url}`);
        });
        copyText(lines.join('\n'), '一覧をテキストでコピーしました');
      } }, icon('copy'), 'テキスト');

    const redoBtn = h('a', { class: 'btn sm', 'data-link': true,
      href: `/?area=${encodeURIComponent(meta.area)}&theme=${encodeURIComponent(meta.theme)}&count=${[5, 10, 15].includes(job.requested_count) ? job.requested_count : 10}`,
    }, icon('redo'), '同じ条件で再調査');

    const deleteBtn = h('button', { class: 'btn sm danger', type: 'button',
      onclick: async () => {
        const ok = await confirmDialog('このレポートを削除しますか？',
          `「${meta.area} × ${meta.theme}」と成果物をこのアプリから削除します。元に戻せません。` +
          (job.drive_url ? 'Google ドライブへ納品済みのファイルは残ります。' : ''), '削除する');
        if (!ok) return;
        try {
          await api(`/api/reports/${job.job_id}`, { method: 'DELETE' });
          invalidateLists(); toast('削除しました'); navigate('/history', true);
        } catch (e) { toast(e.message); }
      } }, icon('trash'), '削除');

    // ---- 調査の確かさ
    const facts = h('div', { class: 'chips' });
    const fact = (text, tone) => facts.append(h('span', { class: 'chip fact' + (tone ? ` ${tone}` : ''), text }));
    if (meta.grounding_status === 'ungrounded') fact('検索による裏取りなし（内容は要確認）', 'warn');
    else fact('Google 検索で裏取り済み', 'ok');
    if (job.spots_count < job.requested_count) fact(`確認できたのは ${job.spots_count}/${job.requested_count} 件`, 'warn');
    fact(`地図に掲載 ${job.mapped_count}/${job.spots_count}`, job.mapped_count === job.spots_count ? 'ok' : '');
    if (reviewTotal) fact(`口コミ ${reviewTotal}件（出典つき）`);
    if (photoTotal) fact(`写真 ${photoTotal}枚（${spots.filter((s) => photosOf(s).length).length}施設）`);
    if (job.sources_count) fact(`出典 ${job.sources_count}件`);
    if (job.area_excluded_count) fact(`エリア外 ${job.area_excluded_count}件を除外`);
    if (job.area_unverified_count) fact(`エリア未確認 ${job.area_unverified_count}件`, 'warn');

    // ---- 地図
    const mapEl = h('div', { class: 'map', id: 'reportMap' });
    const mapTools = h('div', { class: 'map-tools' });
    const mapWrap = h('div', { class: 'map-wrap' }, mapEl, mapTools);
    const mappable = spots.filter((s) => s.lat !== null && s.lon !== null);

    // ---- 一覧
    const listBox = h('div');
    const countLine = h('span', { class: 'small muted' });
    const cardOf = new Map();

    function setFav(spot, value, button) {
      api(`/api/reports/${job.job_id}`, { method: 'PATCH', body: { spots: { [spot.sid]: { fav: value } } } })
        .then(() => {
          notes[spot.sid] = { ...noteOf(spot.sid), fav: value };
          invalidateLists();
          button.replaceChildren(icon('star', value));
          button.classList.toggle('on', value);
          button.setAttribute('aria-pressed', String(value));
          toast(value ? 'お気に入りに入れました' : 'お気に入りから外しました');
        }).catch((e) => toast(e.message));
    }

    function spotCard(spot) {
      const note = noteOf(spot.sid);
      const onMap = spot.lat !== null;
      const number = h('button', { class: 'no' + (onMap ? '' : ' off'), type: 'button', text: String(spot.rank),
        title: onMap ? '地図で場所を見る' : '住所を確認できなかったため地図にはありません',
        'aria-label': `${spot.rank}番 ${spot.name}${onMap ? ' を地図で見る' : '（地図になし）'}`,
        onclick: () => focusSpot(spot.sid, { pan: true }) });
      const favBtn = canEdit ? h('button', { class: 'icon-btn' + (note.fav ? ' on' : ''), type: 'button', 'aria-label': 'お気に入り', 'aria-pressed': String(Boolean(note.fav)) }, icon('star', note.fav)) : null;
      if (favBtn) favBtn.addEventListener('click', () => setFav(spot, !noteOf(spot.sid).fav, favBtn));

      const rows = [
        ['評価', [spot.rating, reviewsNumber(spot) > 0 ? `（${reviewsNumber(spot).toLocaleString()}件）` : ''].join('') || ''],
        ['最寄駅', spot.nearest_station], ['営業', spot.hours], ['料金', spot.pricing], ['住所', spot.address],
      ];
      const facts2 = h('dl', { class: 'facts' });
      rows.forEach(([label, value]) => { if (value) facts2.append(h('dt', { text: label }), h('dd', { text: value })); });
      const missing = rows.filter(([, value]) => !value).map(([label]) => label);
      const popular = spot.popular_times || {};
      if (popular.peak_time) facts2.append(h('dt', { text: '混雑' }), h('dd', { text: popular.peak_time + (popular.quiet_time ? `（空いている: ${popular.quiet_time}）` : '') }));

      const badges = [];
      if (spot.area_match === 'unverified') badges.push(h('span', { class: 'chip fact warn', text: '指定エリア内かは未確認' }));
      if (spot.area_match === 'proximity' && spot.distance_km !== undefined) badges.push(h('span', { class: 'chip fact', text: `エリア中心から約 ${spot.distance_km}km` }));
      if (!onMap) badges.push(h('span', { class: 'chip fact warn', text: '地図になし（住所を確認できず）' }));

      const reviews = sourcedReviews(spot);
      const unsourced = unsourcedReviews(spot);
      const card = h('article', { class: 'spot', id: `spot-${spot.sid}` },
        h('div', { class: 'spot-head' }, number,
          h('div', null, h('h3', { class: 'spot-name', text: spot.name }), spot.category ? h('div', { class: 'spot-cat', text: spot.category }) : null),
          favBtn),
        badges.length ? h('div', { class: 'chips', style: 'margin-top:8px' }, badges) : null,
        facts2,
        missing.length ? h('p', { class: 'unverified', text: `未確認: ${missing.join('・')}（検索で確認できなかった項目は空欄のままにしています）` }) : null,
        (spot.key_topics || []).length ? h('div', { class: 'tags' }, spot.key_topics.map((t) => h('span', { text: t }))) : null,
        photosOf(spot).length ? h('div', { class: 'photo-strip' },
          h('button', { class: 'photo-btn', type: 'button', title: '写真と掲載ページを確かめる',
            'aria-label': `${spot.name} の写真 ${photosOf(spot).length}枚と掲載ページを見る`, onclick: () => openPhotos(spot.sid) },
            h('img', { class: 'spot-photo', src: photosOf(spot)[0].url, alt: `${spot.name} の写真`, loading: 'lazy', decoding: 'async' }),
            h('span', { class: 'photo-count' }, icon('photo'), photosOf(spot).length > 1 ? `${photosOf(spot).length}枚` : '1枚')),
          h('div', { class: 'caption' }, photoSource(photosOf(spot)[0]))) : null,
        reviews.length ? h('div', { class: 'rv-preview' },
          h('div', { class: 'rv-preview-head' }, icon('quote'), h('b', { text: `口コミ ${reviews.length}件` }), h('span', { class: 'small muted', text: '要約・出典つき' })),
          h('ul', null, reviews.slice(0, REVIEW_PREVIEW).map((r) => h('li', { text: r.text }))),
          h('button', { class: 'btn sm', type: 'button', onclick: () => openReviews(spot.sid) },
            reviews.length > REVIEW_PREVIEW ? `${reviews.length}件すべてを一覧で見る` : '一覧で見る（出典つき）'))
          : unsourced.length ? h('p', { class: 'small muted rv-none' }, '出典つきの口コミはありません。',
            h('button', { class: 'linklike', type: 'button', onclick: () => openReviews(spot.sid) }, `出典のない記述 ${unsourced.length}件を見る`)) : null,
        canEdit ? h('div', { class: 'memo' }, (() => {
          const area = h('textarea', { class: 'input', rows: '2', maxlength: '500', placeholder: 'メモ（予約済み・行った感想 など）', 'aria-label': `${spot.name} のメモ` });
          area.value = note.memo || '';
          area.addEventListener('change', () => {
            api(`/api/reports/${job.job_id}`, { method: 'PATCH', body: { spots: { [spot.sid]: { memo: area.value } } } })
              .then(() => { notes[spot.sid] = { ...noteOf(spot.sid), memo: area.value }; invalidateLists(); toast('メモを保存しました'); })
              .catch((e) => toast(e.message));
          });
          return area;
        })()) : null,
        h('div', { class: 'spot-links' },
          ext(spot.google_maps_url, 'Googleマップ', 'btn sm', 'out'),
          ext(spot.apple_maps_url, 'Appleマップ', 'btn sm'),
          ext(spot.url, '公式サイト', 'btn sm')));
      cardOf.set(spot.sid, card);
      return card;
    }

    // ---- 口コミ一覧 (施設ごと / 全施設をまとめて、出典つきで読む)
    const hostOf = (url) => { try { return new URL(url).hostname.replace(/^www\./, ''); } catch (e) { return ''; } };

    // ---- 写真 (どこから取った画像かを必ず添え、掲載ページを開いて確かめられるようにする)
    const PHOTO_ORIGIN = { official: '公式サイトの画像', review_source: '口コミの出典ページの画像', search: '検索で見つかった画像' };
    function photoSource(p) {
      const page = isHttp(p.page_url) ? p.page_url : (isHttp(p.image_url) ? p.image_url : '');
      return [h('span', { text: PHOTO_ORIGIN[p.origin] || '出典' }),
        page ? [' ・ ', ext(page, `${hostOf(page) || 'ページ'} で確かめる`, '', 'out')] : null];
    }

    function openPhotos(startSid) {
      const view = { sid: startSid || 'all' };
      const withPhotos = spots.filter((s) => photosOf(s).length);
      const body = h('div', { class: 'rv-body' });
      const countEl = h('span', { class: 'small muted', role: 'status' });
      const picker = h('select', { 'aria-label': '施設を選ぶ' },
        h('option', { value: 'all', text: `写真のある施設すべて（${photoTotal}枚）` }),
        spots.map((s) => h('option', { value: s.sid, text: `${s.rank}. ${s.name}（${photosOf(s).length}枚）` })));
      picker.value = view.sid;
      const dialog = h('dialog', { class: 'reviews-dialog photos-dialog', 'aria-labelledby': 'phTitle' },
        h('div', { class: 'rv-head' },
          h('h2', { id: 'phTitle', text: '写真一覧' }),
          h('button', { class: 'icon-btn', type: 'button', 'aria-label': '閉じる', onclick: () => dialog.close() }, icon('close'))),
        h('div', { class: 'rv-tools' }, picker, countEl),
        body,
        h('p', { class: 'rv-note small muted', text: '写真は調査時に、施設の公式サイトと口コミの出典ページから自動で集めたものです（1 施設 3 枚まで）。口コミの出典ページの画像は、別の施設や古い写真のことがあります。「掲載ページ」を開いて確かめてください。' }));

      const showSpot = (sid) => {
        dialog.close();
        if (!cardOf.has(sid)) {
          ui.filter = 'all'; ui.q = ''; inSearch.value = '';
          drawFilters(); drawList();
        }
        focusSpot(sid, { pan: true, scroll: true });
      };

      const draw = () => {
        const pool = view.sid === 'all' ? withPhotos : spots.filter((s) => s.sid === view.sid);
        let shown = 0;
        const groups = pool.map((s) => {
          const list = photosOf(s);
          shown += list.length;
          return h('section', { class: 'rv-group' },
            h('div', { class: 'rv-spot' },
              h('span', { class: 'no', text: String(s.rank), 'aria-hidden': 'true' }),
              h('div', { class: 'grow' },
                h('b', { text: s.name }),
                h('div', { class: 'small muted', text: [s.category, `写真 ${list.length}枚`].filter(Boolean).join(' ・ ') })),
              h('button', { class: 'btn sm', type: 'button', onclick: () => showSpot(s.sid) }, 'カードを見る'),
              ext(s.url, '公式サイト', 'btn sm', 'out')),
            list.length
              ? h('div', { class: 'ph-grid' }, list.map((p, i) => h('figure', null,
                  h('a', { href: p.url, target: '_blank', rel: 'noopener noreferrer', title: '大きな画像を開く' },
                    h('img', { src: p.url, alt: `${s.name} の写真 ${i + 1}`, loading: 'lazy', decoding: 'async' })),
                  h('figcaption', { class: 'small' },
                    h('div', { text: PHOTO_ORIGIN[p.origin] || '出典' }),
                    h('div', { class: 'ph-links' },
                      ext(p.page_url, `掲載ページ: ${hostOf(p.page_url)}`, '', 'out'),
                      ext(p.image_url, '元の画像', '', 'out'))))))
              : h('p', { class: 'small muted', text: '写真は見つかりませんでした（公式サイトの URL が分からない、サイトに使える写真がない、またはサイトが自動での取得を断っているため）。' }));
        });
        body.replaceChildren(...(groups.length ? groups : [h('div', { class: 'empty', style: 'margin:16px 0' },
          h('strong', { text: 'このレポートには写真がありません' }),
          h('p', { text: '調査時に、公式サイトや口コミの出典ページから使える写真が見つかりませんでした。' }))]));
        countEl.textContent = `${shown}枚`;
        body.scrollTop = 0;
      };

      picker.addEventListener('change', () => { view.sid = picker.value; draw(); });
      dialog.addEventListener('close', () => dialog.remove());
      dialog.addEventListener('click', (e) => { if (e.target === dialog) dialog.close(); });
      draw();
      document.body.append(dialog);
      dialog.showModal();
    }

    function openReviews(startSid) {
      const view = { sid: startSid || 'all', q: '' };
      const body = h('div', { class: 'rv-body' });
      const countEl = h('span', { class: 'small muted', role: 'status' });
      const picker = h('select', { 'aria-label': '施設を選ぶ' },
        h('option', { value: 'all', text: `すべての施設（${reviewTotal}件）` }),
        spots.map((s) => h('option', { value: s.sid, text: `${s.rank}. ${s.name}（${sourcedReviews(s).length}件）` })));
      picker.value = view.sid;
      const find = h('input', { class: 'input search', type: 'search', placeholder: '口コミの中を探す（例: 個室・駐車場）', 'aria-label': '口コミの中を検索', autocomplete: 'off' });
      const dialog = h('dialog', { class: 'reviews-dialog', 'aria-labelledby': 'rvTitle' },
        h('div', { class: 'rv-head' },
          h('h2', { id: 'rvTitle', text: '口コミ一覧' }),
          h('button', { class: 'icon-btn', type: 'button', 'aria-label': '閉じる', onclick: () => dialog.close() }, icon('close'))),
        h('div', { class: 'rv-tools' }, picker, find, countEl),
        body,
        h('p', { class: 'rv-note small muted', text: '調査時に Google 検索で見つかった利用者の声の要約で、出典 URL を確認できたものだけを数えています（1 施設 10 件まで）。原文と最新の口コミは各出典・Googleマップでご確認ください。' }));

      const showSpot = (sid) => {
        dialog.close();
        if (!cardOf.has(sid)) {
          ui.filter = 'all'; ui.q = ''; inSearch.value = '';
          drawFilters(); drawList();
        }
        focusSpot(sid, { pan: true, scroll: true });
      };

      const draw = () => {
        const tokens = tokensOf(view.q);
        const pool = view.sid === 'all' ? spots : spots.filter((s) => s.sid === view.sid);
        let shown = 0;
        const groups = [];
        const match = (r) => !tokens.length || hit(fold(r.text), tokens);
        pool.forEach((s) => {
          const all = sourcedReviews(s);
          const items = all.map((r, i) => ({ ...r, n: i + 1 })).filter(match);
          const extra = unsourcedReviews(s).filter(match);
          if (!items.length && !extra.length && (tokens.length || view.sid === 'all')) return;
          shown += items.length;
          groups.push(h('section', { class: 'rv-group' },
            h('div', { class: 'rv-spot' },
              h('span', { class: 'no', text: String(s.rank), 'aria-hidden': 'true' }),
              h('div', { class: 'grow' },
                h('b', { text: s.name }),
                h('div', { class: 'small muted', text: [s.category, `口コミ ${all.length}件`, s.rating ? `評価 ${s.rating}` : ''].filter(Boolean).join(' ・ ') })),
              h('button', { class: 'btn sm', type: 'button', onclick: () => showSpot(s.sid) }, 'カードを見る'),
              ext(s.google_maps_url, 'Googleマップ', 'btn sm', 'out')),
            items.length
              ? h('ol', { class: 'rv-list' }, items.map((r) => h('li', { value: String(r.n) },
                  h('p', { text: r.text }),
                  ext(r.source, `出典: ${hostOf(r.source) || 'ページを開く'}`, 'small'))))
              : h('p', { class: 'small muted', text: tokens.length ? 'この言葉を含む出典つきの口コミはありません。' : '出典を確認できた口コミは見つかりませんでした。最新の口コミは Googleマップでご覧ください。' }),
            extra.length ? h('details', { class: 'rv-unsourced', open: Boolean(tokens.length && !items.length) },
              h('summary', { text: `出典のない記述 ${extra.length}件` }),
              h('p', { class: 'small muted', text: '以前の調査で出典 URL なしに記録された文章です。店自身の紹介文などが混ざっている可能性があり、口コミの件数には含めていません。' }),
              h('ul', null, extra.map((r) => h('li', { text: r.text })))) : null));
        });
        body.replaceChildren(...(groups.length ? groups : [h('div', { class: 'empty', style: 'margin:16px 0' },
          h('strong', { text: tokens.length ? `「${view.q.trim()}」を含む口コミはありません` : 'このレポートには口コミがありません' }),
          h('p', { text: tokens.length ? '言葉を変えるか、施設の選択を「すべて」に戻してください。' : '調査時に出典つきの口コミが見つかりませんでした。' }))]));
        countEl.textContent = tokens.length || view.sid !== 'all' ? `${shown}件を表示` : `${shown}件`;
        body.scrollTop = 0;
      };

      picker.addEventListener('change', () => { view.sid = picker.value; draw(); });
      find.addEventListener('input', () => { view.q = find.value; draw(); });
      dialog.addEventListener('close', () => dialog.remove());
      dialog.addEventListener('click', (e) => { if (e.target === dialog) dialog.close(); });
      draw();
      document.body.append(dialog);
      dialog.showModal();
    }

    function visibleSpots() {
      const tokens = tokensOf(ui.q);
      let shown = spots.filter((s) => {
        if (ui.filter === 'fav' && !noteOf(s.sid).fav) return false;
        if (ui.filter === 'mapped' && s.lat === null) return false;
        if (ui.filter === 'reviews' && !sourcedReviews(s).length) return false;
        if (ui.filter === 'photos' && !photosOf(s).length) return false;
        if (!tokens.length) return true;
        return hit(fold([s.name, s.category, s.address, s.nearest_station, s.pricing, s.hours, (s.key_topics || []).join(' '), noteOf(s.sid).memo].join(' ')), tokens);
      });
      if (ui.sort === 'rating') shown = [...shown].sort((a, b) => ratingNumber(b) - ratingNumber(a) || a.rank - b.rank);
      if (ui.sort === 'reviews') shown = [...shown].sort((a, b) => reviewsNumber(b) - reviewsNumber(a) || a.rank - b.rank);
      return shown;
    }

    function drawList() {
      const shown = visibleSpots();
      countLine.textContent = shown.length === spots.length ? `${spots.length}件` : `${spots.length}件中 ${shown.length}件`;
      cardOf.clear();
      if (!shown.length) {
        listBox.replaceChildren(h('div', { class: 'empty' }, h('strong', { text: '条件に合うスポットがありません' }), h('p', { text: '絞り込みを解除してください。' })));
      } else {
        listBox.replaceChildren(...shown.map(spotCard));
      }
      if (mapState) {
        const visible = new Set(shown.map((s) => s.sid));
        mapState.markers.forEach((marker, sid) => {
          const el = marker.getElement();
          if (el && el.firstChild) el.firstChild.classList.toggle('dim', !visible.has(sid));
        });
      }
    }

    function focusSpot(sid, { pan, scroll }) {
      ui.active = sid;
      cardOf.forEach((card, key) => card.classList.toggle('on', key === sid));
      if (mapState) {
        mapState.markers.forEach((marker, key) => {
          const el = marker.getElement();
          if (el && el.firstChild) el.firstChild.classList.toggle('on', key === sid);
        });
        const marker = mapState.markers.get(sid);
        if (marker && pan) {
          if (mapWrap.classList.contains('collapsed')) toggleMap();
          mapState.map.setView(marker.getLatLng(), Math.max(mapState.map.getZoom(), 16), { animate: true });
          marker.openTooltip();
        }
      }
      const card = cardOf.get(sid);
      if (card && scroll) card.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }

    const filterDefs = [['all', 'すべて'], ['fav', '★ お気に入り'], ['mapped', '地図あり'], ['reviews', '声あり'], ['photos', '写真あり']].filter(([key]) => key !== 'fav' || canEdit);
    const filterBox = h('div', { class: 'chips', role: 'group', 'aria-label': '絞り込み' });
    const drawFilters = () => filterBox.replaceChildren(...filterDefs.map(([key, label]) => h('button', {
      class: 'chip', type: 'button', 'aria-pressed': String(ui.filter === key), text: label,
      onclick: () => { ui.filter = key; drawFilters(); drawList(); },
    })));
    drawFilters();
    const sortSelect = h('select', { 'aria-label': '並び順' },
      h('option', { value: 'rank', text: '掲載順' }), h('option', { value: 'rating', text: '評価が高い順' }), h('option', { value: 'reviews', text: 'クチコミが多い順' }));
    sortSelect.addEventListener('change', () => { ui.sort = sortSelect.value; drawList(); });
    const inSearch = h('input', { class: 'input search', type: 'search', placeholder: canEdit ? 'この中で探す（店名・特徴・メモ）' : 'この中で探す（店名・特徴）', 'aria-label': 'レポート内を検索', autocomplete: 'off', style: 'min-height:42px;font-size:15px' });
    inSearch.addEventListener('input', () => { ui.q = inSearch.value; drawList(); });

    // ---- 概要・ルート・ダウンロード・出典
    const overview = (meta.summary_text || meta.findings.length || meta.strategic_advice)
      ? h('details', { class: 'card fold overview', open: true },
          h('summary', { text: '調査の概要' }),
          meta.summary_text ? h('p', { class: 'prose', style: 'margin:8px 0 0', text: meta.summary_text }) : null,
          meta.findings.length ? h('ul', { class: 'prose-list' }, meta.findings.map((f) => h('li', { text: f }))) : null,
          meta.strategic_advice ? h('details', { class: 'fold' }, h('summary', { text: '提言を読む' }), h('p', { class: 'prose', style: 'margin:6px 0 0', text: meta.strategic_advice })) : null)
      : null;

    const routeBox = routes.length ? [
      h('h2', { class: 'section', text: '近い順に巡るルート（徒歩）' }),
      h('div', { class: 'chips' }, routes.map((r) => ext(r.url, `No.${r.ranks.join(' → ')}`, 'chip', 'route'))),
      h('p', { class: 'small muted', style: 'margin:6px 0 0', text: 'Google マップで開きます。地図アプリが一度に開ける地点数に合わせて分割しています。' })] : null;

    const dl = (key, title, desc, tag, main) => (urls[key]
      ? h('a', { class: 'dl' + (main ? ' main' : ''), href: urls[key], target: key === 'html_url' ? '_blank' : null, rel: 'noopener' },
          h('b', { text: title }), h('em', { text: tag }), h('span', { text: desc }))
      : null);
    const downloads = h('div', { class: 'downloads' },
      dl('zip_url', 'すべてまとめて保存', '下の全ファイルを 1 つに', 'ZIP', true),
      dl('html_url', '地図つきレポート', '1 ファイルで開ける。メール添付向き', 'HTML'),
      dl('mobile_docx_url', 'Word（スマホ用）', '横スクロールなしで読める', 'DOCX'),
      dl('pc_docx_url', 'Word（A4 印刷用）', '提出・回覧向けのカルテ', 'DOCX'),
      dl('csv_url', 'スポット台帳', '緯度経度つき。Excel やマイマップへ', 'CSV'),
      dl('kml_url', 'Google マイマップ用', 'マイマップ・Google Earth に取り込む', 'KML'),
      dl('geojson_url', '地図データ', '地理院地図・QGIS などで開く', 'GeoJSON'),
      dl('md_url', '調査ノート', 'Obsidian などのノートアプリへ', 'MD'),
      dl('map_url', '地図画像', '番号つきの俯瞰図', 'PNG'),
      dl('json_url', '調査データ全文', '機械処理・再利用向け', 'JSON'));
    const driveLine = isHttp(job.drive_url)
      ? h('p', { style: 'margin:10px 0 0' }, ext(job.drive_url, 'Google ドライブの納品フォルダを開く', 'btn sm', 'out'))
      : (job.drive_status && job.drive_status.startsWith('failed')
        ? h('div', { class: 'notice warn', style: 'margin-top:10px', text: `Google ドライブへの納品に失敗しました: ${job.drive_status.replace(/^failed:\s*/, '')}` })
        : null);

    const sources = meta.sources.length ? [
      h('h2', { class: 'section', text: `調査の出典（${meta.sources.length}件）` }),
      h('details', { class: 'fold' }, h('summary', { text: '参照したページを表示' }),
        h('ol', { class: 'sources' }, meta.sources.map((s) => h('li', null, ext(s.uri, s.title)))),
        meta.search_queries.length ? h('p', { class: 'small muted', text: '検索に使った言葉: ' + meta.search_queries.join(' / ') }) : null)] : null;
    const excluded = (meta.area_excluded || []).length
      ? h('details', { class: 'fold' }, h('summary', { text: `エリア外として除外した ${meta.area_excluded.length} 件` }),
          h('ul', { class: 'small muted' }, meta.area_excluded.map((s) => h('li', { text: `${s.name}（${s.address || '住所不明'}${s.distance_km ? ` / 約${s.distance_km}km` : ''}）` }))))
      : null;

    // 地図は「一覧を見ているあいだ」だけ画面に貼り付ける。保存や出典の欄まで付いてこないよう、
    // 地図と一覧だけを 1 つの枠 (report-layout) に入れる。
    const listColumn = h('div', null,
      h('div', { class: 'list-tools' }, inSearch, h('div', { class: 'row' }, filterBox, h('span', { class: 'grow' }), sortSelect, countLine)),
      listBox,
      excluded);
    const rest = h('div', { class: 'report-rest' },
      routeBox,
      h('h2', { class: 'section', text: '持ち出す・保存する' }), downloads, driveLine,
      sources,
      h('p', { class: 'small muted', style: 'margin-top:24px', text: `調査日 ${meta.scouted_at} ・ 所要 ${job.elapsed_seconds} 秒 ・ 地図: 国土地理院（地理院タイル）。掲載内容は訪問前に公式情報でご確認ください。` }));

    mount(h('div', { class: 'page wide' },
      h('div', { class: 'report-head' },
        canEdit ? h('a', { class: 'back', href: '/history', 'data-link': true }, icon('back'), '履歴') : h('span', { class: 'small muted', text: '共有されたレポート（閲覧のみ）' }),
        h('h1', { class: 'title report-title' }, meta.area, h('span', { class: 'x', text: '×' }), meta.theme),
        facts,
        h('div', { class: 'report-actions' }, reviewTotal ? h('button', { class: 'btn sm', type: 'button', title: '全施設の口コミを出典つきでまとめて読みます', onclick: () => openReviews() }, icon('quote'), `口コミ一覧（${reviewTotal}件）`) : null, photoTotal ? h('button', { class: 'btn sm', type: 'button', title: '全施設の写真を、取得元のページと一緒に確かめます', onclick: () => openPhotos() }, icon('photo'), `写真一覧（${photoTotal}枚）`) : null, canEdit ? pinBtn : null, canEdit ? shareBtn : null, textBtn, canEdit ? redoBtn : null, canEdit ? deleteBtn : null)),
      overview,
      h('div', { class: 'report-layout' }, mappable.length ? mapWrap : null, listColumn),
      rest));

    // ---- 地図の初期化 (要素を画面に置いてから)
    function toggleMap() {
      const collapsed = mapWrap.classList.toggle('collapsed');
      drawMapTools();
      if (!collapsed && mapState) setTimeout(() => mapState.map.invalidateSize(), 60);
    }
    function drawMapTools() {
      const collapsed = mapWrap.classList.contains('collapsed');
      mapTools.replaceChildren(
        ...Object.entries(TILE_LAYERS).map(([key, def]) => h('button', {
          class: 'layer', type: 'button', text: def.label, 'aria-pressed': String(mapState && mapState.layerKey === key),
          onclick: () => setLayer(key),
        })),
        h('button', { class: 'layer', type: 'button', text: '全体', title: 'すべてのピンが入るように表示', onclick: fitAll }),
        h('button', { class: 'toggle-map', type: 'button', text: collapsed ? '地図を表示' : '隠す', onclick: toggleMap }));
    }
    function setLayer(key) {
      if (!mapState) return;
      if (mapState.layer) mapState.map.removeLayer(mapState.layer);
      const def = TILE_LAYERS[key];
      mapState.layer = L.tileLayer(def.url, { maxZoom: 19, maxNativeZoom: def.maxNativeZoom, attribution: GSI_ATTRIBUTION }).addTo(mapState.map);
      mapState.layerKey = key;
      drawMapTools();
    }
    function fitAll() {
      if (!mapState) return;
      mapState.map.fitBounds(L.latLngBounds(mappable.map((s) => [s.lat, s.lon])).pad(0.18), { maxZoom: 17 });
    }

    if (mappable.length && typeof L !== 'undefined') {
      // スマホ幅では、ページを送るつもりのホイール操作で地図が縮尺を変えないようにする
      const map = L.map(mapEl, { zoomControl: true, scrollWheelZoom: window.matchMedia('(min-width: 1000px)').matches });
      map.attributionControl.setPrefix(false);
      mapState = { map, markers: new Map(), layer: null, layerKey: null };
      mappable.forEach((spot) => {
        const marker = L.marker([spot.lat, spot.lon], {
          icon: L.divIcon({ className: '', html: `<div class="pin">${Number(spot.rank)}</div>`, iconSize: [28, 28], iconAnchor: [14, 14] }),
          keyboard: false,
        }).addTo(map);
        marker.bindTooltip(`${spot.rank}. ${spot.name}`, { direction: 'top', offset: [0, -14] });
        marker.on('click', () => focusSpot(spot.sid, { scroll: true }));
        mapState.markers.set(spot.sid, marker);
      });
      setLayer('pale');
      fitAll();
    } else if (mappable.length) {
      mapWrap.replaceChildren(h('div', { class: 'notice warn', text: '地図部品を読み込めませんでした。一覧とダウンロードは利用できます。' }));
    }
    drawMapTools();
    drawList();

    const anchor = decodeURIComponent(location.hash.replace(/^#/, ''));
    if (anchor && spots.some((s) => s.sid === anchor)) setTimeout(() => focusSpot(anchor, { pan: true, scroll: true }), 150);
  }

  // ------------------------------------------------------------------ 設定
  const settingsDialog = document.getElementById('settingsDialog');
  const settingsKey = document.getElementById('settingsKey');
  const settingsMessage = document.getElementById('settingsMessage');

  function drawSettingsStatus() {
    const box = document.getElementById('settingsStatus');
    const rows = [['バージョン', document.body.dataset.version || '']];
    if (state.session) {
      rows.push(['保管', state.session.storage === 'persistent'
        ? `永続（最大 ${state.session.max_reports} 件）` : `一時（再起動で消えます・直近 ${state.session.max_reports} 件）`]);
      rows.push(['保管中のレポート', `${state.session.reports_count} 件`]);
      rows.push(['Google ドライブ納品', state.session.drive_configured ? '有効' : '未設定']);
    }
    box.replaceChildren(...rows.flatMap(([k, v]) => [h('dt', { text: k }), h('dd', { text: v })]));
  }

  function openSettings() {
    settingsKey.value = keyStore.get();
    document.getElementById('settingsRemember').checked = keyStore.get() ? keyStore.isRemembered() : true;
    settingsMessage.textContent = '';
    drawSettingsStatus();
    settingsDialog.showModal();
  }

  document.getElementById('settingsBtn').addEventListener('click', openSettings);
  document.getElementById('settingsClose').addEventListener('click', () => settingsDialog.close());
  document.getElementById('settingsForget').addEventListener('click', async () => {
    keyStore.clear();
    invalidateLists();
    await ensureSession(true);
    settingsDialog.close();
    toast('この端末からアクセスキーを消去しました');
    render();
  });
  document.getElementById('settingsForm').addEventListener('submit', async (event) => {
    event.preventDefault();
    const key = settingsKey.value;
    if (!key) { settingsMessage.textContent = 'アクセスキーを入力してください。'; return; }
    settingsMessage.textContent = '確認しています…';
    try {
      await api('/api/session', { key });
    } catch (e) {
      settingsMessage.textContent = e.status === 401 ? 'アクセスキーが違います。' : e.message;
      return;
    }
    keyStore.set(key, document.getElementById('settingsRemember').checked);
    invalidateLists();
    await ensureSession(true);
    settingsDialog.close();
    toast('アクセスキーを確認しました');
    render();
  });

  // ------------------------------------------------------------------ 起動
  if ('serviceWorker' in navigator) {
    window.addEventListener('load', () => navigator.serviceWorker.register('/sw.js').catch(() => { /* 非対応環境では通常のサイトとして動く */ }));
  }
  ensureSession();
  render();
})();
