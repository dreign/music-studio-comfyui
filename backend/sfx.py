# -*- coding: utf-8 -*-
"""
配音模式（音效 / 拟音）后端引擎
- 把每条中文/英文提示词翻译成英文音效提示词（sfx_prompts）
- 支持本机可用的音效能力模型：Stable Audio Open（专精音效）、ACE-Step 1.5、MiniMax Music 3
- 每次生成一个「批次」：每条提示词 × 每个模型各出一个结果，用户试听后挑选
- 批次、选用结果持久化到 data/sfx/<batch_id>.json
"""

import os, json, time, uuid, random, threading, urllib.request, urllib.error
from datetime import datetime

import sfx_prompts as sp

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SFX_DIR = os.path.join(ROOT, "data", "sfx")
os.makedirs(SFX_DIR, exist_ok=True)

COMFY = "http://127.0.0.1:8188"

_LOCK = threading.RLock()
_WATCHING = set()
_RES_CACHE = {"ts": 0.0, "data": None}

MAX_PROMPTS = 10          # 单批最多提示词条数
MAX_TASKS = 24            # 单批最多任务数（提示词 × 模型）
WATCH_TIMEOUT = 3600      # 单批最长等待（秒）

# 模型元信息（顺序即前端展示顺序）
SFX_MODELS = {
    "stable_audio": {
        "name": "Stable Audio Open 1.0",
        "short": "Stable Audio",
        "desc": "专精音效 / 拟音 / 环境声，单次敲击与自然衰减最干净",
        "fit": "音效首选",
        "recommend": True,
    },
    "ace_step15": {
        "name": "ACE-Step 1.5",
        "short": "ACE-Step",
        "desc": "音乐生成模型，可尝试氛围铺底、带节奏感的短音效",
        "fit": "氛围 / 铺底",
        "recommend": False,
    },
    "minimax_music3": {
        "name": "MiniMax Music 3",
        "short": "MiniMax",
        "desc": "音乐生成模型，适合有音乐性的氛围片段，单点拟音较弱",
        "fit": "氛围 / 音乐性",
        "recommend": False,
    },
}

ACTIVE_STATUS = ("submitting", "queued", "running")


# ---------------- ComfyUI 访问 ----------------
def _get(path, timeout=15):
    return urllib.request.urlopen(COMFY + path, timeout=timeout).read()


def _post(path, payload, timeout=60):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(COMFY + path, data=data, headers={"Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=timeout).read()


def _comfy_filenames():
    """读取 ComfyUI 当前可用的模型文件名，缓存 60 秒"""
    now = time.time()
    if _RES_CACHE["data"] is not None and now - _RES_CACHE["ts"] < 60:
        return _RES_CACHE["data"]
    oi = json.loads(_get("/object_info", timeout=25))

    def enum(node, inp):
        try:
            v = oi[node]["input"]["required"][inp][0]
            return v if isinstance(v, list) else []
        except Exception:
            return []

    def pick(lst, keys):
        for x in lst:
            if any(k in x.lower() for k in keys):
                return x
        return None

    ckpts = enum("CheckpointLoaderSimple", "ckpt_name")
    unets = enum("UNETLoader", "unet_name")
    clips = enum("CLIPLoader", "clip_name")
    vaes = enum("VAELoader", "vae_name")
    data = {
        "stable_ckpt": pick(ckpts, ["stable-audio"]),
        "stable_t5": pick(clips, ["t5-base"]),
        "ace_unet": pick(unets, ["acestep_v1.5"]),
        "ace_clip": pick(clips, ["ace15"]),
        "ace_vae": pick(vaes, ["ace_1.5_vae"]),
        "mm_unet": pick(unets, ["minimax_music3_dit"]),
        "mm_clip": pick(clips, ["minimax_music3_text_encoder"]),
        "mm_vae": pick(vaes, ["minimax_music3_dav"]),
    }
    _RES_CACHE.update({"ts": now, "data": data})
    return data


def availability():
    """返回各模型是否在本机就绪，以及缺失的模型文件"""
    try:
        res = _comfy_filenames()
    except Exception as e:
        return {k: {"available": False, "reason": "无法读取 ComfyUI 模型列表: %s" % e} for k in SFX_MODELS}
    checks = {
        "stable_audio": [("stable_ckpt", "stable-audio-open 检查点"), ("stable_t5", "t5-base 文本编码器")],
        "ace_step15": [("ace_unet", "acestep_v1.5 UNet"), ("ace_clip", "qwen ace15 文本编码器"), ("ace_vae", "ace_1.5 VAE")],
        "minimax_music3": [("mm_unet", "minimax_music3_dit"), ("mm_clip", "minimax_music3 文本编码器"), ("mm_vae", "minimax_music3 VAE")],
    }
    out = {}
    for key, need in checks.items():
        missing = [label for slot, label in need if not res.get(slot)]
        out[key] = {"available": not missing,
                    "reason": ("缺少 " + " / ".join(missing)) if missing else ""}
    # ACE-Step 1.5 在当前 ComfyUI 0.48.2 环境文本编码输出空条件（KSampler NoneType），暂不参与配音对比
    if out["ace_step15"]["available"]:
        out["ace_step15"] = {"available": False,
                             "reason": "当前 ComfyUI 的 ACE-Step 条件编码异常（KSampler 收到空条件），已暂时禁用"}
    return out


def get_models():
    try:
        av = availability()
        models = []
        for key, meta in SFX_MODELS.items():
            m = dict(meta)
            m["key"] = key
            m["available"] = bool(av[key]["available"])
            m["reason"] = av[key]["reason"]
            models.append(m)
        return {"ok": True, "models": models}
    except Exception as e:
        return {"ok": False, "error": str(e), "models": []}


# ---------------- 工作流构造 ----------------
def _build_stable(en, dur, seed, res):
    """Stable Audio Open 1.0：专精音效，单次击打 + 自然衰减表现最好"""
    dur = max(1.0, min(45.0, round(float(dur), 1)))
    return {
        "3": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": res["stable_ckpt"]}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": res["stable_t5"], "type": "stable_audio", "device": "default"}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": en, "clip": ["2", 0]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"text": "", "clip": ["2", 0]}},
        "8": {"class_type": "ConditioningStableAudio", "inputs": {
            "positive": ["6", 0], "negative": ["7", 0], "seconds_start": 0.0, "seconds_total": dur}},
        "9": {"class_type": "EmptyLatentAudio", "inputs": {"seconds": dur, "batch_size": 1}},
        "10": {"class_type": "KSampler", "inputs": {
            "model": ["3", 0], "seed": seed, "steps": 100, "cfg": 7.0,
            "sampler_name": "dpmpp_2m", "scheduler": "karras",
            "positive": ["8", 0], "negative": ["8", 1], "latent_image": ["9", 0], "denoise": 1.0}},
        "11": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["10", 0], "vae": ["3", 2]}},
        "12": {"class_type": "SaveAudioMP3", "inputs": {
            "audio": ["11", 0], "filename_prefix": "MusicStudio/sfx_stable", "quality": "320k"}},
    }


def _build_ace(en, dur, seed, res):
    """ACE-Step 1.5：音乐模型，用作氛围 / 节奏性短音效"""
    dur = max(4.0, min(30.0, round(float(dur), 1)))
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": res["ace_unet"], "weight_dtype": "default"}},
        "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": res["ace_clip"], "type": "ace", "device": "default"}},
        "7": {"class_type": "VAELoader", "inputs": {"vae_name": res["ace_vae"]}},
        "13": {"class_type": "TextEncodeAceStepAudio1.5", "inputs": {
            "clip": ["3", 0], "tags": en, "lyrics": "[Instrumental]", "seed": seed,
            "bpm": 80, "duration": dur, "timesignature": "4", "language": "en",
            "keyscale": "C major", "generate_audio_codes": True, "cfg_scale": 1.0,
            "temperature": 1.0, "top_p": 0.95, "top_k": 100, "min_p": 0.0}},
        "10": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["13", 0]}},
        "15": {"class_type": "EmptyAceStep1.5LatentAudio", "inputs": {"seconds": dur, "batch_size": 1}},
        "17": {"class_type": "ModelSamplingACEStep", "inputs": {"model": ["1", 0], "shift": 1.0}},
        "9": {"class_type": "KSampler", "inputs": {
            "model": ["17", 0], "seed": seed, "steps": 20, "cfg": 1.0,
            "sampler_name": "euler", "scheduler": "simple",
            "positive": ["13", 0], "negative": ["10", 0], "latent_image": ["15", 0], "denoise": 1.0}},
        "12": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["9", 0], "vae": ["7", 0]}},
        "26": {"class_type": "SaveAudioMP3", "inputs": {
            "audio": ["12", 0], "filename_prefix": "MusicStudio/sfx_ace", "quality": "320k"}},
    }


def _build_minimax(en, dur, seed, res):
    """MiniMax Music 3：音乐模型，caption 引导音效 / 氛围"""
    dur = max(3.0, min(30.0, round(float(dur), 1)))
    return {
        "6": {"class_type": "UNETLoader", "inputs": {"unet_name": res["mm_unet"], "weight_dtype": "default"}},
        "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": res["mm_clip"], "type": "minimax", "device": "default"}},
        "7": {"class_type": "VAELoader", "inputs": {"vae_name": res["mm_vae"]}},
        "13": {"class_type": "MiniMaxMusic3TextEncode", "inputs": {
            "clip": ["3", 0], "caption": en, "lyrics": "",
            "seed": seed, "max_duration": dur, "cfg_scale": 1.7, "top_k": 50}},
        "10": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["13", 0]}},
        "15": {"class_type": "EmptyMiniMaxMusic3LatentAudio", "inputs": {"seconds": dur, "batch_size": 1}},
        "9": {"class_type": "KSampler", "inputs": {
            "model": ["6", 0], "seed": seed, "steps": 30, "cfg": 1.7,
            "sampler_name": "euler", "scheduler": "simple",
            "positive": ["13", 0], "negative": ["10", 0], "latent_image": ["15", 0], "denoise": 1.0}},
        "12": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["9", 0], "vae": ["7", 0]}},
        "26": {"class_type": "SaveAudioMP3", "inputs": {
            "audio": ["12", 0], "filename_prefix": "MusicStudio/sfx_minimax", "quality": "320k"}},
    }


BUILDERS = {
    "stable_audio": _build_stable,
    "ace_step15": _build_ace,
    "minimax_music3": _build_minimax,
}


# ---------------- 批次存取 ----------------
def _valid_id(batch_id):
    return bool(batch_id) and batch_id == os.path.basename(batch_id) and batch_id.startswith("sfx_") and ".." not in batch_id


def _bpath(batch_id):
    return os.path.join(SFX_DIR, batch_id + ".json")


def _save(batch):
    p = _bpath(batch["id"])
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(batch, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)


def _load(batch_id):
    if not _valid_id(batch_id):
        return None
    p = _bpath(batch_id)
    if not os.path.exists(p):
        return None
    try:
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def list_batches():
    items = []
    for fn in os.listdir(SFX_DIR):
        if not (fn.startswith("sfx_") and fn.endswith(".json")):
            continue
        b = _load(fn[:-5])
        if not b:
            continue
        tasks = b.get("tasks", [])
        items.append({
            "id": b["id"],
            "created_at": b.get("created_at"),
            "prompt_count": len(b.get("prompts", [])),
            "prompts": [p.get("raw") for p in b.get("prompts", [])][:4],
            "models": b.get("models", []),
            "task_count": len(tasks),
            "completed": sum(1 for t in tasks if t.get("status") == "completed"),
            "running": any(t.get("status") in ACTIVE_STATUS for t in tasks),
            "chosen": len(b.get("chosen") or {}),
        })
    items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return items[:30]


def get_batch(batch_id):
    with _LOCK:
        b = _load(batch_id)
    if not b:
        return None
    if any(t.get("status") in ACTIVE_STATUS for t in b.get("tasks", [])):
        _ensure_watcher(batch_id)
    return b


# ---------------- 任务提交 ----------------
def _task_seed(base_seed, prompt_index):
    return int((base_seed + prompt_index * 7919) % 2_147_483_647)


def _submit_task(batch, prompt_index, model, en_prompt, res, seed):
    """提交单个任务到 ComfyUI，返回 task dict（不抛异常，失败写入 error）"""
    task = {
        "task_id": "t_" + uuid.uuid4().hex[:10],
        "prompt_index": prompt_index,
        "model": model,
        "seed": seed,
        "prompt_id": None,
        "status": "submitting",
        "en_prompt": en_prompt,
        "outputs": [],
        "error": "",
        "elapsed": 0,
    }
    try:
        wf = BUILDERS[model](en_prompt, batch["duration"], seed, res)
        resp = json.loads(_post("/prompt", {"prompt": wf, "client_id": "sfx_" + uuid.uuid4().hex[:8]}))
        if resp.get("node_errors"):
            task["status"] = "error"
            task["error"] = json.dumps(resp["node_errors"], ensure_ascii=False)[:300]
        elif not resp.get("prompt_id"):
            task["status"] = "error"
            task["error"] = "ComfyUI 未返回任务 ID"
        else:
            task["prompt_id"] = resp["prompt_id"]
            task["status"] = "queued"
    except urllib.error.HTTPError as e:
        msg = e.read().decode("utf-8", "ignore")
        task["status"] = "error"
        task["error"] = ("提交失败 %s: %s" % (e.code, msg))[:400]
    except Exception as e:
        task["status"] = "error"
        task["error"] = ("提交失败: %s" % e)[:400]
    return task


def create_batch(body):
    """新建配音批次。body: {prompts?: [...], text?: "a；b", models: [...], duration, seed}"""
    raw_list = body.get("prompts")
    if not isinstance(raw_list, list):
        raw_list = sp.split_prompts_text(body.get("text", ""))
    raws = []
    for r in raw_list:
        r = (r or "").strip()
        if r:
            raws.append(r)
    if not raws:
        raise ValueError("请输入至少一条音效提示词")
    if len(raws) > MAX_PROMPTS:
        raise ValueError("单次最多 %d 条提示词，请分批生成" % MAX_PROMPTS)

    av = availability()
    req_models = body.get("models") or list(SFX_MODELS.keys())
    models = [k for k in req_models if k in SFX_MODELS and av[k]["available"]]
    if not models:
        missing = "；".join("%s（%s）" % (SFX_MODELS[k]["short"], av[k]["reason"] or "不可用") for k in SFX_MODELS if k in req_models)
        raise ValueError("所选模型在本机均不可用：" + missing if missing else "请至少选择一个可用模型")
    if len(raws) * len(models) > MAX_TASKS:
        raise ValueError("提示词 × 模型 超过 %d 个任务上限，请减少提示词或取消部分模型" % MAX_TASKS)

    try:
        duration = float(body.get("duration") or 4.0)
    except Exception:
        duration = 4.0
    duration = max(1.0, min(30.0, duration))

    try:
        seed_in = int(body.get("seed") or 0)
    except Exception:
        seed_in = 0
    base_seed = seed_in if seed_in > 0 else random.randint(1, 2_147_483_647)

    prompts = []
    for r in raws:
        info = sp.translate(r)
        prompts.append({
            "raw": r,
            "core": info["core"],
            "terms": [t["zh"] for t in info["terms"]],
            "untranslated": info["untranslated"],
            "is_chinese": info["is_chinese"],
        })

    batch = {
        "id": "sfx_" + datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:4],
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "duration": duration,
        "seed": base_seed,
        "prompts": prompts,
        "models": models,
        "tasks": [],
        "chosen": {},
    }

    res = _comfy_filenames()
    tasks = []
    # 按模型分组提交：同一模型连续生成，避免频繁换载显存
    for model in models:
        for i, p in enumerate(prompts):
            en = sp.model_prompt({"core": p["core"]}, model)
            seed = _task_seed(base_seed, i)
            tasks.append(_submit_task(batch, i, model, en, res, seed))

    batch["tasks"] = tasks
    with _LOCK:
        _save(batch)
    _ensure_watcher(batch["id"])
    return batch


def redo_prompt(batch_id, prompt_index, seed=None):
    """对某一条提示词重新生成（所有模型换新种子），替换该条已有结果"""
    with _LOCK:
        batch = _load(batch_id)
        if not batch:
            raise ValueError("批次不存在")
        prompts = batch.get("prompts", [])
        if not (0 <= int(prompt_index) < len(prompts)):
            raise ValueError("提示词序号无效")
    prompt_index = int(prompt_index)
    av = availability()
    models = [m for m in batch.get("models", []) if av.get(m, {}).get("available")]
    if not models:
        raise ValueError("该批次所选模型当前均不可用")
    try:
        base = int(seed) if seed else random.randint(1, 2_147_483_647)
    except Exception:
        base = random.randint(1, 2_147_483_647)
    res = _comfy_filenames()
    p = batch["prompts"][prompt_index]
    new_tasks = []
    for model in models:
        en = sp.model_prompt({"core": p["core"]}, model)
        new_tasks.append(_submit_task(batch, prompt_index, model, en, res, _task_seed(base, prompt_index)))
    with _LOCK:
        batch = _load(batch_id)
        old_ids = {t["task_id"] for t in batch["tasks"] if t.get("prompt_index") == prompt_index}
        # 取消旧任务里仍在队列中的
        for t in batch["tasks"]:
            if t.get("prompt_index") == prompt_index and t.get("status") in ACTIVE_STATUS and t.get("prompt_id"):
                try:
                    _post("/queue", {"delete": [t["prompt_id"]]}, timeout=10)
                except Exception:
                    pass
        batch["tasks"] = [t for t in batch["tasks"] if t.get("prompt_index") != prompt_index] + new_tasks
        batch.get("chosen", {}).pop(str(prompt_index), None)
        _save(batch)
    _ensure_watcher(batch_id)
    return batch


def choose(batch_id, prompt_index, task_id):
    """记录用户为某条提示词选用的结果；task_id 为空表示取消选用"""
    with _LOCK:
        batch = _load(batch_id)
        if not batch:
            raise ValueError("批次不存在")
        key = str(int(prompt_index))
        if task_id:
            task = next((t for t in batch.get("tasks", []) if t["task_id"] == task_id and t.get("prompt_index") == int(prompt_index)), None)
            if not task:
                raise ValueError("结果不存在")
            if task.get("status") != "completed":
                raise ValueError("该结果尚未生成完成")
            batch.setdefault("chosen", {})[key] = task_id
        else:
            batch.setdefault("chosen", {}).pop(key, None)
        _save(batch)
        return batch


def delete_batch(batch_id):
    batch = get_batch(batch_id) if _valid_id(batch_id) else None
    if batch:
        for t in batch.get("tasks", []):
            if t.get("status") in ACTIVE_STATUS and t.get("prompt_id"):
                try:
                    _post("/queue", {"delete": [t["prompt_id"]]}, timeout=10)
                except Exception:
                    pass
    with _LOCK:
        p = _bpath(batch_id)
        if os.path.exists(p):
            os.remove(p)
    return True


# ---------------- 结果轮询 ----------------
def _extract_outputs(entry):
    saved = []
    for node_out in (entry.get("outputs") or {}).values():
        for key in ("audio", "gifs"):
            for f in node_out.get(key, []):
                if f.get("filename"):
                    saved.append({
                        "filename": f.get("filename"),
                        "subfolder": f.get("subfolder", ""),
                        "type": f.get("type", "output"),
                    })
    return saved


def _error_from_entry(entry):
    st = entry.get("status") or {}
    msg = ""
    for m in st.get("messages", []):
        if isinstance(m, list) and m and m[0] == "execution_error":
            info = m[1] if len(m) > 1 and isinstance(m[1], dict) else {}
            msg = (info.get("exception_message") or info.get("exception_type") or "").strip()
    return (msg or "ComfyUI 生成失败")[:400]


def _ensure_watcher(batch_id):
    if not _valid_id(batch_id):
        return
    with _LOCK:
        if batch_id in _WATCHING:
            return
        _WATCHING.add(batch_id)
    threading.Thread(target=_watch, args=(batch_id,), daemon=True).start()


def _watch(batch_id):
    """后台线程：轮询 ComfyUI 队列与历史，更新任务状态并落盘"""
    try:
        deadline = time.time() + WATCH_TIMEOUT
        while True:
            with _LOCK:
                batch = _load(batch_id)
            if not batch:
                return
            active = [t for t in batch.get("tasks", []) if t.get("status") in ACTIVE_STATUS and t.get("prompt_id")]
            if not active:
                return
            if time.time() > deadline:
                with _LOCK:
                    batch = _load(batch_id)
                    for t in batch.get("tasks", []):
                        if t.get("status") in ACTIVE_STATUS:
                            t["status"] = "error"
                            t["error"] = "等待超时（超过 60 分钟）"
                    _save(batch)
                return

            try:
                q = json.loads(_get("/queue", timeout=10))
                run_ids = {x[1] for x in q.get("queue_running", []) if isinstance(x, list) and len(x) > 1}
                pend_ids = {x[1] for x in q.get("queue_pending", []) if isinstance(x, list) and len(x) > 1}
            except Exception:
                run_ids, pend_ids = None, None

            changed = False
            for t in active:
                pid = t["prompt_id"]
                if run_ids is not None and pid in run_ids:
                    if t["status"] != "running":
                        t["status"] = "running"
                        t["running_since"] = time.time()
                        changed = True
                    t["elapsed"] = int(time.time() - t.get("running_since", time.time()))
                    t.pop("_miss", None)
                elif run_ids is not None and pid in pend_ids:
                    if t["status"] != "queued":
                        t["status"] = "queued"
                        changed = True
                    t.pop("_miss", None)
                else:
                    # 不在队列中：查历史结果
                    try:
                        h = json.loads(_get("/history/" + pid, timeout=10))
                    except Exception:
                        continue
                    if pid in h:
                        entry = h[pid]
                        st = entry.get("status") or {}
                        if st.get("completed"):
                            t["status"] = "completed"
                            t["outputs"] = _extract_outputs(entry)
                            t["completed_at"] = datetime.now().isoformat(timespec="seconds")
                            t.pop("_miss", None)
                            changed = True
                        elif st.get("status_str") == "error":
                            t["status"] = "error"
                            t["error"] = _error_from_entry(entry)
                            t.pop("_miss", None)
                            changed = True
                    elif run_ids is not None:
                        # 刚提交/刚完成时队列与历史可能短暂不同步，连续多次找不到再判失败
                        miss = int(t.get("_miss", 0)) + 1
                        t["_miss"] = miss
                        if miss >= 8:
                            t["status"] = "error"
                            t["error"] = "任务未在 ComfyUI 队列或历史中找到（可能已被中断或清理）"
                            t.pop("_miss", None)
                            changed = True

            if changed:
                with _LOCK:
                    _save(batch)
            time.sleep(2)
    finally:
        with _LOCK:
            _WATCHING.discard(batch_id)


if __name__ == "__main__":
    import sys, io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
    print(json.dumps(get_models(), ensure_ascii=False, indent=2))
