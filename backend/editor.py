# -*- coding: utf-8 -*-
"""
音频编辑（混音台）后端
职责：
  1. 素材库：历史作品 / 配音结果 / 用户上传音频，统一用 sid 标识
  2. 素材音频流解析（供前端解码波形与播放）
  3. 多轨工程保存 / 读取 / 删除
  4. 合规导出：ffmpeg 多轨混音（音量 / 声像 / 淡入淡出 / 切分 / 延迟）
     + 响度归一化（EBU R128）
     + 隐式标识（GB 45438-2025 附录E / TC260 实践指南：MP3 TXXX[AIGC]、WAV RIFF AIGC 子块、FLAC VORBIS_COMMENT[AIGC]）
     + 显式标识（开头 0.8 秒双音节奏提示音）
     + 合规说明.txt / manifest.json / 可再编辑工程，打包 zip
"""

import os, io, json, time, uuid, re, wave, math, struct, hashlib, shutil, zipfile, subprocess, threading, glob
from datetime import datetime

import lrc as lrc_lib
import align as align_lib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
HISTORY_DIR = os.path.join(DATA, "history")
SFX_DIR = os.path.join(DATA, "sfx")
EDITOR_DIR = os.path.join(DATA, "editor")
UPLOAD_DIR = os.path.join(EDITOR_DIR, "uploads")
EXPORT_DIR = os.path.join(EDITOR_DIR, "exports")
ASSET_DIR = os.path.join(EDITOR_DIR, "assets")
CACHE_DIR = os.path.join(EDITOR_DIR, "cache")
PROJECTS_FILE = os.path.join(EDITOR_DIR, "projects.json")
for _d in (EDITOR_DIR, UPLOAD_DIR, EXPORT_DIR, ASSET_DIR, CACHE_DIR):
    os.makedirs(_d, exist_ok=True)

COMFY = "http://127.0.0.1:8188"
COMFY_OUTPUT = os.environ.get("COMFY_OUTPUT_DIR", r"F:\comfyui\output")

ALLOWED_EXT = {".mp3", ".m4a", ".wav", ".flac", ".ogg", ".oga", ".aac", ".opus"}
EXT_CTYPE = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".wav": "audio/wav", ".flac": "audio/flac",
             ".ogg": "audio/ogg", ".oga": "audio/ogg", ".aac": "audio/aac", ".opus": "audio/ogg"}
MAX_UPLOAD_BYTES = 120 * 1024 * 1024

LOCK = threading.RLock()

# 模型 / 来源的展示名与许可提示（仅作合规说明参考，最终以各模型官方发布页为准）
MODEL_INFO = {
    "yue2": ("YuE2", "开源模型（YuE 系列，Apache-2.0，以官方仓库为准）"),
    "ace_step15": ("ACE-Step 1.5", "开源模型（Apache-2.0，以官方仓库为准）"),
    "ace_music_flash": ("ACE Music v1 Flash", "以模型官方发布页的许可条款为准"),
    "minimax_music3": ("MiniMax Music 3", "以模型官方发布页的许可条款为准"),
    "stable_audio": ("Stable Audio Open 1.0", "Stability AI Community License（以官方许可为准）"),
    "upload": ("用户上传", "用户自行提供，需确保拥有该音频的合法权利"),
}
ORIGIN_LABEL = {"history": "历史作品（AI 生成）", "sfx": "配音结果（AI 生成）", "upload": "用户上传"}
_LYRIC_TIMING_NOTE = {
    "asr": "语音识别（ASR）词级时间戳对齐，未匹配行按相邻句插值",
    "audio": "音频人声能量（轻量）对齐，跳过前奏 / 长间奏 / 尾奏，非逐字精确",
    "timestamps": "歌词显式段落时间标记（非音频检测）",
    "estimated": "按歌词段落结构与句长比例估算（未分析音频）",
}


# ==================== 基础工具 ====================
def _now():
    return datetime.now().isoformat(timespec="seconds")


def _load_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _f(v, default=0.0):
    try:
        x = float(v)
        if math.isnan(x) or math.isinf(x):
            return default
        return x
    except Exception:
        return default


def _db(x):
    return 20.0 * math.log10(max(abs(x), 1e-6))


def _safe_name(name, fallback="file"):
    name = os.path.basename(str(name or "")).strip()
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", name)
    name = name.strip(". ")
    return name or fallback


def _find_exe(name):
    exe = shutil.which(name)
    if exe:
        return exe
    local = os.environ.get("LOCALAPPDATA", "")
    cands = []
    if local:
        cands += glob.glob(os.path.join(local, "Microsoft", "WinGet", "Packages", "Gyan.FFmpeg*", "**", "bin", name + ".exe"), recursive=True)
        cands += glob.glob(os.path.join(local, "Microsoft", "WinGet", "Links", name + ".exe"))
    cands += [r"C:\ffmpeg\bin" + "\\" + name + ".exe", r"C:\Program Files\ffmpeg\bin" + "\\" + name + ".exe"]
    for c in cands:
        if os.path.isfile(c):
            return c
    return None


_FF_CACHE = {}
_FF_LOCK = threading.Lock()


def ffmpeg_path():
    with _FF_LOCK:
        if "ffmpeg" not in _FF_CACHE:
            _FF_CACHE["ffmpeg"] = _find_exe("ffmpeg") or ""
        return _FF_CACHE["ffmpeg"] or None


def ffprobe_path():
    with _FF_LOCK:
        if "ffprobe" not in _FF_CACHE:
            p = _find_exe("ffprobe")
            if not p:
                ff = ffmpeg_path()
                if ff:
                    cand = os.path.join(os.path.dirname(ff), "ffprobe.exe")
                    p = cand if os.path.isfile(cand) else None
            _FF_CACHE["ffprobe"] = p or ""
        return _FF_CACHE["ffprobe"] or None


def _run(cmd, timeout=300):
    """运行外部命令，返回 (returncode, stdout, stderr)；统一隐藏控制台窗口"""
    flags = 0
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, creationflags=flags)
    return p.returncode, p.stdout.decode("utf-8", "ignore"), p.stderr.decode("utf-8", "ignore")


def _probe_info(path):
    """ffprobe 读取音频参数"""
    fp = ffprobe_path()
    if not fp:
        return {}
    code, out, err = _run([fp, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path], timeout=60)
    if code != 0:
        return {}
    try:
        d = json.loads(out)
    except Exception:
        return {}
    info = {}
    fmt = d.get("format") or {}
    info["duration"] = _f(fmt.get("duration"))
    info["bit_rate"] = _f(fmt.get("bit_rate"))
    info["format_name"] = fmt.get("format_name", "")
    info["tags"] = fmt.get("tags") or {}
    for st in d.get("streams") or []:
        if st.get("codec_type") == "audio":
            info["codec"] = st.get("codec_name", "")
            info["sample_rate"] = int(st.get("sample_rate") or 0)
            info["channels"] = int(st.get("channels") or 0)
            info["audio_duration"] = _f(st.get("duration")) or info["duration"]
            break
    return info


def _wav_duration(path):
    try:
        with wave.open(path, "rb") as w:
            return w.getnframes() / float(w.getframerate())
    except Exception:
        return _f(_probe_info(path).get("duration"))


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


# ==================== 素材库：sid 解析 ====================
def _output_file(subfolder, filename):
    """ComfyUI output 文件定位：优先本地 output 目录，其次从 ComfyUI /view 缓存下载"""
    filename = os.path.basename(filename or "")
    if not filename:
        return None
    sub = (subfolder or "").replace("\\", "/").strip("/")
    root = os.path.abspath(COMFY_OUTPUT)
    cand = os.path.abspath(os.path.join(root, sub, filename))
    if cand.startswith(root + os.sep) and os.path.isfile(cand):
        return cand
    cache = os.path.join(CACHE_DIR, sub.replace("/", "__") + "__" + filename if sub else filename)
    if os.path.isfile(cache):
        return cache
    try:
        import urllib.request
        from urllib.parse import quote
        url = "%s/view?filename=%s&subfolder=%s&type=output" % (COMFY, quote(filename), quote(subfolder or ""))
        with urllib.request.urlopen(url, timeout=30) as r:
            data = r.read()
        if data:
            with open(cache, "wb") as f:
                f.write(data)
            return cache
    except Exception:
        pass
    return None


def _rec_title(rec):
    t = (rec.get("title") or "").strip()
    style = (rec.get("style") or "").strip()
    # 仿写自动标题是截断后的风格描述（## 风格描述 / **歌名**：《…》），尝试还原真实歌名
    looks_auto = bool(re.match(r"^(#|\*\*|歌名[:：]|风格描述)", t)) if t else True
    if t and not looks_auto:
        return re.sub(r"\s+", " ", t)[:48]
    if style:
        head = "\n".join(style.splitlines()[:4])
        m = re.search(r"歌名[^:：\n]{0,8}[:：]\s*《\s*([^》\n]{1,40}?)\s*》", head)
        if m:
            return re.sub(r"\s+", " ", m.group(1)).strip()[:40]
        first = style.splitlines()[0]
        m = re.search(r"歌名[:：]\s*《?(.+?)》?\s*$", first)
        if m:
            return m.group(1)[:40]
        if t:
            return re.sub(r"\s+", " ", t)[:48]
        return first[:32]
    if t:
        return re.sub(r"\s+", " ", t)[:48]
    return "未命名作品"


def _list_history_records():
    recs = []
    try:
        for fn in os.listdir(HISTORY_DIR):
            if fn.endswith(".json"):
                r = _load_json(os.path.join(HISTORY_DIR, fn))
                if r:
                    recs.append(r)
    except Exception:
        pass
    recs.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return recs


def _list_sfx_batches():
    batches = []
    try:
        for fn in os.listdir(SFX_DIR):
            if fn.startswith("sfx_") and fn.endswith(".json"):
                b = _load_json(os.path.join(SFX_DIR, fn))
                if b:
                    batches.append(b)
    except Exception:
        pass
    batches.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return batches


def resolve_source(sid):
    """sid -> 完整素材信息；找不到返回 None"""
    sid = str(sid or "")
    if sid.startswith("hist:"):
        parts = sid.split(":", 2)
        if len(parts) != 3:
            return None
        _, hid, idx_s = parts
        if not re.match(r"^[A-Za-z0-9_\-]+$", hid):
            return None
        rec = _load_json(os.path.join(HISTORY_DIR, hid + ".json"))
        if not rec:
            return None
        try:
            idx = int(idx_s)
            o = (rec.get("outputs") or [])[idx]
        except Exception:
            return None
        path = _output_file(o.get("subfolder", ""), o.get("filename", ""))
        if not path:
            return None
        model = rec.get("model") or ""
        mname, lic = MODEL_INFO.get(model, (model or "未知模型", "以模型官方发布页为准"))
        return {
            "sid": sid, "origin": "history", "path": path,
            "title": _rec_title(rec), "filename": o.get("filename", ""),
            "model": model, "model_name": mname, "license": lic,
            "license_note": MODEL_INFO.get(model, ("", ""))[1],
            "created_at": rec.get("created_at", ""),
        }
    if sid.startswith("sfx:"):
        parts = sid.split(":")
        if len(parts) != 3:
            return None
        _, bid, tid = parts
        if not re.match(r"^[A-Za-z0-9_\-]+$", bid) or not re.match(r"^[A-Za-z0-9_\-]+$", tid):
            return None
        batch = _load_json(os.path.join(SFX_DIR, bid + ".json"))
        if not batch:
            return None
        task = next((t for t in batch.get("tasks", []) if t.get("task_id") == tid), None)
        if not task or not task.get("outputs"):
            return None
        o = task["outputs"][0]
        path = _output_file(o.get("subfolder", ""), o.get("filename", ""))
        if not path:
            return None
        try:
            prompt = batch["prompts"][int(task.get("prompt_index", 0))]["raw"]
        except Exception:
            prompt = "音效"
        model = task.get("model") or ""
        mname, lic = MODEL_INFO.get(model, (model or "未知模型", "以模型官方发布页为准"))
        return {
            "sid": sid, "origin": "sfx", "path": path,
            "title": prompt, "filename": o.get("filename", ""),
            "model": model, "model_name": mname, "license": lic,
            "license_note": MODEL_INFO.get(model, ("", ""))[1],
            "created_at": batch.get("created_at", ""),
            "seed": task.get("seed"),
        }
    if sid.startswith("up:"):
        name = sid[3:]
        if not name or os.path.basename(name) != name:
            return None
        path = os.path.join(UPLOAD_DIR, name)
        if not os.path.isfile(path):
            return None
        meta = _load_json(path + ".json", {}) or {}
        mname, lic = MODEL_INFO["upload"]
        return {
            "sid": sid, "origin": "upload", "path": path,
            "title": meta.get("original") or name, "filename": name,
            "model": "upload", "model_name": mname, "license": lic,
            "license_note": lic, "created_at": meta.get("uploaded_at", ""),
        }
    return None


def library():
    """素材库列表：历史作品 / 配音结果 / 上传音频"""
    songs = []
    for rec in _list_history_records():
        outs = rec.get("outputs") or []
        if rec.get("status") != "completed" or not outs:
            continue
        model = rec.get("model") or ""
        mname = MODEL_INFO.get(model, (model, ""))[0]
        for i, o in enumerate(outs):
            if not o.get("filename"):
                continue
            songs.append({
                "sid": "hist:%s:%d" % (rec.get("id", ""), i),
                "title": _rec_title(rec), "model": model, "model_name": mname,
                "created_at": rec.get("created_at", ""),
                "filename": o.get("filename", ""),
                "mode": rec.get("mode", "create"),
                "has_lyrics": bool((rec.get("lyrics") or "").strip()),
                "kind": "song",
            })
    sfx_items = []
    for b in _list_sfx_batches():
        chosen = b.get("chosen") or {}
        try:
            prompts = b.get("prompts") or []
        except Exception:
            prompts = []
        for t in b.get("tasks") or []:
            if t.get("status") != "completed" or not t.get("outputs"):
                continue
            try:
                prompt = prompts[int(t.get("prompt_index", 0))].get("raw", "音效")
            except Exception:
                prompt = "音效"
            model = t.get("model") or ""
            mname = MODEL_INFO.get(model, (model, ""))[0]
            sfx_items.append({
                "sid": "sfx:%s:%s" % (b.get("id", ""), t.get("task_id", "")),
                "title": prompt, "model": model, "model_name": mname,
                "created_at": b.get("created_at", ""),
                "filename": t["outputs"][0].get("filename", ""),
                "chosen": chosen.get(str(t.get("prompt_index"))) == t.get("task_id"),
                "batch_id": b.get("id", ""),
                "kind": "sfx",
            })
    uploads = []
    for fn in os.listdir(UPLOAD_DIR):
        if fn.endswith(".json"):
            continue
        if os.path.splitext(fn)[1].lower() not in ALLOWED_EXT:
            continue
        p = os.path.join(UPLOAD_DIR, fn)
        meta = _load_json(p + ".json", {}) or {}
        uploads.append({
            "sid": "up:" + fn, "title": meta.get("original") or fn,
            "model": "upload", "model_name": "用户上传",
            "created_at": meta.get("uploaded_at", ""),
            "size": os.path.getsize(p), "kind": "upload",
            "duration": meta.get("duration") or 0,
        })
    uploads.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return {"ok": True, "songs": songs, "sfx": sfx_items, "uploads": uploads,
            "ffmpeg": bool(ffmpeg_path())}


# ==================== 上传 ====================
def save_upload(filename, data):
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in ALLOWED_EXT:
        raise ValueError("不支持的音频格式：%s（支持 mp3 / m4a / wav / flac / ogg）" % (ext or "未知"))
    if not data:
        raise ValueError("文件为空")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("文件过大（上限 %d MB）" % (MAX_UPLOAD_BYTES // (1024 * 1024)))
    safe = _safe_name(filename, "audio" + ext)
    if not safe.lower().endswith(ext):
        safe += ext
    stored = "UP_%s_%s" % (uuid.uuid4().hex[:8], safe)
    path = os.path.join(UPLOAD_DIR, stored)
    with open(path, "wb") as f:
        f.write(data)
    info = _probe_info(path)
    meta = {"original": safe, "uploaded_at": _now(), "size": len(data),
            "duration": info.get("duration", 0)}
    _save_json(path + ".json", meta)
    return {"sid": "up:" + stored, "title": safe, "model": "upload", "model_name": "用户上传",
            "created_at": meta["uploaded_at"], "size": len(data), "duration": meta["duration"], "kind": "upload"}


# ==================== 同步歌词（LRC） ====================
LRC_VERSION = 3


def _lyrics_audio_path(rec):
    """歌曲对应的本地音频文件路径（ComfyUI output 或缓存），没有返回 None"""
    try:
        outs = rec.get("outputs") or []
        if outs:
            o = outs[0]
            p = _output_file(o.get("subfolder", ""), o.get("filename", ""))
            if p and os.path.isfile(p):
                return p
    except Exception:
        pass
    return None


def _lyrics_duration(rec):
    """歌曲真实时长：优先探测音频文件，其次创建时的 duration 参数"""
    p = _lyrics_audio_path(rec)
    if p:
        try:
            d = _f(_probe_info(p).get("duration"), 0.0)
            if d > 0.5:
                return d
        except Exception:
            pass
    return max(0.0, _f((rec.get("params") or {}).get("duration"), 0.0))


def _write_record_lrc(hid, meta, lrc_text):
    base = os.path.join(HISTORY_DIR, hid)
    lrc_path, meta_path = base + ".lrc", base + ".lrc.json"
    try:
        with open(lrc_path, "w", encoding="utf-8-sig", newline="\r\n") as f:
            f.write(lrc_text)
        _save_json(meta_path, meta)
        return True
    except Exception:
        return False


def ensure_record_lrc(rec, force=False, method=None, model_size=None):
    """确保某条历史作品有对应的 LRC 歌词文件（data/history/<id>.lrc + .lrc.json 缓存）。
    method: None/"mms" 主力：Demucs 人声分离 + MMS_FA 强制对齐（无音频则回退文本估算）；
            "vocal" 复用风格分析的 Demucs 人声分离，在人声轨上做能量对齐；
            "light" 原混音人声能量轻量对齐（最快）；
            "asr"   faster-whisper 词级时间戳（备用）；
            "asr_stem" Demucs 人声分离 + ASR 词级；
            音频对齐失败会自动降级（mms → 人声能量 → light → 文本估算）。
    返回含 lines 的完整元数据；无歌词 / 未完成 / 失败返回 None。"""
    if not isinstance(rec, dict):
        return None
    hid = str(rec.get("id") or "")
    if not re.match(r"^[A-Za-z0-9_\-]+$", hid):
        return None
    lyrics = (rec.get("lyrics") or "").strip()
    if not lyrics or rec.get("status") != "completed" or not (rec.get("outputs") or []):
        return None
    base = os.path.join(HISTORY_DIR, hid)
    lrc_path, meta_path = base + ".lrc", base + ".lrc.json"
    meta = _load_json(meta_path)
    if (not force) and meta and meta.get("version", 1) >= LRC_VERSION and os.path.isfile(lrc_path) and meta.get("lines"):
        return meta
    dur = _lyrics_duration(rec)
    title = _rec_title(rec)
    audio_path = _lyrics_audio_path(rec)
    want = method if method in align_lib.ALIGN_METHODS else align_lib.DEFAULT_METHOD
    timed = lrc_lib.timed_lines(lyrics)
    lines, source, lrc_text = None, "", ""
    align_info, warnings = {}, []
    if timed and audio_path:
        lines, source, align_info, warnings = align_lib.align_with_method(
            timed, dur, audio_path, method=want, model_size=model_size)
    if lines:
        lrc_text = lrc_lib.to_lrc(lines, title=title, artist="", length=dur)
    else:
        built = lrc_lib.build_for_song(lyrics, dur, title=title)
        if not built["lines"]:
            return None
        lines, source, lrc_text = built["lines"], built["source"], built["lrc"]
        if align_info:
            warnings.append("已按歌词段落结构与句长估算时间轴")
    if source == "mms":
        actual_method = "mms"
    elif source == "asr":
        actual_method = "asr"
    elif source == "light":
        actual_method = "vocal" if align_info.get("stem") else "light"
    else:
        actual_method = "text"
    meta = {
        "version": LRC_VERSION, "file": hid + ".lrc", "title": title, "source": source,
        "method": actual_method,
        "vocal_sep": bool(align_info.get("stem")),
        "align": align_info, "warnings": warnings,
        "duration": round(dur, 2) if dur > 0 else (lines[-1]["t"] + 3.0 if lines else 0),
        "line_count": len(lines), "generated_at": _now(), "lines": lines,
    }
    if not _write_record_lrc(hid, meta, lrc_text):
        return None
    return meta


def refine_record_lrc(rec, method="mms", model_size=None):
    """手动精修某条历史作品的 LRC（默认 mms = Demucs 人声分离 + MMS_FA；也可选 vocal / light / asr）；
    返回前端可直接刷新的结果"""
    if not isinstance(rec, dict):
        return {"ok": False, "error": "作品不存在"}
    if not (rec.get("lyrics") or "").strip():
        return {"ok": False, "error": "这首歌没有歌词"}
    if rec.get("status") != "completed" or not (rec.get("outputs") or []):
        return {"ok": False, "error": "作品尚未生成完成"}
    method = method if method in align_lib.ALIGN_METHODS else align_lib.DEFAULT_METHOD
    if method in ("asr", "asr_stem") and not align_lib.asr_available():
        return {"ok": False, "error": "本机未安装 faster-whisper，无法使用 ASR 精修（可改用 MMS_FA / 人声分离 / 轻量对齐）"}
    if method == "mms" and not align_lib.mms_available():
        return {"ok": False, "error": "本机未就绪 MMS_FA 模型权重（data/models/mms/model.pt）或 torch 环境，可改用其他对齐方式"}
    meta = ensure_record_lrc(rec, force=True, method=method, model_size=model_size)
    if not meta:
        return {"ok": False, "error": "歌词时间轴生成失败"}
    lrc_text = ""
    try:
        with open(os.path.join(HISTORY_DIR, meta["file"]), encoding="utf-8-sig") as f:
            lrc_text = f.read()
    except Exception:
        pass
    out = {
        "ok": True, "id": rec.get("id"), "source": meta.get("source"), "method": meta.get("method"),
        "vocal_sep": bool(meta.get("vocal_sep")),
        "lines": meta.get("lines") or [], "line_count": meta.get("line_count", 0),
        "lrc": lrc_text, "align": meta.get("align") or {},
        "warnings": meta.get("warnings") or [],
        "meta": {k: v for k, v in meta.items() if k != "lines"},
    }
    if method == "mms" and meta.get("source") != "mms":
        ai = (meta.get("align") or {}).get("mms") or {}
        fallback = "人声分离后能量对齐" if meta.get("vocal_sep") else "轻量能量对齐"
        out["warning"] = "MMS_FA 精修未成功，已回退为%s" % fallback + ("：" + ai["error"] if ai.get("error") else "")
    elif method in ("asr", "asr_stem") and meta.get("source") != "asr":
        ai = (meta.get("align") or {}).get("asr") or {}
        fallback = "人声分离后能量对齐" if meta.get("vocal_sep") else "音频轻量对齐"
        out["warning"] = "ASR 精修未成功，已回退为%s" % fallback + ("：" + ai["error"] if ai.get("error") else "")
    elif method in ("vocal", "asr_stem") and not meta.get("vocal_sep"):
        out["warning"] = "人声分离未成功，已改用原混音对齐"
    return out


def attach_record_lrc(rec, force=False):
    """生成/读取 LRC 并在历史记录上写入摘要字段 rec["lrc"]（不含逐句数据）"""
    meta = ensure_record_lrc(rec, force=force)
    if meta:
        rec["lrc"] = {k: v for k, v in meta.items() if k != "lines"}
    return meta


def record_lrc_text(rec):
    """返回 (meta, lrc_text)"""
    meta = attach_record_lrc(rec)
    if not meta:
        return None, ""
    text = ""
    try:
        with open(os.path.join(HISTORY_DIR, meta["file"]), encoding="utf-8-sig") as f:
            text = f.read()
    except Exception:
        pass
    return meta, text


def source_lyrics_info(sid):
    """编辑器歌词面板：按素材 sid 返回 {has_lyrics, lines, lrc, source, duration, title}"""
    src = resolve_source(sid)
    if not src:
        return {"ok": False, "error": "素材不存在或已失效", "has_lyrics": False, "lines": []}
    base = {"ok": True, "sid": sid, "title": src["title"], "has_lyrics": False,
            "lines": [], "lrc": "", "source": "", "duration": 0, "reason": ""}
    if src["origin"] != "history":
        base["reason"] = "音效与上传音频没有歌词，只有生成的歌曲带歌词"
        return base
    parts = str(sid).split(":", 2)
    hid = parts[1] if len(parts) >= 2 else ""
    rec = _load_json(os.path.join(HISTORY_DIR, hid + ".json"))
    if not rec:
        base["reason"] = "作品记录不存在"
        return base
    if not (rec.get("lyrics") or "").strip():
        base["reason"] = "这首歌没有歌词（纯器乐或未填写歌词）"
        return base
    meta = ensure_record_lrc(rec)
    if not meta:
        base["reason"] = "歌词时间轴生成失败"
        return base
    try:
        with open(os.path.join(HISTORY_DIR, meta["file"]), encoding="utf-8-sig") as f:
            text = f.read()
    except Exception:
        text = ""
    base.update({"has_lyrics": True, "lines": meta.get("lines") or [], "lrc": text,
                 "source": meta.get("source", ""), "vocal_sep": bool(meta.get("vocal_sep")),
                 "duration": meta.get("duration", 0),
                 "title": meta.get("title") or src["title"]})
    return base


def compose_project_lrc(proj, title="", artist="", length=0.0, shift=0.0):
    """按时间线把各歌曲片段里的歌词行映射到成片时间轴，合成导出用 LRC。
    只取实际发声轨道（静音 / 被独奏排除的轨道不参与）；片段裁剪范围外的句子不计入。"""
    tracks_proj = proj.get("tracks") or []
    any_solo = any(bool(t.get("solo")) and not bool(t.get("mute")) for t in tracks_proj)
    cache = {}
    clips = []
    for t in tracks_proj:
        if t.get("mute"):
            continue
        if any_solo and not t.get("solo"):
            continue
        for c in (t.get("clips") or []):
            sid = c.get("sid")
            if not sid:
                continue
            if sid not in cache:
                info = source_lyrics_info(sid)
                cache[sid] = info if info.get("has_lyrics") else None
            info = cache[sid]
            if not info:
                continue
            clips.append({"start": max(0.0, _f(c.get("start"))), "in": max(0.0, _f(c.get("in"))),
                          "dur": max(0.0, _f(c.get("dur"))), "title": info.get("title") or "",
                          "source": info.get("source", ""), "lines": info.get("lines") or []})
    out = []
    for it in clips:
        end_src = it["in"] + it["dur"]
        for ln in it["lines"]:
            lt = _f(ln.get("t"))
            if lt < it["in"] - 0.06 or lt >= end_src - 0.02:
                continue
            tt = it["start"] + max(0.0, lt - it["in"])
            out.append({"t": round(tt, 2), "text": ln.get("text", ""), "kind": ln.get("kind", "lyric"),
                        "section": ln.get("section", ""), "title": it["title"]})
    if not out:
        return None
    out.sort(key=lambda x: (x["t"], 0 if x["kind"] == "lyric" else 1))
    dedup, seen = [], set()
    for ln in out:
        key = (round(ln["t"], 1), ln["text"])
        if key in seen:
            continue
        seen.add(key)
        dedup.append(ln)
    if not dedup:
        return None
    text = lrc_lib.to_lrc(dedup, title=title, artist=artist, length=length, shift=shift)
    srcs = set(it.get("source") for it in clips)
    if srcs and srcs <= {"asr"}:
        timing = "asr"
    elif srcs & {"asr", "light"}:
        timing = "audio"
    elif srcs == {"timestamps"}:
        timing = "timestamps"
    else:
        timing = "estimated"
    return {
        "lines": dedup, "lrc": text, "count": len(dedup),
        "time_shift_sec": round(shift, 3), "timing": timing,
        "songs": sorted(set(x["title"] for x in clips if x["title"])),
    }


# ==================== 工程 ====================
def list_projects():
    d = _load_json(PROJECTS_FILE, {"projects": {}}) or {}
    items = []
    for pid, p in (d.get("projects") or {}).items():
        items.append({"id": pid, "name": p.get("name", "未命名工程"),
                      "updated_at": p.get("updated_at", ""), "title": p.get("title", "")})
    items.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
    return {"ok": True, "projects": items}


def get_project(pid):
    d = _load_json(PROJECTS_FILE, {"projects": {}}) or {}
    p = (d.get("projects") or {}).get(str(pid))
    return {"ok": bool(p), "project": p}


def save_project(body):
    pid = str(body.get("id") or "").strip() or ("prj_" + uuid.uuid4().hex[:10])
    if not re.match(r"^[A-Za-z0-9_\-]+$", pid):
        raise ValueError("非法工程 ID")
    name = _safe_name(body.get("name") or body.get("title") or "未命名工程", "未命名工程")[:60]
    data = body.get("data")
    if not isinstance(data, dict):
        raise ValueError("缺少工程数据")
    with LOCK:
        d = _load_json(PROJECTS_FILE, {"projects": {}}) or {}
        d.setdefault("projects", {})
        rec = {"id": pid, "name": name, "title": data.get("title", ""), "updated_at": _now(), "data": data}
        d["projects"][pid] = rec
        _save_json(PROJECTS_FILE, d)
    return {"ok": True, "id": pid, "updated_at": rec["updated_at"], "name": name}


def delete_project(pid):
    with LOCK:
        d = _load_json(PROJECTS_FILE, {"projects": {}}) or {}
        if (d.get("projects") or {}).pop(str(pid), None) is not None:
            _save_json(PROJECTS_FILE, d)
    return {"ok": True}


# ==================== 显式标识：节奏提示音 ====================
def ensure_label_cue():
    """生成 0.8 秒双音节奏提示音（660Hz / 880Hz 四声，依次衰减），作为音频显式标识"""
    path = os.path.join(ASSET_DIR, "label_cue.wav")
    if os.path.isfile(path):
        return path
    sr = 44100
    tones = [(660.0, 0.16), (880.0, 0.16), (660.0, 0.16), (880.0, 0.20)]
    gap = 0.03
    frames = []
    for freq, dur in tones:
        n = int(sr * dur)
        atk = int(sr * 0.008)
        rel = int(sr * 0.05)
        for i in range(n):
            env = 1.0
            if i < atk:
                env = i / float(atk)
            elif i > n - rel:
                env = (n - i) / float(rel)
            env *= math.exp(-2.2 * i / float(n))  # 轻微衰减，听感更像提示音
            s = 0.42 * env * math.sin(2.0 * math.pi * freq * i / sr)
            frames.append(s)
        frames.extend([0.0] * int(sr * gap))
    tmp = path + ".tmp"
    with wave.open(tmp, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        buf = bytearray()
        for s in frames:
            v = int(_clamp(s, -1.0, 1.0) * 32767)
            buf += struct.pack("<hh", v, v)
        w.writeframes(bytes(buf))
    os.replace(tmp, path)
    return path


# ==================== 隐式标识：GB 45438-2025 ====================
AIGC_PRODUCER = "MusicStudio-Local"  # <= 32 chars


def build_aigc(export_id):
    """GB 45438-2025 附录 E 定义的内层字段（也是写入 TXXX[AIGC] / RIFF AIGC 子块的值）"""
    inner = {
        "Label": "1",  # 1 = 确定为人工智能生成合成内容
        "ContentProducer": AIGC_PRODUCER,
        "ProduceID": export_id,
        "ReservedCode1": "",
        "ContentPropagator": AIGC_PRODUCER,
        "PropagateID": export_id,
        "ReservedCode2": "",
    }
    return inner


def wav_insert_aigc_chunk(path, value):
    """在 WAV 的 RIFF 中插入 ID 为 AIGC 的 Subchunk（紧跟 fmt 块后），并修正 RIFF 长度"""
    with open(path, "rb") as f:
        data = f.read()
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("不是合法的 WAV 文件")
    payload = value.encode("utf-8")
    pad = b"\x00" if (len(payload) & 1) else b""
    chunk = b"AIGC" + struct.pack("<I", len(payload)) + payload + pad
    body = data[12:]
    out = bytearray(b"RIFF\x00\x00\x00\x00WAVE")
    pos = 0
    inserted = False
    while pos + 8 <= len(body):
        cid = body[pos:pos + 4]
        size = struct.unpack("<I", body[pos + 4:pos + 8])[0]
        full = 8 + size + (size & 1)
        seg = body[pos:pos + full]
        if cid != b"AIGC":  # 去掉旧的 AIGC 块，避免重复
            out += seg
            if cid == b"fmt " and not inserted:
                out += chunk
                inserted = True
        pos += full
    if not inserted:
        out += chunk
    struct.pack_into("<I", out, 4, len(out) - 8)
    with open(path, "wb") as f:
        f.write(bytes(out))


def read_wav_aigc_chunk(path):
    try:
        with open(path, "rb") as f:
            data = f.read()
        pos = 12
        while pos + 8 <= len(data):
            cid = data[pos:pos + 4]
            size = struct.unpack("<I", data[pos + 4:pos + 8])[0]
            if cid == b"AIGC":
                return data[pos + 8:pos + 8 + size].decode("utf-8", "ignore")
            pos += 8 + size + (size & 1)
    except Exception:
        pass
    return None


# ==================== 响度 ====================
def _measure_loudness_ff(ffm, path, target_i, tp):
    code, out, err = _run([ffm, "-hide_banner", "-nostdin", "-i", path, "-af",
                           "loudnorm=I=%s:TP=%s:LRA=11:print_format=json" % (target_i, tp),
                           "-f", "null", "-"], timeout=300)
    m = re.search(r"\{\s*\"input_i\".*?\}", err, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None


def _measure_ebur128(ffm, path):
    code, out, err = _run([ffm, "-hide_banner", "-nostdin", "-i", path, "-af", "ebur128=peak=true", "-f", "null", "-"], timeout=300)
    res = {}
    try:
        tail = err[err.rfind("Summary:"):]
        mi = re.search(r"I:\s*(-?[\d.]+)\s*LUFS", tail)
        mlra = re.search(r"LRA:\s*(-?[\d.]+)\s*LU", tail)
        mp = re.search(r"Peak:\s*(-?[\d.]+)\s*dBFS", tail)
        if mi:
            res["lufs"] = float(mi.group(1))
        if mlra:
            res["lra"] = float(mlra.group(1))
        if mp:
            res["true_peak_db"] = float(mp.group(1))
    except Exception:
        pass
    return res


# ==================== 合规导出 ====================
FORMAT_LABEL = {"mp3": "MP3 320kbps", "wav16": "WAV 16-bit PCM", "wav24": "WAV 24-bit PCM", "flac": "FLAC 无损"}
AIGC_LOCATION = {
    "mp3": "ID3v2 TXXX 帧（Description=AIGC）",
    "flac": "VORBIS_COMMENT 块（key=AIGC）",
    "wav16": "RIFF AIGC 子块（Subchunk ID=AIGC）",
    "wav24": "RIFF AIGC 子块（Subchunk ID=AIGC）",
}


def _build_mix(ffm, tracks_proj, master, cue_dur, tmp_mix, workdir):
    """构建并执行 ffmpeg 混音命令，输出 48k 立体声 float WAV"""
    any_solo = any(t.get("solo") and not t.get("mute") for t in tracks_proj)
    inputs = []
    fparts = []
    streams = []  # 最终送入 master amix 的流标签
    idx = 0
    clip_count = 0
    total_end = 0.0
    cue_delay_ms = int(round(cue_dur * 1000.0))

    if cue_dur > 0.001:
        cue_path = ensure_label_cue()
        inputs += ["-i", cue_path]
        fparts.append("[%d:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,volume=0.9[cue]" % idx)
        streams.append("[cue]")
        idx += 1

    track_streams = []
    for t in tracks_proj:
        if t.get("mute"):
            continue
        if any_solo and not t.get("solo"):
            continue
        t_streams = []
        for c in (t.get("clips") or []):
            src = resolve_source(c.get("sid"))
            if not src:
                raise ValueError("素材不存在或已失效：%s" % c.get("sid"))
            start = max(0.0, _f(c.get("start"), 0.0))
            cin = max(0.0, _f(c.get("in"), 0.0))
            dur = _f(c.get("dur"), 0.0)
            if dur < 0.02:
                continue
            dur = min(dur, 7200.0)
            clip_count += 1
            if clip_count > 300:
                raise ValueError("片段数量过多（上限 300 个），请先合并或删减")
            gain = _clamp(_f(c.get("gain"), 1.0), 0.0, 8.0)
            fi = _clamp(_f(c.get("fadeIn"), 0.0), 0.0, dur)
            fo = _clamp(_f(c.get("fadeOut"), 0.0), 0.0, dur)
            inputs += ["-ss", "%.4f" % cin, "-t", "%.4f" % dur, "-i", src["path"]]
            chain = ["[%d:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo" % idx,
                     "atrim=end=%.4f" % dur, "asetpts=PTS-STARTPTS"]
            if abs(gain - 1.0) > 1e-4:
                chain.append("volume=%.5f" % gain)
            if fi > 0.002:
                chain.append("afade=t=in:st=0:d=%.4f" % fi)
            if fo > 0.002:
                chain.append("afade=t=out:st=%.4f:d=%.4f" % (max(0.0, dur - fo), fo))
            delay_ms = int(round((start + cue_dur) * 1000.0))
            if delay_ms > 0:
                chain.append("adelay=%d:all=1" % delay_ms)
            lbl = "c%d" % clip_count
            fparts.append(",".join(chain) + "[" + lbl + "]")
            t_streams.append("[" + lbl + "]")
            total_end = max(total_end, start + dur)
            idx += 1
        if not t_streams:
            continue
        tvol = _clamp(_f(t.get("volume"), 1.0), 0.0, 8.0)
        pan = _clamp(_f(t.get("pan"), 0.0), -1.0, 1.0)
        tchain = []
        if len(t_streams) > 1:
            tchain.append("".join(t_streams) + "amix=inputs=%d:normalize=0:duration=longest:dropout_transition=0" % len(t_streams))
        else:
            tchain.append(t_streams[0] + "anull")
        if abs(tvol - 1.0) > 1e-4:
            tchain.append("volume=%.5f" % tvol)
        if abs(pan) > 0.01:
            lg = 1.0 - pan if pan > 0 else 1.0
            rg = 1.0 + pan if pan < 0 else 1.0
            tchain.append("pan=stereo|c0=%.4f*c0|c1=%.4f*c1" % (lg, rg))
        tlbl = "t%d" % (len(track_streams) + len(streams))
        fparts.append(",".join(tchain) + "[" + tlbl + "]")
        track_streams.append("[" + tlbl + "]")

    all_streams = streams + track_streams
    if not track_streams:
        raise ValueError("没有可导出的片段：请先添加片段，并确认没有全部静音")
    if len(all_streams) > 1:
        mchain = "".join(all_streams) + "amix=inputs=%d:normalize=0:duration=longest:dropout_transition=0" % len(all_streams)
    else:
        mchain = all_streams[0] + "anull"
    if abs(master - 1.0) > 1e-4:
        mchain += ",volume=%.5f" % master
    fparts.append(mchain + "[mix]")

    filter_file = os.path.join(workdir, "mix.grf")
    with open(filter_file, "w", encoding="utf-8") as f:
        f.write(";\n".join(fparts))
    cmd = [ffm, "-hide_banner", "-nostdin", "-y", "-loglevel", "error"] + inputs + [
        "-filter_complex_script", filter_file, "-map", "[mix]",
        "-c:a", "pcm_f32le", "-ar", "48000", "-ac", "2", tmp_mix]
    code, out, err = _run(cmd, timeout=600)
    if code != 0 or not os.path.isfile(tmp_mix):
        raise RuntimeError("混音失败：%s" % (err.strip()[-500:] or ("ffmpeg 退出码 %d" % code)))
    return {"clip_count": clip_count, "timeline_duration": total_end, "cue_duration": cue_dur,
            "total_duration": total_end + cue_dur}


def export_project(body):
    ffm = ffmpeg_path()
    if not ffm:
        raise ValueError("未找到 ffmpeg，无法导出混音（请确认已安装 ffmpeg 并加入 PATH）")
    proj = body.get("project") or {}
    opts = body.get("options") or {}
    tracks_proj = proj.get("tracks") or []
    if not isinstance(tracks_proj, list):
        raise ValueError("工程数据格式不正确")

    fmt = str(opts.get("format") or "mp3").lower()
    if fmt not in FORMAT_LABEL:
        fmt = "mp3"
    sr = int(_f(opts.get("sample_rate"), 48000))
    if sr not in (44100, 48000):
        sr = 48000
    normalize = bool(opts.get("normalize", True))
    target_lufs = _clamp(_f(opts.get("target_lufs"), -14.0), -30.0, -6.0)
    tp = -1.0
    explicit_cue = bool(opts.get("explicit_cue", True))
    embed_aigc = bool(opts.get("embed_aigc", True))
    include_lrc = bool(opts.get("include_lrc", True))
    master = _clamp(_f(proj.get("master"), 1.0), 0.0, 4.0)
    title = re.sub(r"\s+", " ", str(opts.get("title") or proj.get("title") or "").strip())[:80] or "未命名作品"
    artist = re.sub(r"\s+", " ", str(opts.get("artist") or proj.get("artist") or "").strip())[:80]

    export_id = "ms" + datetime.now().strftime("%Y%m%d%H%M%S") + uuid.uuid4().hex[:6]  # 22 chars
    edir = os.path.join(EXPORT_DIR, export_id)
    os.makedirs(edir, exist_ok=True)
    workdir = os.path.join(edir, "_work")
    os.makedirs(workdir, exist_ok=True)
    tmp_mix = os.path.join(workdir, "mix_f32.wav")
    try:
        # ---------- 1. 混音 ----------
        if explicit_cue:
            cue_path = ensure_label_cue()
            cue_dur = _wav_duration(cue_path)
        else:
            cue_dur = 0.0
        mix = _build_mix(ffm, tracks_proj, master, cue_dur, tmp_mix, workdir)

        # ---------- 2. 响度处理 + 编码 ----------
        af = []
        loud = {"normalized": False}
        if normalize:
            meas = _measure_loudness_ff(ffm, tmp_mix, target_lufs, tp)
            try:
                in_i = float(meas.get("input_i")) if meas else None
            except Exception:
                in_i = None
            if meas and in_i is not None and in_i > -70 and math.isfinite(in_i):
                af.append(
                    "loudnorm=I=%s:TP=%s:LRA=11:measured_I=%s:measured_LRA=%s:measured_TP=%s:measured_thresh=%s:offset=%s:linear=true"
                    % (target_lufs, tp, meas["input_i"], meas["input_lra"], meas["input_tp"], meas["input_thresh"], meas["target_offset"]))
                loud = {"normalized": True, "target_lufs": target_lufs, "target_true_peak_db": tp,
                        "pre_lufs": in_i}
            else:
                af.append("alimiter=limit=0.891:level=0")  # 静音/过小声时跳过归一化，仅防削波
        else:
            af.append("alimiter=limit=0.891:level=0")
        af.append("aresample=%d" % sr)

        ext = {"mp3": ".mp3", "flac": ".flac", "wav16": ".wav", "wav24": ".wav"}[fmt]
        file_title = _safe_name(title, "作品")[:40]
        audio_name = file_title + ext
        out_path = os.path.join(edir, audio_name)

        aigc_inner = build_aigc(export_id)
        aigc_json = json.dumps(aigc_inner, ensure_ascii=False, separators=(",", ":"))

        cmd = [ffm, "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-i", tmp_mix, "-af", ",".join(af)]
        if fmt == "mp3":
            cmd += ["-c:a", "libmp3lame", "-b:a", "320k", "-ar", str(sr), "-id3v2_version", "3"]
        elif fmt == "flac":
            cmd += ["-c:a", "flac", "-compression_level", "8", "-ar", str(sr)]
        elif fmt == "wav16":
            cmd += ["-c:a", "pcm_s16le", "-ar", str(sr)]
        else:
            cmd += ["-c:a", "pcm_s24le", "-ar", str(sr)]
        cmd += ["-metadata", "title=" + title]
        if artist:
            cmd += ["-metadata", "artist=" + artist]
        cmd += ["-metadata", "album=AI 生成作品（韵律工坊）",
                "-metadata", "date=" + datetime.now().strftime("%Y-%m-%d"),
                "-metadata", "genre=AI Generated",
                "-metadata", "comment=AI生成合成内容｜由韵律工坊 MusicStudio 本地多轨混音导出",
                "-metadata", "encoder=MusicStudio/1.0 (ffmpeg)"]
        if embed_aigc:
            cmd += ["-metadata", "AIGC=" + aigc_json]
        cmd += [out_path]
        code, out, err = _run(cmd, timeout=600)
        if code != 0 or not os.path.isfile(out_path):
            raise RuntimeError("编码失败：%s" % (err.strip()[-500:] or ("ffmpeg 退出码 %d" % code)))

        if fmt in ("wav16", "wav24") and embed_aigc:
            wav_insert_aigc_chunk(out_path, aigc_json)

        # ---------- 3. 回读校验 ----------
        info = _probe_info(out_path)
        verified = None
        if embed_aigc:
            if fmt in ("wav16", "wav24"):
                got = read_wav_aigc_chunk(out_path)
            else:
                got = (info.get("tags") or {}).get("AIGC")
            verified = bool(got and got == aigc_json)
        ebu = _measure_ebur128(ffm, out_path)
        if loud.get("normalized"):
            loud["out_lufs"] = ebu.get("lufs")
            loud["out_true_peak_db"] = ebu.get("true_peak_db")
            loud["out_lra"] = ebu.get("lra")
        sha = _sha256(out_path)
        size = os.path.getsize(out_path)
        exported_at = _now()

        # ---------- 4. 清单 ----------
        src_cache = {}
        manifest_tracks = []
        for ti, t in enumerate(tracks_proj):
            mclips = []
            for c in (t.get("clips") or []):
                src = src_cache.get(c.get("sid"))
                if src is None:
                    src = resolve_source(c.get("sid")) or {"title": "（素材缺失）", "origin": "unknown", "model": "", "model_name": "", "license": ""}
                    src_cache[c.get("sid")] = src
                mclips.append({
                    "source": c.get("sid"), "title": src["title"],
                    "start": round(_f(c.get("start")), 3), "in": round(_f(c.get("in")), 3),
                    "duration": round(_f(c.get("dur")), 3),
                    "gain_db": round(_db(_f(c.get("gain"), 1.0)), 2),
                    "fade_in": round(_f(c.get("fadeIn")), 3), "fade_out": round(_f(c.get("fadeOut")), 3),
                })
            manifest_tracks.append({
                "index": ti + 1, "name": t.get("name") or ("轨道 %d" % (ti + 1)),
                "volume_db": round(_db(_f(t.get("volume"), 1.0)), 2),
                "pan": round(_clamp(_f(t.get("pan"), 0.0), -1.0, 1.0), 3),
                "muted": bool(t.get("mute")), "solo": bool(t.get("solo")),
                "clips": mclips,
            })
        sources = []
        seen = set()
        for c in [c for t in tracks_proj for c in (t.get("clips") or [])]:
            sid = c.get("sid")
            if sid in seen:
                continue
            seen.add(sid)
            src = src_cache.get(sid) or resolve_source(sid)
            if not src:
                continue
            sources.append({"sid": sid, "title": src["title"], "origin": src["origin"],
                            "origin_label": ORIGIN_LABEL.get(src["origin"], src["origin"]),
                            "model": src.get("model", ""), "model_name": src.get("model_name", ""),
                            "source_file": src.get("filename", ""),
                            "license_note": src.get("license_note") or src.get("license", "")})

        manifest = {
            "schema": "music-studio.export/1",
            "export_id": export_id,
            "exported_at": exported_at,
            "app": "韵律工坊 MusicStudio（本地）",
            "title": title,
            "artist": artist,
            "ai_generated": True,
            "audio": {
                "file": audio_name, "format": fmt, "format_label": FORMAT_LABEL[fmt],
                "codec": info.get("codec", ""), "sample_rate": info.get("sample_rate", sr),
                "channels": info.get("channels", 2),
                "duration": round(info.get("duration", mix["total_duration"]), 3),
                "size_bytes": size, "sha256": sha,
            },
            "explicit_label": {
                "present": bool(explicit_cue),
                "type": "rhythm_cue" if explicit_cue else "interface_notice",
                "description": ("音频开头 %.2f 秒为「AI 生成」双音节奏提示音（660Hz/880Hz 四声节奏）" % cue_dur) if explicit_cue else "未在音频内添加提示音，仅在导出界面与说明文件中标注",
                "offset_sec": 0.0, "duration_sec": round(cue_dur, 3),
            },
            "implicit_label": {
                "present": bool(embed_aigc),
                "standard": "GB 45438-2025 附录E / TC260《人工智能生成合成内容标识方法 文件元数据隐式标识 音频文件》",
                "field": "AIGC",
                "location": AIGC_LOCATION[fmt],
                "value": aigc_inner if embed_aigc else None,
                "verified": bool(verified),
            },
            "loudness": loud,
            "master_gain_db": round(_db(master), 2),
            "tracks": manifest_tracks,
            "sources": sources,
            "disclosure": "本音频含有人工智能生成合成内容（AI 生成音乐/音效），并经本地多轨混音导出。",
            "export_options": {
                "format": fmt, "sample_rate": sr, "normalize": bool(normalize),
                "target_lufs": target_lufs if normalize else None,
                "explicit_cue": bool(explicit_cue), "embed_aigc": bool(embed_aigc),
            },
        }

        # ---------- 3.5 同步歌词（LRC） ----------
        lrc_name = file_title + ".lrc"
        lrc_path = os.path.join(edir, lrc_name)
        lrc_written = False
        if include_lrc:
            try:
                composed = compose_project_lrc(proj, title=title, artist=artist,
                                               length=manifest["audio"]["duration"], shift=cue_dur)
            except Exception as e:
                composed = None
                manifest["lyrics"] = {"included": False, "reason": "生成 LRC 失败：%s" % e}
            if composed:
                with open(lrc_path, "w", encoding="utf-8-sig", newline="\r\n") as f:
                    f.write(composed["lrc"])
                lrc_written = True
                manifest["lyrics"] = {
                    "included": True, "file": lrc_name, "format": "LRC", "line_count": composed["count"],
                    "time_shift_sec": round(cue_dur, 3),
                    "timing": composed.get("timing", "estimated"),
                    "songs": composed["songs"],
                    "note": ("%s；并与时间线片段位置对齐；片头显式提示音 %.2fs 偏移已计入"
                             % (_LYRIC_TIMING_NOTE.get(composed.get("timing"), _LYRIC_TIMING_NOTE["estimated"]), cue_dur))
                            if cue_dur > 0 else
                            ("%s；并与时间线片段位置对齐"
                             % _LYRIC_TIMING_NOTE.get(composed.get("timing"), _LYRIC_TIMING_NOTE["estimated"])),
                }
            elif "lyrics" not in manifest:
                manifest["lyrics"] = {"included": False, "reason": "时间线上没有带歌词的歌曲片段"}
        else:
            manifest["lyrics"] = {"included": False, "reason": "未勾选附带同步歌词（LRC）"}

        txt = _compliance_text(manifest, cue_dur)
        manifest_path = os.path.join(edir, "manifest.json")
        txt_path = os.path.join(edir, "合规说明.txt")
        proj_path = os.path.join(edir, "project.msproj.json")
        _save_json(manifest_path, manifest)
        with open(txt_path, "w", encoding="utf-8-sig", newline="\r\n") as f:
            f.write(txt)
        _save_json(proj_path, {"schema": "music-studio.project/1", "export_id": export_id,
                               "saved_at": exported_at, "project": proj})

        zip_name = file_title + "_合规导出.zip"
        zip_path = os.path.join(edir, zip_name)
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            z.write(out_path, audio_name)
            if lrc_written:
                z.write(lrc_path, lrc_name)
            z.write(txt_path, "合规说明.txt")
            z.write(manifest_path, "manifest.json")
            z.write(proj_path, file_title + ".msproj.json")
            z.writestr("README.txt",
                       "解压后：\n"
                       "  %s            混音成品（含 AI 生成标识）\n"
                       "%s"
                       "  合规说明.txt      显式/隐式标识与素材许可说明\n"
                       "  manifest.json     机器可读的导出清单（含 AIGC 字段、响度、SHA-256）\n"
                       "  %s.msproj.json  可重新导入韵律工坊「混音编辑」继续编辑的工程文件\n" % (
                           audio_name,
                           ("  %s            同步歌词（LRC，含时间戳，时间轴已对齐成片）\n" % lrc_name) if lrc_written else "",
                           file_title))

        meta = {
            "id": export_id, "exported_at": exported_at, "title": title, "artist": artist,
            "format": fmt, "format_label": FORMAT_LABEL[fmt], "sample_rate": sr,
            "duration": manifest["audio"]["duration"], "size_bytes": size, "sha256": sha,
            "normalize": bool(normalize), "target_lufs": target_lufs if normalize else None,
            "out_lufs": ebu.get("lufs"), "explicit_cue": bool(explicit_cue), "embed_aigc": bool(embed_aigc),
            "aigc_verified": verified,
            "files": dict({"audio": audio_name, "manifest": "manifest.json",
                           "txt": "合规说明.txt", "project": "project.msproj.json"},
                          **({"lrc": lrc_name} if lrc_written else {}), zip=zip_name),
            "zip_size": os.path.getsize(zip_path),
            "has_lrc": lrc_written,
        }
        _save_json(os.path.join(edir, "meta.json"), meta)
        return {"ok": True, "export": _export_view(meta, manifest)}
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _export_view(meta, manifest=None):
    eid = meta["id"]
    base = "/api/editor/export/download?id=%s&file=" % eid
    v = dict(meta)
    keys = ["zip", "audio", "manifest", "txt", "project"]
    if (meta.get("files") or {}).get("lrc"):
        keys.append("lrc")
    v["downloads"] = {k: base + k for k in keys}
    if manifest:
        v["manifest"] = manifest
    return v


def _compliance_text(m, cue_dur):
    a = m["audio"]
    l = m["loudness"]
    el = m["explicit_label"]
    il = m["implicit_label"]
    lines = []
    A = lines.append
    A("《人工智能生成合成内容标识与合规导出说明》")
    A("=" * 52)
    A("作品名称：%s" % m["title"])
    if m.get("artist"):
        A("署名/作者：%s" % m["artist"])
    A("导出时间：%s" % m["exported_at"])
    A("导出编号（ProduceID）：%s" % m["export_id"])
    A("导出工具：%s" % m["app"])
    A("")
    A("一、内容属性声明")
    A("-" * 52)
    A("本音频文件含有人工智能生成合成内容（AI 生成音乐 / 音效，并经本地多轨混音导出）。")
    A("依据《人工智能生成合成内容标识办法》（2025 年 9 月 1 日起施行）及")
    A("GB 45438-2025《网络安全技术 人工智能生成合成内容标识方法》，导出时添加如下标识：")
    A("")
    A("二、显式标识（可被用户明显感知）")
    A("-" * 52)
    if el["present"]:
        A("已添加：音频开头 0.00 - %.2f 秒为「AI 生成」双音节奏提示音" % cue_dur)
        A("（660Hz / 880Hz 四声节奏，符合「在音频起始位置添加音频节奏提示」的要求）。")
        A("提示音之后为作品正文；作品正文总时长约 %.2f 秒。" % (a["duration"] - cue_dur))
    else:
        A("未在音频内添加提示音：本次导出未勾选显式标识（节奏提示音）。")
        A("请注意：对外发布 AI 生成音频时，应确保在音频起始/末尾/中间适当位置添加语音或音频节奏提示，")
        A("或在发布界面的交互场景中添加显著的提示标识。")
    A("")
    A("三、隐式标识（文件元数据）")
    A("-" * 52)
    if il["present"]:
        A("已写入：字段名 AIGC（GB 45438-2025 附录 E 规定的 JSON 格式）")
        A("写入位置：%s" % il["location"])
        A("字段值（内层）：%s" % json.dumps(il["value"], ensure_ascii=False, separators=(",", ":")))
        A("回读校验：%s" % ("通过（ffprobe / RIFF 解析回读值与写入值一致）" if il["verified"] else "未通过，请检查文件"))
        A("各字段含义：Label=1 表示确定为人工智能生成合成内容；ContentProducer=生成合成服务提供者标识；")
        A("ProduceID=内容制作编号；ContentPropagator / PropagateID 在首次写入时与制作方一致。")
    else:
        A("未写入：本次导出未勾选隐式标识（AIGC 元数据）。建议勾选后重新导出，以便平台核验。")
    A("")
    A("四、音频参数")
    A("-" * 52)
    A("音频文件：%s" % a["file"])
    A("格式：%s（编码 %s）｜采样率 %d Hz｜声道 %d" % (a["format_label"], a["codec"], a["sample_rate"], a["channels"]))
    A("时长：%.2f 秒｜文件大小：%.2f MB" % (a["duration"], a["size_bytes"] / 1048576.0))
    A("响度归一化：%s" % (("目标 %.1f LUFS / 真峰值上限 %.1f dBTP；实测 %.1f LUFS / %.1f dBTP（LRA %.1f LU）" % (
        l.get("target_lufs", -14), l.get("target_true_peak_db", -1.0), l.get("out_lufs", 0) or 0,
        l.get("out_true_peak_db", 0) or 0, l.get("out_lra", 0) or 0)) if l.get("normalized") else "未启用（仅防削波限幅，峰值上限 -1.0 dBFS）"))
    A("主音量：%+.1f dB" % m.get("master_gain_db", 0.0))
    A("SHA-256：%s" % a["sha256"])
    A("")
    A("五、轨道与片段")
    A("-" * 52)
    for t in m["tracks"]:
        state = "（静音，不参与混音）" if t["muted"] else ""
        A("· 轨道 %d「%s」%s  音量 %+.1f dB｜声像 %+.2f" % (t["index"], t["name"], state, t["volume_db"], t["pan"]))
        for c in t["clips"]:
            A("    - 「%s」起 %.2fs｜素材内偏移 %.2fs｜时长 %.2fs｜增益 %+.1f dB｜淡入 %.2fs｜淡出 %.2fs"
              % (c["title"], c["start"], c["in"], c["duration"], c["gain_db"], c["fade_in"], c["fade_out"]))
    A("")
    A("六、同步歌词（LRC）")
    A("-" * 52)
    ly = m.get("lyrics") or {}
    if ly.get("included"):
        A("已附带同步歌词文件：%s（共 %d 句）" % (ly.get("file", ""), ly.get("line_count", 0)))
        A("时间轴：%s，并映射到成片时间线（片段起点 / 裁剪入点 / 显式提示音偏移均已计入），"
          % _LYRIC_TIMING_NOTE.get(ly.get("timing"), _LYRIC_TIMING_NOTE["estimated"]))
        A("并非模型输出的逐字/逐句精确对齐；如需精确歌词时间可在播放器中手动微调。")
        if ly.get("songs"):
            A("包含歌曲：%s" % "、".join(ly["songs"]))
    else:
        A("未附带同步歌词：%s" % (ly.get("reason") or "时间线上没有带歌词的歌曲片段"))
    A("")
    A("七、素材来源与许可提示")
    A("-" * 52)
    if not m["sources"]:
        A("（无）")
    for i, s in enumerate(m["sources"], 1):
        A("%d. 「%s」 来源：%s｜模型：%s｜源文件：%s" % (i, s["title"], s["origin_label"], s["model_name"] or "-", s["source_file"] or "-"))
        A("   许可提示：%s" % s["license_note"])
    A("")
    A("八、使用提示与责任")
    A("-" * 52)
    A("1. 任何组织和个人不得恶意删除、篡改、伪造、隐匿本文件所含的生成合成内容标识。")
    A("2. 在网络平台发布本音频时，请主动声明为 AI 生成内容，并使用平台提供的标识功能。")
    A("3. 生成式模型输出可能涉及第三方权利；商用前请核对所涉模型的许可条款与适用范围。")
    A("4. 用户上传的音频素材须确保拥有合法权利；由此产生的责任由上传者承担。")
    A("5. 本说明随导出文件自动生成，是技术性合规辅助材料，不构成法律意见。")
    return "\r\n".join(lines) + "\r\n"


# ==================== 导出记录 ====================
def list_exports():
    items = []
    try:
        for eid in os.listdir(EXPORT_DIR):
            meta = _load_json(os.path.join(EXPORT_DIR, eid, "meta.json"))
            if meta:
                v = _export_view(meta)
                items.append(v)
    except Exception:
        pass
    items.sort(key=lambda x: x.get("exported_at", ""), reverse=True)
    return {"ok": True, "exports": items}


def get_export(eid):
    if not re.match(r"^[A-Za-z0-9_\-]+$", str(eid or "")):
        return None
    d = os.path.join(EXPORT_DIR, eid)
    meta = _load_json(os.path.join(d, "meta.json"))
    if not meta:
        return None
    return meta


def export_file_path(eid, file_key):
    meta = get_export(eid)
    if not meta:
        return None, None
    fn = (meta.get("files") or {}).get(file_key)
    if not fn:
        return None, None
    d = os.path.abspath(os.path.join(EXPORT_DIR, eid))
    p = os.path.abspath(os.path.join(d, fn))
    if not p.startswith(d + os.sep) or not os.path.isfile(p):
        return None, None
    return p, fn


def delete_export(eid):
    if re.match(r"^[A-Za-z0-9_\-]+$", str(eid or "")):
        d = os.path.join(EXPORT_DIR, eid)
        if os.path.isdir(d):
            shutil.rmtree(d, ignore_errors=True)
    return {"ok": True}


if __name__ == "__main__":
    # 自检：python editor.py
    print("ffmpeg:", ffmpeg_path())
    print("ffprobe:", ffprobe_path())
    lib = library()
    print("library:", len(lib["songs"]), "songs,", len(lib["sfx"]), "sfx,", len(lib["uploads"]), "uploads")
    cue = ensure_label_cue()
    print("cue:", cue, _wav_duration(cue))
