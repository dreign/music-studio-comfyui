# -*- coding: utf-8 -*-
"""
同步歌词（LRC）工具

生成式音乐模型并不返回逐句时间戳，但歌词本身带有段落结构（[Intro] / [Verse] / [Chorus] / [Bridge]…），
部分歌词还写了显式时间段（[Verse 1｜0:16—0:48]）。本模块：
  1. parse_sections  把歌词文本解析成「段落 + 句子」结构（区分散曲歌词行与（舞台提示）行）
  2. build_lines     估算每句的起始时间：有显式时间段就按时间段，否则按段落权重与句长比例分配
  3. to_lrc / parse_lrc  LRC 文本生成与解析
  4. shift 参数用于片头显式 AI 提示音造成的整体时间偏移
"""

import re

_WRAPPED_RE = re.compile(r"^\s*[\[\(（【〈]\s*(.*?)\s*[\]\)）】〉]\s*$")
_HEAD_RE = re.compile(
    r"^(?:final\s+)?(verse|v|chorus|hook|c|pre-chorus|prechorus|bridge|break|drop|intro|outro|ending|"
    r"rap|r|inst|interlude|instrumental|主歌|副歌|桥段|前奏|尾奏|尾声|间奏|说唱|预副歌)"
    r"(?=$|[-\s\d｜|:：,，、/·])", re.I)
_RANGE_RE = re.compile(r"(?<!\d)(\d{1,2}):([0-5]\d)(?:\.(\d{1,3}))?\s*[—\-–~至到]+\s*(\d{1,2}):([0-5]\d)(?:\.(\d{1,3}))?")
_ONE_TS_RE = re.compile(r"(?<!\d)(\d{1,2}):([0-5]\d)(?:\.(\d{1,3}))?")

_TYPE_MAP = {
    "verse": "verse", "v": "verse", "主歌": "verse",
    "chorus": "chorus", "hook": "chorus", "c": "chorus", "副歌": "chorus",
    "pre-chorus": "prechorus", "prechorus": "prechorus", "预副歌": "prechorus",
    "bridge": "bridge", "桥段": "bridge",
    "break": "inst", "drop": "chorus",
    "intro": "intro", "前奏": "intro",
    "outro": "outro", "ending": "outro", "尾声": "outro", "尾奏": "outro",
    "rap": "rap", "r": "rap", "说唱": "rap",
    "inst": "inst", "interlude": "inst", "instrumental": "inst", "间奏": "inst",
}
_SECTION_FACTOR = {
    "intro": 0.85, "verse": 1.0, "prechorus": 0.92, "chorus": 1.08, "hook": 1.05,
    "bridge": 0.95, "rap": 0.95, "outro": 0.9, "inst": 0.8, "other": 1.0,
}
_EMPTY_SECTION_WEIGHT = 1.8


def _to_sec(mm, ss, frac=None):
    v = float(mm) * 60.0 + float(ss)
    if frac:
        v += float("0." + frac)
    return v


def _classify_marker(line):
    """判断一行是否为段落标记；是则返回 (type, label, start, end)，否则 None"""
    m = _WRAPPED_RE.match(line)
    if not m:
        return None
    inner = m.group(1).strip()
    if not inner:
        return None
    hm = _HEAD_RE.match(inner)
    if not hm:
        return None
    key = hm.group(1).lower()
    typ = _TYPE_MAP.get(key, "other")
    # 标签：去掉时间与备注，如 "Verse 1｜0:16—0:48｜男声低念" → "Verse 1"
    label = re.split(r"[｜|]", inner)[0].strip()
    label = re.sub(r"\s+", " ", label)[:40]
    start = end = None
    r = _RANGE_RE.search(line)
    if r:
        start = _to_sec(r.group(1), r.group(2), r.group(3))
        end = _to_sec(r.group(4), r.group(5), r.group(6))
        if end <= start:
            end = None
    else:
        t = _ONE_TS_RE.search(line)
        if t:
            start = _to_sec(t.group(1), t.group(2), t.group(3))
    return typ, label, start, end


def parse_sections(lyrics):
    """歌词文本 → 段落列表 [{label, type, start, end, lines:[{text, kind}]}]"""
    sections = []
    cur = None
    for raw in str(lyrics or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.strip()
        if not line:
            continue
        if re.match(r"^[-=_*~·\s]{3,}$", line):
            continue
        mk = _classify_marker(line)
        if mk:
            typ, label, start, end = mk
            cur = {"label": label, "type": typ, "start": start, "end": end, "lines": []}
            sections.append(cur)
            continue
        if cur is None:
            cur = {"label": "", "type": "other", "start": None, "end": None, "lines": []}
            sections.append(cur)
        # （舞台提示 / 伴奏说明）整行括号包裹 → cue；其余为歌词行
        w = _WRAPPED_RE.match(line)
        kind = "cue" if (w and re.match(r"^[（(]", line)) else "lyric"
        cur["lines"].append({"text": line, "kind": kind})
    # 去掉既无句子又无显式时间的空段落（大概率是笔误的空标记，不占时间）
    if not any(s["lines"] for s in sections):
        # 只有空段落（如纯 [Instrumental]）：保留，供占位估算
        return sections
    return [s for s in sections if s["lines"] or s["start"] is not None or s["type"] in ("intro", "outro", "inst")]


def _char_weight(text, kind):
    plain = re.sub(r"\s+", "", text or "")
    plain = re.sub(r"^[（(][^）)]{1,14}[）)]", "", plain)  # 去掉行首的（合）（戏腔）等提示
    n = max(1, len(plain))
    if kind == "cue":
        return 0.55 + min(n, 40) / 40.0
    return 0.6 + min(n, 36) / 13.0


def _layout_weighted(lines, start, end):
    """把一段的句子在 [start, end] 内按句长权重顺序铺开"""
    out = []
    if not lines:
        return out
    if end <= start:
        end = start + max(1.0, len(lines) * 3.0)
    ws = [_char_weight(l["text"], l["kind"]) for l in lines]
    tot = sum(ws) or 1.0
    acc = 0.0
    span = end - start
    for l, w in zip(lines, ws):
        out.append({"t": start + span * (acc / tot), "text": l["text"], "kind": l["kind"]})
        acc += w
    return out


def _layout_estimated(sections, dur):
    out = []
    weights = []
    for s in sections:
        w = sum(_char_weight(l["text"], l["kind"]) for l in s["lines"]) if s["lines"] else _EMPTY_SECTION_WEIGHT
        weights.append(w * _SECTION_FACTOR.get(s["type"], 1.0))
    total = sum(weights) or 1.0
    avail = max(1.0, dur - min(1.5, dur * 0.03))
    cursor = 0.0
    for s, sw in zip(sections, weights):
        seg = avail * sw / total
        if s["lines"]:
            for ln in _layout_weighted(s["lines"], cursor, cursor + seg):
                out.append({"t": ln["t"], "text": ln["text"], "kind": ln["kind"], "section": s["label"]})
        cursor += seg
    return out


def _layout_explicit(sections, dur):
    n = len(sections)
    starts = [None] * n
    ends = [None] * n
    # 1) 每段起点：优先显式起点，否则接上一段（显式终点 / 起点）
    last = 0.0
    for i, s in enumerate(sections):
        if s["start"] is not None:
            st = max(0.0, s["start"])
        elif i == 0:
            st = 0.0
        else:
            st = last
        starts[i] = st
        last = s["end"] if (s["end"] is not None and s["end"] > st) else st
    # 2) 终点：显式终点 > 下一段显式起点
    for i, s in enumerate(sections):
        if s["end"] is not None and s["end"] > starts[i]:
            ends[i] = s["end"]
        elif i + 1 < n and sections[i + 1]["start"] is not None and sections[i + 1]["start"] > starts[i]:
            ends[i] = sections[i + 1]["start"]
    # 3) 未定终点的连续段：有总时长则铺到下一已知起点/结尾，否则按句数估
    i = 0
    while i < n:
        if ends[i] is not None:
            i += 1
            continue
        j = i
        while j < n and ends[j] is None:
            j += 1
        block_end = None
        if j < n and sections[j]["start"] is not None:
            block_end = starts[j]
        elif dur > starts[i] + 0.2:
            block_end = dur
        ws = []
        for k in range(i, j):
            seg = sections[k]
            w = sum(_char_weight(l["text"], l["kind"]) for l in seg["lines"]) if seg["lines"] else _EMPTY_SECTION_WEIGHT
            ws.append(w)
        tot = sum(ws) or 1.0
        cur = starts[i]
        if block_end is not None and block_end > cur + 0.1:
            span = block_end - cur
            for k, w in zip(range(i, j), ws):
                seg = span * w / tot
                ends[k] = cur + seg
                cur += seg
                if k + 1 < j and sections[k + 1]["start"] is None:
                    starts[k + 1] = cur
        else:
            for k, w in zip(range(i, j), ws):
                seg = max(1.2, 3.2 * w)
                ends[k] = cur + seg
                cur += seg
                if k + 1 < j and sections[k + 1]["start"] is None:
                    starts[k + 1] = cur
        i = j
    out = []
    for i, s in enumerate(sections):
        if not s["lines"]:
            continue
        st, en = starts[i], ends[i]
        if en is None or en <= st:
            en = st + max(1.0, len(s["lines"]) * 3.0)
        for ln in _layout_weighted(s["lines"], st, en):
            out.append({"t": ln["t"], "text": ln["text"], "kind": ln["kind"], "section": s["label"]})
    return out


def parse_sections_clean(lyrics):
    """同 parse_sections，但歌词里存在真实歌词行时剔除（舞台提示）行（它们不会被唱出来）"""
    sections = parse_sections(lyrics)
    if any(l["kind"] == "lyric" for s in sections for l in s["lines"]):
        sections = [dict(s, lines=[l for l in s["lines"] if l["kind"] == "lyric"]) for s in sections]
    return sections


def timed_lines(lyrics):
    """供音频对齐使用的有序歌词行：[{text, kind, section}]（已剔除舞台提示行）"""
    out = []
    for s in parse_sections_clean(lyrics):
        for l in s["lines"]:
            out.append({"text": l["text"], "kind": l["kind"], "section": s["label"]})
    return out


def build_lines(lyrics, duration=0.0):
    """歌词 + 歌曲时长 → (lines, source)
    lines: [{t, text, kind, section}]；source: "timestamps" | "estimated" | "none" """
    sections = parse_sections_clean(lyrics)
    if not sections:
        return [], "none"
    dur = max(0.0, float(duration or 0.0))
    has_explicit = any(s["start"] is not None for s in sections)
    if has_explicit:
        lines = _layout_explicit(sections, dur)
        source = "timestamps"
    else:
        if dur <= 0:
            n = sum(len(s["lines"]) for s in sections)
            dur = max(18.0, n * 3.4 + 4.0)
        lines = _layout_estimated(sections, dur)
        source = "estimated"
    if not lines:
        return [], "none"
    # 修正为单调递增并保留两位小数
    out = []
    prev = -1.0
    for ln in lines:
        t = round(max(0.0, ln["t"]), 2)
        if t <= prev:
            t = round(prev + 0.05, 2)
        prev = t
        out.append({"t": t, "text": ln["text"], "kind": ln["kind"], "section": ln.get("section") or ""})
    return out, source


def fmt_ts(t):
    cs = int(round(max(0.0, float(t)) * 100))
    m = cs // 6000
    rem = cs % 6000
    return "%02d:%02d.%02d" % (m, rem // 100, rem % 100)


def to_lrc(lines, title="", artist="", length=0.0, shift=0.0, album="AI 生成作品（韵律工坊）"):
    """lines → LRC 文本；shift 为整体时间偏移（秒）"""
    tags = []
    title = str(title or "").replace("\n", " ").strip()
    artist = str(artist or "").replace("\n", " ").strip()
    if title:
        tags.append("[ti:%s]" % title)
    if artist:
        tags.append("[ar:%s]" % artist)
    if album:
        tags.append("[al:%s]" % album)
    tags.append("[by:韵律工坊 MusicStudio]")
    tags.append("[re:MusicStudio LRC v1]")
    if length and length > 0:
        tags.append("[length:%02d:%02d]" % (int(length) // 60, int(length) % 60))
    body = []
    for ln in lines:
        text = str(ln.get("text") or "").replace("\r", " ").replace("\n", " ").strip()
        if not text:
            continue
        body.append("[%s]%s" % (fmt_ts(float(ln.get("t") or 0.0) + shift), text))
    return "\n".join(tags + body) + "\n"


def parse_lrc(text):
    """LRC 文本 → [{t, text, kind}]（元数据标签忽略）"""
    out = []
    for raw in str(text or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.strip()
        if not line:
            continue
        tags = re.findall(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]", line)
        if not tags:
            continue
        rest = re.sub(r"^\s*(?:\[\d{1,3}:\d{2}(?:[.:]\d{1,3})?\])+\s*", "", line).strip()
        if not rest:
            continue
        for mm, ss, frac in tags:
            out.append({"t": round(_to_sec(mm, ss, frac), 3), "text": rest, "kind": "lyric", "section": ""})
    out.sort(key=lambda x: x["t"])
    return out


def build_for_song(lyrics, duration=0.0, title="", artist=""):
    """单首歌：返回 {lines, source, lrc, duration}"""
    dur = max(0.0, float(duration or 0.0))
    lines, source = build_lines(lyrics, dur)
    if not lines:
        return {"lines": [], "source": "none", "lrc": "", "duration": dur}
    if dur <= 0:
        dur = lines[-1]["t"] + 3.0
    return {
        "lines": lines,
        "source": source,
        "lrc": to_lrc(lines, title=title, artist=artist, length=dur),
        "duration": round(dur, 2),
        "line_count": len(lines),
    }


if __name__ == "__main__":
    demo = """[Intro｜0:00—0:08]
（前奏）
[Verse 1｜0:08—0:24]
夜のディスプレイ　カーソルが踊る
つながって　ひらけ！　ノードの海
[Chorus]
啦啦啦 唱起来
这是一句比较长的歌词用来测试句长权重分配是否合理
[Outro]
（渐弱）"""
    r = build_for_song(demo, 40, title="测试歌曲", artist="测试员")
    print(r["source"], r["line_count"], r["duration"])
    print(r["lrc"])
    print(parse_lrc(r["lrc"])[:3])
    r2 = build_for_song("[Verse]\n轻轻唱\n第二句歌词长一点点\n[Chorus]\n副歌第一句\n副歌第二句", 60)
    print(r2["source"], r2["lines"][0]["t"], r2["lines"][-1]["t"], len(r2["lines"]))
