/* ============ 韵律工坊 · 混音编辑（多轨音频编辑器） ============ */
(function(){
"use strict";

const ed$ = (s) => document.querySelector(s);
const ed$$ = (s) => Array.from(document.querySelectorAll(s));
const API = "";
const ROW_H = 88;
const RULER_H = 28;
const MIN_CLIP = 0.05;
const COLORS = ["#4f7cff", "#e0568a", "#1fa97a", "#e09a2d", "#8a63d2", "#2a9fc9", "#d4574a", "#5c8f3d"];
const LS_KEY = "ms_editor_autosave_v1";

const ED = {
  visible: false,
  inited: false,
  proj: null,
  selTrack: null,
  selClip: null,
  zoom: 42,
  snap: "0.1",
  playhead: 0,
  playing: false,
  loop: false,
  undo: [],
  redo: [],
  nodes: [],
  trackNodes: {},
  raf: 0,
  playT0: 0,
  playPos: 0,
  lastPlayX: -99,
  lib: { songs: [], sfx: [], uploads: [] },
  libTab: "songs",
  storeTab: "projects",
  projects: [],
  exports: [],
  dragSid: null,
  dragInfo: null,
  scrub: null,        // 拖动播放头（红色标尺）时的指针状态
  previewSid: null,
  dirty: false,
  saveTimer: 0,
  exporting: false,
  lyrics: {lines: [], active: -2, open: false, autoOpen: false, manualClose: true, sig: null, dirty: false},
};

/* ---------- 音频上下文与素材缓存 ---------- */
let ac = null;
let masterGain = null;
const srcCache = {};   // sid -> {status, buffer, dur, peaks:{min,max}, item, error}
const lyCache = {};    // sid -> {status, has_lyrics, lines, title, source, reason}

function ensureCtx(){
  if(!ac){
    const AC = window.AudioContext || window.webkitAudioContext;
    ac = new AC();
    masterGain = ac.createGain();
    masterGain.gain.value = ED.proj ? ED.proj.master : 1;
    masterGain.connect(ac.destination);
  }
  if(ac.state === "suspended") ac.resume();
  return ac;
}

function computePeaks(buffer, buckets){
  const chs = [];
  for(let c=0; c<buffer.numberOfChannels; c++) chs.push(buffer.getChannelData(c));
  const n = buffer.length, N = Math.min(buckets, Math.max(64, n));
  const mx = new Float32Array(N), mn = new Float32Array(N);
  const step = n / N;
  for(let i=0; i<N; i++){
    const a = Math.floor(i*step), b = Math.min(n, Math.max(a+1, Math.floor((i+1)*step)));
    let hi = 0, lo = 0;
    for(let k=a; k<b; k++){
      let v = 0;
      for(let c=0; c<chs.length; c++) v += chs[c][k];
      v /= chs.length;
      if(v > hi) hi = v;
      if(v < lo) lo = v;
    }
    mx[i] = hi; mn[i] = lo;
  }
  return {max: mx, min: mn};
}

async function loadSource(sid, item){
  let rec = srcCache[sid];
  if(rec && (rec.status === "ready" || rec.status === "loading")) return rec;
  rec = srcCache[sid] = {status: "loading", sid, item: item || (rec && rec.item) || {}};
  try{
    const res = await fetch(API + "/api/editor/stream?sid=" + encodeURIComponent(sid));
    if(!res.ok) throw new Error("音频读取失败（HTTP " + res.status + "）");
    const ab = await res.arrayBuffer();
    ensureCtx();
    const buf = await new Promise((resolve, reject) => {
      try{
        const p = ac.decodeAudioData(ab.slice(0), resolve, reject);
        if(p && p.catch) p.catch(reject);
      }catch(e){ reject(e); }
    });
    rec.buffer = buf;
    rec.dur = buf.duration;
    rec.peaks = computePeaks(buf, 3200);
    rec.status = "ready";
    edDraw();
    if(typeof renderLibList === "function" && ED.visible) renderLibList();
  }catch(e){
    rec.status = "error";
    rec.error = (e && e.message) || "无法解码该音频";
    edDraw();
  }
  return rec;
}

/* ---------- 小工具 ---------- */
function uid(){ return "c" + Math.random().toString(36).slice(2, 9) + Date.now().toString(36).slice(-3); }
function clamp(v, a, b){ return Math.max(a, Math.min(b, v)); }
function round4(v){ return Math.round(v * 10000) / 10000; }
function escHtml(s){
  return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}
function fmtTime(s){
  s = Math.max(0, s || 0);
  const m = Math.floor(s / 60), sec = s - m * 60;
  return (m < 10 ? "0" : "") + m + ":" + (sec < 10 ? "0" : "") + sec.toFixed(1);
}
function fmtDb(gain){
  if(gain <= 0.0005) return "-∞ dB";
  const db = 20 * Math.log10(gain);
  return (db >= 0 ? "+" : "") + db.toFixed(1) + " dB";
}
function fmtPan(p){
  if(Math.abs(p) < 0.005) return "居中";
  return p < 0 ? "L" + Math.round(-p * 100) : "R" + Math.round(p * 100);
}
function fmtSize(n){
  if(!n) return "-";
  if(n > 1048576) return (n / 1048576).toFixed(2) + " MB";
  return Math.max(1, Math.round(n / 1024)) + " KB";
}
function hexA(hex, a){
  const h = (hex || "#4f7cff").replace("#", "");
  const r = parseInt(h.slice(0, 2), 16), g = parseInt(h.slice(2, 4), 16), b = parseInt(h.slice(4, 6), 16);
  return "rgba(" + r + "," + g + "," + b + "," + a + ")";
}
function toastEd(msg, type){
  if(typeof window.toast === "function") window.toast(msg, type || "");
  else console.log("[editor]", msg);
}
function roundRect(g, x, y, w, h, r){
  r = Math.min(r, w / 2, h / 2);
  g.beginPath();
  g.moveTo(x + r, y);
  g.arcTo(x + w, y, x + w, y + h, r);
  g.arcTo(x + w, y + h, x, y + h, r);
  g.arcTo(x, y + h, x, y, r);
  g.arcTo(x, y, x + w, y, r);
  g.closePath();
}

/* ---------- 工程模型 ---------- */
function freshProject(){
  return {
    id: null, title: "未命名作品", artist: "", master: 1, bpm: 120,
    tracks: [],
  };
}
function normalizeProject(p){
  const out = freshProject();
  if(!p || typeof p !== "object") return out;
  out.id = p.id || null;
  out.title = String(p.title || "未命名作品").slice(0, 80);
  out.artist = String(p.artist || "").slice(0, 80);
  out.master = clamp(parseFloat(p.master) || 1, 0, 1.5);
  out.bpm = clamp(parseInt(p.bpm) || 120, 30, 240);
  (Array.isArray(p.tracks) ? p.tracks : []).forEach((t, i) => {
    const tr = {
      id: t.id || uid(), name: String(t.name || ("轨道 " + (i + 1))).slice(0, 30),
      color: t.color || COLORS[i % COLORS.length],
      volume: clamp(parseFloat(t.volume), 0, 2) || 0,
      pan: clamp(parseFloat(t.pan) || 0, -1, 1),
      mute: !!t.mute, solo: !!t.solo,
      clips: [],
    };
    if(t.volume === undefined || isNaN(parseFloat(t.volume))) tr.volume = 1;
    (Array.isArray(t.clips) ? t.clips : []).forEach(c => {
      if(!c || !c.sid) return;
      const dur = Math.max(0.02, parseFloat(c.dur) || 0);
      tr.clips.push({
        id: c.id || uid(), sid: c.sid, name: String(c.name || "音频").slice(0, 36),
        start: Math.max(0, parseFloat(c.start) || 0),
        in: Math.max(0, parseFloat(c.in) || 0),
        dur: dur,
        srcDur: Math.max(0, parseFloat(c.srcDur) || 0),
        gain: clamp(c.gain === undefined ? 1 : (parseFloat(c.gain) || 0), 0, 5),
        fadeIn: Math.max(0, parseFloat(c.fadeIn) || 0),
        fadeOut: Math.max(0, parseFloat(c.fadeOut) || 0),
      });
    });
    out.tracks.push(tr);
  });
  return out;
}
function anySolo(){ return ED.proj.tracks.some(t => t.solo && !t.mute); }
function totalDur(){
  let m = 0;
  ED.proj.tracks.forEach(t => t.clips.forEach(c => { m = Math.max(m, c.start + c.dur); }));
  return m;
}
function hasClips(){ return ED.proj.tracks.some(t => t.clips.length > 0); }
function findClip(id){
  if(!id) return null;
  for(let ti = 0; ti < ED.proj.tracks.length; ti++){
    const t = ED.proj.tracks[ti];
    const c = t.clips.find(x => x.id === id);
    if(c) return {track: t, clip: c, ti: ti};
  }
  return null;
}
function snapUnit(){
  if(ED.snap === "off") return 0;
  if(ED.snap === "beat") return 60 / (ED.proj.bpm || 120);
  return parseFloat(ED.snap) || 0;
}
function snapTime(t, off){
  t = Math.max(0, t || 0);
  if(off) return round4(t);
  const u = snapUnit();
  if(!u) return round4(t);
  return round4(Math.max(0, Math.round(t / u) * u));
}

/* ---------- 撤销 / 重做 ---------- */
function snapshot(){ return JSON.stringify({tracks: ED.proj.tracks, master: ED.proj.master}); }
function pushUndoSnap(snap){
  ED.undo.push(snap || snapshot());
  if(ED.undo.length > 80) ED.undo.shift();
  ED.redo.length = 0;
  updateToolbar();
}
function pushUndo(){ pushUndoSnap(snapshot()); }
function applySnapshot(s){
  const o = JSON.parse(s);
  ED.proj.tracks = o.tracks;
  ED.proj.master = o.master;
  if(!ED.proj.tracks.find(t => t.id === ED.selTrack)) ED.selTrack = null;
  if(!findClip(ED.selClip)) ED.selClip = null;
  ed$("#edMasterVol").value = Math.round(ED.proj.master * 100);
  ed$("#edMasterVal").textContent = fmtDb(ED.proj.master);
  if(masterGain && ac) masterGain.gain.setTargetAtTime(ED.proj.master, ac.currentTime, 0.015);
  syncLiveTracks();
  markDirty();
  renderAll();
}
function doUndo(){
  if(!ED.undo.length) return;
  ED.redo.push(snapshot());
  applySnapshot(ED.undo.pop());
  updateToolbar();
}
function doRedo(){
  if(!ED.redo.length) return;
  ED.undo.push(snapshot());
  applySnapshot(ED.redo.pop());
  updateToolbar();
}

/* ---------- 工程脏标记与本地自动保存 ---------- */
function markDirty(){
  ED.dirty = true;
  const st = ed$("#edSaveState");
  if(st){ st.textContent = "未保存"; st.className = "ed-save-state dirty"; }
  clearTimeout(ED.saveTimer);
  ED.saveTimer = setTimeout(saveLocal, 700);
}
function markSaved(text){
  ED.dirty = false;
  const st = ed$("#edSaveState");
  if(st){ st.textContent = text || "已保存"; st.className = "ed-save-state"; }
}
function saveLocal(){
  try{
    localStorage.setItem(LS_KEY, JSON.stringify({proj: ED.proj, zoom: ED.zoom, snap: ED.snap, at: Date.now()}));
  }catch(e){}
}
function loadLocal(){
  try{
    const raw = localStorage.getItem(LS_KEY);
    if(!raw) return null;
    const d = JSON.parse(raw);
    if(d && d.proj){
      ED.proj = normalizeProject(d.proj);
      if(d.zoom) ED.zoom = clamp(d.zoom, 8, 320);
      if(d.snap) ED.snap = d.snap;
      return d;
    }
  }catch(e){}
  return null;
}

/* ---------- 轨道操作 ---------- */
function newTrack(name){
  const idx = ED.proj.tracks.length;
  const t = {
    id: uid(), name: (name || ("轨道 " + (idx + 1))).slice(0, 24),
    color: COLORS[idx % COLORS.length],
    volume: 1, pan: 0, mute: false, solo: false, clips: [],
  };
  ED.proj.tracks.push(t);
  return t;
}
function addEmptyTrack(){
  if(!ED.proj) return;
  pushUndo();
  const t = newTrack();
  ED.selTrack = t.id; ED.selClip = null;
  markDirty(); renderAll();
  const wrap = ed$("#edHeadsWrap");
  wrap.scrollTop = wrap.scrollHeight;
  const cw = ed$("#edCanvasWrap");
  cw.scrollTop = cw.scrollHeight;
}
function deleteTrack(tid){
  const ti = ED.proj.tracks.findIndex(t => t.id === tid);
  if(ti < 0) return;
  pushUndo();
  if(ED.playing) stopNodes();
  const removed = ED.proj.tracks.splice(ti, 1)[0];
  if(ED.selTrack === tid){ ED.selTrack = ED.proj.tracks[Math.min(ti, ED.proj.tracks.length - 1)] ? ED.proj.tracks[Math.min(ti, ED.proj.tracks.length - 1)].id : null; }
  if(ED.selClip && removed.clips.some(c => c.id === ED.selClip)) ED.selClip = null;
  ED.playhead = Math.min(ED.playhead, Math.max(0, totalDur()));
  markDirty(); renderAll();
  toastEd("已删除轨道「" + removed.name + "」（可 Ctrl+Z 撤销）");
}

/* ---------- 片段操作 ---------- */
async function addClipFromItem(item, trackId, start, dropRow){
  if(!item || !item.sid) return;
  const rec = await loadSource(item.sid, item);
  if(rec.status !== "ready"){
    toastEd("音频加载失败：" + (rec.error || "无法解码"), "error");
    return;
  }
  let track = null;
  if(trackId) track = ED.proj.tracks.find(t => t.id === trackId);
  if(!track && dropRow !== undefined && dropRow !== null && dropRow >= 0 && dropRow < ED.proj.tracks.length) track = ED.proj.tracks[dropRow];
  pushUndo();
  if(!track){
    const nm = (item.title || "音频").replace(/\s+/g, " ").slice(0, 14) || "音频";
    track = newTrack(nm);
  }
  const s = snapTime(Math.max(0, start || 0));
  const clip = {
    id: uid(), sid: item.sid, name: (item.title || "音频").slice(0, 30),
    start: s, in: 0, dur: round4(rec.dur), srcDur: round4(rec.dur),
    gain: 1, fadeIn: 0, fadeOut: 0,
  };
  track.clips.push(clip);
  ED.selTrack = track.id; ED.selClip = clip.id;
  markDirty();
  renderAll();
  ensurePlayheadVisible();
  toastEd("已加入「" + track.name + "」· 时长 " + rec.dur.toFixed(1) + " 秒", "success");
}
function deleteSelectedClip(){
  const f = findClip(ED.selClip);
  if(!f) return;
  pushUndo();
  const i = f.track.clips.indexOf(f.clip);
  f.track.clips.splice(i, 1);
  ED.selClip = null;
  if(ED.playing && ED.playhead > totalDur()) ED.playhead = 0;
  markDirty(); renderAll();
}
function duplicateSelectedClip(){
  const f = findClip(ED.selClip);
  if(!f) return;
  pushUndo();
  const c = f.clip;
  const nc = Object.assign({}, c, {id: uid(), start: snapTime(c.start + c.dur + 0.001)});
  f.track.clips.push(nc);
  ED.selClip = nc.id; ED.selTrack = f.track.id;
  markDirty(); renderAll();
}
function splitAtPlayhead(){
  const pos = ED.playhead;
  const cands = [];
  const sel = findClip(ED.selClip);
  if(sel && pos > sel.clip.start + 0.02 && pos < sel.clip.start + sel.clip.dur - 0.02){
    cands.push(sel);
  }
  if(!cands.length){
    ED.proj.tracks.forEach(t => {
      if(t.mute) return;
      t.clips.forEach(c => {
        if(pos > c.start + 0.02 && pos < c.start + c.dur - 0.02) cands.push({track: t, clip: c});
      });
    });
  }
  if(!cands.length){
    toastEd("请先把播放头移到片段内部（点击时间线空白处定位），再切分", "error");
    return;
  }
  pushUndo();
  let lastNew = null, lastTrack = null;
  cands.forEach(f => {
    const c = f.clip;
    const left = pos - c.start;
    const right = Object.assign({}, c, {
      id: uid(), start: round4(pos), in: round4(c.in + left), dur: round4(c.dur - left),
      fadeIn: Math.min(0.006, (c.dur - left) / 2), fadeOut: c.fadeOut,
    });
    c.dur = round4(left);
    c.fadeIn = Math.min(c.fadeIn, c.dur);
    c.fadeOut = Math.min(0.006, c.dur / 2);
    c.start = round4(c.start);
    f.track.clips.push(right);
    lastNew = right; lastTrack = f.track;
  });
  ED.selClip = lastNew.id; ED.selTrack = lastTrack.id;
  markDirty(); renderAll();
  toastEd("已在 " + fmtTime(pos) + " 处切分" + (cands.length > 1 ? "（" + cands.length + " 个片段）" : ""), "success");
}
function nudgeSelected(dt){
  const f = findClip(ED.selClip);
  if(!f) return;
  pushUndo();
  f.clip.start = round4(Math.max(0, f.clip.start + dt));
  markDirty(); renderAll();
}

/* ---------- 播放引擎（Web Audio） ---------- */
function stopNodes(){
  ED.nodes.forEach(n => {
    try{ n.src.onended = null; n.src.stop(); }catch(e){}
    try{ n.src.disconnect(); }catch(e){}
    try{ n.cg.disconnect(); }catch(e){}
  });
  ED.nodes = [];
  Object.keys(ED.trackNodes).forEach(k => {
    const n = ED.trackNodes[k];
    try{ n.gain.disconnect(); }catch(e){}
    if(n.panner){ try{ n.panner.disconnect(); }catch(e){} }
  });
  ED.trackNodes = {};
  ED.playing = false;
  if(ED.raf) cancelAnimationFrame(ED.raf);
  ED.raf = 0;
  updatePlayUi();
  edDraw();
}
function applyTrackNode(tr, solo){
  const n = ED.trackNodes[tr.id];
  if(!n || !ac) return;
  const audible = !tr.mute && (!solo || tr.solo);
  n.gain.gain.setTargetAtTime(audible ? tr.volume : 0, ac.currentTime, 0.012);
  if(n.panner) n.panner.pan.setTargetAtTime(clamp(tr.pan || 0, -1, 1), ac.currentTime, 0.012);
}
function syncLiveTracks(){
  const solo = anySolo();
  ED.proj.tracks.forEach(t => applyTrackNode(t, solo));
}

async function edPlay(){
  if(ED.playing) return;
  if(!hasClips()){ toastEd("时间线还是空的，先从左侧素材库添加歌曲或音效", "error"); return; }
  const sids = new Set();
  ED.proj.tracks.forEach(t => t.clips.forEach(c => sids.add(c.sid)));
  for(const sid of sids){
    const rec = srcCache[sid] || await loadSource(sid);
    if(rec.status !== "ready"){ toastEd("有素材尚未就绪：" + (rec.error || sid), "error"); return; }
  }
  ensureCtx();
  const total = totalDur();
  if(total <= 0.02) return;
  if(ED.playhead >= total - 0.02) ED.playhead = 0;
  // 播放歌曲时自动展开右侧歌词面板（有歌词时）
  ED.lyrics.autoOpen = true;
  ED.lyrics.manualClose = false;
  refreshLyrics();
  maybeAutoOpenLyrics();
  ED.playing = true;
  const t0 = ac.currentTime + 0.06;
  ED.playT0 = t0; ED.playPos = ED.playhead;
  const solo = anySolo();
  // 每条轨道：clipGain -> panner -> trackGain -> masterGain
  ED.proj.tracks.forEach(t => {
    const g = ac.createGain();
    g.gain.value = (!t.mute && (!solo || t.solo)) ? t.volume : 0;
    g.connect(masterGain);
    let pan = null, input = g;
    if(ac.createStereoPanner){
      pan = ac.createStereoPanner();
      pan.pan.value = clamp(t.pan || 0, -1, 1);
      pan.connect(g);
      input = pan;
    }
    ED.trackNodes[t.id] = {gain: g, panner: pan, input: input};
  });
  masterGain.gain.setTargetAtTime(ED.proj.master, ac.currentTime, 0.01);
  ED.nodes = [];
  ED.proj.tracks.forEach(t => {
    const node = ED.trackNodes[t.id];
    t.clips.forEach(c => {
      const rec = srcCache[c.sid];
      if(!rec || rec.status !== "ready") return;
      if(c.start + c.dur <= ED.playhead + 0.002) return;
      const skip = Math.max(0, ED.playhead - c.start);
      const offset = c.in + skip;
      if(offset >= rec.dur - 0.005) return;
      const dur = Math.max(0.005, Math.min(c.dur - skip, rec.dur - offset));
      const when = t0 + Math.max(0, c.start - ED.playhead);
      const src = ac.createBufferSource();
      src.buffer = rec.buffer;
      const cg = ac.createGain();
      const gv = Math.max(0, c.gain);
      const fi = clamp(c.fadeIn || 0, 0, c.dur);
      const fo = clamp(c.fadeOut || 0, 0, c.dur);
      cg.gain.setValueAtTime(gv, when);
      if(fi > 0.003){
        if(skip < fi){
          cg.gain.setValueAtTime(Math.max(0.0001, gv * (skip / fi)), when);
          cg.gain.linearRampToValueAtTime(gv, when + (fi - skip));
        }
      }
      if(fo > 0.003){
        const foStart = c.dur - fo;
        if(skip < foStart){
          cg.gain.setValueAtTime(gv, when + (foStart - skip));
        }
        cg.gain.linearRampToValueAtTime(0.0001, when + Math.max(0.002, c.dur - skip));
      }
      src.connect(cg);
      cg.connect(node.input);
      src.start(when, offset, dur);
      src.onended = () => { try{ cg.disconnect(); }catch(e){} };
      ED.nodes.push({src: src, cg: cg});
    });
  });
  updatePlayUi();
  ED.raf = requestAnimationFrame(playTick);
}

function playTick(){
  if(!ED.playing) return;
  const total = totalDur();
  const cur = ED.playPos + Math.max(0, ac.currentTime - ED.playT0);
  if(cur >= total - 0.01){
    if(ED.loop && total > 0.2){
      ED.playhead = 0;
      stopNodes();
      edPlay();
      return;
    }
    ED.playhead = 0;
    stopNodes();
    updateTimeUi();
    return;
  }
  ED.playhead = cur;
  drawPlayLayer();
  updateTimeUi();
  ED.raf = requestAnimationFrame(playTick);
}
function edPause(){
  if(!ED.playing) return;
  const total = totalDur();
  ED.playhead = clamp(ED.playPos + Math.max(0, ac.currentTime - ED.playT0), 0, total);
  stopNodes();
  updateTimeUi();
}
function edStopAll(){
  stopNodes();
  ED.playhead = 0;
  updateTimeUi();
}
function setPlayhead(t, keepPlay){
  const total = Math.max(totalDur(), 0);
  ED.playhead = clamp(t, 0, Math.max(0, total));
  if(ED.playing && keepPlay !== false){
    stopNodes();
    edPlay();
  }else{
    drawPlayLayer();
    updateTimeUi();
  }
}

/* ---------- 播放头拖动（红色播放头线 / 标尺） ---------- */
const PLAY_HIT = 6;   // 播放头线左右各 6px 内按下即视为抓住播放头

function scrubTimeAt(clientX, altKey){
  const wrap = ed$("#edCanvasWrap");
  const r = wrap.getBoundingClientRect();
  const x = clientX - r.left + wrap.scrollLeft;
  return snapTime(x / ED.zoom, altKey);
}
function beginScrub(e, el){
  if(!ED.proj) return;
  if(ED.playing) edPause();   // 拖动播放头时先暂停，避免边播边跳
  ED.scrub = {pointerId: e.pointerId};
  if(el) el.style.cursor = "ew-resize";
  try{ el.setPointerCapture(e.pointerId); }catch(err){}
}
function scrubMove(e){
  const s = ED.scrub;
  if(!s || e.pointerId !== s.pointerId) return;
  e.preventDefault();
  // 拖到视口左右边缘时自动滚动时间线
  const wrap = ed$("#edCanvasWrap");
  const r = wrap.getBoundingClientRect();
  const EDGE = 30;
  let dx = 0;
  if(e.clientX < r.left + EDGE) dx = -(r.left + EDGE - e.clientX) * 0.45;
  else if(e.clientX > r.right - EDGE) dx = (e.clientX - (r.right - EDGE)) * 0.45;
  if(dx){
    const before = wrap.scrollLeft;
    wrap.scrollLeft = Math.max(0, before + dx);
    if(wrap.scrollLeft !== before) ed$("#edRulerWrap").scrollLeft = wrap.scrollLeft;
  }
  setPlayhead(scrubTimeAt(e.clientX, e.altKey), false);
}
function endScrub(e){
  const s = ED.scrub;
  if(!s || (e && e.pointerId !== undefined && e.pointerId !== s.pointerId)) return;
  ED.scrub = null;
  const cv = ed$("#edCanvas");
  if(cv) cv.style.cursor = "default";
  const rw = ed$("#edRulerWrap");
  if(rw) rw.style.cursor = "";
}
function onRulerPointerDown(e){
  if(e.button !== 0 || !ED.proj) return;
  e.preventDefault();
  const el = ed$("#edRulerWrap");
  beginScrub(e, el);
  setPlayhead(scrubTimeAt(e.clientX, e.altKey), false);
}

/* ---------- 渲染：尺寸 & 网格 ---------- */
function wrapRect(){
  const el = ed$("#edCanvasWrap");
  return {scrollLeft: el.scrollLeft, scrollTop: el.scrollTop, w: el.clientWidth, h: el.clientHeight};
}
function timelineWidth(){
  const wr = wrapRect();
  return Math.max(wr.w, Math.ceil((Math.max(totalDur() + 8, 24)) * ED.zoom));
}
function gridSteps(){
  const z = ED.zoom;
  if(ED.snap === "beat"){
    const beat = 60 / (ED.proj.bpm || 120);
    if(beat * z >= 6) return {major: beat * 4, minor: beat};
  }
  const cands = [0.1, 0.25, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300];
  let major = 300;
  for(const c of cands){ if(c * z >= 62){ major = c; break; } }
  return {major: major, minor: major / 5};
}

function drawRuler(W){
  const cv = ed$("#edRuler");
  const dpr = window.devicePixelRatio || 1;
  if(cv.width !== Math.round(W * dpr) || cv.height !== Math.round(RULER_H * dpr)){
    cv.width = Math.round(W * dpr); cv.height = Math.round(RULER_H * dpr);
    cv.style.width = W + "px"; cv.style.height = RULER_H + "px";
  }
  const g = cv.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, W, RULER_H);
  g.fillStyle = "#fbfbfd"; g.fillRect(0, 0, W, RULER_H);
  g.strokeStyle = "rgba(0,0,0,.10)"; g.beginPath(); g.moveTo(0, RULER_H - 0.5); g.lineTo(W, RULER_H - 0.5); g.stroke();
  const st = gridSteps();
  const wr = wrapRect();
  const x0 = Math.max(0, wr.scrollLeft - 80), x1 = Math.min(W, wr.scrollLeft + wr.w + 80);
  const t0 = Math.floor((x0 / ED.zoom) / st.major) * st.major;
  g.font = "10px ui-monospace, Consolas, monospace";
  g.textBaseline = "middle";
  for(let t = Math.max(0, t0); t * ED.zoom <= x1; t += st.major){
    const x = Math.round(t * ED.zoom) + 0.5;
    if(x < x0) continue;
    g.strokeStyle = "rgba(0,0,0,.28)";
    g.beginPath(); g.moveTo(x, RULER_H - 9); g.lineTo(x, RULER_H); g.stroke();
    g.fillStyle = "#6e6e76";
    g.fillText(fmtTime(t).replace(/\.0$/, ""), x + 4, 10);
  }
  // 次级刻度
  if(st.minor * ED.zoom >= 7){
    g.strokeStyle = "rgba(0,0,0,.14)";
    const m0 = Math.max(0, Math.floor(x0 / ED.zoom / st.minor) * st.minor);
    for(let t = m0; t * ED.zoom <= x1; t += st.minor){
      const x = Math.round(t * ED.zoom) + 0.5;
      g.beginPath(); g.moveTo(x, RULER_H - 5); g.lineTo(x, RULER_H); g.stroke();
    }
  }
  // 循环区间
  if(ED.loop && totalDur() > 0.2){
    g.fillStyle = "rgba(0,122,255,.10)";
    g.fillRect(0, 0, totalDur() * ED.zoom, 3);
  }
}

function edDraw(){
  if(!ED.proj) return;
  const cv = ed$("#edCanvas");
  const wrapEl = ed$("#edCanvasWrap");
  const dpr = window.devicePixelRatio || 1;
  const W = timelineWidth();
  const H = Math.max(ED.proj.tracks.length * ROW_H, 160);
  if(cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr) || cv.style.width !== W + "px"){
    cv.width = Math.round(W * dpr); cv.height = Math.round(H * dpr);
    cv.style.width = W + "px"; cv.style.height = H + "px";
  }
  const stack = ed$("#edCanvasStack");
  stack.style.width = W + "px"; stack.style.height = H + "px";
  const pl = ed$("#edPlayLayer");
  if(pl.width !== Math.round(W * dpr) || pl.height !== Math.round(H * dpr) || pl.style.width !== W + "px"){
    pl.width = Math.round(W * dpr); pl.height = Math.round(H * dpr);
    pl.style.width = W + "px"; pl.style.height = H + "px";
    ED.lastPlayX = -99;
  }
  drawRuler(W);

  const g = cv.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, W, H);
  const solo = anySolo();

  // 轨道行背景
  ED.proj.tracks.forEach((t, i) => {
    const y = i * ROW_H;
    g.fillStyle = ED.selTrack === t.id ? "rgba(0,122,255,.045)" : (i % 2 ? "#fafafc" : "#ffffff");
    g.fillRect(0, y, W, ROW_H);
    g.strokeStyle = "rgba(0,0,0,.07)";
    g.beginPath(); g.moveTo(0, y + ROW_H - 0.5); g.lineTo(W, y + ROW_H - 0.5); g.stroke();
  });

  // 网格
  const st = gridSteps();
  const wr = wrapRect();
  const x0 = Math.max(0, wr.scrollLeft - 30), x1 = Math.min(W, wr.scrollLeft + wr.w + 30);
  if(st.minor * ED.zoom >= 6){
    g.strokeStyle = "rgba(0,0,0,.035)"; g.lineWidth = 1;
    const m0 = Math.max(0, Math.floor((x0 / ED.zoom) / st.minor) * st.minor);
    g.beginPath();
    for(let t = m0; t * ED.zoom <= x1; t += st.minor){
      const x = Math.round(t * ED.zoom) + 0.5;
      g.moveTo(x, 0); g.lineTo(x, H);
    }
    g.stroke();
  }
  g.strokeStyle = "rgba(0,0,0,.075)"; g.lineWidth = 1;
  const M0 = Math.max(0, Math.floor((x0 / ED.zoom) / st.major) * st.major);
  g.beginPath();
  for(let t = M0; t * ED.zoom <= x1; t += st.major){
    const x = Math.round(t * ED.zoom) + 0.5;
    g.moveTo(x, 0); g.lineTo(x, H);
  }
  g.stroke();

  // 片段
  ED.proj.tracks.forEach((t, i) => {
    const dim = t.mute || (solo && !t.solo);
    t.clips.forEach(c => drawClip(g, t, i, c, dim, x0, x1));
  });

  // 空状态提示
  if(!hasClips()){
    const ex = Math.max(24, wr.scrollLeft + 26);
    const ey = ED.proj.tracks.length ? ROW_H / 2 + 8 : 62;
    g.fillStyle = "rgba(0,0,0,.42)";
    g.font = "600 13px -apple-system, 'Microsoft YaHei', sans-serif";
    g.textBaseline = "middle";
    g.fillText("时间线还是空的", ex, ey);
    g.fillStyle = "rgba(0,0,0,.32)";
    g.font = "11.5px -apple-system, 'Microsoft YaHei', sans-serif";
    g.fillText("从左侧「作品 / 音效 / 上传」把歌曲或音效点「＋」加到音轨（或直接拖到这里）", ex, ey + 22);
  }
  updateTimeUi();
  drawPlayLayer(true);
}

function drawClip(g, t, ti, c, dim, x0, x1){
  const z = ED.zoom;
  const x = c.start * z, w = Math.max(3, c.dur * z);
  if(x + w < x0 - 20 || x > x1 + 20) return;
  const y = ti * ROW_H;
  const top = y + 7, h = ROW_H - 14;
  const col = t.color || "#4f7cff";
  const sel = ED.selClip === c.id;
  const r = 7;

  g.save();
  if(dim) g.globalAlpha = 0.55;

  roundRect(g, x, top, w, h, r);
  g.fillStyle = sel ? hexA(col, 0.26) : hexA(col, 0.13);
  g.fill();

  // 波形
  const rec = srcCache[c.sid];
  g.save();
  roundRect(g, x, top, w, h, r);
  g.clip();
  const wy0 = top + 19, wy1 = top + h - 4;
  const cy = (wy0 + wy1) / 2, amp = (wy1 - wy0) / 2;
  if(rec && rec.status === "ready" && rec.peaks){
    const pk = rec.peaks, N = pk.max.length, sd = rec.dur || 1;
    g.fillStyle = hexA(col, sel ? 0.98 : 0.78);
    const vx0 = Math.max(x, x0), vx1 = Math.min(x + w, x1);
    const stepPx = 2;
    for(let px = vx0; px < vx1; px += stepPx){
      const ta = c.in + (px - x) / z, tb = c.in + (px + stepPx - x) / z;
      let i0 = Math.floor(ta / sd * N), i1 = Math.floor(tb / sd * N) + 1;
      i0 = clamp(i0, 0, N - 1); i1 = clamp(i1, i0 + 1, N);
      let hi = 0, lo = 0;
      for(let k = i0; k < i1; k++){
        if(pk.max[k] > hi) hi = pk.max[k];
        if(pk.min[k] < lo) lo = pk.min[k];
      }
      const yt = cy - Math.min(1, hi) * amp, yb = cy - Math.max(-1, lo) * amp;
      g.fillRect(px, yt, 1.5, Math.max(1, yb - yt));
    }
  }else if(rec && rec.status === "error"){
    g.fillStyle = "rgba(200,40,40,.85)";
    g.font = "11px -apple-system, 'Microsoft YaHei', sans-serif";
    g.fillText("音频不可用", x + 8, cy);
  }else{
    g.fillStyle = "rgba(0,0,0,.35)";
    g.font = "11px -apple-system, 'Microsoft YaHei', sans-serif";
    g.fillText("载入波形…", x + 8, cy);
  }

  // 淡入 / 淡出 阴影示意
  const fi = clamp(c.fadeIn || 0, 0, c.dur), fo = clamp(c.fadeOut || 0, 0, c.dur);
  if(fi > 0.02 && fi * z > 2){
    const fx = x + fi * z;
    g.fillStyle = "rgba(255,255,255,.55)";
    g.beginPath(); g.moveTo(x, top); g.lineTo(fx, top); g.lineTo(x, top + h); g.closePath(); g.fill();
    g.strokeStyle = hexA(col, .8); g.lineWidth = 1;
    g.beginPath(); g.moveTo(x, top + h); g.lineTo(fx, top); g.stroke();
  }
  if(fo > 0.02 && fo * z > 2){
    const fx = x + w - fo * z;
    g.fillStyle = "rgba(255,255,255,.55)";
    g.beginPath(); g.moveTo(x + w, top); g.lineTo(fx, top); g.lineTo(x + w, top + h); g.closePath(); g.fill();
    g.strokeStyle = hexA(col, .8); g.lineWidth = 1;
    g.beginPath(); g.moveTo(fx, top); g.lineTo(x + w, top + h); g.stroke();
  }

  // 顶部标题条
  g.fillStyle = hexA(col, sel ? 0.92 : 0.80);
  g.fillRect(x, top, w, 17);
  g.fillStyle = "#fff";
  g.font = "600 10.5px -apple-system, 'Microsoft YaHei', sans-serif";
  g.textBaseline = "middle";
  const title = c.name || "音频";
  const maxChars = Math.max(1, Math.floor((w - 12) / 7));
  g.fillText(title.length > maxChars ? title.slice(0, maxChars - 1) + "…" : title, x + 6, top + 9);
  const badges = [];
  if(c.gain !== 1) badges.push(fmtDb(c.gain).replace(" ", ""));
  const badgeTxt = badges.join(" · ");
  if(badgeTxt){
    g.font = "600 9.5px ui-monospace, Consolas, monospace";
    const bw = g.measureText(badgeTxt).width + 8;
    if(w > bw + 40){
      g.fillStyle = "rgba(255,255,255,.85)";
      roundRect(g, x + w - bw - 4, top + 2.5, bw, 12, 3); g.fill();
      g.fillStyle = hexA(col, 1); g.fillText(badgeTxt, x + w - bw + 0, top + 9);
    }
  }
  g.restore();

  // 边框
  roundRect(g, x + 0.5, top + 0.5, Math.max(1, w - 1), h - 1, r);
  g.lineWidth = sel ? 2 : 1;
  g.strokeStyle = sel ? col : hexA(col, 0.55);
  g.stroke();

  // 选中时左右裁剪把手
  if(sel && w > 18){
    g.fillStyle = "#fff";
    roundRect(g, x + 2, top + h / 2 - 10, 4, 20, 2); g.fill();
    roundRect(g, x + w - 6, top + h / 2 - 10, 4, 20, 2); g.fill();
    g.strokeStyle = hexA(col, .9); g.lineWidth = 1;
    roundRect(g, x + 2.5, top + h / 2 - 9.5, 3, 19, 1.5); g.stroke();
    roundRect(g, x + w - 5.5, top + h / 2 - 9.5, 3, 19, 1.5); g.stroke();
  }
  g.restore();
}

function drawPlayLayer(full){
  const pl = ed$("#edPlayLayer");
  const g = pl.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const W = pl.width / dpr, H = pl.height / dpr;
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  if(full){
    g.clearRect(0, 0, W, H);
    ED.lastPlayX = -99;
  }
  const nx = ED.playhead * ED.zoom;
  const px = Math.round(nx) + 0.5;
  if(ED.lastPlayX === px) return;
  const clearAround = (cx) => { if(cx >= -10) g.clearRect(cx - 8, 0, 16, H); };
  clearAround(ED.lastPlayX);
  clearAround(px);
  g.fillStyle = "#ff3b30";
  g.fillRect(nx - 0.75, 0, 1.5, H);
  g.beginPath();
  g.moveTo(nx - 5, 0); g.lineTo(nx + 5, 0); g.lineTo(nx, 7); g.closePath(); g.fill();
  ED.lastPlayX = px;
}

/* ---------- 轨道头 DOM ---------- */
function renderHeads(){
  const box = ed$("#edHeads");
  const solo = anySolo();
  box.innerHTML = "";
  ED.proj.tracks.forEach((t, i) => {
    const el = document.createElement("div");
    el.className = "ed-head" + (ED.selTrack === t.id ? " sel" : "") + (t.mute || (solo && !t.solo) ? " dim" : "");
    el.dataset.tid = t.id;
    el.style.height = ROW_H + "px";
    el.innerHTML =
      '<span class="ed-head-color" style="background:' + escHtml(t.color) + '"></span>' +
      '<div class="ed-head-top">' +
        '<input class="ed-head-name" value="' + escHtml(t.name) + '" maxlength="24" spellcheck="false" data-act="name">' +
        '<button class="ed-ms' + (t.mute ? " on mute" : "") + '" data-act="mute" title="静音">M</button>' +
        '<button class="ed-ms' + (t.solo ? " on solo" : "") + '" data-act="solo" title="独奏">S</button>' +
        '<button class="ed-ms del" data-act="del" title="删除轨道">×</button>' +
      '</div>' +
      '<div class="ed-head-row"><span class="ed-hl">音量</span>' +
        '<input type="range" class="ed-hr" data-act="vol" min="0" max="200" step="1" value="' + Math.round(t.volume * 100) + '">' +
        '<span class="ed-hv" data-hv="vol">' + fmtDb(t.volume) + '</span></div>' +
      '<div class="ed-head-row"><span class="ed-hl">声像</span>' +
        '<input type="range" class="ed-hr" data-act="pan" min="-100" max="100" step="5" value="' + Math.round((t.pan || 0) * 100) + '">' +
        '<span class="ed-hv" data-hv="pan">' + fmtPan(t.pan || 0) + '</span></div>';
    box.appendChild(el);
  });
  const add = document.createElement("button");
  add.className = "ed-add-track"; add.id = "edAddTrack"; add.textContent = "＋ 新建空轨道";
  box.appendChild(add);
  ed$("#edTrackCount").textContent = ED.proj.tracks.length + " 条轨道";
}

function onHeadsClick(e){
  if(e.target.closest("#edAddTrack")){ addEmptyTrack(); return; }
  const btn = e.target.closest("button");
  const head = e.target.closest(".ed-head");
  if(!head) return;
  const tid = head.dataset.tid;
  const tr = ED.proj.tracks.find(t => t.id === tid);
  if(!tr) return;
  ED.selTrack = tid;
  if(!btn) { renderHeads(); edDraw(); return; }
  const act = btn.dataset.act;
  if(act === "mute" || act === "solo"){
    pushUndo();
    tr[act] = !tr[act];
    if(act === "solo" && tr.solo) tr.mute = false;
    markDirty(); syncLiveTracks(); renderAll();
  }else if(act === "del"){
    deleteTrack(tid);
  }
}
function onHeadsInput(e){
  const el = e.target;
  const head = el.closest(".ed-head");
  if(!head) return;
  const tid = head.dataset.tid;
  const tr = ED.proj.tracks.find(t => t.id === tid);
  if(!tr) return;
  const act = el.dataset.act;
  if(act === "name"){
    tr.name = el.value.slice(0, 24) || "未命名轨道";
    markDirty();
  }else if(act === "vol"){
    tr.volume = clamp(parseInt(el.value, 10) / 100, 0, 2);
    const lab = head.querySelector('[data-hv="vol"]'); if(lab) lab.textContent = fmtDb(tr.volume);
    markDirty(); syncLiveTracks();
  }else if(act === "pan"){
    tr.pan = clamp(parseInt(el.value, 10) / 100, -1, 1);
    const lab = head.querySelector('[data-hv="pan"]'); if(lab) lab.textContent = fmtPan(tr.pan);
    markDirty(); syncLiveTracks();
  }
}

/* ---------- 片段属性条 ---------- */
function renderInspector(){
  const box = ed$("#edInspector");
  const f = findClip(ED.selClip);
  if(!f){
    box.innerHTML = '<div class="ed-insp-empty">选中一个片段后，可在这里调节片段增益、淡入淡出与起点/时长；拖动片段可移动或换轨，拖动左右边缘可裁剪，按 S 在播放头处切分；点击或拖动顶部标尺、抓住红色播放头线拖动都能移动播放头</div>';
    return;
  }
  const c = f.clip;
  const db = c.gain <= 0.0005 ? -24 : clamp(Math.round(20 * Math.log10(c.gain) * 2) / 2, -24, 12);
  const maxFo = Math.min(5, Math.max(0.05, Math.round(c.dur * 100) / 100));
  const fi = Math.min(c.fadeIn || 0, c.dur), fo = Math.min(c.fadeOut || 0, c.dur);
  box.innerHTML =
    '<div class="ed-insp-title"><span class="ed-insp-dot" style="background:' + escHtml(f.track.color) + '"></span>' +
      '<span class="ed-insp-name">' + escHtml(c.name) + '</span>' +
      '<span class="ed-insp-track">' + escHtml(f.track.name) + '</span></div>' +
    '<label class="ed-insp-field">起点 <input type="number" id="inspStart" step="0.1" min="0" value="' + round4(c.start).toFixed(2) + '"> s</label>' +
    '<label class="ed-insp-field">时长 <input type="number" id="inspDur" step="0.1" min="0.05" value="' + round4(c.dur).toFixed(2) + '"> s</label>' +
    '<label class="ed-insp-field ed-insp-range">增益 <input type="range" id="inspGain" min="-24" max="12" step="0.5" value="' + db + '"> <b id="inspGainVal">' + fmtDb(c.gain) + '</b></label>' +
    '<label class="ed-insp-field ed-insp-range">淡入 <input type="range" id="inspFadeIn" min="0" max="' + maxFo + '" step="0.05" value="' + fi.toFixed(2) + '"> <b id="inspFadeInVal">' + fi.toFixed(2) + 's</b></label>' +
    '<label class="ed-insp-field ed-insp-range">淡出 <input type="range" id="inspFadeOut" min="0" max="' + maxFo + '" step="0.05" value="' + fo.toFixed(2) + '"> <b id="inspFadeOutVal">' + fo.toFixed(2) + 's</b></label>';
}
function onInspectorInput(e){
  const f = findClip(ED.selClip);
  if(!f) return;
  const c = f.clip, el = e.target;
  if(el.id === "inspGain"){
    const db = parseFloat(el.value);
    c.gain = db <= -24 ? Math.pow(10, -24 / 20) : Math.pow(10, db / 20);
    c.gain = round4(c.gain);
    const lab = ed$("#inspGainVal"); if(lab) lab.textContent = fmtDb(c.gain);
  }else if(el.id === "inspFadeIn"){
    c.fadeIn = round4(clamp(parseFloat(el.value) || 0, 0, c.dur));
    const lab = ed$("#inspFadeInVal"); if(lab) lab.textContent = c.fadeIn.toFixed(2) + "s";
  }else if(el.id === "inspFadeOut"){
    c.fadeOut = round4(clamp(parseFloat(el.value) || 0, 0, c.dur));
    const lab = ed$("#inspFadeOutVal"); if(lab) lab.textContent = c.fadeOut.toFixed(2) + "s";
  }else if(el.id === "inspStart"){
    c.start = round4(Math.max(0, parseFloat(el.value) || 0));
  }else if(el.id === "inspDur"){
    const maxDur = c.srcDur > 0 ? Math.max(0.05, c.srcDur - c.in) : 3600;
    c.dur = round4(clamp(parseFloat(el.value) || 0.05, MIN_CLIP, maxDur));
  }else return;
  markDirty(); refreshLyrics(); edDraw();
}

/* ---------- 时间线交互 ---------- */
function canvasPoint(e){
  const cv = ed$("#edCanvas");
  const r = cv.getBoundingClientRect();
  return {x: e.clientX - r.left, y: e.clientY - r.top};
}
function hitTest(x, y){
  const ti = Math.floor(y / ROW_H);
  if(ti < 0 || ti >= ED.proj.tracks.length) return {type: "empty", ti: ti};
  const t = ED.proj.tracks[ti];
  let hit = null;
  for(const c of t.clips){
    const x0 = c.start * ED.zoom, x1 = (c.start + c.dur) * ED.zoom;
    if(x >= x0 - 2 && x <= x1 + 2){
      let zone = "move";
      if(x1 - x0 > 18){
        if(x - x0 <= 7) zone = "trimL";
        else if(x1 - x <= 7) zone = "trimR";
      }
      if(c.id === ED.selClip) hit = {type: "clip", track: t, ti: ti, clip: c, zone: zone};  // 选中片段优先
      else if(!hit) hit = {type: "clip", track: t, ti: ti, clip: c, zone: zone};
    }
  }
  return hit || {type: "empty", ti: ti};
}

function onCanvasPointerDown(e){
  if(e.button !== 0) return;
  const pt = canvasPoint(e);
  // 抓住红色播放头线：按住即可拖动播放头（优先于片段与裁剪边缘）
  if(Math.abs(pt.x - ED.playhead * ED.zoom) <= PLAY_HIT){
    beginScrub(e, ed$("#edCanvas"));
    e.preventDefault();
    return;
  }
  const hit = hitTest(pt.x, pt.y);
  if(hit.type === "clip"){
    const wasSelected = ED.selClip === hit.clip.id;
    ED.selTrack = hit.track.id;
    ED.selClip = hit.clip.id;
    ED.dragInfo = {
      mode: hit.zone, clipId: hit.clip.id, fromTi: hit.ti,
      clientX: e.clientX, clientY: e.clientY,
      orig: {start: hit.clip.start, in: hit.clip.in, dur: hit.clip.dur, srcDur: hit.clip.srcDur},
      snapBefore: snapshot(), moved: false, wasSelected: wasSelected,
    };
    ed$("#edCanvas").style.cursor = hit.zone === "move" ? "grabbing" : "ew-resize";
    renderHeads(); renderInspector(); edDraw();
    try{ ed$("#edCanvas").setPointerCapture(e.pointerId); }catch(err){}
  }else{
    ED.selClip = null;
    ED.selTrack = (hit.ti >= 0 && hit.ti < ED.proj.tracks.length) ? ED.proj.tracks[hit.ti].id : null;
    ED.dragInfo = null;
    setPlayhead(snapTime(pt.x / ED.zoom), true);
    renderHeads(); renderInspector(); edDraw();
  }
  e.preventDefault();
}
function onCanvasPointerMove(e){
  const cv = ed$("#edCanvas");
  if(ED.scrub){ scrubMove(e); return; }
  const drag = ED.dragInfo;
  if(!drag){
    const pt = canvasPoint(e);
    if(Math.abs(pt.x - ED.playhead * ED.zoom) <= PLAY_HIT){ cv.style.cursor = "ew-resize"; return; }
    const hit = hitTest(pt.x, pt.y);
    cv.style.cursor = hit.type === "clip" ? (hit.zone === "move" ? "grab" : "ew-resize") : "default";
    return;
  }
  const f = findClip(drag.clipId);
  if(!f) { ED.dragInfo = null; return; }
  const c = f.clip;
  const dx = e.clientX - drag.clientX;
  const dt = dx / ED.zoom;
  const off = e.altKey;   // 临时关闭吸附
  const o = drag.orig;
  if(drag.mode === "move"){
    let ns = snapTime(o.start + dt, off);
    ns = Math.max(0, round4(ns));
    // 垂直方向换轨
    const wrapEl = ed$("#edCanvasWrap");
    const r = ed$("#edCanvas").getBoundingClientRect();
    const py = e.clientY - r.top;
    let toTi = clamp(Math.floor(py / ROW_H), 0, Math.max(0, ED.proj.tracks.length - 1));
    if(toTi !== drag.fromTi && ED.proj.tracks[toTi] && ED.proj.tracks[toTi].id !== f.track.id){
      const fromList = f.track.clips;
      fromList.splice(fromList.indexOf(c), 1);
      ED.proj.tracks[toTi].clips.push(c);
      drag.fromTi = toTi;
      ED.selTrack = ED.proj.tracks[toTi].id;
      renderHeads();
    }
    if(Math.abs(ns - o.start) > 1e-4 || drag.moved){
      c.start = ns;
    }
  }else if(drag.mode === "trimL"){
    let ns = snapTime(o.start + dt, off);
    const minS = Math.max(0, o.start - o.in);
    const maxS = o.start + o.dur - MIN_CLIP;
    ns = clamp(ns, minS, maxS);
    const d = ns - o.start;
    if(Math.abs(d) > 1e-4 || drag.moved){
      c.start = round4(ns);
      c.in = round4(Math.max(0, o.in + d));
      c.dur = round4(o.dur - d);
      c.fadeIn = Math.min(c.fadeIn || 0, c.dur);
      c.fadeOut = Math.min(c.fadeOut || 0, c.dur);
    }
  }else if(drag.mode === "trimR"){
    let ne = snapTime(o.start + o.dur + dt, off);
    const maxDur = o.srcDur > 0 ? (o.srcDur - o.in) : 3600;
    let nd = clamp(ne - o.start, MIN_CLIP, Math.max(MIN_CLIP, maxDur));
    if(Math.abs(nd - o.dur) > 1e-4 || drag.moved){
      c.dur = round4(nd);
      c.fadeIn = Math.min(c.fadeIn || 0, c.dur);
      c.fadeOut = Math.min(c.fadeOut || 0, c.dur);
    }
  }
  drag.moved = true;
  edDraw();
  updateInspectorValues(f);
  e.preventDefault();
}
function updateInspectorValues(f){
  if(!f || ED.selClip !== f.clip.id) return;
  const c = f.clip;
  const s = ed$("#inspStart"), d = ed$("#inspDur");
  if(s && document.activeElement !== s) s.value = round4(c.start).toFixed(2);
  if(d && document.activeElement !== d) d.value = round4(c.dur).toFixed(2);
  const fi = ed$("#inspFadeIn"), fo = ed$("#inspFadeOut");
  if(fi && document.activeElement !== fi) fi.value = Math.min(c.fadeIn || 0, c.dur).toFixed(2);
  if(fo && document.activeElement !== fo) fo.value = Math.min(c.fadeOut || 0, c.dur).toFixed(2);
}
function onCanvasPointerUp(e){
  if(ED.scrub){ endScrub(e); return; }
  const drag = ED.dragInfo;
  ED.dragInfo = null;
  ed$("#edCanvas").style.cursor = "grab";
  if(!drag) return;
  if(drag.moved && snapshot() !== drag.snapBefore){
    pushUndoSnap(drag.snapBefore);
    markDirty();
    renderAll();
  }else{
    renderInspector(); edDraw();
  }
}

/* ---------- 素材库 ---------- */
async function refreshLibrary(){
  try{
    const r = await fetch(API + "/api/editor/library").then(x => x.json());
    if(!r.ok) throw new Error(r.error || "读取失败");
    ED.lib = {songs: r.songs || [], sfx: r.sfx || [], uploads: r.uploads || []};
    ED.ffmpegOk = !!r.ffmpeg;
    renderLibList();
  }catch(e){
    ed$("#edLibList").innerHTML = '<div class="ed-lib-empty">素材库读取失败：' + escHtml(e.message) + '</div>';
  }
}
function libItem(sid){
  const all = [].concat(ED.lib.songs, ED.lib.sfx, ED.lib.uploads);
  return all.find(x => x.sid === sid) || null;
}
function renderLibList(){
  const box = ed$("#edLibList");
  const items = ED.lib[ED.libTab] || [];
  if(!items.length){
    box.innerHTML = '<div class="ed-lib-empty">' + (ED.libTab === "uploads" ? "还没有上传音频，点下方「上传本地音频」添加 mp3 / m4a / wav / flac" : "暂无素材") + '</div>';
    return;
  }
  const html = items.map(it => {
    const rec = srcCache[it.sid];
    let extra = "";
    if(rec && rec.status === "ready") extra = " · " + fmtTime(rec.dur);
    const date = (it.created_at || "").replace("T", " ").slice(5, 16);
    const sub = [it.model_name || "", date + extra].filter(Boolean).join(" · ");
    const playing = ED.previewSid === it.sid;
    return '<div class="ed-lib-item" draggable="true" data-sid="' + escHtml(it.sid) + '" title="拖到右侧时间线，或点＋添加到当前轨道">' +
      '<div class="ed-lib-info">' +
        (it.chosen ? '<span class="ed-lib-star" title="配音时选用的结果">★</span>' : '') +
        '<div class="ed-lib-title">' + escHtml(it.title || "音频") +
          (it.has_lyrics ? ' <span class="ed-tag lyr" title="带歌词：加到时间线后可在右侧歌词面板同步显示">♪ 词</span>' : '') + '</div>' +
        '<div class="ed-lib-sub">' + escHtml(sub) + '</div>' +
      '</div>' +
      '<button class="ed-lib-btn prev' + (playing ? " on" : "") + '" data-act="prev" title="试听">' + (playing ? "❚❚" : "▶") + '</button>' +
      '<button class="ed-lib-btn add" data-act="add" title="添加到当前轨道（播放头位置）">＋</button>' +
    '</div>';
  }).join("");
  box.innerHTML = html;
}
async function onLibClick(e){
  const btn = e.target.closest(".ed-lib-btn");
  if(!btn) return;
  const itemEl = btn.closest(".ed-lib-item");
  const sid = itemEl.dataset.sid;
  const item = libItem(sid);
  if(!item) return;
  if(btn.dataset.act === "prev"){
    togglePreview(item);
  }else if(btn.dataset.act === "add"){
    btn.classList.add("busy");
    btn.textContent = "…";
    await addClipFromItem(item, ED.selTrack, ED.playhead);
    renderLibList();
  }
}
function togglePreview(item){
  const audio = ed$("#edPreviewAudio");
  if(ED.previewSid === item.sid && !audio.paused){
    audio.pause();
    ED.previewSid = null;
    renderLibList();
    return;
  }
  ED.previewSid = item.sid;
  renderLibList();
  audio.src = API + "/api/editor/stream?sid=" + encodeURIComponent(item.sid);
  audio.play().then(() => renderLibList()).catch(err => {
    toastEd("试听失败：" + (err.message || err), "error");
    ED.previewSid = null; renderLibList();
  });
}
function onLibDragStart(e){
  const itemEl = e.target.closest(".ed-lib-item");
  if(!itemEl) return;
  ED.dragSid = itemEl.dataset.sid;
  try{
    e.dataTransfer.effectAllowed = "copy";
    e.dataTransfer.setData("text/plain", ED.dragSid);
  }catch(err){}
}
function onTimelineDragOver(e){
  if(!ED.dragSid) return;
  e.preventDefault();
  try{ e.dataTransfer.dropEffect = "copy"; }catch(err){}
  ed$("#edCanvasWrap").classList.add("dropping");
}
function onTimelineDragLeave(e){
  if(e.target === ed$("#edCanvasWrap")) ed$("#edCanvasWrap").classList.remove("dropping");
}
async function onTimelineDrop(e){
  e.preventDefault();
  ed$("#edCanvasWrap").classList.remove("dropping");
  let sid = ED.dragSid;
  try{ sid = e.dataTransfer.getData("text/plain") || sid; }catch(err){}
  ED.dragSid = null;
  if(!sid) return;
  const item = libItem(sid);
  if(!item) return;
  const r = ed$("#edCanvas").getBoundingClientRect();
  const px = e.clientX - r.left, py = e.clientY - r.top;
  const ti = Math.floor(py / ROW_H);
  let trackId = null, dropRow = null;
  if(ti >= 0 && ti < ED.proj.tracks.length) trackId = ED.proj.tracks[ti].id;
  else if(ED.proj.tracks.length) dropRow = ED.proj.tracks.length - 1;
  const t = snapTime(Math.max(0, px / ED.zoom), e.altKey);
  await addClipFromItem(item, trackId, t, dropRow);
}


/* ---------- 同步歌词面板 ---------- */
function lyricClips(){
  const out = [];
  if(!ED.proj) return out;
  const solo = anySolo();
  ED.proj.tracks.forEach(t => {
    if(t.mute || (solo && !t.solo)) return;
    t.clips.forEach(c => out.push({clip: c, track: t}));
  });
  return out;
}
function fetchLyrics(sid){
  const rec = lyCache[sid];
  if(!rec || rec.status !== "loading" || rec.started) return;
  rec.started = true;
  fetch(API + "/api/editor/lyrics?sid=" + encodeURIComponent(sid))
    .then(x => x.json())
    .then(r => {
      if(!r.ok) throw new Error(r.error || "读取歌词失败");
      lyCache[sid] = {
        status: "ready", has_lyrics: !!r.has_lyrics, lines: Array.isArray(r.lines) ? r.lines : [],
        title: r.title || "", source: r.source || "", vocal_sep: !!r.vocal_sep, reason: r.reason || "",
      };
    })
    .catch(e => {
      lyCache[sid] = {status: "ready", has_lyrics: false, lines: [], title: "",
        source: "", reason: (e && e.message) || "读取歌词失败"};
    })
    .then(() => {
      ED.lyrics.dirty = true;
      if(ED.visible){
        refreshLyrics();
        maybeAutoOpenLyrics();
      }
    });
}
function refreshLyrics(){
  if(!ED.proj) return;
  const items = lyricClips();
  items.forEach(({clip}) => {
    if(!lyCache[clip.sid]){
      lyCache[clip.sid] = {status: "loading", has_lyrics: false, lines: [], title: "", source: "", reason: "", started: false};
      fetchLyrics(clip.sid);
    }
  });
  const sig = items.map(x => x.clip.sid + "|" + round4(x.clip.start) + "|" + round4(x.clip.in) + "|" + round4(x.clip.dur)).join(";");
  if(sig !== ED.lyrics.sig || ED.lyrics.dirty){
    ED.lyrics.sig = sig;
    ED.lyrics.dirty = false;
    rebuildLyricLines();
    renderLyricsPanel();
  }
}
function rebuildLyricLines(){
  const arr = [];
  lyricClips().forEach(({clip}) => {
    const rec = lyCache[clip.sid];
    if(!rec || rec.status !== "ready" || !rec.has_lyrics || !rec.lines.length) return;
    const end = clip.in + clip.dur;
    rec.lines.forEach(ln => {
      const t = +ln.t;
      if(!isFinite(t) || t < clip.in - 0.06 || t >= end - 0.02) return;
      arr.push({
        t: clip.start + Math.max(0, t - clip.in), text: ln.text, kind: ln.kind || "lyric",
        section: ln.section || "", sid: clip.sid, clipId: clip.id, title: rec.title || clip.name || "",
      });
    });
  });
  arr.sort((a, b) => a.t - b.t || (a.kind === "cue" ? 1 : 0) - (b.kind === "cue" ? 1 : 0));
  const dedup = [], seen = new Set();
  arr.forEach(ln => {
    const k = Math.round(ln.t * 10) + "|" + ln.text;
    if(seen.has(k)) return;
    seen.add(k); dedup.push(ln);
  });
  ED.lyrics.lines = dedup;
  ED.lyrics.active = -2;
}
function renderLyricsPanel(){
  const titleEl = ed$("#edLyTitle"), subEl = ed$("#edLySub"), body = ed$("#edLyBody");
  if(!titleEl || !subEl || !body) return;
  const lines = ED.lyrics.lines || [];
  const titles = [];
  lines.forEach(l => { if(l.title && !titles.includes(l.title)) titles.push(l.title); });
  titleEl.textContent = titles.length ? titles.join(" · ") : "同步歌词";
  const loading = Object.values(lyCache).some(x => x && x.status === "loading");
  let sub = "";
  if(lines.length){
    const infos = lyricClips().map(x => lyCache[x.clip.sid] || {});
    const srcs = infos.map(i => i.source).filter(Boolean);
    const anyStem = infos.some(i => i.vocal_sep);
    let srcLbl;
    if(srcs.length && srcs.every(s => s === "mms")) srcLbl = (anyStem ? "人声分离 + " : "") + "MMS_FA 强制对齐（逐句定位）";
    else if(srcs.includes("mms")) srcLbl = "MMS_FA / 其他时间轴混合";
    else if(srcs.length && srcs.every(s => s === "asr")) srcLbl = (anyStem ? "人声分离 + " : "") + "ASR 词级对齐（未匹配句插值）";
    else if(srcs.includes("asr")) srcLbl = "ASR / 其他时间轴混合";
    else if(srcs.length && srcs.every(s => s === "light")) srcLbl = (anyStem ? "人声分离后 " : "") + "音频人声能量轻量对齐";
    else if(srcs.includes("light")) srcLbl = "音频对齐 / 估算混合";
    else if(srcs.length && srcs.every(s => s === "timestamps")) srcLbl = "歌词段落时间标记";
    else srcLbl = "按段落 / 句长估算";
    sub = '<span>' + lines.length + ' 句</span><span>' + srcLbl + '</span><span>点击歌词可跳转</span>';
  }else if(loading){
    sub = '<span>正在读取歌词…</span>';
  }
  subEl.innerHTML = sub;
  if(!lines.length){
    let html;
    if(!hasClips()){
      html = '时间线还是空的。把生成过的<b>歌曲</b>加到时间线后，这里会显示带时间戳的同步歌词。';
    }else if(loading){
      html = '正在读取歌曲歌词…';
    }else if(!lyricClips().length){
      html = '当前轨道全部被静音或被独奏排除了，没有可显示歌词的片段。';
    }else{
      const reasons = Array.from(new Set(lyricClips().map(x => lyCache[x.clip.sid]).filter(x => x && x.reason).map(x => x.reason)));
      html = '当前时间线没有可显示的歌词。<br>只有「作品」里生成过的<b>歌曲</b>带歌词；音效与上传音频没有歌词；纯器乐或歌词为空的歌曲也不会生成歌词。' +
        (reasons.length ? '<br><span style="opacity:.8">（' + escHtml(reasons[0]) + '）</span>' : '');
    }
    body.innerHTML = '<div class="ed-ly-empty">' + html + '</div>';
    ED.lyrics.active = -2;
    return;
  }
  let html = "", lastSec = null;
  lines.forEach((ln, i) => {
    if(ln.section && ln.section !== lastSec){
      lastSec = ln.section;
      html += '<div class="ed-ly-sec">' + escHtml(ln.section) + '</div>';
    }
    html += '<div class="ed-ly-line' + (ln.kind === "cue" ? " cue" : "") + '" data-i="' + i + '" title="点击跳转到 ' + fmtTime(ln.t) + '">' +
      '<span class="ed-ly-t">' + fmtTime(ln.t).slice(0, 5) + '</span>' +
      '<span class="ed-ly-txt">' + escHtml(ln.text) + '</span></div>';
  });
  body.innerHTML = html;
  ED.lyrics.active = -2;
  updateLyricsSync();
}
function scrollLyricIntoView(el){
  const body = ed$("#edLyBody");
  if(!body || !el) return;
  const top = el.offsetTop - body.clientHeight * 0.42 + el.offsetHeight / 2;
  const max = Math.max(0, body.scrollHeight - body.clientHeight);
  const target = clamp(top, 0, max);
  if(Math.abs(body.scrollTop - target) > 2){
    try{ body.scrollTo({top: target, behavior: "smooth"}); }
    catch(e){ body.scrollTop = target; }
  }
}
function updateLyricsSync(){
  const ly = ED.lyrics;
  if(!ly || !ED.proj) return;
  const lines = ly.lines || [];
  let idx = -1;
  if(lines.length){
    const t = ED.playhead + 0.03;
    for(let i = 0; i < lines.length; i++){
      if(lines[i].t <= t) idx = i; else break;
    }
  }
  if(idx === ly.active) return;
  ly.active = idx;
  const body = ed$("#edLyBody");
  if(!body) return;
  const prev = body.querySelector(".ed-ly-line.on");
  if(prev) prev.classList.remove("on");
  const cur = idx >= 0 ? body.querySelector('.ed-ly-line[data-i="' + idx + '"]') : null;
  if(cur){
    cur.classList.add("on");
    if(ly.open) scrollLyricIntoView(cur);
  }
}
function setLyricsOpen(open, byUser){
  const ly = ED.lyrics, panel = ed$("#edLyricsPanel");
  if(!panel) return;
  open = !!open;
  if(byUser){
    if(open) ly.manualClose = false;
    else { ly.manualClose = true; ly.autoOpen = false; }
  }
  if(ly.open === open) return;
  ly.open = open;
  panel.classList.toggle("collapsed", !open);
  const edBody = document.querySelector(".ed-body");
  if(edBody) edBody.classList.toggle("ly-open", open);
  const btn = ed$("#edLyBtn");
  if(btn) btn.classList.toggle("active", open);
  refreshLyrics();
  const redraw = () => { if(ED.visible) edDraw(); };
  redraw();
  setTimeout(redraw, 250);
  if(open){
    setTimeout(() => {
      const cur = ed$("#edLyBody .ed-ly-line.on");
      if(cur) scrollLyricIntoView(cur);
    }, 70);
  }
}
function toggleLyricsPanel(){ setLyricsOpen(!ED.lyrics.open, true); }
function maybeAutoOpenLyrics(){
  const ly = ED.lyrics;
  if(!ly.autoOpen || ly.manualClose) return;
  if((ly.lines || []).length){
    ly.autoOpen = false;
    setLyricsOpen(true);
  }
}
function onLyricsClick(e){
  const row = e.target.closest(".ed-ly-line");
  if(!row) return;
  const i = parseInt(row.dataset.i, 10);
  const ln = ED.lyrics.lines[i];
  if(!ln) return;
  setPlayhead(ln.t, true);
}

/* ---------- 上传 ---------- */
async function uploadFiles(files){
  if(!files || !files.length) return;
  for(const file of files){
    const fd = new FormData();
    fd.append("file", file, file.name);
    try{
      const r = await fetch(API + "/api/editor/upload", {method: "POST", body: fd}).then(x => x.json());
      if(!r.ok) throw new Error(r.error || "上传失败");
      toastEd("已上传「" + r.item.title + "」", "success");
    }catch(e){
      toastEd("上传 " + file.name + " 失败：" + e.message, "error");
    }
  }
  ED.libTab = "uploads";
  ed$$("#edLibTabs .ed-side-tab").forEach(b => b.classList.toggle("active", b.dataset.tab === "uploads"));
  await refreshLibrary();
}

/* ---------- 工程（服务端） ---------- */
async function loadProjects(){
  try{
    const r = await fetch(API + "/api/editor/projects").then(x => x.json());
    ED.projects = r.projects || [];
  }catch(e){ ED.projects = []; }
  renderStoreList();
}
function renderStoreList(){
  const box = ed$("#edStoreList");
  if(ED.storeTab === "projects"){
    let html = '<button class="ed-store-new" id="edNewProject">＋ 新建空白工程</button>';
    if(!ED.projects.length) html += '<div class="ed-store-empty">还没有保存的工程。编辑好后点「保存工程」，可长期保存在本机并再次载入。</div>';
    html += ED.projects.map(p =>
      '<div class="ed-store-item" data-pid="' + escHtml(p.id) + '">' +
        '<div class="ed-store-info"><div class="ed-store-title">' + escHtml(p.name || "未命名工程") + '</div>' +
        '<div class="ed-store-sub">' + escHtml((p.updated_at || "").replace("T", " ").slice(5, 16)) + '</div></div>' +
        '<button class="ed-lib-btn" data-act="load" title="载入工程">载入</button>' +
        '<button class="ed-lib-btn del" data-act="delp" title="删除工程">×</button>' +
      '</div>').join("");
    box.innerHTML = html;
  }else{
    if(!ED.exports.length){
      box.innerHTML = '<div class="ed-store-empty">还没有导出记录。点右上角「⇩ 合规导出」生成带 AI 标识的成品。</div>';
      return;
    }
    box.innerHTML = ED.exports.map(e => {
      const dl = e.downloads || {};
      return '<div class="ed-store-item ed-export-item" data-eid="' + escHtml(e.id) + '">' +
        '<div class="ed-store-info">' +
          '<div class="ed-store-title">' + escHtml(e.title || "未命名作品") + '</div>' +
          '<div class="ed-store-sub">' + escHtml((e.format_label || e.format) + " · " + (e.duration || 0).toFixed(1) + "s · " + fmtSize(e.zip_size || e.size_bytes)) + '</div>' +
          '<div class="ed-store-sub">' + escHtml((e.exported_at || "").replace("T", " ").slice(5, 16)) +
            (e.embed_aigc ? ' · <span class="ed-tag ok">AIGC</span>' : '') + (e.explicit_cue ? ' · <span class="ed-tag">提示音</span>' : '') + '</div>' +
        '</div>' +
        '<a class="ed-lib-btn" href="' + escHtml(dl.zip || "#") + '" title="下载合规导出包 zip">zip</a>' +
        '<a class="ed-lib-btn" href="' + escHtml(dl.audio || "#") + '" title="下载音频">♪</a>' +
        (dl.lrc ? '<a class="ed-lib-btn" href="' + escHtml(dl.lrc) + '" title="下载 LRC 同步歌词">LRC</a>' : '') +
        '<button class="ed-lib-btn del" data-act="dele" title="删除导出记录">×</button>' +
      '</div>';
    }).join("");
  }
}
async function loadExports(){
  try{
    const r = await fetch(API + "/api/editor/exports").then(x => x.json());
    ED.exports = r.exports || [];
  }catch(e){ ED.exports = []; }
  if(ED.storeTab === "exports") renderStoreList();
}
async function saveProject(){
  const title = (ed$("#edTitle").value || "").trim() || "未命名作品";
  ED.proj.title = title;
  try{
    const r = await fetch(API + "/api/editor/project/save", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({id: ED.proj.id || null, name: title, data: ED.proj}),
    }).then(x => x.json());
    if(!r.ok) throw new Error(r.error || "保存失败");
    ED.proj.id = r.id;
    const now = new Date();
    markSaved("已保存 " + String(now.getHours()).padStart(2, "0") + ":" + String(now.getMinutes()).padStart(2, "0"));
    saveLocal();
    toastEd("工程已保存到「我的工程」", "success");
    await loadProjects();
  }catch(e){
    toastEd("保存失败：" + e.message, "error");
  }
}
function applyProject(p, id){
  stopNodes();
  ED.proj = normalizeProject(p);
  if(id) ED.proj.id = id;
  ED.selTrack = ED.proj.tracks.length ? ED.proj.tracks[0].id : null;
  ED.selClip = null;
  ED.undo = []; ED.redo = [];
  ED.playhead = 0;
  ed$("#edTitle").value = ED.proj.title;
  ed$("#edBpm").value = ED.proj.bpm;
  ed$("#edMasterVol").value = Math.round(ED.proj.master * 100);
  ed$("#edMasterVal").textContent = fmtDb(ED.proj.master);
  if(masterGain && ac) masterGain.gain.setTargetAtTime(ED.proj.master, ac.currentTime, 0.01);
  markSaved();
  saveLocal();
  ED.proj.tracks.forEach(t => t.clips.forEach(c => { if(!srcCache[c.sid]) loadSource(c.sid); }));
  renderAll();
}
async function onStoreClick(e){
  const t = e.target;
  if(t.closest("#edNewProject")){
    if(hasClips() && ED.dirty && !confirm("新建空白工程会放弃当前未保存的修改，继续？")) return;
    stopNodes();
    ED.proj = freshProject();
    ED.selTrack = null; ED.selClip = null; ED.undo = []; ED.redo = []; ED.playhead = 0;
    ed$("#edTitle").value = ED.proj.title;
    ed$("#edBpm").value = ED.proj.bpm;
    markSaved("新工程");
    saveLocal(); renderAll();
    return;
  }
  const item = t.closest(".ed-store-item");
  if(!item) return;
  const btn = t.closest("button");
  if(item.dataset.pid){
    const pid = item.dataset.pid;
    if(btn && btn.dataset.act === "load"){
      try{
        const r = await fetch(API + "/api/editor/project?id=" + encodeURIComponent(pid)).then(x => x.json());
        if(!r.ok) throw new Error("工程不存在");
        applyProject(r.project.data, pid);
        ED.proj.title = r.project.name || ED.proj.title;
        ed$("#edTitle").value = ED.proj.title;
        toastEd("已载入工程「" + r.project.name + "」", "success");
      }catch(err){ toastEd("载入失败：" + err.message, "error"); }
    }else if(btn && btn.dataset.act === "delp"){
      if(!confirm("删除工程「" + (item.querySelector(".ed-store-title").textContent || "") + "」？此操作不可恢复。")) return;
      await fetch(API + "/api/editor/project/delete", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({id: pid})});
      if(ED.proj.id === pid) ED.proj.id = null;
      loadProjects();
    }
  }else if(item.dataset.eid){
    if(btn && btn.dataset.act === "dele"){
      if(!confirm("删除这条导出记录及其文件？")) return;
      await fetch(API + "/api/editor/export/delete", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({id: item.dataset.eid})});
      loadExports();
    }
  }
}

/* ---------- 合规导出 ---------- */
function buildExportProject(){
  return {
    title: ED.proj.title, artist: ED.proj.artist, master: ED.proj.master, bpm: ED.proj.bpm,
    tracks: ED.proj.tracks.map(t => ({
      id: t.id, name: t.name, color: t.color, volume: t.volume, pan: t.pan, mute: t.mute, solo: t.solo,
      clips: t.clips.map(c => ({
        sid: c.sid, name: c.name, start: c.start, in: c.in, dur: c.dur, srcDur: c.srcDur,
        gain: c.gain, fadeIn: c.fadeIn, fadeOut: c.fadeOut,
      })),
    })),
  };
}
function openExport(){
  if(!hasClips()){ toastEd("时间线还是空的，先添加歌曲或音效再导出", "error"); return; }
  const solo = anySolo();
  const audible = ED.proj.tracks.some(t => !t.mute && (!solo || t.solo) && t.clips.length);
  if(!audible){ toastEd("所有轨道都被静音了，至少保留一条可发声的轨道再导出", "error"); return; }
  ed$("#exTitle").value = ED.proj.title || "";
  ed$("#exArtist").value = ED.proj.artist || "";
  ed$("#exResult").style.display = "none";
  ed$("#exResult").innerHTML = "";
  const go = ed$("#exGo");
  go.disabled = false; go.textContent = "开始导出";
  ed$("#exportModal").style.display = "grid";
}
function closeExport(){ ed$("#exportModal").style.display = "none"; }
async function doExport(){
  const go = ed$("#exGo");
  if(ED.exporting) return;
  const title = (ed$("#exTitle").value || "").trim() || "未命名作品";
  const artist = (ed$("#exArtist").value || "").trim();
  const fmt = ed$("#exFormat").value;
  const rate = parseInt(ed$("#exRate").value, 10) || 48000;
  const norm = ed$("#exNorm").value;
  const cue = ed$("#exCue").checked;
  const aigc = ed$("#exAigc").checked;
  const lrcOn = ed$("#exLrc").checked;
  ED.proj.title = title; ED.proj.artist = artist;
  ed$("#edTitle").value = title;
  markDirty();
  const options = {
    title: title, artist: artist, format: fmt, sample_rate: rate,
    normalize: norm !== "off", target_lufs: norm === "off" ? null : parseFloat(norm),
    explicit_cue: cue, embed_aigc: aigc, include_lrc: lrcOn,
  };
  const box = ed$("#exResult");
  box.style.display = "block";
  box.innerHTML = '<div class="ed-exp-run"><span class="ed-spin"></span>正在混音、响度处理并写入 AI 标识，请稍候…</div>';
  ED.exporting = true;
  go.disabled = true; go.textContent = "正在导出…";
  try{
    const r = await fetch(API + "/api/editor/export", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({project: buildExportProject(), options: options}),
    }).then(x => x.json());
    if(!r.ok) throw new Error(r.error || "导出失败");
    renderExportResult(r.export);
    loadExports();
    toastEd("导出完成", "success");
  }catch(e){
    box.innerHTML = '<div class="ed-exp-err">导出失败：' + escHtml(e.message) + '</div>';
  }finally{
    ED.exporting = false;
    go.disabled = false; go.textContent = "开始导出";
  }
}
function renderExportResult(e){
  const m = e.manifest || {};
  const loud = m.loudness || {};
  const dl = e.downloads || {};
  const loudTxt = loud.normalized
    ? (loud.out_lufs != null ? loud.out_lufs.toFixed(1) + " LUFS / " + (loud.out_true_peak_db != null ? loud.out_true_peak_db.toFixed(1) : "-") + " dBTP（目标 " + loud.target_lufs + " LUFS）" : "已归一化")
    : "未归一化（仅限幅）";
  const aigcBadge = e.embed_aigc
    ? (e.aigc_verified ? '<span class="ed-tag ok">AIGC 元数据回读校验通过</span>' : '<span class="ed-tag warn">AIGC 未通过回读校验</span>')
    : '<span class="ed-tag warn">未写入隐式标识</span>';
  const cueBadge = e.explicit_cue ? '<span class="ed-tag ok">已含 0.8s 节奏提示音</span>' : '<span class="ed-tag warn">未加显式提示音</span>';
  const lyInfo = m.lyrics || {};
  const lrcBadge = lyInfo.included ? '<span class="ed-tag ok">含 LRC 歌词 ' + lyInfo.line_count + ' 句</span>' : '';
  ed$("#exResult").innerHTML =
    '<div class="ed-exp-done">' +
      '<div class="ed-exp-done-head">✅ 导出完成 ·「' + escHtml(e.title) + '」</div>' +
      '<div class="ed-exp-meta">' +
        '<span>' + escHtml(e.format_label || e.format) + ' · ' + escHtml(String(e.sample_rate)) + ' Hz</span>' +
        '<span>时长 ' + (e.duration || 0).toFixed(2) + ' 秒</span>' +
        '<span>' + escHtml(loudTxt) + '</span>' +
        '<span>文件 ' + fmtSize(e.size_bytes) + '</span>' + aigcBadge + cueBadge + lrcBadge +
      '</div>' +
      '<div class="ed-exp-links">' +
        '<a class="ed-tool primary" href="' + escHtml(dl.zip) + '">⇩ 下载合规导出包（zip）</a>' +
        '<a class="ed-tool" href="' + escHtml(dl.audio) + '">音频本体</a>' +
        (dl.lrc ? '<a class="ed-tool" href="' + escHtml(dl.lrc) + '">LRC 歌词</a>' : '') +
        '<a class="ed-tool" href="' + escHtml(dl.txt) + '">合规说明.txt</a>' +
        '<a class="ed-tool" href="' + escHtml(dl.manifest) + '">manifest.json</a>' +
      '</div>' +
      '<div class="ed-exp-hash">ProduceID：' + escHtml(e.id) + ' · SHA-256：' + escHtml((e.sha256 || "").slice(0, 24)) + '…</div>' +
      '<div class="ed-exp-sub">导出包内还包含可再编辑工程文件（.msproj.json）' + (lyInfo.included ? '与同步歌词 ' + escHtml(lyInfo.file || '') : '') + '，下载 zip 后解压即可查看全部文件。</div>' +
    '</div>';
}

/* ---------- 时间线与工具栏状态 ---------- */
function updateTimeUi(){
  const cur = ed$("#edCurTime"), tot = ed$("#edTotalTime");
  if(cur) cur.textContent = fmtTime(ED.playhead);
  if(tot) tot.textContent = fmtTime(totalDur());
  const head = ed$("#edRulerHead");
  if(head){
    if(ED.proj){
      head.style.display = "block";
      head.style.transform = "translateX(" + (ED.playhead * ED.zoom) + "px)";
    }else{
      head.style.display = "none";
    }
  }
  updateLyricsSync();
}
function updatePlayUi(){
  const b = ed$("#edPlay");
  if(b){ b.textContent = ED.playing ? "❚❚" : "▶"; b.classList.toggle("playing", ED.playing); }
}
function updateToolbar(){
  const has = !!findClip(ED.selClip);
  ["#edSplit", "#edDup", "#edDel"].forEach(s => { const b = ed$(s); if(b) b.disabled = !has; });
  const u = ed$("#edUndo"), r = ed$("#edRedo");
  if(u) u.disabled = !ED.undo.length;
  if(r) r.disabled = !ED.redo.length;
}
function renderAll(){
  if(!ED.proj) return;
  renderHeads();
  refreshLyrics();
  edDraw();
  renderInspector();
  updateToolbar();
  updateTimeUi();
  updatePlayUi();
}
function ensurePlayheadVisible(){
  const wrap = ed$("#edCanvasWrap");
  const x = ED.playhead * ED.zoom;
  if(x < wrap.scrollLeft + 20 || x > wrap.scrollLeft + wrap.clientWidth - 40){
    wrap.scrollLeft = Math.max(0, x - wrap.clientWidth * 0.25);
    ed$("#edRulerWrap").scrollLeft = wrap.scrollLeft;
  }
  if(ED.proj.tracks.length && (ED.selTrack)){
    const ti = ED.proj.tracks.findIndex(t => t.id === ED.selTrack);
    if(ti >= 0){
      const y = ti * ROW_H;
      if(y < wrap.scrollTop || y + ROW_H > wrap.scrollTop + wrap.clientHeight){
        wrap.scrollTop = Math.max(0, y - ROW_H * 0.5);
        ed$("#edHeadsWrap").scrollTop = wrap.scrollTop;
      }
    }
  }
}
function applyZoom(f){
  const wrap = ed$("#edCanvasWrap");
  const centerT = (wrap.scrollLeft + wrap.clientWidth / 2) / ED.zoom;
  ED.zoom = clamp(Math.round(ED.zoom * f * 10) / 10, 8, 320);
  saveLocal();
  edDraw();
  wrap.scrollLeft = Math.max(0, centerT * ED.zoom - wrap.clientWidth / 2);
  ed$("#edRulerWrap").scrollLeft = wrap.scrollLeft;
  ED.lastPlayX = -99;
  drawPlayLayer(true);
}

/* ---------- 键盘 ---------- */
function onKeyDown(e){
  if(!ED.visible || document.body.classList.contains("editor-mode") === false) return;
  const tag = (e.target && e.target.tagName || "").toLowerCase();
  if(tag === "input" || tag === "textarea" || tag === "select" || (e.target && e.target.isContentEditable)) return;
  if(ed$("#exportModal").style.display !== "none"){
    if(e.key === "Escape") closeExport();
    return;
  }
  const mod = e.ctrlKey || e.metaKey;
  if(mod && e.key.toLowerCase() === "z"){
    e.preventDefault();
    if(e.shiftKey) doRedo(); else doUndo();
    return;
  }
  if(mod && e.key.toLowerCase() === "y"){ e.preventDefault(); doRedo(); return; }
  if(mod && e.key.toLowerCase() === "d"){ e.preventDefault(); duplicateSelectedClip(); return; }
  if(mod && e.key.toLowerCase() === "s"){ e.preventDefault(); saveProject(); return; }
  if(e.key === " "){
    e.preventDefault();
    if(ED.playing) edPause(); else edPlay();
    return;
  }
  if(e.key === "s" || e.key === "S"){ e.preventDefault(); splitAtPlayhead(); return; }
  if(e.key === "l" || e.key === "L"){ e.preventDefault(); toggleLyricsPanel(); return; }
  if(e.key === "Delete" || e.key === "Backspace"){ e.preventDefault(); deleteSelectedClip(); return; }
  if(e.key === "Home"){ e.preventDefault(); setPlayhead(0, true); return; }
  if(e.key === "ArrowLeft" || e.key === "ArrowRight"){
    const f = findClip(ED.selClip);
    if(f){
      e.preventDefault();
      const u = e.altKey ? 1 : (snapUnit() || 0.1);
      nudgeSelected(e.key === "ArrowLeft" ? -u : u);
    }
    return;
  }
  if(e.key === "Escape"){ ED.selClip = null; renderAll(); }
}

/* ---------- 初始化与打开 ---------- */
function bind(){
  ed$("#edPlay").addEventListener("click", () => { if(ED.playing) edPause(); else edPlay(); });
  ed$("#edStop").addEventListener("click", edStopAll);
  ed$("#edToStart").addEventListener("click", () => setPlayhead(0, true));
  ed$("#edLoop").addEventListener("change", e => { ED.loop = e.target.checked; edDraw(); });
  ed$("#edUndo").addEventListener("click", doUndo);
  ed$("#edRedo").addEventListener("click", doRedo);
  ed$("#edSplit").addEventListener("click", splitAtPlayhead);
  ed$("#edDup").addEventListener("click", duplicateSelectedClip);
  ed$("#edDel").addEventListener("click", deleteSelectedClip);
  ed$("#edSaveBtn").addEventListener("click", saveProject);
  ed$("#edExportOpen").addEventListener("click", openExport);
  ed$("#edZoomIn").addEventListener("click", () => applyZoom(1.25));
  ed$("#edZoomOut").addEventListener("click", () => applyZoom(0.8));
  ed$("#edSnap").addEventListener("change", e => {
    ED.snap = e.target.value;
    // 切到节拍吸附时同步一下 BPM 提示
    saveLocal(); edDraw();
  });
  ed$("#edBpm").addEventListener("change", e => {
    ED.proj.bpm = clamp(parseInt(e.target.value, 10) || 120, 30, 240);
    e.target.value = ED.proj.bpm;
    markDirty(); edDraw();
  });
  ed$("#edTitle").addEventListener("input", e => { ED.proj.title = e.target.value.slice(0, 60); markDirty(); });
  ed$("#edMasterVol").addEventListener("input", e => {
    ED.proj.master = clamp(parseInt(e.target.value, 10) / 100, 0, 1.5);
    ed$("#edMasterVal").textContent = fmtDb(ED.proj.master);
    if(masterGain && ac) masterGain.gain.setTargetAtTime(ED.proj.master, ac.currentTime, 0.015);
    markDirty();
  });

  // 轨道头
  ed$("#edHeads").addEventListener("click", onHeadsClick);
  ed$("#edHeads").addEventListener("input", onHeadsInput);
  ed$("#edHeads").addEventListener("pointerdown", e => {
    const head = e.target.closest(".ed-head");
    if(!head) return;
    // 仅点空白/滑条时选中轨道，避免输入框失焦
    if(e.target.tagName !== "INPUT"){ ED.selTrack = head.dataset.tid; }
  });
  // 片段属性条
  ed$("#edInspector").addEventListener("input", onInspectorInput);
  ed$("#edInspector").addEventListener("change", () => {
    const f = findClip(ED.selClip); if(f) updateInspectorValues(f);
  });

  // 时间线画布
  const cv = ed$("#edCanvas");
  cv.addEventListener("pointerdown", onCanvasPointerDown);
  cv.addEventListener("pointermove", onCanvasPointerMove);
  cv.addEventListener("pointerup", onCanvasPointerUp);
  cv.addEventListener("pointercancel", onCanvasPointerUp);
  // 标尺：点击定位，按住拖动连续移动播放头
  const rulerWrap = ed$("#edRulerWrap");
  rulerWrap.addEventListener("pointerdown", onRulerPointerDown);
  rulerWrap.addEventListener("pointermove", scrubMove);
  rulerWrap.addEventListener("pointerup", endScrub);
  rulerWrap.addEventListener("pointercancel", endScrub);
  // 滚动同步
  const wrap = ed$("#edCanvasWrap");
  wrap.addEventListener("scroll", () => {
    ed$("#edRulerWrap").scrollLeft = wrap.scrollLeft;
    ed$("#edHeadsWrap").scrollTop = wrap.scrollTop;
    ED.lastPlayX = -99;
    drawPlayLayer(true);
    drawRuler(ed$("#edCanvas").width / (window.devicePixelRatio || 1));
  });
  wrap.addEventListener("wheel", e => {
    if(e.ctrlKey){
      e.preventDefault();
      applyZoom(e.deltaY < 0 ? 1.12 : 1 / 1.12);
    }
  }, {passive: false});
  // 拖放
  wrap.addEventListener("dragover", onTimelineDragOver);
  wrap.addEventListener("dragleave", onTimelineDragLeave);
  wrap.addEventListener("drop", onTimelineDrop);

  // 歌词面板
  const lyToggle = ed$("#edLyToggle"), lyClose = ed$("#edLyClose"), lyBtn = ed$("#edLyBtn");
  if(lyToggle) lyToggle.addEventListener("click", () => setLyricsOpen(true, true));
  if(lyClose) lyClose.addEventListener("click", () => setLyricsOpen(false, true));
  if(lyBtn) lyBtn.addEventListener("click", toggleLyricsPanel);
  const lyBody = ed$("#edLyBody");
  if(lyBody) lyBody.addEventListener("click", onLyricsClick);

  // 素材库
  ed$("#edLibTabs").addEventListener("click", e => {
    const b = e.target.closest(".ed-side-tab");
    if(!b) return;
    ED.libTab = b.dataset.tab;
    ed$$("#edLibTabs .ed-side-tab").forEach(x => x.classList.toggle("active", x === b));
    renderLibList();
  });
  const libList = ed$("#edLibList");
  libList.addEventListener("click", onLibClick);
  libList.addEventListener("dragstart", onLibDragStart);
  libList.addEventListener("dragend", () => { ED.dragSid = null; ed$("#edCanvasWrap").classList.remove("dropping"); });
  const preview = ed$("#edPreviewAudio");
  preview.addEventListener("ended", () => { ED.previewSid = null; renderLibList(); });
  ed$("#edUploadBtn").addEventListener("click", () => ed$("#edUploadInput").click());
  ed$("#edUploadInput").addEventListener("change", e => {
    uploadFiles(e.target.files);
    e.target.value = "";
  });

  // 存储区
  ed$("#edStoreTabs").addEventListener("click", e => {
    const b = e.target.closest(".ed-side-tab");
    if(!b) return;
    ED.storeTab = b.dataset.tab;
    ed$$("#edStoreTabs .ed-side-tab").forEach(x => x.classList.toggle("active", x === b));
    if(ED.storeTab === "exports") loadExports(); else loadProjects();
  });
  ed$("#edStoreList").addEventListener("click", onStoreClick);

  // 导出弹窗
  ed$("#exportClose").addEventListener("click", closeExport);
  ed$("#exCancel").addEventListener("click", closeExport);
  ed$("#exportModal").addEventListener("click", e => { if(e.target.id === "exportModal") closeExport(); });
  ed$("#exGo").addEventListener("click", doExport);

  document.addEventListener("keydown", onKeyDown);
  window.addEventListener("resize", () => { if(ED.visible) edDraw(); });
  window.addEventListener("beforeunload", () => { if(ED.proj) saveLocal(); });
}

function initEditor(){
  ED.inited = true;
  bind();
}

function openEditor(){
  if(!ED.inited) initEditor();
  ED.visible = true;
  if(!ED.proj){
    const local = loadLocal();
    if(local){
      ED.proj = local.proj;
      ED.selTrack = ED.proj.tracks.length ? ED.proj.tracks[0].id : null;
      ED.selClip = null;
      // 后台预载素材
      ED.proj.tracks.forEach(t => t.clips.forEach(c => { if(!srcCache[c.sid]) loadSource(c.sid); }));
      markSaved("已恢复本地草稿");
    }else{
      ED.proj = freshProject();
      markSaved("新工程");
    }
  }
  const m = /^#editor(?:\/([A-Za-z0-9_\-]+))?$/.exec(location.hash || "");
  ed$("#edTitle").value = ED.proj.title;
  ed$("#edBpm").value = ED.proj.bpm;
  ed$("#edSnap").value = ED.snap;
  ed$("#edMasterVol").value = Math.round(ED.proj.master * 100);
  ed$("#edMasterVal").textContent = fmtDb(ED.proj.master);
  renderAll();
  refreshLibrary();
  loadProjects();
  loadExports();
  if(m && m[1]) loadProjectById(m[1]);
}

async function loadProjectById(pid){
  try{
    const r = await fetch(API + "/api/editor/project?id=" + encodeURIComponent(pid)).then(x => x.json());
    if(r.ok && r.project){
      applyProject(r.project.data, pid);
      ED.proj.title = r.project.name || ED.proj.title;
      ed$("#edTitle").value = ED.proj.title;
    }
  }catch(e){}
}

function closeEditor(){
  ED.visible = false;
  if(ED.playing) edPause();
  if(ED.previewSid){ try{ ed$("#edPreviewAudio").pause(); }catch(e){} }
  if(ED.proj) saveLocal();
}

window.MSEditor = { open: openEditor, close: closeEditor, state: ED };
})();
