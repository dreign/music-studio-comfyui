# -*- coding: utf-8 -*-
"""
参考音频风格分析器（在 ComfyUI 的 Python 环境中运行，依赖 librosa / numpy / scipy）

用法:
    <venv-python> audio_analyzer.py <audio_file> [original_name]
输出:
    stdout 打印一份 JSON，包含音频特征、风格判断、解读描述与可套用的风格提示词

分析维度:
  BPM / 调性(大小调) / 能量 / 动态范围 / 明亮度 / 节奏规律性 /
  打击-和声比例 / 起音密度 / 舞曲感 / 情绪倾向 / 五声性 / 能量曲线
"""
import sys, os, json, subprocess, tempfile, warnings, math
warnings.filterwarnings("ignore")

import numpy as np

try:
    import librosa
except Exception as e:
    print(json.dumps({"ok": False, "error": "无法导入 librosa: %s" % e}, ensure_ascii=False))
    sys.exit(0)


def die(msg):
    print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False))
    sys.exit(0)


def clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, float(x)))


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
    """用 ffmpeg 截取歌曲较有代表性的中段并解码为 22050Hz 单声道 wav。
    返回 (临时 wav 路径, 实际截取秒数, 音频总时长)。"""
    total = probe_duration(path)
    start = 0.0
    if total > clip_seconds + 15:
        start = round(total * 0.22, 2)   # 跳过开头引子，取歌曲主体
    tmp = tempfile.NamedTemporaryFile(prefix="msana_", suffix=".wav", delete=False)
    tmp_path = tmp.name
    tmp.close()
    cmd = ["ffmpeg", "-v", "error", "-y", "-ss", str(start), "-i", path,
           "-t", str(clip_seconds), "-ac", "1", "-ar", "22050", tmp_path]
    try:
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60)
    except Exception as e:
        try:
            os.unlink(tmp_path)
        except Exception:
            pass
        raise RuntimeError("ffmpeg 解码失败: %s" % e)
    return tmp_path, clip_seconds, (total or clip_seconds)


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
    major_penta = [0, 2, 4, 7, 9]   # 宫商角徵羽(大调五声)
    minor_penta = [0, 3, 5, 7, 10]  # 小调五声
    total = float(np.sum(chroma_mean) + 1e-9)
    best = 0.0
    for root in range(12):
        for scale in (major_penta, minor_penta):
            idx = [(root + i) % 12 for i in scale]
            ratio = float(np.sum(chroma_mean[idx])) / total
            if ratio > best:
                best = ratio
    return best


def analyze(path, original_name=""):
    wav_path = None
    try:
        wav_path, clip_len, total_dur = decode_audio(path, clip_seconds=60)
        y, sr = librosa.load(wav_path, sr=22050, mono=True)
    except Exception as e:
        raise RuntimeError("读取音频失败: %s" % e)
    finally:
        if wav_path and os.path.exists(wav_path):
            try:
                os.unlink(wav_path)
            except Exception:
                pass

    dur = float(len(y)) / sr
    duration = float(total_dur or dur)
    if dur < 2.0:
        raise RuntimeError("音频过短（不足 2 秒），无法分析")

    # ---- 和声/打击分离 ----
    try:
        y_h, y_p = librosa.effects.hpss(y)
        e_h = float(np.mean(y_h ** 2))
        e_p = float(np.mean(y_p ** 2))
        harmonic_ratio = e_h / (e_h + e_p + 1e-12)
        percussive_ratio = 1.0 - harmonic_ratio
    except Exception:
        harmonic_ratio, percussive_ratio = 0.75, 0.25

    # ---- 响度与动态 ----
    hop = 512
    rms = librosa.feature.rms(y=y, hop_length=hop)[0]
    rms_db = 20.0 * np.log10(np.maximum(rms, 1e-9))
    loudness_db = float(np.mean(rms_db))
    dyn_range = float(np.percentile(rms_db, 95) - np.percentile(rms_db, 10))

    # ---- 节奏 ----
    onset_env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    try:
        tempo_raw, beats = librosa.beat.beat_track(onset_envelope=onset_env, sr=sr, hop_length=hop, units="time")
        bpm = float(np.atleast_1d(tempo_raw)[0])
    except Exception:
        bpm, beats = 0.0, np.array([])
    if bpm <= 0 or not math.isfinite(bpm):
        bpm = 100.0
    # 折叠到常见区间，避免倍速/半速误判
    while bpm > 170:
        bpm /= 2.0
    while bpm < 65:
        bpm *= 2.0

    beats = np.asarray(beats, dtype=float)
    if len(beats) >= 4:
        iv = np.diff(beats)
        cv = float(np.std(iv) / (np.mean(iv) + 1e-9))
        regularity = clamp(1.0 - cv * 2.2)
    else:
        regularity = 0.3
    # 拍点是否落在强起音上
    beat_frames = librosa.time_to_frames(beats, sr=sr, hop_length=hop) if len(beats) else np.array([], dtype=int)
    env_mean = float(np.mean(onset_env) + 1e-9)
    if len(beat_frames):
        valid = beat_frames[(beat_frames >= 0) & (beat_frames < len(onset_env))]
        beat_strength = clamp(float(np.mean(onset_env[valid]) / env_mean) / 2.2) if len(valid) else 0.4
    else:
        beat_strength = 0.4

    onsets = librosa.onset.onset_detect(y=y, sr=sr, hop_length=hop, units="time", backtrack=True)
    onset_rate = float(len(onsets)) / max(dur, 1e-6)

    # ---- 频谱特征 ----
    centroid = float(np.mean(librosa.feature.spectral_centroid(y=y, sr=sr, hop_length=hop)))
    try:
        rolloff = float(np.mean(librosa.feature.spectral_rolloff(y=y, sr=sr, hop_length=hop, roll_percent=0.85)))
    except Exception:
        rolloff = centroid * 2.0
    flatness = float(np.mean(librosa.feature.spectral_flatness(y=y, hop_length=hop)))
    zcr = float(np.mean(librosa.feature.zero_crossing_rate(y=y, hop_length=hop)))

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
    loud_norm = clamp((loudness_db - (-34.0)) / 22.0)        # -34dB..-12dB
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
    # 每项: (标签, 英文风格短语, 命中权重和, 得分)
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

    # 5. 国风 / 古风（五声性 + 原声 + 慢中速）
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

    # 去重：若第二名极其接近第一名，也在描述中提及
    # ---- 生成英文风格提示词 ----
    key_name = "%s %s" % (key_root, key_mode)
    bright_word = "bright" if centroid > 2200 else ("warm" if centroid > 1300 else "soft dark")
    perc_word = "prominent punchy drums" if percussive_ratio > 0.36 else ("light drums" if percussive_ratio < 0.24 else "steady drums")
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

    # 结构/能量走向描述
    first_half = float(np.mean(energy_curve[:4]))
    second_half = float(np.mean(energy_curve[4:]))
    if second_half > first_half + 0.12:
        curve_desc = "能量由前半段向后半段递进增强"
    elif first_half > second_half + 0.12:
        curve_desc = "前半段较饱满，后半段逐渐收束"
    else:
        curve_desc = "整体能量分布较平稳"

    # 标签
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
    }

    return {
        "ok": True,
        "engine": "librosa %s" % getattr(librosa, "__version__", "?"),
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
    }


if __name__ == "__main__":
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
