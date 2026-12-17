# -*- coding: utf-8 -*-
"""
歌词解读引擎：纯本地规则分析，不依赖任何外部 LLM / 网络。
功能：
  - 识别段落标记 [Verse] / [Chorus] / [副歌] 等（中英文）
  - 统计段落结构、句数、字数、重复度
  - 提取韵脚（按句尾字/拼音近似）、意象、情绪关键词
  - 估算情绪曲线与主题
  - 输出结构化「解读报告」+「仿写建议」+ 可直接用的风格提示词
"""

import re
from collections import Counter, defaultdict

# ---------- 段落标记 ----------
SECTION_ALIASES = {
    "verse": "主歌", "v": "主歌", "主歌": "主歌",
    "chorus": "副歌", "hook": "副歌", "c": "副歌", "副歌": "副歌",
    "pre-chorus": "预副歌", "prechorus": "预副歌", "预副歌": "预副歌",
    "bridge": "桥段", "桥段": "桥段", "break": "桥段", "drop": "桥段",
    "intro": "前奏", "前奏": "前奏",
    "outro": "尾奏", "ending": "尾奏", "尾声": "尾奏", "尾奏": "尾奏",
    "rap": "说唱", "说唱": "说唱", "r": "说唱",
    "inst": "间奏", "interlude": "间奏", "间奏": "间奏",
}
# 已知段落词（按长度降序，保证 pre-chorus / final chorus 优先于 chorus）
_KNOWN_WORDS = sorted(SECTION_ALIASES.keys(), key=len, reverse=True)
_KNOWN_RE = "|".join(re.escape(w) for w in _KNOWN_WORDS)
# 标记行识别：
#   A) 带包裹符号：[Verse] / 【副歌】 / (Chorus 1｜0:16｜备注) —— 内部以已知段落词开头
#   B) 已知词 + 冒号：Verse: / 副歌：
# 关键约束：内部第一个词必须是已知段落词，绝不把普通中文歌词行误判为标记
_WRAPPED_RE = re.compile(r'^\s*[\[\(【(〈]\s*(.*?)\s*[\]\)】)〉]\s*$')
_INNER_HEAD_RE = re.compile(r'^(?:final\s+)?(' + _KNOWN_RE + r')(?=$|[-\s\d｜:：,，、])', re.IGNORECASE)
_COLON_RE = re.compile(r'^\s*(' + _KNOWN_RE + r')\s*[:：]', re.IGNORECASE)


def _classify_head(head):
    """把标记头词归一化为段落类型；支持 'Verse 1'/'Chorus 1'/'Final Chorus' 等"""
    h = head.lower().strip()
    if h in SECTION_ALIASES:
        return SECTION_ALIASES[h]
    # 去掉 'final' 前缀，如 'Final Chorus'
    h2 = re.sub(r'^final\s+', '', h)
    if h2 in SECTION_ALIASES:
        return SECTION_ALIASES[h2]
    for alias in SECTION_ALIASES:
        if h.startswith(alias):
            return SECTION_ALIASES[alias]
    return None


def parse_mark(line):
    """识别一行是否为段落标记。返回 (label, stype) 或 None。
    label 保留原始标记文本（用于染色显示），stype 为归一化段落类型。"""
    m = _WRAPPED_RE.match(line)
    if m:
        inner = m.group(1).strip()
        head_m = _INNER_HEAD_RE.match(inner)
        if head_m:
            stype = _classify_head(head_m.group(1))
            if stype:
                return (inner, stype)
        return None
    m = _COLON_RE.match(line)
    if m:
        stype = _classify_head(m.group(1))
        if stype:
            return (line.strip(), stype)
    return None

# 情绪词典
EMOTION_LEX = {
    "欢快": ["笑", "欢", "乐", "喜", "星光", "阳光", "奔跑", "跳", "甜", "盛开", "自由", "灿烂", "希望", "飞扬"],
    "忧伤": ["泪", "伤", "痛", "悲", "愁", "孤独", "寂寞", "离别", "散", "逝", "冷", "灰", "失落", "断", "忘"],
    "思念": ["想", "念", "等", "归", "回", "远方", "故人", "旧", "曾经", "梦里", "牵挂", "何时", "难忘"],
    "豪迈": ["江山", "天地", "风云", "剑", "酒", "天涯", "纵横", "万古", "英雄", "苍穹", "快意", "狂", "啸"],
    "温柔": ["风", "花", "月", "轻声", "温柔", "暖", "依靠", "陪伴", "守", "拥", "细语", "安稳"],
    "激昂": ["燃", "战", "破", "冲", "燃", "热血", "呐喊", "巅峰", "不怕", "向前", "战歌", "沸腾"],
    "古典诗意": ["古", "琴", "墨", "诗", "词", "烟雨", "江南", "长亭", "古道", "明月", "清风", "舟", "楼", "庭", "庭院", "春秋"],
}

# 意象关键词
IMAGE_WORDS = ["月", "风", "雨", "雪", "花", "叶", "树", "江", "河", "海", "山", "云", "天", "星", "光", "影",
               "舟", "桥", "楼", "亭", "窗", "门", "路", "街", "灯", "酒", "琴", "剑", "书", "信", "梦", "泪",
               "春", "夏", "秋", "冬", "夜", "晨", "黄昏", "夕阳", "朝阳", "雾", "霜", "露"]

STOP = set("的了在是和有我你他她它我们你们他们这那一个不也没就都还要把被从对与及以之于之而为而".split())


def parse_sections(lyrics):
    """把歌词解析成 [(section_type, raw_label, [lines]), ...]"""
    sections = []
    cur = None
    for line in lyrics.splitlines():
        parsed = parse_mark(line)
        if parsed:
            label, stype = parsed
            cur = {"type": stype, "label": label, "lines": []}
            sections.append(cur)
        else:
            if not line.strip():
                continue
            if cur is None:
                cur = {"type": "主歌", "label": "（无标记）", "lines": []}
                sections.append(cur)
            cur["lines"].append(line.strip())
    return sections


def _tail_char(line):
    """取句尾有效字（去标点）作为韵脚近似"""
    s = re.sub(r'[，。！？、；：,.!?;:"\'（）()【】\s]+$', '', line.strip())
    return s[-1] if s else ""


def analyze(lyrics, style_hint=""):
    lyrics = lyrics or ""
    sections = parse_sections(lyrics)
    all_lines = [ln for s in sections for ln in s["lines"]]
    total_chars = sum(len(re.sub(r'\s', '', ln)) for ln in all_lines)

    # 段落统计
    sec_summary = []
    for s in sections:
        chars = sum(len(re.sub(r'\s', '', l)) for l in s["lines"])
        tails = [_tail_char(l) for l in s["lines"] if _tail_char(l)]
        sec_summary.append({
            "type": s["type"], "label": s["label"], "line_count": len(s["lines"]),
            "char_count": chars, "tails": tails,
        })

    # 副歌重复度
    chorus_blocks = [s for s in sections if s["type"] == "副歌"]
    chorus_texts = ["\n".join(s["lines"]) for s in chorus_blocks]
    chorus_repeat = len(chorus_texts) - len(set(chorus_texts)) if chorus_texts else 0

    # 韵脚：统计所有句尾字频次，找重复最多的作为主韵
    tail_counter = Counter(_tail_char(l) for l in all_lines if _tail_char(l))
    rhymes = [{"char": c, "count": n} for c, n in tail_counter.most_common(6) if n >= 2]

    # 情绪
    emo_scores = Counter()
    for word, weight_list in EMOTION_LEX.items():
        score = 0
        for w in weight_list:
            score += lyrics.count(w)
        if score:
            emo_scores[word] = score
    emotions = [{"name": k, "score": v} for k, v in emo_scores.most_common(5)]
    dominant = emotions[0]["name"] if emotions else "中性"

    # 意象
    image_counter = Counter()
    for w in IMAGE_WORDS:
        c = lyrics.count(w)
        if c:
            image_counter[w] = c
    images = [{"word": k, "count": v} for k, v in image_counter.most_common(8)]

    # 主题词（去停用词的高频词，2字词近似）
    tokens = re.findall(r'[\u4e00-\u9fff]{2}', lyrics)
    theme_counter = Counter(t for t in tokens if t not in STOP and len(t) == 2)
    themes = [{"word": k, "count": v} for k, v in theme_counter.most_common(8)]

    # 情绪曲线（按段落顺序给每段打情绪分）
    curve = []
    for s in sections:
        txt = "\n".join(s["lines"])
        score = 0
        for emo, words in EMOTION_LEX.items():
            sign = 1 if emo in ("欢快", "激昂", "温柔", "古典诗意") else (-1 if emo in ("忧伤", "思念") else 0)
            for w in words:
                score += sign * txt.count(w)
        curve.append({"section": s["label"], "type": s["type"], "score": round(score, 1)})

    # 结构完整性判断
    types = [s["type"] for s in sections]
    has_chorus = "副歌" in types
    has_bridge = "桥段" in types
    structure_note = []
    structure_note.append("有副歌" if has_chorus else "缺少副歌标记，建议加入 [Chorus] 增强记忆点")
    structure_note.append("有桥段" if has_bridge else "无桥段，属常见流行结构" if has_chorus else "结构较简单")
    if chorus_repeat > 0:
        structure_note.append(f"副歌重复 {chorus_repeat} 次，符合流行歌hook反复规律")
    if not any(s["label"] != "（无标记）" for s in sections):
        structure_note.append("未检测到段落标记，建议在每段前加 [Verse]/[Chorus] 便于模型分句")

    # 仿写风格提示词（供生成用）
    emo_map = {
        "欢快": "upbeat, joyful, bright", "忧伤": "melancholic, sad, emotional",
        "思念": "nostalgic, longing, wistful", "豪迈": "epic, heroic, powerful",
        "温柔": "gentle, tender, warm", "激昂": "energetic, anthemic, uplifting",
        "古典诗意": "Chinese classical, poetic, guqin, traditional, elegant",
        "中性": "smooth, melodic",
    }
    style_words = [emo_map.get(e["name"], e["name"]) for e in emotions[:3]]
    if "古典诗意" in [e["name"] for e in emotions]:
        style_words.append("Chinese ancient style")
    if style_hint:
        style_words.append(style_hint)
    generated_style = ", ".join(dict.fromkeys(style_words)) if style_words else "melodic pop"

    report = {
        "summary": {
            "total_sections": len(sections),
            "total_lines": len(all_lines),
            "total_chars": total_chars,
            "dominant_emotion": dominant,
            "section_composition": [s["type"] for s in sections],
            "structure_notes": structure_note,
        },
        "sections": sec_summary,
        "rhymes": rhymes,
        "emotions": emotions,
        "images": images,
        "themes": themes,
        "emotion_curve": curve,
        "chorus_repeat": chorus_repeat,
        "suggestions": _build_suggestions(report=None, sections=sections, has_chorus=has_chorus,
                                          dominant=dominant, chorus_repeat=chorus_repeat),
        "generated_style": generated_style,
    }
    return report


def _build_suggestions(report, sections, has_chorus, dominant, chorus_repeat):
    tips = []
    tips.append(f"整体情绪偏「{dominant}」，仿写时保持该基调，副歌可适度推高情绪形成对比。")
    if not has_chorus:
        tips.append("建议补足 [Chorus] 段落，用 2-4 句凝练核心句作为记忆钩子，并重复 2 次。")
    else:
        tips.append("保留副歌重复结构，可在第二次副歌末句做一点点变化（词尾替换）以避免单调。")
    tips.append("主歌叙事、副歌抒情是通用范式：主歌铺陈具体场景/意象，副歌提炼抽象情感。")
    tips.append("句尾尽量押同一韵（参考解读中的韵脚字），读起来更顺口、更利于模型对齐节拍。")
    if len(sections) >= 3:
        tips.append("可在中后段加入 [Bridge] 桥段，用一句反转或升调制造层次，再回到副歌收尾。")
    return tips


def rewrite_hints(lyrics, target_style=""):
    """仿写时给模型的额外提示：基于原歌词结构生成同结构占位框架"""
    sections = parse_sections(lyrics)
    framework = []
    for s in sections:
        framework.append(f"[{s['label']}]  （{len(s['lines'])}句 / {s['type']}）")
    return {
        "structure_framework": "\n".join(framework),
        "note": "按原段落结构与句数仿写，保持段落标记，副歌提炼核心hook。",
        "target_style": target_style,
    }
