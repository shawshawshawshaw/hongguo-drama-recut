#!/usr/bin/env python3
"""短剧解说混剪：按 cuts.json 剪辑拼接 → 横转竖 9:16 → 顶部标题 → 结尾定格引导 + TTS 口播（正片不放引流字）。
clips 每项：[集数, 开始秒, 结束秒]            原声片段
           [集数, 开始秒, null, "解说词"]    解说片段：TTS 念解说，原声压低，画面从开始秒起放到解说念完
           第 5 项可选"批注"：该段开头在画面上弹出的一句点评，如 [集数, 开始秒, null, "解说词", "批注"]
画面统一调色 + 1.05 倍速；music/ 文件夹里有音乐就随机挑一首低音量垫底。
用法：make_cuts.py <cuts.json> [第几条...]
cuts.json 示例见 SKILL.md；视频源默认在 cuts.json 同级的 视频/第X集.mp4，输出到 成片/<版本>/
"""
import glob, json, os, random, re, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
FONT = os.path.join(HERE, "fonts", "NotoSansCJKsc-Black.otf")   # 字体放在仓库根目录的 fonts/ 下
DEFAULT_VERSIONS = {"通用版": "搜「{kw}」看全集"}  # 非抖音渠道不提"红果"，避免站外导流
TTS_TEXT = "想看后续？去红果漫剧搜索，{kw}！"  # 必须说清去哪搜；用"搜索"不用"搜"（单字语速快会被吞）
GUIDE_RATE = "+0%"   # 引流口播语速：正常语速，念清楚别名
TTS_VOICE = "zh-CN-YunxiNeural"              # 有激情的男声；女声可用 zh-CN-XiaoxiaoNeural
NARR_RATE = "+15%"  # 解说语速
NARR_BED = 0.0      # 解说时原声音量：0 = 静音，只听解说；没解说的原声段才有对白
SUB_FONT = "Noto Sans CJK SC Black"
FADE = 0.6       # 正片 → 引流画面的压暗过渡时长
TTS_DELAY = 0.3  # 定格后多久开始口播（让原片最后一句收完）
TAIL = 3.0       # 口播结束后引流画面再停留多久（让观众看清去哪搜）
SPEED = 1.05     # 画面/原声统一倍速（解说配音不变速）
GRADE = "eq=contrast=1.06:brightness=0.015:saturation=1.15"   # 统一调色风格
BGM_DB = -33     # 背景音乐目标平均响度（解说约 -23dB，音乐低 10dB 左右不抢声）
MUSIC_DIR = os.path.join(HERE, "music")
NOTE_SECS = 3.0  # 批注弹字显示时长


def find_ep(src, ep):
    """按文件名里的数字找第 ep 集（兼容 第1集.mp4 / 1.mp4 / EP01.mp4）。"""
    for f in sorted(os.listdir(src)):
        m = re.search(r"\d+", f)
        if f.lower().endswith((".mp4", ".mov", ".mkv")) and m and int(m.group()) == ep:
            return os.path.join(src, f)
    sys.exit(f"找不到第 {ep} 集：{src}")


TTS_LOCK = os.path.join(tempfile.gettempdir(), "edge_tts.lock")


def run(cmd):
    """普通命令直接跑。edge-tts（微软在线配音）几部剧并行时容易返回空音频（NoAudioReceived），所以：
    所有剪辑进程的配音排队一个一个来（跨进程文件锁），失败再等一会儿重试，最多 5 次；最后失败报出微软返回的真实错误。"""
    if cmd[0] != "edge-tts":
        subprocess.run(cmd, check=True)
        return
    import fcntl
    with open(TTS_LOCK, "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        err = ""
        for i in range(5):
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode == 0:
                return
            err = ([l for l in (r.stderr or "").strip().splitlines() if l.strip()] or ["未知错误"])[-1]
            if "403" in err:   # 被微软拒绝：重试没用，直接说清楚怎么办
                raise RuntimeError("微软配音服务拒绝了当前网络出口（403）。多半是代理/VPN 节点被封："
                                   "请切换节点，或在代理规则里让 speech.platform.bing.com 直连，然后重新运行")
            print(f"  配音失败（{err}），{3 * (i + 1)} 秒后重试（第 {i + 1} 次）", flush=True)
            time.sleep(3 * (i + 1))
        raise RuntimeError(f"配音连续 5 次失败：{err}")


def tf(tmp, name, text):
    p = os.path.join(tmp, name)
    open(p, "w", encoding="utf-8").write(text)
    return p


LOCAL_TTS = os.path.join(HERE, "tts", "local_tts.py")   # 本地配音（Kokoro 云希）
TTS_ENGINE = "auto"   # auto：先用微软云希，被拒（403）或连续失败就自动换本地云希；edge：只用微软；local：只用本地
LOCAL_SPEED, LOCAL_GUIDE_SPEED = 1.15, 1.2   # 本地云希的解说 / 结尾口播语速（约 6 字/秒，比微软 +15% 稍快）
_lt = None


def local_tts():
    global _lt
    if _lt is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("local_tts", LOCAL_TTS)
        _lt = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_lt)
    return _lt


def use_edge(cfg):
    """这次要不要先试微软配音：auto 模式下，最近 30 分钟内有进程被微软拒过（403）就直接用本地。"""
    eng = cfg.get("tts_engine", TTS_ENGINE)
    return eng == "edge" or (eng == "auto" and not local_tts().edge_blocked())


def edge_failed(cfg, e):
    """微软配音失败：只用微软时照常报错；auto 模式记下被拒并改用本地。"""
    if cfg.get("tts_engine", TTS_ENGINE) == "edge":
        raise e
    if "403" in str(e):
        local_tts().mark_edge_blocked()
    print(f"  微软配音不可用（{str(e).splitlines()[0][:100]}），改用本地云希", flush=True)


def make_tts(cfg, tmp):
    """生成引流口播：优先 edge-tts（神经网络音色），失败退回 macOS say。返回 (文件, 时长)。"""
    text = cfg.get("tts_text", TTS_TEXT).format(kw=cfg["keyword"])
    out = os.path.join(tmp, "tts.mp3")
    done = False
    if use_edge(cfg):
        try:
            run(["edge-tts", "--voice", cfg.get("tts_voice", TTS_VOICE), f"--rate={GUIDE_RATE}",
                 "--text", text, "--write-media", out])
            done = True
        except Exception as e:
            edge_failed(cfg, e)
    if not done:
        try:
            out = os.path.join(tmp, "tts_local.wav")
            local_tts().synth(text, out, speed=LOCAL_GUIDE_SPEED)
        except Exception as e:
            print(f"  本地配音也失败（{e}），结尾口播改用系统语音", flush=True)
            out = os.path.join(tmp, "tts.aiff")
            run(["say", "-v", "Tingting", "-r", "230", "-o", out, text])
    # 去掉首尾静音，口播紧跟画面
    trimmed = os.path.join(tmp, "tts_trim.wav")
    sil = "silenceremove=start_periods=1:start_threshold=-45dB"
    run(["ffmpeg", "-v", "error", "-y", "-i", out, "-af", f"{sil},areverse,{sil},areverse", trimmed])
    out = trimmed
    d = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                       "-of", "csv=p=0", out]).decode())
    return out, d


def probe(path):
    return float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                          "-of", "csv=p=0", path]).decode())


def mean_db(path):
    """音频平均响度（dB）。"""
    r = subprocess.run(["ffmpeg", "-i", path, "-af", "volumedetect", "-f", "null", "-"],
                       capture_output=True, text=True).stderr
    m = re.search(r"mean_volume: (-?[\d.]+) dB", r)
    return float(m.group(1)) if m else -20.0


def srt_cues(path):
    """读 edge-tts 输出的 srt → [(开始秒, 结束秒, 文本)]"""
    cues = []
    for block in open(path, encoding="utf-8").read().strip().split("\n\n"):
        lines = block.strip().splitlines()
        if len(lines) < 3:
            continue
        a, b = [x.strip().replace(",", ".") for x in lines[1].split("-->")]
        sec = lambda t: sum(float(x) * m for x, m in zip(t.split(":"), (3600, 60, 1)))
        cues.append((sec(a), sec(b), "".join(lines[2:])))
    return cues


def narration(cfg, tmp, n, text):
    """解说 TTS，返回 (音频, 时长, 字幕时间轴)。"""
    if use_edge(cfg):
        mp3, srt = os.path.join(tmp, f"n{n}.mp3"), os.path.join(tmp, f"n{n}.srt")
        try:
            run(["edge-tts", "--voice", cfg.get("tts_voice", TTS_VOICE), f"--rate={NARR_RATE}",
                 "--text", text, "--write-media", mp3, "--write-subtitles", srt])
            return mp3, probe(mp3), srt_cues(srt)
        except Exception as e:
            edge_failed(cfg, e)
    wav = os.path.join(tmp, f"n{n}.wav")   # 本地云希：按句合成，每句起止时间精确
    d, cues = local_tts().synth(text, wav, speed=LOCAL_SPEED)
    return wav, d, cues


def ass_time(t):
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


SUB_SIZE, SUB_MAX = 72, 13   # 统一字号；每行最多 13 字（1080 宽放得下），超了平均切成几行依次显示


def one_line_cues(cues, n=SUB_MAX):
    """主流解说字幕：一次只显示一行短句。按标点切短句（超 n 字再平均切），
    句内时间按字数比例分配；去掉逗号句号，只留问号叹号。"""
    out = []
    for a, b, text in cues:
        chunks = []
        for ph in re.findall(r"[^，。；、,;：:]+[，。；、,;：:]?", text) or [text]:
            ph = re.sub(r"[，。；、,;：:]", "", ph).strip()
            k = -(-len(ph) // n) if ph else 0          # 需要切成几段（向上取整）
            size = -(-len(ph) // k) if k else 0          # 平均切，避免最后剩一两个字
            chunks += [ph[x:x + size] for x in range(0, len(ph), size)] if ph else []
        total = sum(len(c) for c in chunks) or 1
        t = a
        for c in chunks:
            d = (b - a) * len(c) / total
            out.append((t, t + d, c)); t += d
    return out


# 版式：按片源横竖自动选。sub = 原片烧录字幕所在高度区间（占画面比例），解说时模糊掉
LAYOUTS = {
    # 横屏：原画居中（上下模糊背景），解说字幕在画面下方空白处
    "landscape": {"part": (1920, 1080), "sub": (0.80, 0.98), "narr_y": 1330, "note_y": 690,
                  "mask": (1140, 140), "title_y": (260, 370)},
    # 竖屏：原画铺满，解说字幕直接压在原字幕位置（那一条已模糊）；mask = 结尾要模糊的字幕条 (y, 高)
    "portrait": {"part": (1080, 1920), "sub": (0.70, 0.81), "narr_y": 1395, "note_y": 470,
                 "mask": (1330, 250), "title_y": (130, 235)},
}


def video_size(path):
    w, h = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                    "stream=width,height", "-of", "csv=p=0", path]).decode().strip().split(",")[:2]
    return int(w), int(h)


def layout_for(video):
    w, h = video_size(video)
    return LAYOUTS["portrait" if h > w else "landscape"]


def write_ass(tmp, cues, notes, lay):
    """解说字幕：画面下方大字，一次一行，跟口播同步；批注：画面上方红底白字，淡入淡出。"""
    head = ("[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 2\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
            "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, "
            "Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            f"Style: N,{SUB_FONT},{SUB_SIZE},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,5,0,8,40,40,{lay['narr_y']},1\n"
            f"Style: Note,{SUB_FONT},50,&H00FFFFFF,&H00FFFFFF,&H00202AE8,&H00000000,0,0,0,0,100,100,0,0,3,14,0,8,60,60,{lay['note_y']},1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    body = "".join(f"Dialogue: 0,{ass_time(a)},{ass_time(b)},N,,0,0,0,,{t}\n" for a, b, t in one_line_cues(cues))
    body += "".join(f"Dialogue: 1,{ass_time(a)},{ass_time(b)},Note,,0,0,0,,{{\\fad(200,250)}}{split_note(t)}\n"
                    for a, b, t in notes)
    return tf(tmp, "narr.ass", head + body)


def split_note(t, n=17):
    """批注超过 n 字就从中间附近的标点（没有就正中）断成两行。"""
    if len(t) <= n:
        return t
    cut = min((i for i, ch in enumerate(t) if ch in "，,。！？"), key=lambda i: abs(i - len(t) / 2), default=None)
    cut = cut + 1 if cut is not None and 3 < cut < len(t) - 3 else len(t) // 2
    return t[:cut] + "\\N" + t[cut:]


def build(cfg, root, cut, version, guide):
    src = os.path.join(root, cfg.get("src", "视频"))
    lay = layout_for(find_ep(src, cut["clips"][0][0]))
    pw, ph = lay["part"]
    s0, s1 = lay["sub"]
    tmp = tempfile.mkdtemp(prefix="cut_")
    parts, cues, notes, t_acc = [], [], [], 0.0
    sp = cfg.get("speed", SPEED)
    vf_part = (f"scale={pw}:{ph}:force_original_aspect_ratio=decrease,pad={pw}:{ph}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
               f"{cfg.get('grade', GRADE)},setpts=PTS/{sp}")
    enc = ["-r", "30", "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-c:a", "aac", "-ar", "44100", "-ac", "2"]
    for n, clip in enumerate(cut["clips"]):
        ep, ss, to = clip[:3]
        say = clip[3] if len(clip) > 3 else ""
        note = clip[4] if len(clip) > 4 else ""
        video = find_ep(src, ep)
        p = os.path.join(tmp, f"p{n}.mp4")
        if say:
            # 解说片段：时长 = 解说时长；画面从 ss 起，不够长就往前挪，原声压成背景
            mp3, nd, ncues = narration(cfg, tmp, n, say)
            d = nd + 0.2
            src_d = d * sp                                   # 倍速后要的原片长度
            ss = max(0.0, min(ss, probe(video) - src_d))
            run(["ffmpeg", "-v", "error", "-y", "-ss", f"{ss:.2f}", "-t", f"{src_d:.2f}", "-i", video, "-i", mp3,
                 "-filter_complex",
                 # 原片字幕区（底部约 18%）模糊掉，免得和解说字幕打架
                 f"[0:v]{vf_part},split[v1][v2];[v2]crop=iw:ih*{s1 - s0:.2f}:0:ih*{s0},boxblur=25:2[sb];"
                 f"[v1][sb]overlay=0:H*{s0}[v];"
                 f"[0:a]atempo={sp},volume={NARR_BED}[bed];[1:a]aresample=44100,volume=1.6[nar];"
                 f"[bed][nar]amix=inputs=2:duration=first:normalize=0,"
                 f"afade=t=in:d=0.05,afade=t=out:st={d - 0.08:.2f}:d=0.08[a]",
                 "-map", "[v]", "-map", "[a]", "-t", f"{d:.2f}"] + enc + [p])
            cues += [(t_acc + a, t_acc + b, t) for a, b, t in ncues]
        else:
            src_d = to - ss
            d = src_d / sp
            run(["ffmpeg", "-v", "error", "-y", "-ss", str(ss), "-t", f"{src_d:.2f}", "-i", video,
                 "-af", f"atempo={sp},afade=t=in:d=0.05,afade=t=out:st={d - 0.08:.2f}:d=0.08",
                 "-vf", vf_part] + enc + [p])
        parts.append(p)
        pd = probe(p)
        if note:
            notes.append((t_acc + 0.2, t_acc + min(NOTE_SECS, pd - 0.1), note))
        t_acc += pd
    lst = tf(tmp, "list.txt", "".join(f"file '{p}'\n" for p in parts))
    joined = os.path.join(tmp, "joined.mp4")
    run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", joined])
    dur = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                         "-of", "csv=p=0", joined]).decode())

    t1, t2 = tf(tmp, "t1.txt", cut["title"][0]), tf(tmp, "t2.txt", cut["title"][1])
    e1 = tf(tmp, "e1.txt", cfg.get("end_line", "关键时刻！后续更炸裂"))
    e2 = tf(tmp, "e2.txt", guide.format(kw=cfg["keyword"]))
    tts, tts_dur = make_tts(cfg, tmp)
    end = dur                                   # 定格开始时间
    freeze = TTS_DELAY + tts_dur + TAIL         # 定格时长跟口播走
    total = dur + freeze
    tracks = [f for f in glob.glob(os.path.join(MUSIC_DIR, "*")) if f.lower().endswith((".mp3", ".m4a", ".wav", ".aac"))]
    bgm = random.choice(tracks) if tracks else None
    if bgm:
        bgm_gain = BGM_DB - mean_db(bgm)   # 按音乐本身响度算增益，不管原曲多大声都压到同一水平
        print(f"  背景音乐：{os.path.basename(bgm)}（增益 {bgm_gain:+.1f}dB）")

    def dt(f, size, y, color, border, appear=None):
        s = (f"drawtext=fontfile='{FONT}':textfile='{f}':fontsize={size}:fontcolor={color}"
             f":x=(w-text_w)/2:y={y}:borderw={border}:bordercolor=black")
        if appear is not None:  # 引流文字在 appear 秒后 0.4 秒内淡入
            s += f":alpha='if(lt(t,{appear}),0,min(1,(t-{appear})/0.4))'"
        return s

    def fade_layer(w, h, a, name, st, d):  # 黑色蒙层：从 st 秒起 d 秒内由透明渐变到不透明度 a
        return (f"color=c=black:s={w}x{h}:r=30:d={total:.2f},format=rgba,colorchannelmixer=aa={a},"
                f"fade=t=in:st={st:.2f}:d={d}:alpha=1[{name}]")

    vf = ";".join([
        f"[0:v]tpad=stop_mode=clone:stop_duration={freeze:.2f},split[a][b]",
        "[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=30:3,eq=brightness=-0.25[bg]",
        # 定格期间原画缓慢推近 4%，画面不会"死"住
        f"[b]scale=w='1080*(1+0.04*max(0,t-{end:.2f})/{freeze:.2f})':h=-2:eval=frame[fg]",
        fade_layer(1080, 1920, 0.6, "dim", end, FADE),
        "[bg][fg]overlay=(W-w)/2:(H-h)/2:eval=frame,split[base][band]",
        # 原片字幕那一条：定格前 0.5 秒起换成模糊条（片段末尾原片常已切到下一句字幕，会剧透）
        f"[band]crop=1080:{lay['mask'][1]}:0:{lay['mask'][0]},boxblur=30:3[mb]",
        f"[base][mb]overlay=0:{lay['mask'][0]}:enable='gte(t,{end - 0.5:.2f})'[b2]",
        "[b2][dim]overlay=0:0," + ",".join(([
            f"subtitles=filename='{write_ass(tmp, cues, notes, lay)}':fontsdir='{os.path.dirname(FONT)}'"]
            if cues or notes else []) + [
            dt(t1, 78, lay["title_y"][0], "0xFFE14D", 7),
            dt(t2, 64, lay["title_y"][1], "white", 6),
            dt(e1, 72, 820, "0xFFE14D", 7, end + 0.3),
            dt(e2, 84, 960, "0xFF3B3B", 8, end + 0.5),
        ]) + "[v]",
        f"[0:a]apad=pad_dur={freeze:.2f}[a0]",
        f"[1:a]aresample=44100,adelay={int((end + TTS_DELAY) * 1000)}:all=1,volume=1.8[tts]",
    ] + ([
        f"[2:a]aresample=44100,volume={bgm_gain:.1f}dB,atrim=0:{total:.2f},afade=t=out:st={max(0, total - 1.5):.2f}:d=1.5[bgm]",
        "[a0][tts][bgm]amix=inputs=3:duration=first:normalize=0[a2]",
    ] if bgm else ["[a0][tts]amix=inputs=2:duration=first:normalize=0[a2]"]))
    out_dir = os.path.join(root, "成片", version)
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, f"{cut['name']}.mp4")
    run(["ffmpeg", "-v", "error", "-y", "-i", joined, "-i", tts] + (["-stream_loop", "-1", "-i", bgm] if bgm else [])
        + ["-filter_complex", vf, "-map", "[v]", "-map", "[a2]",
         "-t", f"{total:.2f}", "-c:v", "libx264", "-preset", "medium", "-crf", "20",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out])
    print(f"完成：{out}  时长 {total:.1f}s（结尾引流 {freeze:.1f}s）")


if __name__ == "__main__":
    path = os.path.abspath(sys.argv[1])
    cfg = json.load(open(path, encoding="utf-8"))
    root = os.path.dirname(path)
    pick = [int(x) for x in sys.argv[2:]]
    for i, cut in enumerate(cfg["cuts"], 1):
        if pick and i not in pick:
            continue
        for version, guide in cfg.get("versions", DEFAULT_VERSIONS).items():
            build(cfg, root, cut, version, guide)
