# -*- coding: utf-8 -*-
"""
各模型的风格提示词 + 歌词模板库
- yue2：英文关键词风格 + [Verse]/[Chorus] 段落标记歌词（中文演唱最自然）
- ace_step15：英文 tags + 精确 BPM / 调性 / 拍号 / 语言参数
- minimax_music3：自然语言 caption（编曲、人声、混音都写进去）+ 段落标记歌词
"""

MODEL_TIPS = {
    "yue2": {
        "name": "YuE2 · 中文歌曲",
        "format": "风格用英文关键词（逗号分隔） · 歌词用 [Verse] / [Chorus] / [Bridge] / [Outro] 分段",
        "tip": "YuE2 中文咬字最自然。风格提示词建议写「流派 + 人声 + 乐器 + 情绪 + BPM + 调性」；歌词每行 6–10 字最稳，段落标记保持齐全；时长建议 120–240 秒。仿写模式走 melody 链路，需要上传参考音频。",
    },
    "ace_step15": {
        "name": "ACE-Step 1.5 Turbo",
        "format": "英文 tags（逗号分隔） + BPM / 调性 / 拍号 / 语言 精确参数 + 段落标记歌词",
        "tip": "ACE-Step 1.5 对 BPM、调性、拍号、语言四个参数最敏感，模板已把这些参数配套填好，套用后直接生成即可。20 步出歌速度较快，适合按同一模板多试几个种子挑版本。",
    },
    "minimax_music3": {
        "name": "MiniMax Music 3",
        "format": "自然语言 caption（完整句子描述编曲/人声/混音） + [Intro]/[Verse]/[Chorus] 分段歌词",
        "tip": "MiniMax Music 3 的 caption 越具体越稳：鼓组型、贝斯、主奏音色、人声质感、混音处理、BPM、调性都可以直接写进英文句子。套用后可按需把句子里的乐器或情绪词改成自己的版本。",
    },
    "ace_music_flash": {
        "name": "ACE Music v1 Flash",
        "format": "自然语言 caption 段落（流派/编制/人声/段落编排/混音，并把 BPM、调性、拍号、演唱语言写进句子里） + [Verse]/[Chorus] 分段歌词",
        "tip": "ACE Music Flash 会先写 YAML 规划（bpm / 调性 / 拍号 / 语言从 caption 推断）和 ABC 乐谱，再出声，所以控制点都在 caption：需要精确 BPM、调性、日语/粤语等语言时直接写进描述。歌词留空 = 纯音乐；caption + 歌词合计不超过 4096 字符；时长是上限（最长 600 秒），实际长度由模型决定。",
    },
}

TEMPLATES = [
    # ==================== YuE2 ====================
    {
        "id": "yue2-guofeng",
        "model": "yue2",
        "name": "古风 · 月下长安",
        "desc": "古筝竹笛铺底的女声古风抒情，适合直接替换意象词使用。",
        "tags": ["古风", "女声", "竹笛", "抒情"],
        "title": "月下长安",
        "style": "Chinese ancient style, guofeng, guzheng and bamboo flute, erhu, soft female vocal, poetic, melancholic, pentatonic melody, slow, elegant, 76 BPM, D minor",
        "lyrics": """[Verse]
长安月落青石巷
一盏灯照旧宫墙
檐角风铃轻轻响
谁把往事写成霜

[Pre-Chorus]
我提笔 临窗摹你的模样
墨未干 泪先落纸上

[Chorus]
月下长安 千里清光
照不见你归来的方向
一曲琵琶 弹尽离殇
愿化作风 吹过你身旁
月下长安 一夜微凉
我把思念藏进旧时光
若来生 还走在这条长街上
愿与你 并肩看 灯火初上

[Verse]
朱雀桥边柳絮扬
酒旗斜挂旧时光
说书人讲前朝事
讲到你名 我便红了眼眶

[Pre-Chorus]
那年长亭一别 马蹄声远
从此山水 只剩我独看

[Chorus]
月下长安 千里清光
照不见你归来的方向
一曲琵琶 弹尽离殇
愿化作风 吹过你身旁
月下长安 一夜微凉
我把思念藏进旧时光
若来生 还走在这条长街上
愿与你 并肩看 灯火初上

[Bridge]
风吹过宫墙 吹不散惆怅
城楼的钟 敲了几度秋凉
若这月色 能替我送到你手上
这一生 也算 没白等一场

[Outro]
长安月落 青石巷
灯火灭 人未归
唯余一地 清霜""",
        "params": {"duration": 180, "bpm": 76, "keyscale": "D minor", "timesignature": "4", "language": "zh", "vocal": ["female"]},
    },
    {
        "id": "yue2-citypop",
        "model": "yue2",
        "name": "都市流行 · 深夜地铁",
        "desc": "钢琴弦乐 + 微哑男声的城市抒情歌，副歌有记忆点。",
        "tags": ["流行", "男声", "钢琴", "都市"],
        "title": "深夜地铁",
        "style": "Chinese pop ballad, male vocal, warm slightly husky voice, piano and strings, emotional, late-night city, slow, melodic, 78 BPM, C major",
        "lyrics": """[Verse]
末班地铁 穿过这座城市
车厢里 只剩疲惫的影子
手机亮着 你最后的消息
我把回复 删了又输入一次

[Pre-Chorus]
玻璃映出 我一个人的脸
原来习惯 也会慢慢变浅

[Chorus]
深夜地铁 载着没说出口的话
一站一站 开往没有你的家
窗外霓虹 把回忆照得好亮
却照不暖 我空着一半的座位啊
深夜地铁 拖着全身的疲惫
我知道明天 还要假装没关系
可今晚 就先让我 安静地想你了

[Verse]
电梯上升 到熟悉的楼层
钥匙转动 屋里没有人等
沙发上 落着我没收拾的外套
像我们还 没来得及结束的争吵

[Pre-Chorus]
我开始学会 一个人吃饭
也开始习惯 夜里把话说完

[Chorus]
深夜地铁 载着没说出口的话
一站一站 开往没有你的家
窗外霓虹 把回忆照得好亮
却照不暖 我空着一半的座位啊
深夜地铁 拖着全身的疲惫
我知道明天 还要假装没关系
可今晚 就先让我 安静地想你了

[Bridge]
如果那天 我追出了车厢
如果当时 没那么要强
现在的我们 会不会不一样

[Outro]
终点站到了
广播说着 请带好随身物品
我带着满身想念
走进清晨的人群""",
        "params": {"duration": 180, "bpm": 78, "keyscale": "C major", "timesignature": "4", "language": "zh", "vocal": ["male"]},
    },
    {
        "id": "yue2-xiqu",
        "model": "yue2",
        "name": "国风戏腔 · 惊鸿",
        "desc": "戏腔高音与平唱交替，琵琶笛子加锣鼓的国风叙事。",
        "tags": ["国风", "戏腔", "女声", "古韵"],
        "title": "惊鸿",
        "style": "Chinese guofeng pop with opera-style female vocal, theatrical high-pitched opera chorus, pipa, dizi, erhu, gongs and drums, dramatic, elegant, 88 BPM, A minor",
        "lyrics": """[Verse]
水袖一甩 抖落半台月光
铜镜里 描眉的人 迟迟未上妆
台前锣鼓 催了三遍
我却在戏文里 找你的模样

[Pre-Chorus]
一折唱罢 谁在台下轻声叹
戏里戏外 都是聚散两难

[Chorus]
（戏腔）
惊鸿一瞥 误了流年
水袖翻飞 遮不住思念
唱念做打 演尽悲欢
台下那人 可听见我心弦颤
（平唱）
惊鸿一瞥 灯火阑珊
我把痴心 唱成一段绕梁的婉转
曲终人散 你还站在戏台对岸
我卸了妆 也走不出这场悲欢

[Verse]
油彩层叠 盖住我几分慌张
勾一笔丹凤眼 藏起心底的凉
你说最爱 我唱那折牡丹亭
我便把这出戏 唱到地老天荒

[Pre-Chorus]
一折唱罢 谁在台下轻声叹
戏里戏外 都是聚散两难

[Chorus]
（戏腔）
惊鸿一瞥 误了流年
水袖翻飞 遮不住思念
唱念做打 演尽悲欢
台下那人 可听见我心弦颤
（平唱）
惊鸿一瞥 灯火阑珊
我把痴心 唱成一段绕梁的婉转
曲终人散 你还站在戏台对岸
我卸了妆 也走不出这场悲欢

[Bridge]
（戏腔）
谁道戏子 无情无义
偏偏这出 入了骨伤了心
若来世 不做台上人
只愿你 在台下 唤我一声姓名

[Outro]
（戏腔）
惊鸿散 落幕后
一盏孤灯照空台
（平唱）
原来最难的 不是唱完
是唱到你 转身离开""",
        "params": {"duration": 180, "bpm": 88, "keyscale": "A minor", "timesignature": "4", "language": "zh", "vocal": ["female"]},
    },
    {
        "id": "yue2-edm",
        "model": "yue2",
        "name": "电子舞曲 · 霓虹夜行",
        "desc": "四拍底鼓 + 明亮合成器的夜店电子，男声口号式副歌。",
        "tags": ["电子舞曲", "男声", "动感", "夜店"],
        "title": "霓虹夜行",
        "style": "upbeat electronic dance pop, male vocal, energetic, four-on-the-floor kick, punchy synth bass, bright lead synth, layered synth chorus, modern club, 126 BPM, E minor",
        "lyrics": """[Verse]
午夜零点 钟声敲响
我把烦恼 关机隐藏
霓虹在街角 来回摇晃
心跳跟着 低音滚烫
合上电脑 冲出写字楼
今天的我 不想再低头
耳机一戴 世界让路
这一秒 我是主角

[Pre-Chorus]
三 二 一 灯光亮起
把双手 举过头顶
别问为什么 今晚只属于你

[Chorus]
霓虹夜行 踩着节拍往前冲
所有烦恼 统统甩在身后
鼓点落地 心跳同频
今晚就用这首歌 把快乐点满
霓虹夜行 旋转的城市在发抖
把音量开到最大 不用理由
一二三四 举起你的手
天亮之前 谁都不许先走

[Verse]
地铁末班 挤满疲惫的脸
我偏要把 笑挂在嘴边
路灯排成 一条发光的线
照着我 跑向夜的里面
不必讨好 不必被理解
我的人生 自己做导演
鼓点一响 就是信号
整座城市 为我闪亮

[Pre-Chorus]
三 二 一 灯光亮起
把双手 举过头顶
别问为什么 今晚只属于你

[Chorus]
霓虹夜行 踩着节拍往前冲
所有烦恼 统统甩在身后
鼓点落地 心跳同频
今晚就用这首歌 把快乐点满
霓虹夜行 旋转的城市在发抖
把音量开到最大 不用理由
一二三四 举起你的手
天亮之前 谁都不许先走

[Bridge]
如果明天 还要去上班
今晚就先 把快乐用完
如果明天 还是老样子
至少此刻 我们为自己 点亮

[Outro]
霓虹夜行
继续往前
把音量开到最大
天亮之前 别停下""",
        "params": {"duration": 150, "bpm": 126, "keyscale": "E minor", "timesignature": "4", "language": "zh", "vocal": ["male"]},
    },

    # ==================== ACE-Step 1.5 ====================
    {
        "id": "ace-edm",
        "model": "ace_step15",
        "name": "活力电子舞曲 · 心跳节拍",
        "desc": "128 BPM 四拍底鼓 + 切分贝斯，男声正能量舞曲，参数已配好。",
        "tags": ["电子舞曲", "男声", "128 BPM", "四拍底鼓"],
        "title": "心跳节拍",
        "style": "energetic electronic dance pop, male vocal, four-on-the-floor kick, crisp snare on beats 2 and 4, sixteenth-note hi-hats, syncopated synth bass, bright aggressive lead synth, layered chorus, driving groove, modern club production",
        "lyrics": """[Verse]
清晨五点 闹钟还没响
我的心跳 先踩上了鼓点
窗外的风 把窗帘吹成波浪
新的一天 我要大声开场
把昨天的 遗憾折叠收起
路还很长 别停在原地
只要心中 有一个节拍
每一步 都能踩得刚刚好

[Pre-Chorus]
现在 数着拍子 准备出发
把所有音量 统统调到最大

[Chorus]
心跳节拍 一拍一拍 跟着我往前
风在耳边 大声说着 你可以更勇敢
心跳节拍 一步一步 把世界踏亮
不回头 不退缩 我就是自己的光
心跳节拍 一拍一拍 把阴影甩远
就算偶尔 有点累 也别停下脚步
喊出来 让整座城市 都听见
这心跳 是我给自己 的答案

[Verse]
地铁到站 人潮推着我走
每个人都 藏着自己的梦
有人低头 有人握紧拳头
我抬起头 跟天空对了个眸
不用谁来 告诉我该往哪走
脚下的节拍 就是我的路标
跌倒也笑 爬起还唱
反正明天 又是新的开场

[Pre-Chorus]
现在 数着拍子 准备出发
把所有音量 统统调到最大

[Chorus]
心跳节拍 一拍一拍 跟着我往前
风在耳边 大声说着 你可以更勇敢
心跳节拍 一步一步 把世界踏亮
不回头 不退缩 我就是自己的光
心跳节拍 一拍一拍 把阴影甩远
就算偶尔 有点累 也别停下脚步
喊出来 让整座城市 都听见
这心跳 是我给自己 的答案

[Bridge]
如果世界 突然安静下来
就听听胸口 那个声音还在
咚 咚 咚 它从没离开
那是属于你 最真实的节拍

[Outro]
心跳节拍
往前 往前
心跳节拍
别停下""",
        "params": {"duration": 150, "bpm": 128, "keyscale": "A minor", "timesignature": "4", "language": "zh", "vocal": ["male"]},
    },
    {
        "id": "ace-epic",
        "model": "ace_step15",
        "name": "史诗燃向 · 破晓远征",
        "desc": "管弦战鼓 + 男声合唱感副歌，100 BPM D 小调，适合燃向主题。",
        "tags": ["史诗", "燃向", "男声", "管弦乐"],
        "title": "破晓远征",
        "style": "epic cinematic anthem, heroic male vocal, powerful orchestral drums, taiko war drums, soaring strings, brass, choir pad, anthemic chorus, building intensity, modern hybrid orchestration",
        "lyrics": """[Verse]
荒野尽头 风沙漫过残垣
旧日的旌旗 还立在断崖边
火把未熄 有人彻夜未眠
黎明之前 我们整装集结
脚下的路 被岁月刻满誓言
每次跌倒 都把刀剑握得更紧一点
如果黑夜 想让我们低下头
那就用歌声 把这片天撕裂

[Pre-Chorus]
听 远处号角 正吹响
看 东方微光 即将登场

[Chorus]
破晓远征 奔赴那道光
纵使千军万马 也绝不退让
把名字刻进 山河的胸膛
让岁月记得 我们曾并肩闯
破晓远征 战鼓震四方
用热血点燃 最亮的太阳
等旗帜在顶峰 猎猎飘扬
再把故事 说给后来的人听

[Verse]
身后是城 城里有等的人
身前是雾 雾里藏着星辰
不问归期 只问这一程
是否对得起 胸口那团还在烧的火
山高水远 挡不住向前的脚
伤痕多了 反而更懂得骄傲
若这一战 注定名留青史
那就从此刻 开始奔跑

[Pre-Chorus]
听 远处号角 正吹响
看 东方微光 即将登场

[Chorus]
破晓远征 奔赴那道光
纵使千军万马 也绝不退让
把名字刻进 山河的胸膛
让岁月记得 我们曾并肩闯
破晓远征 战鼓震四方
用热血点燃 最亮的太阳
等旗帜在顶峰 猎猎飘扬
再把故事 说给后来的人听

[Bridge]
倒下的是旗帜 立起的是信仰
风沙埋过脚印 埋不掉方向
若有一天 我们也成了传说
请替我们 把这歌唱得更响亮

[Outro]
破晓 破晓
光已抵达
远征的人
终将回家""",
        "params": {"duration": 180, "bpm": 100, "keyscale": "D minor", "timesignature": "4", "language": "zh", "vocal": ["male"]},
    },
    {
        "id": "ace-rnb",
        "model": "ace_step15",
        "name": "R&B 慵懒 · 午夜微醺",
        "desc": "86 BPM 慢板 R&B，电钢琴 + 慵懒女声，副歌轻摇摆。",
        "tags": ["R&B", "女声", "慵懒", "深夜"],
        "title": "午夜微醺",
        "style": "smooth R&B, soft sensual female vocal, mellow electric piano, warm bass, laid-back swing groove, crisp rimshot, jazz chords, late night, relaxed, intimate",
        "lyrics": """[Verse]
凌晨两点半 街灯都变慢
冰块在杯里 轻轻转啊转
你坐在对面 笑得很自然
我装作漫不经心 却乱了呼吸
烛光晃啊晃 把影子拉得长
你的睫毛上 好像落了层糖霜
想问你要不要 一起出去走走
话到嘴边 又咽回去 还是再喝一口

[Pre-Chorus]
慢一点 慢一点
让这一刻 多停留一会儿吧
近一点 再近一点
别让我 只听见自己的心跳

[Chorus]
午夜微醺 灯光像一场梦
你的眼神 落在我心上 有点烫
别急着说 晚安
让我们在这首歌里 多摇晃一下
午夜微醺 这距离刚刚好
杯子碰在一起 心跳却藏不住
就让今夜的 暧昧慢慢发酵
在你耳边 轻轻说 别走太早

[Verse]
窗外的雨 下得不紧不慢
像在替我们 把时间调慢
你说这城市 太大太吵
只有此刻 安静得刚刚好
我低头笑 把玩着杯沿
你伸手 替我拨开额前的发
空气一下子 变得有点甜
就连呼吸 都带着微醺的香

[Pre-Chorus]
慢一点 慢一点
让这一刻 多停留一会儿吧
近一点 再近一点
别让我 只听见自己的心跳

[Chorus]
午夜微醺 灯光像一场梦
你的眼神 落在我心上 有点烫
别急着说 晚安
让我们在这首歌里 多摇晃一下
午夜微醺 这距离刚刚好
杯子碰在一起 心跳却藏不住
就让今夜的 暧昧慢慢发酵
在你耳边 轻轻说 别走太早

[Bridge]
如果明天醒来 会不会后悔
那就让今晚 再多一点不睡
不用说太多 也不用承诺
就这样 慢慢摇晃到 天微亮

[Outro]
午夜微醺
别走太早
就再陪我 一小会儿
嗯 好不好""",
        "params": {"duration": 150, "bpm": 86, "keyscale": "F major", "timesignature": "4", "language": "zh", "vocal": ["female"]},
    },
    {
        "id": "ace-campus",
        "model": "ace_step15",
        "name": "校园清新 · 单车与风",
        "desc": "112 BPM 原声吉他 + 清澈女声，阳光清甜的校园民谣流行。",
        "tags": ["校园", "清新", "女声", "原声吉他"],
        "title": "单车与风",
        "style": "fresh campus pop, clear youthful female vocal, light acoustic guitar, ukulele, hand claps, glockenspiel, bright, sunny, lighthearted, cheerful, simple catchy melody",
        "lyrics": """[Verse]
下课铃响 教学楼的走廊
阳光把影子 拉得很长很长
你推着单车 等在梧桐树旁
我把课本塞进书包 心跳有点慌
风刚好 吹乱了我的刘海
你说顺路 那我们 一起走吧
车铃叮当 穿过整条街巷
连路边的花 都在偷偷鼓掌

[Pre-Chorus]
风刚好 刚好 吹起我裙角
你笑着 笑着 把车铃按响

[Chorus]
单车与风 穿过操场和夏天
把烦恼 都留在身后很远
你载着我 骑过整条长安街
连蝉鸣 都在为我们鼓掌
单车与风 把青春吹得发亮
甜甜的 像汽水冒着泡的香
如果可以 我希望这路很长
一直骑到 星星都睡着

[Verse]
操场边的 那棵老榕树
藏着我们 说过的悄悄话
你书包里 没送出的那封信
被风吹啊吹 掉进夏天的晚霞
放学以后 一起去小卖部
一人一瓶汽水 碰个杯
日子简单 却亮得耀眼
像单车后座 那片流动的蓝天

[Pre-Chorus]
风刚好 刚好 吹起我裙角
你笑着 笑着 把车铃按响

[Chorus]
单车与风 穿过操场和夏天
把烦恼 都留在身后很远
你载着我 骑过整条长安街
连蝉鸣 都在为我们鼓掌
单车与风 把青春吹得发亮
甜甜的 像汽水冒着泡的香
如果可以 我希望这路很长
一直骑到 星星都睡着

[Bridge]
后来我们 去了不同的城市
后来的夏天 还是很亮
偶尔想起 那辆旧单车
和你回头 笑着的样子

[Outro]
单车与风
带走了夏天
也带走了 我们的十六岁""",
        "params": {"duration": 120, "bpm": 112, "keyscale": "G major", "timesignature": "4", "language": "zh", "vocal": ["female"]},
    },

    # ==================== MiniMax Music 3 ====================
    {
        "id": "mm-tibetan-electronic",
        "model": "minimax_music3",
        "name": "藏式电子 · 暗潮律动",
        "desc": "95 BPM F# 小调，低音烟嗓短句 + 轻度 Auto-Tune，颂钵只作低混点缀。",
        "tags": ["藏式电子", "男声", "烟嗓", "95 BPM"],
        "title": "暗潮",
        "style": "A modern Chinese electronic dance-pop track with dark, confident swagger. Male lead vocal: low husky smoky voice singing short rhythmic phrases, light Auto-Tune and low-octave doubled harmonies on the chorus, never shouting. Driving four-on-the-floor kick drum, crisp snare on beats 2 and 4, continuous sixteenth-note closed and open hi-hats, syncopated synth bass locked to the kick for a tight groove. Low-pass filtered verses with sparse percussion, wide-open chorus with bright aggressive lead synth layers. Subtle Tibetan singing bowl and prayer-flag snap percussion tucked low in the mix as texture only. Clean powerful low end, sidechained kick and bass, wide stereo synth field, modern punchy mastering. 95 BPM, 4/4, F# minor.",
        "lyrics": """[Intro]
夜 压下来 一半
鼓点 先来 敲门
灯 亮起 一半
我在 暗里 出声

[Verse]
步子 迈开 影子 跟上
风 穿过街口 不声不响
披着 夜色 我像 一堵墙
把所有 目光 都挡在 前方
日头 落了 轮到 我的 场
颂钵 一声 沉进 胸膛
但 那只是 一点 微光
鼓 和贝斯 才管 这晚上

[Pre-Chorus]
安静 不是 退让
是把 力气 攒到 最亮
三 二 一 落地 生根
踩稳 每一拍 的 分量

[Chorus]
夜越黑 灯越亮 影子越倔强
四拍往前推 一步一步往上
不用谁准许 不用谁来鼓掌
我在自己的节拍里 活出自己的光
夜越黑 声越响 鼓点越滚烫
低音压着场 一步一步往前闯
不用谁准许 不用谁来赞赏
我在自己的节拍里 活出自己的光

[Verse]
又一天 天没亮 就得起身
城市像 一场梦 还没回神
我咽下 那些 多余的话
把它们 压进 低音 里 翻滚
不靠嗓门 靠的是 稳
影子 站起来 比谁都长
鼓 一响 灯 就散
夜色 就是 我的 主场

[Pre-Chorus]
安静 不是 退让
是把 力气 攒到 最亮
三 二 一 落地 生根
踩稳 每一拍 的 分量

[Chorus]
夜越黑 灯越亮 影子越倔强
四拍往前推 一步一步往上
不用谁准许 不用谁来鼓掌
我在自己的节拍里 活出自己的光
夜越黑 声越响 鼓点越滚烫
低音压着场 一步一步往前闯
不用谁准许 不用谁来赞赏
我在自己的节拍里 活出自己的光

[Bridge]
有人看 天
有人看 天
我看 脚下
一步 一步 落稳
风 再大
也吹不走
扎了根 的 人

[Outro]
夜 还在
鼓 没停
我 还在
光 会来""",
        "params": {"duration": 200, "bpm": 95, "keyscale": "F# minor", "timesignature": "4", "language": "zh", "vocal": ["male"]},
    },
    {
        "id": "mm-ballad",
        "model": "minimax_music3",
        "name": "电影感情歌 · 空房间",
        "desc": "72 BPM 钢琴弦乐抒情，主歌轻诉、副歌释放的电影感女声。",
        "tags": ["情歌", "女声", "钢琴", "电影感"],
        "title": "空房间",
        "style": "A cinematic Mandarin pop ballad with deep emotion. Felt piano intro with airy pad, warm cello and strings swelling into the chorus, restrained electronic pulse and soft drums. Expressive female vocal, intimate and breathy in the verses, powerful and honest in the chorus with layered harmonies. Lush reverb, wide stereo strings, natural vocal presence. 72 BPM, 4/4, C major. Heartbreaking, healing, film-soundtrack feeling.",
        "lyrics": """[Verse]
你走后的 第一个早晨
房间里 还留着 你的香水
阳台上 晾着 那件白衬衫
风一吹 我就想起 你的背影
我把窗户 开得很大
想让新鲜空气 把你吹散
可每个角落 都有你的痕迹
连沉默 都显得 有点拥挤

[Pre-Chorus]
我以为 时间会帮我 把你抹去
可每个深夜 都在提醒我 你曾在这里

[Chorus]
这空房间 装满了 你留下的回音
每一声呼吸 都在喊 你的名字
我关掉了灯 却关不掉 思念的声音
只能在黑夜里 一遍一遍 温习你
这空房间 安静得 让人害怕
原来失去 是这么具体的东西
如果时间 真的能带走 所有痕迹
为什么 我还站在 原地

[Verse]
你送的杯子 还放在 原来的位置
我用它喝水 像什么都没发生
朋友说 出去走走 会好起来
我笑着说好 转身又走回了 这扇门
冰箱里 还有你 爱喝的酸奶
日历上 圈着 你离开的日期
我把它们 一件一件 收进纸箱
却发现 装不下 那些回忆

[Pre-Chorus]
我以为 时间会帮我 把你抹去
可每个深夜 都在提醒我 你曾在这里

[Chorus]
这空房间 装满了 你留下的回音
每一声呼吸 都在喊 你的名字
我关掉了灯 却关不掉 思念的声音
只能在黑夜里 一遍一遍 温习你
这空房间 安静得 让人害怕
原来失去 是这么具体的东西
如果时间 真的能带走 所有痕迹
为什么 我还站在原地

[Bridge]
也许有一天 我会把这房间
重新装满 新的阳光
也许有一天 再提起你名字
心口 不再那么慌
但今晚 就让我 再想一会儿吧
就当 你只是 出了趟远门

[Outro]
空房间
灯还亮着
我在等你
轻轻地 说一句
我回来了""",
        "params": {"duration": 180, "bpm": 72, "keyscale": "C major", "timesignature": "4", "language": "zh", "vocal": ["female"]},
    },
    {
        "id": "mm-cyber",
        "model": "minimax_music3",
        "name": "赛博朋克 · 霓虹雨夜",
        "desc": "110 BPM 合成器浪潮 + 冷感男声与声码器和声，复古未来感。",
        "tags": ["赛博朋克", "男声", "合成器", "110 BPM"],
        "title": "霓虹雨夜",
        "style": "A driving synthwave and cyberpunk electronic track. Punchy analog arpeggios, gated-reverb snare, heavy Moog-style bass, glowing neon pads, distorted lead synth soaring in the chorus, glitchy percussion fills. Male vocal, cool and detached, with vocoder harmonies on the chorus. Rainy neon city atmosphere, retro-futuristic 1980s synth production, wide stereo, loud punchy master. 110 BPM, 4/4, E minor.",
        "lyrics": """[Verse]
雨水打在 广告牌上
整座城市 闪着冷光
数据在 血管里流淌
我和自己 失去了连接
午夜三点 的信号站
有人在对我说 别回头看
我按掉胸口 的警报
继续往 更深的夜里 走
街边的屏幕 放着假笑
每个人都 戴着发光的面具
我数着心跳 穿过人潮
至少这声音 还属于我自己

[Pre-Chorus]
电流 穿过 我的指尖
我的影子 正在 上线

[Chorus]
霓虹雨夜 心跳 是我唯一真实的东西
在这座冰冷的城里 我把名字 重新写进光里
霓虹雨夜 别问我 是真是假
我撕开所有代码 也要留一点 自己
霓虹雨夜 雨还在下 我还在走
把碎掉的信号 一片一片 拼回胸口
就算世界 只剩下 电子回声
我也要用我的声音 大声回响

[Verse]
高架桥上 车灯连成星河
我在其中 像一粒 没名字的火
系统提示 我该更新了
可我偏要 留着 这点不完美
他们说 麻木 才是安全
我偏要 痛得 清醒一点
把有温度的话 写进代码里
哪怕下一秒 就被清理

[Pre-Chorus]
电流 穿过 我的指尖
我的影子 正在 上线

[Chorus]
霓虹雨夜 心跳 是我唯一真实的东西
在这座冰冷的城里 我把名字 重新写进光里
霓虹雨夜 别问我 是真是假
我撕开所有代码 也要留一点 自己
霓虹雨夜 雨还在下 我还在走
把碎掉的信号 一片一片 拼回胸口
就算世界 只剩下 电子回声
我也要用我的声音 大声回响

[Bridge]
如果有一天 我也变成 一串数据
请记得 我曾为 一朵云停下脚步
在霓虹尽头 有人关掉了世界
而我 选择 打开自己的灯

[Outro]
霓虹雨夜
雨还在下
我还在这里
真实地 呼吸""",
        "params": {"duration": 160, "bpm": 110, "keyscale": "E minor", "timesignature": "4", "language": "zh", "vocal": ["male"]},
    },
    {
        "id": "mm-healing",
        "model": "minimax_music3",
        "name": "治愈民谣 · 午后微风",
        "desc": "94 BPM 指弹吉他 + 轻打击乐，软糯女声的松弛午后小调。",
        "tags": ["民谣", "女声", "治愈", "94 BPM"],
        "title": "午后微风",
        "style": "A warm acoustic folk-pop song, light and healing. Fingerpicked acoustic guitar, soft ukulele, light shaker and cajon, gentle brushed drums entering the second verse, warm upright bass, soft glockenspiel sparkles. Clear gentle female vocal with close doubled harmonies on the chorus. Sunny afternoon, breezy, cozy, organic room-sound production. 94 BPM, 4/4, G major.",
        "lyrics": """[Verse]
阳光落在 窗台的绿植上
一杯咖啡 慢慢地变凉
楼下的猫 打了个哈欠
我也跟着 伸了个懒腰
今天不用 赶着去哪里
手机调成 安静的模式
日子像一首 轻轻哼的歌
不紧不慢 刚刚好

[Pre-Chorus]
风从窗缝 钻进屋里
轻轻翻了翻 我摊开的书页

[Chorus]
午后微风 吹走所有烦恼
把心事 都晾在 阳光下慢慢晒
别急着长大 别急着回答
这一刻的温柔 就值得留下
午后微风 把天空吹成浅蓝
我听见 时间在 轻轻打拍子
什么都不做 也很好呀
把生活 过成 一首慢慢唱的歌

[Verse]
巷口的店 换了新的招牌
老板还是 会多送一勺糖
面包的香气 飘过整条街
把路过的人 都泡得软软的
我沿着河堤 慢慢地走
看小孩子 追着泡泡跑
忽然觉得 生活没那么复杂
只要今天 有风 有光 有咖啡

[Pre-Chorus]
风从窗缝 钻进屋里
轻轻翻了翻 我摊开的书页

[Chorus]
午后微风 吹走所有烦恼
把心事 都晾在 阳光下慢慢晒
别急着长大 别急着回答
这一刻的温柔 就值得留下
午后微风 把天空吹成浅蓝
我听见 时间在 轻轻打拍子
什么都不做 也很好呀
把生活 过成 一首慢慢唱的歌

[Bridge]
如果累的时候 就停下来
看看云 看看树 看看窗外的光
世界不会 因为你休息一会儿
就把你丢下

[Outro]
午后微风
慢慢吹
把日子 吹得很轻
很好""",
        "params": {"duration": 150, "bpm": 94, "keyscale": "G major", "timesignature": "4", "language": "zh", "vocal": ["female"]},
    },
]

# ==================== ACE Music v1 Flash ====================
# 歌词沿用现有高质量模板，风格替换为 Flash 偏好的自然语言 caption（官方模板写法：
# 流派 + BPM/拍号/调性/语言 + 人声 + 乐器编制 + 段落编排 + 混音制作），配套参数保持与 caption 一致。
def _flash_clone(src_id, new_id, name, desc, tags, style):
    src = next(t for t in TEMPLATES if t["id"] == src_id)
    return {
        "id": new_id,
        "model": "ace_music_flash",
        "name": name,
        "desc": desc,
        "tags": tags,
        "title": src["title"],
        "style": style,
        "lyrics": src["lyrics"],
        "params": dict(src["params"]),
    }


TEMPLATES += [
    _flash_clone(
        "yue2-guofeng", "flash-guofeng", "古风 · 月下长安",
        "复用古风女声歌词：古筝竹笛 + 弦乐铺底，76 BPM D 小调，caption 已写清编制与段落编排。",
        ["古风", "女声", "竹笛", "抒情"],
        "A poetic Chinese ancient-style ballad (guofeng), 76 BPM, 4/4, D minor, Mandarin-language vocals. "
        "Lead is a gentle, clear female voice with a soft airy tone and subtle vibrato, doubled lightly in the choruses. "
        "Instrumentation: guzheng arpeggios, bamboo flute (dizi) melody, erhu countermelody, warm string pad, soft pipa plucks, deep frame drum and light woodblock percussion, rounded bass. "
        "Intro: solo guzheng over distant wind chimes. Verses stay sparse with guzheng, flute and voice. Pre-choruses add string swell and light percussion. Choruses open up with full strings, flute countermelody and soft backing harmonies. Bridge drops to flute and erhu duet, then the final chorus returns fuller and ends on a sustained guzheng chord. "
        "Production: intimate, warm, slightly vintage mix, wide natural reverb, gentle low end, smooth vocal presence, no harsh brightness."),
    _flash_clone(
        "yue2-citypop", "flash-citypop", "都市流行 · 深夜地铁",
        "复用城市抒情男声歌词：钢琴 + 弦乐 + 微哑男声，78 BPM C 大调，适合深夜氛围。",
        ["流行", "男声", "钢琴", "都市"],
        "A late-night Chinese city pop ballad, 78 BPM, 4/4, C major, Mandarin-language vocals. "
        "Lead is a warm, slightly husky male voice with a conversational, emotional delivery, joined by soft female harmony stacks in the choruses. "
        "Instrumentation: felt piano chords, lush string ensemble, clean electric guitar licks, mellow synth pad, round fretless-style bass, restrained drum kit with rim clicks and soft kick, subtle vinyl noise texture. "
        "Intro: lone piano motif with subway ambience. Verses are intimate with piano, bass and voice. Pre-choruses bring in string swells and light cymbal rolls. Choruses add full strings, guitar leads and layered harmonies. Bridge strips back to piano and voice with a heartbeat-like kick, then the last chorus peaks and fades on piano and strings. "
        "Production: warm analog-style mix, soft top end, tight low end, spacious vocal reverb, gentle bus compression, tasteful tape saturation."),
    _flash_clone(
        "ace-edm", "flash-edm", "活力电子舞曲 · 心跳节拍",
        "复用正能量舞曲男声歌词：128 BPM A 小调四拍底鼓 + 切分贝斯，高能量副歌。",
        ["电子舞曲", "男声", "128 BPM", "四拍底鼓"],
        "An energetic electronic dance pop anthem, 128 BPM, 4/4, A minor, Mandarin-language vocals. "
        "Lead is a bright, confident male voice with a punchy rhythmic delivery, backed by a layered gang-vocal chorus. "
        "Instrumentation: four-on-the-floor kick, crisp snare on beats 2 and 4, sixteenth-note hi-hats, syncopated synth bass, bright supersaw lead, plucked arpeggio synth, sidechained pad, risers and impact hits at section changes. "
        "Intro: filtered arpeggio and riser into a drop with kick and bass. Verses keep the groove lean with bass, drums and pluck synth. Pre-choruses build with snare rolls and rising pads. Choruses are full-power with supersaw chords, lead hook and layered vocals. Bridge breaks down to a filtered vocal and half-time drums, then a final drop with an extra lead countermelody and a short tail. "
        "Production: modern club mix, loud and clean, tight punchy low end, wide bright synths, controlled vocal reverb and delay, light sidechain pumping."),
    _flash_clone(
        "mm-cyber", "flash-cyber", "赛博朋克 · 霓虹雨夜",
        "复用赛博朋克男声歌词：110 BPM E 小调，合成器波 + 电子鼓 + 雨夜氛围。",
        ["赛博朋克", "男声", "合成器", "霓虹"],
        "A dark synthwave cyberpunk track, 110 BPM, 4/4, E minor, Mandarin-language vocals. "
        "Lead is a cool, slightly processed male voice with a low crooning tone, doubled by a robotic vocoder layer in the choruses. "
        "Instrumentation: analog-style synth bass sequence, gated reverb drums with electronic snare, glassy FM bell arpeggios, detuned pad chords, distorted lead synth, distant rain and city noise textures. "
        "Intro: rain ambience, neon hum and a pulsing synth arpeggio. Verses ride a steady bass sequence with sparse drums and voice. Pre-choruses add rising pads and snare builds. Choruses hit with wide detuned chords, driving drums and vocoder harmony. Bridge drops to filtered pads and a spoken-soft vocal, then the final chorus doubles the arpeggio and ends on a fading synth tail. "
        "Production: moody nocturnal mix, wide stereo synths, saturated low end, gated snare reverb, glossy vocal delay, cinematic noise floor."),
]
