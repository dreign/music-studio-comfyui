# -*- coding: utf-8 -*-
"""
配音模式 · 中文音效提示词 → 英文音效提示词

Stable Audio / ACE-Step / MiniMax 的文本编码器对英文更敏感，
这里用词典最长匹配把中文拟音/音效短语转写成描述性的英文音效提示词，
覆盖常见音效、拟声词、材质动作与修饰词。纯英文输入原样透传。
"""

import re

# 中文词条 → 英文描述（按最长匹配优先，无需排序）
TERMS = {
    # ===== 藏式 / 仪式 / 乐器 =====
    "颂钵一击": "a single strike of a Tibetan singing bowl, clear metallic resonant chime with long shimmering decay",
    "敲颂钵": "a single strike of a Tibetan singing bowl, clear metallic resonant chime",
    "颂钵": "Tibetan singing bowl, clear metallic resonant chime with long shimmering decay",
    "经幡": "Tibetan prayer flags fluttering in the wind, light fabric flapping",
    "转经筒": "Tibetan prayer wheel spinning, soft metallic clicking",
    "寺庙钟声": "temple bell slowly tolling, deep resonant ring",
    "钟声": "bell tolling, long deep resonant ring",
    "钟": "large temple bell tolling, deep resonant ring",
    "木鱼": "wooden fish percussion block, hollow wooden knock",
    "锣": "gong struck, deep ringing resonance with long decay",
    "钹": "cymbals crashing with bright metallic shimmer",
    "大鼓": "deep bass drum hit, booming resonance",
    "鼓": "drum hit, punchy thump",
    "唢呐": "suona Chinese horn blaring, piercing festive melody",
    "古筝": "guzheng plucked strings, bright resonant glissando",
    "琵琶": "pipa plucked strings, dramatic strum",
    "二胡": "erhu bowed strings, mournful singing tone",
    "笛子": "bamboo flute bright melody",
    "埙": "xun clay flute, mournful low breathy tone",
    "手碟": "handpan played softly, warm metallic overtones",
    "风铃": "wind chimes gently ringing in the breeze",
    "铜铃": "small copper bell jingling",
    "铃铛": "small bell jingling brightly",
    "铃": "bell ring, bright short chime",
    "号角": "horn fanfare, bold brass call",
    "编钟": "ancient Chinese bronze chime bells, deep resonant tones",

    # ===== 自然 / 环境 =====
    "雨声": "rain falling steadily, soft rain sound",
    "雨夜": "rainy night ambience with steady rain",
    "石板路": "stone pavement",
    "雷雨": "thunderstorm with heavy rain and rumbling thunder",
    "暴雨": "torrential rainstorm pouring down",
    "大雨": "heavy pouring rain",
    "小雨": "light drizzle rain falling softly",
    "雨滴": "raindrops tapping on a surface",
    "屋檐滴水": "raindrops dripping from wooden eaves",
    "打雷": "thunderclap, deep rolling thunder rumble",
    "雷声": "thunder rumbling in the distance",
    "雷": "thunderclap, deep boom",
    "雷阵雨": "summer thunderstorm with rain and thunder",
    "风声": "wind blowing, soft howling wind",
    "大风": "strong gusty wind rushing",
    "风": "wind blowing gently",
    "海浪": "ocean waves crashing on the shore",
    "海浪声": "ocean waves lapping on the beach",
    "海浪拍岸": "waves crashing against rocks with foam spray",
    "溪流": "small stream flowing over stones",
    "溪水": "creek water babbling over rocks",
    "流水": "flowing water, gentle stream",
    "瀑布": "waterfall rushing down with spray",
    "河水": "river water flowing steadily",
    "鸟鸣": "birds chirping in the morning",
    "鸟叫": "bird calls, sparrows chirping",
    "蝉鸣": "cicadas buzzing in summer heat",
    "蛙鸣": "frogs croaking at night",
    "虫鸣": "crickets chirping at night",
    "篝火": "campfire crackling with popping embers",
    "火焰": "flames crackling and flickering",
    "火烧": "fire burning with crackling flames",
    "雪": "snow falling softly with quiet winter wind",
    "深林": "deep forest ambience, distant birds and rustling leaves",
    "森林": "forest ambience, leaves rustling and birds singing",
    "山洞": "wind echoing through a hollow cave",

    # ===== 火 / 打火 / 光 =====
    "打火机点火": "a lighter flicking and igniting, flint spark and a brief flame whoosh",
    "打火机": "a lighter flipping open with a metallic clink",
    "点火": "flint spark and flame igniting with a small whoosh",
    "火柴": "a match striking and flaring up with a small hiss",
    "划火柴": "a match striking and igniting with a bright flare",
    "点烟": "lighter flick followed by a soft exhale",
    "蜡烛": "candle flame flickering softly",
    "烟花": "fireworks launching and bursting with crackles",
    "爆竹": "firecrackers popping rapidly",
    "鞭炮": "firecrackers popping rapidly with crackles",

    # ===== 门 / 开关 / 家居拟音 =====
    "敲门": "knocking on a wooden door",
    "敲门声": "three firm knocks on a wooden door",
    "开门": "door opening with a slow creak",
    "关门": "door closing with a solid thud",
    "摔门": "door slamming shut violently",
    "推门": "door pushing open with a soft creak",
    "开锁": "lock unlocking with a metal click",
    "锁门": "door lock clicking shut",
    "门铃": "doorbell ringing clearly",
    "开关": "a wall light switch clicking on and off",
    "电灯开关": "a wall light switch clicking",
    "拨动开关": "a toggle switch clicking",
    "电梯": "elevator ding and doors sliding open",
    "水龙头": "faucet running water splashing into a sink",
    "冲水": "toilet flushing, water swirling",
    "倒水": "water poured into a glass",
    "喝水": "gulping water",
    "倒茶": "tea pouring into a small cup",
    "茶杯": "teacup clinking on a saucer",
    "盖碗": "porcelain lid clicking on a cup",
    "洗碗": "dishes clinking while being washed",
    "切菜": "knife chopping on a wooden cutting board",
    "炒菜": "food sizzling in a hot wok",
    "锅": "metal pot clanging",
    "沸腾": "water boiling with bubbles",
    "气泡": "small bubbles popping",
    "水滴": "single water drop dripping into a puddle",
    "水滴滴落": "single water drop dripping into a puddle",

    # ===== 纸 / 书 / 办公 =====
    "翻书": "pages of a book flipping quickly",
    "翻页": "a single page turning",
    "写字": "pen writing on paper, scratching strokes",
    "笔": "pen scribbling on paper",
    "撕纸": "paper tearing sharply",
    "揉纸": "paper crumpling in hands",
    "纸": "paper rustling",
    "敲键盘": "fast typing on a mechanical keyboard",
    "键盘": "typing on a keyboard, crisp key clicks",
    "鼠标点击": "a single computer mouse click",
    "鼠标": "computer mouse clicking",
    "打字机": "typewriter keys clacking",
    "拉链": "zipper zipping up and down",
    "塑料袋": "plastic bag rustling",
    "丝绸": "silk fabric rustling softly",

    # ===== 脚步 / 人体 =====
    "脚步": "footsteps walking on a hard floor",
    "走路": "footsteps walking steadily",
    "跑步": "running footsteps quickening",
    "高跟鞋": "high heels clicking on a hard floor",
    "踩水": "splashing footsteps in a puddle",
    "心跳": "heartbeat thumping, low steady pulse",
    "呼吸": "slow calm breathing",
    "叹气": "a long weary sigh",
    "咳嗽": "a dry cough",
    "笑声": "warm laughter",
    "婴儿哭": "baby crying",
    "哈气": "soft breathy exhale",
    "拍手": "a single sharp clap",
    "鼓掌": "audience applauding",
    "打响指": "fingers snapping sharply",
    "耳光": "a sharp slap across the face",
    "拳击": "a heavy punch impact thud",

    # ===== 动物 =====
    "猫叫": "cat meowing",
    "狗叫": "dog barking",
    "狗吠": "dog barking loudly",
    "鸡鸣": "rooster crowing at dawn",

    # ===== 交通 / 机械 =====
    "汽车引擎": "car engine starting and revving",
    "汽车": "car passing by on a road",
    "刹车": "car tires screeching to a stop",
    "鸣笛": "car horn honking",
    "喇叭": "car horn honk",
    "火车": "train passing on tracks with rhythmic clatter",
    "地铁": "subway train arriving with a rumble",
    "飞机": "airplane flying overhead with jet roar",
    "直升机": "helicopter rotor chopping through the air",
    "自行车铃": "bicycle bell ringing brightly",
    "摩托": "motorcycle engine revving",
    "警报": "siren wailing urgently",
    "警笛": "police siren wailing",
    "风扇": "electric fan whirring",
    "空调": "air conditioner humming",
    "冰箱": "refrigerator humming",
    "吸尘器": "vacuum cleaner whirring",
    "引擎": "engine rumbling smoothly",
    "机械": "machine whirring and clanking",

    # ===== 碰撞 / 材质 / 战斗 =====
    "玻璃碎": "glass shattering into pieces with bright tinkling shards",
    "玻璃杯摔碎": "a glass shattering on the floor, bright crash with tinkling shards",
    "碎玻璃": "glass shards breaking and tinkling",
    "摔碎": "something smashing to pieces on the floor",
    "粉碎": "smashing and crumbling into debris",
    "木头断裂": "wood cracking and snapping loudly",
    "金属撞击": "metal clanging impact with ringing resonance",
    "金属": "metal clink, hard metallic tap",
    "锤子": "hammer striking metal with a sharp clang",
    "硬币": "coins dropping and clinking",
    "钥匙": "keys jingling",
    "玻璃杯": "glass cup clinking",
    "拔剑": "sword unsheathing with a metallic shing",
    "出招": "sword swish, fast martial arts move",
    "剑": "sword swinging with a sharp metallic whoosh",
    "刀": "blade slashing whoosh",
    "箭": "arrow flying with a sharp whoosh and thud",
    "爆炸": "explosion with a deep boom and flying debris",
    "枪声": "gunshot with echo",
    "魔法": "magic sparkle shimmer, mystical chime",
    "法术": "magical energy surge with shimmering sparks",
    "能量": "energy charging up and surging",
    "激光": "sci-fi laser blast",
    "护盾": "energy shield humming",
    "升级": "level up chime, ascending bright arpeggio",
    "转场": "cinematic whoosh transition",
    "风啸": "eerie wind howling",
    "嗖": "fast whoosh",
    "机械运转": "machine humming and whirring",

    # ===== 计时 =====
    "秒针": "clock ticking steadily",
    "钟表滴答": "clock ticking, mechanical tick-tock",
    "滴答": "steady ticking",
    "闹钟": "alarm clock ringing loudly",
    "电话铃": "old telephone ringing loudly",
    "手机震动": "phone vibrating on a wooden table",
    "手机响": "smartphone notification chime",
    "消息提示音": "soft notification ding",
    "相机快门": "camera shutter clicking",
    "快门": "camera shutter clicking",
    "拍照": "camera shutter snap",

    # ===== 拟声词 =====
    "噼里啪啦": "crackling and popping rapidly",
    "噼啪": "crackling pops",
    "咔嚓": "crisp snap and click",
    "轰隆": "deep rumbling boom",
    "咚咚": "heavy thumping thuds",
    "嗡嗡": "low buzzing hum",
    "沙沙": "soft rustling",
    "哗啦": "splashing and rustling",
    "咕噜": "gurgling rumble",
    "呼噜": "snoring softly",
    "吱呀": "creaky hinge squeak",
    "砰": "bang, sharp impact",
    "咚": "thud",
    "轰": "boom, deep blast",
    "嗡": "humming",
    "铛": "clang, metallic ring",
    "咔": "click",
    "嘀": "beep",
    "滴": "drip",
    "哗": "splash",
    "唰": "swish",
    "吱": "creak",
    "噗": "puff",
    "嘶": "hiss",
    "嗒": "a crisp light clack",
    "哒": "light tapping",
    "喵": "meow",
    "汪": "woof",

    # ===== 动作修饰 =====
    "一击": "single strike",
    "敲一下": "single strike",
    "敲击": "strike",
    "敲": "strike",
    "拍": "pat",
    "三下": "three times",
    "两下": "two times",
    "几下": "a few taps",
    "走在": "walking on",
    "一下": "single brief",
    "一声": "one brief",
    "一次": "single",
    "轻轻": "soft and gentle",
    "轻柔": "gentle",
    "猛烈": "intense and loud",
    "巨大": "huge and loud",
    "远处": "distant",
    "近处": "close-up",
    "贴近": "close-up",
    "快速": "fast",
    "缓慢": "slow",
    "连续": "repeated",
    "反复": "repeated",
    "突然": "sudden",
    "背景": "background ambience",
    "环境音": "ambient sound",
    "循环": "seamless loop",
    "可循环": "seamless loop",
}

# 直接忽略的虚词 / 结构性词语
IGNORE = [
    "的声音", "声音", "响", "的", "了", "着", "着一声", "一声",
    "和", "与", "及", "在", "里", "中", "是", "一个", "个", "啊", "吧", "呢", "传来", "响起",
    "然后", "接着", "之后", "同时", "并", "又", "再", "很", "非常", "有点", "一点",
]

_CJK = re.compile(r"[\u3400-\u9fff]")
_TOKEN = re.compile(r"[\u3400-\u9fff]+|[A-Za-z0-9][A-Za-z0-9'\-]*")
_MAX_TERM = max(len(k) for k in TERMS)

MODEL_SUFFIX = {
    "stable_audio": ", sound effect, close-up recording, clean, no music, no speech",
    "ace_step15": ", sound effect, foley, no melody, no drums, no vocals, no music",
    "minimax_music3": ", pure sound effect only, no melody, no rhythm, no vocals, no instruments, no music",
}


def _match_cjk(run):
    """在连续中文片段上做最长匹配，返回 (英文片段列表, 命中词条, 未识别片段)"""
    parts, terms, unknown = [], [], []
    i, n = 0, len(run)
    while i < n:
        hit = None
        for L in range(min(_MAX_TERM, n - i), 0, -1):
            w = run[i:i + L]
            if w in TERMS:
                hit = (w, TERMS[w])
                break
        if hit:
            w, en = hit
            if not parts or parts[-1].lower() != en.lower():
                parts.append(en)
            terms.append({"zh": w, "en": en})
            i += len(w)
            continue
        # 忽略词（只匹配非空且不与词条冲突的部分）
        skipped = False
        for w in IGNORE:
            if run.startswith(w, i):
                i += len(w)
                skipped = True
                break
        if skipped:
            continue
        unknown.append(run[i])
        i += 1
    return parts, terms, unknown


def translate(text):
    """把一条音效提示词转成英文核心描述 + 词条信息（不含模型后缀）"""
    raw = (text or "").strip()
    parts, terms, unknown = [], [], []
    pos, n = 0, len(raw)
    while pos < n:
        m = _TOKEN.search(raw, pos)
        if not m:
            break
        tok = m.group(0)
        if _CJK.match(tok):
            p, t, u = _match_cjk(tok)
            parts.extend(p)
            terms.extend(t)
            unknown.extend(u)
        else:
            # 英文 / 数字原样保留
            low = tok.lower()
            if low not in ("a", "an", "the"):
                parts.append(tok)
            else:
                parts.append(tok)
        pos = m.end()
    is_cn = bool(_CJK.search(raw))
    core = ", ".join(x.strip(" ,") for x in parts if x and x.strip(" ,"))
    if not is_cn:
        # 纯英文直接透传，仅规整空白
        core = re.sub(r"\s+", " ", raw).strip(" ,")
        unknown = []
    translated = bool(core) and (not is_cn or bool(terms))
    return {
        "raw": raw,
        "core": core or ("sound effect" if is_cn else raw),
        "terms": terms,
        "untranslated": "".join(dict.fromkeys(unknown)),
        "is_chinese": is_cn,
        "translated": translated if is_cn else True,
    }


def _join_suffix(core, suffix):
    if "sound effect" in core.lower() or "sfx" in core.lower():
        suffix = suffix.replace(", sound effect", "").replace(", pure sound effect only", "")
    return (core + suffix).strip(", ")


def model_prompt(info, model_key):
    """根据模型拼接最终提示词（英文）"""
    core = info["core"]
    suffix = MODEL_SUFFIX.get(model_key, ", sound effect")
    return _join_suffix(core, suffix)


def split_prompts_text(text):
    """按换行或中英文分号拆分多条提示词"""
    parts = re.split(r"[\r\n;；]+", text or "")
    return [p.strip() for p in parts if p and p.strip()]


if __name__ == "__main__":
    import sys, io, json
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
    tests = sys.argv[1:] or [
        "颂钵一击", "经幡“嗒”", "打火机点火的声音",
        "雨夜远处的雷声和雨滴", "轻轻敲木鱼三下",
        "a single sword swing with metallic whoosh",
    ]
    for t in tests:
        info = translate(t)
        print("原文:", t)
        print("  核心:", info["core"])
        print("  词条:", " / ".join(x["zh"] for x in info["terms"]) or "-", "｜未识别:", info["untranslated"] or "-")
        for k in MODEL_SUFFIX:
            print("  %-14s %s" % (k, model_prompt(info, k)))
        print()
