# -*- coding: utf-8 -*-
"""
音乐创作与仿写工作台 - 本地后端
职责：
  1. 代理 ComfyUI API（解决浏览器跨域），并做健康检查
  2. 构造三套音乐模型的出歌工作流（YuE2 / MiniMax Music3 / ACE-Step 1.5）
  3. 草稿（风格+歌词）保存/读取
  4. 生成历史自动保存（含完整参数、歌词、解读、产物）
  5. 歌词仿写解读引擎
  6. 音频文件代理
  7. 参考音频上传（仿写模式，mp3/m4a）
"""

import os, json, time, uuid, urllib.request, urllib.error, threading, re, mimetypes, sys, subprocess
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote
from datetime import datetime

import lyrics_engine
import templates as tpl_lib
import sfx as sfx_engine
import editor as editor_engine
import pyenv
import tools as tools_engine

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
HISTORY_DIR = os.path.join(DATA, "history")
DRAFTS_DIR = os.path.join(DATA, "drafts")
OUTPUT_DIR = os.path.join(DATA, "output")
REFERENCE_DIR = os.path.join(DATA, "reference")
FRONTEND = os.path.join(ROOT, "frontend")
for d in (HISTORY_DIR, DRAFTS_DIR, OUTPUT_DIR, REFERENCE_DIR):
    os.makedirs(d, exist_ok=True)

COMFY = "http://127.0.0.1:8188"
PORT = 8765

# ComfyUI 的 input 目录（参考音频上传后送入这里，供 LoadAudio 读取）
COMFY_INPUT = os.environ.get("COMFY_INPUT_DIR", r"C:\Users\Administrator\ComfyUI-Installs\ComfyUI\ComfyUI\input")
AUDIO_ENCODER = "sheetsage2_bf16.safetensors"  # 旋律提取编码器

# 允许上传的参考音频扩展名与大小上限（30MB）
ALLOWED_AUDIO_EXT = {".mp3", ".m4a"}
MAX_AUDIO_BYTES = 30 * 1024 * 1024

# 生成任务内存跟踪 {prompt_id: {...}}
JOBS = {}
JOBS_LOCK = threading.Lock()

# ---------------- ComfyUI 代理 ----------------
def comfy_get(path, timeout=15):
    req = urllib.request.Request(COMFY + path)
    return urllib.request.urlopen(req, timeout=timeout).read()

def comfy_post(path, payload, timeout=30):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(COMFY + path, data=data, headers={"Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=timeout).read()

def get_object_info():
    return json.loads(comfy_get("/object_info", timeout=25))

def _enum(obj_info, node, input_name):
    """安全提取某节点某输入的可选项列表"""
    try:
        return obj_info[node]["input"]["required"][input_name][0]
    except Exception:
        return []

def discover_models():
    """从 ComfyUI 实时读取本机可用音乐模型"""
    try:
        oi = get_object_info()
    except Exception as e:
        return {"ok": False, "error": f"无法连接 ComfyUI: {e}"}
    ckpts = _enum(oi, "CheckpointLoaderSimple", "ckpt_name")
    unets = _enum(oi, "UNETLoader", "unet_name")
    clips = _enum(oi, "CLIPLoader", "clip_name")
    vaes = _enum(oi, "VAELoader", "vae_name")

    def pick(lst, keys):
        return [x for x in lst if any(k in x.lower() for k in keys)]

    return {
        "ok": True,
        "comfy": COMFY,
        "models": {
            "yue2": {
                "name": "YuE2 · 中文歌曲",
                "desc": "中文演唱最强，支持段落标记歌词，适合古风/流行中文歌",
                "ckpts": pick(ckpts, ["yue2"]),
                "recommended": "yue2_3b_int8_convrot.safetensors",
            },
            "minimax_music3": {
                "name": "MiniMax Music 3",
                "desc": "文生音乐/歌曲，caption+lyrics 双输入，旋律稳定",
                "unets": pick(unets, ["minimax_music3_dit"]),
                "clips": pick(clips, ["minimax_music3_text_encoder"]),
                "vaes": pick(vaes, ["minimax_music3_dav"]),
            },
            "ace_step15": {
                "name": "ACE-Step 1.5 Turbo",
                "desc": "支持 BPM/调性/拍号/语言精细控制，续写重绘翻唱全能",
                "unets": pick(unets, ["acestep_v1.5"]),
                "clips": pick(clips, ["qwen_0.6b_ace15"]),
                "clips_lm": pick(clips, ["qwen_4b_ace15", "qwen_1.7b_ace15"]),
                "vaes": pick(vaes, ["ace_1.5_vae"]),
            },
            "ace_music_flash": {
                "name": "ACE Music v1 Flash",
                "desc": "2B 开源音乐模型，caption+歌词出歌（48kHz，最长 10 分钟），先用 ABC 谱写旋律与规划再出声",
                "ckpts": pick(ckpts, ["ace_music_v1_flash"]),
                "recommended": "ace_music_v1_flash_int8_convrot.safetensors",
            },
        },
        "raw": {"ckpts": ckpts, "unets": unets, "clips": clips, "vaes": vaes},
    }

# ---------------- 工作流构造 ----------------
def apply_vocal(style, vocal):
    """把男声/女声选择注入风格提示词（两者都不选则原样返回）"""
    hints = {"male": "男声, male vocal, deep masculine voice",
             "female": "女声, female vocal, soft feminine voice"}
    parts = [hints[v] for v in ("male", "female") if v in (vocal or []) and v in hints]
    if not parts:
        return style
    return ", ".join(parts) + ", " + (style or "")

def build_yue2_prompt(cfg):
    style = apply_vocal(cfg["style"], cfg.get("vocal"))
    lyrics = cfg["lyrics"]
    seed = int(cfg.get("seed", 0))
    duration = float(cfg.get("duration", 90))
    ckpt = cfg.get("yue2_ckpt") or "yue2_3b_int8_convrot.safetensors"
    # YuE2 节点自身的 mode 只能是 full/melody；业务的创作/仿写模式存在 cfg["work_mode"]
    mode = cfg.get("yue2_mode", "full")
    if mode not in ("full", "melody"):
        mode = "full"

    # 有参考音频时，走 music-cover 链路：LoadAudio → AudioEncoder → SheetSage2(ABC) → YuE2(melody)
    ref = (cfg.get("reference_audio") or "").strip()
    if ref:
        return {
            "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt}},
            "6": {"class_type": "SeedNode", "inputs": {"seed": seed, "control_after_generate": "fixed"}},
            "30": {"class_type": "LoadAudio", "inputs": {"audio": ref}},
            "31": {"class_type": "AudioEncoderLoader", "inputs": {"audio_encoder_name": AUDIO_ENCODER}},
            "32": {"class_type": "SheetSage2AudioToABC", "inputs": {
                "audio_encoder": ["31", 0], "audio": ["30", 0], "mode": "melody"}},
            "25": {"class_type": "YuE2GenerateMusic", "inputs": {
                "clip": ["1", 1], "style": style, "lyrics": lyrics, "abc": ["32", 0],
                "seed": ["6", 0], "mode": "melody", "max_duration": duration,
                "temperature": 1.0, "top_p": 0.95, "top_k": 100,
                "repetition_penalty": 1.2, "cfg_scale": 1.0}},
            "18": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["25", 0]}},
            "5": {"class_type": "EmptyYuE2LatentAudio", "inputs": {"seconds": ["25", 1], "batch_size": 1}},
            "8": {"class_type": "KSampler", "inputs": {
                "model": ["1", 0], "seed": ["6", 0], "steps": 32, "cfg": 1.0,
                "sampler_name": "dpm_2", "scheduler": "sgm_uniform",
                "positive": ["25", 0], "negative": ["18", 0],
                "latent_image": ["5", 0], "denoise": 1.0}},
            "9": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["8", 0], "vae": ["1", 2]}},
            "26": {"class_type": "SaveAudioMP3", "inputs": {
                "audio": ["9", 0], "filename_prefix": "MusicStudio/cover", "quality": "320k"}},
        }
    return {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt}},
        "6": {"class_type": "SeedNode", "inputs": {"seed": seed, "control_after_generate": "fixed"}},
        "25": {"class_type": "YuE2GenerateMusic", "inputs": {
            "clip": ["1", 1], "style": style, "lyrics": lyrics, "abc": "",
            "seed": ["6", 0], "mode": mode, "max_duration": duration,
            "temperature": 1.0, "top_p": 0.95, "top_k": 100,
            "repetition_penalty": 1.2, "cfg_scale": 1.0}},
        "18": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["25", 0]}},
        "5": {"class_type": "EmptyYuE2LatentAudio", "inputs": {"seconds": ["25", 1], "batch_size": 1}},
        "8": {"class_type": "KSampler", "inputs": {
            "model": ["1", 0], "seed": ["6", 0], "steps": 32, "cfg": 1.0,
            "sampler_name": "dpm_2", "scheduler": "sgm_uniform",
            "positive": ["25", 0], "negative": ["18", 0],
            "latent_image": ["5", 0], "denoise": 1.0}},
        "9": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["8", 0], "vae": ["1", 2]}},
        "26": {"class_type": "SaveAudioMP3", "inputs": {
            "audio": ["9", 0], "filename_prefix": "MusicStudio/yue2", "quality": "320k"}},
    }

def build_minimax_prompt(cfg):
    caption = apply_vocal(cfg["style"], cfg.get("vocal"))
    lyrics = cfg["lyrics"]
    seed = int(cfg.get("seed", 0))
    duration = float(cfg.get("duration", 90))
    unet = cfg.get("mm_unet") or "minimax_music3_dit_fp16.safetensors"
    clip = cfg.get("mm_clip") or "minimax_music3_text_encoder_pruned_int8_convrot.safetensors"
    vae = cfg.get("mm_vae") or "minimax_music3_dav.safetensors"
    return {
        "6": {"class_type": "UNETLoader", "inputs": {"unet_name": unet, "weight_dtype": "default"}},
        "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": clip, "type": "minimax", "device": "default"}},
        "7": {"class_type": "VAELoader", "inputs": {"vae_name": vae}},
        "13": {"class_type": "MiniMaxMusic3TextEncode", "inputs": {
            "clip": ["3", 0], "caption": caption, "lyrics": lyrics,
            "seed": seed, "max_duration": duration, "cfg_scale": 1.7, "top_k": 50}},
        "10": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["13", 0]}},
        "15": {"class_type": "EmptyMiniMaxMusic3LatentAudio", "inputs": {"seconds": duration, "batch_size": 1}},
        "9": {"class_type": "KSampler", "inputs": {
            "model": ["6", 0], "seed": seed, "steps": 30, "cfg": 1.7,
            "sampler_name": "euler", "scheduler": "simple",
            "positive": ["13", 0], "negative": ["10", 0],
            "latent_image": ["15", 0], "denoise": 1.0}},
        "12": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["9", 0], "vae": ["7", 0]}},
        "26": {"class_type": "SaveAudioMP3", "inputs": {
            "audio": ["12", 0], "filename_prefix": "MusicStudio/minimax3", "quality": "320k"}},
    }

def build_ace_prompt(cfg):
    tags = apply_vocal(cfg["style"], cfg.get("vocal"))
    lyrics = cfg["lyrics"]
    seed = int(cfg.get("seed", 0))
    duration = float(cfg.get("duration", 90))
    bpm = int(cfg.get("bpm", 120))
    key = cfg.get("keyscale", "C major")
    timesig = str(cfg.get("timesignature", "4"))
    language = cfg.get("language", "zh")
    unet = cfg.get("ace_unet") or "acestep_v1.5_turbo.safetensors"
    # ACE-Step 1.5 需要两个文本编码器：0.6B 负责条件句向量，4B 负责生成音频语义 code
    clip_base = cfg.get("ace_clip") or "qwen_0.6b_ace15.safetensors"
    clip_lm = cfg.get("ace_clip_lm") or "qwen_4b_ace15.safetensors"
    vae = cfg.get("ace_vae") or "ace_1.5_vae.safetensors"
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": unet, "weight_dtype": "default"}},
        "3": {"class_type": "DualCLIPLoader", "inputs": {
            "clip_name1": clip_base, "clip_name2": clip_lm, "type": "ace", "device": "default"}},
        "7": {"class_type": "VAELoader", "inputs": {"vae_name": vae}},
        "13": {"class_type": "TextEncodeAceStepAudio1.5", "inputs": {
            "clip": ["3", 0], "tags": tags, "lyrics": lyrics, "seed": seed,
            "bpm": bpm, "duration": duration, "timesignature": timesig,
            "language": language, "keyscale": key,
            "generate_audio_codes": True, "cfg_scale": 2.0,
            "temperature": 0.85, "top_p": 0.9, "top_k": 0, "min_p": 0.0}},
        "10": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["13", 0]}},
        "15": {"class_type": "EmptyAceStep1.5LatentAudio", "inputs": {"seconds": duration, "batch_size": 1}},
        "17": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": 3.0}},
        "9": {"class_type": "KSampler", "inputs": {
            "model": ["17", 0], "seed": seed, "steps": 8, "cfg": 1.0,
            "sampler_name": "euler", "scheduler": "simple",
            "positive": ["13", 0], "negative": ["10", 0],
            "latent_image": ["15", 0], "denoise": 1.0}},
        "12": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["9", 0], "vae": ["7", 0]}},
        "26": {"class_type": "SaveAudioMP3", "inputs": {
            "audio": ["12", 0], "filename_prefix": "MusicStudio/ace15", "quality": "320k"}},
    }

def build_ace_flash_prompt(cfg):
    """ACE Music v1 Flash：单文件 checkpoint（MODEL/CLIP/VAE 全内置）。

    流程对齐官方模板 audio_ace_music_flash：
      GenerateABC(caption+lyrics → ABC 谱 + YAML plan)
        → GenerateMusic(caption+歌词+谱+plan → CONDITIONING + 实际秒数)
        → EmptyAceMusicFlashLatentAudio(按实际秒数建 latent)
        → KSampler(15 步, cfg=1.0, ab3/simple) → VAEDecodeAudio → SaveAudioAdvanced(mp3)
    模型不直接吃 bpm/keyscale/language 参数：这些由 plan 阶段从 caption 推断，
    需要精确控制时把 BPM / 调性 / 拍号 / 语言写进风格描述即可。
    """
    caption = apply_vocal(cfg["style"], cfg.get("vocal"))
    lyrics = cfg["lyrics"]
    seed = int(cfg.get("seed", 0))
    duration = max(0.08, min(600.0, float(cfg.get("duration", 90))))
    ckpt = cfg.get("flash_ckpt") or "ace_music_v1_flash_int8_convrot.safetensors"
    use_score = bool(cfg.get("flash_use_abc", True))   # True=先生成 ABC 谱+plan（官方默认，结构更好）；False=不写谱，最快
    steps = int(cfg.get("flash_steps", 15))
    music_inputs = {
        "clip": ["1", 1], "caption": caption, "lyrics": lyrics,
        "duration": duration, "seed": seed,
        "use_abc": False,
        "music_temperature": 1.0, "music_top_k": 100, "music_top_p": 0.95,
        "music_repetition_penalty": 1.2, "music_penalty_window": 50,
        "abc_temperature": 0.7, "abc_top_k": 30, "abc_top_p": 0.9,
        "abc_repetition_penalty": 1.005, "abc_penalty_window": 100,
        "loop_depth": 2,
    }
    prompt = {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt}},
        "9": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["7", 0]}},
        "8": {"class_type": "EmptyAceMusicFlashLatentAudio", "inputs": {
            "seconds": ["7", 1], "batch_size": 1}},
        "10": {"class_type": "KSampler", "inputs": {
            "model": ["1", 0], "seed": seed, "steps": steps, "cfg": 1.0,
            "sampler_name": "ab3", "scheduler": "simple",
            "positive": ["7", 0], "negative": ["9", 0],
            "latent_image": ["8", 0], "denoise": 1.0}},
        "11": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["10", 0], "vae": ["1", 2]}},
        "12": {"class_type": "SaveAudioAdvanced", "inputs": {
            "audio": ["11", 0], "filename_prefix": "MusicStudio/ace_flash",
            "format": "mp3", "format.quality": "V0"}},
    }
    if use_score:
        # GenerateABC 写 plan + ABC 谱，两个输出分别接到 GenerateMusic 的 plan 与 abc 输入
        prompt["6"] = {"class_type": "AceMusicFlashGenerateABC", "inputs": {
            "clip": ["1", 1], "caption": caption, "lyrics": lyrics,
            "duration": duration, "seed": seed, "max_abc_tokens": 8192,
            "plan_mode": "generate",
            "plan_mode.plan_temperature": 1.0, "plan_mode.plan_top_k": 30,
            "plan_mode.plan_top_p": 0.9, "plan_mode.plan_repetition_penalty": 1.0,
            "plan_mode.plan_penalty_window": 0,
            "abc_temperature": 0.7, "abc_top_k": 30, "abc_top_p": 0.9,
            "abc_repetition_penalty": 1.005, "abc_penalty_window": 100,
            "loop_depth": 2}}
        music_inputs.update({"plan_mode": "use supplied plan",
                             "plan_mode.plan": ["6", 1], "abc": ["6", 0]})
    else:
        music_inputs.update({
            "plan_mode": "generate",
            "plan_mode.plan_temperature": 1.0, "plan_mode.plan_top_k": 30,
            "plan_mode.plan_top_p": 0.9, "plan_mode.plan_repetition_penalty": 1.0,
            "plan_mode.plan_penalty_window": 0, "abc": ""})
    prompt["7"] = {"class_type": "TextEncodeAceMusicFlash", "inputs": music_inputs}
    return prompt

BUILDERS = {
    "yue2": build_yue2_prompt,
    "minimax_music3": build_minimax_prompt,
    "ace_step15": build_ace_prompt,
    "ace_music_flash": build_ace_flash_prompt,
}

# ---------------- 数据持久化 ----------------
def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)

def load_json(path, default=None):
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default

def history_record(rec):
    save_json(os.path.join(HISTORY_DIR, rec["id"] + ".json"), rec)

def list_history():
    items = []
    for fn in os.listdir(HISTORY_DIR):
        if fn.endswith(".json"):
            r = load_json(os.path.join(HISTORY_DIR, fn))
            if r:
                items.append(r)
    items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    # 列表不返回完整歌词/解读，减小体积
    return [{k: v for k, v in r.items() if k not in ("analysis", "prompt")} for r in items]

def drafts_index():
    p = os.path.join(DRAFTS_DIR, "index.json")
    return load_json(p, {"drafts": []})

# ---------------- 后台轮询产物 ----------------
def poll_job(prompt_id, rec):
    """后台线程：轮询 ComfyUI history，拿到输出文件名后回填历史记录"""
    deadline = time.time() + 3600  # 最长 1 小时
    last_progress = 0
    while time.time() < deadline:
        # 若任务被用户取消，停止轮询并更新历史记录
        with JOBS_LOCK:
            if prompt_id in JOBS and JOBS[prompt_id].get("status") == "cancelled":
                rec["status"] = "cancelled"
                history_record(rec)
                return
        try:
            h = json.loads(comfy_get(f"/history/{prompt_id}", timeout=10))
            if prompt_id in h:
                entry = h[prompt_id]
                st = entry.get("status", {})
                if st.get("completed"):
                    outputs = entry.get("outputs", {})
                    saved = []
                    for node_out in outputs.values():
                        for key in ("audio", "gifs"):
                            for f in node_out.get(key, []):
                                saved.append({
                                    "filename": f.get("filename"),
                                    "subfolder": f.get("subfolder", ""),
                                    "type": f.get("type", "output"),
                                })
                    rec["status"] = "completed"
                    rec["completed_at"] = datetime.now().isoformat(timespec="seconds")
                    rec["outputs"] = saved
                    # 生成歌曲的同时生成对应 LRC 同步歌词（失败不影响主流程）
                    try:
                        editor_engine.attach_record_lrc(rec, force=True)
                    except Exception:
                        pass
                    history_record(rec)
                    with JOBS_LOCK:
                        if prompt_id in JOBS:
                            JOBS[prompt_id]["status"] = "completed"
                            JOBS[prompt_id]["outputs"] = saved
                    return
        except Exception:
            pass
        # 更新进度提示
        now = time.time()
        if now - last_progress > 8:
            last_progress = now
            with JOBS_LOCK:
                if prompt_id in JOBS:
                    JOBS[prompt_id]["elapsed"] = int(now - JOBS[prompt_id].get("start_ts", now))
        time.sleep(2)
    rec["status"] = "timeout"
    history_record(rec)

# ---------------- 参考音频上传 ----------------
def safe_audio_name(original, token):
    """生成安全的 ComfyUI 文件名：MSREF_<短token>_<安全名>.<ext>，避免中文/特殊字符与覆盖"""
    ext = os.path.splitext(original or "")[1].lower()
    if ext not in ALLOWED_AUDIO_EXT:
        ext = ".mp3"
    base = os.path.splitext(os.path.basename(original or "ref"))[0]
    base = re.sub(r"[^A-Za-z0-9_-]+", "_", base).strip("_")[:24] or "ref"
    return f"MSREF_{token}_{base}{ext}"

def upload_audio_to_comfy(local_path, filename):
    """把本地音频送入 ComfyUI input 目录。优先走官方上传 API，失败则直接写盘。"""
    boundary = "----MusicStudioBoundary" + uuid.uuid4().hex
    with open(local_path, "rb") as f:
        payload = f.read()
    body = bytearray()
    body += f"--{boundary}\r\n".encode()
    body += f'Content-Disposition: form-data; name="image"; filename="{filename}"\r\n'.encode()
    body += b"Content-Type: application/octet-stream\r\n\r\n"
    body += payload
    body += f"\r\n--{boundary}\r\n".encode()
    body += b'Content-Disposition: form-data; name="type"\r\n\r\n'
    body += b"input\r\n"
    body += f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        COMFY + "/upload/image", data=bytes(body),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        resp = json.loads(urllib.request.urlopen(req, timeout=40).read())
        return resp.get("name", filename), resp.get("subfolder", ""), True
    except Exception:
        # 降级：直接写入 ComfyUI 的 input 目录
        os.makedirs(COMFY_INPUT, exist_ok=True)
        target = os.path.join(COMFY_INPUT, filename)
        with open(target, "wb") as f:
            f.write(payload)
        return filename, "", False

# ---------------- 参考音频风格分析 ----------------
ANALYZER_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "audio_analyzer.py")
ANALYZER_SCHEMA = 2   # 分析结果结构版本；升级分析器时递增以自动失效旧缓存


def find_analyzer_python():
    """查找带有 librosa 的 Python（与 LRC 人声分离共用 pyenv 的探测与缓存）"""
    return pyenv.find_analyzer_python(COMFY_INPUT)


_ANALYZE_LOCKS = {}
_ANALYZE_LOCKS_GUARD = threading.Lock()


def _analyze_lock_for(local_name):
    """同一文件的并发分析请求串行化，避免重复跑 Demucs 抢占显存"""
    with _ANALYZE_LOCKS_GUARD:
        lk = _ANALYZE_LOCKS.get(local_name)
        if lk is None:
            lk = threading.Lock()
            _ANALYZE_LOCKS[local_name] = lk
        return lk


def analyze_reference_audio(local_name, force=False):
    """调用 audio_analyzer.py 分析参考音频的风格，结果会缓存到 <文件>.analysis.json"""
    if not local_name or os.path.basename(local_name) != local_name:
        raise ValueError("非法文件名")
    p = os.path.join(REFERENCE_DIR, local_name)
    if not os.path.exists(p):
        raise FileNotFoundError("音频文件不存在")
    cache_path = p + ".analysis.json"
    meta = load_json(p + ".json", {}) or {}
    if not force:
        cached = load_json(cache_path, None)
        if cached and cached.get("ok") and cached.get("schema") == ANALYZER_SCHEMA:
            return cached

    with _analyze_lock_for(local_name):
        # 等锁期间可能已有同文件的请求算完并写入缓存
        if not force:
            cached = load_json(cache_path, None)
            if cached and cached.get("ok") and cached.get("schema") == ANALYZER_SCHEMA:
                return cached
        return _run_analyzer(p, local_name, meta, cache_path)


def _kill_tree(pid):
    """结束进程及其子进程（Windows 用 taskkill /T，避免孤儿进程继续占用显存）"""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        else:
            os.kill(pid, 9)
    except Exception:
        pass


def _run_analyzer(p, local_name, meta, cache_path):
    py = find_analyzer_python()
    if not py:
        diag = pyenv.diag_text()
        raise RuntimeError("未找到可用于音频分析的 Python 环境（需要 librosa）" + (("｜" + diag) if diag else ""))
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    # Demucs 权重已在本机缓存，强制离线加载，避免 huggingface_hub 联网校验在代理环境下挂住
    env["HF_HUB_OFFLINE"] = "1"
    env["HF_HUB_DISABLE_TELEMETRY"] = "1"
    env["TRANSFORMERS_OFFLINE"] = "1"
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW，避免弹黑框
    proc = subprocess.Popen(
        [py, ANALYZER_SCRIPT, p, meta.get("original") or local_name],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, **kwargs)
    try:
        out_b, err_b = proc.communicate(timeout=240)
    except subprocess.TimeoutExpired:
        _kill_tree(proc.pid)
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        raise RuntimeError("音频分析超时（模型显存被占用时可能变慢，请稍后重试）")
    out = (out_b or b"").decode("utf-8", "ignore").strip()
    err = (err_b or b"").decode("utf-8", "ignore").strip()
    lines = [ln for ln in out.splitlines() if ln.strip()]
    result = None
    for ln in reversed(lines):
        if ln.lstrip().startswith("{"):
            try:
                result = json.loads(ln)
                break
            except Exception:
                continue
    if result is None:
        raise RuntimeError("音频分析失败：%s" % (err[-400:] or out[-400:] or ("分析器无输出，退出码 %s" % proc.returncode)))
    if not result.get("ok"):
        raise RuntimeError(result.get("error") or "音频分析失败")
    result["analyzed_at"] = datetime.now().isoformat(timespec="seconds")
    result["local"] = local_name
    save_json(cache_path, result)
    return result


def list_reference_audio():
    items = []
    for fn in os.listdir(REFERENCE_DIR):
        if os.path.splitext(fn)[1].lower() in ALLOWED_AUDIO_EXT:
            p = os.path.join(REFERENCE_DIR, fn)
            meta_path = p + ".json"
            meta = load_json(meta_path, {}) or {}
            items.append({
                "local": fn,
                "comfy_name": meta.get("comfy_name", ""),
                "subfolder": meta.get("subfolder", ""),
                "original": meta.get("original", fn),
                "size": os.path.getsize(p),
                "uploaded_at": meta.get("uploaded_at", ""),
                "has_analysis": os.path.exists(p + ".analysis.json"),
            })
    items.sort(key=lambda x: x.get("uploaded_at", ""), reverse=True)
    return items

# ---------------- HTTP Handler ----------------
def _ascii_download_name(name):
    """Content-Disposition 的 ASCII 回退文件名：中文名取扩展名，其余取 ASCII 部分"""
    name = str(name or "")
    root, ext = os.path.splitext(name)
    a = root.encode("ascii", "ignore").decode().strip().replace('"', "")
    e = re.sub(r"[^A-Za-z0-9.]", "", ext.encode("ascii", "ignore").decode())
    if e and not e.startswith("."):
        e = "." + e
    return (a or "download") + (e if e and len(e) <= 8 else "")


class Handler(BaseHTTPRequestHandler):
    server_version = "MusicStudio/1.0"

    def log_message(self, fmt, *args):
        print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), fmt % args))

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self._send(200, b"")

    def do_GET(self):
        u = urlparse(self.path)
        path = u.path
        qs = parse_qs(u.query)
        try:
            if path == "/" or path == "/index.html":
                return self.serve_file(os.path.join(FRONTEND, "index.html"), "text/html; charset=utf-8")
            if path == "/app.js":
                return self.serve_file(os.path.join(FRONTEND, "app.js"), "application/javascript; charset=utf-8")
            if path == "/style.css":
                return self.serve_file(os.path.join(FRONTEND, "style.css"), "text/css; charset=utf-8")
            if path == "/editor.js":
                return self.serve_file(os.path.join(FRONTEND, "editor.js"), "application/javascript; charset=utf-8")
            if path == "/tools.js":
                return self.serve_file(os.path.join(FRONTEND, "tools.js"), "application/javascript; charset=utf-8")
            if path == "/api/health":
                try:
                    comfy_get("/queue", timeout=10)  # 轻量心跳端点，避免每次拉取 9MB 的 object_info
                    return self._send(200, {"ok": True, "comfy": COMFY})
                except Exception as e:
                    return self._send(200, {"ok": False, "comfy": COMFY, "error": str(e)})
            if path == "/api/models":
                return self._send(200, discover_models())
            if path == "/api/templates":
                return self._send(200, {"ok": True, "tips": tpl_lib.MODEL_TIPS, "templates": tpl_lib.TEMPLATES})
            if path == "/api/history":
                return self._send(200, {"ok": True, "items": list_history()})
            if path == "/api/history/get":
                hid = qs.get("id", [""])[0]
                r = load_json(os.path.join(HISTORY_DIR, hid + ".json"))
                lrc_text = ""
                if r and r.get("status") == "completed":
                    try:
                        had = bool(r.get("lrc"))
                        _meta, lrc_text = editor_engine.record_lrc_text(r)
                        if not had and r.get("lrc"):
                            history_record(r)   # 老作品补写 LRC 摘要字段
                    except Exception:
                        lrc_text = ""
                return self._send(200, {"ok": r is not None, "record": r, "lrc": lrc_text})
            if path == "/api/history/lrc":
                hid = qs.get("id", [""])[0]
                if not re.match(r"^[A-Za-z0-9_\-]+$", hid or ""):
                    return self._send(400, {"ok": False, "error": "非法作品编号"})
                rec = load_json(os.path.join(HISTORY_DIR, hid + ".json"))
                if not rec:
                    return self._send(404, {"ok": False, "error": "作品不存在"})
                meta, _text = editor_engine.record_lrc_text(rec)
                if not meta:
                    return self._send(404, {"ok": False, "error": "该作品没有可用的歌词"})
                fpath = os.path.join(HISTORY_DIR, meta["file"])
                if not os.path.isfile(fpath):
                    return self._send(404, {"ok": False, "error": "歌词文件不存在"})
                fname = editor_engine._safe_name(meta.get("title") or "歌词", "歌词")[:40] + ".lrc"
                return self.serve_audio_range(fpath, "text/plain; charset=utf-8", download_name=fname)
            if path == "/api/lrc/status":
                return self._send(200, {"ok": True, "asr": bool(editor_engine.align_lib.asr_available()),
                                        "asr_model": os.environ.get("MS_ASR_MODEL") or "small",
                                        "mms": bool(editor_engine.align_lib.mms_available()),
                                        "default_method": editor_engine.align_lib.DEFAULT_METHOD,
                                        "vocal_sep": bool(editor_engine.align_lib.demucs_available())})
            if path == "/api/drafts":
                return self._send(200, {"ok": True, "drafts": drafts_index().get("drafts", [])})
            if path == "/api/reference":
                return self._send(200, {"ok": True, "items": list_reference_audio()})
            if path == "/api/reference/audio":
                # 代理本地已上传的参考音频，供前端 <audio> 预览
                name = qs.get("name", [""])[0]
                if not name or os.path.basename(name) != name:
                    return self._send(400, {"ok": False, "error": "非法文件名"})
                p = os.path.join(REFERENCE_DIR, name)
                if not os.path.exists(p):
                    return self._send(404, {"ok": False, "error": "文件不存在"})
                ext = os.path.splitext(name)[1].lower()
                ctype = "audio/mpeg" if ext == ".mp3" else "audio/mp4"
                with open(p, "rb") as f:
                    return self._send(200, f.read(), ctype)
            if path == "/api/sfx/models":
                return self._send(200, sfx_engine.get_models())
            if path == "/api/sfx/batches":
                return self._send(200, {"ok": True, "items": sfx_engine.list_batches()})
            if path == "/api/sfx/batch":
                bid = qs.get("id", [""])[0]
                b = sfx_engine.get_batch(bid)
                if not b:
                    return self._send(404, {"ok": False, "error": "配音批次不存在"})
                return self._send(200, {"ok": True, "batch": b})
            if path == "/api/draft/get":
                did = qs.get("id", [""])[0]
                r = load_json(os.path.join(DRAFTS_DIR, did + ".json"))
                return self._send(200, {"ok": r is not None, "draft": r})
            if path == "/api/job":
                pid = qs.get("id", [""])[0]
                with JOBS_LOCK:
                    job = dict(JOBS.get(pid, {"status": "unknown"}))
                return self._send(200, {"ok": True, "job": job})
            if path == "/api/queue":
                try:
                    q = json.loads(comfy_get("/queue", timeout=10))
                    return self._send(200, {"ok": True, "running": len(q.get("queue_running", [])),
                                            "pending": len(q.get("queue_pending", []))})
                except Exception as e:
                    return self._send(200, {"ok": False, "error": str(e)})
            if path == "/api/audio":
                # 代理 ComfyUI output 音频（本地存在时支持 Range，供详情页试听/歌词跳转）
                filename = qs.get("filename", [""])[0]
                subfolder = qs.get("subfolder", [""])[0]
                ftype = qs.get("type", ["output"])[0]
                ext = os.path.splitext(filename)[1].lower()
                ctype = "audio/mpeg" if ext == ".mp3" else ("audio/wav" if ext == ".wav" else ("audio/flac" if ext == ".flac" else "application/octet-stream"))
                if ftype == "output":
                    try:
                        fpath = editor_engine._output_file(subfolder, filename)
                    except Exception:
                        fpath = None
                    if fpath and os.path.isfile(fpath):
                        return self.serve_audio_range(fpath, ctype)
                upstream = f"{COMFY}/view?filename={urllib.parse.quote(filename)}&subfolder={urllib.parse.quote(subfolder)}&type={ftype}"
                data = urllib.request.urlopen(upstream, timeout=30).read()
                return self._send(200, data, ctype)
            # ---------------- 音频编辑（混音台） ----------------
            if path == "/api/editor/library":
                return self._send(200, editor_engine.library())
            if path == "/api/editor/stream":
                sid = qs.get("sid", [""])[0]
                src = editor_engine.resolve_source(sid)
                if not src:
                    return self._send(404, {"ok": False, "error": "素材不存在或已失效"})
                ctype = editor_engine.EXT_CTYPE.get(os.path.splitext(src["path"])[1].lower(), "application/octet-stream")
                return self.serve_audio_range(src["path"], ctype)
            if path == "/api/editor/lyrics":
                sid = qs.get("sid", [""])[0]
                try:
                    return self._send(200, editor_engine.source_lyrics_info(sid))
                except Exception as e:
                    return self._send(200, {"ok": False, "error": str(e), "has_lyrics": False, "lines": []})
            if path == "/api/editor/projects":
                return self._send(200, editor_engine.list_projects())
            if path == "/api/editor/project":
                return self._send(200, editor_engine.get_project(qs.get("id", [""])[0]))
            if path == "/api/editor/exports":
                return self._send(200, editor_engine.list_exports())
            if path == "/api/editor/export/download":
                eid = qs.get("id", [""])[0]
                fkey = qs.get("file", ["zip"])[0]
                fpath, fname = editor_engine.export_file_path(eid, fkey)
                if not fpath:
                    return self._send(404, {"ok": False, "error": "导出文件不存在"})
                ctype = "application/zip" if fname.lower().endswith(".zip") else (
                    "audio/mpeg" if fname.lower().endswith(".mp3") else (
                        "audio/flac" if fname.lower().endswith(".flac") else (
                            "audio/wav" if fname.lower().endswith(".wav") else (
                                "text/plain; charset=utf-8" if (fkey == "txt" or fname.lower().endswith(".lrc")) else "application/json; charset=utf-8"))))
                return self.serve_audio_range(fpath, ctype, download_name=fname)
            # ---------------- 音频工具箱 ----------------
            if path == "/api/tools/mp3/download":
                fpath, meta = tools_engine.mp3_file(qs.get("id", [""])[0])
                if not fpath:
                    return self._send(404, {"ok": False, "error": "转换结果不存在或已过期"})
                return self.serve_audio_range(fpath, "audio/mpeg", download_name=meta.get("name") or "audio.mp3")
            if path == "/api/tools/lrc/audio":
                fpath, _meta = tools_engine.lrc_audio_file(qs.get("id", [""])[0])
                if not fpath:
                    return self._send(404, {"ok": False, "error": "音频不存在或已失效"})
                ctype = editor_engine.EXT_CTYPE.get(os.path.splitext(fpath)[1].lower(), "application/octet-stream")
                return self.serve_audio_range(fpath, ctype)
            if path == "/api/tools/lrc/download":
                text, meta = tools_engine.lrc_result(qs.get("id", [""])[0])
                if text is None:
                    return self._send(404, {"ok": False, "error": "LRC 尚未生成或已失效"})
                return self._send_named(text.encode("utf-8-sig"), "text/plain; charset=utf-8",
                                        meta.get("name") or "lyrics.lrc")
            return self._send(404, {"ok": False, "error": "not found"})
        except Exception as e:
            return self._send(500, {"ok": False, "error": str(e)})

    def do_POST(self):
        u = urlparse(self.path)
        path = u.path
        qs = parse_qs(u.query)
        length = int(self.headers.get("Content-Length", 0))

        # 参考音频上传走 multipart/form-data，单独处理
        if path == "/api/reference/upload":
            ctype = self.headers.get("Content-Type", "")
            if "multipart/form-data" not in ctype:
                return self._send(400, {"ok": False, "error": "需要 multipart/form-data"})
            boundary = ctype.split("boundary=")[-1].strip().strip('"')
            raw = self.rfile.read(length)
            parts = raw.split(("--" + boundary).encode())
            filename, payload = None, None
            for part in parts:
                if b'name="image"' in part or b'name="audio"' in part:
                    head, _, rest = part.partition(b"\r\n\r\n")
                    m = re.search(rb'filename="([^"]+)"', head)
                    if m:
                        filename = m.group(1).decode("utf-8", "ignore")
                        payload = rest.rstrip(b"\r\n")
                    break
            if not filename or payload is None:
                return self._send(400, {"ok": False, "error": "未找到音频文件"})
            ext = os.path.splitext(filename)[1].lower()
            if ext not in ALLOWED_AUDIO_EXT:
                return self._send(400, {"ok": False, "error": "仅支持 mp3 / m4a 格式"})
            if len(payload) > MAX_AUDIO_BYTES:
                return self._send(400, {"ok": False, "error": "音频超过 30MB 限制"})
            token = uuid.uuid4().hex[:8]
            local_name = safe_audio_name(filename, token)
            local_path = os.path.join(REFERENCE_DIR, local_name)
            with open(local_path, "wb") as f:
                f.write(payload)
            comfy_name, subfolder, via_api = upload_audio_to_comfy(local_path, local_name)
            meta = {"comfy_name": comfy_name, "subfolder": subfolder,
                    "uploaded_at": datetime.now().isoformat(timespec="seconds"),
                    "original": filename, "via_api": via_api}
            save_json(local_path + ".json", meta)
            return self._send(200, {"ok": True, "local": local_name,
                                     "comfy_name": comfy_name, "subfolder": subfolder,
                                     "size": len(payload)})

        # 音频编辑器：上传本地音频素材（multipart/form-data）
        if path == "/api/editor/upload":
            ctype = self.headers.get("Content-Type", "")
            if "multipart/form-data" not in ctype:
                return self._send(400, {"ok": False, "error": "需要 multipart/form-data"})
            if length > editor_engine.MAX_UPLOAD_BYTES + 2 * 1024 * 1024:
                return self._send(400, {"ok": False, "error": "文件过大（上限 %d MB）" % (editor_engine.MAX_UPLOAD_BYTES // (1024 * 1024))})
            boundary = ctype.split("boundary=")[-1].strip().strip('"')
            raw = self.rfile.read(length)
            filename, payload = None, None
            for part in raw.split(("--" + boundary).encode()):
                if b"\r\n\r\n" not in part:
                    continue
                head, _, rest = part.partition(b"\r\n\r\n")
                m = re.search(rb'filename="([^"]*)"', head)
                if not m:
                    continue
                filename = m.group(1).decode("utf-8", "ignore")
                if rest.endswith(b"\r\n"):
                    rest = rest[:-2]
                payload = rest
                break
            if not filename or payload is None:
                return self._send(400, {"ok": False, "error": "未找到上传文件"})
            try:
                item = editor_engine.save_upload(filename, payload)
            except ValueError as e:
                return self._send(400, {"ok": False, "error": str(e)})
            return self._send(200, {"ok": True, "item": item})

        # 工具箱：音频转 MP3（multipart/form-data，单个文件；?bitrate=128|192|256|320）
        if path == "/api/tools/mp3/convert":
            if "multipart/form-data" not in self.headers.get("Content-Type", ""):
                return self._send(400, {"ok": False, "error": "需要 multipart/form-data"})
            if length > tools_engine.MAX_UPLOAD_BYTES + 2 * 1024 * 1024:
                return self._send(400, {"ok": False, "error": "文件过大（上限 %d MB）" % (tools_engine.MAX_UPLOAD_BYTES // (1024 * 1024))})
            filename, payload = self._read_multipart_file(length)
            if not filename or payload is None:
                return self._send(400, {"ok": False, "error": "未找到上传音频"})
            try:
                item = tools_engine.convert_to_mp3(filename, payload, bitrate=qs.get("bitrate", ["320"])[0])
            except ValueError as e:
                return self._send(400, {"ok": False, "error": str(e)})
            except Exception as e:
                return self._send(500, {"ok": False, "error": str(e)})
            return self._send(200, {"ok": True, "item": item})

        # 工具箱：独立 LRC 工具上传音频（multipart/form-data）
        if path == "/api/tools/lrc/upload":
            if "multipart/form-data" not in self.headers.get("Content-Type", ""):
                return self._send(400, {"ok": False, "error": "需要 multipart/form-data"})
            if length > tools_engine.MAX_UPLOAD_BYTES + 2 * 1024 * 1024:
                return self._send(400, {"ok": False, "error": "文件过大（上限 %d MB）" % (tools_engine.MAX_UPLOAD_BYTES // (1024 * 1024))})
            filename, payload = self._read_multipart_file(length)
            if not filename or payload is None:
                return self._send(400, {"ok": False, "error": "未找到上传音频"})
            try:
                item = tools_engine.lrc_upload(filename, payload)
            except ValueError as e:
                return self._send(400, {"ok": False, "error": str(e)})
            except Exception as e:
                return self._send(500, {"ok": False, "error": str(e)})
            return self._send(200, {"ok": True, "item": item})

        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            body = {}
        try:
            if path == "/api/analyze":
                report = lyrics_engine.analyze(body.get("lyrics", ""), body.get("style", ""))
                return self._send(200, {"ok": True, "report": report})

            if path == "/api/rewrite_hints":
                hints = lyrics_engine.rewrite_hints(body.get("lyrics", ""), body.get("target_style", ""))
                return self._send(200, {"ok": True, "hints": hints})

            if path == "/api/draft/save":
                did = body.get("id") or ("draft_" + uuid.uuid4().hex[:12])
                draft = {
                    "id": did, "name": body.get("name") or "未命名草稿",
                    "mode": body.get("mode", "create"), "style": body.get("style", ""),
                    "lyrics": body.get("lyrics", ""), "params": body.get("params", {}),
                    "vocal": body.get("vocal", []),
                    "updated_at": datetime.now().isoformat(timespec="seconds"),
                }
                save_json(os.path.join(DRAFTS_DIR, did + ".json"), draft)
                idx = drafts_index()
                idx["drafts"] = [d for d in idx["drafts"] if d["id"] != did]
                idx["drafts"].insert(0, {k: v for k, v in draft.items() if k != "lyrics"})
                save_json(os.path.join(DRAFTS_DIR, "index.json"), idx)
                return self._send(200, {"ok": True, "id": did})

            if path == "/api/draft/delete":
                did = body.get("id", "")
                p = os.path.join(DRAFTS_DIR, did + ".json")
                if os.path.exists(p):
                    os.remove(p)
                idx = drafts_index()
                idx["drafts"] = [d for d in idx["drafts"] if d["id"] != did]
                save_json(os.path.join(DRAFTS_DIR, "index.json"), idx)
                return self._send(200, {"ok": True})

            if path == "/api/reference/analyze":
                local_name = body.get("local") or body.get("name") or ""
                if not local_name or os.path.basename(local_name) != local_name:
                    return self._send(400, {"ok": False, "error": "非法文件名"})
                p = os.path.join(REFERENCE_DIR, local_name)
                if not os.path.exists(p):
                    return self._send(404, {"ok": False, "error": "音频文件不存在"})
                try:
                    result = analyze_reference_audio(local_name, force=bool(body.get("force")))
                    return self._send(200, result)
                except Exception as e:
                    return self._send(500, {"ok": False, "error": str(e)})

            if path == "/api/reference/delete":
                name = body.get("name", "")
                if not name or os.path.basename(name) != name:
                    return self._send(400, {"ok": False, "error": "非法文件名"})
                p = os.path.join(REFERENCE_DIR, name)
                if os.path.exists(p):
                    os.remove(p)
                for extra in (".json", ".analysis.json"):
                    mp = p + extra
                    if os.path.exists(mp):
                        os.remove(mp)
                return self._send(200, {"ok": True})

            if path == "/api/generate":
                model = body.get("model", "yue2")
                if model not in BUILDERS:
                    return self._send(400, {"ok": False, "error": "未知模型"})
                prompt = BUILDERS[model](body)
                client_id = body.get("client_id") or ("ms_" + uuid.uuid4().hex[:8])
                try:
                    resp = json.loads(comfy_post("/prompt", {"prompt": prompt, "client_id": client_id}))
                except urllib.error.HTTPError as e:
                    err = e.read().decode("utf-8", "ignore")
                    return self._send(400, {"ok": False, "error": err[:2000]})
                if resp.get("node_errors"):
                    return self._send(400, {"ok": False, "error": json.dumps(resp["node_errors"], ensure_ascii=False)[:2000]})

                prompt_id = resp["prompt_id"]
                rid = "hist_" + datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + prompt_id[:8]
                rec = {
                    "id": rid, "prompt_id": prompt_id, "status": "running",
                    "created_at": datetime.now().isoformat(timespec="seconds"),
                    "model": model, "mode": body.get("mode", "create"),
                    "title": body.get("title") or (body.get("style", "")[:24] or "未命名作品"),
                    "style": body.get("style", ""), "lyrics": body.get("lyrics", ""),
                    "vocal": body.get("vocal", []),
                    "reference_audio": body.get("reference_audio") or None,
                    "reference_name": body.get("reference_name") or None,
                    "params": {k: body.get(k) for k in ("duration", "seed", "bpm", "keyscale",
                                                        "timesignature", "language", "mode") if k in body},
                    "analysis": body.get("analysis"), "outputs": [],
                }
                history_record(rec)
                with JOBS_LOCK:
                    JOBS[prompt_id] = {"status": "running", "title": rec["title"],
                                       "model": model, "start_ts": time.time(), "elapsed": 0}
                threading.Thread(target=poll_job, args=(prompt_id, rec), daemon=True).start()
                return self._send(200, {"ok": True, "prompt_id": prompt_id, "history_id": rid})

            if path == "/api/sfx/generate":
                try:
                    batch = sfx_engine.create_batch(body)
                except ValueError as e:
                    return self._send(400, {"ok": False, "error": str(e)})
                return self._send(200, {"ok": True, "batch": batch})

            if path == "/api/sfx/redo":
                try:
                    batch = sfx_engine.redo_prompt(body.get("batch_id"), int(body.get("prompt_index", 0)), body.get("seed"))
                except ValueError as e:
                    return self._send(400, {"ok": False, "error": str(e)})
                return self._send(200, {"ok": True, "batch": batch})

            if path == "/api/sfx/choose":
                try:
                    batch = sfx_engine.choose(body.get("batch_id"), int(body.get("prompt_index", 0)), body.get("task_id"))
                except ValueError as e:
                    return self._send(400, {"ok": False, "error": str(e)})
                return self._send(200, {"ok": True, "batch": batch})

            if path == "/api/sfx/delete":
                sfx_engine.delete_batch(body.get("batch_id", ""))
                return self._send(200, {"ok": True})

            if path == "/api/cancel":
                pid = body.get("prompt_id", "")
                try:
                    comfy_post("/queue", {"delete": [pid]})
                except Exception:
                    pass
                with JOBS_LOCK:
                    if pid in JOBS:
                        JOBS[pid]["status"] = "cancelled"
                return self._send(200, {"ok": True})

            # ---------------- 音频编辑（混音台） ----------------
            if path == "/api/editor/project/save":
                try:
                    return self._send(200, editor_engine.save_project(body))
                except ValueError as e:
                    return self._send(400, {"ok": False, "error": str(e)})
            if path == "/api/editor/project/delete":
                return self._send(200, editor_engine.delete_project(body.get("id", "")))
            if path == "/api/editor/export":
                try:
                    return self._send(200, editor_engine.export_project(body))
                except ValueError as e:
                    return self._send(400, {"ok": False, "error": str(e)})
                except RuntimeError as e:
                    return self._send(500, {"ok": False, "error": str(e)})
            if path == "/api/editor/export/delete":
                return self._send(200, editor_engine.delete_export(body.get("id", "")))
            if path == "/api/history/lrc/refine":
                hid = str(body.get("id") or "")
                if not re.match(r"^[A-Za-z0-9_\-]+$", hid or ""):
                    return self._send(400, {"ok": False, "error": "非法作品编号"})
                rec = load_json(os.path.join(HISTORY_DIR, hid + ".json"))
                if not rec:
                    return self._send(404, {"ok": False, "error": "作品不存在"})
                method = body.get("method") or editor_engine.align_lib.DEFAULT_METHOD
                try:
                    res = editor_engine.refine_record_lrc(rec, method=method)
                except Exception as e:
                    return self._send(500, {"ok": False, "error": "歌词精修失败：%s" % e})
                if res.get("ok") and res.get("meta"):
                    rec["lrc"] = res["meta"]
                    history_record(rec)
                return self._send(200 if res.get("ok") else 400, res)

            # ---------------- 音频工具箱 ----------------
            if path == "/api/tools/lrc/build":
                try:
                    res = tools_engine.lrc_build(body.get("id", ""), body.get("lyrics", ""),
                                                 title=body.get("title", ""), artist=body.get("artist", ""),
                                                 method=body.get("method", editor_engine.align_lib.DEFAULT_METHOD))
                except ValueError as e:
                    return self._send(400, {"ok": False, "error": str(e)})
                except Exception as e:
                    return self._send(500, {"ok": False, "error": str(e)})
                return self._send(200, res)
            if path == "/api/tools/lrc/delete":
                return self._send(200, tools_engine.lrc_delete(body.get("id", "")))

            return self._send(404, {"ok": False, "error": "not found"})
        except Exception as e:
            return self._send(500, {"ok": False, "error": str(e)})

    def _send_named(self, data, ctype, download_name):
        """带下载文件名的内存响应（LRC 文本下载等）"""
        if isinstance(data, str):
            data = data.encode("utf-8")
        ascii_name = _ascii_download_name(download_name)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Disposition", "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (
            ascii_name, urllib.parse.quote(download_name)))
        self.end_headers()
        self.wfile.write(data)

    def _read_multipart_file(self, length):
        """从 multipart/form-data 请求体中读取第一个带 filename 的文件部分 → (filename, bytes)"""
        ctype = self.headers.get("Content-Type", "")
        boundary = ctype.split("boundary=")[-1].strip().strip('"')
        raw = self.rfile.read(length)
        for part in raw.split(("--" + boundary).encode()):
            if b"\r\n\r\n" not in part:
                continue
            head, _, rest = part.partition(b"\r\n\r\n")
            m = re.search(rb'filename="([^"]*)"', head)
            if not m:
                continue
            filename = m.group(1).decode("utf-8", "ignore")
            if rest.endswith(b"\r\n"):
                rest = rest[:-2]
            return filename, rest
        return None, None

    def serve_file(self, path, ctype):
        if not os.path.exists(path):
            return self._send(404, "Not found: " + path, "text/plain; charset=utf-8")
        with open(path, "rb") as f:
            data = f.read()
        return self._send(200, data, ctype)

    def serve_audio_range(self, path, ctype, download_name=None):
        """支持 Range 的音频/文件响应：供 <audio> 拖动试听，也用于导出文件下载"""
        size = os.path.getsize(path)
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        partial = False
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng.strip())
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else size - 1
                else:
                    n = int(m.group(2))
                    start = max(0, size - n)
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", "bytes */%d" % size)
                    self.end_headers()
                    return
                end = min(end, size - 1)
                partial = True
        length = max(0, end - start + 1)
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(length))
        if partial:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        if download_name:
            ascii_name = _ascii_download_name(download_name)
            self.send_header("Content-Disposition", "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (
                ascii_name, urllib.parse.quote(download_name)))
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                chunk = f.read(min(256 * 1024, remaining))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except Exception:
                    break
                remaining -= len(chunk)


if __name__ == "__main__":
    # 以 pythonw（无控制台）方式启动时 sys.stdout / sys.stderr 为 None，把日志写入 data/server.log
    if sys.stdout is None or os.environ.get("MUSIC_STUDIO_LOGFILE"):
        log_path = os.environ.get("MUSIC_STUDIO_LOGFILE") or os.path.join(ROOT, "data", "server.log")
        try:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            _logf = open(log_path, "a", encoding="utf-8", buffering=1)
            sys.stdout = _logf
            sys.stderr = _logf
        except Exception:
            pass
    print("==== %s MusicStudio backend starting on http://127.0.0.1:%d" % (
        datetime.now().strftime("%Y-%m-%d %H:%M:%S"), PORT), flush=True)
    print(f"ComfyUI upstream: {COMFY}", flush=True)
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    srv.serve_forever()
