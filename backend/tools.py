# -*- coding: utf-8 -*-
"""
音频工具箱后端（本地处理）
  1. m4a / mp4 / aac / wav / flac / ogg → MP3（ffmpeg libmp3lame，可选 128/192/256/320k）
  2. 独立 LRC 工具：上传 mp3/m4a 等音频 + 粘贴 txt 歌词（自动过滤 [Verse] 段落标记与（说明）提示行），
     复用 align.py 的时间轴对齐（默认 mms：Demucs 人声分离 + MMS_FA 强制对齐；可选 vocal / light / asr），生成并下载 .lrc
"""

import os
import re
import time
import shutil
import uuid
import subprocess
import threading
from datetime import datetime

import editor as _editor
import lrc as lrc_lib
import align as align_lib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS_DIR = os.path.join(ROOT, "data", "tools")
MP3_DIR = os.path.join(TOOLS_DIR, "mp3")
LRC_DIR = os.path.join(TOOLS_DIR, "lrc")
TMP_DIR = os.path.join(TOOLS_DIR, "tmp")

MAX_UPLOAD_BYTES = 200 * 1024 * 1024
CONVERT_EXT = {".m4a", ".mp4", ".aac", ".mp3", ".wav", ".flac", ".ogg", ".opus"}
LRC_EXT = {".mp3", ".m4a", ".wav", ".flac", ".ogg", ".aac", ".opus"}
BITRATES = (128, 192, 256, 320)
_MP3_ID_RE = re.compile(r"^mp3_\d{8}_\d{6}_[0-9a-f]{6}$")
_LRC_ID_RE = re.compile(r"^lrc_\d{8}_\d{6}_[0-9a-f]{6}$")
_LOCK = threading.Lock()


def _now():
    return datetime.now().isoformat(timespec="seconds")


def _safe_base(name, fallback="audio"):
    base = os.path.splitext(os.path.basename(str(name or "")))[0]
    base = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", base).strip(" .")
    return (base[:80] or fallback)


def _probe_duration(path):
    try:
        return round(float(_editor._probe_info(path).get("duration") or 0.0), 2)
    except Exception:
        return 0.0


# ==================== 1) 转 MP3 ====================
def _cleanup_mp3(keep=40):
    try:
        files = [f for f in os.listdir(MP3_DIR) if f.endswith(".mp3")]
        files.sort(key=lambda f: os.path.getmtime(os.path.join(MP3_DIR, f)), reverse=True)
        for f in files[keep:]:
            cid = f[:-4]
            for p in (os.path.join(MP3_DIR, f), os.path.join(MP3_DIR, cid + ".json")):
                try:
                    os.remove(p)
                except Exception:
                    pass
    except Exception:
        pass


def convert_to_mp3(filename, data, bitrate=320):
    """任意常见音频 → MP3（libmp3lame CBR），返回结果项（含下载 URL）"""
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in CONVERT_EXT:
        raise ValueError("仅支持 m4a / mp4 / aac / mp3 / wav / flac / ogg 音频")
    if not data:
        raise ValueError("上传文件为空")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("文件过大（上限 %d MB）" % (MAX_UPLOAD_BYTES // (1024 * 1024)))
    try:
        br = int(bitrate)
    except Exception:
        br = 320
    if br not in BITRATES:
        br = min(BITRATES, key=lambda x: abs(x - br))
    os.makedirs(MP3_DIR, exist_ok=True)
    os.makedirs(TMP_DIR, exist_ok=True)
    cid = "mp3_" + datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    src = os.path.join(TMP_DIR, cid + ext)
    out = os.path.join(MP3_DIR, cid + ".mp3")
    base = _safe_base(filename)
    with open(src, "wb") as f:
        f.write(data)
    try:
        cmd = [_editor.ffmpeg_path(), "-v", "error", "-y", "-i", src, "-vn",
               "-map_metadata", "-1", "-c:a", "libmp3lame", "-b:a", "%dk" % br,
               "-ar", "44100", "-id3v2_version", "3", "-metadata", "title=" + base, out]
        try:
            p = subprocess.run(cmd, capture_output=True, timeout=600)
        except subprocess.TimeoutExpired:
            raise RuntimeError("转换超时（文件较长或音频编码损坏）")
        if p.returncode != 0 or not os.path.isfile(out) or os.path.getsize(out) <= 0:
            err = (p.stderr or b"").decode("utf-8", "ignore").strip()[-300:] or ("ffmpeg 退出码 %s" % p.returncode)
            raise RuntimeError("转换失败：%s" % err)
    except Exception:
        try:
            if os.path.exists(out):
                os.remove(out)
        except Exception:
            pass
        raise
    finally:
        try:
            os.remove(src)
        except Exception:
            pass
    dur = _probe_duration(out)
    meta = {
        "id": cid, "name": base + ".mp3", "original": filename, "size": os.path.getsize(out),
        "duration": dur, "bitrate": br, "format": "mp3", "created_at": _now(),
    }
    with _LOCK:
        _editor._save_json(os.path.join(MP3_DIR, cid + ".json"), meta)
        _cleanup_mp3()
    return dict(meta, url="/api/tools/mp3/download?id=" + cid)


def mp3_file(cid):
    """返回 (路径, meta)；不存在返回 (None, None)"""
    cid = str(cid or "")
    if not _MP3_ID_RE.match(cid):
        return None, None
    meta = _editor._load_json(os.path.join(MP3_DIR, cid + ".json"))
    p = os.path.join(MP3_DIR, cid + ".mp3")
    if not meta or not os.path.isfile(p):
        return None, None
    return p, meta


# ==================== 2) 独立 LRC 工具 ====================
def _cleanup_lrc(keep=30):
    try:
        dirs = [d for d in os.listdir(LRC_DIR) if d.startswith("lrc_")]
        dirs.sort(key=lambda d: os.path.getmtime(os.path.join(LRC_DIR, d)), reverse=True)
        for d in dirs[keep:]:
            shutil.rmtree(os.path.join(LRC_DIR, d), ignore_errors=True)
    except Exception:
        pass


def filter_stats(lyrics):
    """统计粘贴歌词的过滤情况：[Verse] 等段落标记与（说明）提示行不计入 LRC。"""
    raw_lines = markers = cues = lyric_lines = 0
    for raw in str(lyrics or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.strip()
        if not line:
            continue
        if re.match(r"^[-=_*~·\s]{3,}$", line):
            continue
        raw_lines += 1
        if lrc_lib._classify_marker(line):
            markers += 1
        elif lrc_lib._WRAPPED_RE.match(line) and re.match(r"^[（(]", line):
            cues += 1
        else:
            lyric_lines += 1
    # 与 lrc.parse_sections_clean 保持一致：若整篇没有真实歌词行，提示行不会被剔除
    filtered_cues = cues if lyric_lines > 0 else 0
    return {"raw_lines": raw_lines, "markers_filtered": markers, "cues_filtered": filtered_cues,
            "lyric_lines": lyric_lines, "filtered_total": markers + filtered_cues}


def lrc_upload(filename, data):
    """上传音频（mp3 / m4a 等），返回 id / 时长 / 原始名"""
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in LRC_EXT:
        raise ValueError("仅支持 mp3 / m4a / wav / flac / ogg / aac / opus 音频")
    if not data:
        raise ValueError("上传文件为空")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("文件过大（上限 %d MB）" % (MAX_UPLOAD_BYTES // (1024 * 1024)))
    os.makedirs(LRC_DIR, exist_ok=True)
    lid = "lrc_" + datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    d = os.path.join(LRC_DIR, lid)
    os.makedirs(d, exist_ok=True)
    ap = os.path.join(d, "audio" + ext)
    with open(ap, "wb") as f:
        f.write(data)
    dur = _probe_duration(ap)
    if dur <= 0:
        shutil.rmtree(d, ignore_errors=True)
        raise ValueError("无法解析该音频（文件损坏或不是有效音频）")
    meta = {"id": lid, "original": os.path.basename(filename), "audio": os.path.basename(ap),
            "ext": ext, "duration": dur, "size": len(data), "created_at": _now()}
    _editor._save_json(os.path.join(d, "meta.json"), meta)
    with _LOCK:
        _cleanup_lrc()
    return {"id": lid, "name": meta["original"], "title": _safe_base(filename, "歌词"),
            "duration": dur, "size": len(data)}


def _lrc_dir(lid):
    lid = str(lid or "")
    if not _LRC_ID_RE.match(lid):
        return None, None
    d = os.path.join(LRC_DIR, lid)
    meta = _editor._load_json(os.path.join(d, "meta.json"))
    if not meta:
        return None, None
    return d, meta


def lrc_audio_file(lid):
    d, meta = _lrc_dir(lid)
    if not d:
        return None, None
    ap = os.path.join(d, meta.get("audio") or "")
    if not os.path.isfile(ap):
        return None, None
    return ap, meta


def lrc_build(lid, lyrics, title="", artist="", method="mms"):
    """歌词文本 + 已上传音频 → 时间轴 + LRC 文本（同时保存 out.lrc / result.json）"""
    d, meta = _lrc_dir(lid)
    if not d:
        raise ValueError("上传的音频不存在或已失效，请重新上传")
    ap = os.path.join(d, meta.get("audio") or "")
    if not os.path.isfile(ap):
        raise ValueError("上传的音频文件已丢失，请重新上传")
    lyrics = str(lyrics or "")
    if not lyrics.strip():
        raise ValueError("请粘贴歌词文本")
    stats = filter_stats(lyrics)
    if stats["lyric_lines"] <= 0:
        raise ValueError("未解析到有效歌词行（粘贴内容全部是 [段落标记] 或（说明）提示文字）")
    timed = lrc_lib.timed_lines(lyrics)
    if not timed:
        raise ValueError("未解析到有效歌词行（可能全是 [Verse] 段落标记或（说明）提示文字）")
    dur = float(meta.get("duration") or 0.0) or _probe_duration(ap)
    method = method if method in align_lib.ALIGN_METHODS else align_lib.DEFAULT_METHOD
    lines, source, align_info, warnings = align_lib.align_with_method(timed, dur, ap, method=method)
    if not lines:
        built_lines, bsrc = lrc_lib.build_lines(lyrics, dur)
        if not built_lines:
            raise ValueError("歌词时间轴生成失败")
        lines = [{"t": l["t"], "text": l["text"], "kind": l["kind"], "section": l.get("section") or ""}
                 for l in built_lines]
        source = bsrc
        warnings.append("音频对齐未成功，已按歌词段落结构与句长估算时间轴")
    t = str(title or "").strip()[:60] or _safe_base(meta.get("original") or "歌词", "歌词")
    art = str(artist or "").strip()[:60]
    lrc_text = lrc_lib.to_lrc(lines, title=t, artist=art, length=dur, album="")
    if source == "mms":
        actual_method = "mms"
    elif source == "asr":
        actual_method = "asr"
    elif source == "light":
        actual_method = "vocal" if align_info.get("stem") else "light"
    else:
        actual_method = "text"
    out = {
        "id": lid, "title": t, "artist": art, "source": source, "method": actual_method,
        "requested_method": method,
        "vocal_sep": bool(align_info.get("stem")), "align": align_info,
        "duration": round(dur, 2), "line_count": len(lines), "generated_at": _now(),
        "stats": stats, "warnings": warnings, "lines": lines,
        "file": "out.lrc", "name": t + ".lrc",
    }
    try:
        with open(os.path.join(d, "out.lrc"), "w", encoding="utf-8-sig", newline="\r\n") as f:
            f.write(lrc_text)
        _editor._save_json(os.path.join(d, "result.json"), out)
    except Exception as e:
        raise RuntimeError("保存 LRC 失败：%s" % e)
    res = {k: v for k, v in out.items() if k not in ("file", "name")}
    res.update({"ok": True, "lrc": lrc_text, "download_url": "/api/tools/lrc/download?id=" + lid})
    return res


def lrc_result(lid):
    """返回 (lrc_text, meta_out) 或 (None, None)"""
    d, _meta = _lrc_dir(lid)
    if not d:
        return None, None
    out = _editor._load_json(os.path.join(d, "result.json"))
    p = os.path.join(d, "out.lrc")
    if not out or not os.path.isfile(p):
        return None, None
    text = ""
    try:
        with open(p, encoding="utf-8-sig") as f:
            text = f.read()
    except Exception:
        pass
    return text, out


def lrc_delete(lid):
    d, _meta = _lrc_dir(lid)
    if not d:
        return {"ok": False, "error": "任务不存在"}
    shutil.rmtree(d, ignore_errors=True)
    return {"ok": True}
