#!/usr/bin/env python3
"""封面：在指定画面附近挑最清晰的一帧 → 输出 9:16、3:4（竖）和 4:3（横）三种，醒目大字标题。
用法：cover.py <cuts.json>   （读取每条 cut 的 cover: [集数, 秒数] 与 cover_text: [主标题, 副标题]）
"""
import json, os, re, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
FONT = os.path.join(HERE, "fonts", "NotoSansCJKsc-Black.otf")   # 字体放在仓库根目录的 fonts/ 下
# 尺寸 → 文字放哪：竖版放上方，横版放下方
SIZES = {"9x16": (1080, 1920, "top"), "3x4": (1080, 1440, "top"), "4x3": (1440, 1080, "bottom")}


def find_ep(src, ep):
    """按文件名里的数字找第 ep 集（兼容 第1集.mp4 / 1.mp4 / EP01.mp4）。"""
    for f in sorted(os.listdir(src)):
        m = re.search(r"\d+", f)
        if f.lower().endswith((".mp4", ".mov", ".mkv")) and m and int(m.group()) == ep:
            return os.path.join(src, f)
    sys.exit(f"找不到第 {ep} 集：{src}")


def tf(tmp, name, text):
    p = os.path.join(tmp, name)
    open(p, "w", encoding="utf-8").write(text)
    return p


def best_frame(video, sec, tmp):
    """在 sec 前后 1.5 秒取 6 帧，选 JPEG 体积最大的（细节最多 = 最清晰，避开转场/模糊帧）。"""
    best, size = None, -1
    dur = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                         "-of", "csv=p=0", video]).decode() or 0)
    sec = min(sec, max(0.0, dur - 2.0))   # AI 给的秒数可能超过这一集的长度
    for k in range(6):
        t = max(0.0, min(sec - 1.5 + k * 0.6, dur - 0.3))
        p = os.path.join(tmp, f"c{k}.jpg")
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", video,
                            "-frames:v", "1", "-q:v", "3", p])
        if r.returncode == 0 and os.path.exists(p) and os.path.getsize(p) > size:
            best, size = p, os.path.getsize(p)
    if best is None:
        raise RuntimeError(f"封面取帧失败：{video} 第 {sec:.1f} 秒附近取不到画面")
    return best


def render(frame, out, w, h, where, t1, t2, n1, n2, keep, fit=False):
    s1 = int(min(w * 0.13, w * 0.88 / max(n1, 1)))     # 主标题：越短越大，最长占 88% 宽
    s2 = int(min(w * 0.065, w * 0.8 / max(n2, 1)))
    band = 0.42 if where == "top" else 0.45             # 渐变压暗区域高度占比
    if where == "top":
        y1 = int(h * 0.07)
        grad = f"a='255*0.85*clip(({band}*H-Y)/({band}*H),0,1)'"
    else:
        y1 = int(h - s1 * 1.25 - s2 * 1.9 - h * 0.06)
        grad = f"a='255*0.85*clip((Y-(1-{band})*H)/({band}*H),0,1)'"
    y2 = y1 + int(s1 * 1.28)
    vf = ";".join([
        # 先裁掉原片烧录字幕及以下（只保留上面 keep 比例），铺满裁切，提一点对比度饱和度 + 暗角
        (f"[0:v]crop=iw:ih*{keep}:0:0,scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
         f"eq=contrast=1.08:saturation=1.25,vignette=PI/5[img]") if not fit else
        # 竖屏片源做横版封面：硬裁只剩一条，改成整幅竖画居中 + 两侧同图模糊背景
        (f"[0:v]crop=iw:ih*{keep}:0:0,eq=contrast=1.08:saturation=1.25,split[s1][s2];"
         f"[s1]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},boxblur=30:3,eq=brightness=-0.15[bgc];"
         f"[s2]scale=-2:{h}[fgc];[bgc][fgc]overlay=(W-w)/2:0,vignette=PI/5[img]"),
        f"color=c=black:s={w}x{h},format=rgba,geq=r=0:g=0:b=0:{grad}[g]",
        "[img][g]overlay=0:0," + ",".join([
            # 主标题：亮黄 + 粗黑描边 + 投影
            f"drawtext=fontfile='{FONT}':textfile='{t1}':fontsize={s1}:fontcolor=0xFFE600"
            f":x=(w-text_w)/2:y={y1}:borderw={max(8, s1 // 9)}:bordercolor=black"
            f":shadowcolor=black@0.6:shadowx={s1 // 18}:shadowy={s1 // 18}",
            # 副标题：红底白字色块
            f"drawtext=fontfile='{FONT}':textfile='{t2}':fontsize={s2}:fontcolor=white"
            f":x=(w-text_w)/2:y={y2}:box=1:boxcolor=0xE8202A@0.95:boxborderw={s2 // 3}",
        ]),
    ])
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", frame, "-filter_complex", vf,
                    "-frames:v", "1", "-q:v", "2", out], check=True)


def make_covers(cfg, root):
    out_dir = os.path.join(root, "封面"); os.makedirs(out_dir, exist_ok=True)
    src = os.path.join(root, cfg.get("src", "视频"))
    for cut in cfg["cuts"]:
        ep, sec = cut["cover"]
        tmp = tempfile.mkdtemp(prefix="cover_")
        video = find_ep(src, ep)
        frame = best_frame(video, sec, tmp)
        vw, vh = map(int, subprocess.check_output(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
             "-of", "csv=p=0", video]).decode().strip().split(",")[:2])
        keep = 0.69 if vh > vw else 0.8   # 竖屏字幕在 70% 高度处，横屏在底部 20%
        main, sub = (cut.get("cover_text") or cut["title"])[:2]
        t1, t2 = tf(tmp, "t1.txt", main), tf(tmp, "t2.txt", sub)
        for tag, (w, h, where) in SIZES.items():
            out = os.path.join(out_dir, f"{cut['name']}_{tag}.jpg")
            render(frame, out, w, h, where, t1, t2, len(main), len(sub), keep, fit=vh > vw and w > h)
            print("封面：", out)


if __name__ == "__main__":
    path = os.path.abspath(sys.argv[1])
    make_covers(json.load(open(path, encoding="utf-8")), os.path.dirname(path))
