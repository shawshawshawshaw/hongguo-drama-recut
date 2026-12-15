"""本地配音客户端（只用标准库，本项目的剪辑程序都 import 这个文件）。

synth(text, out_wav) → (总时长, [(开始, 结束, 这一句), ...])：按标点分句合成，字幕时间精确到句。
服务没开就自动在后台启动（tts_server.py，模型只加载一次）。
另外记一个「微软配音被拒」的标记：一个剪辑进程碰到 403 后，30 分钟内所有进程都直接用本地配音。

启动服务用的 Python 解释器优先级：
  环境变量 HONGGUO_TTS_PYTHON > 仓库根目录 config.json 的 local_tts_python > 当前运行脚本的 sys.executable
"""
import fcntl, json, os, re, subprocess, sys, tempfile, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


def _tts_python():
    """选出启动本地配音服务用的 Python 解释器。"""
    env = os.environ.get("HONGGUO_TTS_PYTHON", "").strip()
    if env:
        return env
    try:
        with open(os.path.join(os.path.dirname(HERE), "config.json"), encoding="utf-8") as f:
            val = (json.load(f).get("local_tts_python") or "").strip()
        if val:
            return val
    except Exception:
        pass
    return sys.executable


PY = _tts_python()
SERVER = os.path.join(HERE, "tts_server.py")
PORT = int(os.environ.get("LOCAL_TTS_PORT", "7861"))
URL = f"http://127.0.0.1:{PORT}"
VOICE = "zm_yunxi"                      # 云希
BLOCK_FLAG = os.path.join(tempfile.gettempdir(), "edge_tts_blocked")
BLOCK_TTL = 1800
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 本机服务，不走代理


def phrases(text):
    """按标点切成一句句（标点留在句尾，读出来的语气才对）。"""
    ps = [p.strip() for p in re.findall(r"[^，。！？；、,.!?;…]+[，。！？；、,.!?;…]*", text) if p.strip()]
    return ps or [text]


def _alive():
    try:
        return json.loads(_opener.open(URL + "/health", timeout=2).read()).get("ok")
    except Exception:
        return False


def ensure_server(timeout=180):
    """服务没开就启动（多个进程同时调用时只启动一个），等到能用为止。"""
    if _alive():
        return
    with open(os.path.join(tempfile.gettempdir(), "local_tts_start.lock"), "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        if _alive():
            return
        log = open(os.path.join(tempfile.gettempdir(), "local_tts_server.log"), "a")
        subprocess.Popen([PY, "-W", "ignore", SERVER], stdout=log, stderr=subprocess.STDOUT,
                         start_new_session=True, env=dict(os.environ, PYTORCH_ENABLE_MPS_FALLBACK="1"))
        end = time.time() + timeout
        while time.time() < end:
            time.sleep(1)
            if _alive():
                return
    raise RuntimeError(f"本地配音服务启动失败，看日志：{os.path.join(tempfile.gettempdir(), 'local_tts_server.log')}")


def synth(text, out_wav, speed=1.0, voice=VOICE):
    ensure_server()
    ps = phrases(text)
    req = urllib.request.Request(URL + "/synth", method="POST", headers={"Content-Type": "application/json"},
                                 data=json.dumps({"phrases": ps, "out": out_wav, "speed": speed, "voice": voice}).encode())
    try:
        res = json.loads(_opener.open(req, timeout=300).read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"本地配音出错：{e.read().decode(errors='ignore')[:200]}")
    return res["duration"], [(a, b, p) for (a, b), p in zip(res["spans"], ps)]


def edge_blocked():
    """最近 30 分钟内有进程碰到过微软配音 403。"""
    try:
        return time.time() - os.path.getmtime(BLOCK_FLAG) < BLOCK_TTL
    except OSError:
        return False


def mark_edge_blocked():
    open(BLOCK_FLAG, "w").write(time.strftime("%Y-%m-%d %H:%M:%S"))
