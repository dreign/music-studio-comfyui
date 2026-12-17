/* ============ 韵律工坊 · 音频工具箱（M4A 转 MP3 / 独立 LRC 工具） ============ */
(function(){
"use strict";

const tq = (s) => document.querySelector(s);
const tqa = (s) => Array.from(document.querySelectorAll(s));

function esc(s){
  return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}
function toastMsg(msg, type){
  if(typeof window.toast === "function"){ window.toast(msg, type); return; }
  const t = tq("#toast");
  if(!t) return;
  t.textContent = msg; t.className = "toast show " + (type || "");
  clearTimeout(t._t); t._t = setTimeout(() => t.className = "toast", 2600);
}
function fmtSize(n){
  n = Number(n) || 0;
  if(n >= 1024 * 1024 * 1024) return (n / 1024 / 1024 / 1024).toFixed(2) + " GB";
  if(n >= 1024 * 1024) return (n / 1024 / 1024).toFixed(2) + " MB";
  if(n >= 1024) return (n / 1024).toFixed(0) + " KB";
  return n + " B";
}
function fmtDur(sec){
  sec = Math.max(0, Number(sec) || 0);
  const m = Math.floor(sec / 60), s = Math.floor(sec % 60);
  return m + ":" + String(s).padStart(2, "0");
}
async function apiJson(url, opt){
  let r;
  try{ r = await fetch(url, opt); }
  catch(e){ throw new Error("无法连接本地服务"); }
  let j = null;
  try{ j = await r.json(); }catch(e){}
  if(!j) throw new Error("服务返回异常（" + r.status + "）");
  if(!r.ok || !j.ok) throw new Error(j.error || ("请求失败（" + r.status + "）"));
  return j;
}
function copyText(text, btn){
  const done = (ok) => {
    if(!btn) return;
    const old = btn.textContent;
    btn.textContent = ok ? "✓ 已复制" : "复制失败";
    setTimeout(() => { btn.textContent = old; }, 1500);
  };
  if(navigator.clipboard && navigator.clipboard.writeText){
    navigator.clipboard.writeText(text).then(() => done(true)).catch(() => done(false));
    return;
  }
  try{
    const ta = document.createElement("textarea");
    ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
    document.body.appendChild(ta); ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta); done(ok);
  }catch(e){ done(false); }
}

/* ==================== 工具一：M4A → MP3 ==================== */
const M4A = { items: [], busy: false, seq: 0 };
const M4A_EXT = [".m4a", ".mp4", ".aac", ".mp3", ".wav", ".flac", ".ogg", ".opus"];

function m4aExtOk(name){
  const m = String(name || "").toLowerCase().match(/\.[a-z0-9]+$/);
  return !!(m && M4A_EXT.includes(m[0]));
}
function addM4aFiles(fileList){
  if(M4A.busy){ toastMsg("正在转换中，请稍候", "error"); return; }
  let added = 0, skipped = 0;
  Array.from(fileList || []).forEach(f => {
    if(!m4aExtOk(f.name) || f.size > 200 * 1024 * 1024){ skipped++; return; }
    const dup = M4A.items.some(x => x.file === f);
    if(dup) return;
    M4A.items.push({ id: ++M4A.seq, file: f, name: f.name, size: f.size, status: "ready", error: "", result: null });
    added++;
  });
  if(skipped) toastMsg("已跳过 " + skipped + " 个不支持的格式或超过 200 MB 的文件", "error");
  if(added) renderM4a();
}
function renderM4a(){
  const box = tq("#m4aQueue");
  if(!box) return;
  const ready = M4A.items.filter(x => x.status === "ready" || x.status === "error").length;
  const done = M4A.items.filter(x => x.status === "done").length;
  tq("#m4aRun").disabled = M4A.busy || ready === 0;
  tq("#m4aClear").disabled = M4A.busy || M4A.items.length === 0;
  tq("#m4aSummary").textContent = M4A.items.length ? ("共 " + M4A.items.length + " 个 · 待转换 " + ready + " · 已完成 " + done) : "";
  if(!M4A.items.length){
    box.innerHTML = '<div class="tool-empty">还没有待转换的文件</div>';
    return;
  }
  box.innerHTML = M4A.items.map(it => {
    let state = "", extra = "", actions = "";
    if(it.status === "ready"){
      state = '<span class="ti-state ready">待转换</span>';
    }else if(it.status === "converting"){
      state = '<span class="ti-state converting">◌ 转换中…</span>';
    }else if(it.status === "error"){
      state = '<span class="ti-state err">✗ ' + esc(it.error || "转换失败") + '</span>';
    }else if(it.status === "done"){
      state = '<span class="ti-state done">✓ ' + it.result.bitrate + ' kbps · ' + fmtSize(it.result.size) + '</span>';
      extra = '<audio class="ti-audio" controls preload="metadata" src="' + esc(it.result.url) + '"></audio>';
      actions = '<a class="btn-outline accent ti-dl" href="' + esc(it.result.url) + '" download="' + esc(it.result.name) + '">↓ 下载 MP3</a>';
    }
    if(it.status !== "converting"){
      actions += '<button class="tool-x" data-rm="' + it.id + '" type="button" title="移除">×</button>';
    }
    return '<div class="tool-item st-' + it.status + '" data-id="' + it.id + '">' +
      '<div class="ti-main">' +
        '<div class="ti-name" title="' + esc(it.name) + '">' + esc(it.name) + '</div>' +
        '<div class="ti-meta"><span>' + fmtSize(it.size) + '</span>' + state + '</div>' +
        extra +
      '</div>' +
      '<div class="ti-actions">' + actions + '</div>' +
    '</div>';
  }).join("");
}
async function runM4a(){
  if(M4A.busy) return;
  const todo = M4A.items.filter(x => x.status === "ready" || x.status === "error");
  if(!todo.length){ toastMsg("没有待转换的文件", "error"); return; }
  M4A.busy = true;
  const bitrate = tq("#m4aBitrate").value || "320";
  let okN = 0, errN = 0;
  renderM4a();
  for(const it of todo){
    it.status = "converting"; it.error = ""; it.result = null;
    renderM4a();
    try{
      const fd = new FormData();
      fd.append("file", it.file, it.name);
      const r = await apiJson("/api/tools/mp3/convert?bitrate=" + encodeURIComponent(bitrate), { method: "POST", body: fd });
      it.result = r.item; it.status = "done"; okN++;
    }catch(e){
      it.status = "error"; it.error = (e && e.message) || "转换失败"; errN++;
    }
    renderM4a();
  }
  M4A.busy = false;
  renderM4a();
  toastMsg(errN ? ("转换完成：成功 " + okN + " 个，失败 " + errN + " 个") : ("已转换 " + okN + " 个 MP3，可逐个试听并下载"), errN ? "error" : "success");
}

/* ==================== 工具二：独立 LRC 工具 ==================== */
const LRC = { audioId: null, audioName: "", duration: 0, uploading: false, busy: false, lines: [], active: -2, raf: 0, result: null };

const SECTION_HEAD_RE = /^(?:final\s+)?(verse|v|chorus|hook|c|pre-chorus|prechorus|bridge|break|drop|intro|outro|ending|rap|r|inst|interlude|instrumental|主歌|副歌|桥段|前奏|尾奏|尾声|间奏|说唱|预副歌)(?=$|[-\s｜|:：,，、/·])/i;
const WRAP_RE = /^\s*[\[【(（〈]\s*(.*?)\s*[\]】)）〉]\s*$/;

function scanLyrics(text){
  let raw = 0, marks = 0, cues = 0, lyr = 0;
  String(text || "").split(/\r?\n/).forEach(rawLn => {
    const line = rawLn.trim();
    if(!line) return;
    if(/^[-=_*~·\s]{3,}$/.test(line)) return;
    raw++;
    const m = line.match(WRAP_RE);
    if(m){
      const inner = m[1].trim();
      if(SECTION_HEAD_RE.test(inner)){ marks++; return; }
      if(/^[（(]/.test(line)){ cues++; return; }
      lyr++;
    }else{
      lyr++;
    }
  });
  if(lyr === 0) cues = 0;   // 与后端一致：没有真实歌词行时提示行不会被剔除
  return { raw, marks, cues, lyr };
}
function updateLrcStats(){
  const box = tq("#lrcStats"), tip = tq("#lrcFilterTip");
  if(!box) return;
  const s = scanLyrics(tq("#lrcLyrics").value);
  let txt = s.lyr + " 行有效歌词";
  if(s.marks || s.cues) txt += " · 将过滤 " + (s.marks + s.cues) + " 行（段落标记 " + s.marks + " / 说明文字 " + s.cues + "）";
  else if(s.raw) txt += " · 共 " + s.raw + " 行";
  box.textContent = txt;
  if(tip) tip.textContent = (s.marks || s.cues) ? ("已识别：" + [s.marks ? "[" + s.marks + " 行段落标记]" : "", s.cues ? "（" + s.cues + " 行说明文字）" : ""].filter(Boolean).join("、") + "，不会写入 LRC") : "";
  updateLrcBuildBtn();
}
function updateLrcBuildBtn(){
  const btn = tq("#lrcBuildBtn");
  if(!btn) return;
  const hasLy = !!(tq("#lrcLyrics") && tq("#lrcLyrics").value.trim());
  btn.disabled = LRC.busy || LRC.uploading || !LRC.audioId || !hasLy;
}
function setLrcStatus(msg, cls){
  const el = tq("#lrcStatus");
  if(!el) return;
  el.className = "tool-status" + (cls ? " " + cls : "");
  el.textContent = msg || "";
}
function resetLrcAudioBox(){
  const au = tq("#lrcAudio");
  if(au){ try{ au.pause(); }catch(e){} au.removeAttribute("src"); try{ au.load(); }catch(e){} }
  tq("#lrcAudioBox").style.display = "none";
  tq("#lrcAudioName").textContent = "";
  tq("#lrcAudioMeta").textContent = "";
  const box = tq("#lrcResult");
  if(box){ box.style.display = "none"; box.innerHTML = ""; }
  stopLrcSync();
  LRC.audioId = null; LRC.audioName = ""; LRC.duration = 0; LRC.lines = []; LRC.active = -2; LRC.result = null;
}
async function uploadLrcAudio(file){
  if(!file) return;
  if(LRC.busy){ toastMsg("正在生成中，请稍候", "error"); return; }
  const m = String(file.name || "").toLowerCase().match(/\.[a-z0-9]+$/);
  const okExt = m && [".mp3", ".m4a", ".wav", ".flac", ".ogg", ".aac", ".opus"].includes(m[0]);
  if(!okExt){ toastMsg("仅支持 mp3 / m4a / wav / flac / ogg / aac / opus 音频", "error"); return; }
  if(file.size > 200 * 1024 * 1024){ toastMsg("音频超过 200 MB 上限", "error"); return; }
  LRC.uploading = true; updateLrcBuildBtn();
  const dt = tq("#lrcDropTxt");
  dt.textContent = "◌ 正在上传并解析音频…";
  setLrcStatus("正在上传音频…", "busy");
  try{
    const fd = new FormData();
    fd.append("file", file, file.name);
    const r = await apiJson("/api/tools/lrc/upload", { method: "POST", body: fd });
    const it = r.item;
    resetLrcAudioBox();
    LRC.audioId = it.id; LRC.audioName = it.name; LRC.duration = it.duration;
    tq("#lrcAudioBox").style.display = "block";
    tq("#lrcAudioName").textContent = it.name;
    tq("#lrcAudioMeta").textContent = fmtDur(it.duration) + " · " + fmtSize(it.size);
    const au = tq("#lrcAudio");
    au.src = "/api/tools/lrc/audio?id=" + encodeURIComponent(it.id);
    try{ au.load(); }catch(e){}
    if(!tq("#lrcTitle").value.trim()) tq("#lrcTitle").value = it.title || "";
    setLrcStatus("");
    toastMsg("音频已上传（" + fmtDur(it.duration) + "），粘贴歌词后即可生成 LRC", "success");
  }catch(e){
    setLrcStatus("✗ 上传失败：" + ((e && e.message) || ""), "err");
    toastMsg("上传失败：" + ((e && e.message) || ""), "error");
  }finally{
    dt.textContent = "把 mp3 / m4a 拖到这里，或";
    LRC.uploading = false; updateLrcBuildBtn();
  }
}

function sourceLabel(r){
  const src = r.source || "", vs = !!r.vocal_sep;
  if(src === "mms"){
    const m = (r.align && r.align.mms) || {};
    const cf = (typeof m.median_conf === "number" && m.median_conf > 0) ? " · 置信度 " + Number(m.median_conf).toFixed(2) : "";
    return (vs ? "人声分离 + " : "") + "MMS_FA 强制对齐" + (m.matched ? "（" + m.matched + "/" + m.total + " 句）" : "") + cf;
  }
  if(src === "asr"){
    const a = (r.align && r.align.asr) || {};
    return (vs ? "人声分离 + " : "") + "ASR 词级对齐" + (a.matched ? "（" + a.matched + "/" + a.total + " 句直接匹配）" : "");
  }
  if(src === "light"){
    const l = (r.align && r.align.light) || {};
    return (vs ? "人声分离后 " : "") + "人声能量对齐" + (l.segments ? "（" + l.segments + " 个发声段）" : "");
  }
  if(src === "timestamps") return "歌词显式时间标记";
  return "段落 / 句长估算";
}
function stopLrcSync(){
  if(LRC.raf){ cancelAnimationFrame(LRC.raf); LRC.raf = 0; }
}
function updateLrcActive(t, doScroll){
  const lines = LRC.lines || [];
  if(!lines.length) return;
  let idx = -1;
  for(let i = 0; i < lines.length; i++){
    if(lines[i].t <= t + 0.06) idx = i; else break;
  }
  if(idx === LRC.active) return;
  LRC.active = idx;
  const list = tq("#toolLyList");
  if(!list) return;
  const els = list.querySelectorAll(".tool-ly-line");
  els.forEach((el, i) => {
    el.classList.toggle("on", i === idx);
    el.classList.toggle("past", i < idx);
  });
  if(doScroll && idx >= 0 && els[idx]){
    const el = els[idx];
    const top = el.offsetTop - list.clientHeight / 2 + el.offsetHeight / 2;
    try{ list.scrollTo({ top: Math.max(0, top), behavior: "smooth" }); }
    catch(e){ list.scrollTop = Math.max(0, top); }
  }
}
function tickLrc(){
  const au = tq("#lrcAudio");
  if(!au){ LRC.raf = 0; return; }
  updateLrcActive(au.currentTime || 0, true);
  if(!au.paused && !au.ended) LRC.raf = requestAnimationFrame(tickLrc);
  else LRC.raf = 0;
}
function renderLrcResult(r){
  LRC.result = r;
  LRC.lines = (r.lines || []).slice().sort((a, b) => (a.t || 0) - (b.t || 0));
  LRC.active = -2;
  const box = tq("#lrcResult");
  if(!box) return;
  const st = r.stats || {};
  const warns = (r.warnings || []).filter(Boolean);
  const linesHtml = LRC.lines.map((l, i) =>
    '<div class="tool-ly-line" data-i="' + i + '" data-t="' + l.t + '" title="点击跳转到 ' + fmtDur(l.t) + '">' + esc(l.text || "") + '</div>'
  ).join("") || '<div class="tool-empty">没有可显示的歌词行</div>';
  const filtered = (st.markers_filtered || 0) + (st.cues_filtered || 0);
  const badgeCls = r.source === "mms" ? "b-mms" : (r.source === "asr" ? "b-asr" : (r.source === "light" ? "b-light" : "b-est"));
  box.innerHTML =
    '<div class="tool-res-head">' +
      '<div>' +
        '<div class="tool-res-title">' + esc(r.title || "LRC") + (r.artist ? ' <small>· ' + esc(r.artist) + '</small>' : '') + '</div>' +
        '<div class="tool-res-meta">' +
          '<span class="tool-res-badge ' + badgeCls + '">' + esc(sourceLabel(r)) + '</span>' +
          '<span>' + (r.line_count || LRC.lines.length) + ' 句</span>' +
          '<span>' + fmtDur(r.duration) + '</span>' +
          (filtered ? '<span>已过滤 ' + filtered + ' 行标记/说明</span>' : '') +
        '</div>' +
      '</div>' +
      '<div class="tool-res-actions">' +
        '<a class="btn-outline accent" href="' + esc(r.download_url || ("/api/tools/lrc/download?id=" + encodeURIComponent(r.id))) + '" download>↓ 下载 .lrc</a>' +
        '<button class="btn-ghost" id="lrcCopyBtn" type="button" title="复制 LRC 文本">⧉ 复制</button>' +
      '</div>' +
    '</div>' +
    (warns.length ? '<div class="tool-warn">⚠ ' + warns.map(esc).join("；") + '</div>' : '') +
    '<div class="tool-ly-list" id="toolLyList">' + linesHtml + '</div>' +
    '<details class="tool-raw"><summary>查看 LRC 原文</summary><pre>' + esc(r.lrc || "") + '</pre></details>';
  box.style.display = "block";
  if(r.title && !tq("#lrcTitle").value.trim()) tq("#lrcTitle").value = r.title;
  const list = tq("#toolLyList");
  if(list){
    list.addEventListener("click", e => {
      const el = e.target.closest(".tool-ly-line");
      if(!el) return;
      const t = parseFloat(el.dataset.t) || 0;
      const au = tq("#lrcAudio");
      if(au && LRC.audioId){ try{ au.currentTime = Math.max(0, t); }catch(err){} }
      LRC.active = -2;
      updateLrcActive(t, true);
    });
  }
  const cp = tq("#lrcCopyBtn");
  if(cp) cp.addEventListener("click", () => copyText(r.lrc || "", cp));
  const au = tq("#lrcAudio");
  updateLrcActive(au && !isNaN(au.currentTime) ? au.currentTime : 0, true);
}
async function buildLrc(){
  if(LRC.busy || LRC.uploading) return;
  if(!LRC.audioId){ toastMsg("请先上传音频", "error"); return; }
  const lyrics = tq("#lrcLyrics").value;
  if(!lyrics.trim()){ toastMsg("请粘贴歌词文本", "error"); return; }
  const method = tq("#lrcMethod").value || "mms";
  const busyTxt = {
    mms: "正在分离人声（Demucs）并做 MMS_FA 强制对齐（首次约 15–30 秒）…",
    light: "正在检测人声活动段并对齐歌词…",
    vocal: "正在分离人声（Demucs）并对齐歌词，首次约 10–30 秒…",
    asr: "正在语音识别对齐歌词（首次约 1 分钟）…",
    asr_stem: "正在分离人声并做语音识别对齐（首次约 1–2 分钟）…"
  }[method] || "正在生成歌词时间轴…";
  const au = tq("#lrcAudio");
  if(au){ try{ au.pause(); }catch(e){} }
  stopLrcSync();
  LRC.busy = true; updateLrcBuildBtn();
  setLrcStatus("◌ " + busyTxt, "busy");
  try{
    const r = await apiJson("/api/tools/lrc/build", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: LRC.audioId, lyrics: lyrics, title: tq("#lrcTitle").value.trim(), artist: tq("#lrcArtist").value.trim(), method: method })
    });
    renderLrcResult(r);
    setLrcStatus("");
    const ws = (r.warnings || []).filter(Boolean);
    toastMsg(ws.length ? ("LRC 已生成（有降级提示，见结果区）") : ("LRC 已生成：" + r.line_count + " 句 · " + sourceLabel(r)), ws.length ? "error" : "success");
    try{ boxScrollIntoView(); }catch(e){}
  }catch(e){
    setLrcStatus("✗ " + ((e && e.message) || "生成失败"), "err");
    toastMsg("生成失败：" + ((e && e.message) || ""), "error");
  }finally{
    LRC.busy = false; updateLrcBuildBtn();
  }
}
function boxScrollIntoView(){
  const box = tq("#lrcResult");
  if(box && box.scrollIntoView) box.scrollIntoView({ block: "nearest", behavior: "smooth" });
}

/* ==================== tab / drop / init ==================== */
function showTab(name){
  const cur = name === "lrc" ? "lrc" : "m4a";
  tqa(".tools-tab").forEach(b => b.classList.toggle("active", b.dataset.tool === cur));
  const m4 = tq("#toolM4a"), lrc = tq("#toolLrc");
  if(m4) m4.style.display = cur === "m4a" ? "block" : "none";
  if(lrc) lrc.style.display = cur === "lrc" ? "block" : "none";
}
function bindDrop(el, onFiles){
  if(!el) return;
  ["dragenter", "dragover"].forEach(ev => el.addEventListener(ev, e => {
    e.preventDefault(); e.stopPropagation(); el.classList.add("dragover");
  }));
  ["dragleave", "dragend", "drop"].forEach(ev => el.addEventListener(ev, e => {
    e.preventDefault(); e.stopPropagation(); el.classList.remove("dragover");
  }));
  el.addEventListener("drop", e => {
    const fs = e.dataTransfer && e.dataTransfer.files ? e.dataTransfer.files : [];
    if(fs.length) onFiles(fs);
  });
}
async function refreshLrcStatus(){
  try{
    const r = await fetch("/api/lrc/status").then(x => x.json());
    LRC.status = r || null;
    const sel = tq("#lrcMethod");
    if(!sel || !r || !r.ok) return;
    const setOpt = (val, ok, offTxt) => {
      const opt = sel.querySelector('option[value="' + val + '"]');
      if(!opt) return;
      opt.disabled = !ok;
      if(!ok && offTxt) opt.textContent = offTxt;
    };
    setOpt("mms", !!r.mms, "人声分离 + MMS_FA 强制对齐（本机未就绪：缺少模型权重或 torch 环境）");
    setOpt("vocal", !!r.vocal_sep, "人声分离 + 能量对齐（本机未就绪）");
    setOpt("asr", !!r.asr, "语音识别 ASR 词级对齐（本机未安装 faster-whisper）");
    if(sel.value === "mms" && !r.mms) sel.value = r.vocal_sep ? "vocal" : "light";
  }catch(e){}
}
function initTools(){
  if(!tq("#toolsPanel")) return;
  tqa(".tools-tab").forEach(b => b.addEventListener("click", () => showTab(b.dataset.tool)));
  refreshLrcStatus();

  // 工具一：M4A 转 MP3
  tq("#m4aDrop").addEventListener("click", () => tq("#m4aInput").click());
  tq("#m4aInput").addEventListener("change", e => {
    addM4aFiles(e.target.files);
    e.target.value = "";
  });
  bindDrop(tq("#m4aDrop"), addM4aFiles);
  tq("#m4aRun").addEventListener("click", runM4a);
  tq("#m4aClear").addEventListener("click", () => {
    if(M4A.busy) return;
    M4A.items = [];
    renderM4a();
  });
  tq("#m4aQueue").addEventListener("click", e => {
    const rm = e.target.closest("[data-rm]");
    if(!rm || M4A.busy) return;
    const id = Number(rm.dataset.rm);
    M4A.items = M4A.items.filter(x => x.id !== id);
    renderM4a();
  });
  renderM4a();

  // 工具二：独立 LRC 工具
  tq("#lrcDrop").addEventListener("click", () => tq("#lrcFile").click());
  tq("#lrcReplace").addEventListener("click", () => tq("#lrcFile").click());
  tq("#lrcFile").addEventListener("change", e => {
    const f = e.target.files && e.target.files[0];
    if(f) uploadLrcAudio(f);
    e.target.value = "";
  });
  bindDrop(tq("#lrcDrop"), fs => { if(fs[0]) uploadLrcAudio(fs[0]); });
  tq("#lrcLyrics").addEventListener("input", updateLrcStats);
  tq("#lrcBuildBtn").addEventListener("click", buildLrc);
  const au = tq("#lrcAudio");
  if(au){
    au.addEventListener("play", () => { if(!LRC.raf) LRC.raf = requestAnimationFrame(tickLrc); });
    au.addEventListener("pause", stopLrcSync);
    au.addEventListener("ended", stopLrcSync);
    au.addEventListener("seeked", () => updateLrcActive(au.currentTime || 0, true));
    au.addEventListener("timeupdate", () => { if(au.paused) updateLrcActive(au.currentTime || 0, true); });
  }
  updateLrcStats();
}

window.MSTools = {
  open: function(){},
  close: function(){
    const au = tq("#lrcAudio");
    if(au){ try{ au.pause(); }catch(e){} }
    stopLrcSync();
  },
  showTab: showTab
};

if(document.readyState === "loading") document.addEventListener("DOMContentLoaded", initTools);
else initTools();
})();
