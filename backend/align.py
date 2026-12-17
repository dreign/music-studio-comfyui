# -*- coding: utf-8 -*-
"""
歌词时间轴对齐（LRC 时间戳来源）

C. mms    主力：Demucs 人声分离 + MMS_FA 强制对齐（mms_aligner.py，ComfyUI Python 环境）：
   把已知歌词（中文→拼音，英文→字母）当硬约束，用 Meta MMS_FA（wav2vec2 + CTC）
   做帧级强制对齐，不做语音识别、不猜词；每词前插 <star> 吸收拖腔与噪声，
   输出每句起唱时间与置信度。权重在 data/models/mms/model.pt（CC-BY-NC 4.0）。

A. light  轻量音频对齐（仅依赖 ffmpeg，纯标准库）：
   解码 180–3500Hz 立体声 PCM，用「中置能量」（L*R 均值，人声多在中置）估计
   人声活动段，把歌词行按权重铺到真实发声区间上，跳过前奏 / 长间奏 / 尾奏；
   若检测到的乐句段数恰好等于歌词行数，则逐句对齐到各段起点。

B. asr    语音识别对齐（faster-whisper，可选，现作为备用/校验）：
   识别歌声得到词级时间戳，把歌词字符流与识别字符流做序列匹配，
   取每句起始字符对应时间；识别不到的行用相邻已对齐行按句长插值。

无音频 / 对齐失败时由调用方回退到 lrc.build_lines 的纯文本估算。
"""

import os
import re
import json
import math
import time
import array
import hashlib
import shutil
import subprocess
import threading
import unicodedata

import lrc as lrc_lib
import pyenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE_DIR = os.path.join(ROOT, "data", "editor", "cache")
WHISPER_DIR = os.path.join(ROOT, "data", "models", "whisper")
FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
ANALYZER_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "audio_analyzer.py")

_SR = 8000
_WIN = 0.04
_HOP = 0.02


# ==================== 通用工具 ====================
def _db(x):
    return 10.0 * math.log10(max(float(x), 1.0) / (32768.0 ** 2) + 1e-12)


def _smooth(xs, k):
    if k <= 1:
        return list(xs)
    n = len(xs)
    half = k // 2
    out = []
    for i in range(n):
        a = max(0, i - half)
        b = min(n, i + half + 1)
        out.append(sum(xs[a:b]) / (b - a))
    return out


def _percentile(sorted_xs, frac):
    if not sorted_xs:
        return 0.0
    i = int((len(sorted_xs) - 1) * frac)
    return sorted_xs[max(0, min(len(sorted_xs) - 1, i))]


def _file_key(path, extra=""):
    try:
        st = os.stat(path)
        raw = "%s|%d|%d|%s" % (os.path.abspath(path), st.st_size, int(st.st_mtime), extra)
    except Exception:
        raw = "%s|%s" % (path, extra)
    return hashlib.sha1(raw.encode("utf-8", "ignore")).hexdigest()[:16]


def _cache_read(name):
    try:
        with open(os.path.join(CACHE_DIR, name), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _cache_write(name, obj):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        p = os.path.join(CACHE_DIR, name)
        with open(p + ".tmp", "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        os.replace(p + ".tmp", p)
    except Exception:
        pass


# ==================== Demucs 人声分离（复用风格分析模型与环境） ====================
_STEM = {"lock": threading.Lock(), "errors": {}}


def demucs_available():
    """是否具备人声分离条件（与风格分析共用带 librosa/demucs 的 ComfyUI Python）"""
    try:
        return bool(pyenv.find_analyzer_python())
    except Exception:
        return False


def _stem_error(audio_path):
    return _STEM["errors"].get(os.path.abspath(str(audio_path or ""))) or ""


def stem_path_for(audio_path):
    return os.path.join(CACHE_DIR, "vocals_%s.wav" % _file_key(audio_path, "htdemucs_v1"))


def separate_vocal(audio_path, timeout=900):
    """整首歌人声分离：调用 audio_analyzer.py --vocal-stem（同一 ComfyUI Python + htdemucs 模型），
    结果缓存为 data/editor/cache/vocals_<key>.wav；成功返回路径，失败返回 None（错误可用 _stem_error 取）。"""
    if not audio_path or not os.path.isfile(audio_path):
        _STEM["errors"][os.path.abspath(str(audio_path or ""))] = "音频文件不存在"
        return None
    key = os.path.abspath(audio_path)
    out = stem_path_for(audio_path)
    if os.path.isfile(out) and os.path.getsize(out) > 4000:
        return out
    py = pyenv.find_analyzer_python()
    if not py:
        _STEM["errors"][key] = "未找到带 demucs 的 Python 环境"
        return None
    with _STEM["lock"]:
        if os.path.isfile(out) and os.path.getsize(out) > 4000:
            return out
        os.makedirs(CACHE_DIR, exist_ok=True)
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["HF_HUB_OFFLINE"] = "1"
        env["HF_HUB_DISABLE_TELEMETRY"] = "1"
        env["TRANSFORMERS_OFFLINE"] = "1"
        kwargs = {"creationflags": 0x08000000} if os.name == "nt" else {}
        tmp_out = out + ".tmp.wav"
        try:
            if os.path.exists(tmp_out):
                os.remove(tmp_out)
            p = subprocess.run([py, ANALYZER_SCRIPT, "--vocal-stem", audio_path, tmp_out],
                               capture_output=True, timeout=timeout, env=env, **kwargs)
            lines = [ln for ln in (p.stdout or b"").decode("utf-8", "ignore").splitlines() if ln.strip()]
            res = None
            for ln in reversed(lines):
                if ln.lstrip().startswith("{"):
                    try:
                        res = json.loads(ln)
                        break
                    except Exception:
                        continue
            if res and res.get("ok") and os.path.isfile(tmp_out) and os.path.getsize(tmp_out) > 4000:
                os.replace(tmp_out, out)
                _STEM["errors"].pop(key, None)
                return out
            err = (res or {}).get("error") or ((p.stderr or b"").decode("utf-8", "ignore").strip()[-200:]) or ("退出码 %s" % p.returncode)
            _STEM["errors"][key] = str(err)[:200]
        except Exception as e:
            _STEM["errors"][key] = "人声分离超时或异常：%s" % str(e)[:150]
        finally:
            try:
                if os.path.exists(tmp_out):
                    os.remove(tmp_out)
            except Exception:
                pass
    return None


# ==================== A. 轻量音频对齐 ====================
def _decode_vocal_band(audio_path, stem=False):
    """解码为 8kHz 立体声 s16le；原混音取 180–3500Hz 人声频段，人声分轨取 100Hz 高通。
    返回 array('h')；失败返回 None"""
    af = "highpass=f=100" if stem else "highpass=f=180,lowpass=f=3500"
    cmd = [FFMPEG, "-v", "error", "-i", audio_path,
           "-af", af, "-ac", "2", "-ar", str(_SR),
           "-f", "s16le", "pipe:1"]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=180)
    except Exception:
        return None
    if p.returncode != 0 or not p.stdout:
        return None
    raw = p.stdout[: len(p.stdout) // 4 * 4]
    if len(raw) < _SR * 4:
        return None
    arr = array.array("h")
    arr.frombytes(raw)
    return arr


def vocal_segments(audio_path, duration=0.0, stem=False):
    """检测人声活动段。返回 {segments:[[s,e]...], active_ratio, duration, stem}
    stem=True 时 audio_path 为人声分轨 wav（能量更干净）。"""
    if not audio_path or not os.path.isfile(audio_path):
        return {"segments": [], "active_ratio": 0.0, "duration": 0.0, "error": "音频文件不存在"}
    cname = ("align_stem_" if stem else "align_") + _file_key(audio_path, "v1") + ".json"
    cached = _cache_read(cname)
    if cached and cached.get("segments"):
        cached["stem"] = bool(stem)
        return cached
    arr = _decode_vocal_band(audio_path, stem=stem)
    if arr is None:
        return {"segments": [], "active_ratio": 0.0, "duration": 0.0, "error": "音频解码失败"}
    n = len(arr) // 2
    win = int(_WIN * _SR)
    hop = int(_HOP * _SR)
    dur = n / float(_SR)
    center_db, total_db = [], []
    for s in range(0, max(1, n - win), hop):
        v = 0
        e = 0
        for i in range(s, s + win):
            l = arr[2 * i]
            r = arr[2 * i + 1]
            v += l * r
            e += l * l + r * r
        # 中置能量 V=mean(L*R)，总能量 E=mean((L^2+R^2)/2)
        center_db.append(_db(v / win))
        total_db.append(_db(e / (2.0 * win)))
    if len(center_db) < 10:
        return {"segments": [], "active_ratio": 0.0, "duration": dur, "error": "音频过短"}
    sv = _smooth(center_db, 7)
    st = _smooth(total_db, 5)
    srt_v = sorted(sv)
    floor_v = _percentile(srt_v, 0.20)
    top_v = _percentile(srt_v, 0.92)
    floor_t = _percentile(sorted(st), 0.15)
    th_v = floor_v + 0.35 * max(1.0, top_v - floor_v)
    th_t = max(-62.0, floor_t + 4.0)
    active = [sv[i] > th_v and st[i] > th_t for i in range(len(sv))]
    segs = []
    start = None
    for i in range(len(active) + 1):
        f = active[i] if i < len(active) else False
        if f and start is None:
            start = i
        elif not f and start is not None:
            segs.append([start * _HOP, i * _HOP])
            start = None
    # 合并短停顿，丢弃过短噪声段
    merged = []
    for s, e in segs:
        if merged and s - merged[-1][1] < 0.38:
            merged[-1][1] = e
        else:
            merged.append([s, e])
    segs = [[round(s, 2), round(min(e, dur), 2)] for s, e in merged if e - s >= 0.30 and s < dur]
    active_sum = sum(e - s for s, e in segs)
    out = {"segments": segs, "active_ratio": round(active_sum / max(dur, 0.01), 3),
           "duration": round(dur, 2), "threshold_db": round(th_v, 1), "stem": bool(stem)}
    _cache_write(cname, out)
    return out


def align_light(lines, duration=0.0, audio_path=None, stem=False):
    """A. 把歌词行对齐到人声活动段。stem=True 时先做 Demucs 人声分离（失败回退原混音）。
    成功返回 (out_lines, info)，失败返回 (None, info)"""
    lines = [dict(l) for l in (lines or []) if str(l.get("text") or "").strip()]
    if not lines:
        return None, {"method": "light", "error": "没有歌词行"}
    stem_used = False
    stem_err = ""
    seg_src = audio_path
    if stem and audio_path:
        sp = separate_vocal(audio_path)
        if sp:
            seg_src, stem_used = sp, True
        else:
            stem_err = _stem_error(audio_path) or "人声分离失败"
    seg = vocal_segments(seg_src, duration, stem=stem_used)
    segs = seg.get("segments") or []
    dur = float(duration or seg.get("duration") or 0.0)
    info = {"method": "light", "segments": len(segs), "active_ratio": seg.get("active_ratio", 0.0),
            "stem": stem_used}
    if stem_err:
        info["stem_error"] = stem_err
    if len(segs) < 2 or seg.get("active_ratio", 0.0) < 0.15:
        info["error"] = "未检测到足够的发声区间"
        return None, info
    n = len(lines)
    m = len(segs)
    min_seg = min(e - s for s, e in segs)
    weights = [lrc_lib._char_weight(l.get("text", ""), l.get("kind", "lyric")) for l in lines]
    # 只有乐句段都足够长（像真实唱句而非伴奏点缀/噪声）时才做逐段对齐
    if n == m and min_seg >= 0.6:
        for l, (s, _e) in zip(lines, segs):
            l["t"] = round(s, 2)
        info["mode"] = "direct"
        return lines, info
    if m < n <= 2 * m and min_seg >= 1.0:
        # 乐句段比歌词行略少：把多出来的行按「段时长 / 字重」均衡地并入某些段，
        # 段内多行再按字重切分（比全局线性铺开更贴近真实起唱点）
        counts = [1] * m
        for _ in range(n - m):
            starts = []
            acc = 0
            for c in counts:
                starts.append(acc)
                acc += c
            best, best_score = -1, -1.0
            for j in range(m):
                idx = starts[j] + counts[j]
                if idx >= n:
                    continue
                cur_w = sum(weights[starts[j]:idx]) or 1.0
                seg_dur = segs[j][1] - segs[j][0]
                score = seg_dur / (cur_w + weights[idx])
                if score > best_score:
                    best_score, best = score, j
            if best < 0:
                break
            counts[best] += 1
        out = []
        li = 0
        for j, c in enumerate(counts):
            s, e = segs[j]
            gw = weights[li:li + c]
            tot = sum(gw) or 1.0
            acc = 0.0
            for k in range(c):
                l = lines[li + k]
                l["t"] = round(s + (e - s) * (acc / tot), 2)
                acc += gw[k]
                out.append(l)
            li += c
        info["mode"] = "group"
        return out, info
    if n < m <= int(n * 1.4) + 1 and min_seg >= 0.8:
        # 乐句段比歌词行略多：保留最长的 n 段（丢弃过短的噪声段/伴奏点缀）
        keep = sorted(sorted(range(m), key=lambda j: segs[j][1] - segs[j][0], reverse=True)[:n])
        for l, j in zip(lines, keep):
            l["t"] = round(segs[j][0], 2)
        info["mode"] = "select"
        return lines, info
    # 按权重铺到「发声时间轴」上（跳过前奏/长间奏/尾奏），再映射回真实时间
    total_w = sum(weights) or 1.0
    total_active = sum(e - s for s, e in segs)
    cum = [0.0]
    for w in weights:
        cum.append(cum[-1] + w)
    cum_active = [0.0]
    for s, e in segs:
        cum_active.append(cum_active[-1] + (e - s))
    out = []
    si = 0
    for i, l in enumerate(lines):
        pos = total_active * (cum[i] / total_w)
        while si < len(segs) - 1 and pos >= cum_active[si + 1]:
            si += 1
        offset = min(max(0.0, pos - cum_active[si]), segs[si][1] - segs[si][0])
        l["t"] = round(segs[si][0] + offset, 2)
        out.append(l)
    info["mode"] = "warp"
    return out, info


# ==================== B. faster-whisper 强制对齐 ====================
_ASR = {"model": None, "key": None, "lock": threading.Lock(), "run": threading.Lock()}


def asr_available():
    try:
        import faster_whisper  # noqa: F401
        return True
    except Exception:
        return False


def _model_source(size):
    """优先使用 data/models/whisper/<size>/ 本地模型目录，其次按模型名从 HF 镜像下载"""
    local = os.path.join(WHISPER_DIR, size)
    if os.path.isfile(os.path.join(local, "model.bin")) and os.path.isfile(os.path.join(local, "config.json")):
        return local
    return size


def _asr_model(size):
    from faster_whisper import WhisperModel
    if _ASR["model"] is not None and _ASR["key"] == size:
        return _ASR["model"]
    with _ASR["lock"]:
        if _ASR["model"] is not None and _ASR["key"] == size:
            return _ASR["model"]
        os.makedirs(WHISPER_DIR, exist_ok=True)
        src = _model_source(size)
        model = None
        last_err = None
        # 优先 GPU（需 CUDA 运行库）；失败退回 CPU int8
        for device, ctype in (("cuda", "float16"), ("cpu", "int8")):
            try:
                model = WhisperModel(src, device=device, compute_type=ctype, download_root=WHISPER_DIR)
                break
            except Exception as e:
                last_err = e
        if model is None:
            raise RuntimeError("Whisper 模型加载失败：%s" % last_err)
        _ASR["model"] = model
        _ASR["key"] = size
        return model


def _load_audio_16k(path):
    """ffmpeg 解码为 16k 单声道 float32 numpy 数组（绕过 PyAV 解码兼容问题）"""
    import numpy as np
    cmd = [FFMPEG, "-v", "error", "-i", path, "-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1"]
    p = subprocess.run(cmd, capture_output=True, timeout=180)
    if p.returncode != 0 or not p.stdout:
        raise RuntimeError("音频解码失败")
    raw = p.stdout[: len(p.stdout) // 2 * 2]
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def _transcribe(audio_path, model_size):
    """转写并缓存在 data/editor/cache；返回 [{text,start,end}] 词列表 + language"""
    cname = "asr_" + _file_key(audio_path, model_size) + ".json"
    cached = _cache_read(cname)
    if cached and cached.get("words") is not None:
        return cached
    model = _asr_model(model_size)
    kwargs = dict(word_timestamps=True, vad_filter=False, beam_size=5, condition_on_previous_text=False)
    audio = _load_audio_16k(audio_path)
    with _ASR["run"]:
        try:
            segments, info = model.transcribe(audio, language=None, **kwargs)
            words = []
            lang = getattr(info, "language", "") or ""
            for seg in segments:
                for w in (getattr(seg, "words", None) or []):
                    ws = getattr(w, "word", "") or ""
                    if ws.strip():
                        words.append({"text": ws, "start": round(float(w.start), 2), "end": round(float(w.end), 2)})
        except Exception as e:
            msg = str(e)
            if "cuda" in msg.lower() or "cublas" in msg.lower() or "cudnn" in msg.lower():
                # CUDA 运行库缺失：卸载后用 CPU 重试一次
                with _ASR["lock"]:
                    _ASR["model"] = None
                    _ASR["key"] = None
                import faster_whisper
                os.makedirs(WHISPER_DIR, exist_ok=True)
                model = faster_whisper.WhisperModel(_model_source(model_size), device="cpu", compute_type="int8", download_root=WHISPER_DIR)
                with _ASR["lock"]:
                    _ASR["model"] = model
                    _ASR["key"] = model_size
                segments, info = model.transcribe(audio, language=None, **kwargs)
                words = []
                lang = getattr(info, "language", "") or ""
                for seg in segments:
                    for w in (getattr(seg, "words", None) or []):
                        ws = getattr(w, "word", "") or ""
                        if ws.strip():
                            words.append({"text": ws, "start": round(float(w.start), 2), "end": round(float(w.end), 2)})
            else:
                raise
    out = {"words": words, "language": lang, "model": model_size, "created_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    _cache_write(cname, out)
    return out


_KEEP_RANGES = (
    (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF),   # CJK
    (0x3040, 0x309F), (0x30A0, 0x30FF),                       # 日文假名
    (0xAC00, 0xD7AF),                                         # 韩文
)


def _is_keep(ch):
    if ("a" <= ch <= "z") or ("0" <= ch <= "9"):
        return True
    o = ord(ch)
    for a, b in _KEEP_RANGES:
        if a <= o <= b:
            return True
    return False


def _norm_chars(text):
    t = str(text or "")
    # 繁体 → 简体（Whisper 输出中常混有繁体），再做 NFKC / 小写
    try:
        import zhconv
        t = zhconv.convert(t, "zh-cn")
    except Exception:
        pass
    t = unicodedata.normalize("NFKC", t).lower()
    return [ch for ch in t if _is_keep(ch)]


def _distribute_unmatched(lines, fixed, weights, dur):
    """fixed: {idx: t}（已按行号升序校验）→ 其余行按权重插值/延伸，返回所有行 t 列表"""
    n = len(lines)
    ts = [None] * n
    for i, t in fixed.items():
        ts[i] = float(t)
    idxs = sorted(fixed.keys())
    if not idxs:
        return None
    # 全局语速（秒 / 权重），取相邻已对齐行的中位数
    rates = []
    for a, b in zip(idxs, idxs[1:]):
        if b <= a:
            continue
        w = sum(weights[a:b]) or 1.0
        dt = fixed[b] - fixed[a]
        if dt > 0.2:
            rates.append(dt / w)
    rates.sort()
    rate = rates[len(rates) // 2] if rates else 2.2
    rate = max(0.6, min(rate, 8.0))
    # 开头未匹配行
    first = idxs[0]
    if first > 0:
        lead_w = sum(weights[:first]) or 1.0
        span = min(fixed[first], lead_w * rate)
        start = max(0.0, fixed[first] - span)
        acc = 0.0
        for i in range(first):
            ts[i] = start + span * (acc / lead_w)
            acc += weights[i]
    # 中间 / 结尾
    for k, a in enumerate(idxs):
        b = idxs[k + 1] if k + 1 < len(idxs) else n
        if b <= a + 1:
            continue
        seg_w = sum(weights[a:b]) or 1.0
        if k + 1 < len(idxs):
            span = max(0.1, fixed[b] - fixed[a])
            acc = weights[a]
            for i in range(a + 1, b):
                ts[i] = fixed[a] + span * (acc / seg_w)
                acc += weights[i]
        else:
            # 结尾：按语速延伸，超出时长则压缩到结尾前
            need = sum(weights[a + 1:b]) * rate
            limit = max(0.2, dur - fixed[a] - 0.3) if dur > 0 else need
            span = min(need, limit)
            seg_w2 = sum(weights[a + 1:b]) or 1.0
            acc = 0.0
            for i in range(a + 1, b):
                ts[i] = fixed[a] + span * (acc / seg_w2)
                acc += weights[i]
    return ts


def align_asr(lines, duration=0.0, audio_path=None, model_size=None, stem=False):
    """B. faster-whisper 词级时间戳对齐。stem=True 时先做 Demucs 人声分离，
    用干净人声轨转写（失败回退原混音）。返回 (out_lines, info)，失败返回 (None, info)"""
    import difflib
    lines = [dict(l) for l in (lines or []) if str(l.get("text") or "").strip()]
    if not lines:
        return None, {"method": "asr", "error": "没有歌词行"}
    if not audio_path or not os.path.isfile(audio_path):
        return None, {"method": "asr", "error": "音频文件不存在"}
    if not asr_available():
        return None, {"method": "asr", "error": "未安装 faster-whisper，请先执行 pip install faster-whisper"}
    size = model_size or os.environ.get("MS_ASR_MODEL") or "small"
    src, stem_used, stem_err = audio_path, False, ""
    if stem:
        sp = separate_vocal(audio_path)
        if sp:
            src, stem_used = sp, True
        else:
            stem_err = _stem_error(audio_path) or "人声分离失败"
    try:
        data = _transcribe(src, size)
    except Exception as e:
        return None, {"method": "asr", "error": "语音识别失败：%s" % e, "stem": stem_used}
    words = data.get("words") or []
    # 识别字符流：[(char, start, end)]
    rec_chars = []
    for w in words:
        cs = _norm_chars(w.get("text"))
        if not cs:
            continue
        st, en = float(w.get("start") or 0.0), float(w.get("end") or 0.0)
        m = len(cs)
        for k, ch in enumerate(cs):
            rec_chars.append((ch, st + (en - st) * (k / float(m)), st + (en - st) * ((k + 1) / float(m))))
    if len(rec_chars) < 8:
        return None, {"method": "asr", "error": "歌声识别结果过少（可能是纯器乐或人声过弱）", "model": size, "stem": stem_used}
    rec_str = "".join(c[0] for c in rec_chars)
    # 歌词字符流
    lyr_chars = []
    spans = []
    for l in lines:
        cs = _norm_chars(l.get("text"))
        spans.append((len(lyr_chars), len(lyr_chars) + len(cs), len(cs)))
        lyr_chars.extend(cs)
    if not lyr_chars:
        return None, {"method": "asr", "error": "歌词没有可匹配的文字", "model": size, "stem": stem_used}
    lyr_str = "".join(lyr_chars)
    sm = difflib.SequenceMatcher(None, lyr_str, rec_str, autojunk=False)
    mapping = [None] * len(lyr_str)
    for a, b, sz in sm.get_matching_blocks():
        for k in range(sz):
            mapping[a + k] = b + k
    weights = [lrc_lib._char_weight(l.get("text", ""), l.get("kind", "lyric")) for l in lines]
    dur = float(duration or 0.0)
    fixed = {}
    prev_t = -1.0
    matched_chars = 0
    for i, (s, e, ln) in enumerate(spans):
        if ln <= 0:
            continue
        hits = [k for k in range(s, e) if mapping[k] is not None]
        if not hits:
            continue
        cov = len(hits) / float(ln)
        if cov < 0.34 or (len(hits) < 2 and ln >= 3):
            continue
        ri = mapping[hits[0]]
        t = rec_chars[ri][1]
        if t < prev_t - 0.05:
            continue
        fixed[i] = round(t, 2)
        prev_t = t
        matched_chars += len(hits)
    n = len(lines)
    info = {
        "method": "asr", "model": size, "language": data.get("language") or "",
        "matched": len(fixed), "total": n,
        "char_coverage": round(matched_chars / float(len(lyr_str) or 1), 3),
        "words": len(words), "stem": stem_used,
    }
    if stem_err:
        info["stem_error"] = stem_err
    if len(fixed) < max(2, int(n * 0.25)):
        info["error"] = "歌声与歌词匹配率过低（%d/%d 句），可能识别不准或语言不匹配" % (len(fixed), n)
        return None, info
    ts = _distribute_unmatched(lines, fixed, weights, dur)
    if ts is None:
        info["error"] = "对齐失败"
        return None, info
    out = []
    prev = -1.0
    for l, t in zip(lines, ts):
        t = round(max(0.0, float(t if t is not None else 0.0)), 2)
        if t <= prev:
            t = round(prev + 0.05, 2)
        prev = t
        l["t"] = t
        out.append(l)
    info["fixed"] = len(fixed)
    return out, info


# ==================== C. MMS_FA 强制对齐（主力） ====================
MMS_DIR = os.path.join(ROOT, "data", "models", "mms")
MMS_MODEL_FILE = os.path.join(MMS_DIR, "model.pt")
MMS_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mms_aligner.py")


def mms_available():
    """是否具备 MMS_FA 强制对齐条件：本地模型权重 + mms_aligner.py + 带 torch/torchaudio 的 Python"""
    try:
        return (os.path.isfile(MMS_MODEL_FILE) and os.path.isfile(MMS_SCRIPT)
                and bool(pyenv.find_analyzer_python()))
    except Exception:
        return False


def align_mms(lines, duration=0.0, audio_path=None, stem=True, timeout=1200):
    """C. Demucs 人声分离 + MMS_FA（CTC 强制对齐）。stem=True 时先分离人声（失败则直接在原混音上对齐）。
    歌词行 → 罗马化音素序列作为硬约束，由 mms_aligner.py 在带 torchaudio 的 Python 子进程里
    用 data/models/mms/model.pt 做强制对齐，返回每行起唱时间与置信度；结果缓存。
    返回 (out_lines, info)，失败返回 (None, info)"""
    lines = [dict(l) for l in (lines or []) if str(l.get("text") or "").strip()]
    if not lines:
        return None, {"method": "mms", "error": "没有歌词行"}
    if not audio_path or not os.path.isfile(audio_path):
        return None, {"method": "mms", "error": "音频文件不存在"}
    if not os.path.isfile(MMS_MODEL_FILE):
        return None, {"method": "mms", "error": "缺少 MMS_FA 模型权重（data/models/mms/model.pt）"}
    if not os.path.isfile(MMS_SCRIPT):
        return None, {"method": "mms", "error": "缺少 mms_aligner.py"}
    py = pyenv.find_analyzer_python()
    if not py:
        return None, {"method": "mms", "error": "未找到带 torch / torchaudio 的 Python 环境（ComfyUI .venv）"}
    src, stem_used, stem_err = audio_path, False, ""
    if stem:
        sp = separate_vocal(audio_path)
        if sp:
            src, stem_used = sp, True
        else:
            stem_err = _stem_error(audio_path) or "人声分离失败"
    text_hash = hashlib.sha1("\n".join(str(l.get("text") or "") for l in lines).encode("utf-8")).hexdigest()[:12]
    cname = "mms_%s_%s.json" % (_file_key(src, "mms_v1"), text_hash)
    data = _cache_read(cname)
    if not (data and data.get("ok") and data.get("lines") is not None):
        os.makedirs(CACHE_DIR, exist_ok=True)
        spec_path = os.path.join(CACHE_DIR, "mms_spec_%s_%s.json" % (_file_key(src, "spec"), text_hash))
        try:
            with open(spec_path, "w", encoding="utf-8") as f:
                json.dump({"lines": [{"text": l.get("text", ""), "kind": l.get("kind", "lyric")} for l in lines]},
                          f, ensure_ascii=False)
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            env["HF_HUB_OFFLINE"] = "1"
            env["HF_HUB_DISABLE_TELEMETRY"] = "1"
            env["TRANSFORMERS_OFFLINE"] = "1"
            kwargs = {"creationflags": 0x08000000} if os.name == "nt" else {}
            p = subprocess.run([py, MMS_SCRIPT, "--audio", src, "--spec", spec_path],
                               capture_output=True, timeout=timeout, env=env, **kwargs)
            data = None
            for ln in reversed((p.stdout or b"").decode("utf-8", "ignore").splitlines()):
                ln = ln.strip()
                if ln.startswith("{"):
                    try:
                        data = json.loads(ln)
                        break
                    except Exception:
                        continue
            if data is None:
                err = ((p.stderr or b"").decode("utf-8", "ignore").strip()[-200:]
                       or ("退出码 %s" % p.returncode))
                return None, {"method": "mms", "error": "MMS_FA 对齐失败：%s" % err, "stem": stem_used}
            if not data.get("ok"):
                return None, {"method": "mms", "error": str(data.get("error") or "MMS_FA 对齐失败")[:200],
                              "stem": stem_used}
            _cache_write(cname, data)
        except subprocess.TimeoutExpired:
            return None, {"method": "mms", "error": "MMS_FA 对齐超时（%d 秒）" % timeout, "stem": stem_used}
        except Exception as e:
            return None, {"method": "mms", "error": "MMS_FA 对齐异常：%s" % str(e)[:150], "stem": stem_used}
        finally:
            try:
                if os.path.exists(spec_path):
                    os.remove(spec_path)
            except Exception:
                pass
    lmap = {}
    for x in (data.get("lines") or []):
        try:
            lmap[int(x.get("i"))] = x
        except Exception:
            continue
    weights = [lrc_lib._char_weight(l.get("text", ""), l.get("kind", "lyric")) for l in lines]
    fixed = {}
    for i in range(len(lines)):
        x = lmap.get(i)
        if x and x.get("t") is not None:
            fixed[i] = float(x["t"])
    stats = data.get("stats") or {}
    dur = float(duration or stats.get("duration") or 0.0)
    info = {
        "method": "mms", "model": "mms-300m", "device": stats.get("device", ""),
        "stem": stem_used, "matched": len(fixed), "total": len(lines),
        "words": stats.get("words", 0), "letters": stats.get("letters", 0),
        "median_conf": stats.get("median_conf", 0.0), "mean_conf": stats.get("mean_conf", 0.0),
        "elapsed": data.get("elapsed"),
    }
    if stem_err:
        info["stem_error"] = stem_err
    if len(fixed) < max(2, int(len(lines) * 0.25)):
        info["error"] = "MMS_FA 直接定位的歌词行过少（%d/%d）" % (len(fixed), len(lines))
        return None, info
    ts = _distribute_unmatched(lines, fixed, weights, dur)
    if ts is None:
        info["error"] = "对齐失败"
        return None, info
    out = []
    prev = -1.0
    for l, t in zip(lines, ts):
        t = round(max(0.0, float(t if t is not None else 0.0)), 2)
        if t <= prev:
            t = round(prev + 0.05, 2)
        prev = t
        l["t"] = t
        out.append(l)
    info["fixed"] = len(fixed)
    return out, info


ALIGN_METHODS = ("mms", "light", "vocal", "asr", "asr_stem")
DEFAULT_METHOD = "mms"


def align_with_method(lines, duration=0.0, audio_path=None, method=None, model_size=None):
    """统一对齐入口（历史记录精修 / 生成歌曲 / 独立 LRC 工具共用）
    method:
      mms      主力：Demucs 人声分离 + MMS_FA 强制对齐（CTC 音素级，中文按拼音，约 10–30 秒）
      vocal    Demucs 人声分离后，在人声轨上做能量对齐（快，约 10 秒）
      light    原混音人声能量轻量对齐（最快，约 1 秒）
      asr      faster-whisper 在原混音上词级识别对齐（备用，约 1 分钟）
      asr_stem Demucs 人声分离后，对干净人声轨做 ASR 词级对齐
    返回 (lines, source, align_info, warnings)；source: "mms" | "asr" | "light" | ""
    任何一步失败都会自动降级（mms → 人声能量对齐 → 文本估算）并记录 warnings。"""
    method = method if method in ALIGN_METHODS else DEFAULT_METHOD
    info = {"method": method, "stem": False}
    warnings = []
    if method == "mms":
        res, ai = align_mms(lines, duration, audio_path, stem=True)
        info["mms"] = ai
        info["stem"] = bool(ai.get("stem"))
        if ai.get("stem_error"):
            warnings.append("人声分离未成功（%s），已直接在原混音上做 MMS_FA 强制对齐" % ai["stem_error"])
        if res:
            if float(ai.get("median_conf") or 0.0) < 0.08 and ai.get("median_conf"):
                warnings.append("部分歌词行对齐置信度偏低（可能副歌有重复、或歌词与演唱版本不完全一致），建议抽查重复段")
            return res, "mms", info, warnings
        warnings.append("MMS_FA 强制对齐未成功" + ("：" + str(ai.get("error")) if ai.get("error") else "")
                        + "，已降级为人声能量对齐")
        # 降级：Demucs 人声能量（若人声轨已就绪）→ 原混音能量
        stem_ok = bool(ai.get("stem"))
        res, ai2 = align_light(lines, duration, audio_path, stem=stem_ok)
        info["light"] = ai2
        if res:
            return res, "light", info, warnings
        warnings.append("音频人声能量对齐未成功" + ("：" + str(ai2.get("error")) if ai2.get("error") else ""))
        return None, "", info, warnings
    want_asr = method in ("asr", "asr_stem")
    want_stem = method in ("vocal", "asr_stem")
    stem_ok = False
    if want_stem:
        if audio_path and os.path.isfile(audio_path):
            sp = separate_vocal(audio_path)
            if sp:
                stem_ok = True
                info["stem"] = True
            else:
                err = _stem_error(audio_path) or "不可用"
                warnings.append("人声分离未成功（%s），已改用原混音对齐" % err)
        else:
            warnings.append("缺少音频文件，无法做原混音对齐")
    if want_asr:
        res, ai = align_asr(lines, duration, audio_path, model_size=model_size, stem=stem_ok)
        info["asr"] = ai
        if res:
            return res, "asr", info, warnings
        warnings.append("语音识别对齐未成功" + ("：" + str(ai.get("error")) if ai.get("error") else "") + "，已改用人声能量对齐")
    res, ai = align_light(lines, duration, audio_path, stem=stem_ok)
    info["light"] = ai
    if res:
        return res, "light", info, warnings
    warnings.append("音频人声能量对齐未成功" + ("：" + str(ai.get("error")) if ai.get("error") else ""))
    return None, "", info, warnings
