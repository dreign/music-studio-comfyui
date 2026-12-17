# -*- coding: utf-8 -*-
"""
MMS_FA 强制对齐独立脚本（在带 torch / torchaudio 的 ComfyUI Python 环境运行）

把已知歌词（中文 → 拼音，英文 → 字母）转成小写拉丁音素序列，用 Meta MMS_FA
（wav2vec2 + CTC，torchaudio.pipelines.MMS_FA）做强制对齐：
  - 文本是硬约束，模型只回答「每一帧唱到第几个音素」，不做语音识别、不猜词；
  - 以 20 秒窗口 + 2 秒上下文分块推理，长歌也不会爆显存；
  - 每个词（中文单字 / 英文单词）前插入 <star> 通配符，吸收拖腔、和声、即兴与间奏噪声；
  - 输出每一句歌词的起始时间（秒）、结束时间与置信度（平均音素概率）。

用法：
  python mms_aligner.py --audio <16k/任意采样率音频> --spec <歌词行 JSON 文件>
spec JSON: [{"text": "歌词行"}, ...]
stdout 最后一行输出 JSON：
  {"ok": true, "lines": [{"i": 0, "t": 1.23, "end": 4.56, "conf": 0.8, "words": 8, "first_word": "deng"}, ...], ...}
"""

import os
import sys
import re
import json
import math
import time
import shutil
import argparse
import subprocess
import unicodedata
from contextlib import nullcontext

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODEL_DIR = os.path.join(ROOT, "data", "models", "mms")
MODEL_FILE = os.path.join(MODEL_DIR, "model.pt")
SR = 16000
STRIDE = 320                 # wav2vec2 帧移：20ms
FRAME_SEC = STRIDE / float(SR)
FFMPEG = shutil.which("ffmpeg") or "ffmpeg"

_DIGITS = ("ling", "yi", "er", "san", "si", "wu", "liu", "qi", "ba", "jiu")
_HAN_RANGES = ((0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF))
_KANA_HANGUL = ((0x3040, 0x30FF), (0xAC00, 0xD7AF))


def log(msg):
    sys.stderr.write("[mms] %s\n" % msg)
    sys.stderr.flush()


def _is_han(ch):
    o = ord(ch)
    for a, b in _HAN_RANGES:
        if a <= o <= b:
            return True
    return False


def _is_kana_hangul(ch):
    o = ord(ch)
    for a, b in _KANA_HANGUL:
        if a <= o <= b:
            return True
    return False


def _clean_syllable(s):
    return re.sub(r"[^a-z']", "", str(s or "").lower())


def line_words(text):
    """一行歌词 → 罗马化词列表（每个中文单字一个拼音音节，英文按单词，数字按中文读法）。
    同时返回 (words, skipped_unsupported_chars)。"""
    out = []
    skipped = 0
    try:
        from pypinyin import lazy_pinyin, Style
    except Exception:
        lazy_pinyin = None
    s = str(text or "")
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if _is_han(ch):
            j = i
            while j < n and _is_han(s[j]):
                j += 1
            run = s[i:j]
            pys = []
            if lazy_pinyin is not None:
                try:
                    pys = list(lazy_pinyin(run, style=Style.NORMAL))
                except Exception:
                    pys = []
            if len(pys) == len(run):
                for py in pys:
                    w = _clean_syllable(py)
                    if w:
                        out.append(w)
            else:
                for c in run:
                    w = ""
                    if lazy_pinyin is not None:
                        try:
                            w = _clean_syllable(lazy_pinyin(c, style=Style.NORMAL)[0])
                        except Exception:
                            w = ""
                    if w:
                        out.append(w)
                    else:
                        skipped += 1
            i = j
        elif ch.isdigit():
            j = i
            while j < n and s[j].isdigit():
                j += 1
            for d in s[i:j]:
                out.append(_DIGITS[int(d)])
            i = j
        elif _is_kana_hangul(ch):
            # 日文假名 / 韩文暂不做罗马化，跳过并计数（由上层给出提示）
            skipped += 1
            i += 1
        elif ch.isalpha():
            j = i
            while j < n and (s[j].isalpha() or s[j] in "'\u2019-"):
                j += 1
            run = s[i:j]
            norm = unicodedata.normalize("NFKD", run)
            norm = "".join(c for c in norm if not unicodedata.combining(c)).lower()
            for w in re.split(r"[^a-z]+", norm):
                if w:
                    out.append(w)
            i = j
        else:
            i += 1
    return out, skipped


def load_audio(path):
    import numpy as np
    cmd = [FFMPEG, "-v", "error", "-i", path, "-ac", "1", "-ar", str(SR), "-f", "s16le", "pipe:1"]
    p = subprocess.run(cmd, capture_output=True, timeout=300)
    if p.returncode != 0 or not p.stdout:
        raise RuntimeError("音频解码失败：" + ((p.stderr or b"").decode("utf-8", "ignore").strip()[-200:] or "无输出"))
    raw = p.stdout[: len(p.stdout) // 2 * 2]
    if len(raw) < SR // 2:
        raise RuntimeError("音频过短")
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def load_model():
    import torch
    import torchaudio
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    bundle = torchaudio.pipelines.MMS_FA
    model = bundle.get_model(with_star=True, dl_kwargs={"model_dir": MODEL_DIR, "progress": False})
    model.eval()
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model = model.to(device)
    return bundle, model, device


def compute_emissions(model, audio, device, window_sec=20.0, context_sec=2.0, batch_size=1, use_half=True):
    """分块推理得到整首歌的 log_probs（帧率 50fps，与音频时间一一对应对齐）。"""
    import numpy as np
    import torch
    W = int(window_sec * SR) // STRIDE * STRIDE
    C = int(context_sec * SR) // STRIDE * STRIDE
    n = len(audio)
    n_chunks = max(1, int(math.ceil(n / float(W))))
    padded_len = n_chunks * W
    buf = np.zeros(padded_len + 2 * C, dtype=np.float32)
    buf[C:C + n] = audio
    C_frames = C // STRIDE
    chunk_frames = W // STRIDE
    exp_frames = int(math.ceil(n / float(STRIDE)))
    use_half = bool(use_half and device.type == "cuda")
    if use_half:
        try:
            model = model.half()
        except Exception:
            use_half = False
    outs = []
    t0 = time.time()
    with torch.inference_mode():
        # 该 TorchScript 模型只支持单条输入（batch=1），逐窗口推理
        for ci in range(n_chunks):
            s = ci * W
            x = torch.from_numpy(buf[s:s + W + 2 * C].copy()).unsqueeze(0)
            if use_half:
                x = x.half()
            x = x.to(device)
            em = model(x)
            if isinstance(em, (tuple, list)):
                em = em[0]
            # 模型输出本身已是 log-probs（with_star=True 追加的 * 列恒为 0），不再重复归一化
            outs.append(em.float()[0, C_frames:C_frames + chunk_frames].cpu())
    em_all = torch.cat(outs, dim=0)
    if em_all.shape[0] < exp_frames:
        padn = exp_frames - em_all.shape[0]
        em_all = torch.cat([em_all, em_all[-1:].repeat(padn, 1)], dim=0)
    em_all = em_all[:exp_frames].contiguous()
    log("emissions %s chunks=%d half=%s elapsed=%.1fs" % (
        tuple(em_all.shape), n_chunks, use_half, time.time() - t0))
    return em_all


def _destray_line(ws, max_gap=3.0):
    """修复强制对齐偶发的「甩尾」：同一行内若出现 >3 秒的异常空档（尾音/噪声被错配到
    间奏甚至结尾），把空档之后（或之前）的词按正常语速拉回相邻词旁边。"""
    if len(ws) <= 1:
        return ws
    durs = sorted(max(0.08, w["end"] - w["start"]) for w in ws)
    med_dur = min(0.45, max(0.12, durs[len(durs) // 2]))
    for k in range(1, len(ws)):
        prev, cur = ws[k - 1], ws[k]
        gap = cur["start"] - prev["end"]
        if gap <= max_gap:
            continue
        # 哪一侧更像离群点：比较两侧词的置信度（低的一侧被拉回）
        head_conf = sum(w["conf"] for w in ws[:k]) / k
        tail_conf = sum(w["conf"] for w in ws[k:]) / (len(ws) - k)
        if head_conf + 0.02 < tail_conf and k <= 2:
            # 行首词被甩到前面：拉到下一个词之前
            cur_end_limit = cur["start"]
            cur_start = max(0.0, cur_end_limit - med_dur)
            cur["start"], cur["end"] = round(cur_start, 3), round(cur_end_limit, 3)
            cur["fixed"] = True
        else:
            # 行尾词被甩到后面：从 prev.end 起依次排回去
            t = prev["end"] + 0.08
            for w in ws[k:]:
                d = min(0.6, max(0.1, w["end"] - w["start"])) if (w["end"] - w["start"]) < 1.0 else med_dur
                w["start"], w["end"] = round(t, 3), round(t + max(med_dur, d), 3)
                w["fixed"] = True
                t = w["end"] + 0.08
        break
    return ws


def _linear_confidence(scores):
    """CTC 帧对数概率均值 → 平均线性概率 (0~1)"""
    if not scores:
        return 0.0
    return float(math.exp(sum(scores) / float(len(scores))))


def align_audio(bundle, model, device, audio, lines, window_sec=20.0, context_sec=2.0, use_half=True):
    import torch
    import torchaudio.functional as F
    labels = list(bundle.get_labels())      # ['-', 'a', ..., '*']
    label_id = {c: i for i, c in enumerate(labels)}
    star_id = label_id.get("*", len(labels) - 1)
    blank_id = label_id.get("-", 0)

    # 1) 歌词 → 词（每个中文单字/英文单词一个词）
    words = []          # {"w": str, "line": idx, "chars": n}
    skipped = 0
    for li, ln in enumerate(lines):
        ws, sk = line_words(ln.get("text", ""))
        skipped += sk
        for w in ws:
            # 只保留模型词表里存在的字母（a-z 与 '）；其余丢弃
            clean = "".join(c for c in w if c in label_id and label_id[c] != blank_id and c != "*")
            if clean:
                words.append({"w": clean, "line": li})
    if not words:
        return None, {"error": "歌词没有可罗马化的文字（中文/英文以外暂不支持）", "skipped": skipped}

    # 2) 目标序列：每个词前插入 <star> 吸收噪声/拖腔
    targets = []
    word_spans = []     # (start_idx, end_idx_exclusive, line_idx)
    for wd in words:
        targets.append(star_id)
        s = len(targets)
        for ch in wd["w"]:
            targets.append(label_id[ch])
        word_spans.append((s, len(targets), wd["line"]))
    T_frames = int(audio.shape[0] // STRIDE) + 1
    if len(targets) > T_frames - 2:
        return None, {"error": "歌词过长，音频时长不足以容纳全部音素（%d 音素 / %d 帧）" % (len(targets), T_frames)}

    em = compute_emissions(model, audio, device, window_sec=window_sec, context_sec=context_sec,
                           use_half=use_half)
    targets_t = torch.tensor([targets], dtype=torch.int32, device=device)
    em_dev = em.unsqueeze(0).to(device)
    aligned, scores = F.forced_align(em_dev, targets_t, blank=blank_id)
    aligned = aligned[0].cpu().tolist()
    scores_l = scores[0].float().cpu().tolist()

    # 3) 合并连续相同 token → 非 blank 段与 targets 一一对应
    segs = []   # (token, start_frame, end_frame_exclusive, mean_logp)
    f, T = 0, len(aligned)
    while f < T:
        tok = aligned[f]
        j = f
        acc = 0.0
        while j < T and aligned[j] == tok:
            acc += scores_l[j]
            j += 1
        if tok != blank_id:
            segs.append((tok, f, j, acc / float(max(1, j - f))))
        f = j
    if len(segs) != len(targets):
        return None, {"error": "对齐路径与目标音素数不一致（%d vs %d）" % (len(segs), len(targets))}

    # 4) 词起止帧、置信度
    line_words_info = {}
    word_out = []
    for (s, e, li), wd in zip(word_spans, words):
        seg_start = segs[s]
        seg_end = segs[e - 1]
        mlogp = sum(sg[3] for sg in segs[s:e]) / float(e - s)
        info = {
            "start": round(seg_start[1] * FRAME_SEC, 3),
            "end": round(seg_end[2] * FRAME_SEC, 3),
            "text": wd["w"], "line": li,
            "conf": round(math.exp(mlogp), 3),
            "logp": round(mlogp, 3),
        }
        word_out.append(info)
        line_words_info.setdefault(li, []).append(info)
    for li in line_words_info:
        _destray_line(line_words_info[li])

    # 5) 按行汇总：起始时间 = 该行第一个词的起点；置信度 = 该行所有词的加权平均
    line_out = []
    for li in sorted(line_words_info.keys()):
        ws = line_words_info[li]
        start = ws[0]["start"]
        end = ws[-1]["end"]
        wsum = sum(len(w["text"]) for w in ws) or 1
        mlogp = sum(w["logp"] * len(w["text"]) for w in ws) / float(wsum)
        line_out.append({
            "i": li, "t": round(start, 2), "end": round(max(end, start + 0.2), 2),
            "conf": round(math.exp(mlogp), 3),
            "words": len(ws), "first_word": ws[0]["text"], "chars": sum(len(w["text"]) for w in ws),
        })
    confs = sorted(x["conf"] for x in line_out)
    med_conf = confs[len(confs) // 2] if confs else 0.0
    info = {
        "words": len(words), "letters": sum(len(w["w"]) for w in words), "targets": len(targets),
        "frames": len(aligned), "duration": round(len(audio) / float(SR), 2),
        "window_sec": window_sec, "context_sec": context_sec,
        "median_conf": round(med_conf, 3),
        "mean_conf": round(sum(confs) / float(len(confs) or 1), 3),
        "skipped_chars": skipped,
    }
    return {"lines": line_out, "words": word_out, "stats": info}, info


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--audio", required=True)
    ap.add_argument("--spec", required=True, help="歌词行 JSON：[{text:...}] 或 {lines:[...]}")
    ap.add_argument("--window", type=float, default=20.0)
    ap.add_argument("--context", type=float, default=2.0)
    ap.add_argument("--no-half", action="store_true")
    ap.add_argument("--words", action="store_true", help="输出逐词时间戳明细（体积较大）")
    args = ap.parse_args()
    t0 = time.time()
    try:
        if not os.path.isfile(MODEL_FILE):
            raise RuntimeError("缺少 MMS_FA 模型权重：%s" % MODEL_FILE)
        with open(args.spec, "r", encoding="utf-8") as f:
            spec = json.load(f)
        lines = spec if isinstance(spec, list) else (spec.get("lines") or [])
        audio = load_audio(args.audio)
        bundle, model, device = load_model()
        res, info = align_audio(bundle, model, device, audio, lines,
                                window_sec=args.window, context_sec=args.context,
                                use_half=not args.no_half)
        if res is None:
            print(json.dumps({"ok": False, "error": info.get("error", "对齐失败"), "stats": info}, ensure_ascii=True))
            return 1
        out = {"ok": True, "device": device.type, "elapsed": round(time.time() - t0, 2)}
        out.update(res)
        if not args.words:
            out.pop("words", None)
        out["stats"]["elapsed"] = out["elapsed"]
        out["stats"]["device"] = out["device"]
        print(json.dumps(out, ensure_ascii=True))
        return 0
    except Exception as e:
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:300])}, ensure_ascii=True))
        return 1


if __name__ == "__main__":
    sys.exit(main())
