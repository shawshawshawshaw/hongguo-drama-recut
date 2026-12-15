#!/usr/bin/env python3
"""红果推广生成器：选视频文件夹 → 自动出 1 条 5～7 分钟整合解说视频 + 封面 + 别名/标题/文案/话题。
用法：engine.py <视频文件夹> <剧名> [已有别名] [--publish]
  --publish：出片后自动发布到抖音、快手、视频号（只在启动时填了已审核通过的别名时才发）
  --plan-only：只做台词识别 + AI 分析（含别名候选），不出片（自动找剧流程用）
输出：<work_dir>/<剧名>_推广/（work_dir 在 config.json 中配置，默认仓库根目录下的 workspace/）
只有"写解说 + 选片段 + 写文案"调用一次大模型（只发台词文本），其余全部本地处理。
"""
import json, os, re, subprocess, sys, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from make_cuts import build, find_ep   # noqa: E402
from cover import make_covers           # noqa: E402

CFG_PATH = os.path.join(HERE, "config.json")
if not os.path.exists(CFG_PATH):
    print("未找到 config.json，请复制 config.example.json 为 config.json 并填写", file=sys.stderr)
    sys.exit(1)
CFG = json.load(open(CFG_PATH, encoding="utf-8"))
WORK_DIR = os.path.abspath(os.path.join(HERE, CFG.get("work_dir", "workspace")))   # 所有运行产物放这里
WHISPER_MODEL = os.path.join(HERE, CFG.get("whisper_model", "models/ggml-large-v3-turbo.bin"))   # 相对路径按仓库根目录解析
WHISPER_CLI = CFG.get("whisper_cli", "whisper-cli")   # whisper.cpp 可执行文件名或绝对路径
PUBLISHER = os.path.join(HERE, "发布.py")   # 一键发布脚本
PUNC = "。！？!?，,；;…"
GUIDE = "搜「{kw}」看全集"


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def episodes(src):
    """按文件名里的数字排序，取前 max_episodes 集。"""
    eps = []
    for f in os.listdir(src):
        m = re.search(r"\d+", f)
        if f.lower().endswith((".mp4", ".mov", ".mkv")) and m:
            eps.append(int(m.group()))
    return sorted(eps)[:CFG.get("max_episodes", 10)]


def duration(path):
    return float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                          "-of", "csv=p=0", path]).decode())


def transcribe(src, ep, work):
    """whisper 逐 token 时间戳 → 按标点切成短句 [(开始, 结束, 文本)]，结果缓存。"""
    cache = os.path.join(work, f"e{ep}.sents.json")
    if os.path.exists(cache):
        return json.load(open(cache, encoding="utf-8"))
    wav, js = os.path.join(work, f"e{ep}.wav"), os.path.join(work, f"e{ep}")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", find_ep(src, ep), "-ar", "16000", "-ac", "1", wav], check=True)
    subprocess.run([WHISPER_CLI, "-m", WHISPER_MODEL, "-l", "zh", "-f", wav, "-ojf", "-of", js,
                    "--prompt", "以下是普通话的句子，使用简体中文。"], check=True, capture_output=True)
    # token 可能把一个汉字的 UTF-8 字节拆开，用 surrogateescape 读回原始字节再拼
    d = json.loads(open(js + ".json", "rb").read().decode("utf-8", "surrogateescape"))
    sents = []
    for seg in d["transcription"]:
        buf, start, text = b"", None, ""
        for t in seg["tokens"]:
            if t["text"].startswith("[_"):
                continue
            if start is None:
                start = t["offsets"]["from"]
            buf += t["text"].encode("utf-8", "surrogateescape")
            try:
                piece = buf.decode("utf-8"); buf = b""
            except UnicodeDecodeError:
                continue
            text += piece
            if piece.strip()[-1:] in PUNC:
                sents.append([start / 1000, t["offsets"]["to"] / 1000, text.strip()]); start, text = None, ""
        if text.strip():
            sents.append([start / 1000, seg["offsets"]["to"] / 1000, text.strip()])
    sents = [s for s in sents if s[2].strip(PUNC + " ")]
    json.dump(sents, open(cache, "w", encoding="utf-8"), ensure_ascii=False)
    os.remove(wav)
    return sents


PLAN_VERSION = 6  # 6 = 1 条 5～7 分钟整合解说，开头先放原声高潮，解说约 55% + 原声对话约 45%；旧版分析结果会自动重新生成

BEAT_RULES = """beat 有两种：
1. 解说 beat：{{"say": "解说词", "from": "集-句号", "note": "批注（可省略）"}}
   - 配音念 say，画面从 from 那句开始播放、长度跟解说一样，原声压低当背景。
   - 画面要和解说内容对上：讲到谁、讲到什么事，from 就选那件事发生的台词位置。
   - say：第三人称讲故事 + 点评/吐槽/分析（如"说白了""这一招太狠了""注意这个细节"），口语化、有情绪、有观点，
     不要照抄台词。按每秒 5 字估算时长。
2. 原声 beat：{{"say": "", "from": "集-句号", "to": "集-句号", "note": "批注（可省略）"}}
   - 播放 from～to 的原片（含首尾，完整句），每段 4～15 秒，最好是一来一回的完整对话（2～6 句），
     让观众直接看到角色之间的冲突和情绪。
- note：在该 beat 开头弹在画面上的一句完整点评，10～17 字，点出细节、动机或伏笔
  （如"注意她的眼神，这时已经在算计了"），不要重复解说词。"""

COPY_RULES = """文案要求：
- title：视频顶部两行标题，每行 ≤12 字，第一行最抓人。
- cover_text：封面两行字，每行 ≤8 字。cover：封面取画面的句子编号（选画面冲突感强的那句）。
- post_title：发布标题，悬念式，≤30 字。caption：发布正文 1～2 句，只写剧情悬念/看点，不要写任何搜索引导（"搜xx看后续""去红果搜"之类，平台会限流）。tags：5 个话题，带 #。
- 解说、批注、正文、标题、封面、话题都不要出现"红果"，也不要出现剧名（观众会去搜原剧名，佣金算不到别名上）。
- 只写台词里真实发生的情节，不要编造。
- 结尾规则：最后一个 beat 必须是原声，停在高潮前一刻——最后一句是追问、威胁、命令或悬而未决的回答
  （如"来人！""当然知道。"），绝不能以结果/答案/事情已解决收尾。"""

HEAD = """你是短剧解说博主。下面是短剧《{title}》前 {n} 集的台词，每行格式：[集-句号] 开始秒 台词。
平台会把"只剪辑拼接原片"判为侵权/原创不足，所以要有你自己的讲述、观点和点评；
但观众最爱看的是角色之间的原声对话，解说负责串场和点评，不要什么都替角色说了。
"""

PROMPT = HEAD + """任务：为红果漫剧拉新推广，把这 {n} 集整合成 1 条完整的竖屏【解说视频】（5～7 分钟），
讲清前 {n} 集的主线（发快手/视频号/小红书/抖音），并写发布文案。

""" + BEAT_RULES + """

结构要求：
- 总时长 300～420 秒（按每秒 5 字估算解说），解说约占 55%、原声对话约占 45%。
- 节奏：解说交代背景/铺垫（20～60 字）→ 原声对话把这场戏演出来 → 解说点评一句，循环推进。
- 全片 30～45 个 beat，其中原声 beat 12～18 段；全片 8～12 个 note。
- 第 1 个 beat 必须是原声（say 为空）：全剧最高潮、最吸睛的 3～8 秒对话（冲突爆发、反转、暧昧拉扯最狠的那句），
  一打开视频就让人停下来；不要用解说开场。第 2 个 beat 再用一句解说接住悬念（如"这到底怎么回事？还得从头说起"），然后从头讲。
- 开头这段高潮原声不能和结尾那段原声重复。
- 之后按第 1 集到第 {n} 集的时间顺序讲完主线，交代人物关系和动机，点出每个爽点和反转，加入你的评价。
- 结尾停在第 {n} 集（或最后几集）的悬念上，引观众去看后续。

""" + COPY_RULES + """
{alias_rule}

只输出 JSON，不要任何其他文字：
{{"alias": "推荐别名", "alias_backup": ["备选1", "备选2", "…共 9 个"],
 "cut": {{"name": "四字主题", "title": ["第一行", "第二行"], "cover": "集-句号", "cover_text": ["主", "副"],
  "beats": [{{"say": "解说词", "from": "集-句号", "note": "批注"}}, {{"say": "", "from": "集-句号", "to": "集-句号"}}],
  "post_title": "", "caption": "", "tags": ["#短剧推荐"]}}}}

台词：
{lines}"""

ALIAS_GEN = """- 别名：4～5 个汉字，用剧里具体、口语化、好记的梗或台词（例："吃丹吃成饭"）。
  不能用剧名、人物名（含历史人物）、热门词；不能像书名（"仙尊救大秦"这类"称号+动词+地名"会被判与热门书籍相似而拒绝）。
  给 1 个推荐 + 9 个备选（共 10 个，互不相同，风格多样：台词梗、反差、口语短句都可以），平台撞名/相似时会依次轮换。"""
ALIAS_FIXED = "- 别名已确定为「{alias}」，alias 字段原样填它，alias_backup 填空数组。"


def ask_llm(prompt):
    req = urllib.request.Request(CFG["api_url"], method="POST", headers={
        "Authorization": f"Bearer {CFG['api_key']}", "Content-Type": "application/json"},
        data=json.dumps({"model": CFG["model"], "temperature": 0.7,
                         "messages": [{"role": "user", "content": prompt}]}).encode())
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        r = json.loads(opener.open(req, timeout=300).read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}：{e.read().decode(errors='ignore')[:200]}")
    u = r.get("usage", {})
    log(f"模型用量：输入 {u.get('prompt_tokens')} / 输出 {u.get('completion_tokens')} tokens")
    text = r["choices"][0]["message"]["content"]
    return json.loads(text[text.index("{"): text.rindex("}") + 1])


def to_beats(beats, sents, lens):
    """beat → clip：原声 [集, 开始秒, 结束秒]；解说 [集, 开始秒, None, 解说词]。
    原声首尾各留一点余量但不吃进相邻句；句号越界自动夹到合法范围。"""
    clips = []
    for bt in beats:
        say = (bt.get("say") or "").strip()
        note = (bt.get("note") or "").strip()
        try:
            ea, ia = map(int, bt["from"].split("-"))
            eb, ib = map(int, (bt.get("to") or bt["from"]).split("-"))
        except (KeyError, ValueError):
            continue
        if ea not in sents or not sents[ea]:
            continue
        ss, n = sents[ea], len(sents[ea])
        ia = max(1, min(ia, n))
        if say:
            clips.append([ea, round(max(0, ss[ia - 1][0] - 0.1), 2), None, say] + ([note] if note else []))
            continue
        if eb != ea:
            ib = ia
        ib = max(1, min(ib, n))
        if ia > ib:
            ia, ib = ib, ia
        st, en = ss[ia - 1][0], ss[ib - 1][1]
        prev_end = ss[ia - 2][1] if ia > 1 else 0
        next_start = ss[ib][0] if ib < n else lens[ea]
        st = max(prev_end, st - 0.15)
        en = min(next_start - 0.05, en + 0.25, lens[ea])
        if en - st > 0.8:
            clips.append([ea, round(st, 2), round(en, 2)] + (["", note] if note else []))
    return clips


MAX_SECS = 450   # 正片上限（不含结尾引流），超了从中间删片段，保留钩子和结尾
MIN_SECS = 240   # 估算低于 4 分钟就让模型重写一次
MAX_NARR = 0.68  # 解说占比超过这个就让模型重写一次（目标约 55%，原声对话约 45%）
TOLERANCE = 3  # 超出不到 3 秒不删，免得为零点几秒删掉一整段好内容


def clip_len(c):
    return len(c[3]) / 5.0 if c[2] is None else c[2] - c[1]   # 解说按每秒 5 字估算


def cap_length(clips, max_secs=MAX_SECS):
    """超时就删中间片段：每次删长度最接近超出量的那段，保留钩子和结尾。"""
    total = lambda: sum(clip_len(c) for c in clips)
    while len(clips) > 2 and total() > max_secs + TOLERANCE:
        over = total() - max_secs
        clips.remove(min(clips[1:-1], key=lambda c: abs(clip_len(c) - over)))
    return clips


def choose_alias(plan, out):
    """先把 AI 的别名候选给用户，等用户提交审核后输入最终别名，再出片。"""
    cands = [plan.get("alias")] + list(plan.get("alias_backup") or [])
    cands = [c for c in dict.fromkeys(cands) if c]
    open(os.path.join(out, "别名候选.txt"), "w", encoding="utf-8").write(
        "\n".join(f"{i}. {c}" for i, c in enumerate(cands, 1)) + "\n\n去番茄达人中心提交其中一个（或你自己起的），"
        "然后回到终端输入；也可以关掉窗口，审核通过后再双击运行，填上别名即可（不会重新分析）。\n")
    print("\n" + "=" * 40 + "\nAI 起的别名候选：")
    for i, c in enumerate(cands, 1):
        print(f"  {i}. {c}")
    print("=" * 40)
    while True:
        try:
            s = input("输入序号选一个，或直接输入你提交的别名，回车开始出片：").strip()
        except EOFError:
            sys.exit(f"没有输入别名，已停止。候选见 {out}/别名候选.txt")
        if s.isdigit() and 1 <= int(s) <= len(cands):
            return cands[int(s) - 1]
        if s:
            return s


SEARCH_HINT = re.compile(r"[^。！？!?\n]*(?:搜索?|搜一搜)\s*[「『“\"][^」』”\"]*[」』”\"][^。！？!?\n]*[。！？!?]?")


def strip_search(text):
    """去掉文案里的「搜xx看后续」这类引导（站外导流会被限流），保留其余内容。"""
    return SEARCH_HINT.sub("", text or "").strip()


def apply_alias(plan, alias):
    """把文案里 AI 用的别名统一换成最终别名。"""
    olds = [o for o in (plan.get("alias"), "别名") if o]   # AI 用的别名，或它照抄的占位词
    for c in [plan["cut"]]:
        for k in ("post_title", "caption"):
            for o in olds:
                c[k] = (c.get(k) or "").replace(f"「{o}」", f"「{alias}」")
    plan["pinned_comment"] = f"全集在红果漫剧，打开搜「{alias}」就能看～"
    plan["alias"] = alias


def call_llm(prompt, required=True):
    """失败自动重试 3 次（间隔 10/20/30 秒，接口偶尔限流）；required=False 时失败返回 None。"""
    for attempt in range(4):
        try:
            return ask_llm(prompt)
        except Exception as e:
            log(f"  第 {attempt + 1} 次失败：{e}")
            if attempt < 3:
                time.sleep(10 * (attempt + 1))
    if required:
        sys.exit("大模型调用失败，检查 config.json 里的接口和 key")
    return None


def main(src, title, alias="", publish=False, plan_only=False):
    approved = bool(alias)   # 启动时就填了别名 = 已审核通过，出片后才能直接发布
    src = os.path.abspath(src)
    os.makedirs(WORK_DIR, exist_ok=True)
    out = os.path.join(WORK_DIR, f"{title}_推广")
    work = os.path.join(out, "分析"); os.makedirs(work, exist_ok=True)

    eps = episodes(src)
    if not eps:
        sys.exit("文件夹里没找到视频（文件名需带集数，如 第1集.mp4）")
    log(f"共 {len(eps)} 集，开始识别台词（本地，不耗 token）")
    sents, lens = {}, {}
    for ep in eps:
        sents[ep] = transcribe(src, ep, work); lens[ep] = duration(find_ep(src, ep))
        log(f"  第{ep}集：{len(sents[ep])} 句")

    plan_path = os.path.join(work, "plan.json")
    save = lambda: json.dump(plan, open(plan_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    lines = "\n".join(f"[{ep}-{i}] {s[0]:.1f} {s[2]}" for ep in eps for i, s in enumerate(sents[ep], 1))
    if os.path.exists(plan_path) and json.load(open(plan_path, encoding="utf-8")).get("_v") == PLAN_VERSION:
        # 已分析过（比如上次停在选别名那步）：直接复用，片段不变，也不再耗 token
        plan = json.load(open(plan_path, encoding="utf-8"))
        log("使用上次的分析结果（不调用模型；想重新分析就删掉 分析/plan.json）")
    else:
        plan = {"_v": PLAN_VERSION}
    if not plan.get("cut"):
        rule = ALIAS_FIXED.format(alias=alias) if alias else ALIAS_GEN
        prompt = PROMPT.format(title=title, n=len(eps), alias_rule=rule, lines=lines)
        for attempt in range(2):
            log("调用大模型写解说、选片段、写文案（只发台词文本）")
            res = call_llm(prompt)
            cl = to_beats((res.get("cut") or {}).get("beats") or [], sents, lens)
            secs = sum(clip_len(x) for x in cl)
            narr = sum(clip_len(x) for x in cl if x[2] is None) / max(secs, 1)
            hook_ok = bool(cl) and cl[0][2] is not None   # 开头必须是原声高潮，不能直接解说
            if secs >= MIN_SECS and narr <= MAX_NARR and hook_ok:
                break
            log(f"  不合要求（约 {secs:.0f} 秒，解说占 {narr:.0%}，开头{'是' if hook_ok else '不是'}原声），重新生成一次")
            prompt += (f"\n\n注意：上一版约 {secs:.0f} 秒、解说占 {narr:.0%}、开头{'是' if hook_ok else '不是'}原声。"
                       f"必须 300～420 秒，解说约 55%、原声对话约 45%（原声 beat 12～18 段，每段 4～15 秒的完整对话），"
                       f"第 1 个 beat 必须是 3～8 秒的高潮原声。")
        plan.update(res)
        save()

    if plan_only:   # 自动流程用：只要 AI 分析和别名候选（存在 分析/plan.json），申请到别名后再带别名重跑出片
        log(f"分析完成，别名候选：{[plan.get('alias')] + list(plan.get('alias_backup') or [])}")
        return plan
    if not alias:
        alias = choose_alias(plan, out)
    apply_alias(plan, alias)

    c = plan["cut"]
    clips = cap_length(to_beats(c.get("beats") or [], sents, lens))
    if not clips:
        sys.exit("模型给的片段都无效，删掉 分析/plan.json 重新运行")
    ce, ci = map(int, c["cover"].split("-"))
    cs = sents.get(ce, [[0, 1]])[max(0, min(ci, len(sents.get(ce, [0]))) - 1)]
    name = re.sub(r'[\\/:*?"<>|]', "", c.get("name") or "解说")
    cut = {"name": name, "title": c["title"][:2], "cover": [ce, round((cs[0] + cs[1]) / 2, 2)],
           "cover_text": c["cover_text"][:2], "clips": clips}
    cfg = {"keyword": plan["alias"], "src": src, "tts_voice": CFG.get("tts_voice"), "cuts": [cut]}
    secs = sum(clip_len(x) for x in clips)
    narr = sum(clip_len(x) for x in clips if x[2] is None)
    log(f"  共 {len(clips)} 段，约 {secs / 60:.1f} 分钟，解说占 {narr / max(secs, 1):.0%}")
    json.dump(cfg, open(os.path.join(out, "cuts.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    log(f"剪辑 {name}（本地，约需 {secs / 60 * 1.3:.0f} 分钟）")
    build(cfg, out, cut, "", GUIDE)   # 输出到 成片/
    log("生成封面")
    make_covers(cfg, out)

    kw = plan["alias"]
    doc = [f"别名：{kw}",
           "别名审核通过、并在红果漫剧 APP 里能搜出本剧后再发布；发布后 7 天内回填发文链接。",
           f"置顶评论：{plan['pinned_comment']}", "",
           f"成片：成片/{name}.mp4",
           f"封面：竖 封面/{name}_3x4.jpg / 横 封面/{name}_4x3.jpg / 全屏 封面/{name}_9x16.jpg",
           f"标题：{c.get('post_title', '')}", f"文案：{c.get('caption', '')}",
           f"话题：{' '.join(c.get('tags') or [])}", ""]
    open(os.path.join(out, "发布文案.txt"), "w", encoding="utf-8").write("\n".join(doc))
    json.dump({   # 给 发布.py 用：抖音、快手、视频号同一份标题/文案/话题/封面
        "video": f"成片/{name}.mp4", "title": c.get("post_title", ""), "desc": strip_search(c.get("caption", "")),
        "tags": [t.lstrip("#").strip() for t in c.get("tags") or [] if t.strip("# ")],
        "cover_3x4": f"封面/{name}_3x4.jpg", "cover_4x3": f"封面/{name}_4x3.jpg", "cover_9x16": f"封面/{name}_9x16.jpg",
    }, open(os.path.join(out, "publish.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    log(f"全部完成：{out}")
    if os.environ.get("NO_OPEN") is None:
        subprocess.run(["open", out])
    if publish and approved:
        log("自动发布到 抖音、快手、视频号")
        subprocess.run([sys.executable, PUBLISHER, out])
    elif publish:
        log("别名刚提交还没审核通过，先不发布；审核通过后运行 发布.py 选这个文件夹发布")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) < 2:
        sys.exit(__doc__)
    main(args[0], args[1], args[2].strip() if len(args) > 2 else "", publish="--publish" in sys.argv,
         plan_only="--plan-only" in sys.argv)
