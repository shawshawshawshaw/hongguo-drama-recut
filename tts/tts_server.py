#!/usr/bin/env python3
"""本地配音服务（Kokoro-82M，云希 zm_yunxi）：模型只加载一次，供本项目的剪辑程序调用。
由 local_tts.py 自动启动；空闲 30 分钟自动退出释放内存。只监听本机 127.0.0.1。

POST /synth  {"phrases": ["一句，", "两句！"], "out": "/path/x.wav", "speed": 1.0, "voice": "zm_yunxi"}
  → 按句合成后拼接写入 out（24kHz 单声道 wav），返回 {"spans": [[开始秒, 结束秒], ...], "duration": 总秒数}
GET /health → ok
"""
import os

os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")   # Mac GPU 不支持的算子退回 CPU

import json, re, threading, time, warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import soundfile as sf
import torch

warnings.filterwarnings("ignore")
from kokoro import KModel, KPipeline   # noqa: E402

PORT = int(os.environ.get("LOCAL_TTS_PORT", "7861"))
IDLE_EXIT = 1800          # 空闲多久自动退出（秒）
SR = 24000
GAP_END, GAP_COMMA = 0.25, 0.12   # 句号/问号后停顿、逗号后停顿（秒）

device = "mps" if torch.backends.mps.is_available() else "cpu"
model = KModel(repo_id="hexgrad/Kokoro-82M").to(device).eval()
pipe = KPipeline(lang_code="z", repo_id="hexgrad/Kokoro-82M", model=model)
list(pipe("预热。", voice="zm_yunxi"))   # 预热，第一次正式合成就不慢
lock = threading.Lock()                  # 模型推理一次一个（很快，排队也不耽误）
last_used = time.time()


def trim(a, thr=0.012, pad=0.04):
    """去掉这一句前后的静音（模型每句都会带一段，句子一多拼起来就拖沓）。"""
    idx = np.where(np.abs(a) > thr)[0]
    if not len(idx):
        return a
    p = int(SR * pad)
    return a[max(0, idx[0] - p): idx[-1] + p]


def synth_one(text, voice, speed):
    parts = [np.asarray(r.audio.cpu() if hasattr(r.audio, "cpu") else r.audio, dtype=np.float32)
             for r in pipe(text, voice=voice, speed=speed) if r.audio is not None]
    return trim(np.concatenate(parts)) if parts else np.zeros(1, np.float32)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send(200, {"ok": True, "device": device})

    def do_POST(self):
        global last_used
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            voice, speed = req.get("voice", "zm_yunxi"), float(req.get("speed", 1.0))
            chunks, spans, t = [], [], 0.0
            with lock:
                for ph in req["phrases"]:
                    a = synth_one(ph, voice, speed)
                    gap = GAP_END if re.search(r"[。！？!?…]$", ph) else GAP_COMMA
                    chunks += [a, np.zeros(int(SR * gap), np.float32)]
                    spans.append([round(t, 3), round(t + len(a) / SR, 3)])
                    t += len(a) / SR + gap
                last_used = time.time()
            sf.write(req["out"], np.concatenate(chunks), SR)
            self._send(200, {"spans": spans, "duration": round(t, 3)})
        except Exception as e:
            self._send(500, {"error": f"{type(e).__name__}: {e}"})


def idle_watch(server):
    while True:
        time.sleep(60)
        if time.time() - last_used > IDLE_EXIT and not lock.locked():
            server.shutdown()
            return


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    threading.Thread(target=idle_watch, args=(srv,), daemon=True).start()
    print(f"本地配音服务已启动：127.0.0.1:{PORT}（{device}）", flush=True)
    srv.serve_forever()
