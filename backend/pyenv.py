# -*- coding: utf-8 -*-
"""
共享的「带 librosa / demucs 的 Python 环境」探测

风格分析（audio_analyzer.py）与 LRC 人声分离（audio_analyzer.py --vocal-stem）
复用同一个 ComfyUI Python 环境与同一份 Demucs 模型缓存，这里统一查找逻辑。
"""

import os
import sys
import subprocess

_COMFY_INPUT_DEFAULT = os.environ.get(
    "COMFY_INPUT_DIR", r"C:\Users\Administrator\ComfyUI-Installs\ComfyUI\ComfyUI\input")

CACHE = {"path": None, "diag": []}


def site_has_librosa(py):
    """不启动子进程，直接检查该 Python 的 site-packages 里是否有 librosa"""
    exe_dir = os.path.dirname(os.path.normpath(py))
    roots = [exe_dir]
    if os.path.basename(exe_dir).lower() == "scripts":   # venv: <env>/Scripts/python.exe
        roots.append(os.path.dirname(exe_dir))
    for root in roots:
        for sp in (os.path.join(root, "Lib", "site-packages"),
                   os.path.join(root, "lib", "site-packages")):
            if os.path.exists(os.path.join(sp, "librosa", "__init__.py")):
                return True
    return False


def probe_python(py):
    """启动子进程验证 import librosa，返回 (是否成功, 说明)"""
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000
    try:
        r = subprocess.run([py, "-c", "import librosa, numpy"], capture_output=True, timeout=60, **kwargs)
        if r.returncode == 0:
            return True, "librosa 可用"
        tail = (r.stderr or b"").decode("utf-8", "ignore").strip().splitlines()
        return False, "退出码 %s %s" % (r.returncode, (tail[-1] if tail else "")[:120])
    except Exception as e:
        return False, "探测异常 %s: %s" % (type(e).__name__, e)


def python_has_librosa(py):
    return probe_python(py)[0]


def find_analyzer_python(comfy_input=None):
    """查找带有 librosa 的 Python（优先 ComfyUI 的虚拟环境，并验证可导入）"""
    cached = CACHE.get("path")
    if cached and os.path.exists(cached):
        return cached
    cands = []
    env = os.environ.get("MUSIC_ANALYZER_PYTHON")
    if env:
        cands.append(env)
    comfy_root = os.path.dirname(os.path.normpath(comfy_input or _COMFY_INPUT_DEFAULT))
    cands.append(os.path.join(comfy_root, ".venv", "Scripts", "python.exe"))
    cands.append(os.path.join(comfy_root, "standalone-env", "python.exe"))
    cands.append(r"C:\Users\Administrator\ComfyUI-Installs\ComfyUI\ComfyUI\.venv\Scripts\python.exe")
    cands.append(sys.executable)
    diag = []
    seen = set()
    for c in cands:
        if not c or c in seen:
            continue
        seen.add(c)
        if not os.path.exists(c):
            diag.append("%s -> 不存在" % c)
            continue
        # 先走文件系统检查（不依赖子进程），命中即用；否则再起子进程验证
        if site_has_librosa(c):
            CACHE["path"] = c
            return c
        ok, why = probe_python(c)
        diag.append("%s -> %s" % (c, why))
        if ok:
            CACHE["path"] = c
            return c
    CACHE["diag"] = diag
    print("[pyenv] 未找到可用的分析 Python: " + " | ".join(diag), flush=True)
    return None


def diag_text():
    return "；".join(CACHE.get("diag") or [])
