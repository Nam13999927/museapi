/* Muse2API Cookie Import — read muse.ai cookies and POST them to muse2api.
 *
 * Key point: use chrome.cookies rather than document.cookie.
 * muse.ai session cookies (hatch_sess / hatch_vml) are httpOnly, so page JS
 * cannot read them; only the browser extension cookies API can.
 * hatch_gw is a re-issuable routing cache and must not block account import.
 */

const $ = (id) => document.getElementById(id);
const STORE = 'muse2api_ext_cfg';

const ESSENTIAL = ['hatch_sess'];

/* ================= UI Language (English source -> Vietnamese / Chinese) ================= */
const LANG_STORE = 'muse2api_lang';
const LANG = (() => {
  try {
    const v = localStorage.getItem(LANG_STORE);
    if (v === 'vi' || v === 'en' || v === 'zh') return v;
  } catch (e) {}
  return 'vi';
})();
function setLang(v) {
  const next = (v === 'en' || v === 'zh') ? v : 'vi';
  try { localStorage.setItem(LANG_STORE, next); } catch (e) {}
  location.reload();
}

const I18N_VI = {
  'Muse2API Cookie Import': 'Nhập Cookie Muse2API',
  'Sync the muse.ai login session from this browser to your muse2api service in one click.':
    'Đồng bộ phiên đăng nhập muse.ai từ trình duyệt này sang dịch vụ muse2api chỉ với một cú nhấp.',
  'Service URL (BASE URL)': 'Địa chỉ dịch vụ (BASE URL)',
  'Account label (optional)': 'Nhãn tài khoản (tùy chọn)',
  'e.g. muse-main': 'ví dụ: muse-main',
  'Read and import': 'Đọc & Nhập',
  'Please enter the service URL first': 'Vui lòng nhập địa chỉ dịch vụ trước',
  'Please enter the API Key first': 'Vui lòng nhập API Key trước',
  'Reading muse.ai cookies…': 'Đang đọc cookie muse.ai…',
  "Cannot identify the current window's cookie store. Open the extension in the window signed in to Muse, and allow it in Incognito/InPrivate mode if needed.":
    'Không xác định được kho cookie của cửa sổ hiện tại. Hãy mở tiện ích ở cửa sổ đã đăng nhập Muse và bật quyền chạy ở chế độ Ẩn danh/InPrivate nếu cần.',
  'Reading muse.ai cookies from the current {window} window…': 'Đang đọc cookie muse.ai từ cửa sổ {window} hiện tại…',
  'Incognito/InPrivate': 'Ẩn danh/InPrivate',
  'regular': 'thông thường',
  '\nCookie source: current {window} window. Import only saves the session; test the account on the admin page.':
    '\nNguồn cookie: cửa sổ {window} hiện tại. Nhập chỉ lưu phiên; hãy kiểm tra tài khoản trên trang Quản trị.',
  'No muse.ai cookies found.\nOpen and log in to https://muse.ai/ in this browser first, then click again.':
    'Không tìm thấy cookie muse.ai.\nHãy mở và đăng nhập https://muse.ai/ trên trình duyệt này trước rồi bấm lại.',
  'Read {n} cookies, but missing core items such as: {missing}\nThe login session could not be read. Check this browser\'s login and extension permissions.':
    'Đã đọc {n} cookie nhưng thiếu mục cốt lõi: {missing}\nKhông đọc được phiên đăng nhập. Hãy kiểm tra trạng thái đăng nhập và quyền tiện ích.',
  'Read {n} cookies, uploading to {base} …': 'Đã đọc {n} cookie, đang tải lên {base} …',
  'Invalid API Key (the service returned 401).\nCopy the correct API Key from the top of the "Account Pool" tab on the admin page.':
    'API Key không đúng (dịch vụ trả về 401).\nHãy sao chép đúng API Key ở đầu tab "Kho tài khoản" trên trang Quản trị.',
  'Import failed: HTTP {status}\n{body}': 'Nhập thất bại: HTTP {status}\n{body}',
  '(auto)': '(tự động)',
  'unknown': 'không rõ',
  '✓ Imported successfully\nAccount label: {label}\nAccount ID: {id}\nCookie count: {count}\nValid until: {expires}\n':
    '✓ Nhập thành công\nNhãn tài khoản: {label}\nID tài khoản: {id}\nSố cookie: {count}\nHiệu lực đến: {expires}\n',
  '\nNote: {warning}': '\nLưu ý: {warning}',
  'Something went wrong: {msg}\n\nCommon causes:\n· The service URL is wrong or the service is not running\n· The URL is not https (or the certificate is not trusted)\n· The browser blocked the cross-origin request':
    'Đã xảy ra lỗi: {msg}\n\nNguyên nhân thường gặp:\n· Sai địa chỉ dịch vụ hoặc dịch vụ chưa chạy\n· Địa chỉ không phải https (hoặc chứng chỉ chưa được tin cậy)\n· Trình duyệt chặn yêu cầu khác nguồn (CORS)',
  'No cookies could be parsed; please check the format': 'Không phân tích được cookie nào; vui lòng kiểm tra lại định dạng',
  'API key is missing or invalid (provide x-api-key or Authorization: Bearer)': 'API key bị thiếu hoặc không hợp lệ',
};

const I18N_ZH = {
  'Muse2API Cookie Import': 'Muse2API Cookie 导入',
  'Sync the muse.ai login session from this browser to your muse2api service in one click.':
    '把当前浏览器里 muse.ai 的登录态，一键同步到你的 muse2api 服务。',
  'Service URL (BASE URL)': '服务地址（BASE URL）',
  'Account label (optional)': '账号标签（可留空）',
  'e.g. muse-main': '例如 muse-main',
  'Read and import': '读取并导入',
  'Please enter the service URL first': '请先填服务地址',
  'Please enter the API Key first': '请先填 API Key',
  'Reading muse.ai cookies…': '正在读取 muse.ai 的 Cookie…',
  "Cannot identify the current window's cookie store. Open the extension in the window signed in to Muse, and allow it in Incognito/InPrivate mode if needed.":
    '无法确认当前窗口的 Cookie 存储区。请在已登录 Muse 的窗口中打开扩展，并确认已允许扩展在无痕/InPrivate 模式运行。',
  'Reading muse.ai cookies from the current {window} window…': '正在读取当前{window}窗口的 muse.ai Cookie…',
  'Incognito/InPrivate': '无痕/InPrivate',
  'regular': '普通',
  '\nCookie source: current {window} window. Import only saves the session; test the account on the admin page.':
    '\nCookie 来源：当前{window}窗口。导入仅保存登录态，请到管理页测试账号。',
  'No muse.ai cookies found.\nOpen and log in to https://muse.ai/ in this browser first, then click again.':
    '没读到 muse.ai 的 Cookie。\n请先在这个浏览器里打开并登录 https://muse.ai/ ，再回来点一次。',
  'Read {n} cookies, but missing core items such as: {missing}\nThe login session could not be read. Check this browser\'s login and extension permissions.':
    '读到 {n} 条 Cookie，但缺核心项：{missing}\n未读到登录会话，请检查当前浏览器的登录状态和扩展权限。',
  'Read {n} cookies, uploading to {base} …': '读到 {n} 条 Cookie，正在上传到 {base} …',
  'Invalid API Key (the service returned 401).\nCopy the correct API Key from the top of the "Account Pool" tab on the admin page.':
    'API Key 不对（服务返回 401）。\n请到管理页「账号池」页顶部复制正确的 API Key。',
  'Import failed: HTTP {status}\n{body}': '导入失败：HTTP {status}\n{body}',
  '(auto)': '(自动)',
  'unknown': '未知',
  '✓ Imported successfully\nAccount label: {label}\nAccount ID: {id}\nCookie count: {count}\nValid until: {expires}\n':
    '✓ 导入成功\n账号标签：{label}\n账号 ID：{id}\nCookie 条数：{count}\n有效期到：{expires}\n',
  '\nNote: {warning}': '\n注意：{warning}',
  'Something went wrong: {msg}\n\nCommon causes:\n· The service URL is wrong or the service is not running\n· The URL is not https (or the certificate is not trusted)\n· The browser blocked the cross-origin request':
    '出错了：{msg}\n\n常见原因：\n· 服务地址填错或服务没启动\n· 这个地址不是 https（或证书不被信任）\n· 浏览器拦截了跨域请求',
  'No cookies could be parsed; please check the format': '未解析到任何 cookie，请检查格式',
  'API key is missing or invalid (provide x-api-key or Authorization: Bearer)': 'API key 无效或缺失',
};

const I18N_VI_HTML = {
  steps: '<b>Trước khi bắt đầu, hãy kiểm tra 2 điều sau:</b><br>\n'
    + '    1. Bạn đã đăng nhập <a href="https://muse.ai/" target="_blank"\n'
    + '       style="color:#4f8cff">muse.ai</a> trong <b>trình duyệt này</b> (thấy giao diện chat).<br>\n'
    + '    2. Đã điền Địa chỉ dịch vụ và API Key ở trên (có thể sao chép ở đầu tab "Kho tài khoản" trên trang Quản trị muse2api).',
  foot: 'Tiện ích này chỉ làm một việc: dùng API <code>chrome.cookies</code> của trình duyệt để đọc\n'
    + '    cookie của muse.ai (bao gồm cả httpOnly) và gửi POST tới địa chỉ dịch vụ bạn đã nhập.\n'
    + '    Không thu thập hay gửi dữ liệu lên bất kỳ máy chủ bên thứ ba nào.',
};

const I18N_ZH_HTML = {
  steps: '<b>用之前先确认两件事：</b><br>\n'
    + '    1. 你已经在<b>这个浏览器</b>里登录了 <a href="https://muse.ai/" target="_blank"\n'
    + '       style="color:#4f8cff">muse.ai</a>（能看到聊天界面）。<br>\n'
    + '    2. 上面的服务地址和 API Key 已填好（在 muse2api 管理页「账号池」页顶部可以复制）。',
  foot: '本扩展只做一件事：用浏览器的 <code>chrome.cookies</code> 接口读取 muse.ai 的\n'
    + '    Cookie（能读到 httpOnly 的那些），POST 到你填的服务地址。\n'
    + '    不收集、不上传到任何第三方服务器。',
};

const I18N_VI_PATTERNS = [
  [/^Missing core cookies: (.*?); this account may not be able to generate$/s, 'Thiếu cookie cốt lõi: $1; tài khoản này có thể không tạo được'],
];

const I18N_ZH_PATTERNS = [
  [/^Missing core cookies: (.*?); this account may not be able to generate$/s, '缺少核心 cookie：$1，该账号可能无法生成'],
];

function t(s, vars) {
  let out = s;
  if (typeof s === 'string' && LANG !== 'en') {
    const dict = LANG === 'vi' ? I18N_VI : I18N_ZH;
    const patterns = LANG === 'vi' ? I18N_VI_PATTERNS : I18N_ZH_PATTERNS;
    if (Object.prototype.hasOwnProperty.call(dict, s)) out = dict[s];
    else for (const [re, rep] of patterns) if (re.test(s)) { out = s.replace(re, rep); break; }
  }
  if (vars) out = out.replace(/\{(\w+)\}/g, (m, k) => (k in vars ? String(vars[k]) : m));
  return out;
}

function applyLang() {
  $('langSel').value = LANG;
  if (LANG === 'en') {
    document.documentElement.lang = 'en';
    return;
  }
  document.documentElement.lang = LANG === 'zh' ? 'zh-CN' : 'vi';
  document.title = t(document.title);
  const htmlDict = LANG === 'vi' ? I18N_VI_HTML : I18N_ZH_HTML;
  document.querySelectorAll('[data-i18n]').forEach((el) => {
    const html = htmlDict[el.dataset.i18n];
    if (html) el.innerHTML = html;
  });
  document.querySelectorAll('[data-i18n-text]').forEach((el) => {
    el.textContent = t(el.textContent.trim());
  });
  document.querySelectorAll('[placeholder]').forEach((el) => {
    el.placeholder = t(el.placeholder);
  });
}

function log(msg, cls) {
  const el = $('log');
  el.className = 'show';
  if (cls) {
    const span = document.createElement('span');
    span.className = cls;
    span.textContent = String(msg ?? '');
    el.replaceChildren(span);
  } else {
    el.textContent = String(msg ?? '');
  }
}

/* Normalize service URL: strip trailing slashes and /v1 suffix */
function normBase(v) {
  let s = (v || '').trim();
  if (!s) return '';
  if (!/^https?:\/\//i.test(s)) s = 'https://' + s;
  s = s.replace(/\/+$/, '');
  s = s.replace(/\/v1$/i, '');
  return s;
}

async function loadCfg() {
  const o = await chrome.storage.local.get(STORE);
  const c = o[STORE] || {};
  if (c.base) $('base').value = c.base;
  if (c.key) $('key').value = c.key;
  if (c.label) $('label').value = c.label;
  if (!c.base) {
    try {
      const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
      const u = tab && tab.url ? new URL(tab.url) : null;
      if (u && /\/admin/.test(u.pathname)) {
        $('base').value = u.origin;
        const k = new URLSearchParams(u.search).get('key');
        if (k) $('key').value = k;
      }
    } catch (e) { /* ignore */ }
  }
}

async function saveCfg() {
  await chrome.storage.local.set({
    [STORE]: {
      base: normBase($('base').value),
      key: $('key').value.trim(),
      label: $('label').value.trim(),
    },
  });
}

async function grabCookies() {
  // A spanning extension shares its regular context with incognito windows.
  // Select the active tab's store explicitly; never guess or fall back.
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const stores = await chrome.cookies.getAllCookieStores();
  const store = tab && stores.find((s) => s.tabIds.includes(tab.id));
  if (!store) {
    throw new Error(t("Cannot identify the current window's cookie store. Open the extension in the window signed in to Muse, and allow it in Incognito/InPrivate mode if needed."));
  }
  const windowKind = t(tab.incognito ? 'Incognito/InPrivate' : 'regular');
  log(t('Reading muse.ai cookies from the current {window} window…', { window: windowKind }));
  const all = await chrome.cookies.getAll({ url: 'https://muse.ai/api/session', storeId: store.id });
  const out = Object.create(null), exp = Object.create(null);
  for (const c of all) {
    if (Object.prototype.hasOwnProperty.call(out, c.name)) continue;
    out[c.name] = c.value;
    if (c.expirationDate) exp[c.name] = Math.floor(c.expirationDate);
  }
  return { cookies: out, expires: exp, windowKind };
}

async function run() {
  const base = normBase($('base').value);
  const key = $('key').value.trim();
  const label = $('label').value.trim();

  if (!base) return log(t('Please enter the service URL first'), 'bad');
  if (!key) return log(t('Please enter the API Key first'), 'bad');

  $('go').disabled = true;
  log(t('Reading muse.ai cookies…'));

  try {
    const { cookies, expires, windowKind } = await grabCookies();
    const names = Object.keys(cookies);
    if (!names.length) {
      return log(t('No muse.ai cookies found.\nOpen and log in to https://muse.ai/ in this browser first, then click again.'), 'bad');
    }
    const missing = ESSENTIAL.filter((n) => !cookies[n]);
    if (missing.length) {
      log(t("Read {n} cookies, but missing core items such as: {missing}\nThe login session could not be read. Check this browser's login and extension permissions.",
          { n: names.length, missing: missing.join(LANG === 'zh' ? '、' : ', ') }), 'warn');
      return;
    }

    log(t('Read {n} cookies, uploading to {base} …', { n: names.length, base }));

    const r = await fetch(base + '/admin/accounts', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Authorization': 'Bearer ' + key,
      },
      body: JSON.stringify({ label, cookies, expires }),
    });

    const text = await r.text();
    let data;
    try { data = JSON.parse(text); } catch (e) { data = { raw: text }; }

    if (r.status === 401) {
      return log(t('Invalid API Key (the service returned 401).\nCopy the correct API Key from the top of the "Account Pool" tab on the admin page.'), 'bad');
    }
    if (!r.ok) {
      const body = typeof data.detail === 'string' ? t(data.detail) : text.slice(0, 300);
      return log(t('Import failed: HTTP {status}\n{body}', { status: r.status, body }), 'bad');
    }

    const a = (data.added && data.added[0]) || {};
    await saveCfg();
    log(t('✓ Imported successfully\nAccount label: {label}\nAccount ID: {id}\nCookie count: {count}\nValid until: {expires}\n', {
          label: a.label || label || t('(auto)'),
          id: a.id || '?',
          count: a.cookie_count || names.length,
          expires: a.expires_at ? new Date(a.expires_at * 1000).toLocaleString() : t('unknown'),
        })
        + t('\nCookie source: current {window} window. Import only saves the session; test the account on the admin page.', { window: windowKind })
        + (data.warning ? t('\nNote: {warning}', { warning: t(data.warning) }) : ''), 'ok');
  } catch (e) {
    log(t('Something went wrong: {msg}\n\nCommon causes:\n· The service URL is wrong or the service is not running\n· The URL is not https (or the certificate is not trusted)\n· The browser blocked the cross-origin request',
        { msg: e && e.message ? e.message : String(e) }), 'bad');
  } finally {
    $('go').disabled = false;
  }
}

applyLang();
$('langSel').addEventListener('change', (e) => setLang(e.target.value));
$('go').addEventListener('click', run);
loadCfg();
