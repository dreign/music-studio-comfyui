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
"""

import os, json, time, uuid, urllib.request, urllib.error, threading
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote
from datetime import datetime

import lyrics_engine

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
HISTORY_DIR = os.path.join(DATA, "history")
DRAFTS_DIR = os.path.join(DATA, "drafts")
OUTPUT_DIR = os.path.join(DATA, "output")
FRONTEND = os.path.join(ROOT, "frontend")
for d in (HISTORY_DIR, DRAFTS_DIR, OUTPUT_DIR):
    os.makedirs(d, exist_ok=True)

COMFY = "http://127.0.0.1:8188"
PORT = 8765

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
                "clips": pick(clips, ["qwen_0.6b_ace15", "qwen_4b_ace15"]),
                "vaes": pick(vaes, ["ace_1.5_vae"]),
            },
        },
        "raw": {"ckpts": ckpts, "unets": unets, "clips": clips, "vaes": vaes},
    }

# ---------------- 工作流构造 ----------------
def build_yue2_prompt(cfg):
    style = cfg["style"]
    lyrics = cfg["lyrics"]
    seed = int(cfg.get("seed", 0))
    duration = float(cfg.get("duration", 90))
    ckpt = cfg.get("yue2_ckpt") or "yue2_3b_int8_convrot.safetensors"
    # YuE2 节点自身的 mode 只能是 full/melody；业务的创作/仿写模式存在 cfg["work_mode"]
    mode = cfg.get("yue2_mode", "full")
    if mode not in ("full", "melody"):
        mode = "full"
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
    caption = cfg["style"]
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
    tags = cfg["style"]
    lyrics = cfg["lyrics"]
    seed = int(cfg.get("seed", 0))
    duration = float(cfg.get("duration", 90))
    bpm = int(cfg.get("bpm", 120))
    key = cfg.get("keyscale", "C major")
    timesig = str(cfg.get("timesignature", "4"))
    language = cfg.get("language", "zh")
    unet = cfg.get("ace_unet") or "acestep_v1.5_turbo.safetensors"
    clip = cfg.get("ace_clip") or "qwen_0.6b_ace15.safetensors"
    vae = cfg.get("ace_vae") or "ace_1.5_vae.safetensors"
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": unet, "weight_dtype": "default"}},
        "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": clip, "type": "ace", "device": "default"}},
        "7": {"class_type": "VAELoader", "inputs": {"vae_name": vae}},
        "13": {"class_type": "TextEncodeAceStepAudio1.5", "inputs": {
            "clip": ["3", 0], "tags": tags, "lyrics": lyrics, "seed": seed,
            "bpm": bpm, "duration": duration, "timesignature": timesig,
            "language": language, "keyscale": key,
            "generate_audio_codes": True, "cfg_scale": 1.0,
            "temperature": 1.0, "top_p": 0.95, "top_k": 100, "min_p": 0.0}},
        "10": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["13", 0]}},
        "15": {"class_type": "EmptyAceStep1.5LatentAudio", "inputs": {"seconds": duration, "batch_size": 1}},
        "17": {"class_type": "ModelSamplingACEStep", "inputs": {"model": ["1", 0], "shift": 1.0}},
        "9": {"class_type": "KSampler", "inputs": {
            "model": ["17", 0], "seed": seed, "steps": 20, "cfg": 1.0,
            "sampler_name": "euler", "scheduler": "simple",
            "positive": ["13", 0], "negative": ["10", 0],
            "latent_image": ["15", 0], "denoise": 1.0}},
        "12": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["9", 0], "vae": ["7", 0]}},
        "26": {"class_type": "SaveAudioMP3", "inputs": {
            "audio": ["12", 0], "filename_prefix": "MusicStudio/ace15", "quality": "320k"}},
    }

BUILDERS = {
    "yue2": build_yue2_prompt,
    "minimax_music3": build_minimax_prompt,
    "ace_step15": build_ace_prompt,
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

# ---------------- HTTP Handler ----------------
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
            if path == "/api/health":
                try:
                    comfy_get("/object_info", timeout=10)
                    return self._send(200, {"ok": True, "comfy": COMFY})
                except Exception as e:
                    return self._send(200, {"ok": False, "comfy": COMFY, "error": str(e)})
            if path == "/api/models":
                return self._send(200, discover_models())
            if path == "/api/history":
                return self._send(200, {"ok": True, "items": list_history()})
            if path == "/api/history/get":
                hid = qs.get("id", [""])[0]
                r = load_json(os.path.join(HISTORY_DIR, hid + ".json"))
                return self._send(200, {"ok": r is not None, "record": r})
            if path == "/api/drafts":
                return self._send(200, {"ok": True, "drafts": drafts_index().get("drafts", [])})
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
                # 代理 ComfyUI output 音频
                filename = qs.get("filename", [""])[0]
                subfolder = qs.get("subfolder", [""])[0]
                ftype = qs.get("type", ["output"])[0]
                upstream = f"{COMFY}/view?filename={urllib.parse.quote(filename)}&subfolder={urllib.parse.quote(subfolder)}&type={ftype}"
                data = urllib.request.urlopen(upstream, timeout=30).read()
                ext = os.path.splitext(filename)[1].lower()
                ctype = "audio/mpeg" if ext == ".mp3" else ("audio/wav" if ext == ".wav" else "application/octet-stream")
                return self._send(200, data, ctype)
            return self._send(404, {"ok": False, "error": "not found"})
        except Exception as e:
            return self._send(500, {"ok": False, "error": str(e)})

    def do_POST(self):
        u = urlparse(self.path)
        path = u.path
        length = int(self.headers.get("Content-Length", 0))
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

            return self._send(404, {"ok": False, "error": "not found"})
        except Exception as e:
            return self._send(500, {"ok": False, "error": str(e)})

    def serve_file(self, path, ctype):
        if not os.path.exists(path):
            return self._send(404, "Not found: " + path, "text/plain; charset=utf-8")
        with open(path, "rb") as f:
            data = f.read()
        return self._send(200, data, ctype)


if __name__ == "__main__":
    print(f"MusicStudio backend starting on http://127.0.0.1:{PORT}")
    print(f"ComfyUI upstream: {COMFY}")
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    srv.serve_forever()
