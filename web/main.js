import { Viewer, plan } from '/web/viewer.js';

const $ = id => document.getElementById(id);
const el = (tag, props = {}, ...kids) => { const n = Object.assign(document.createElement(tag), props); n.append(...kids); return n; };
const NAMES = { Exposure2012: '曝光', Contrast2012: '對比', Highlights2012: '亮部', Shadows2012: '陰影', Whites2012: '白色', Blacks2012: '黑色',
  Temperature: '色溫', Tint: '色調', Texture: '紋理', Clarity2012: '清晰度', Dehaze: '去朦朧', Vibrance: '鮮豔度', Saturation: '飽和度',
  MaskGroupBasedCorrections: '蒙版', CropTop: '裁切', CropLeft: '裁切', CropRight: '裁切', CropBottom: '裁切' };
const STATES = { submitted: '已送出，等待處理…', applying: '套用中…', verified: '已驗證寫回', cancelled: '已取消', expired: '失敗', conflict: '失敗', rolled_back: '失敗', needs_attention: '失敗' };

// ---- 金鑰與請求 ----
let token = new URLSearchParams(location.hash.slice(1)).get('t');
try { if (token) sessionStorage.setItem('t', token); else token = sessionStorage.getItem('t'); } catch { /* 無痕模式 */ }
history.replaceState(null, '', location.pathname);

async function api(path, body) {
  const r = await fetch('/api/' + path, { method: body ? 'POST' : 'GET', headers: { 'X-PhotoLooks-Token': token || '', 'Content-Type': 'application/json' }, body: body && JSON.stringify(body) });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || '服務沒有回應');
  return data;
}
let toastTimer;
function toast(text) { $('toast').textContent = text; $('toast').hidden = false; clearTimeout(toastTimer); toastTimer = setTimeout(() => $('toast').hidden = true, 5000); }
const guard = f => async (...a) => { try { return await f(...a); } catch (e) { toast(e.message === 'Failed to fetch' ? 'PhotoLooks 服務沒有在執行，請重新開啟 start.cmd' : e.message); } };

// ---- 狀態 ----
let list = [], data = null, sid = null, look = null, tab = 'ai', pending = null, shown = null;
let viewer, memory = {}, undo = [], redo = [], gesture = null, ref = 'source';
const store = { get(k, d) { try { return JSON.parse(localStorage.getItem('pl:' + k)) ?? d; } catch { return d; } }, set(k, v) { try { localStorage.setItem('pl:' + k, JSON.stringify(v)); } catch { /* 存不了就算了 */ } } };

let advisors = {}, source = store.get('source', 'claude');
const recipe = (id = look) => data && data.recipes.find(r => r.recipe_id === id);
const xys = () => { const r = recipe(); return memory[look] || (r ? { ...r.suggested } : { x: 100, y: 100, s: 100 }); };
const point = () => ({ look, ...xys() });

function put(v) { memory[look] = { x: v.x, y: v.y, s: v.s }; store.set('xys:' + sid, memory); render(); sendFocus(); }
function begin() { gesture = gesture || point(); }
function end() { // 一次操作（放開時）記一步
  const from = gesture; gesture = null; if (!from) return;
  if (JSON.stringify(from) !== JSON.stringify(point())) { undo.push(from); if (undo.length > 100) undo.shift(); redo = []; }
  render();
}
function step(from, to) { if (!from.length) return; to.push(point()); const p = from.pop(); look = p.look; put(p); drawCards(); }
function choose(id) { begin(); look = id; store.set('look:' + sid, id); put(xys()); end(); drawCards(); }

let focusTimer, exactTimer, lastFocus = 0;
function sendFocus() {
  if (!recipe()) return;
  const send = exact => { lastFocus = Date.now(); const { look: id, ...v } = point(); api(`sessions/${sid}/${exact ? 'exact' : 'focus'}`, { recipe_id: id, ...v }).catch(() => {}); };
  clearTimeout(focusTimer); clearTimeout(exactTimer);
  focusTimer = setTimeout(() => send(false), Math.max(0, 150 - (Date.now() - lastFocus)));
  if (data.render_mode !== 'economy') exactTimer = setTimeout(() => { const v = xys(); if (!gesture && v.s && (v.x || v.y)) send(true); }, 800);
}

// ---- 畫面 ----
let drawing = 0;
async function render() {
  if (!data) return;
  const r = recipe(), v = xys(), mine = ++drawing;
  $('xv').textContent = v.x; $('yv').textContent = v.y; $('sv').textContent = v.s; $('s').value = v.s;
  $('dot').style.left = v.x + '%'; $('dot').style.top = 100 - v.y + '%';
  $('sug').hidden = !r; if (r) { $('sug').style.left = r.suggested.x + '%'; $('sug').style.top = 100 - r.suggested.y + '%'; }
  $('pad').setAttribute('aria-valuetext', `色彩 ${v.x}，色調 ${v.y}`);
  $('undo').disabled = !undo.length; $('redo').disabled = !redo.length;
  document.querySelectorAll('[data-s]').forEach(b => b.setAttribute('aria-pressed', +b.dataset.s === v.s));
  const p = plan(data, r, v.x, v.y, v.s);
  if (!p) { badge(data.message || (data.state === 'awaiting_proposal' ? '照片還在準備…' : '正在產生第一張預覽…')); return; }
  $('exact').hidden = !(data.render_mode === 'economy' && !p.exact && v.s);
  try { await Promise.all([...p.mix.map(m => viewer.load(m[0])), viewer.load(p.exact), viewer.load(data.images.source)]); } catch (e) { return toast(e.message); }
  if (mine !== drawing) return; // 已有更新的位置
  viewer.compare = data.images.source; badge(p.label); viewer.show(p.mix, p.exact, p.sep); placeDivider(); tintPad(r).catch(() => {});
}
// 方盤底色：往右會偏向這個濾鏡實際造成的顏色
const tints = {};
async function average(key) {
  const img = new Image(); img.src = '/img/' + key; await img.decode();
  const c = document.createElement('canvas'); c.width = c.height = 16; const x = c.getContext('2d'); x.drawImage(img, 0, 0, 16, 16);
  const d = x.getImageData(0, 0, 16, 16).data, s = [0, 0, 0]; for (let i = 0; i < d.length; i++) if (i % 4 < 3) s[i % 4] += d[i] / 256; return s;
}
async function tintPad(r) {
  const base = data.images.base, n = r && Object.entries(data.nodes[r.recipe_id] || {}).filter(([k, v]) => v.img && +k.split(',')[0] >= .5).sort(([a], [b]) => Math.abs(a.split(',')[0] - 1) - Math.abs(b.split(',')[0] - 1))[0]; if (!n) { $('pad').style.removeProperty('--hue'); return; }
  const key = r.recipe_id + base;
  if (!tints[key]) {
    const [p, g] = await Promise.all([average(base), average(n[1].img)]), d = g.map((v, i) => v - p[i]), m = (d[0] + d[1] + d[2]) / 3, c = d.map(v => v - m), top = Math.max(...c.map(Math.abs), 1);
    tints[key] = `rgb(${c.map(v => Math.round(105 + v * Math.min(6, 30 / top))).join(' ')})`;
  }
  if (look === r.recipe_id) $('pad').style.setProperty('--hue', tints[key]);
}
function badge(t) { $('badge').textContent = t; }

function drawPanel() {
  const r = recipe(), req = data.request, busy = pending || (req && ['submitted', 'applying'].includes(req.state));
  $('filename').textContent = data.source.filename; document.title = data.source.filename + ' · PhotoLooks';
  $('lookname').textContent = r ? r.name : '尚未選擇風格';
  $('reason').textContent = r ? (r.reason || r.effect) : (data.message || data.scene.note);
  $('why').replaceChildren(...(r ? r.why : []).map(t => el('li', { textContent: t })));
  const warn = r ? [...r.warnings, ...(r.status === 'trial' ? ['試用風格：數值還沒經過你確認'] : [])] : [];
  $('warn').textContent = [data.state === 'blocked' ? data.message : '', ...warn].filter(Boolean).join('。');
  $('limits').textContent = r && r.limits ? '學不來的地方：' + r.limits : '';
  $('save').hidden = !r || !r.source || r.saved || !(r.customized || r.status === 'new');
  $('refbtn').hidden = !data.images.reference; if (ref === 'reference' && !data.images.reference) ref = 'source';
  document.querySelectorAll('[data-ref]').forEach(b => b.setAttribute('aria-pressed', b.dataset.ref === ref));
  $('mode').value = data.render_mode;
  const have = r ? Object.values(data.nodes[r.recipe_id] || {}).filter(n => n.img).length : 0;
  const need = data.render_mode === 'economy' ? 0 : 16;
  $('progress').textContent = r && have < need ? `這個風格 ${have}／${need} 張` : (r ? '預覽已備妥' : '');
  $('light').className = 'light' + (data.lightroom.ok ? '' : ' off');
  $('light').lastElementChild.textContent = data.lightroom.ok ? 'Lightroom 已連線' : data.lightroom.message;
  $('apply').disabled = !r || busy || data.state !== 'ready'; $('apply').textContent = busy ? '處理中…' : '套用到 Lightroom';
  const box = $('result'); box.className = ''; box.replaceChildren();
  if (busy) {
    box.append(STATES[(req && req.state) || 'submitted']);
    if (req && req.state === 'submitted') box.append(' ', el('button', { textContent: '取消', onclick: guard(() => api(`sessions/${sid}/cancel`, { request_id: req.request_id })) }));
  } else if (req) {
    box.className = req.state === 'verified' ? 'ok' : req.state === 'cancelled' ? '' : 'bad';
    const v = req.xys, done = recipe(req.recipe_id);
    box.append(req.state === 'verified' ? `${STATES.verified}：${done ? done.name : ''} ${v.x}/${v.y}/${v.s}` : `${STATES[req.state]}${req.message ? '：' + req.message : ''}`);
    if (req.detail && req.detail.length) box.append(el('ul', {}, ...req.detail.map(d => el('li', { textContent: d.expected === null && d.actual === null ? `${NAMES[d.key] || d.key} 有變動` : `${NAMES[d.key] || d.key}：${d.expected ?? '無'} → ${d.actual ?? '無'}` }))));
    if (req.code === 'TARGET_CHANGED') {
      const act = (action, text) => el('button', { textContent: text, onclick: guard(async () => { await api(`sessions/${sid}/resolve`, { action }); await refresh(); }) });
      box.append(el('div', { className: 'choices' }, act('rebase', '保留我的修改，當作新的底圖'), act('restore', '回到上次 PhotoLooks 的狀態'), act('abandon', '放棄這次套用')));
      if (box.dataset.seen !== req.request_id) { box.dataset.seen = req.request_id; requestAnimationFrame(() => $('panel').scrollTo(0, 1e5)); }
    }
  } else { box.append('會寫到虛擬副本，原圖不動'); box.title = data.work.name; };
  const img = data.images[ref] || data.images.source; if (img && !$('refimg').src.endsWith(img)) $('refimg').src = '/img/' + img;
}

const hsl = (h, s) => `hsl(${h} ${Math.min(60, 12 + s * 2)}% 34%)`;
const STATUS = { confirmed: '已定案', trial: '試用', saved: '我的', new: '新設計' };
function card(l, r) { // l 是濾鏡庫的資料（新設計還沒有），r 是這張照片上的配方
  const id = l && l.look_id, name = (l || r).name, status = l ? l.status : 'new', fav = id && data.favorites.includes(id), d = (l && l.direct) || {};
  let pic;
  if (r) {
    const g = r.suggested, n = (data.nodes[r.recipe_id] || {})[(g.x * g.s / 1e4).toFixed(4) + ',' + (g.y * g.s / 1e4).toFixed(4)], src = n && n.img;
    pic = src ? el('img', { className: 'pic', src: '/img/' + src, alt: '' }) : el('span', { className: 'pic swatch', textContent: n ? '產生失敗' : '產生中…' });
  } else {
    pic = el('span', { className: 'pic swatch', textContent: '示意色，點一下套用' });
    pic.style.background = `linear-gradient(135deg, ${hsl(d.SplitToningShadowHue ?? 200, d.SplitToningShadowSaturation ?? 0)}, ${hsl(d.SplitToningHighlightHue ?? 45, d.SplitToningHighlightSaturation ?? 0)})`;
  }
  const info = l || r, use = guard(async () => { const x = await api(`sessions/${sid}/use-look`, { look_id: id }); await refresh(); choose(x.recipe_id); });
  const kids = [el('button', { title: `${info.effect}\n適合：${info.fits || '未註明'}\n避免：${info.avoid || '未註明'}`, onclick: () => r ? choose(r.recipe_id) : use() }, pic,
    el('span', { className: 'name' }, el('span', { className: 'label', textContent: name }), el('em', { textContent: STATUS[status] || '' })))];
  if (id) kids.push(el('button', { className: 'star', textContent: fav ? '★' : '☆', title: fav ? '取消收藏' : '收藏', ariaLabel: `${fav ? '取消收藏' : '收藏'} ${name}`,
    onclick: guard(async () => { data.favorites = (await api(`looks/${id}/favorite`, { on: !fav })).favorites; drawCards(); }) }));
  if (tab === 'all' && status === 'saved') kids.push(el('button', { className: 'out', textContent: '移出', ariaLabel: `把 ${name} 移出濾鏡庫`,
    onclick: guard(async () => { if (!await confirmAsk(`把「${name}」移出濾鏡庫？已經套用過的照片不受影響。`, '移出')) return; await api(`looks/${id}/remove`, {}); await refresh(); }) }));
  if (r && r.primary && tab === 'ai') kids.push(el('span', { className: 'first', textContent: '首選' }));
  return el('div', { className: 'card' + (r && r.recipe_id === look ? ' on' : '') }, ...kids);
}
function drawCards() {
  const lib = Object.fromEntries(data.library.map(l => [l.look_id, l])), rank = { saved: 0, confirmed: 1, trial: 2 };
  document.querySelectorAll('[data-tab]').forEach(b => b.setAttribute('aria-selected', b.dataset.tab === tab));
  const label = (advisors[source] || {}).label || source;
  let cards = [], empty = '';
  if (tab === 'ai' || tab === 'ref') {
    const kind = tab === 'ai' ? 'ai' : 'reference';
    cards = data.recipes.filter(r => r.kind === kind && r.source === source).sort((a, b) => (a.rank || 99) - (b.rank || 99)).map(r => card(lib[r.look_id], r));
    empty = tab === 'ai' ? `想要專門為這張設計的濾鏡，按右邊的「請 AI 設計」（${label}，約半分鐘）。` : data.images.reference ? '按右邊的「照參考圖調色」開始。' : '';
  } else { // 同一個濾鏡在這張照片上可能有好幾個版本，優先顯示沒有客製的
    const by = {}; for (const r of [...data.recipes].sort((a, b) => !!b.source - !!a.source)) by[r.look_id] = r;
    const ids = tab === 'fav' ? data.favorites.filter(i => lib[i]) : data.library.map(l => l.look_id).sort((a, b) => rank[lib[a].status] - rank[lib[b].status]);
    cards = ids.map(i => card(lib[i], by[i])); empty = '還沒有收藏。按卡片右上角的星星就會放到這裡。';
  }
  if (data.recommend && data.recommend.state === 'running' && tab !== 'all' && tab !== 'fav') empty = 'AI 正在設計，完成後會出現在這裡。';
  const box = $('cards'), scroll = box.scrollLeft;
  if (tab === 'ref') cards.unshift(el('div', { className: 'refbox' }, ...(data.images.reference ? [el('img', { src: '/img/' + data.images.reference, alt: '參考圖' })] : []),
    el('div', {}, el('p', { textContent: data.images.reference ? 'AI 會學它的顏色和明暗。' : '選一張你喜歡的圖，AI 會把這張照片調成類似的顏色和明暗。可用 JPG、PNG、WebP。' }),
      el('button', { textContent: data.images.reference ? '換一張參考圖' : '選一張喜歡的圖', onclick: () => $('file').click() }))));
  const none = empty && cards.length === (tab === 'ref' ? 1 : 0) ? [el('p', { className: 'empty', textContent: empty })] : [];
  if (tab === 'ai') { // 秒推薦放前面，AI 設計放後面
    const quick = data.recipes.filter(r => r.kind === 'quick').sort((a, b) => a.order - b.order).map(r => card(lib[r.look_id], r));
    const group = (name, note, ...more) => el('div', { className: 'group-name' }, el('b', { textContent: name }), el('span', { textContent: note }), ...more);
    const again = el('button', { textContent: '重新挑', title: '濾鏡庫有新濾鏡時可以再挑一次', onclick: guard(async () => { await api(`sessions/${sid}/quick`, {}); await refresh(); }) });
    cards = [group('秒推薦', '從濾鏡庫挑，不用 AI', ...(quick.length ? [again] : [])), ...quick, group('AI 設計', '專為這張照片'), ...cards];
  }
  box.replaceChildren(...cards, ...none);
  box.scrollLeft = scroll;
  drawAdvisor();
}
function drawAdvisor() {
  const j = data.recommend, busy = j && j.state === 'running', a = advisors[source], name = k => (advisors[k] || {}).label || k, ref = tab === 'ref';
  $('advisor').hidden = tab !== 'ai' && !ref;
  const have = data.recipes.some(r => r.source === source && r.kind === (ref ? 'reference' : 'ai'));
  $('recommend').disabled = busy || data.state !== 'ready' || !data.images.base || !a || (ref && !data.images.reference);
  $('recommend').textContent = busy ? '處理中…' : ref ? (have ? '重新照參考圖調' : '照參考圖調色') : have ? '重新設計' : '請 AI 設計';
  $('advice').className = j && j.state === 'failed' ? 'bad' : '';
  $('advice').textContent = busy ? (j.stage || `${name(j.source)} 正在看照片，約需一兩分鐘，可以先繼續操作`) : j && j.message ? `${name(j.source)}：${j.message}` : a && !a.ready ? a.message : '';
}
function confirmAsk(text, yes = '送出', name = null) { // 給 name 時多一個輸入框，回傳輸入的文字
  return new Promise(done => {
    $('askt').textContent = text; $('askyes').textContent = yes; $('askname').hidden = name === null; $('askname').value = name || '';
    const d = $('ask'), end = v => { d.close(); done(v); }, ok = () => end(name === null ? true : $('askname').value.trim());
    $('askyes').onclick = ok; $('askno').onclick = () => end(false); d.oncancel = () => done(false);
    $('askname').onkeydown = e => { if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); ok(); } }; d.showModal(); if (name !== null) $('askname').select();
  });
}

// ---- 載入 ----
let loading = false, again = false;
const refresh = async () => {
  if (!sid) return;
  if (loading) { again = true; return; }
  loading = true;
  try {
    do {
      again = false;
      const d = await api('sessions/' + sid); if (d.session_id !== sid) return;
      const j = d.recommend || {}, fresh = shown !== null && j.recipe_id && j.recipe_id !== shown; shown = j.recipe_id || ''; data = d;
      if (pending && d.request && d.request.request_id === pending) pending = null;
      if (!recipe()) look = (d.recipes.find(r => r.primary) || d.recipes.find(r => r.order === 0) || d.recipes[0] || {}).recipe_id || null;
      if (fresh && recipe(j.recipe_id)) { drawPanel(); choose(j.recipe_id); drawPanel(); continue; } // AI 剛做好的，直接顯示
      drawPanel(); drawCards(); render();
    } while (again);
  } finally { loading = false; }
};
async function open(id) {
  sid = id; data = null; undo = []; redo = []; pending = null; shown = null; memory = store.get('xys:' + id, {}); look = store.get('look:' + id, null); store.set('last', id);
  viewer.zoom = false; $('zoom').setAttribute('aria-pressed', false); await refresh(); sendFocus();
}
async function loadList() {
  list = (await api('sessions')).sessions;
  $('photos').replaceChildren(...list.map(s => { const b = el('button', { onclick: guard(() => { menu(false); return open(s.session_id); }) }, s.thumb ? el('img', { src: '/img/' + s.thumb, alt: '' }) : '', s.filename); b.setAttribute('aria-current', s.session_id === sid); return b; }),
    el('button', { className: 'add', textContent: '＋ 加入 Lightroom 選取的照片', onclick: guard(addPhotos) }), el('small', { textContent: '先在 Lightroom 選 1–10 張。會為每張建立虛擬副本，原圖不動。' }));
}
async function addPhotos(e) {
  const b = e.target; b.disabled = true; b.textContent = '加入中…';
  try {
    const r = await api('photos/add-selected', {}); await loadList(); menu(false); await open(r.added[0]);
    toast(r.problems.length ? `有些照片沒有加入：${r.problems.join('；')}` : `已加入 ${r.added.length} 張`);
  } finally { b.disabled = false; b.textContent = '＋ 加入 Lightroom 選取的照片'; }
}
function menu(on) { $('photos').hidden = !on; $('photo').setAttribute('aria-expanded', on); }

// ---- 操作 ----
$('photo').onclick = guard(async () => { if ($('photos').hidden) await loadList(); menu($('photos').hidden); });
document.addEventListener('pointerdown', e => { if (!e.target.closest('#photos,#photo')) menu(false); });
$('undo').onclick = () => step(undo, redo); $('redo').onclick = () => step(redo, undo);
$('mode').onchange = guard(async e => { await api(`sessions/${sid}/render-mode`, { mode: e.target.value }); await refresh(); });
$('auto').onclick = () => { const r = recipe(); begin(); put(r ? r.suggested : { x: 100, y: 100, s: 100 }); end(); };
$('exact').onclick = guard(() => { const { look: id, ...v } = point(); badge('正在產生 Lightroom 實際畫面…'); return api(`sessions/${sid}/exact`, { recipe_id: id, ...v }); });
$('apply').onclick = guard(async () => {
  const { look: id, ...v } = point(), rid = pending = crypto.randomUUID(); drawPanel();
  try { await api(`sessions/${sid}/confirm`, { request_id: rid, recipe_id: id, ...v }); } catch (e) { pending = null; drawPanel(); throw e; }
  await refresh();
});
$('quit').onclick = guard(async () => { await api('shutdown', {}); document.body.replaceChildren(el('p', { className: 'empty', textContent: 'PhotoLooks 已關閉。要再使用請開啟 start.cmd，這個分頁可以關掉。' })); });
document.querySelectorAll('[data-tab]').forEach(b => b.onclick = () => { tab = b.dataset.tab; drawCards(); });

$('source').onchange = e => { source = e.target.value; store.set('source', source); const first = data.recipes.find(r => r.source === source && r.kind === (tab === 'ref' ? 'reference' : 'ai')); if (first) choose(first.recipe_id); else drawCards(); };
$('recommend').onclick = guard(async () => {
  const a = advisors[source], kind = tab === 'ref' ? 'reference' : 'ai'; if (!a.ready) throw new Error(a.message);
  const old = data.recipes.some(r => r.source === source && r.kind === kind && !r.saved) ? `\n${a.label} 上次給這張、還沒存進濾鏡庫的結果會被換掉。` : '';
  const what = kind === 'reference' ? `會把這張照片和參考圖的縮圖（不含檔名和拍攝資訊）傳給 ${a.vendor}。AI 會先調一版，再拿成品比對修正，通常用 2 次 ${a.label} 額度。`
    : `會把這張照片的縮圖（不含檔名和拍攝資訊）傳給 ${a.vendor}，並使用你的 ${a.label} 額度。`;
  if (!await confirmAsk(what + old)) return;
  await api(`sessions/${sid}/recommend`, { source, kind }); await refresh();
});
$('save').onclick = guard(async () => {
  const r = recipe(), v = xys(), name = await confirmAsk('存進濾鏡庫，之後任何照片都能用，AI 也會參考它。\n會用你現在調的位置和濃度當建議值。', '儲存', r.name);
  if (name === false) return;
  await api(`sessions/${sid}/save-look`, { recipe_id: r.recipe_id, name, ...v }); await refresh(); toast(`已存進濾鏡庫：${name}`);
});
$('file').onchange = guard(async e => {
  const f = e.target.files[0], to = sid; e.target.value = ''; if (!f) return;
  if (f.size > 60 * 2 ** 20) throw new Error('參考圖不能超過 60 MB');
  const r = await fetch(`/api/sessions/${to}/reference`, { method: 'POST', headers: { 'X-PhotoLooks-Token': token || '', 'Content-Type': 'application/octet-stream' }, body: f });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || '參考圖加入失敗');
  await refresh(); $('refbtn').click();
});

const pad = $('pad');
const padTo = e => { const r = pad.getBoundingClientRect(), c = v => Math.round(100 * Math.max(0, Math.min(1, v))); put({ ...xys(), x: c((e.clientX - r.left) / r.width), y: c(1 - (e.clientY - r.top) / r.height) }); };
pad.onpointerdown = e => { pad.setPointerCapture(e.pointerId); begin(); padTo(e); };
pad.onpointermove = e => { if (pad.hasPointerCapture(e.pointerId)) padTo(e); };
pad.onpointerup = pad.onpointercancel = e => { if (gesture) { end(); sendFocus(); } };
pad.onkeydown = e => {
  const d = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1] }[e.key]; if (!d) return;
  e.preventDefault(); const k = e.shiftKey ? 10 : 1, v = xys(), c = n => Math.max(0, Math.min(100, n)); begin(); put({ ...v, x: c(v.x + d[0] * k), y: c(v.y + d[1] * k) });
};
pad.onkeyup = () => { if (gesture) { end(); sendFocus(); } }; pad.onblur = () => end();

const slider = $('s');
slider.oninput = () => { begin(); put({ ...xys(), s: +slider.value }); };
slider.onchange = () => { end(); sendFocus(); };
slider.ondblclick = () => { begin(); put({ ...xys(), s: 100 }); end(); };
slider.onkeydown = e => { const d = { ArrowLeft: -10, ArrowDown: -10, ArrowRight: 10, ArrowUp: 10 }[e.key]; if (d && e.shiftKey) { e.preventDefault(); begin(); put({ ...xys(), s: Math.max(0, Math.min(150, xys().s + d)) }); end(); } };
document.querySelectorAll('[data-s]').forEach(b => b.onclick = () => { begin(); put({ ...xys(), s: +b.dataset.s }); end(); });
document.addEventListener('keydown', e => { if (!e.ctrlKey) return; if (e.key === 'z') { e.preventDefault(); step(undo, redo); } if (e.key === 'y') { e.preventDefault(); step(redo, undo); } });

// 大圖：長按看原圖、放大後拖曳、分割比較
const stage = $('stage'); let splitOn = false, splitF = .5, hold, drag;
function placeDivider() {
  $('divider').hidden = !splitOn; $('tip').hidden = !viewer.mix; if (!viewer.mix) return;
  if (splitOn) { const x = splitF * stage.clientWidth; $('divider').style.left = x + 'px'; viewer.splitAt = x; } else if (viewer.splitAt !== Infinity) viewer.splitAt = null;
  viewer.draw();
}
$('split').onclick = () => { splitOn = !splitOn; $('split').setAttribute('aria-pressed', splitOn); placeDivider(); };
$('zoom').onclick = () => { viewer.zoom = !viewer.zoom; viewer.pan = [0, 0]; $('zoom').setAttribute('aria-pressed', viewer.zoom); viewer.draw(); };
$('divider').onpointerdown = e => { e.stopPropagation(); $('divider').setPointerCapture(e.pointerId); };
$('divider').onpointermove = e => { if ($('divider').hasPointerCapture(e.pointerId)) { const r = stage.getBoundingClientRect(); splitF = Math.max(.02, Math.min(.98, (e.clientX - r.left) / r.width)); placeDivider(); } };
const release = () => { clearTimeout(hold); drag = null; if (viewer.splitAt === Infinity) { viewer.splitAt = null; $('hold').hidden = true; placeDivider(); } };
$('view').onpointerdown = e => { if (e.button) return; $('view').setPointerCapture(e.pointerId); drag = [e.clientX, e.clientY, ...viewer.pan]; hold = setTimeout(() => { viewer.splitAt = Infinity; $('hold').hidden = false; viewer.draw(); }, 250); };
$('view').onpointermove = e => { if (!drag) return; const dx = e.clientX - drag[0], dy = e.clientY - drag[1]; if (viewer.zoom && viewer.splitAt !== Infinity && Math.hypot(dx, dy) > 4) { clearTimeout(hold); viewer.pan = [drag[2] + dx, drag[3] + dy]; viewer.draw(); } };
$('view').onpointerup = $('view').onpointercancel = release;
addEventListener('resize', placeDivider);

// 左上浮窗
const float = $('float'), box = store.get('float', {});
const placeFloat = () => { box.x = Math.max(0, Math.min(stage.clientWidth - 90, box.x ?? 14)); box.y = Math.max(0, Math.min(stage.clientHeight - 44, box.y ?? 14)); float.style.left = box.x + 'px'; float.style.top = box.y + 'px'; if (box.w) float.style.width = box.w + 'px'; float.classList.toggle('folded', !!box.folded); $('fold').textContent = box.folded ? '＋' : '–'; };
const dragger = (node, move) => { node.addEventListener('pointerdown', e => { if (e.target.closest('button')) return; node.setPointerCapture(e.pointerId); node.at = [e.clientX, e.clientY, box.x, box.y, float.offsetWidth]; }); node.addEventListener('pointermove', e => { if (node.hasPointerCapture(e.pointerId)) { move(e.clientX - node.at[0], e.clientY - node.at[1], node.at); placeFloat(); } }); node.addEventListener('pointerup', () => store.set('float', box)); };
dragger(float.querySelector('.bar'), (dx, dy, a) => { box.x = a[2] + dx; box.y = a[3] + dy; });
dragger($('grip'), (dx, dy, a) => { box.w = Math.max(150, Math.min(700, a[4] + dx)); });
$('fold').onclick = () => { box.folded = !box.folded; placeFloat(); store.set('float', box); };
document.querySelectorAll('[data-ref]').forEach(b => b.onclick = () => { ref = b.dataset.ref; if (data) drawPanel(); });
addEventListener('resize', placeFloat);

guard(async () => {
  viewer = new Viewer($('view')); placeFloat();
  await api('auth', {});
  api('recommenders').then(r => { advisors = r; if (!r[source]) source = Object.keys(r)[0]; $('source').replaceChildren(...Object.entries(r).map(([k, v]) => el('option', { value: k, textContent: v.label }))); $('source').value = source; if (data) drawCards(); }).catch(() => {});
  await loadList();
  if (!list.length) badge('還沒有照片。在 Lightroom 選好照片，再點左上角加入');
  const last = store.get('last'); if (list.length) await open(list.some(s => s.session_id === last) ? last : list[0].session_id);
  const es = new EventSource('/api/events');
  es.onmessage = e => { const id = JSON.parse(e.data).session_id; if (!id || id === sid) guard(refresh)(); };
  es.onerror = () => { $('light').className = 'light off'; $('light').lastElementChild.textContent = 'PhotoLooks 服務中斷，重新連線中…'; };
  es.onopen = () => guard(refresh)();
})();
