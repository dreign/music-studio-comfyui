# -*- coding: utf-8 -*-
"""
参考音频风格分析器 v2（在 ComfyUI 的 Python 环境中运行，依赖 librosa / numpy / scipy，可选 demucs）

用法:
    <venv-python> audio_analyzer.py <audio_file> [original_name]
输出:
    stdout 打印一份 JSON，包含音频特征、风格判断、解读描述、可套用的风格提示词，
    以及结构化的「风格描述」sheet（含可直接复制的 Markdown 文本）。

分析维度:
  基础: BPM / 拍号(估计) / 调性(大小调) / 能量 / 动态 / 明亮度 / 节奏规律性 / 舞曲感 / 五声性 / 能量曲线
  分轨(Demucs): 人声有无与段落分布 / 人声基频(男女声倾向/音区) / 鼓组节奏型(四拍底鼓、2/4军鼓、镲片细分)
                 / 贝斯切分 / 段落能量结构
  混音: 频段能量分布 / 立体声宽度与低频侧向占比 / 动态范围与响度
"""
import sys, os, json, subprocess, tempfile, warnings, math
warnings.filterwarnings("ignore")

# Demucs 分轨模型已缓存在本机；禁止它联网向 HuggingFace 校验/下载元数据
# （有代理或断网环境会在这里长时间挂起），离线直接用缓存
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

import numpy as np

try:
    import librosa
except Exception as e:
    print(json.dumps({"ok": False, "error": "无法导入 librosa: %s" % e}, ensure_ascii=False))
    sys.exit(0)

SCHEMA = 2


def die(msg):
    print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False))
    sys.exit(0)


def clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, float(x)))


def fold_bpm(bpm):
    while bpm > 170:
        bpm /= 2.0
    while bpm < 65:
        bpm *= 2.0
    return bpm


def fmt_time(sec):
    sec = max(0, int(round(float(sec))))
    return "%d:%02d" % (sec // 60, sec % 60)


# ----------------------------------------------------------------------------
# 解码
# ----------------------------------------------------------------------------
def probe_duration(path):
    """用 ffprobe 读取音频总时长（秒），失败返回 0"""
    try:
        out = subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", path],
            stderr=subprocess.DEVNULL, timeout=20)
        return float(out.decode("utf-8", "ignore").strip())
    except Exception:
        return 0.0


def decode_audio(path, clip_seconds=60):
    """用 ffmpeg 截取歌曲较有代表性的中段并解码为 22050Hz 立体声 wav。
    返回 (临时 wav 路径, 实际截取秒数, 音频总时长, 截取起点)。"""
    total = probe_duration(path)
    start = 0.0
    if total > clip_seconds + 15:
        start = round(total * 0.22, 2)   # 跳过开头引子，取歌曲主体
    tmp = tempfile.NamedTemporaryFile(prefix="msana_", suffix=".wav", delete=False)
    tmp_path = tmp.name
    tmp.close()
    cmd = ["ffmpeg", "-v", "error", "-y", "-ss", str(start), "-i", path,
           "-t", str(clip_seconds), "-ac", "2", "-ar", "22050", tmp_path]
    try:
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60)
    except Exception as e:
        try:
            os.unlink(tmp_path)
        except Exception:
            pass
        raise RuntimeError("ffmpeg 解码失败: %s" % e)
    return tmp_path, clip_seconds, (total or clip_seconds), start


# ----------------------------------------------------------------------------
# Demucs 分轨（人声/鼓/贝斯/其他），GPU 优先，失败返回 None
# ----------------------------------------------------------------------------
def separate_stems(path, total):
    try:
        import torch
        import soundfile as sf
        from demucs.pretrained import get_model
        from demucs.apply import apply_model
    except Exception:
        return None
    try:
        use_cuda = bool(torch.cuda.is_available())
        if use_cuda:
            # 显存被其它任务（如 ComfyUI 生成音乐）占用时，强行上 GPU 会退化成共享内存而极慢，
            # 此时直接走 CPU，结果一致且耗时可控。
            try:
                free, _total = torch.cuda.mem_get_info()
                if free < 3.5 * 1024 ** 3:
                    use_cuda = False
            except Exception:
                pass
    except Exception:
        use_cuda = False
    sec = 35 if use_cuda else 22
    start = round(total * 0.30, 2) if total > sec + 20 else 0.0
    tmp = tempfile.NamedTemporaryFile(prefix="msstem_", suffix=".wav", delete=False)
    tmp_path = tmp.name
    tmp.close()
    try:
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-ss", str(start), "-i", path, "-t", str(sec),
             "-ac", "2", "-ar", "44100", tmp_path],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=90)
        data, sr0 = sf.read(tmp_path, dtype="float32", always_2d=True)
    except Exception:
        return None
    finally:
        try:
            os.unlink(tmp_path)
        except Exception:
            pass
    if data.ndim != 2 or data.shape[1] < 2 or data.shape[0] < sr0 * 2:
        return None
    try:
        model = get_model("htdemucs")
        model.eval()
    except Exception:
        return None
    wav = torch.from_numpy(np.ascontiguousarray(data.T.copy()))
    ref = wav.mean(0)
    w = (wav - ref.mean()) / (ref.std() + 1e-8)
    out = None
    used_dev = None
    for dev in (["cuda", "cpu"] if use_cuda else ["cpu"]):
        try:
            model.to(dev)
            with torch.no_grad():
                res = apply_model(model, w[None].to(dev), shifts=0, split=True,
                                  overlap=0.25, progress=False)[0]
            out = res.detach().cpu().numpy()
            used_dev = dev
            break
        except Exception:
            out = None
            continue
    if out is None:
        return None

    def to_mono(x, sr_in):
        m = x.mean(axis=0).astype(np.float32)
        if sr_in != 22050:
            m = librosa.resample(m, orig_sr=sr_in, target_sr=22050).astype(np.float32)
        return m

    stems = {}
    for i, name in enumerate(model.sources):
        stems[name] = to_mono(out[i], sr0)
    mix_mono = to_mono(np.ascontiguousarray(data.T), sr0)
    return {"stems": stems, "mix": mix_mono, "start": start, "seconds": sec, "device": used_dev}


def extract_vocal_stem(path, out_path):
    """整首歌 Demucs 人声分轨（与 separate_stems 共用本机缓存的 htdemucs 模型），
    输出 44.1kHz 立体声 wav，供 LRC 人声分离对齐 / ASR 转写复用。"""
    import time as _time
    t0 = _time.time()
    try:
        import torch
        import soundfile as sf
        from demucs.pretrained import get_model
        from demucs.apply import apply_model
    except Exception as e:
        return {"ok": False, "error": "缺少 torch / demucs / soundfile：%s" % e}
    # 解码整首歌（ffmpeg → f32le 立体声 44.1k），与风格分析使用同一解码链路
    try:
        dec = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", path, "-ac", "2", "-ar", "44100", "-f", "f32le", "pipe:1"],
            capture_output=True, timeout=300)
    except Exception as e:
        return {"ok": False, "error": "ffmpeg 解码失败：%s" % e}
    if dec.returncode != 0 or not dec.stdout:
        return {"ok": False, "error": "ffmpeg 解码失败：" + (dec.stderr or b"").decode("utf-8", "ignore")[-200:]}
    raw = dec.stdout[: len(dec.stdout) // 8 * 8]
    x = np.frombuffer(raw, dtype=np.float32).reshape(-1, 2).T.copy()
    dur = x.shape[1] / 44100.0
    if dur < 1.0:
        return {"ok": False, "error": "音频过短（不足 1 秒）"}
    # GPU 优先，显存被其它任务占用时回落 CPU（与 separate_stems 同一策略）
    use_cuda = bool(torch.cuda.is_available())
    if use_cuda:
        try:
            free, _total = torch.cuda.mem_get_info()
            if free < 3.5 * 1024 ** 3:
                use_cuda = False
        except Exception:
            pass
    try:
        model = get_model("htdemucs")
        model.eval()
    except Exception as e:
        return {"ok": False, "error": "加载 Demucs 模型失败：%s" % e}
    wav = torch.from_numpy(np.ascontiguousarray(x))
    ref = wav.mean(0)
    w = (wav - ref.mean()) / (ref.std() + 1e-8)

    def _run(device, shifts):
        # 固定随机种子：Demucs shifts 随机平移 / 分块重叠加窗若每次不同，会让同一首歌的
        # 人声轨与后续 MMS_FA 对齐结果产生秒级抖动（同一音频重复对齐应完全一致）
        try:
            import random as _random
            _random.seed(1234)
            np.random.seed(1234)
            torch.manual_seed(1234)
            if torch.cuda.is_available():
                torch.cuda.manual_seed_all(1234)
        except Exception:
            pass
        model.to(device)
        with torch.no_grad():
            res = apply_model(model, w[None].to(device), shifts=shifts, split=True,
                              overlap=0.25, progress=False)[0]
        return res.detach().cpu().numpy()

    res_out = None
    used_dev = None
    # GPU 用 shifts=1（两遍轻微平移平均，人声更干净）；CPU 用 shifts=0 控制耗时
    if use_cuda:
        try:
            res_out = _run("cuda", 1)
            used_dev = "cuda"
        except Exception:
            res_out = None
            try:
                torch.cuda.empty_cache()
            except Exception:
                pass
    if res_out is None:
        try:
            res_out = _run("cpu", 0)
            used_dev = "cpu"
        except Exception as e:
            return {"ok": False, "error": "Demucs 人声分离失败（显存不足或运行库缺失）：%s" % e}
    if res_out is None:
        return {"ok": False, "error": "Demucs 人声分离失败（显存不足或运行库缺失）"}
    try:
        idx = list(model.sources).index("vocals")
    except Exception:
        idx = 3
    voc = res_out[idx]  # (2, n)
    try:
        os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
        tmp_path = out_path + ".tmp.wav"
        sf.write(tmp_path, voc.T, 44100, subtype="PCM_16")
        os.replace(tmp_path, out_path)
    except Exception as e:
        return {"ok": False, "error": "写出人声轨失败：%s" % e}
    return {"ok": True, "device": used_dev, "seconds": round(_time.time() - t0, 1),
            "duration": round(dur, 2), "out": out_path}


# ----------------------------------------------------------------------------
# 调性 / 五声
# ----------------------------------------------------------------------------
def estimate_key(chroma_mean):
    """Krumhansl-Schmuckler 调性估计"""
    majors = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
    minors = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
    names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
    scores = []
    for root in range(12):
        rotated = np.roll(chroma_mean, root)
        cm = np.corrcoef(rotated, majors)[0, 1]
        cn = np.corrcoef(rotated, minors)[0, 1]
        scores.append((float(cm), names[root], "major"))
        scores.append((float(cn), names[root], "minor"))
    scores.sort(key=lambda x: x[0], reverse=True)
    best = scores[0]
    second = scores[1]
    conf = clamp((best[0] - second[0]) / 0.12, 0.05, 0.99) if best[0] > 0 else 0.05
    return best[1], best[2], round(conf, 2), best[0]


def pentatonic_fit(chroma_mean):
    """五声音阶拟合度：找最匹配的五声调式，返回音阶内能量占比"""
    major_penta = [0, 2, 4, 7, 9]
    minor_penta = [0, 3, 5, 7, 10]
    total = float(np.sum(chroma_mean) + 1e-9)
    best = 0.0
    for root in range(12):
        for scale in (major_penta, minor_penta):
            idx = [(root + i) % 12 for i in scale]
            ratio = float(np.sum(chroma_mean[idx])) / total
            if ratio > best:
                best = ratio
    return best


# ----------------------------------------------------------------------------
# 人声分析（基于 Demucs 人声分轨）
# ----------------------------------------------------------------------------
def analyze_vocal(stems, sr=22050):
    v = stems.get("vocals")
    if v is None or len(v) < sr * 3:
        return None
    dur = len(v) / float(sr)
    others = np.zeros(len(v), dtype=np.float32)
    for k in ("drums", "bass", "other"):
        s = stems.get(k)
        if s is not None and len(s) == len(v):
            others += s
    n_seg = max(1, int(dur // 5))
    act = []
    vdbs, idbs = [], []
    for i in range(n_seg):
        a = v[int(i * 5 * sr):int((i + 1) * 5 * sr)]
        b = others[int(i * 5 * sr):int((i + 1) * 5 * sr)]
        vdb = float(20 * np.log10(np.sqrt(np.mean(a ** 2)) + 1e-9))
        idb = float(20 * np.log10(np.sqrt(np.mean(b ** 2)) + 1e-9))
        vdbs.append(round(vdb, 1))
        idbs.append(round(idb, 1))
        act.append(bool(vdb > -42.0 and (vdb - idb) > -22.0))
    active_ratio = float(np.mean(act))
    present = active_ratio >= 0.25
    vocal_db = float(20 * np.log10(np.sqrt(np.mean(v ** 2)) + 1e-9))
    inst_db = float(20 * np.log10(np.sqrt(np.mean(others ** 2)) + 1e-9))
    e_v = float(np.mean(v ** 2))
    e_i = float(np.mean(others ** 2))
    info = {
        "present": present,
        "active_ratio": round(active_ratio, 2),
        "vocal_db": round(vocal_db, 1),
        "inst_db": round(inst_db, 1),
        "energy_share": round(e_v / (e_v + e_i + 1e-12), 3),
        "segment_db": vdbs,
        "gender": None, "f0_median": None, "f0_low_share": None, "f0_high_share": None,
        "voiced_frac": None, "register": None, "confidence": "low", "centroid": None,
    }
    if not present:
        return info
    # 取人声能量最高的 25 秒做基频分析
    w = min(len(v), 25 * sr)
    if len(v) <= w:
        seg = v
    else:
        hop_s = 2 * sr
        best_i, best_e = 0, -1.0
        for i in range(0, len(v) - w + 1, hop_s):
            e = float(np.mean(v[i:i + w] ** 2))
            if e > best_e:
                best_e, best_i = e, i
        seg = v[best_i:best_i + w]
    try:
        f0, vflag, vprob = librosa.pyin(seg, fmin=65, fmax=600, sr=sr,
                                        frame_length=2048, hop_length=512)
        ok = np.isfinite(f0) & vflag & (vprob > 0.4)
    except Exception:
        ok = None
    if ok is not None and int(ok.sum()) >= 20:
        f0v = f0[ok]
        frac = float(ok.sum()) / max(1, ok.size)
        med = float(np.median(f0v))
        low_share = float(np.mean(f0v < 180.0))
        high_share = float(np.mean(f0v >= 215.0))
        if med < 180.0 and low_share >= 0.55:
            g = "male"
        elif med >= 215.0 and high_share >= 0.60:
            g = "female"
        else:
            g = "unclear"
        info.update({
            "gender": g,
            "f0_median": round(med, 1),
            "f0_low_share": round(low_share, 2),
            "f0_high_share": round(high_share, 2),
            "voiced_frac": round(frac, 2),
            "register": ("中低音区" if med < 200 else ("中音区" if med < 300 else "高音区")),
            "confidence": ("medium" if (g != "unclear" and frac >= 0.15) else "low"),
        })
    try:
        info["centroid"] = int(round(float(np.mean(
            librosa.feature.spectral_centroid(y=v, sr=sr, hop_length=512)))))
    except Exception:
        pass
    return info


# ----------------------------------------------------------------------------
# 节奏型分析（优先用鼓/贝斯分轨，否则退回混音）
# ----------------------------------------------------------------------------
def analyze_rhythm(x_mix, stems, sr=22050):
    drums = stems.get("drums") if stems else None
    bass = stems.get("bass") if stems else None
    src = drums if (drums is not None and len(drums) > sr * 5) else x_mix
    if src is None or len(src) < sr * 5:
        return None
    dur = len(src) / float(sr)
    hop_fast, n_fft = 256, 1024
    onset_src = x_mix if (x_mix is not None and len(x_mix) >= sr * 5) else src
    onset_env = librosa.onset.onset_strength(y=onset_src, sr=sr, hop_length=512)
    try:
        tempo, beats = librosa.beat.beat_track(onset_envelope=onset_env, sr=sr,
                                               hop_length=512, units="time")
        bpm = float(np.atleast_1d(tempo)[0])
    except Exception:
        return None
    if bpm <= 0 or not math.isfinite(bpm):
        return None
    bpm = fold_bpm(bpm)
    beats = np.asarray(beats, dtype=float)
    beats = beats[(beats > 0.4) & (beats < dur - 0.4)]
    if len(beats) < 8:
        return None
    P = float(np.median(np.diff(beats)))
    if not (0.25 <= P <= 1.2):
        P = 60.0 / bpm

    S = np.abs(librosa.stft(src, n_fft=n_fft, hop_length=hop_fast))
    freqs = librosa.fft_frequencies(sr=sr, n_fft=n_fft)
    Pw = S ** 2

    def flux(lo, hi):
        e = Pw[(freqs >= lo) & (freqs < hi)].sum(axis=0)
        le = np.log1p(500.0 * e)
        return np.maximum(np.diff(le, prepend=le[:1]), 0.0)

    def norm(e):
        return e / (np.percentile(e, 97) + 1e-9)

    kick = norm(flux(30, 110))
    snare = norm(0.45 * flux(170, 420) + 0.55 * flux(1800, 5500))
    hat = norm(flux(6000, 11000))
    fps = sr / float(hop_fast)

    def sample(env, t, win):
        c = int(round(t * fps))
        w = max(1, int(round(win * fps)))
        lo = max(0, c - w)
        hi = min(len(env), c + w + 1)
        if hi <= lo:
            return 0.0
        return float(env[lo:hi].max())

    def mean_at(env, times, win):
        if len(times) == 0:
            return 0.0
        return float(np.mean([sample(env, t, win) for t in times]))

    k0 = np.array([sample(kick, t, 0.04) for t in beats])
    s0 = np.array([sample(snare, t, 0.04) for t in beats])
    h0_arr = np.array([sample(hat, t, 0.04) for t in beats])
    k_cov = float(np.mean(k0 > 0.35))
    k0m = float(np.mean(k0))
    k25 = mean_at(kick, beats + 0.25 * P, 0.03)
    k50 = mean_at(kick, beats + 0.5 * P, 0.03)
    k75 = mean_at(kick, beats + 0.75 * P, 0.03)
    four = bool(k_cov >= 0.70 and k0m > 1.5 * max(k50, 0.12) and k0m > 1.6 * max(k25, 0.08))

    s_even = float(np.mean(s0[0::2])) if len(s0[0::2]) else 0.0
    s_odd = float(np.mean(s0[1::2])) if len(s0[1::2]) else 0.0
    sn_ratio = max(s_even, s_odd) / (min(s_even, s_odd) + 0.03)
    backbeat = bool(sn_ratio >= 1.18 and max(s_even, s_odd) >= 0.35)

    h0v = float(np.mean(h0_arr))
    h25 = mean_at(hat, beats + 0.25 * P, 0.03)
    h50 = mean_at(hat, beats + 0.5 * P, 0.03)
    h75 = mean_at(hat, beats + 0.75 * P, 0.03)
    hat16 = (h25 + h75) / (h0v + h50 + 1e-6)
    if hat16 >= 0.22:
        hat_kind = "sixteenth"
    elif hat16 >= 0.10:
        hat_kind = "mixed"
    elif h50 > 1.15 * h0v and h50 > 0.25:
        hat_kind = "offbeat8th"
    else:
        hat_kind = "sparse"

    # 贝斯
    bass_info = None
    bmode = None
    if bass is not None and len(bass) > sr * 3:
        Sb = np.abs(librosa.stft(bass, n_fft=2048, hop_length=hop_fast))
        fb = librosa.fft_frequencies(sr=sr, n_fft=2048)
        be = Sb[(fb >= 40) & (fb < 250)].sum(axis=0)
        ble = np.log1p(1000.0 * be)
        b_env = np.maximum(np.diff(ble, prepend=ble[:1]), 0.0)
        b_env = b_env / (np.percentile(b_env, 97) + 1e-9)
        b_on = mean_at(b_env, beats, 0.035)
        b_q = mean_at(b_env, beats + 0.25 * P, 0.03)
        b_h = mean_at(b_env, beats + 0.5 * P, 0.035)
        b_t = mean_at(b_env, beats + 0.75 * P, 0.03)
        sync = (b_q + b_h + b_t) / (3.0 * (b_on + 1e-6))
        bass_info = {"on": round(b_on, 2), "sync_ratio": round(float(sync), 2),
                     "level_db": round(float(20 * np.log10(np.sqrt(np.mean(bass ** 2)) + 1e-9)), 1)}
        if sync >= 0.85:
            bmode = "syncopated"
        elif sync >= 0.60:
            bmode = "loose"
        else:
            bmode = "straight"

    # 拍号（拍级特征滞后相关，4/4 先验）
    feat = np.stack([k0, s0, h0_arr], axis=1)

    def lagcorr(L):
        if len(feat) <= L + 4:
            return 0.0
        return float(np.corrcoef(feat[:-L].ravel(), feat[L:].ravel())[0, 1])

    c3, c4 = lagcorr(3), lagcorr(4)
    if c3 > c4 + 0.15 and c3 > 0.25:
        meter, meter_conf = "3/4", "medium"
    elif c4 > c3 + 0.08:
        meter, meter_conf = "4/4", "medium"
    else:
        meter, meter_conf = "4/4", "low"

    return {
        "source": "stems" if drums is not None else "mix",
        "bpm": round(float(bpm), 1), "beat_period": round(P, 3), "n_beats": int(len(beats)),
        "four_on_floor": four, "kick_coverage": round(k_cov, 2),
        "kick_on": round(k0m, 2), "kick_q": round(k25, 2), "kick_off": round(k50, 2), "kick_3q": round(k75, 2),
        "snare_backbeat": backbeat, "snare_back_ratio": round(float(sn_ratio), 2),
        "hat_on": round(h0v, 2), "hat_q": round(h25, 2), "hat_half": round(h50, 2), "hat_3q": round(h75, 2),
        "hat_16_ratio": round(float(hat16), 2), "hat_kind": hat_kind,
        "bass_mode": bmode, "bass": bass_info,
        "meter": meter, "meter_confidence": meter_conf,
        "lag_c3": round(c3, 2), "lag_c4": round(c4, 2),
    }


# ----------------------------------------------------------------------------
# 结构（能量分段 + 鼓组骤停检测），时间均换算为全曲绝对时间
# ----------------------------------------------------------------------------
def _seg_per_sec(vec, fps, n_sec):
    out = []
    for i in range(n_sec):
        a = int(i * fps)
        b = int((i + 1) * fps)
        if a >= len(vec):
            out.append(0.0)
        else:
            out.append(float(np.mean(vec[a:min(b, len(vec))])))
    return np.array(out)


def analyze_structure(rms_db, S, sr, hop, abs_offset=0.0, stems=None, drums_abs_offset=0.0):
    fps = sr / float(hop)
    dur = len(rms_db) / fps
    n_sec = int(dur)
    if n_sec < 8:
        return None
    sec_db = _seg_per_sec(rms_db, fps, n_sec)
    k = np.ones(3) / 3.0
    sm = np.convolve(sec_db, k, mode="same")
    med = float(np.median(sm))
    p10, p90 = np.percentile(sm, [10, 90])
    spread = float(p90 - p10)
    cen = librosa.feature.spectral_centroid(S=S, sr=sr)[0]
    sec_cen = _seg_per_sec(cen, fps, n_sec)

    flat = spread < 2.5
    sections = []
    summary = ""
    if flat:
        summary = ("能量分布很平稳（每秒能量波动约 %.1f dB），动态压缩明显；"
                   "未出现明显的段落能量落差" % spread)
    else:
        hi_thr = med + 0.25 * spread
        lo_thr = med - 0.35 * spread
        labs = ["H" if v > hi_thr else ("L" if v < lo_thr else "M") for v in sm]
        runs = []
        st = 0
        for i in range(1, len(labs) + 1):
            if i == len(labs) or labs[i] != labs[st]:
                runs.append([labs[st], st, i])
                st = i
        # 合并过短片段（<4s），反复迭代
        changed = True
        while changed and len(runs) > 1:
            changed = False
            for idx, r in enumerate(runs):
                if r[2] - r[1] < 4:
                    if idx == 0:
                        nb = 1
                    elif idx == len(runs) - 1:
                        nb = idx - 1
                    else:
                        left_len = runs[idx - 1][2] - runs[idx - 1][1]
                        right_len = runs[idx + 1][2] - runs[idx + 1][1]
                        nb = idx - 1 if left_len >= right_len else idx + 1
                    a, b = min(idx, nb), max(idx, nb)
                    new = [runs[nb][0], min(runs[a][1], r[1]), max(runs[b][2], r[2])]
                    runs[a:b + 1] = [new]
                    changed = True
                    break
        # 合并相邻同标签
        merged = []
        for r in runs:
            if merged and merged[-1][0] == r[0]:
                merged[-1][2] = r[2]
            else:
                merged.append(r)
        names = {"H": "高能段（全开）", "L": "低能段（收束）", "M": "中能段"}
        parts = []
        for r in merged:
            s0 = abs_offset + r[1]
            s1 = abs_offset + r[2]
            sections.append({"start": fmt_time(s0), "end": fmt_time(s1), "level": r[0],
                             "db": round(float(sec_db[r[1]:r[2]].mean()), 1)})
            parts.append("%s–%s %s" % (fmt_time(s0), fmt_time(s1), names[r[0]]))
        summary = " → ".join(parts)
        # 低能段是否伴随高频衰减（低通滤波感）
        low_runs = [r for r in merged if r[0] == "L"]
        high_runs = [r for r in merged if r[0] == "H"]
        if low_runs and high_runs:
            lc = float(np.mean([sec_cen[r[1]:r[2]].mean() for r in low_runs]))
            hc = float(np.mean([sec_cen[r[1]:r[2]].mean() for r in high_runs]))
            if lc < 0.82 * hc:
                summary += "；低能段高频明显衰减（类似低通滤波/收薄编配）"

    # 鼓组骤停 / 退出检测（基于鼓分轨）
    drum_drop = None
    if stems and stems.get("drums") is not None:
        dr = stems["drums"]
        d_n_sec = int(len(dr) / 22050)
        if d_n_sec >= 8:
            d_sec = _seg_per_sec(librosa.feature.rms(y=dr, hop_length=512)[0], 22050 / 512.0, d_n_sec)
            d_med = float(np.median(d_sec))
            if d_med > 1e-4:
                low = d_sec < 0.35 * d_med
                st = None
                for i in range(len(low) + 1):
                    cur = bool(low[i]) if i < len(low) else False
                    if cur and st is None:
                        st = i
                    elif not cur and st is not None:
                        if i - st >= 1:
                            drum_drop = (drums_abs_offset + st, drums_abs_offset + i)
                        st = None

    return {
        "summary": summary,
        "sections": sections,
        "flat": bool(flat),
        "spread_db": round(spread, 1),
        "abs_start": round(abs_offset, 1),
        "drum_drop": ({"start": fmt_time(drum_drop[0]), "end": fmt_time(drum_drop[1])} if drum_drop else None),
    }


# ----------------------------------------------------------------------------
# 结构化「风格描述」生成
# ----------------------------------------------------------------------------
GENRE_NAME = {
    "电子舞曲": "电子舞曲", "流行": "流行", "抒情慢歌": "抒情慢歌", "民谣 / 原声": "民谣/原声",
    "国风 / 古风": "国风/古风", "说唱 / Hip-Hop": "说唱/Hip-Hop", "R&B": "R&B", "摇滚": "摇滚",
    "史诗 / 电影感": "史诗/电影感配乐", "轻音乐 / 氛围": "氛围/轻音乐", "清新 / 轻快流行": "清新轻快流行",
}


def genre_title(label, energy_score):
    if label == "电子舞曲":
        return "活力电子舞曲" if energy_score >= 58 else "电子舞曲"
    if label == "流行":
        return "现代流行" if energy_score >= 50 else "抒情流行"
    if label == "国风 / 古风":
        return "国风/古风"
    return GENRE_NAME.get(label, label)


def build_vocal_text(vi):
    if vi is None:
        return "未能进行人声分轨（Demucs 不可用），无法判断人声有无与类型。"
    if not vi.get("present"):
        return ("未检测到明显人声：人声分轨能量 %.1f dB，远低于伴奏 %.1f dB，判断为纯器乐/纯伴奏。"
                % (vi["vocal_db"], vi["inst_db"]))
    ar = vi.get("active_ratio") or 0
    cont = "持续出现人声" if ar >= 0.75 else ("间歇出现人声（部分段落为纯器乐）" if ar >= 0.35 else "仅少量人声或人声点缀")
    g = vi.get("gender")
    med = vi.get("f0_median")
    reg = vi.get("register") or ""
    if g == "male" and med:
        gtxt = "估计为男声（%s，基频中位数约 %.0f Hz）" % (reg, med)
    elif g == "female" and med:
        gtxt = "估计为女声（%s，基频中位数约 %.0f Hz）" % (reg, med)
    elif med:
        gtxt = "人声类型不确定（基频中位数约 %.0f Hz）" % med
    else:
        gtxt = "人声类型不确定"
    return "分析片段内%s，%s；人声约占混音能量的 %d%%。" % (
        cont, gtxt, round((vi.get("energy_share") or 0) * 100))


def build_arrangement(label, rhythm, f, pent):
    e = f["energy"]
    cen = f["spectral_centroid_hz"]
    ac = f["acoustic_score"]
    parts = [genre_title(label, e) + "。"]
    if rhythm:
        rc = []
        if rhythm["four_on_floor"]:
            rc.append("四四拍底鼓落在每一拍、坚实有力")
        elif rhythm["kick_coverage"] >= 0.6 and rhythm["kick_on"] > 1.15 * rhythm["kick_off"]:
            rc.append("底鼓稳踩拍点，但非严格四拍（带切分变化）")
        elif rhythm["kick_coverage"] >= 0.6:
            rc.append("底鼓与军鼓交替支撑律动")
        else:
            rc.append("底鼓以错拍/切分型为主")
        if rhythm["snare_backbeat"]:
            rc.append("军鼓/拍手落在第 2、4 拍")
        hk = rhythm["hat_kind"]
        if hk == "sixteenth":
            rc.append("开闭镲以十六分音符贯穿，提供速度感")
        elif hk == "mixed":
            rc.append("踩镲以八分与十六分混合推进")
        elif hk == "offbeat8th":
            rc.append("八分反拍开镲推动律动")
        else:
            rc.append("镲片使用较克制")
        bm = rhythm.get("bass_mode")
        if bm == "syncopated":
            rc.append("切分贝斯与底鼓紧咬形成 Groove")
        elif bm == "loose":
            rc.append("贝斯偶有反拍切分")
        elif bm == "straight":
            rc.append("贝斯贴合底鼓行进")
        parts.append("，".join(rc) + "。")
    if cen > 2200:
        timbre = "主奏音色明亮、高频有攻击性"
    elif cen > 1400:
        timbre = "音色明亮度适中、中频饱满"
    else:
        timbre = "音色偏暗、以中低频为主"
    if ac < 45:
        tex = "整体电子合成质感强"
    elif ac > 68:
        tex = "原声乐器质感明显"
    else:
        tex = "电子与原声混合质感"
    tail = timbre + "，" + tex
    if pent > 0.78:
        tail += "；旋律呈明显五声音阶色彩（拟合度 %d%%）" % round(pent * 100)
    elif pent > 0.72:
        tail += "；旋律带一定五声倾向"
    parts.append(tail + "。")
    return "".join(parts)


def build_core_loop(rhythm, regularity):
    if not rhythm:
        return "未能从混音中提取稳定的节奏 Loop（律动较自由或以声学编配为主）。"
    elems = []
    if rhythm["four_on_floor"]:
        elems.append("四拍底鼓")
    elif rhythm["kick_coverage"] >= 0.6:
        elems.append("底鼓")
    else:
        elems.append("切分底鼓")
    if rhythm["snare_backbeat"]:
        elems.append("2/4 拍军鼓")
    elems.append({"sixteenth": "十六分开闭镲", "mixed": "八分/十六分踩镲",
                  "offbeat8th": "八分反拍开镲", "sparse": "稀疏镲片"}[rhythm["hat_kind"]])
    bm = rhythm.get("bass_mode")
    if bm == "syncopated":
        elems.append("切分贝斯")
    elif bm == "loose":
        elems.append("反拍贝斯")
    elif bm == "straight":
        elems.append("跟拍贝斯")
    txt = "＋".join(elems) + "构成"
    txt += ("全程反复沿用的不变骨架" if regularity >= 0.62 else "主要循环骨架")
    txt += "，各段落沿用同一律动型。"
    return txt


def build_mixing(bands, stereo, f):
    low_total = bands["sub"] + bands["bass"]
    if low_total >= 0.45:
        low_s = "低频突出（20–150Hz 能量占 %d%%）" % round(low_total * 100)
    elif low_total >= 0.33:
        low_s = "低频充足（20–150Hz 占 %d%%）" % round(low_total * 100)
    elif low_total >= 0.22:
        low_s = "低频适中（20–150Hz 占 %d%%）" % round(low_total * 100)
    else:
        low_s = "低频偏薄（20–150Hz 仅占 %d%%）" % round(low_total * 100)
    if stereo:
        lsr = stereo["low_side_ratio"]
        if lsr <= 0.10:
            low_s += "，低频居中干净"
        elif lsr >= 0.22:
            low_s += "，低频略偏宽、声场稍显松散"
        corr = stereo["corr"]
        if corr < 0.55:
            st = "立体声声场宽阔，乐器左右分离明显"
        elif corr < 0.78:
            st = "立体声声场宽度适中"
        else:
            st = "立体声偏集中/偏窄（左右相关度 %.2f），现代电子感略弱" % corr
    else:
        st = "单声道素材，无声场宽度信息"
    dr = f["dynamic_range_db"]
    if dr < 4.5:
        dyn = "动态压缩充分、整体响度饱满（动态范围约 %.1f dB），冲击力强" % dr
    elif dr < 8.0:
        dyn = "动态收放适中（动态范围约 %.1f dB）" % dr
    else:
        dyn = "保留较大动态起伏（动态范围约 %.1f dB），段落对比明显" % dr
    return "%s；%s；%s。" % (low_s, st, dyn)


def build_bullets(primary, top3, f, rhythm, vocal_info, structure, stereo, pent):
    pts = {}
    # 1) 人声
    if vocal_info is None:
        pts["人声"] = "未能进行人声分轨，无法判断人声类型与出现位置。"
    elif not vocal_info.get("present"):
        pts["人声"] = "纯器乐/无主唱人声（人声分轨能量 %.1f dB，低于伴奏 %.1f dB）。" % (
            vocal_info["vocal_db"], vocal_info["inst_db"])
    else:
        ar = vocal_info.get("active_ratio") or 0
        cont = "持续出现" if ar >= 0.75 else ("间歇出现" if ar >= 0.35 else "少量点缀")
        g = vocal_info.get("gender")
        med = vocal_info.get("f0_median")
        reg = vocal_info.get("register") or ""
        if g == "male" and med:
            gtxt = "估计为男声（%s，基频中位约 %.0f Hz）" % (reg, med)
        elif g == "female" and med:
            gtxt = "估计为女声（%s，基频中位约 %.0f Hz）" % (reg, med)
        elif med:
            gtxt = "人声类型不确定（基频中位约 %.0f Hz）" % med
        else:
            gtxt = "人声类型不确定"
        pts["人声"] = "分析片段内%s，%s；人声约占混音能量 %d%%，混音位置居中。" % (
            cont, gtxt, round((vocal_info.get("energy_share") or 0) * 100))
    # 2) 律动
    if rhythm:
        if rhythm["four_on_floor"]:
            ktxt = "four-on-the-floor 四拍底鼓"
        elif rhythm["kick_coverage"] >= 0.6 and rhythm["kick_on"] > 1.15 * rhythm["kick_off"]:
            ktxt = "底鼓稳踩拍点（带切分变化）"
        elif rhythm["kick_coverage"] >= 0.6:
            ktxt = "底鼓与军鼓交替"
        else:
            ktxt = "错拍/切分底鼓"
        seg = "约 %d BPM、%s；%s" % (round(f["bpm"]), rhythm["meter"], ktxt)
        if rhythm["snare_backbeat"]:
            seg += "＋第 2、4 拍军鼓"
        hk_txt = {"sixteenth": "十六分开闭镲", "mixed": "八分/十六分踩镲",
                  "offbeat8th": "八分反拍开镲", "sparse": "稀疏镲片"}[rhythm["hat_kind"]]
        seg += "＋" + hk_txt
        if rhythm.get("bass_mode") == "syncopated":
            seg += "＋切分贝斯"
        reg = f["rhythm_regularity"]
        seg += "；节奏%s，舞曲感 %d 分。" % (
            "规整稳定" if reg >= 0.62 else ("较稳" if reg >= 0.45 else "较自由"), f["danceability"])
        pts["律动"] = seg
    else:
        pts["律动"] = "约 %d BPM；未能提取清晰鼓型。" % round(f["bpm"])
    # 3) 结构
    if structure:
        st = structure["summary"]
        dd = structure.get("drum_drop")
        if dd:
            st += "；鼓组在 %s–%s 短暂退出（疑似 Break/留白）" % (dd["start"], dd["end"])
        st += "。"
        pts["结构"] = st
    else:
        pts["结构"] = f.get("curve_summary", "能量分布平稳") + "。"
    # 4) 色彩
    cen = f["spectral_centroid_hz"]
    if cen > 2200:
        tone = "明亮偏电子"
    elif cen > 1400:
        tone = "温暖平衡"
    else:
        tone = "低沉厚实"
    ac = f["acoustic_score"]
    if ac < 45:
        tex = "电子合成质感强"
    elif ac > 68:
        tex = "原声乐器质感明显"
    else:
        tex = "电子与原声混合质感"
    s = "整体音色%s，%s" % (tone, tex)
    if pent > 0.78:
        s += "；五声音阶拟合度 %d%%，东方/国风旋律色彩明显" % round(pent * 100)
    elif pent > 0.72:
        s += "；带一定五声旋律倾向（拟合度 %d%%）" % round(pent * 100)
    s += "；%s。" % ("小调色彩，氛围更内敛偏暗" if f["mode"] == "minor" else "大调色彩，整体更明亮")
    if stereo:
        s += "声场%s。" % ("宽阔" if stereo["corr"] < 0.55 else ("适中" if stereo["corr"] < 0.78 else "偏集中"))
    if top3 and len(top3) > 1 and (top3[0]["score"] - top3[1]["score"]) < 14:
        s += "风格以%s为主，兼有%s质感。" % (primary["label"], GENRE_NAME.get(top3[1]["label"], top3[1]["label"]))
    pts["色彩"] = s
    return [
        {"label": "人声", "text": pts["人声"]},
        {"label": "律动", "text": pts["律动"]},
        {"label": "结构", "text": pts["结构"]},
        {"label": "色彩", "text": pts["色彩"]},
    ]


def build_sheet(title, duration, bpm, key_name, primary, top3, f, rhythm, vocal_info,
                structure, stereo, bands, pent):
    meter = rhythm["meter"] if rhythm else "4/4"
    vocal = build_vocal_text(vocal_info)
    arrangement = build_arrangement(primary["label"], rhythm, f, pent)
    core_loop = build_core_loop(rhythm, f["rhythm_regularity"])
    mixing = build_mixing(bands, stereo, f)
    points = build_bullets(primary, top3, f, rhythm, vocal_info, structure, stereo, pent)
    notes = ("注：时长、BPM、调性、频段分布、声场宽度、节奏型与人声分轨为音频信号实测/估计；"
             "拍号与人声类型为算法估计，结构标签为能量分段推断。Auto-Tune、烟嗓、和声叠层、"
             "民族乐器或具体采样等制作细节无法从混音中可靠识别，建议试听后人工补充。")
    md_lines = [
        "## 风格描述",
        "**歌名**：《%s》" % title,
        "**时长**：%s" % fmt_time(duration),
        "**BPM**：%d｜**拍号**：%s｜**调性**：%s" % (int(round(bpm)), meter, key_name),
        "**人声**：%s" % vocal,
        "**编曲风格**：%s" % arrangement,
        "**核心采样/节奏Loop（全曲复用）**：%s" % core_loop,
        "**混音要求**：%s" % mixing,
        "",
    ]
    for p in points:
        md_lines.append("- **%s**：%s" % (p["label"], p["text"]))
    md_lines += ["", "> " + notes]
    markdown = "\n".join(md_lines)
    return {
        "title": title,
        "duration": fmt_time(duration),
        "bpm": int(round(bpm)),
        "meter": meter,
        "key": key_name,
        "vocal": vocal,
        "arrangement": arrangement,
        "core_loop": core_loop,
        "mixing": mixing,
        "points": points,
        "notes": notes,
        "markdown": markdown,
        "vocal_info": vocal_info,
        "structure": structure,
        "rhythm": rhythm,
        "stereo": stereo,
    }


# ----------------------------------------------------------------------------
# 主流程
# ----------------------------------------------------------------------------
def analyze(path, original_name=""):
    wav_path = None
    try:
        wav_path, clip_len, total_dur, clip_start = decode_audio(path, clip_seconds=60)
        y, sr = librosa.load(wav_path, sr=22050, mono=False)
    except Exception as e:
        raise RuntimeError("读取音频失败: %s" % e)
    finally:
        if wav_path and os.path.exists(wav_path):
            try:
                os.unlink(wav_path)
            except Exception:
                pass

    # ---- 立体声 / 单声道 ----
    stereo_arr = None
    if y.ndim == 2 and y.shape[0] >= 2:
        left, right = y[0], y[1]
        mid = (left + right) / 2.0
        side = (left - right) / 2.0
        stereo_arr = (left, right, side)
    else:
        mid = y[0] if y.ndim == 2 else y
        side = None
    mid = np.ascontiguousarray(mid, dtype=np.float32)

    dur = float(len(mid)) / sr
    duration = float(total_dur or dur)
    if dur < 2.0:
        raise RuntimeError("音频过短（不足 2 秒），无法分析")

    # ---- STFT（频段 / 频谱特征共用）----
    hop = 512
    n_fft = 2048
    S_amp = np.abs(librosa.stft(mid, n_fft=n_fft, hop_length=hop))
    freqs = librosa.fft_frequencies(sr=sr, n_fft=n_fft)
    Pw = S_amp ** 2

    # ---- 立体声指标 ----
    stereo_info = None
    if stereo_arr is not None:
        left, right, side = stereo_arr
        e_mid = float(np.mean(mid.astype(np.float64) ** 2))
        e_side = float(np.mean(side.astype(np.float64) ** 2))
        corr = float(np.corrcoef(left, right)[0, 1])
        if not math.isfinite(corr):
            corr = 1.0
        S_side = np.abs(librosa.stft(np.ascontiguousarray(side, dtype=np.float32),
                                     n_fft=n_fft, hop_length=hop)) ** 2
        lowm = (freqs >= 20) & (freqs < 140)
        low_mid_e = float(Pw[lowm].sum())
        low_side_e = float(S_side[lowm].sum())
        low_side_ratio = low_side_e / (low_mid_e + low_side_e + 1e-12)
        stereo_info = {
            "corr": round(corr, 3),
            "side_ratio": round(e_side / (e_mid + e_side + 1e-12), 3),
            "low_side_ratio": round(low_side_ratio, 3),
            "width_score": int(round(100 * clamp((1.0 - corr) / 0.8))),
        }

    # ---- 频段能量占比 ----
    tot_e = float(Pw.sum()) + 1e-12
    band_defs = {"sub": (20, 60), "bass": (60, 150), "lowmid": (150, 500),
                 "mid": (500, 2000), "high": (2000, 6000), "air": (6000, 11000)}
    bands = {}
    for k, (lo, hi) in band_defs.items():
        m = (freqs >= lo) & (freqs < hi)
        bands[k] = round(float(Pw[m].sum()) / tot_e, 3)

    # ---- 和声/打击分离 ----
    try:
        y_h, y_p = librosa.effects.hpss(mid)
        e_h = float(np.mean(y_h ** 2))
        e_p = float(np.mean(y_p ** 2))
        harmonic_ratio = e_h / (e_h + e_p + 1e-12)
        percussive_ratio = 1.0 - harmonic_ratio
    except Exception:
        harmonic_ratio, percussive_ratio = 0.75, 0.25

    # ---- 响度与动态 ----
    rms = librosa.feature.rms(y=mid, hop_length=hop)[0]
    rms_db = 20.0 * np.log10(np.maximum(rms, 1e-9))
    loudness_db = float(np.mean(rms_db))
    dyn_range = float(np.percentile(rms_db, 95) - np.percentile(rms_db, 10))

    # ---- 节奏 ----
    onset_env = librosa.onset.onset_strength(y=mid, sr=sr, hop_length=hop)
    try:
        tempo_raw, beats = librosa.beat.beat_track(onset_envelope=onset_env, sr=sr, hop_length=hop, units="time")
        bpm = float(np.atleast_1d(tempo_raw)[0])
    except Exception:
        bpm, beats = 0.0, np.array([])
    if bpm <= 0 or not math.isfinite(bpm):
        bpm = 100.0
    bpm = fold_bpm(bpm)

    beats = np.asarray(beats, dtype=float)
    if len(beats) >= 4:
        iv = np.diff(beats)
        cv = float(np.std(iv) / (np.mean(iv) + 1e-9))
        regularity = clamp(1.0 - cv * 2.2)
    else:
        regularity = 0.3
    beat_frames = librosa.time_to_frames(beats, sr=sr, hop_length=hop) if len(beats) else np.array([], dtype=int)
    env_mean = float(np.mean(onset_env) + 1e-9)
    if len(beat_frames):
        valid = beat_frames[(beat_frames >= 0) & (beat_frames < len(onset_env))]
        beat_strength = clamp(float(np.mean(onset_env[valid]) / env_mean) / 2.2) if len(valid) else 0.4
    else:
        beat_strength = 0.4

    onsets = librosa.onset.onset_detect(y=mid, sr=sr, hop_length=hop, units="time", backtrack=True)
    onset_rate = float(len(onsets)) / max(dur, 1e-6)

    # ---- 频谱特征 ----
    centroid = float(np.mean(librosa.feature.spectral_centroid(S=S_amp, sr=sr)))
    try:
        rolloff = float(np.mean(librosa.feature.spectral_rolloff(S=S_amp, sr=sr, roll_percent=0.85)))
    except Exception:
        rolloff = centroid * 2.0
    flatness = float(np.mean(librosa.feature.spectral_flatness(S=S_amp)))
    zcr = float(np.mean(librosa.feature.zero_crossing_rate(y=mid, hop_length=hop)))

    # ---- 调性 ----
    try:
        chroma = librosa.feature.chroma_cqt(y=y_h, sr=sr, hop_length=1024)
        chroma_mean = chroma.mean(axis=1)
        key_root, key_mode, key_conf, key_corr = estimate_key(chroma_mean)
        pent = pentatonic_fit(chroma_mean)
    except Exception:
        key_root, key_mode, key_conf, key_corr, pent = "C", "major", 0.1, 0.0, 0.5

    # ---- 能量曲线（8 段）----
    seg_rms = []
    n_seg = 8
    seg_len = max(1, len(rms) // n_seg)
    for i in range(n_seg):
        part = rms[i * seg_len:(i + 1) * seg_len] if i < n_seg - 1 else rms[i * seg_len:]
        seg_rms.append(float(np.mean(part)) if len(part) else 0.0)
    mx = max(seg_rms) if max(seg_rms) > 0 else 1.0
    energy_curve = [round(clamp(v / mx), 2) for v in seg_rms]

    # ---- 派生指标（0~100）----
    loud_norm = clamp((loudness_db - (-34.0)) / 22.0)
    tempo_norm = clamp((bpm - 60.0) / 100.0)
    bright_norm = clamp((centroid - 700.0) / 4000.0)
    onset_norm = clamp(onset_rate / 5.0)

    energy_score = 100.0 * clamp(0.34 * loud_norm + 0.24 * tempo_norm + 0.24 * clamp(percussive_ratio / 0.6)
                                 + 0.18 * onset_norm)
    tempo_dance = math.exp(-((bpm - 115.0) / 48.0) ** 2)
    dance_score = 100.0 * clamp(0.42 * tempo_dance + 0.30 * regularity + 0.18 * beat_strength
                                + 0.10 * clamp(percussive_ratio / 0.5))
    major_bonus = 0.32 if key_mode == "major" else 0.14
    valence_score = 100.0 * clamp(major_bonus + 0.30 * bright_norm + 0.20 * tempo_norm
                                  + 0.18 * clamp(flatness / 0.004))
    acoustic_score = 100.0 * clamp(0.55 * harmonic_ratio + 0.25 * (1.0 - clamp(flatness / 0.004))
                                   + 0.20 * (1.0 - clamp(centroid / 3500.0)))

    # ---- 风格候选打分 ----
    candidates = []

    def add(label, phrase, raw, max_raw):
        candidates.append({
            "label": label,
            "phrase": phrase,
            "raw": float(raw),
            "score": int(round(100.0 * clamp(raw / max_raw) ** 0.85)),
        })

    # 1. 电子舞曲
    r = 0.0
    r += 2.0 if 116 <= bpm <= 148 else (1.0 if 100 <= bpm <= 155 else 0.0)
    r += 1.2 if percussive_ratio > 0.34 else 0.0
    r += 1.0 if regularity > 0.72 else (0.5 if regularity > 0.55 else 0.0)
    r += 1.0 if centroid > 2100 else (0.4 if centroid > 1600 else 0.0)
    r += 1.0 if dance_score > 62 else 0.0
    r += 0.6 if flatness > 0.0015 else 0.0
    r += 0.6 if energy_score > 62 else 0.0
    add("电子舞曲", "energetic electronic dance music, four-on-the-floor kick, punchy snare on 2 and 4, "
                 "crisp hi-hats, syncopated synth bass, bright aggressive lead synth", r, 7.4)

    # 2. 流行
    r = 0.0
    r += 1.6 if 88 <= bpm <= 128 else 0.0
    r += 1.0 if 0.5 <= dance_score / 100.0 else 0.0
    r += 1.0 if 1400 <= centroid <= 3000 else (0.4 if 1000 <= centroid <= 3600 else 0.0)
    r += 1.0 if regularity > 0.6 else 0.0
    r += 1.0 if 0.2 <= percussive_ratio <= 0.5 else 0.0
    r += 0.6 if 45 <= valence_score <= 85 else 0.0
    add("流行", "modern pop song, catchy melody, polished production, clean drums, "
               "warm bass, bright instrumentation", r, 6.2)

    # 3. 抒情 / 慢歌
    r = 0.0
    r += 2.0 if bpm < 86 else (1.0 if bpm < 96 else 0.0)
    r += 1.2 if harmonic_ratio > 0.78 else 0.0
    r += 1.0 if energy_score < 58 else 0.0
    r += 1.0 if percussive_ratio < 0.3 else 0.0
    r += 0.8 if valence_score < 55 else 0.0
    r += 0.6 if centroid < 1900 else 0.0
    add("抒情慢歌", "emotional pop ballad, gentle piano, warm strings, soft vocal, "
                 "slow tempo, intimate and melancholic mood", r, 6.6)

    # 4. 民谣 / 原声
    r = 0.0
    r += 1.4 if 68 <= bpm <= 112 else 0.0
    r += 1.4 if harmonic_ratio > 0.82 else 0.0
    r += 1.2 if percussive_ratio < 0.28 else 0.0
    r += 1.0 if centroid < 1800 else 0.0
    r += 0.9 if pent > 0.74 else 0.0
    r += 0.6 if flatness < 0.0012 else 0.0
    r += 0.5 if dyn_range > 5 else 0.0
    add("民谣 / 原声", "acoustic folk, fingerpicked acoustic guitar, natural warm timbre, "
                    "gentle tempo, storytelling mood", r, 7.0)

    # 5. 国风 / 古风
    r = 0.0
    r += 2.2 if pent > 0.80 else (1.2 if pent > 0.74 else 0.0)
    r += 1.0 if harmonic_ratio > 0.76 else 0.0
    r += 0.9 if 60 <= bpm <= 108 else (0.3 if 108 < bpm <= 125 else 0.0)
    r += 0.9 if percussive_ratio < 0.34 else 0.0
    r += 0.8 if 1100 <= centroid <= 2600 else 0.0
    r += 0.6 if key_mode == "minor" else 0.2
    r += 0.6 if flatness < 0.002 else 0.0
    add("国风 / 古风", "Chinese traditional style, guzheng, bamboo flute and erhu timbre, "
                    "pentatonic melody, poetic, elegant, ancient Chinese atmosphere", r, 7.0)

    # 6. 说唱 / Hip-Hop
    r = 0.0
    r += 2.0 if 76 <= bpm <= 106 else 0.0
    r += 1.4 if percussive_ratio > 0.38 else 0.0
    r += 1.1 if onset_rate > 2.4 else 0.0
    r += 1.0 if regularity > 0.65 else 0.0
    r += 0.6 if centroid < 2300 else 0.0
    r += 0.5 if beat_strength > 0.55 else 0.0
    add("说唱 / Hip-Hop", "hip-hop beat, boom-bap / trap drums, deep 808 bass, "
                       "punchy rhythm, confident groove", r, 6.6)

    # 7. R&B
    r = 0.0
    r += 1.5 if 64 <= bpm <= 102 else 0.0
    r += 1.0 if 0.2 <= percussive_ratio <= 0.42 else 0.0
    r += 1.0 if harmonic_ratio > 0.72 else 0.0
    r += 0.9 if 900 <= centroid <= 2400 else 0.0
    r += 0.8 if dyn_range > 4.5 else 0.0
    r += 0.7 if flatness < 0.0018 else 0.0
    r += 0.5 if 30 <= valence_score <= 68 else 0.0
    add("R&B", "smooth R&B, mellow electric piano, laid-back groove, sensual warm vocal, "
               "late-night chill mood", r, 6.4)

    # 8. 摇滚
    r = 0.0
    r += 1.6 if 108 <= bpm <= 170 else 0.5
    r += 1.8 if percussive_ratio > 0.42 else 0.0
    r += 1.0 if centroid > 2200 else 0.0
    r += 1.0 if energy_score > 64 else 0.0
    r += 0.7 if harmonic_ratio > 0.55 else 0.0
    r += 0.5 if zcr > 0.08 else 0.0
    add("摇滚", "rock band, driving drums, distorted electric guitars, powerful bass, "
               "energetic live feel", r, 6.6)

    # 9. 史诗 / 电影感
    r = 0.0
    r += 1.0 if bpm <= 105 else 0.0
    r += 1.8 if dyn_range > 9 else (0.7 if dyn_range > 6 else 0.0)
    r += 1.2 if harmonic_ratio > 0.75 else 0.0
    r += 0.8 if centroid < 2000 else 0.0
    r += 0.8 if key_mode == "minor" else 0.2
    r += 0.7 if duration > 120 else 0.3
    r += 0.6 if energy_score > 45 else 0.0
    add("史诗 / 电影感", "epic cinematic score, orchestral strings, big percussion, "
                       "dramatic build-up, heroic and grand atmosphere", r, 6.9)

    # 10. 轻音乐 / 氛围
    r = 0.0
    r += 1.5 if harmonic_ratio > 0.86 else 0.0
    r += 1.5 if percussive_ratio < 0.22 else 0.0
    r += 1.0 if flatness < 0.0014 else 0.0
    r += 1.0 if bpm < 92 else 0.0
    r += 0.7 if centroid < 1700 else 0.0
    r += 0.6 if energy_score < 55 else 0.0
    add("轻音乐 / 氛围", "ambient instrumental, soft pads, gentle texture, calm and spacious, "
                        "meditative mood", r, 6.3)

    # 11. 清新 / 轻快流行
    r = 0.0
    r += 1.2 if 96 <= bpm <= 132 else 0.0
    r += 1.0 if centroid > 2100 else 0.0
    r += 1.2 if key_mode == "major" else 0.0
    r += 1.0 if 0.22 <= percussive_ratio <= 0.45 else 0.0
    r += 0.9 if valence_score > 58 else 0.0
    r += 0.5 if regularity > 0.58 else 0.0
    add("清新 / 轻快流行", "fresh upbeat pop, bright acoustic guitar and synth, youthful and sunny, "
                         "catchy light groove", r, 5.8)

    candidates.sort(key=lambda x: x["score"], reverse=True)
    primary = candidates[0]
    top3 = candidates[:3]

    # ---- 生成英文风格提示词 ----
    key_name = "%s %s" % (key_root, key_mode)
    bright_word = "bright" if centroid > 2200 else ("warm" if centroid > 1300 else "soft dark")
    perc_word = "prominent punchy drums" if percussive_ratio > 0.36 else (
        "light drums" if percussive_ratio < 0.24 else "steady drums")
    energy_word = "high-energy" if energy_score > 65 else ("mid-energy" if energy_score > 42 else "low-energy, calm")
    pent_word = ", pentatonic melody" if pent > 0.76 else ""
    extra = []
    if valence_score > 62:
        extra.append("bright, uplifting mood")
    elif valence_score < 42:
        extra.append("moody, melancholic mood")
    if dance_score > 65:
        extra.append("danceable groove")
    if dyn_range > 9:
        extra.append("wide dynamic range")
    extra_txt = (", " + ", ".join(extra)) if extra else ""
    generated_style = ("%s, %d BPM, %s key, %s, %s, %s%s%s, high-quality studio production, wide stereo"
                       % (primary["phrase"], int(round(bpm)), key_name, energy_word, bright_word,
                          perc_word, pent_word, extra_txt))

    # ---- 中文描述 ----
    tempo_desc = "慢速" if bpm < 80 else ("中速" if bpm < 112 else ("中快" if bpm < 135 else "快速"))
    energy_desc = "能量偏高" if energy_score > 65 else ("能量适中" if energy_score > 42 else "能量偏柔")
    mood_desc = "明亮积极" if valence_score > 62 else ("略带忧郁/内敛" if valence_score < 42 else "情绪平衡")
    rhythm_desc = "节奏规整、律动感强" if regularity > 0.72 else ("节奏较稳" if regularity > 0.5 else "节奏较自由")
    timbre_desc = "音色明亮偏电子" if centroid > 2200 else ("音色温暖自然" if centroid > 1300 else "音色低沉厚实")
    perc_desc = "打击乐突出" if percussive_ratio > 0.36 else ("鼓点较轻" if percussive_ratio < 0.24 else "鼓点适中")
    dyn_desc = "动态起伏较大" if dyn_range > 9 else ("动态有一定起伏" if dyn_range > 5 else "动态较平缓")
    pent_desc = "；旋律呈现明显的五声音阶色彩" if pent > 0.80 else ("" if pent < 0.72 else "；旋律带一定五声倾向")
    mode_cn = "大调" if key_mode == "major" else "小调"
    second_txt = ""
    if len(top3) > 1 and top3[0]["score"] - top3[1]["score"] < 12:
        second_txt = "，同时带有%s的质感" % top3[1]["label"]

    description = (
        "这段音频整体接近「%s」风格%s。约 %d BPM，%s，%s；%s，%s，%s。"
        "调性判断为 %s %s（置信度 %.0f%%）%s。"
        "能量 %d、律动 %d、情绪明亮度 %d，%s。"
        % (primary["label"], second_txt, int(round(bpm)), tempo_desc, rhythm_desc,
           timbre_desc, perc_desc, energy_desc, key_root, mode_cn, key_conf * 100,
           pent_desc, int(round(energy_score)), int(round(dance_score)),
           int(round(valence_score)), mood_desc)
    )

    first_half = float(np.mean(energy_curve[:4]))
    second_half = float(np.mean(energy_curve[4:]))
    if second_half > first_half + 0.12:
        curve_desc = "能量由前半段向后半段递进增强"
    elif first_half > second_half + 0.12:
        curve_desc = "前半段较饱满，后半段逐渐收束"
    else:
        curve_desc = "整体能量分布较平稳"

    tags = [c["label"] for c in top3 if c["score"] >= max(38, primary["score"] - 28)]
    feature_tags = []
    feature_tags.append("高能量" if energy_score > 65 else ("舒缓" if energy_score < 42 else "中等能量"))
    feature_tags.append("律动感强" if dance_score > 65 else ("节奏平稳" if regularity > 0.55 else "节奏自由"))
    feature_tags.append("音色明亮" if centroid > 2200 else ("温暖柔和" if centroid > 1300 else "低沉厚重"))
    feature_tags.append("原声质感" if acoustic_score > 68 else ("电子质感" if acoustic_score < 45 else "混合质感"))
    if pent > 0.80:
        feature_tags.append("五声旋律")
    feature_tags.append("小调色彩" if key_mode == "minor" else "大调色彩")

    features = {
        "bpm": round(bpm, 1),
        "key": key_name,
        "key_root": key_root,
        "mode": key_mode,
        "mode_confidence": round(key_conf, 2),
        "loudness_db": round(loudness_db, 1),
        "dynamic_range_db": round(dyn_range, 1),
        "spectral_centroid_hz": round(centroid),
        "brightness": round(bright_norm, 2),
        "harmonic_ratio": round(harmonic_ratio, 2),
        "percussive_ratio": round(percussive_ratio, 2),
        "rhythm_regularity": round(regularity, 2),
        "beat_strength": round(beat_strength, 2),
        "onset_rate": round(onset_rate, 2),
        "danceability": int(round(dance_score)),
        "energy": int(round(energy_score)),
        "valence": int(round(valence_score)),
        "acoustic_score": int(round(acoustic_score)),
        "pentatonic_fit": round(pent, 2),
        "energy_curve": energy_curve,
        "curve_summary": curve_desc,
        "bands": bands,
        "stereo": stereo_info,
    }

    # ---- Demucs 分轨（人声 / 鼓 / 贝斯）----
    stem_info = None
    rhythm = None
    vocal_info = None
    structure = None
    try:
        stem_info = separate_stems(path, duration)
    except Exception:
        stem_info = None
    if stem_info is not None:
        stems = stem_info["stems"]
        try:
            vocal_info = analyze_vocal(stems)
        except Exception:
            vocal_info = None
        try:
            rhythm = analyze_rhythm(stem_info["mix"], stems)
        except Exception:
            rhythm = None
    if rhythm is None:
        try:
            rhythm = analyze_rhythm(mid, None)
        except Exception:
            rhythm = None
    try:
        structure = analyze_structure(
            rms_db, S_amp, sr, hop, abs_offset=clip_start,
            stems=(stem_info["stems"] if stem_info else None),
            drums_abs_offset=(stem_info["start"] if stem_info else 0.0))
    except Exception:
        structure = None

    # BPM 以节奏分析的拍点为准（更精确），否则用 beat_track 结果
    if rhythm and rhythm.get("bpm"):
        bpm = float(rhythm["bpm"])
        features["bpm"] = round(bpm, 1)

    # ---- 结构化「风格描述」----
    title = os.path.splitext(os.path.basename(original_name or path))[0].strip()
    if not title or title.upper().startswith("MSREF_"):
        title = "未命名参考"
    sheet = build_sheet(title, duration, bpm, key_name, primary, top3, features,
                        rhythm, vocal_info, structure, stereo_info, bands, pent)

    return {
        "ok": True,
        "schema": SCHEMA,
        "engine": "librosa %s%s" % (getattr(librosa, "__version__", "?"),
                                    (" + demucs(%s)" % stem_info["device"]) if stem_info else ""),
        "file": original_name or os.path.basename(path),
        "duration": round(duration, 1),
        "analyzed_seconds": round(float(dur), 1),
        "features": features,
        "style": {
            "primary": primary["label"],
            "tags": tags,
            "feature_tags": feature_tags,
            "description": description,
            "generated_style": generated_style,
            "candidates": [{"label": c["label"], "score": c["score"]} for c in top3],
        },
        "sheet": sheet,
        "sheet_markdown": sheet["markdown"],
    }


if __name__ == "__main__":
    # 复用本脚本环境做整首歌人声分离（供 LRC 对齐使用）：
    #   python audio_analyzer.py --vocal-stem <输入音频> <输出人声 wav>
    if len(sys.argv) >= 4 and sys.argv[1] == "--vocal-stem":
        in_p, out_p = sys.argv[2], sys.argv[3]
        if not os.path.exists(in_p):
            die("音频文件不存在")
        try:
            print(json.dumps(extract_vocal_stem(in_p, out_p), ensure_ascii=False))
        except Exception as e:
            die(str(e))
        sys.exit(0)
    if len(sys.argv) < 2:
        die("缺少音频文件路径")
    audio_path = sys.argv[1]
    orig = sys.argv[2] if len(sys.argv) > 2 else ""
    if not os.path.exists(audio_path):
        die("音频文件不存在")
    try:
        result = analyze(audio_path, orig)
        print(json.dumps(result, ensure_ascii=False))
    except Exception as e:
        die(str(e))
