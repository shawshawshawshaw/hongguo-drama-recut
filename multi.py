#!/usr/bin/env python3
"""多版本剪辑：同一部剧一次出 N 条（1～20）结构/开场/口吻都不同的解说视频，共用台词识别和同一个别名。
用法：multi.py <视频文件夹> <剧名> <别名> <数量>
输出：<work_dir>/<剧名>_推广/多版本/v01、v02…（各自 成片/ 封面/ publish.json cuts.json），汇总在 多版本/版本说明.txt
（work_dir 在 config.json 中配置，默认仓库根目录下的 workspace/）
每条版本的 AI 方案存在 分析/plan_v01.json…，重跑不再耗 token；想重写某一版就删掉对应的 plan_vXX.json。
"""
import concurrent.futures as cf, json, os, re, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import engine as eg                     # noqa: E402  复用台词识别、调大模型、片段解析
from make_cuts import build, find_ep    # noqa: E402
from cover import make_covers           # noqa: E402

LLM_PARALLEL = 4    # 同时写几版方案（调大模型）
EDIT_PARALLEL = 2   # 同时剪几版（ffmpeg 很吃 CPU）
MIN_SECS, MAX_SECS = 30, 55   # 短视频：正片 30～55 秒，加上结尾引流不超过 1 分钟
# 把基础提示里的长视频（5～7 分钟）要求换成短视频要求
SHORT = [
    ("1 条完整的竖屏【解说视频】（5～7 分钟），\n讲清前 {n} 集的主线", "1 条竖屏【短解说视频】（30～60 秒），\n只讲前 {n} 集里最抓人的一条主线"),
    ("每段 4～15 秒，最好是一来一回的完整对话（2～6 句）", "每段 3～8 秒，最好是一来一回的完整对话（1～3 句）"),
    ("总时长 300～420 秒（按每秒 5 字估算解说），解说约占 55%、原声对话约占 45%。",
     "总时长 35～55 秒（按每秒 5 字估算解说，全片解说合计约 100～150 字），解说约占 50%、原声对话约占 50%。"),
    ("解说交代背景/铺垫（20～60 字）", "解说交代背景/铺垫（10～25 字）"),
    ("全片 30～45 个 beat，其中原声 beat 12～18 段；全片 8～12 个 note。",
     "全片 6～10 个 beat，其中原声 beat 3～5 段；全片 1～2 个 note。只挑最狠的冲突和反转，其他情节一句带过或直接不讲。"),
]

# 叙事结构 × 解说口吻：20 版内两两组合不重复
STRUCTS = [   # (名字, 要求, 正片怎么排——替换基础提示里「按集数时间顺序讲完主线」那句)
    ("顺叙递进", "按剧情时间顺序讲，一层层加码冲突，越往后越燃",
     "之后按第 1 集到第 {n} 集的时间顺序讲完主线，交代人物关系和动机，点出每个爽点和反转，加入你的评价。", 0),
    ("倒叙", "先抛出前几集里最大的结果或反转，再倒回从头交代来龙去脉，最后停在新的悬念上",
     "开场之后的前 1/3 先讲后面几集（第 {n} 集附近）的结果和最大反转，再用「这一切要从…说起」倒回前几集交代原因，"
     "不要从第 1 集平铺直叙。", 1),
    ("悬念解谜", "开场抛一个核心谜团（他到底是谁/她为什么这么做/怎么翻盘），全片围绕解开它推进，最后揭一半留一半",
     "正片按「抛谜团 → 线索 1 → 线索 2 → 部分揭晓」组织：先放后面集数里最可疑的场面当谜面，再跳回前面集数找线索，"
     "素材跨集跳着取，不要按集数顺序。", 3),
    ("爽点连击", "弱化铺垫，按打脸、反转、真相揭晓等爽点密集排列，每 20～40 秒一个高光，用解说把观众预期拉起来",
     "正片按爽点强弱编排（先中等爽点、越往后越狠），铺垫只用一两句解说带过，不要按集数一集集讲。", 3),
    ("插叙伏笔", "主线顺叙，但在关键处插回前面埋下的伏笔和细节，点破人物动机，让观众恍然大悟",
     "主线大体按集数推进，但至少 1 处在讲到后面情节时插回前面集数的伏笔原声（跨集跳回去），点破前因。", 3),
]
TONES = [
    ("犀利吐槽", "口语化，带点毒舌和反问，像朋友边看边吐槽"),
    ("共情走心", "站在受委屈一方的视角讲，情绪饱满，让人代入"),
    ("冷静分析", "像推理一样拆解人物的算计和动机，条理清楚"),
    ("热血燃向", "节奏快、语气激昂，多用短句和感叹"),
    ("悬疑低语", "压低气氛，多设问，制造紧张感和好奇心"),
]


def recipe(k):
    """第 k 版（从 0 开始）的专属要求。"""
    s = STRUCTS[k % len(STRUCTS)]
    t = TONES[(k + k // len(STRUCTS)) % len(TONES)]
    rank = k // len(STRUCTS) + 1          # 每过一轮结构，开场换一个更靠后的高光
    return s, t, (f"开场原声爆点选全片冲击力排名第 {rank} 的高光画面/对话（不同版本开场要错开，"
                  f"可以是生死抉择、反转、打脸、真相揭晓、情绪爆发的瞬间）")


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def plan_one(k, n, title, alias, lines, sents, lens, work):
    """写第 k 版方案（有缓存就直接用）。返回 plan dict。"""
    path = os.path.join(work, f"plan_v{k + 1:02d}.json")
    if os.path.exists(path):
        return json.load(open(path, encoding="utf-8"))
    s, t, hook = recipe(k)
    prompt = eg.PROMPT.format(title=title, n=len(sents), alias_rule=eg.ALIAS_FIXED.format(alias=alias), lines=lines)
    base = f"之后按第 1 集到第 {len(sents)} 集的时间顺序讲完主线，交代人物关系和动机，点出每个爽点和反转，加入你的评价。"
    prompt = prompt.replace(base, s[2].format(n=len(sents)))   # 不同结构的正片排法不同，不能都按集数顺序
    for a, b in SHORT:
        prompt = prompt.replace(a.format(n=len(sents)), b.format(n=len(sents)))
    need_backs = min(s[3], 1)   # 短视频片段少，非顺叙结构往回跳 1 次就算打乱了时间线
    prompt += (f"\n\n【这是同一部剧的第 {k + 1} 版（共 {n} 版），必须和其他版本明显不同，以下要求优先于上面的结构要求】\n"
               f"- 叙事结构「{s[0]}」：{s[1]}\n- 解说口吻「{t[0]}」：{t[1]}\n- {hook}\n"
               f"- 剪辑节奏：原声只留有台词和情绪的部分，删掉空镜、走路、转场等没信息的段落\n"
               f"- 标题、封面文字、发布标题和文案都按这一版的角度重新写，不要套话")
    for attempt in range(2):
        res = eg.call_llm(prompt, required=False)
        if not res:
            continue
        cl = eg.to_beats((res.get("cut") or {}).get("beats") or [], sents, lens)
        secs = sum(eg.clip_len(x) for x in cl)
        narr = sum(eg.clip_len(x) for x in cl if x[2] is None) / max(secs, 1)
        order = [c[0] for c in cl[1:]]   # 开场爆点之后的正片集数顺序
        backs = sum(1 for a, b in zip(order, order[1:]) if b < a)   # 往回跳的次数（衡量是不是真的打乱了时间线）
        if MIN_SECS <= secs <= MAX_SECS + 5 and narr <= eg.MAX_NARR and cl and cl[0][2] is not None and backs >= need_backs:
            break
        prompt += (f"\n\n注意：上一版约 {secs:.0f} 秒、解说占 {narr:.0%}，正片只往回跳了 {backs} 次。必须 35～55 秒，解说约 50%，"
                   f"第 1 个 beat 必须是 3～8 秒的高潮原声；「{s[0]}」结构要求正片的集数顺序至少往回跳 {need_backs} 次"
                   f"（比如讲完第 8 集的事再回到第 3 集的伏笔），不能从第 1 集按顺序讲到最后。")
    if not res:
        raise RuntimeError(f"第 {k + 1} 版方案没写出来（大模型调用失败）")
    res.update({"_v": eg.PLAN_VERSION, "版本": f"{s[0]} × {t[0]}"})
    json.dump(res, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return res


def edit_one(k, plan, src, alias, sents, lens, vroot):
    """按方案剪第 k 版：成片、封面、publish.json 都放在 多版本/vXX/。"""
    vdir = os.path.join(vroot, f"v{k + 1:02d}")
    c = plan["cut"]
    name = re.sub(r'[\\/:*?"<>|]', "", c.get("name") or "解说")
    if os.path.exists(os.path.join(vdir, "publish.json")):
        return vdir, name, "已有（跳过）"
    os.makedirs(vdir, exist_ok=True)
    clips = eg.cap_length(eg.to_beats(c.get("beats") or [], sents, lens), max_secs=MAX_SECS)
    if not clips:
        raise RuntimeError(f"第 {k + 1} 版片段都无效（删掉 分析/plan_v{k + 1:02d}.json 重写）")
    try:
        ce, ci = map(int, str(c.get("cover", "")).split("-"))
        cs = sents[ce][max(0, min(ci, len(sents[ce])) - 1)]
    except (ValueError, KeyError, IndexError):
        ce = clips[0][0]; cs = [clips[0][1], clips[0][1] + 1]
    cut = {"name": name, "title": (c.get("title") or ["", ""])[:2], "cover": [ce, round((cs[0] + cs[1]) / 2, 2)],
           "cover_text": (c.get("cover_text") or c.get("title") or ["", ""])[:2], "clips": clips}
    cfg = {"keyword": alias, "src": src, "tts_voice": eg.CFG.get("tts_voice"), "cuts": [cut]}
    json.dump(cfg, open(os.path.join(vdir, "cuts.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    build(cfg, vdir, cut, "", eg.GUIDE)
    make_covers(cfg, vdir)
    json.dump({"video": f"成片/{name}.mp4", "title": c.get("post_title", ""), "desc": eg.strip_search(c.get("caption", "")),
               "tags": [t.lstrip("#").strip() for t in c.get("tags") or [] if t.strip("# ")],
               "cover_3x4": f"封面/{name}_3x4.jpg", "cover_4x3": f"封面/{name}_4x3.jpg", "cover_9x16": f"封面/{name}_9x16.jpg"},
              open(os.path.join(vdir, "publish.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    secs = sum(eg.clip_len(x) for x in clips)
    return vdir, name, f"约 {secs:.0f} 秒"


def main(src, title, alias, n):
    src = os.path.abspath(src)
    os.makedirs(eg.WORK_DIR, exist_ok=True)
    out = os.path.join(eg.WORK_DIR, f"{title}_推广")
    work, vroot = os.path.join(out, "分析"), os.path.join(out, "多版本")
    os.makedirs(work, exist_ok=True); os.makedirs(vroot, exist_ok=True)
    eps = eg.episodes(src)
    if not eps:
        sys.exit("文件夹里没找到视频（文件名需带集数，如 第1集.mp4 / 1.mp4）")
    log(f"《{title}》共 {len(eps)} 集，出 {n} 个版本，别名「{alias}」。先识别台词（只做一次，各版共用）")
    sents, lens = {}, {}
    for ep in eps:
        sents[ep] = eg.transcribe(src, ep, work); lens[ep] = eg.duration(find_ep(src, ep))
    lines = "\n".join(f"[{ep}-{i}] {s[0]:.1f} {s[2]}" for ep in eps for i, s in enumerate(sents[ep], 1))

    log(f"写 {n} 版方案（每版一次大模型调用，同时 {LLM_PARALLEL} 个；已写过的直接复用）")
    plans = {}
    with cf.ThreadPoolExecutor(LLM_PARALLEL) as ex:
        futs = {ex.submit(plan_one, k, n, title, alias, lines, sents, lens, work): k for k in range(n)}
        for f in cf.as_completed(futs):
            k = futs[f]
            try:
                plans[k] = f.result()
                log(f"  v{k + 1:02d} 方案好了：{plans[k].get('版本')}｜{'/'.join((plans[k]['cut'].get('title') or [])[:2])}")
            except Exception as e:
                log(f"  ❌ v{k + 1:02d} 方案失败：{e}")

    log(f"开始剪辑（同时 {EDIT_PARALLEL} 版，每版约 1～2 分钟）")
    done = {}
    with cf.ThreadPoolExecutor(EDIT_PARALLEL) as ex:
        futs = {ex.submit(edit_one, k, plans[k], src, alias, sents, lens, vroot): k for k in sorted(plans)}
        for f in cf.as_completed(futs):
            k = futs[f]
            try:
                done[k] = f.result()
                log(f"  ✅ v{k + 1:02d} 剪好：{done[k][1]}（{done[k][2]}）")
            except Exception as e:
                log(f"  ❌ v{k + 1:02d} 剪辑失败：{e}")

    doc = [f"《{title}》多版本（别名：{alias}）", ""]
    for k in sorted(done):
        p, (vdir, name, info) = plans[k], done[k]
        c = p["cut"]
        doc += [f"【v{k + 1:02d}】{p.get('版本')}  {info}", f"  成片：多版本/v{k + 1:02d}/成片/{name}.mp4",
                f"  标题：{c.get('post_title', '')}", f"  文案：{eg.strip_search(c.get('caption', ''))}",
                f"  话题：{' '.join(c.get('tags') or [])}", ""]
    open(os.path.join(vroot, "版本说明.txt"), "w", encoding="utf-8").write("\n".join(doc))
    log(f"完成 {len(done)}/{n} 版：{vroot}")
    if os.environ.get("NO_OPEN") is None:
        subprocess.run(["open", vroot])


if __name__ == "__main__":
    if len(sys.argv) < 5:
        sys.exit(__doc__)
    n = int(sys.argv[4])
    if not 1 <= n <= 20:
        sys.exit("数量要在 1～20 之间")
    main(sys.argv[1], sys.argv[2].strip(), sys.argv[3].strip(), n)
