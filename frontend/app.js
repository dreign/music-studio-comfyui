/* ============ 韵律工坊 · 前端逻辑 ============ */
const $ = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));
const API = "";

let state = {
  mode: "create",
  model: null,
  models: null,
  currentJob: null,
  pollTimer: null,
  analysis: null,
  currentOutputs: null,
  vocal: [],            // 人声选择：male / female，默认都不选
  reference: null,      // 当前选中的参考音频 {local, comfy_name, original, ...}
  refAnalysis: null,    // 当前参考音频的风格分析结果
  sfxModels: [],        // 配音模式可用模型
  sfxPicked: null,      // 配音模式已勾选的模型 key 列表
  sfxBatch: null,       // 当前展示的配音批次
  sfxPollTimer: null,   // 配音结果轮询
};

/* 段落标记配置（与后端歌词引擎保持一致） */
const SEGMENT_MAP = {
  "verse":"verse","v":"verse","主歌":"verse",
  "chorus":"chorus","hook":"chorus","c":"chorus","副歌":"chorus",
  "pre-chorus":"prechorus","prechorus":"prechorus","预副歌":"prechorus",
  "bridge":"bridge","桥段":"bridge",
  "intro":"intro","前奏":"intro",
  "outro":"outro","ending":"outro","尾声":"outro","尾奏":"outro",
  "rap":"rap","说唱":"rap","r":"rap",
  "inst":"inst","interlude":"inst","间奏":"inst",
};
const SEGMENT_LABEL = {
  verse:"主歌 Verse", chorus:"副歌 Chorus", prechorus:"预副歌", bridge:"桥段 Bridge",
  rap:"说唱 Rap", intro:"前奏", outro:"尾奏", inst:"间奏", other:"其他",
};
const SEGMENT_COLOR = {
  verse:"#0071d9", chorus:"#e8382c", prechorus:"#c77700", bridge:"#8e44d4",
  rap:"#1e9e4a", intro:"#7c7c82", outro:"#7c7c82", inst:"#7c7c82", other:"#007aff",
};

/* 判断一行是否为段落标记，返回归一化类型或 null
   支持带时间戳/备注的复合标记：[Intro｜0:00—0:16｜男声低念] / [Verse 1｜0:16]
   关键约束：标记内部必须以已知段落词开头，绝不把普通歌词行误判为标记 */
function classifyHead(head){
  let h = head.toLowerCase().trim();
  if(SEGMENT_MAP[h]) return SEGMENT_MAP[h];
  const h2 = h.replace(/^final\s+/,'');
  if(SEGMENT_MAP[h2]) return SEGMENT_MAP[h2];
  for(const alias in SEGMENT_MAP){ if(h.startsWith(alias)) return SEGMENT_MAP[alias]; }
  return null;
}
const WRAPPED_RE = /^\s*[\[\(【(〈]\s*(.*?)\s*[\]\)】)〉]\s*$/;
const HEAD_RE = /^(?:final\s+)?(verse|v|chorus|hook|c|pre-chorus|prechorus|bridge|break|drop|intro|outro|ending|rap|r|inst|interlude|主歌|副歌|桥段|前奏|尾奏|尾声|间奏|说唱|预副歌)(?=$|[-\s\d｜:：,，、])/i;
const COLON_RE = /^\s*(verse|v|chorus|hook|c|pre-chorus|prechorus|bridge|break|intro|outro|ending|rap|inst|interlude|主歌|副歌|桥段|前奏|尾奏|尾声|间奏|说唱|预副歌)\s*[:：]/i;
function detectMark(line){
  let m = line.match(WRAPPED_RE);
  if(m){
    const head = m[1].trim();
    const hm = head.match(HEAD_RE);
    return hm ? (classifyHead(hm[1])||null) : null;
  }
  m = line.match(COLON_RE);
  if(m) return classifyHead(m[1])||null;
  return null;
}

/* ===== 歌词编辑器：整行染色 ===== */
function renderLyrics(){
  const text = $("#lyricsInput").value;
  const host = $("#lyricsHighlight");
  const lines = text.split("\n");
  let html = "";
  for(const line of lines){
    const seg = detectMark(line);
    if(seg){
      html += `<span class="seg seg-${seg}">${escapeHtml(line) || "&nbsp;"}</span>`;
    }else if(line.trim()===""){
      html += `<span class="seg-empty">&nbsp;</span>`;
    }else{
      html += escapeHtml(line);
    }
    html += "\n";
  }
  host.innerHTML = html + " ";
  updateLyricsStats(text, lines);
}
function escapeHtml(s){
  return s.replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
}
function updateLyricsStats(text, lines){
  const nonEmpty = lines.filter(l=>l.trim());
  const chars = text.replace(/\s/g,"").length;
  const marks = lines.filter(l=>detectMark(l)).length;
  $("#lyricsStats").textContent = `${nonEmpty.length} 行 · ${chars} 字 · ${marks} 段落标记`;
}

/* 在光标处插入段落标记 */
function insertMark(mark){
  const ta = $("#lyricsInput");
  const start = ta.selectionStart, end = ta.selectionEnd;
  const before = ta.value.slice(0,start);
  const after = ta.value.slice(end);
  const needLead = before && !before.endsWith("\n");
  const insert = (needLead?"\n":"") + `[${mark}]\n`;
  ta.value = before + insert + after;
  const pos = before.length + insert.length;
  ta.focus(); ta.setSelectionRange(pos,pos);
  renderLyrics();
}

function buildLegend(){
  $("#legend").innerHTML = Object.keys(SEGMENT_LABEL).map(k=>
    `<span class="legend-item"><span class="legend-dot" style="background:${SEGMENT_COLOR[k]}"></span>${SEGMENT_LABEL[k]}</span>`
  ).join("");
}

/* ===== 模型列表 ===== */
async function loadModels(){
  const box = $("#modelList");
  box.innerHTML = `<div class="model-card loading">正在读取本机模型…</div>`;
  try{
    const r = await fetch(API+"/api/models").then(x=>x.json());
    if(!r.ok){ box.innerHTML = `<div class="model-card loading" style="color:var(--red)">${r.error||"读取失败"}</div>`; return; }
    state.models = r.models;
    const order = ["yue2","ace_step15","minimax_music3","ace_music_flash"];
    box.innerHTML = order.map((key,i)=>{
      const m = r.models[key];
      const available = (m.ckpts||m.unets||[]).length>0;
      return `<div class="model-card ${available?"":"disabled"} ${i===0&&available?"active":""}" data-model="${key}" style="${available?"":"opacity:.45;cursor:not-allowed"}">
        <span class="mc-tag">${available?"可用":"未就绪"}</span>
        <div class="mc-head"><span class="mc-radio"></span><span class="mc-name">${m.name}</span></div>
        <div class="mc-desc">${m.desc}</div>
      </div>`;
    }).join("");
    $("#modelCount").textContent = `本机识别 ${order.filter(k=>(r.models[k].ckpts||r.models[k].unets||[]).length>0).length} 套`;
    $$(".model-card[data-model]").forEach(card=>{
      if(card.classList.contains("disabled")) return;
      card.addEventListener("click",()=>selectModel(card.dataset.model));
    });
    const first = order.find(k=>(r.models[k].ckpts||r.models[k].unets||[]).length>0);
    if(first) selectModel(first);
  }catch(e){
    box.innerHTML = `<div class="model-card loading" style="color:var(--red)">无法连接后端服务</div>`;
  }
}
function selectModel(key){
  state.model = key;
  $$(".model-card").forEach(c=>c.classList.toggle("active",c.dataset.model===key));
  $("#aceParams").style.display = key==="ace_step15" ? "grid" : "none";
}

/* ===== 风格预设 ===== */
const PRESETS = ["中文古风 · 古琴竹笛","温柔流行抒情","国风戏腔","轻快电子流行","伤感民谣","史诗燃向","R&B 慵懒","校园清新"];
function buildPresets(){
  $("#stylePresets").innerHTML = PRESETS.map(p=>`<span class="preset-chip">${p}</span>`).join("");
  $$(".preset-chip").forEach(c=>c.addEventListener("click",()=>{
    const map = {
      "中文古风 · 古琴竹笛":"Chinese ancient style, guqin, bamboo flute, poetic, elegant, gentle female vocal, traditional Chinese melody",
      "温柔流行抒情":"warm pop ballad, gentle piano, emotional female vocal, melodic, soft",
      "国风戏腔":"Chinese opera style, traditional Chinese instruments, dramatic vocal, ancient melody, elegant",
      "轻快电子流行":"upbeat electro pop, bright synths, energetic, catchy, youthful",
      "伤感民谣":"melancholic folk, acoustic guitar, sad emotional vocal, slow, intimate",
      "史诗燃向":"epic cinematic, powerful drums, orchestral, anthemic, heroic, energetic",
      "R&B 慵懒":"smooth R&B, chill groove, sensual vocal, mellow, late night",
      "校园清新":"fresh campus pop, light acoustic guitar, youthful, clear female vocal, bright",
    };
    $("#styleInput").value = map[c.textContent] || c.textContent;
  }));
}

/* ===== 模型模板库：按模型提供风格提示词 + 歌词模板 ===== */
const TPL_MODELS = [["yue2","YuE2"],["ace_step15","ACE-Step 1.5"],["minimax_music3","MiniMax Music 3"],["ace_music_flash","ACE Music Flash"]];
let tplState = { data:null, model:null, selectedId:null };

async function openTemplates(){
  $("#templateModal").style.display = "grid";
  if(!tplState.model) tplState.model = state.model || "yue2";
  if(!tplState.data){
    $("#tplTip").style.display = "none";
    $("#tplList").innerHTML = `<div class="tpl-loading">正在读取模板库…</div>`;
    $("#tplDetail").innerHTML = "";
  }
  try{
    if(!tplState.data){
      const r = await fetch(API+"/api/templates").then(x=>x.json());
      if(!r.ok) throw new Error(r.error||"读取失败");
      tplState.data = r;
    }
    renderTplModal();
  }catch(e){
    $("#tplList").innerHTML = `<div class="tpl-error">读取模板失败：${escapeHtml(e.message)}</div>`;
    $("#tplDetail").innerHTML = "";
  }
}
function closeTemplates(){ $("#templateModal").style.display = "none"; }

function renderTplModal(){
  const data = tplState.data;
  if(!data) return;
  if(!TPL_MODELS.some(([k])=>k===tplState.model)) tplState.model = "yue2";
  $("#tplTabs").innerHTML = TPL_MODELS.map(([key,label])=>{
    const count = (data.templates||[]).filter(t=>t.model===key).length;
    return `<button class="tpl-tab ${tplState.model===key?"active":""}" data-model="${key}">${label}<i>${count}</i></button>`;
  }).join("");
  $$(".tpl-tab").forEach(b=>b.addEventListener("click",()=>{
    tplState.model = b.dataset.model;
    const first = (data.templates||[]).find(t=>t.model===tplState.model);
    tplState.selectedId = first ? first.id : null;
    renderTplModal();
  }));

  const tip = data.tips && data.tips[tplState.model];
  const tipBox = $("#tplTip");
  if(tip){
    tipBox.style.display = "block";
    tipBox.innerHTML = `<div class="tpl-tip-head"><b>${escapeHtml(tip.name)}</b><span>${escapeHtml(tip.format)}</span></div><p>${escapeHtml(tip.tip)}</p>`;
  }else{
    tipBox.style.display = "none";
  }

  const items = (data.templates||[]).filter(t=>t.model===tplState.model);
  if(!items.some(t=>t.id===tplState.selectedId)) tplState.selectedId = items[0] ? items[0].id : null;
  $("#tplList").innerHTML = items.length ? items.map(t=>`
    <button class="tpl-card ${t.id===tplState.selectedId?"active":""}" data-id="${escapeHtml(t.id)}">
      <div class="tpl-card-top"><span class="tpl-name">${escapeHtml(t.name)}</span><span class="tpl-go">›</span></div>
      <div class="tpl-desc">${escapeHtml(t.desc)}</div>
      <div class="tpl-tags">${(t.tags||[]).slice(0,4).map(x=>`<span class="tpl-tag">${escapeHtml(x)}</span>`).join("")}</div>
    </button>`).join("") : `<div class="tpl-empty">该模型暂无模板</div>`;
  $$(".tpl-card").forEach(c=>c.addEventListener("click",()=>{
    tplState.selectedId = c.dataset.id;
    renderTplModal();
  }));
  renderTplDetail();
}

function renderTplDetail(){
  const data = tplState.data;
  if(!data) return;
  const t = (data.templates||[]).find(x=>x.id===tplState.selectedId);
  const box = $("#tplDetail");
  if(!t){ box.innerHTML = `<div class="tpl-empty">请选择左侧模板</div>`; return; }
  const p = t.params || {};
  const vocalTxt = (p.vocal||[]).length ? p.vocal.map(v=>v==="male"?"男声":"女声").join(" + ") : "不限定";
  const params = [
    ["时长", p.duration ? p.duration + "s" : ""],
    ["BPM", p.bpm || ""],
    ["调性", p.keyscale || ""],
    ["拍号", p.timesignature ? p.timesignature + "/4" : ""],
    ["人声", vocalTxt],
  ].filter(([,v])=>v);
  box.innerHTML = `
    <div class="tpl-detail-head">
      <div class="tpl-detail-title">${escapeHtml(t.name)}</div>
      <div class="tpl-detail-desc">${escapeHtml(t.desc)}</div>
      <div class="tpl-params">${params.map(([k,v])=>`<span><i>${k}</i><b>${escapeHtml(String(v))}</b></span>`).join("")}</div>
    </div>
    <div class="tpl-block">
      <div class="tpl-block-head"><span>风格提示词</span><button class="ra-mini" id="tplCopyStyle">复制</button></div>
      <div class="tpl-text">${escapeHtml(t.style)}</div>
    </div>
    <div class="tpl-block">
      <div class="tpl-block-head"><span>歌词模板</span><button class="ra-mini" id="tplCopyLyrics">复制</button></div>
      <pre class="tpl-lyrics">${escapeHtml(t.lyrics)}</pre>
    </div>
    <div class="tpl-actions">
      <button class="tpl-apply" id="tplApplyAll">套用整套模板</button>
      <button class="btn-outline" id="tplApplyStyle">仅套用风格</button>
      <button class="btn-outline" id="tplApplyLyrics">仅套用歌词</button>
    </div>`;
  $("#tplCopyStyle").addEventListener("click",()=>copyText(t.style,"风格提示词已复制"));
  $("#tplCopyLyrics").addEventListener("click",()=>copyText(t.lyrics,"歌词模板已复制"));
  $("#tplApplyAll").addEventListener("click",()=>applyTemplate(t,"all"));
  $("#tplApplyStyle").addEventListener("click",()=>applyTemplate(t,"style"));
  $("#tplApplyLyrics").addEventListener("click",()=>applyTemplate(t,"lyrics"));
}

async function copyText(text, okMsg){
  try{
    await navigator.clipboard.writeText(text||"");
    toast(okMsg||"已复制","success");
  }catch(e){ toast("复制失败，请手动选择文本","error"); }
}
function applyVocal(vocal){
  state.vocal = Array.isArray(vocal) ? vocal.slice() : [];
  $$(".vocal-btn").forEach(b=>b.classList.toggle("active", state.vocal.includes(b.dataset.vocal)));
}
function setSelectIfExists(sel, val){
  if(val===undefined || val===null || val==="") return;
  const el = $(sel);
  if(!el) return;
  if(Array.from(el.options).some(o=>o.value===String(val))) el.value = String(val);
}
function applyTemplate(t, what){
  const p = t.params || {};
  if(what==="all" || what==="style") $("#styleInput").value = t.style || "";
  if(what==="all" || what==="lyrics"){
    $("#lyricsInput").value = t.lyrics || "";
    renderLyrics();
  }
  if(what==="all"){
    if(!$("#titleInput").value.trim() && t.title) $("#titleInput").value = t.title;
    if(p.duration) $("#duration").value = p.duration;
    if(p.bpm) $("#bpm").value = p.bpm;
    setSelectIfExists("#keyscale", p.keyscale);
    setSelectIfExists("#timesignature", p.timesignature);
    setSelectIfExists("#language", p.language);
    applyVocal(p.vocal);
    // 模板与模型格式绑定：对应模型本机就绪时自动切换
    const card = t.model ? $(`.model-card[data-model="${t.model}"]`) : null;
    if(card && !card.classList.contains("disabled")){
      selectModel(t.model);
    }else if(t.model && state.model && t.model!==state.model){
      toast("该模板对应模型本机未就绪，已套用风格与歌词");
    }
  }
  closeTemplates();
  const labels = {all:"已套用整套模板", style:"已套用风格提示词", lyrics:"已套用歌词模板"};
  toast(`${labels[what]}：${t.name}`,"success");
  window.scrollTo({top:0,behavior:"smooth"});
}

/* ===== 生成 ===== */
function collectConfig(){
  return {
    style: $("#styleInput").value.trim(),
    lyrics: $("#lyricsInput").value,
    title: $("#titleInput").value.trim(),
    model: state.model,
    mode: state.mode,
    duration: parseFloat($("#duration").value)||90,
    seed: parseInt($("#seed").value)||0,
    bpm: parseInt($("#bpm").value)||120,
    keyscale: $("#keyscale").value,
    timesignature: $("#timesignature").value,
    language: $("#language").value,
    vocal: state.vocal.slice(),
    reference_audio: state.reference ? state.reference.comfy_name : "",
    reference_name: state.reference ? (state.reference.original||state.reference.local) : "",
    analysis: state.analysis,
    client_id: "ms_web_" + Math.random().toString(36).slice(2,9),
  };
}
async function generate(){
  const cfg = collectConfig();
  if(!cfg.style){ toast("请先填写风格/提示词","error"); $("#styleInput").focus(); return; }
  if(!cfg.lyrics.trim()){ toast("请先填写歌词","error"); $("#lyricsInput").focus(); return; }
  if(!cfg.model){ toast("请先选择一个模型","error"); return; }
  if(cfg.mode==="imitate" && !cfg.reference_audio){
    toast("仿写模式需先上传 mp3 / m4a 参考音频","error"); return;
  }
  const btn = $("#generateBtn");
  btn.disabled = true; btn.innerHTML = "<span>◌</span> 生成中…";
  $("#outputIdle").style.display="none";
  $("#player").style.display="none";
  $("#jobStatus").style.display="block";
  setProgressText("正在提交任务到 ComfyUI…");
  try{
    const r = await fetch(API+"/api/generate",{
      method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(cfg)
    }).then(x=>x.json());
    if(!r.ok){ throw new Error(r.error||"提交失败"); }
    state.currentJob = {prompt_id:r.prompt_id, id:r.id, model:cfg.model, title:cfg.title||cfg.style.slice(0,20)};
    setProgressText("任务已提交，模型正在生成（通常需要几分钟）…");
    startPolling();
    toast("任务已提交，正在生成","success");
    loadHistory();
  }catch(e){
    $("#jobStatus").style.display="none";
    $("#outputIdle").style.display="flex";
    toast("提交失败："+e.message,"error");
  }finally{
    btn.disabled=false; btn.innerHTML="<span>♪</span> 开始生成音乐";
  }
}
function startPolling(){
  clearInterval(state.pollTimer);
  let ticks=0;
  state.pollTimer = setInterval(async ()=>{
    if(!state.currentJob) return clearInterval(state.pollTimer);
    ticks++;
    try{
      const r = await fetch(API+`/api/job?id=${state.currentJob.prompt_id}`).then(x=>x.json());
      const job = r.job||{};
      if(job.status==="completed"){
        clearInterval(state.pollTimer);
        setProgressText("生成完成！");
        state.currentOutputs = job.outputs||[];
        showPlayer(job.outputs||[], state.currentJob);
        loadHistory();
        toast("音乐已生成","success");
      }else if(job.status==="running"||job.status==="unknown"){
        const el = job.elapsed||ticks*3;
        setProgressText(`模型正在生成… 已用时 ${Math.floor(el/60)}分${el%60}秒`);
      }
    }catch(e){}
  },3000);
}
function setProgressText(t){ $("#jobStatusText").textContent=t; }
function showPlayer(outputs, job){
  $("#jobStatus").style.display="none";
  if(!outputs.length){ toast("已完成但未找到音频文件","error"); return; }
  const f = outputs[0];
  const url = `/api/audio?filename=${encodeURIComponent(f.filename)}&subfolder=${encodeURIComponent(f.subfolder||"")}&type=${encodeURIComponent(f.type||"output")}`;
  $("#audioEl").src = url;
  $("#playerTitle").textContent = job.title||"生成的作品";
  $("#playerMeta").textContent = `${modelName(job.model)} · ${new Date().toLocaleString("zh-CN")}`;
  $("#downloadBtn").href = url;
  $("#downloadBtn").setAttribute("download", f.filename);
  $("#player").style.display="flex";
}
function modelName(k){ return ({yue2:"YuE2 中文歌曲",minimax_music3:"MiniMax Music 3",ace_step15:"ACE-Step 1.5",ace_music_flash:"ACE Music v1 Flash"})[k]||k; }

/* ===== 人声选择 ===== */
function toggleVocal(v){
  const i = state.vocal.indexOf(v);
  if(i>=0) state.vocal.splice(i,1); else state.vocal.push(v);
  $$(".vocal-btn").forEach(b=>b.classList.toggle("active", state.vocal.includes(b.dataset.vocal)));
}

/* ===== 参考音频 ===== */
function setReference(ref){
  state.reference = ref;
  const box = $("#refCurrent");
  const btn = $("#refAnalyzeBtn");
  if(ref){
    box.style.display = "flex";
    btn.style.display = "inline-block";
    $("#refCurrentName").textContent = ref.original || ref.comfy_name;
    $("#refPreview").src = API + "/api/reference/audio?name=" + encodeURIComponent(ref.local);
    $$(".ref-chip").forEach(c=>c.classList.toggle("active", c.dataset.local===ref.local));
    if(state.refAnalysis && state.refAnalysis.local===ref.local){
      renderRefAnalysis(state.refAnalysis);
    }else{
      state.refAnalysis = null;
      $("#refAnalysis").style.display = "none";
    }
  }else{
    box.style.display = "none";
    btn.style.display = "none";
    $("#refPreview").src = "";
    $("#refAnalysis").style.display = "none";
    state.refAnalysis = null;
    $$(".ref-chip").forEach(c=>c.classList.remove("active"));
  }
}

/* ===== 参考音频风格分析 ===== */
async function analyzeReference(force=false, silent=false){
  if(!state.reference){ if(!silent) toast("请先选择参考音频","error"); return; }
  const box = $("#refAnalysis");
  const btn = $("#refAnalyzeBtn");
  box.style.display = "block";
  if(!silent) box.innerHTML = `<div class="ra-loading">正在分轨分析人声/鼓组/贝斯，并测量节奏型、调性与声场（首次约 30–60 秒，之后读缓存）…</div>`;
  btn.disabled = true;
  try{
    const r = await fetch(API+"/api/reference/analyze",{
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({local: state.reference.local, force})
    }).then(x=>x.json());
    if(!r.ok) throw new Error(r.error || "分析失败");
    state.refAnalysis = r;
    renderRefAnalysis(r);
    if(!silent) toast("风格分析完成","success");
  }catch(e){
    if(silent){
      // 静默还原缓存失败时不要挡住编辑区，收起分析卡片即可
      box.style.display = "none"; box.innerHTML = ""; state.refAnalysis = null;
    }else{
      box.innerHTML = `<div class="ra-error">分析失败：${escapeHtml(e.message)}</div>`;
      toast("分析失败："+e.message,"error");
    }
  }finally{
    btn.disabled = false;
  }
}

function renderRefAnalysis(a){
  const f = a.features || {};
  const s = a.style || {};
  const sh = a.sheet || null;
  const box = $("#refAnalysis");
  box.style.display = "block";
  const metrics = [
    ["BPM", Math.round(f.bpm||0)],
    ["调性", f.key || "-"],
    ["能量", f.energy ?? "-"],
    ["律动", f.danceability ?? "-"],
    ["明亮度", (f.spectral_centroid_hz||0) + "Hz"],
    ["节奏规律", Math.round((f.rhythm_regularity||0)*100) + "%"],
  ];
  const tags = (s.tags||[]).map(t=>`<span class="tag">${escapeHtml(t)}</span>`).join("")
    + (s.feature_tags||[]).map(t=>`<span class="tag green">${escapeHtml(t)}</span>`).join("");
  const curve = (f.energy_curve||[]).map((v,i)=>
    `<div class="ra-bar" style="height:${Math.max(6, Math.round(v*44))}px" title="第${i+1}段 ${Math.round(v*100)}%"></div>`
  ).join("");
  const top = (s.candidates && s.candidates[0]) ? s.candidates[0].score : 0;
  const sheetHtml = sh ? `
    <div class="ra-sheet">
      <div class="ra-sheet-head">
        <span class="ra-sheet-title">风格描述</span>
        <span class="ra-sheet-song">《${escapeHtml(sh.title||"")}》</span>
        <button class="ra-mini" id="raCopySheet">复制描述</button>
      </div>
      <div class="ra-sheet-meta">
        <span><i>时长</i><b>${escapeHtml(sh.duration||"-")}</b></span>
        <span><i>BPM</i><b>${escapeHtml(String(sh.bpm||"-"))}</b></span>
        <span><i>拍号</i><b>${escapeHtml(sh.meter||"-")}</b></span>
        <span><i>调性</i><b>${escapeHtml(sh.key||"-")}</b></span>
      </div>
      <div class="ra-sheet-rows">
        <div class="ra-sheet-row"><b>人声</b><p>${escapeHtml(sh.vocal||"")}</p></div>
        <div class="ra-sheet-row"><b>编曲风格</b><p>${escapeHtml(sh.arrangement||"")}</p></div>
        <div class="ra-sheet-row"><b>核心采样 · 节奏 Loop</b><p>${escapeHtml(sh.core_loop||"")}</p></div>
        <div class="ra-sheet-row"><b>混音要求</b><p>${escapeHtml(sh.mixing||"")}</p></div>
      </div>
      <ul class="ra-sheet-points">
        ${(sh.points||[]).map(p=>`<li><b>${escapeHtml(p.label)}</b><span>${escapeHtml(p.text)}</span></li>`).join("")}
      </ul>
      <div class="ra-sheet-note">${escapeHtml(sh.notes||"")}</div>
    </div>` : `<div class="ra-desc">${escapeHtml(s.description||"")}</div>`;
  box.innerHTML = `
    <div class="ra-head">
      <div class="ra-title"><span class="ra-spark">✦</span> 风格分析
        <span class="ra-file">${escapeHtml(a.file||"")}</span></div>
      <button class="ra-mini" id="raReanalyze">重新分析</button>
    </div>
    <div class="ra-main">
      <span class="ra-badge">${escapeHtml(s.primary||"未知风格")}</span>
      <span class="ra-conf">匹配度 ${top}% · ${escapeHtml((f.bpm||0).toFixed(0))} BPM · ${escapeHtml(f.key||"")}</span>
    </div>
    <div class="ra-tags">${tags}</div>
    <div class="ra-metrics">
      ${metrics.map(([k,v])=>`<div class="ra-metric"><span>${k}</span><b>${escapeHtml(String(v))}</b></div>`).join("")}
    </div>
    ${sheetHtml}
    <div class="ra-curve-wrap">
      <span class="ra-curve-label">能量曲线</span>
      <div class="ra-curve">${curve}</div>
      <span class="ra-curve-note">${escapeHtml(f.curve_summary||"")}</span>
    </div>
    <div class="ra-style">
      <div class="ra-style-label">匹配的风格提示词（可直接用于生成）</div>
      <div class="style-output" id="raStylePrompt">${escapeHtml(s.generated_style||"")}</div>
      <div class="ra-actions">
        <button class="btn-outline accent" id="raApplyStyle">套用到风格输入框</button>
        <button class="btn-outline" id="raCopyStyle">复制提示词</button>
      </div>
    </div>`;
  const applyStylePrompt = () => {
    $("#styleInput").value = s.generated_style || "";
    toast("已套用风格提示词","success");
  };
  $("#raApplyStyle").addEventListener("click", ()=>{ applyStylePrompt(); $("#styleInput").focus(); });
  $("#raCopyStyle").addEventListener("click", async ()=>{
    try{
      await navigator.clipboard.writeText(s.generated_style||"");
      toast("提示词已复制","success");
    }catch(e){ toast("复制失败，请手动选择文本","error"); }
  });
  if(sh && $("#raCopySheet")){
    $("#raCopySheet").addEventListener("click", async ()=>{
      try{
        await navigator.clipboard.writeText(sh.markdown||"");
        toast("风格描述已复制","success");
      }catch(e){ toast("复制失败，请手动选择文本","error"); }
    });
  }
  $("#raReanalyze").addEventListener("click", ()=>analyzeReference(true));
}
async function loadReferences(){
  try{
    const r = await fetch(API+"/api/reference").then(x=>x.json());
    const items = r.items||[];
    const box = $("#refList");
    if(!items.length){ box.innerHTML = '<span class="ref-hint">暂无已上传的参考音频</span>'; return; }
    box.innerHTML = items.map(it=>{
      const name = it.original||it.local;
      const size = (it.size/1024/1024).toFixed(1)+"MB";
      return `<span class="ref-chip ${state.reference&&state.reference.local===it.local?"active":""}" data-local="${escapeHtml(it.local)}" title="点击选用">♪ ${escapeHtml(name)} · ${size}</span>`;
    }).join("");
    $$(".ref-chip").forEach(c=>c.addEventListener("click",()=>{
      const it = items.find(x=>x.local===c.dataset.local);
      if(it) setReference(it);
    }));
  }catch(e){ /* 忽略列表加载失败 */ }
}
async function uploadReference(file){
  if(!file) return;
  const ext = ("."+(file.name.split(".").pop()||"")).toLowerCase();
  if(ext!==".mp3" && ext!==".m4a"){ toast("仅支持 mp3 / m4a 格式","error"); return; }
  toast("正在上传参考音频…");
  const fd = new FormData();
  fd.append("image", file, file.name);
  try{
    const r = await fetch(API+"/api/reference/upload",{method:"POST",body:fd}).then(x=>x.json());
    if(!r.ok) throw new Error(r.error||"上传失败");
    toast("参考音频已上传","success");
    await loadReferences();
    // 载入后自动选中刚上传的
    const items = (await fetch(API+"/api/reference").then(x=>x.json())).items||[];
    const fresh = items.find(x=>x.local===r.local);
    if(fresh){
      setReference(fresh);
      analyzeReference(false);   // 上传后自动分析风格
    }
  }catch(e){ toast("上传失败："+e.message,"error"); }
}

/* ===== 仿写解读 ===== */
function switchMode(mode){
  state.mode = mode;
  const isSfx = mode==="sfx";
  const isEditor = mode==="editor";
  const isTools = mode==="tools";
  document.body.classList.toggle("sfx-mode", isSfx);
  document.body.classList.toggle("editor-mode", isEditor);
  document.body.classList.toggle("tools-mode", isTools);
  if(isEditor && window.MSEditor) window.MSEditor.open();
  if(!isEditor && window.MSEditor && window.MSEditor.state && window.MSEditor.state.visible) window.MSEditor.close();
  if(isTools && window.MSTools) window.MSTools.open();
  if(!isTools && window.MSTools) window.MSTools.close();
  $$(".mode-btn").forEach(b=>b.classList.toggle("active",b.dataset.mode===mode));
  $("#imitatePanel").style.display = mode==="imitate"?"block":"none";
  $("#applyAnalyzedStyle").style.display = mode==="imitate"?"inline":"none";
  if(mode==="imitate" && !state.analysis) $("#analysisEmpty").style.display="flex";
  $("#panelTitle").textContent = isSfx ? "配音设置" : "创作设置";
  if(isSfx){
    loadSfxModels();
    loadSfxBatches();
    if(state.sfxBatch){
      $("#sfxEmpty").style.display = "none";
      if($("#sfxBatchArea").dataset.batchId === state.sfxBatch.id){
        syncSfxBatch(state.sfxBatch);
      }else{
        renderSfxBatch(state.sfxBatch, true);
      }
    }
  }else if(state.models){
    const order = ["yue2","ace_step15","minimax_music3","ace_music_flash"];
    const n = order.filter(k=>(state.models[k].ckpts||state.models[k].unets||[]).length>0).length;
    $("#modelCount").textContent = `本机识别 ${n} 套`;
  }
}
async function analyze(){
  const lyrics = $("#lyricsInput").value;
  if(!lyrics.trim()){ toast("请先粘贴要解读的歌词","error"); return; }
  try{
    const r = await fetch(API+"/api/analyze",{
      method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({lyrics, style:$("#styleInput").value})
    }).then(x=>x.json());
    if(!r.ok) throw new Error(r.error||"分析失败");
    state.analysis = r.report;
    renderAnalysis(r.report);
    $("#rewriteBtn").style.display="inline-block";
    toast("解读完成","success");
  }catch(e){ toast("解读失败："+e.message,"error"); }
}
function renderAnalysis(rep){
  $("#analysisEmpty").style.display="none";
  $("#analysisReport").style.display="grid";
  const s = rep.summary;
  const sugg = rep.suggestions.map(t=>`<li>${escapeHtml(t)}</li>`).join("");
  $("#analysisReport").innerHTML = `
    <div class="report-card">
      <div class="rc-title">结构与规模</div>
      <div class="rc-row"><span>段落数</span><b>${s.total_sections}</b></div>
      <div class="rc-row"><span>总句数</span><b>${s.total_lines}</b></div>
      <div class="rc-row"><span>总字数</span><b>${s.total_chars}</b></div>
      <div class="rc-row"><span>主导情绪</span><b>${s.dominant_emotion}</b></div>
      <div class="rc-row"><span>段落构成</span><b>${escapeHtml(s.section_composition.join(" → "))}</b></div>
    </div>
    <div class="report-card">
      <div class="rc-title">情绪关键词</div>
      <div class="tag-list">${rep.emotions.length?rep.emotions.slice(0,5).map(e=>`<span class="tag warm">${e.name} ×${e.score}</span>`).join(""):'<span class="tag">未检出明显情绪词</span>'}</div>
      <div class="rc-title" style="margin-top:14px">核心意象</div>
      <div class="tag-list">${rep.images.length?rep.images.map(i=>`<span class="tag green">${i.word} ×${i.count}</span>`).join(""):'<span style="font-size:11px;color:var(--txt3)">无明显意象词</span>'}</div>
      <div class="rc-title" style="margin-top:14px">韵脚 / 句尾</div>
      <div class="tag-list">${rep.rhymes.length?rep.rhymes.map(r=>`<span class="tag">${r.char} ×${r.count}</span>`).join(""):'<span style="font-size:11px;color:var(--txt3)">未发现明显押韵</span>'}</div>
    </div>
    <div class="report-card">
      <div class="rc-title">段落情绪曲线</div>
      <div class="curve">${rep.emotion_curve.map(c=>{
        const h = Math.min(100, Math.abs(c.score)*12+8);
        const neg = c.score<0;
        return `<div><div class="curve-bar" style="height:${h}px;${neg?"background:linear-gradient(180deg,var(--led-red),rgba(255,59,48,.25))":""}"></div></div>`;
      }).join("")}</div>
      <div style="display:flex;gap:4px;overflow:auto">${rep.emotion_curve.map(c=>`<div class="curve-label" style="flex:1;min-width:36px">${escapeHtml(c.type||c.section||"")}</div>`).join("")}</div>
      <div style="font-size:11px;color:var(--txt3);margin-top:8px">副歌重复 ${rep.chorus_repeat} 次</div>
    </div>
    <div class="report-card full">
      <div class="rc-title">结构诊断</div>
      <ul class="suggest-list">${notesHtml(s.structure_notes)}</ul>
    </div>
    <div class="report-card full">
      <div class="rc-title">仿写建议</div>
      <ul class="suggest-list">${sugg}</ul>
    </div>
    <div class="report-card full">
      <div class="rc-title">解读生成的风格提示词（可套用）</div>
      <div class="style-output" id="generatedStyle">${escapeHtml(rep.generated_style)}</div>
      <button class="btn-outline accent" style="margin-top:10px" onclick="applyStyle()">套用到风格输入框</button>
    </div>`;
}
function notesHtml(notes){ return notes.map(n=>`<li>${escapeHtml(n)}</li>`).join(""); }
function applyStyle(){
  const el = $("#generatedStyle");
  if(el){ $("#styleInput").value = el.textContent; toast("已套用解读风格","success"); }
}
async function rewriteFramework(){
  const lyrics = $("#lyricsInput").value;
  if(!lyrics.trim()){ toast("请先填写原歌词","error"); return; }
  try{
    const r = await fetch(API+"/api/rewrite_hints",{
      method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({lyrics, target_style:$("#styleInput").value})
    }).then(x=>x.json());
    if(!r.ok) throw new Error(r.error||"生成失败");
    const fw = r.hints.structure_framework;
    const template = `\n\n${fw}\n（按上方段落结构仿写，保持 [标记]，副歌提炼核心 hook。）\n`;
    $("#lyricsInput").value = lyrics.trimEnd() + template;
    renderLyrics();
    $("#lyricsInput").focus();
    toast("已追加仿写框架","success");
  }catch(e){ toast("生成框架失败："+e.message,"error"); }
}

/* ===== 配音模式（音效 / 拟音，多模型对比） ===== */
const SFX_FALLBACK_NAME = {stable_audio:"Stable Audio", ace_step15:"ACE-Step", minimax_music3:"MiniMax"};
const SFX_ACTIVE = ["submitting","queued","running"];
function sfxModelName(key){
  const m = (state.sfxModels||[]).find(x=>x.key===key);
  return m ? m.short : (SFX_FALLBACK_NAME[key]||key);
}
function sfxSplitPrompts(text){
  return (text||"").split(/[\r\n;；]+/).map(s=>s.trim()).filter(Boolean);
}
function sfxIsActive(batch){
  return !!batch && (batch.tasks||[]).some(t=>SFX_ACTIVE.includes(t.status));
}

async function loadSfxModels(){
  const box = $("#sfxModelList");
  if(!state.sfxModels.length) box.innerHTML = `<div class="model-card loading">正在读取可用配音模型…</div>`;
  try{
    const r = await fetch(API+"/api/sfx/models").then(x=>x.json());
    if(!r.ok){ box.innerHTML = `<div class="model-card loading" style="color:var(--red)">${escapeHtml(r.error||"读取失败")}</div>`; return; }
    state.sfxModels = r.models||[];
    const available = state.sfxModels.filter(m=>m.available).map(m=>m.key);
    if(Array.isArray(state.sfxPicked)){
      state.sfxPicked = state.sfxPicked.filter(k=>available.includes(k));
    }
    if(!Array.isArray(state.sfxPicked) || !state.sfxPicked.length){
      state.sfxPicked = available.slice();
    }
    renderSfxModels();
  }catch(e){
    box.innerHTML = `<div class="model-card loading" style="color:var(--red)">无法连接后端服务</div>`;
  }
}
function renderSfxModels(){
  const box = $("#sfxModelList");
  if(!state.sfxModels.length){ box.innerHTML = `<div class="model-card loading">暂无配音模型信息</div>`; return; }
  box.innerHTML = state.sfxModels.map(m=>{
    const on = (state.sfxPicked||[]).includes(m.key);
    const dis = !m.available;
    return `<div class="model-card sfx-model-card ${on?"active":""} ${dis?"disabled":""}" data-key="${m.key}" title="${escapeHtml(dis?(m.reason||"未就绪"):m.desc+"（"+m.fit+"）")}">
      <span class="mc-tag ${m.recommend&&!dis?"rec":""}">${escapeHtml(dis?"未就绪":(m.recommend?"推荐":(m.fit||"可用")))}</span>
      <div class="mc-head"><span class="mc-radio"></span><span class="mc-name">${escapeHtml(m.name)}</span></div>
      <div class="mc-desc">${escapeHtml(dis?(m.reason||"本机缺少模型文件"):m.desc)}</div>
    </div>`;
  }).join("");
  $$("#sfxModelList .sfx-model-card").forEach(c=>{
    if(c.classList.contains("disabled")) return;
    c.addEventListener("click",()=>{
      const k = c.dataset.key;
      state.sfxPicked = state.sfxPicked || [];
      const i = state.sfxPicked.indexOf(k);
      if(i>=0) state.sfxPicked.splice(i,1); else state.sfxPicked.push(k);
      renderSfxModels();
    });
  });
  if(state.mode==="sfx"){
    const avail = state.sfxModels.filter(m=>m.available).length;
    $("#modelCount").textContent = avail ? `已选 ${(state.sfxPicked||[]).length} / 可用 ${avail} 个` : "本机暂无可用配音模型";
  }
}

/* 点击示例：追加到提示词框 */
function addSfxExample(text){
  const ta = $("#sfxPrompts");
  const cur = ta.value.replace(/[\s；;]+$/,"");
  const list = sfxSplitPrompts(cur);
  if(!list.includes(text)){
    ta.value = cur ? cur + "；" + text : text;
  }
  ta.focus();
}

/* ---- 结果渲染 ---- */
function sfxCardSig(task, chosen){
  return JSON.stringify([task.status, task.error||"", (task.outputs||[]).map(o=>o.filename), chosen?1:0]);
}
function sfxCardHtml(batch, task, chosen){
  const sig = encodeURIComponent(sfxCardSig(task, chosen));
  const st = task.status;
  const statusMap = {submitting:"提交中",queued:"排队中",running:"生成中",completed:"已完成",error:"生成失败"};
  const statusTxt = st==="completed" ? "✓ 已完成" : (statusMap[st]||st);
  const statusCls = st==="completed" ? "ok" : (st==="error" ? "err" : "run");
  let body = "";
  const outs = task.outputs||[];
  if(st==="completed" && outs.length){
    const f = outs[0];
    const url = `/api/audio?filename=${encodeURIComponent(f.filename)}&subfolder=${encodeURIComponent(f.subfolder||"")}&type=${encodeURIComponent(f.type||"output")}`;
    body = `<audio controls preload="none" src="${url}"></audio>
      <div class="sfx-card-meta">种子 ${task.seed} · ${escapeHtml(f.filename)}</div>
      <div class="sfx-card-actions">
        <button class="sfx-choose-btn ${chosen?"on":""}" data-task-id="${task.task_id}" data-prompt-index="${task.prompt_index}">${chosen?"★ 已选用":"☆ 选用这个"}</button>
        <a class="sfx-dl" href="${url}" download="${escapeHtml(f.filename)}">↓ 下载</a>
      </div>`;
  }else if(st==="completed"){
    body = `<div class="sfx-err-msg">已完成但未返回音频文件</div>`;
  }else if(st==="error"){
    body = `<div class="sfx-err-msg">${escapeHtml(task.error||"生成失败")}</div>`;
  }else{
    const label = st==="running" ? "模型正在生成…" : (st==="queued" ? "排队等待中…" : "正在提交…");
    body = `<div class="sfx-wait"><span class="sfx-spinner"></span>${label}</div>`;
  }
  return `<div class="sfx-card ${chosen?"chosen":""}" data-task-id="${task.task_id}" data-prompt-index="${task.prompt_index}" data-sig="${sig}">
    <div class="sfx-card-head">
      <span class="sfx-model-badge m-${task.model}">${escapeHtml(sfxModelName(task.model))}</span>
      <span class="sfx-status ${statusCls}">${statusTxt}</span>
    </div>${body}</div>`;
}
function sfxGroupHtml(batch, i){
  const p = batch.prompts[i] || {};
  const tasks = (batch.tasks||[]).filter(t=>t.prompt_index===i);
  const chosenId = (batch.chosen||{})[String(i)];
  const terms = (p.terms||[]).length ? ` <span class="sfx-en-tag">词条：${escapeHtml(p.terms.join(" / "))}</span>` : "";
  const warn = p.untranslated ? ` <span class="sfx-warn">未识别：${escapeHtml(p.untranslated)}</span>` : "";
  return `<div class="sfx-group" id="sfxGroup${i}" data-prompt-index="${i}">
    <div class="sfx-group-head">
      <div class="sfx-prompt-line"><span class="sfx-num">${i+1}</span><span class="sfx-prompt-text">${escapeHtml(p.raw||"")}</span></div>
      <button class="ra-mini sfx-redo" data-prompt-index="${i}" title="这条提示词换一批随机结果重新生成">↻ 换一批</button>
    </div>
    <div class="sfx-en">EN: ${escapeHtml(p.core||"")}${terms}${warn}</div>
    <div class="sfx-cards">${tasks.map(t=>sfxCardHtml(batch,t,chosenId===t.task_id)).join("")}</div>
  </div>`;
}
function renderSfxBatchBar(batch){
  const bar = document.getElementById("sfxBatchBar");
  if(!bar) return;
  const total = (batch.prompts||[]).length;
  const chosenN = Object.keys(batch.chosen||{}).length;
  const tasks = batch.tasks||[];
  const done = tasks.filter(t=>t.status==="completed").length;
  const failed = tasks.filter(t=>t.status==="error").length;
  const active = tasks.some(t=>SFX_ACTIVE.includes(t.status));
  const timeTxt = batch.created_at ? batch.created_at.slice(5,16).replace("T"," ") : "";
  bar.innerHTML = `<div><b>本批配音</b> · ${escapeHtml(timeTxt)} · 完成 ${done+failed}/${tasks.length}${failed?`（失败 ${failed}）`:""} · 已选用 ${chosenN}/${total}</div>
    <div class="sfx-batch-actions">
      <button class="ra-mini" id="sfxRegenAll" ${active?"disabled style='opacity:.45;cursor:not-allowed'":""}>↻ 整批重新生成</button>
      <button class="ra-mini" id="sfxDeleteBatch">删除本批</button>
    </div>`;
  const regen = document.getElementById("sfxRegenAll");
  if(regen) regen.addEventListener("click",()=>{ if(!regen.disabled) regenSfxBatch(batch); });
  const del = document.getElementById("sfxDeleteBatch");
  if(del) del.addEventListener("click",()=>deleteSfxBatch(batch.id));
}
function renderSfxBatch(batch, force){
  const area = $("#sfxBatchArea");
  if(!batch){
    area.innerHTML = ""; area.dataset.batchId = "";
    $("#sfxEmpty").style.display = "flex";
    return;
  }
  $("#sfxEmpty").style.display = "none";
  if(!force && area.dataset.batchId === batch.id){ syncSfxBatch(batch); return; }
  area.dataset.batchId = batch.id;
  area.innerHTML = `<div class="sfx-batch-bar" id="sfxBatchBar"></div>
    <div class="sfx-groups" id="sfxGroups">${(batch.prompts||[]).map((p,i)=>sfxGroupHtml(batch,i)).join("")}</div>`;
  renderSfxBatchBar(batch);
}
function syncSfxBatch(batch){
  if(!batch) return;
  const area = $("#sfxBatchArea");
  if(area.dataset.batchId !== batch.id){ renderSfxBatch(batch, true); return; }
  renderSfxBatchBar(batch);
  const chosenMap = batch.chosen||{};
  (batch.prompts||[]).forEach((p,i)=>{
    const g = document.getElementById("sfxGroup"+i);
    if(!g) return;
    const cardsHost = g.querySelector(".sfx-cards");
    if(!cardsHost) return;
    const tasks = (batch.tasks||[]).filter(t=>t.prompt_index===i);
    const curIds = Array.from(cardsHost.children).map(c=>c.dataset.taskId).join(",");
    const newIds = tasks.map(t=>t.task_id).join(",");
    if(curIds !== newIds){
      cardsHost.innerHTML = tasks.map(t=>sfxCardHtml(batch,t,chosenMap[String(i)]===t.task_id)).join("");
      return;
    }
    const chosenId = chosenMap[String(i)];
    tasks.forEach(t=>{
      const card = cardsHost.querySelector(`.sfx-card[data-task-id="${t.task_id}"]`);
      if(!card) return;
      const chosen = chosenId === t.task_id;
      const sig = encodeURIComponent(sfxCardSig(t, chosen));
      if(card.dataset.sig === sig) return;
      const tmp = document.createElement("div");
      tmp.innerHTML = sfxCardHtml(batch, t, chosen);
      if(tmp.firstElementChild) card.replaceWith(tmp.firstElementChild);
    });
  });
}

/* ---- 生成 / 轮询 / 选用 ---- */
async function generateSfx(){
  const raws = sfxSplitPrompts($("#sfxPrompts").value);
  if(!raws.length){ toast("请先输入音效提示词","error"); $("#sfxPrompts").focus(); return; }
  if(raws.length > 10){ toast("单次最多 10 条提示词，请分批生成","error"); return; }
  const models = (state.sfxPicked||[]).filter(k=>(state.sfxModels||[]).some(m=>m.key===k&&m.available));
  if(!models.length){ toast("请至少勾选一个可用的配音模型","error"); return; }
  const duration = Math.min(30, Math.max(1, parseFloat($("#sfxDuration").value)||4));
  const seed = parseInt($("#sfxSeed").value)||0;
  const btn = $("#sfxGenerateBtn");
  if(btn.disabled) return;
  btn.disabled = true; btn.innerHTML = "<span>◌</span> 提交中…";
  try{
    const r = await fetch(API+"/api/sfx/generate",{
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({prompts:raws, models, duration, seed})
    }).then(x=>x.json());
    if(!r.ok) throw new Error(r.error||"提交失败");
    state.sfxBatch = r.batch;
    renderSfxBatch(r.batch, true);
    startSfxPolling();
    loadSfxBatches();
    toast(`已提交 ${r.batch.tasks.length} 个配音任务`,"success");
  }catch(e){
    toast("提交失败："+e.message,"error");
  }finally{
    btn.disabled = false; btn.innerHTML = "<span>◉</span> 生成配音";
  }
}
function startSfxPolling(){
  clearInterval(state.sfxPollTimer);
  if(!state.sfxBatch) return;
  state.sfxPollTimer = setInterval(async ()=>{
    if(!state.sfxBatch) return clearInterval(state.sfxPollTimer);
    try{
      const r = await fetch(API+`/api/sfx/batch?id=${encodeURIComponent(state.sfxBatch.id)}`).then(x=>x.json());
      if(!r.ok) return;
      const b = r.batch;
      if(b.id !== state.sfxBatch.id) return;
      state.sfxBatch = b;
      syncSfxBatch(b);
      if(!sfxIsActive(b)){
        clearInterval(state.sfxPollTimer);
        loadSfxBatches();
        const ok = (b.tasks||[]).filter(t=>t.status==="completed").length;
        toast(`配音生成结束：${ok}/${(b.tasks||[]).length} 个成功`,"success");
      }
    }catch(e){}
  }, 2500);
}
async function regenSfxBatch(batch){
  try{
    const r = await fetch(API+"/api/sfx/generate",{
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({prompts:batch.prompts.map(p=>p.raw), models:batch.models, duration:batch.duration, seed:0})
    }).then(x=>x.json());
    if(!r.ok) throw new Error(r.error||"提交失败");
    state.sfxBatch = r.batch;
    renderSfxBatch(r.batch, true);
    startSfxPolling(); loadSfxBatches();
    toast(`已重新提交 ${r.batch.tasks.length} 个配音任务`,"success");
  }catch(e){ toast("提交失败："+e.message,"error"); }
}
async function chooseSfx(promptIndex, taskId){
  if(!state.sfxBatch) return;
  const cur = (state.sfxBatch.chosen||{})[String(promptIndex)];
  const next = cur===taskId ? "" : taskId;   // 再次点击取消选用
  try{
    const r = await fetch(API+"/api/sfx/choose",{
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({batch_id:state.sfxBatch.id, prompt_index:promptIndex, task_id:next})
    }).then(x=>x.json());
    if(!r.ok) throw new Error(r.error||"操作失败");
    state.sfxBatch = r.batch;
    syncSfxBatch(r.batch);
    loadSfxBatches();
    toast(next ? "已选用这个配音结果" : "已取消选用","success");
  }catch(e){ toast(e.message,"error"); }
}
async function redoSfxPrompt(promptIndex){
  if(!state.sfxBatch) return;
  try{
    const r = await fetch(API+"/api/sfx/redo",{
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({batch_id:state.sfxBatch.id, prompt_index:promptIndex})
    }).then(x=>x.json());
    if(!r.ok) throw new Error(r.error||"提交失败");
    state.sfxBatch = r.batch;
    syncSfxBatch(r.batch);
    startSfxPolling(); loadSfxBatches();
    toast("这条提示词已重新提交","success");
  }catch(e){ toast("重新生成失败："+e.message,"error"); }
}
async function deleteSfxBatch(id){
  if(!confirm("确定删除这批配音记录吗？未完成的任务会一并取消。")) return;
  try{
    await fetch(API+"/api/sfx/delete",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({batch_id:id})});
    if(state.sfxBatch && state.sfxBatch.id===id){
      state.sfxBatch = null; clearInterval(state.sfxPollTimer);
      renderSfxBatch(null, true);
    }
    loadSfxBatches(); toast("已删除该配音记录");
  }catch(e){ toast("删除失败","error"); }
}

/* ---- 配音记录列表 ---- */
async function loadSfxBatches(){
  try{
    const r = await fetch(API+"/api/sfx/batches").then(x=>x.json());
    const items = r.items||[];
    const box = $("#sfxHistory");
    if(!items.length){ box.innerHTML = '<span class="sfx-history-empty">暂无配音记录</span>'; return; }
    box.innerHTML = items.map(it=>{
      const act = state.sfxBatch && state.sfxBatch.id===it.id ? "active" : "";
      const first = (it.prompts||[]).slice(0,2).join(" / ") || "配音";
      const name = first.length>22 ? first.slice(0,22)+"…" : first;
      const timeTxt = it.created_at ? it.created_at.slice(5,16).replace("T"," ") : "";
      return `<button class="sfx-hist-chip ${act}" data-id="${it.id}" title="${escapeHtml((it.prompts||[]).join("；"))}">
        <span>${escapeHtml(timeTxt)} · ${escapeHtml(name)}</span>
        <span class="shc-count">${it.prompt_count}条×${(it.models||[]).length}模型${it.chosen?" · 选"+it.chosen:""}${it.running?" · 生成中":""}</span>
      </button>`;
    }).join("");
    $$(".sfx-hist-chip").forEach(c=>c.addEventListener("click",()=>loadSfxBatch(c.dataset.id)));
  }catch(e){}
}
async function loadSfxBatch(id){
  try{
    const r = await fetch(API+`/api/sfx/batch?id=${encodeURIComponent(id)}`).then(x=>x.json());
    if(!r.ok) throw new Error(r.error||"读取失败");
    state.sfxBatch = r.batch;
    renderSfxBatch(r.batch, true);
    if(sfxIsActive(r.batch)) startSfxPolling(); else clearInterval(state.sfxPollTimer);
    loadSfxBatches();
  }catch(e){ toast("读取配音记录失败："+e.message,"error"); }
}

/* ===== 草稿 ===== */
async function saveDraft(){
  const cfg = collectConfig();
  const name = cfg.title || (cfg.lyrics.split("\n").find(l=>l.trim())||"未命名").slice(0,18);
  try{
    const r = await fetch(API+"/api/draft/save",{
      method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({name, mode:cfg.mode, style:cfg.style, lyrics:cfg.lyrics, params:{
        duration:cfg.duration,seed:cfg.seed,bpm:cfg.bpm,keyscale:cfg.keyscale,
        timesignature:cfg.timesignature,language:cfg.language}, model:cfg.model, vocal:cfg.vocal})
    }).then(x=>x.json());
    if(!r.ok) throw new Error(r.error||"保存失败");
    toast("草稿已保存","success"); loadDrafts();
  }catch(e){ toast("保存失败："+e.message,"error"); }
}
function loadDraft(id){
  fetch(API+`/api/draft/get?id=${id}`).then(x=>x.json()).then(r=>{
    if(!r.ok) return toast("读取草稿失败","error");
    const d = r.draft;
    $("#styleInput").value = d.style||"";
    $("#lyricsInput").value = d.lyrics||"";
    $("#titleInput").value = d.name==="未命名草稿"?"":d.name;
    const p = d.params||{};
    if(p.duration)$("#duration").value=p.duration;
    if(p.seed)$("#seed").value=p.seed;
    if(p.bpm)$("#bpm").value=p.bpm;
    if(p.keyscale)$("#keyscale").value=p.keyscale;
    if(p.timesignature)$("#timesignature").value=p.timesignature;
    if(p.language)$("#language").value=p.language;
    // 恢复人声选择
    state.vocal = Array.isArray(d.vocal) ? d.vocal.slice() : [];
    $$(".vocal-btn").forEach(b=>b.classList.toggle("active", state.vocal.includes(b.dataset.vocal)));
    switchMode(d.mode||"create");
    renderLyrics(); toast("草稿已载入","success");
    window.scrollTo({top:0,behavior:"smooth"});
  });
}
async function deleteDraft(id){
  await fetch(API+"/api/draft/delete",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id})});
  loadDrafts(); toast("草稿已删除");
}

/* ===== 把历史记录填充回编辑区 ===== */
let refRestoreSeq = 0;
async function restoreReferenceFromRecord(d, mode, seq){
  const wantAudio = (d.reference_audio || "").trim();
  const wantName = (d.reference_name || "").trim();
  if(!wantAudio && !wantName){ setReference(null); return "none"; }
  try{
    const r = await fetch(API+"/api/reference").then(x=>x.json());
    if(seq !== refRestoreSeq) return "stale";
    const items = r.items || [];
    let it = null;
    if(wantAudio) it = items.find(x=>x.comfy_name===wantAudio || x.local===wantAudio) || null;
    if(!it && wantName) it = items.find(x=>x.original===wantName) || null;
    if(it){
      setReference(it);
      // 之前分析过（有缓存）就顺手把风格分析卡片还原出来
      if(it.has_analysis && seq === refRestoreSeq) analyzeReference(false, true);
      return "ok";
    }
  }catch(e){ /* 忽略，按缺失处理 */ }
  if(seq !== refRestoreSeq) return "stale";
  setReference(null);
  if(mode === "imitate") toast("已填充回编辑区，但原参考音频已不在本机，仿写前请重新上传参考音频","error");
  return "missing";
}
function fillEditorFromRecord(d){
  const p = d.params || {};
  const mode = d.mode === "imitate" ? "imitate" : "create";
  switchMode(mode);
  // 模型
  let modelOk = true;
  if(d.model){
    const card = $(`.model-card[data-model="${d.model}"]`);
    if(card && !card.classList.contains("disabled")) selectModel(d.model);
    else modelOk = false;
  }
  // 风格、歌词、标题
  const styleTxt = d.style || "";
  $("#styleInput").value = styleTxt;
  $("#lyricsInput").value = d.lyrics || "";
  renderLyrics();
  const autoTitle = (styleTxt.slice(0, 24) || "未命名作品");
  const recTitle = (d.title || "").trim();
  $("#titleInput").value = (!recTitle || recTitle === autoTitle || recTitle === autoTitle.trim()) ? "" : recTitle;
  // 参数
  if(p.duration != null && p.duration !== "") $("#duration").value = p.duration;
  if(p.seed != null && p.seed !== "") $("#seed").value = p.seed;
  if(p.bpm != null && p.bpm !== "") $("#bpm").value = p.bpm;
  setSelectIfExists("#keyscale", p.keyscale);
  setSelectIfExists("#timesignature", p.timesignature);
  setSelectIfExists("#language", p.language);
  applyVocal(d.vocal);
  // 仿写解读报告
  if(d.analysis && d.analysis.summary){
    try{
      state.analysis = d.analysis;
      renderAnalysis(d.analysis);
      $("#rewriteBtn").style.display = "inline-block";
    }catch(e){
      state.analysis = null;
      $("#analysisReport").style.display = "none";
      $("#rewriteBtn").style.display = "none";
      if(mode === "imitate") $("#analysisEmpty").style.display = "flex";
    }
  }else{
    state.analysis = null;
    $("#analysisReport").style.display = "none";
    $("#analysisReport").innerHTML = "";
    $("#rewriteBtn").style.display = "none";
    if(mode === "imitate") $("#analysisEmpty").style.display = "flex";
  }
  // 参考音频（异步匹配本机已有文件）
  const seq = ++refRestoreSeq;
  restoreReferenceFromRecord(d, mode, seq);
  return {modelOk: modelOk};
}

/* ===== 历史 ===== */
async function loadHistory(){
  try{
    const r = await fetch(API+"/api/history").then(x=>x.json());
    const items = r.items||[];
    $("#historyCount").textContent = items.length;
    const box = $("#historyList");
    if(!items.length){ box.innerHTML='<div class="list-empty">暂无历史记录，生成作品后会自动保存在这里</div>'; return; }
    box.innerHTML = items.map(it=>{
      const st = it.status||"running";
      return `<div class="list-card" onclick="loadHistoryRecord('${it.id}')" title="点击：填充回编辑区并查看详情">
        <div class="lc-top"><span class="lc-title">${escapeHtml(it.title||"未命名作品")}</span>
          <span class="lc-badge badge-${it.model}">${modelName(it.model)}</span></div>
        <div class="lc-meta"><span>${it.mode==="imitate"?"◇ 仿写":"✦ 创作"}</span>
          <span>${it.created_at?it.created_at.slice(5,16).replace("T"," "):""}</span></div>
        <div class="lc-meta" style="margin-top:4px"><span class="lc-status st-${st}">${{completed:"✓ 已完成",running:"◌ 生成中",timeout:"! 超时",cancelled:"已取消"}[st]||st}</span></div>
      </div>`;
    }).join("");
  }catch(e){}
}
let detailRecord=null;
/* ===== 详情页右侧同步歌词 ===== */
const detailLy = {lines:[], active:-1, audio:null, raf:0, list:null, lineEls:[]};
function stopDetailLySync(){
  if(detailLy.raf){ cancelAnimationFrame(detailLy.raf); detailLy.raf=0; }
  if(detailLy.audio){ try{ detailLy.audio.pause(); }catch(e){} }
  detailLy.audio=null;
}
function closeDetailModal(){
  stopDetailLySync();
  $("#detailModal").style.display="none";
}
function parseDetailLrc(text){
  const lines=[];
  String(text||"").split(/\r?\n/).forEach(raw=>{
    const tags=[...raw.matchAll(/\[(\d{1,3}):(\d{1,2}(?:\.\d{1,3})?)\]/g)];
    if(!tags.length) return;
    const txt=raw.replace(/\[[^\]]*\]/g,"").trim();
    tags.forEach(m=>{
      const t=parseInt(m[1],10)*60+parseFloat(m[2]);
      lines.push({t, text:txt||"♪", gap:!txt});
    });
  });
  lines.sort((a,b)=>a.t-b.t);
  return lines;
}
function updateDetailLyric(t, doScroll){
  const lines=detailLy.lines;
  if(!lines.length) return;
  let idx=-1;
  for(let i=0;i<lines.length;i++){ if(lines[i].t <= t+0.06) idx=i; else break; }
  if(idx===detailLy.active) return;
  detailLy.active=idx;
  detailLy.lineEls.forEach((el,i)=>{
    el.classList.toggle("on", i===idx);
    el.classList.toggle("past", i<idx);
  });
  if(doScroll && idx>=0){
    const el=detailLy.lineEls[idx], box=detailLy.list;
    if(el && box){
      const top=el.offsetTop - box.clientHeight/2 + el.offsetHeight/2;
      try{ box.scrollTo({top:Math.max(0,top), behavior:"smooth"}); }catch(e){ box.scrollTop=Math.max(0,top); }
    }
  }
}
let detailAsrBusy=false;
function detailLrcNoteHtml(d){
  const src=(d && d.lrc && d.lrc.source) || "";
  const vs=!!(d && d.lrc && d.lrc.vocal_sep);
  let s;
  if(src==="mms"){
    const m=(d.lrc.align&&d.lrc.align.mms)||{};
    const cf=(typeof m.median_conf==="number"&&m.median_conf>0)?` · 置信度 ${Number(m.median_conf).toFixed(2)}`:"";
    s=`${vs?"人声分离 + ":""}MMS_FA 强制对齐（CTC 音素级${m.matched?` · ${m.matched}/${m.total} 句直接定位`:""}${cf}）`;
  }else if(src==="asr"){
    const a=(d.lrc.align&&d.lrc.align.asr)||{};
    s=`${vs?"人声分离 + ":""}语音识别（ASR）词级对齐${a.matched?` · ${a.matched}/${a.total} 句直接匹配，其余插值`:""}`;
  }else if(src==="light"){
    s=`${vs?"人声分离后":""}人声能量轻量对齐（自动跳过前奏 / 长间奏 / 尾奏）`;
  }else if(src==="timestamps"){
    s="歌词显式段落时间标记（非音频检测）";
  }else{
    s="按段落 / 句长比例估算（未分析音频）";
  }
  return s;
}
function bindDetailAudio(){
  const audios=Array.from(document.querySelectorAll("#detailBody audio"));
  const tick=()=>{
    const a=detailLy.audio;
    if(!a){ detailLy.raf=0; return; }
    updateDetailLyric(a.currentTime||0, true);
    if(!a.paused && !a.ended) detailLy.raf=requestAnimationFrame(tick);
    else detailLy.raf=0;
  };
  audios.forEach(a=>{
    a.addEventListener("play", ()=>{
      detailLy.audio=a;
      if(!detailLy.raf) detailLy.raf=requestAnimationFrame(tick);
    });
    a.addEventListener("pause", ()=>{
      if(detailLy.audio===a && detailLy.raf){ cancelAnimationFrame(detailLy.raf); detailLy.raf=0; }
    });
    a.addEventListener("ended", ()=>{
      if(detailLy.audio===a && detailLy.raf){ cancelAnimationFrame(detailLy.raf); detailLy.raf=0; }
    });
    a.addEventListener("seeked", ()=>{
      if(!detailLy.audio || detailLy.audio===a) updateDetailLyric(a.currentTime||0, true);
    });
    a.addEventListener("timeupdate", ()=>{
      if(a.paused && detailLy.audio===a) updateDetailLyric(a.currentTime||0, true);
    });
  });
  if(audios.length) detailLy.audio=audios[0];
}
function bindDetailLyList(){
  const list=$("#detailLyList");
  detailLy.list=list || null;
  detailLy.lineEls=list ? Array.from(list.querySelectorAll(".detail-ly-line")) : [];
  detailLy.active=-1;
  if(!list) return;
  list.addEventListener("click", e=>{
    const el=e.target.closest(".detail-ly-line");
    if(!el) return;
    const t=parseFloat(el.dataset.t)||0;
    const a=detailLy.audio || document.querySelector("#detailBody audio");
    if(a){ try{ a.currentTime=Math.max(0, t); }catch(err){} }
    updateDetailLyric(t, true);
  });
}
function detailLyListHtml(lines){
  return `<div class="detail-ly-list" id="detailLyList">${lines.map((l,i)=>
    `<div class="detail-ly-line${l.gap?" gap":""}" data-i="${i}" data-t="${l.t}" title="点击跳转到该句">${escapeHtml(l.text)}</div>`).join("")}</div>`;
}
async function refineDetailLrc(){
  if(detailAsrBusy || !detailRecord || !detailRecord.id) return;
  const btn=$("#detailAsrBtn"), msg=$("#detailAsrMsg"), sel=$("#detailRefineSel");
  if(!btn) return;
  const method=(sel && sel.value) || "mms";
  const busyMsg={
    mms:"正在分离人声（Demucs）并用 MMS_FA 强制对齐歌词时间轴（首次约 15–30 秒）…",
    asr:"正在用语音识别对齐歌词时间戳（首次约 1 分钟）…",
    asr_stem:"正在分离人声（Demucs）并做语音识别对齐（首次约 1–2 分钟）…",
    vocal:"正在分离人声（Demucs）后对齐歌词时间轴（首次约 10–30 秒）…",
    light:"正在检测人声活动段并对齐歌词时间轴…"
  }[method] || "正在精修歌词时间轴…";
  detailAsrBusy=true;
  btn.disabled=true;
  if(sel) sel.disabled=true;
  const oldTxt=btn.textContent;
  btn.textContent="◌ 精修中…";
  if(msg){ msg.className="detail-side-status busy"; msg.textContent=busyMsg; }
  try{
    const r=await fetch(API+"/api/history/lrc/refine",{
      method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({id:detailRecord.id, method})
    }).then(x=>x.json());
    if(!r.ok) throw new Error(r.error||"精修失败");
    const lines=parseDetailLrc(r.lrc||"");
    if(lines.length){
      const list=$("#detailLyList");
      const tmp=document.createElement("div");
      tmp.innerHTML=detailLyListHtml(lines);
      const newList=tmp.firstElementChild;
      if(list && newList) list.replaceWith(newList);
      detailLy.lines=lines;
      if(detailRecord) detailRecord.lrc=r.meta||{source:r.source,align:r.align,vocal_sep:r.vocal_sep};
      bindDetailLyList();
      const noteEl=$("#detailLrcNote");
      if(noteEl) noteEl.textContent="播放时歌词自动高亮并滚动 · "+detailLrcNoteHtml(detailRecord)+" · 点击任意行跳转进度";
      const preEl=$("#detailLrcPre");
      if(preEl) preEl.textContent=r.lrc||"";
      const a=detailLy.audio || document.querySelector("#detailBody audio");
      updateDetailLyric(a ? (a.currentTime||0) : 0, true);
    }
    if(r.warning){
      if(msg){ msg.className="detail-side-status warn"; msg.textContent="⚠ "+r.warning; }
      toast(r.warning,"error");
    }else{
      const aa=(r.align&&r.align.asr)||{}, ll=(r.align&&r.align.light)||{}, mm=(r.align&&r.align.mms)||{};
      let tip;
      if(r.source==="mms"){
        const cf=(typeof mm.median_conf==="number"&&mm.median_conf>0)?`，置信度 ${Number(mm.median_conf).toFixed(2)}`:"";
        tip=`✓ ${r.vocal_sep?"人声分离 + ":""}MMS_FA 强制对齐（${mm.matched||0}/${mm.total||lines.length} 句直接定位${cf}）`;
      }else if(r.source==="asr"){
        tip=`✓ ${r.vocal_sep?"人声分离 + ":""}语音识别对齐（${aa.matched||0}/${aa.total||lines.length} 句直接匹配）`;
      }else if(r.source==="light"){
        tip=`✓ ${r.vocal_sep?"人声分离后":""}能量对齐（${ll.segments||"?"} 个发声段）`;
      }else{
        tip="✓ 已重新生成歌词时间轴（"+detailLrcNoteHtml(detailRecord)+"）";
      }
      if(msg){ msg.className="detail-side-status ok"; msg.textContent=tip; }
      toast("歌词时间轴已更新："+detailLrcNoteHtml(detailRecord),"success");
    }
  }catch(e){
    if(msg){ msg.className="detail-side-status err"; msg.textContent="✗ "+(e.message||"精修失败"); }
    toast("精修失败："+(e.message||""),"error");
  }finally{
    detailAsrBusy=false;
    btn.disabled=false;
    if(sel) sel.disabled=false;
    btn.textContent=oldTxt;
  }
}
function renderDetail(d, filled, lrcText){
  stopDetailLySync();
  detailRecord = d;
  $("#detailTitle").textContent = d.title||"作品详情";
  const outs = (d.outputs||[]).map(f=>{
    const url = `/api/audio?filename=${encodeURIComponent(f.filename)}&subfolder=${encodeURIComponent(f.subfolder||"")}&type=${encodeURIComponent(f.type||"output")}`;
    return `<a class="detail-play" href="${url}" download="${f.filename}">↓ 下载 ${escapeHtml(f.filename)}</a>
            <audio controls src="${url}" style="width:100%;margin-bottom:10px"></audio>`;
  }).join("") || '<div style="color:var(--txt3);font-size:12px">暂无音频产物</div>';
  const params = Object.entries(d.params||{}).filter(([k,v])=>v!=null&&v!=="")
    .map(([k,v])=>`<div class="rc-row"><span>${k}</span><b>${v}</b></div>`).join("");
  let analysisHtml="";
  if(d.analysis){ analysisHtml = `<div class="detail-section"><h4>仿写解读</h4>
    <div class="rc-row"><span>主导情绪</span><b>${d.analysis.summary.dominant_emotion}</b></div>
    <div class="rc-row"><span>段落 / 句数</span><b>${d.analysis.summary.total_sections} / ${d.analysis.summary.total_lines}</b></div>
    <div class="style-output">${escapeHtml(d.analysis.generated_style)}</div></div>`; }
  const lyLines = lrcText ? parseDetailLrc(lrcText) : [];
  let sideHtml = "";
  if(lrcText || d.lyrics){
    let bodyHtml;
    if(lyLines.length){
      bodyHtml = detailLyListHtml(lyLines);
    }else{
      bodyHtml = `<div class="detail-ly-raw">${escapeHtml(d.lyrics||"（暂无歌词）")}</div>`;
    }
    sideHtml = `<aside class="detail-side">
      <div class="detail-side-head">
        <div class="detail-side-title"><span>♪ 同步歌词</span><span class="detail-side-badge">${lyLines.length?"LRC":"原文"}</span></div>
        <div class="detail-side-sub"${lyLines.length?" id=\"detailLrcNote\"":""}>${lyLines.length?`播放时歌词自动高亮并滚动 · ${escapeHtml(detailLrcNoteHtml(d))} · 点击任意行跳转进度`:"该作品暂无 LRC 时间轴，以下为歌词原文"}</div>
        ${lyLines.length?`<div class="detail-side-actions">
          <a class="btn-outline accent" href="/api/history/lrc?id=${encodeURIComponent(d.id)}" download>↓ 下载 .lrc</a>
          <button class="btn-outline accent" id="detailAsrBtn" title="按所选方式重新对齐歌词时间轴；失败会自动降级">✨ 精修时间轴</button>
        </div>
        <div class="detail-refine-row">
          <select class="detail-refine-sel" id="detailRefineSel" title="选择时间轴精修方式">
            <option value="mms">Demucs 人声分离 + MMS_FA 强制对齐（推荐，约 15–30 秒）</option>
            <option value="vocal">人声分离 + 能量对齐（较快）</option>
            <option value="light">轻量能量对齐（最快）</option>
            <option value="asr">语音识别 ASR 词级对齐（备用，约 1 分钟）</option>
          </select>
        </div>
        <div class="detail-side-status" id="detailAsrMsg"></div>`:""}
      </div>
      ${bodyHtml}
      ${lyLines.length?`<div class="detail-side-foot"><details><summary>查看 LRC 原文</summary><pre id="detailLrcPre">${escapeHtml(lrcText)}</pre></details></div>`:""}
    </aside>`;
  }
  const fillBar = filled ? `<div class="detail-filled">
      <span class="df-ok">✓ 已填充回编辑区</span>
      <span class="df-sub">${filled.modelOk ? escapeHtml(modelName(d.model)) : escapeHtml(modelName(d.model))+"（本机未就绪，保留当前模型）"} · ${d.mode==="imitate"?"仿写":"创作"} · 风格 / 歌词 / 参数</span>
      <button class="btn-outline accent" id="detailBackEdit">回到编辑区</button>
    </div>` : "";
  $("#detailBody").innerHTML = fillBar + `<div class="detail-cols">
    <div class="detail-main">
      <div class="detail-section"><h4>音频</h4>${outs}</div>
      <div class="detail-section"><h4>基本信息</h4>
        <div class="rc-row"><span>模型</span><b>${modelName(d.model)}</b></div>
        <div class="rc-row"><span>模式</span><b>${d.mode==="imitate"?"仿写":"创作"}</b></div>
        <div class="rc-row"><span>时间</span><b>${d.created_at||""}</b></div>
        ${params}</div>
      ${analysisHtml}
      <div class="detail-section"><h4>风格提示词</h4><div class="detail-lyrics">${escapeHtml(d.style||"")}</div></div>
    </div>
    ${sideHtml}
  </div>`;
  $("#detailModal").classList.toggle("no-side", !sideHtml);
  $("#detailModal").style.display="grid";
  detailLy.lines = lyLines;
  detailLy.active = -1;
  detailLy.lineEls = [];
  detailLy.list = null;
  if(sideHtml) bindDetailAudio();
  if(lyLines.length){
    bindDetailLyList();
    const asrBtn = $("#detailAsrBtn");
    if(asrBtn) asrBtn.addEventListener("click", refineDetailLrc);
  }
  const back = $("#detailBackEdit");
  if(back) back.addEventListener("click", ()=>{
    closeDetailModal();
    window.scrollTo({top:0,behavior:"smooth"});
    const el = $("#styleInput");
    if(el){ try{ el.scrollIntoView({block:"center",behavior:"smooth"}); }catch(e){} }
    toast("已回到编辑区，可直接修改后重新生成","success");
  });
}
function openDetail(id){
  fetch(API+`/api/history/get?id=${id}`).then(x=>x.json()).then(r=>{
    if(!r.ok) return toast("读取失败","error");
    renderDetail(r.record, null, r.lrc || "");
  });
}
async function loadHistoryRecord(id){
  try{
    const r = await fetch(API+`/api/history/get?id=${encodeURIComponent(id)}`).then(x=>x.json());
    if(!r.ok) return toast("读取失败","error");
    const d = r.record;
    const info = fillEditorFromRecord(d);
    renderDetail(d, info, r.lrc || "");
    if(info.modelOk){
      toast(`已填充回编辑区：${modelName(d.model)} · ${d.mode==="imitate"?"仿写":"创作"} · 风格 + 歌词 + 参数`, "success");
    }else{
      toast(`已填充回编辑区（原模型「${modelName(d.model)}」本机未就绪，已保留当前模型）`, "error");
    }
    window.scrollTo({top:0,behavior:"smooth"});
  }catch(e){ toast("读取失败："+e.message,"error"); }
}

/* ===== 底部 tab / 草稿列表 ===== */
async function loadDrafts(){
  try{
    const r = await fetch(API+"/api/drafts").then(x=>x.json());
    const items = r.drafts||[];
    $("#draftCount").textContent = items.length;
    const box = $("#draftList");
    if(!items.length){ box.innerHTML='<div class="list-empty">暂无草稿，点击「保存为草稿」保存当前风格与歌词</div>'; return; }
    box.innerHTML = items.map(d=>`<div class="list-card" onclick="loadDraft('${d.id}')">
      <div class="lc-top"><span class="lc-title">${escapeHtml(d.name)}</span>
        <span class="lc-badge badge-${d.mode}">${d.mode==="imitate"?"仿写":"创作"}</span></div>
      <div class="lc-meta"><span>${(d.style||"").slice(0,26)}</span></div>
      <div class="lc-meta" style="margin-top:4px"><span>${d.updated_at?d.updated_at.slice(5,16).replace("T"," "):""}</span></div>
      <div class="lc-actions"><button class="lc-mini del" onclick="event.stopPropagation();deleteDraft('${d.id}')">删除</button></div>
    </div>`).join("");
  }catch(e){}
}

/* ===== 工具 ===== */
function toast(msg,type=""){
  const t = $("#toast");
  t.textContent = msg; t.className = "toast show "+type;
  clearTimeout(t._t); t._t = setTimeout(()=>t.className="toast",2600);
}
async function checkHealth(){
  try{
    const r = await fetch(API+"/api/health").then(x=>x.json());
    const chip = $("#comfyStatus");
    chip.className = "status-chip "+(r.ok?"ok":"err");
    chip.querySelector(".label").textContent = r.ok?"ComfyUI 已连接":"ComfyUI 未连接";
  }catch(e){
    const chip=$("#comfyStatus"); chip.className="status-chip err"; chip.querySelector(".label").textContent="后端未启动";
  }
}
async function updateQueue(){
  try{
    const r = await fetch(API+"/api/queue").then(x=>x.json());
    if(r.ok) $("#queueChip").textContent = `队列：运行中 ${r.running} · 等待 ${r.pending}`;
  }catch(e){}
}

/* ===== 事件绑定 ===== */
function bind(){
  $("#lyricsInput").addEventListener("input",renderLyrics);
  $("#lyricsInput").addEventListener("scroll",()=>{ $("#lyricsHighlight").scrollTop = $("#lyricsInput").scrollTop; $("#lyricsHighlight").scrollLeft = $("#lyricsInput").scrollLeft; });
  $$(".mark-btn").forEach(b=>b.addEventListener("click",()=>insertMark(b.dataset.mark)));
  $$(".mode-btn").forEach(b=>b.addEventListener("click",()=>switchMode(b.dataset.mode)));
  $("#generateBtn").addEventListener("click",generate);
  $("#randomSeed").addEventListener("click",()=>{ $("#seed").value=Math.floor(Math.random()*1e9); });
  $("#saveDraftBtn").addEventListener("click",saveDraft);
  $("#analyzeBtn").addEventListener("click",analyze);
  $("#rewriteBtn").addEventListener("click",rewriteFramework);
  $("#applyAnalyzedStyle").addEventListener("click",applyStyle);
  // 人声选择
  $$(".vocal-btn").forEach(b=>b.addEventListener("click",()=>toggleVocal(b.dataset.vocal)));
  // 参考音频上传
  $("#refUploadBtn").addEventListener("click",()=>$("#refFileInput").click());
  $("#refFileInput").addEventListener("change",e=>{
    uploadReference(e.target.files[0]);
    e.target.value = "";
  });
  $("#refRemove").addEventListener("click",()=>setReference(null));
  $("#refAnalyzeBtn").addEventListener("click",()=>analyzeReference(false));
  $("#refreshModels").addEventListener("click",()=>{ loadModels(); checkHealth(); toast("模型列表已刷新"); });
  $$(".bottom-tab").forEach(t=>t.addEventListener("click",()=>{
    $$(".bottom-tab").forEach(x=>x.classList.toggle("active",x===t));
    const isHis = t.dataset.tab==="history";
    $("#historyList").style.display = isHis?"grid":"none";
    $("#draftList").style.display = isHis?"none":"grid";
  }));
  $("#collapseBtn").addEventListener("click",()=>$(".bottom-panel").classList.toggle("collapsed"));
  // 模板库弹窗
  $("#openTemplates").addEventListener("click",openTemplates);
  $("#tplClose").addEventListener("click",closeTemplates);
  $("#templateModal").addEventListener("click",e=>{ if(e.target.id==="templateModal") closeTemplates(); });
  document.addEventListener("keydown",e=>{ if(e.key==="Escape" && $("#templateModal").style.display!=="none") closeTemplates(); });
  // 配音模式
  $("#sfxGenerateBtn").addEventListener("click", generateSfx);
  $("#sfxRandomSeed").addEventListener("click", ()=>{ $("#sfxSeed").value = Math.floor(Math.random()*1e9); });
  $("#sfxClearBtn").addEventListener("click", ()=>{ $("#sfxPrompts").value=""; $("#sfxPrompts").focus(); });
  $$("#sfxExamples .preset-chip").forEach(c=>c.addEventListener("click", ()=>addSfxExample(c.dataset.ex)));
  $("#sfxResults").addEventListener("click", e=>{
    const chooseBtn = e.target.closest(".sfx-choose-btn");
    if(chooseBtn){ chooseSfx(parseInt(chooseBtn.dataset.promptIndex), chooseBtn.dataset.taskId); return; }
    const redoBtn = e.target.closest(".sfx-redo");
    if(redoBtn){ redoSfxPrompt(parseInt(redoBtn.dataset.promptIndex)); }
  });
  $("#modalClose").addEventListener("click",()=>closeDetailModal());
  $("#detailModal").addEventListener("click",e=>{ if(e.target.id==="detailModal") closeDetailModal(); });
  $("#playBtn").addEventListener("click",()=>{
    const a=$("#audioEl"); if(a.paused){a.play();$("#playBtn").textContent="❚❚";}else{a.pause();$("#playBtn").textContent="▶";}
  });
}

/* ===== 启动 ===== */
(async function init(){
  buildLegend(); buildPresets(); bind(); renderLyrics();
  await checkHealth(); await loadModels(); await loadHistory(); await loadDrafts(); loadReferences();
  setInterval(updateQueue,15000); updateQueue();
  const hashTpl = location.hash.match(/^#templates(?:\/([a-z0-9_]+))?$/);
  if(hashTpl){
    if(hashTpl[1]) tplState.model = hashTpl[1];
    setTimeout(openTemplates, 500);
  }
  const hashSfx = location.hash.match(/^#sfx(?:\/(sfx_[0-9a-z_]+))?$/);
  if(hashSfx){
    setTimeout(()=>{
      switchMode("sfx");
      if(hashSfx[1]) setTimeout(()=>loadSfxBatch(hashSfx[1]), 400);
    }, 300);
  }
  const hashEd = location.hash.match(/^#editor/);
  if(hashEd){
    setTimeout(()=>switchMode("editor"), 250);
  }
  const hashTools = location.hash.match(/^#tools(?:\/(m4a|lrc))?$/);
  if(hashTools){
    setTimeout(()=>{
      switchMode("tools");
      if(hashTools[1] && window.MSTools && window.MSTools.showTab) window.MSTools.showTab(hashTools[1]);
    }, 250);
  }
})();
