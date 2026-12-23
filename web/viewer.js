// WebGL2 檢視器：把四張取樣圖依權重混合，再與實際渲染交叉淡入；支援縮放與分割比較。
const VERT = `#version 300 es
in vec2 p; uniform vec4 rect; out vec2 uv;
void main(){ uv = vec2(p.x, p.y); gl_Position = vec4(rect.xy + p * rect.zw, 0., 1.); }`;
const FRAG = `#version 300 es
precision highp float;
uniform sampler2D t0, t1, t2, t3, te, tc; uniform vec4 w; uniform float e; uniform float split; uniform vec3 sep; in vec2 uv; out vec4 o;
void main(){
  vec2 q = vec2(uv.x, 1. - uv.y);
  vec3 c = texture(t0,q).rgb*w.x + texture(t1,q).rgb*w.y + texture(t2,q).rgb*w.z + texture(t3,q).rgb*w.w;
  if (sep.z > .5) { // 只有原圖和一張成品：顏色照 x 混合、亮度照 y 混合
    const vec3 Y = vec3(.2126, .7152, .0722); vec3 p = texture(t0,q).rgb, g = texture(t1,q).rgb; float yp = dot(p, Y), yg = dot(g, Y);
    c = mix(p - yp, g - yg, sep.x) + mix(yp, yg, sep.y);
  }
  c = mix(clamp(c, 0., 1.), texture(te,q).rgb, e);
  if (gl_FragCoord.x < split) c = texture(tc,q).rgb;
  o = vec4(c, 1.);
}`;
const LIMIT = 36; // 約 250 MB

export class Viewer {
  constructor(canvas) {
    this.canvas = canvas;
    const gl = this.gl = canvas.getContext('webgl2', { antialias: false, alpha: false, preserveDrawingBuffer: true });
    if (!gl) throw new Error('這個瀏覽器不支援 WebGL2，請改用新版 Chrome 或 Edge');
    const prog = this.prog = gl.createProgram();
    for (const [type, src] of [[gl.VERTEX_SHADER, VERT], [gl.FRAGMENT_SHADER, FRAG]]) {
      const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
      gl.attachShader(prog, s);
    }
    gl.linkProgram(prog); gl.useProgram(prog);
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([0,0,1,0,0,1,1,1]), gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0); gl.bindAttribLocation(prog, 0, 'p');
    const loc = gl.getAttribLocation(prog, 'p'); gl.enableVertexAttribArray(loc); gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    this.u = Object.fromEntries(['rect','w','e','split','sep','t0','t1','t2','t3','te','tc'].map(n => [n, gl.getUniformLocation(prog, n)]));
    ['t0','t1','t2','t3','te','tc'].forEach((n, i) => gl.uniform1i(this.u[n], i));
    this.tex = new Map(); this.loading = new Map();
    this.mix = null; this.exact = null; this.fade = 0; this.compare = null; this.splitAt = null; this.zoom = false; this.pan = [0, 0];
    new ResizeObserver(() => this.draw()).observe(canvas);
  }
  has(key) { return this.tex.has(key); }
  load(key) {
    if (!key || this.tex.has(key)) return Promise.resolve();
    if (this.loading.has(key)) return this.loading.get(key);
    const job = fetch('/img/' + key).then(r => { if (!r.ok) throw new Error('圖片讀取失敗'); return r.blob(); })
      .then(b => createImageBitmap(b, { colorSpaceConversion: 'none' })).then(bmp => {
        const gl = this.gl, t = gl.createTexture();
        gl.activeTexture(gl.TEXTURE7); gl.bindTexture(gl.TEXTURE_2D, t);
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, bmp);
        gl.generateMipmap(gl.TEXTURE_2D);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
        this.tex.set(key, { t, w: bmp.width, h: bmp.height }); bmp.close(); this.evict();
      }).finally(() => this.loading.delete(key));
    this.loading.set(key, job);
    return job;
  }
  evict() {
    const busy = new Set([...(this.mix || []).map(m => m[0]), this.exact, this.compare]);
    for (const k of this.tex.keys()) {
      if (this.tex.size <= LIMIT) break;
      if (!busy.has(k)) { this.gl.deleteTexture(this.tex.get(k).t); this.tex.delete(k); }
    }
  }
  show(mix, exact, sep = null) {
    this.sep = sep;
    if (exact !== this.exact) {
      const from = this.exact ? 1 : 0;
      this.goal = exact ? 1 : 0;
      if (exact) { this.exact = exact; this.fade = 0; } else this.fade = from;
      this.t0 = performance.now(); this.f0 = this.fade;
      if (!this.running) { this.running = true; requestAnimationFrame(() => this.tick()); }
    }
    this.mix = mix; this.draw();
  }
  tick() {
    const k = matchMedia('(prefers-reduced-motion:reduce)').matches ? 1 : Math.min(1, (performance.now() - this.t0) / 120);
    this.fade = this.f0 + (this.goal - this.f0) * k; this.draw();
    if (k < 1) requestAnimationFrame(() => this.tick());
    else { this.running = false; if (!this.goal) this.exact = null; }
  }
  size() { const any = this.mix && this.tex.get(this.mix[0][0]); return any || { w: 3, h: 2 }; }
  rect() { // 照片在畫布上的位置（CSS 像素）
    const W = this.canvas.clientWidth, H = this.canvas.clientHeight, { w, h } = this.size(), dpr = devicePixelRatio || 1;
    const fit = Math.min((W - 24) / w, (H - 24) / h), k = this.zoom ? Math.max(1 / dpr, fit * 1.6) : fit;
    const rw = w * k, rh = h * k, clamp = (v, over) => Math.max(-Math.max(0, over) / 2, Math.min(Math.max(0, over) / 2, v));
    this.pan = this.zoom ? [clamp(this.pan[0], rw - W), clamp(this.pan[1], rh - H)] : [0, 0];
    return { x: (W - rw) / 2 + this.pan[0], y: (H - rh) / 2 + this.pan[1], w: rw, h: rh, W, H };
  }
  draw() {
    const gl = this.gl, dpr = devicePixelRatio || 1, c = this.canvas, W = Math.round(c.clientWidth * dpr), H = Math.round(c.clientHeight * dpr);
    if (c.width !== W || c.height !== H) { c.width = W; c.height = H; }
    gl.viewport(0, 0, W, H); gl.clearColor(.063, .063, .063, 1); gl.clear(gl.COLOR_BUFFER_BIT);
    const mix = this.mix; if (!mix || mix.some(m => !this.tex.has(m[0]))) return;
    const bind = (i, key) => { gl.activeTexture(gl.TEXTURE0 + i); gl.bindTexture(gl.TEXTURE_2D, this.tex.get(key).t); };
    const w = [0, 0, 0, 0];
    for (let i = 0; i < 4; i++) { const m = mix[Math.min(i, mix.length - 1)]; bind(i, m[0]); if (i < mix.length) w[i] = m[1]; }
    bind(4, this.exact && this.tex.has(this.exact) ? this.exact : mix[0][0]);
    bind(5, this.compare && this.tex.has(this.compare) ? this.compare : mix[0][0]);
    const r = this.rect();
    gl.uniform4f(this.u.rect, r.x / r.W * 2 - 1, 1 - (r.y + r.h) / r.H * 2, r.w / r.W * 2, r.h / r.H * 2);
    gl.uniform4fv(this.u.w, w); gl.uniform3f(this.u.sep, ...(this.sep ? [...this.sep, 1] : [0, 0, 0])); gl.uniform1f(this.u.e, this.exact && this.tex.has(this.exact) ? this.fade : 0);
    gl.uniform1f(this.u.split, this.splitAt === null || !this.compare ? -1 : (this.splitAt === Infinity ? 1e9 : this.splitAt * dpr));
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  }
}

export const nodeKey = (a, b) => a.toFixed(4) + ',' + b.toFixed(4);

// 決定畫面由哪些取樣圖組成。回傳 {mix:[[圖,權重]], exact, label}
export function plan(session, recipe, x, y, s) {
  const base = session.images.base; if (!base) return null;
  const a = x * s / 1e4, b = y * s / 1e4;
  if (!recipe || (a === 0 && b === 0)) return { mix: [[base, 1]], exact: null, label: 'Base · Lightroom 渲染 · 1600px' };
  const nodes = session.nodes[recipe.recipe_id] || {};
  const get = (i, j) => (i === 0 && j === 0) ? base : (nodes[nodeKey(i, j)] || {}).img;
  const real = get(a, b);
  // 由細到粗找四個角都算好的格子；超過 1 時最後才用 0–1 的格子往外推
  const spans = v => [[0, .5], [.5, 1], [1, 1.5], [0, 1], [.5, 1.5], [0, 1.5]].filter(([p, q]) => p <= v + 1e-9 && v <= q + 1e-9);
  const cells = spans(a).flatMap(p => spans(b).map(q => [p, q])).sort((m, n) => size(m) - size(n)); cells.push([[0, 1], [0, 1]]);
  for (const c of cells) {
    const [[a0, a1], [b0, b1]] = c, u = (a - a0) / (a1 - a0), v = (b - b0) / (b1 - b0);
    const mix = [[a0, b0, (1 - u) * (1 - v)], [a1, b0, u * (1 - v)], [a0, b1, (1 - u) * v], [a1, b1, u * v]].filter(k => Math.abs(k[2]) > 1e-6).map(k => [get(k[0], k[1]), k[2]]);
    if (mix.every(m => m[0])) return { mix, exact: real || null, label: real ? 'Lightroom 渲染 · 1600px' : size(c) < .3 ? '即時預覽（近似）· 1600px' : '即時預覽（近似）· 還在變準' };
  }
  if (real) return { mix: [[real, 1]], exact: real, label: 'Lightroom 渲染 · 1600px' };
  const near = Object.entries(nodes).filter(([, n]) => n.img).map(([k, n]) => [...k.split(',').map(Number), n.img]).filter(n => n[0] && n[1]).sort((m, n) => far(m) - far(n))[0];
  if (near) return { mix: [[base, 0], [near[2], 0]], sep: [a / near[0], b / near[1]], exact: null, label: '即時預覽（近似）· 還在變準' };
  return { mix: [[base, 1]], exact: null, label: '正在產生這個濾鏡的畫面…' };
}
const size = ([[p, q], [r, s]]) => (q - p) * (s - r);
const far = ([i, j]) => (i - 1) ** 2 + (j - 1) ** 2;
