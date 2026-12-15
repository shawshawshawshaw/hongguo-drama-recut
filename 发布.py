#!/usr/bin/env python3
"""视频一键发布：抖音 / 快手 / 视频号。三个平台用同一份标题、文案、话题、封面，默认立即发布。
用 Playwright 控制本机 Chrome 按固定步骤填表（不经过 AI，速度只看上传网速），三个平台并行。
登录状态保存在与本脚本同目录的 浏览器数据/（专用的 Chrome 资料夹，和你平时用的 Chrome 互不影响）。

用法：
  python3 发布.py login [抖音 快手 视频号 番茄]          打开平台后台扫码登录（不写 = 三个发布平台；番茄=番茄达人中心，红果推广用）
  python3 发布.py import                               从你平时用的 Chrome 导入视频号的登录状态（不用扫码；过期了再导一次）
                                                       抖音、快手不能导入（会话绑定设备，会被风控作废），用 login 抖音 快手 扫码
  python3 发布.py status                               查看各平台登录状态
  python3 发布.py link <输出目录>                      给已发布成功的快手/视频号作品补取链接（写进 发布记录/记录.json）
  python3 发布.py fixcover <输出目录>                  已发布的视频号作品换回我们做的 3:4 封面（修改描述和封面）
  python3 发布.py <输出/片名 文件夹> [抖音 快手 视频号]   发布（不写平台 = 三个都发）
      --dry        只填表、不点发布（检查用，填完截图）
      --headless   不显示浏览器窗口
      --force      已发布成功过的平台也再发一次（默认跳过，防止重复发）
发布记录和截图在 <输出目录>/发布记录/
"""
import asyncio, json, os, random, re, subprocess, sys, time

from playwright.async_api import async_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
PROFILE = os.path.join(HERE, "浏览器数据")
URLS = {"抖音": "https://creator.douyin.com/creator-micro/content/upload",
        "快手": "https://cp.kuaishou.com/article/publish/video",
        "视频号": "https://channels.weixin.qq.com/platform"}
SITES = dict(URLS, 番茄="https://kol.fanqieopen.com/page/content?tab_type=16&top_tab_genre=-1")   # 可登录的站点（番茄达人中心给红果推广用）
WX_ORIGINAL = True   # 视频号勾选「声明原创」（勾选后会弹「原创权益」：同意须知 → 声明原创）
AI_LABEL = True   # 成片用了 AI 配音和 AI 写的解说，按平台规定标注"AI 生成内容"
UPLOAD_TIMEOUT = 1200   # 视频上传最长等多久（秒）
KS_MAX_TAGS = 4         # 快手话题上限（超了报"话题标签数量超过上限：4"）


class NotLoggedIn(Exception):
    pass


def load_post(out):
    """读 publish.json（新版生成器输出）；老输出没有就从 发布文案.txt 解析。"""
    pj = os.path.join(out, "publish.json")
    if os.path.exists(pj):
        p = json.load(open(pj, encoding="utf-8"))
    else:
        txt = os.path.join(out, "发布文案.txt")
        vids = sorted(f for f in os.listdir(os.path.join(out, "成片")) if f.endswith(".mp4")) \
            if os.path.isdir(os.path.join(out, "成片")) else []
        if not os.path.exists(txt) or not vids:
            sys.exit(f"这个文件夹还没出片（没有 成片/ 或 发布文案.txt）：{out}")
        if len(vids) > 1:   # 老版本一个文件夹好几条成片，分不清文案对应哪条，宁可不发也不发错
            sys.exit(f"这个文件夹有 {len(vids)} 条成片（老版本输出），分不清文案对应哪条，"
                     f"请重新运行生成器出片（会生成 publish.json）后再发布：{out}")
        kv = {}
        for line in open(txt, encoding="utf-8"):
            k, _, v = line.partition("：")
            kv[k.strip()] = v.strip()
        vid = vids[0]
        name = vid[:-4]
        p = {"video": f"成片/{vid}", "title": kv.get("标题", ""), "desc": kv.get("文案", ""),
             "tags": [t.lstrip("#") for t in kv.get("话题", "").split() if t.strip("#")],
             "cover_3x4": f"封面/{name}_3x4.jpg", "cover_4x3": f"封面/{name}_4x3.jpg",
             "cover_9x16": f"封面/{name}_9x16.jpg"}
    p["desc"] = strip_search(p.get("desc", ""))   # 描述里不放「搜xx看后续」（站外导流会被限流）
    for k in ("video", "cover_3x4", "cover_4x3", "cover_9x16"):
        p[k] = os.path.join(out, p[k])
        if not os.path.exists(p[k]):
            if k == "video":
                sys.exit(f"找不到成片：{p[k]}")
            p[k] = None
    return p


SEARCH_HINT = re.compile(r"[^。！？!?\n]*(?:搜索?|搜一搜)\s*[「『“\"][^」』”\"]*[」』”\"][^。！？!?\n]*[。！？!?]?")


def strip_search(text):
    """去掉文案里的「搜「xx」看后续」这类引导句，其余保留。"""
    return SEARCH_HINT.sub("", text or "").strip()


def short_title(text, limit=16):
    """视频号短标题：6～16 字，只能有中英文、数字和 《》“”:+?%° 这几个符号。
    按标点分句、整句整句往里放（不把词切断），放不下为止；第一句就超 16 字才硬截。"""
    clean = lambda x: re.sub(r"[^\w\u4e00-\u9fff《》“”:+?%°]", "", x.replace("？", "?").replace("：", ":")).replace("_", "")
    out = ""
    for part in re.split(r"[，,。！!？?；;、\s…—~]+", text):
        part = clean(part)
        if not part:
            continue
        if len(out) + len(part) > limit:
            break
        out += part
    out = out or clean(text)[:limit]
    return (out + "好片推荐值得一看")[:limit] if len(out) < 6 else out


async def wait_until(check, timeout, what):
    """每秒检查一次 check()，为真就返回；超时报错。"""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if await check():
                return
        except Exception:
            pass
        await asyncio.sleep(1)
    raise TimeoutError(f"等待{what}超时（{timeout} 秒）")


# 每个平台：未登录时页面上会出现的东西 / 已登录能上传时会出现的东西（没登录时网址常常不变，只能看页面）
LOGIN_MARKS = {"抖音": ("text=扫码登录", "input[type=file]"),
               "快手": ("text=立即登录", "input[type=file], button[class^='_upload-btn']"),
               "视频号": ("iframe[src*='login'], text=微信扫码登录", "button.weui-desktop-btn:has-text('发表视频')"),
               "番茄": ("text=登录 / 注册", "text=申词记录")}


EXPIRED = "text=/登[录陆]失效|请重新登[录陆]/"   # 页面提示登录失效（会话被平台作废）


async def check_login(page, plat, timeout=30):
    """打开发布页后等页面渲染：先出现登录框就是没登录，出现上传入口就是已登录。"""
    bad, ok = LOGIN_MARKS[plat]
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if "login" in page.url or "passport" in page.url or await visible(page.locator(bad)):
            raise NotLoggedIn
        if await page.locator(ok).count():
            return
        await asyncio.sleep(1)
    raise RuntimeError("发布页加载超时（网络慢或平台改版）")


async def goto(page, url):
    """打开页面：只等开始加载（后面会轮询页面元素），网络抖动失败就再试一次。"""
    for i in range(2):
        try:
            await page.goto(url, wait_until="commit", timeout=60000)
            return
        except Exception:
            if i:
                raise
            await asyncio.sleep(3)


async def visible(loc):
    try:
        return await loc.count() > 0 and await loc.first.is_visible()
    except Exception:
        return False


async def human_click(page, loc):
    """真实鼠标点击元素中心：抖音一些自定义组件不认程序化 click。"""
    loc = loc.first
    try:
        await loc.scroll_into_view_if_needed(timeout=3000)
        box = await loc.bounding_box()
    except Exception:
        box = None
    if not box:
        await loc.click(timeout=5000, force=True)
        return
    await page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)


async def type_tags(page, tags, gap=1.2):
    """在已聚焦的编辑框里逐个输入 #话题，空格确认（平台会弹话题联想，等一下再继续）。节奏带一点随机。"""
    for t in tags:
        await page.keyboard.type(f"#{t}", delay=random.randint(40, 110))
        await asyncio.sleep(gap + random.random() * 0.8)
        await page.keyboard.press("Space")
        await asyncio.sleep(0.3 + random.random() * 0.4)


# ---------------------------------------------------------------- 抖音

async def douyin(page, post, log, dry):
    await goto(page, URLS["抖音"])
    await check_login(page, "抖音")
    await page.locator("input[type=file]").first.set_input_files(post["video"])
    log("开始上传视频")
    await page.wait_for_url(re.compile(r"/content/(post/video|publish)"), timeout=120000)
    await page.wait_for_timeout(2000)

    title = page.locator('input[placeholder*="作品标题"]').first
    await title.wait_for(timeout=30000)
    await title.fill(post["title"][:30])
    await page.locator('div.zone-container[contenteditable="true"]').first.click()
    await page.keyboard.type(post["desc"], delay=random.randint(25, 70))
    await page.keyboard.type(" ")
    await type_tags(page, post["tags"])
    await page.keyboard.press("Escape")
    log("标题、文案、话题已填")

    await wait_until(lambda: page.locator('[class^="long-card"] div:has-text("重新上传")').count(),
                     UPLOAD_TIMEOUT, "抖音视频上传")
    log("视频上传完成")
    await clear_douyin_overlays(page)
    if AI_LABEL:
        await optional(log, "AI 内容声明", douyin_declare(page))
    if post["cover_3x4"]:
        await optional(log, "封面", douyin_cover(page, post["cover_3x4"], post["cover_4x3"]))

    if dry:
        return
    created = {}   # 抖音发布接口（url 含 aweme/create）的返回：status_code 0 = 成功，否则 status_msg 是原因

    async def on_resp(r):
        if "aweme/create" in r.url:
            try:
                created.update(await r.json())
            except Exception:
                pass
    page.on("response", on_resp)
    for _ in range(15):
        if created and created.get("status_code") not in (0, None):
            raise RuntimeError(f"抖音拒绝发布：{created.get('status_msg') or created}")
        if await visible(page.get_by_text("接收短信验证码")):
            await douyin_sms(page, log)
        await clear_douyin_overlays(page)
        btn = page.get_by_role("button", name="发布", exact=True)
        if await btn.count():
            await btn.first.click(force=True)
        try:
            await page.wait_for_url("**/content/manage**", timeout=4000)
            await douyin_verify(page, post, log)
            return
        except PublishNotLanded:
            raise
        except Exception:
            if await visible(page.get_by_text("请设置封面后再发布")):   # 自定义封面没设上：用推荐封面兜底
                await page.locator('[class^="recommendCover-"]').first.click()
                await page.wait_for_timeout(1000)
                if await visible(page.get_by_role("button", name="确定")):
                    await page.get_by_role("button", name="确定").first.click()
    raise RuntimeError("点了发布但没跳到作品管理页（可能需要短信验证或有必填项）")


class PublishNotLanded(RuntimeError):
    pass


async def douyin_verify(page, post, log):
    """跳到作品管理页不等于发出去了（2026-10-10：提示发布成功后会话被风控作废，作品并没有）。
    要在作品列表里真看到这条标题才算成功。"""
    key = re.sub(r"\s", "", post["title"])[:10]
    for i in range(3):
        try:
            await wait_until(lambda: page.get_by_text(key).count(), 20, "作品出现在作品列表")
            log("已在作品列表里确认")
            return
        except TimeoutError:
            if await visible(page.locator(EXPIRED)):
                raise PublishNotLanded("发布后登录被抖音作废，作品没发出去：先 python3 发布.py login 抖音 重新扫码")
            if i < 2:
                await page.reload(wait_until="commit")
    raise PublishNotLanded("作品列表里没找到这条视频，可能没发出去，请到抖音后台确认")


async def ask_user(prompt):
    """弹一个系统对话框让你输入（比如短信验证码），5 分钟没填就算放弃。"""
    script = ('tell application "System Events"\nactivate\n'   # 让对话框弹到最前面，不被浏览器挡住
              f'set r to text returned of (display dialog "{prompt}" default answer "" with title "视频一键发布" '
              f'buttons {{"取消", "确定"}} default button "确定" giving up after 300)\nend tell\nreturn r')
    r = await asyncio.to_thread(subprocess.run, ["osascript", "-e", script], capture_output=True, text=True)
    return r.stdout.strip()


async def douyin_sms(page, log):
    """抖音换设备发布会要短信验证：点获取验证码 → 弹框让你输入 → 填入并验证。验证过一次这台"设备"一般就不再要。"""
    log("抖音要求短信验证，已点「获取验证码」，请在弹出的对话框里输入手机收到的验证码")
    await page.get_by_text("获取验证码", exact=True).first.click()
    code = await ask_user("抖音发布需要短信验证：请输入手机收到的验证码")
    if not code:
        raise RuntimeError("没有输入抖音短信验证码")
    await page.locator('input[placeholder*="验证码"]').first.fill(code)
    await page.get_by_role("button", name="验证", exact=True).first.click()
    await page.wait_for_timeout(2500)
    if await visible(page.get_by_text("接收短信验证码")):
        raise RuntimeError("抖音短信验证没通过（验证码错误或过期）")
    log("短信验证通过")


async def clear_douyin_overlays(page):
    """去掉新手引导、功能提示（我知道了）、话题联想等会挡住点击的浮层。"""
    b = page.get_by_role("button", name="我知道了")
    if await visible(b):
        await b.first.click()
    await page.evaluate("""() => document.querySelectorAll(
        '.shepherd-element,.shepherd-modal-overlay-container,[class*="mention-wrapper"]').forEach(e => e.remove())""")


async def douyin_declare(page):
    for t in ["请选择自主声明", "添加自主声明", "自主声明", "作品声明"]:
        entry = page.get_by_text(t).first
        if await entry.count():
            await human_click(page, entry)
            break
    dialog = page.locator(".semi-modal-content").filter(has_text="声明").first
    await dialog.wait_for(state="visible", timeout=6000)
    await dialog.locator("label.semi-radio").filter(has_text="内容由AI生成").first.click(timeout=5000)
    await dialog.get_by_role("button", name="确定").first.click(timeout=5000)
    await dialog.wait_for(state="hidden", timeout=6000)


async def douyin_cover(page, img, img_h=None):
    """封面弹窗：竖封面传 3:4，切到「设置横封面」传 4:3，点完成。"""
    modal = page.locator("div.dy-creator-content-modal").first
    area = page.locator('[class*="cover-"]').filter(has=page.locator("img")).first
    for _ in range(4):   # hover 出「选择封面/编辑封面」再点，点了没开就重试
        try:
            await area.hover(force=True, timeout=3000)
        except Exception:
            pass
        await page.wait_for_timeout(500)
        trig = area
        for t in ["选择封面", "编辑封面", "设置封面"]:
            if await visible(page.get_by_text(t, exact=True)):
                trig = page.get_by_text(t, exact=True)
                break
        await human_click(page, trig)
        try:
            await modal.wait_for(state="visible", timeout=4000)
            break
        except Exception:
            continue
    await modal.wait_for(state="visible", timeout=2000)

    async def upload(tab, path):
        await modal.get_by_text(tab, exact=True).first.click(timeout=3000)
        await page.wait_for_timeout(1000)
        up = modal.locator('.semi-upload:has(.semi-upload-drag-area-main-text) input.semi-upload-hidden-input').first
        if not await up.count():
            up = modal.locator("input.semi-upload-hidden-input").last
        await up.set_input_files(path)
        await page.wait_for_timeout(3000)
    await upload("设置竖封面", img)
    if img_h:
        await upload("设置横封面", img_h)
    done = modal.get_by_role("button", name="完成", exact=True).first
    await wait_until(lambda: done_enabled(done), 20, "封面处理")
    for _ in range(4):
        await human_click(page, done)
        await page.wait_for_timeout(1500)
        for c in ["暂不设置", "确定", "确认", "仍要完成"]:   # 「设置横封面获更多流量」之类的二次弹窗
            b = page.get_by_role("button", name=c, exact=True)
            if await visible(b):
                await b.first.click()
                await page.wait_for_timeout(1000)
                break
        if not await modal.count() or not await modal.is_visible():
            return
    raise RuntimeError("封面弹窗关不掉")


async def done_enabled(btn):
    return await btn.count() and "disabled" not in (await btn.get_attribute("class") or "")


# ---------------------------------------------------------------- 快手

async def kuaishou(page, post, log, dry):
    await goto(page, URLS["快手"])
    await check_login(page, "快手")
    inp = page.locator("input[type=file]").first
    if await inp.count():
        await inp.set_input_files(post["video"])
    else:
        async with page.expect_file_chooser() as fc:
            await page.locator("button[class^='_upload-btn']").first.click()
        await (await fc.value).set_files(post["video"])
    log("开始上传视频")
    await page.wait_for_timeout(3000)
    await close_ks_guides(page)

    editor = None
    label = page.get_by_text("描述").first
    for make in (lambda: label.locator("xpath=following::div[@contenteditable='true'][1]"),
                 lambda: page.locator("div[contenteditable='true']")):
        cand = make().first
        try:
            await cand.wait_for(state="visible", timeout=15000)
            editor = cand
            break
        except Exception:
            continue
    if editor is None:
        raise RuntimeError("找不到快手描述输入框")
    await close_ks_guides(page)
    await editor.click(force=True)
    await page.keyboard.type(f"{post['title']}\n{post['desc']} ", delay=random.randint(25, 70))   # 快手没有单独的标题栏，标题写在描述第一行
    await type_tags(page, post["tags"][:KS_MAX_TAGS], gap=1.5)   # 快手最多 4 个话题，超了发布接口直接拒绝
    log("标题、文案、话题已填")

    await wait_until(lambda: no_text(page, "上传中"), UPLOAD_TIMEOUT, "快手视频上传")
    log("视频上传完成")
    if post["cover_3x4"]:
        await optional(log, "封面", ks_cover(page, post["cover_3x4"]))
    if AI_LABEL:
        await optional(log, "AI 内容声明", ks_declare(page))

    if dry:
        return
    submit = {}   # 发布接口 /video/pc/submit 的返回：result=1 成功，否则 message 是失败原因

    async def on_resp(r):
        if "/video/pc/submit" in r.url:
            try:
                submit.update(await r.json())
            except Exception:
                pass
    page.on("response", on_resp)
    for _ in range(5):
        await close_ks_guides(page)
        await ks_confirm(page)
        await page.locator("div[class*=_button-primary]:has-text('发布')").first.click()
        for _ in range(20):
            await page.wait_for_timeout(1000)
            await ks_confirm(page)
            if "manage" in page.url or submit.get("result") == 1:
                return
            if submit and submit.get("result") != 1:
                raise RuntimeError(f"快手拒绝发布：{submit.get('message')}")
    raise RuntimeError("点了发布但快手没有响应")


async def no_text(page, text):
    await asyncio.sleep(0)
    return not await page.get_by_text(text).count()


async def close_ks_guides(page):
    """关掉新手引导：「我知道了」类按钮、分步引导（1/4 下一步…）、Joyride 遮罩。"""
    for t in ["我知道了", "跳过", "知道了"]:
        b = page.get_by_role("button", name=t)
        if await visible(b):
            await b.first.click()
    for _ in range(6):   # 分步引导一直点「下一步/完成」直到消失
        b = page.locator("button:visible").filter(has_text=re.compile(r"^(下一步|完成|我知道了)$"))
        if not await b.count():
            break
        await b.first.click()
        await page.wait_for_timeout(400)
    await page.evaluate("document.getElementById('react-joyride-portal')?.remove()")


async def ks_confirm(page):
    m = page.locator("div.ant-modal-confirm-centered:visible button.ant-btn-primary:visible")
    if await m.count():
        await m.first.click()


async def ks_cover(page, img):
    await close_ks_guides(page)
    await page.locator("div[class*=cover-full-editor]").first.click(force=True)   # 默认封面图上的「封面设置」
    modal = page.locator(".ant-modal:visible").filter(has_text="上传封面").first
    await modal.wait_for(state="visible", timeout=15000)
    await modal.get_by_text("上传封面", exact=True).first.click()
    await page.wait_for_timeout(800)
    await modal.locator("input[type=file]").first.set_input_files(img)
    await page.wait_for_timeout(2500)
    await modal.get_by_role("button", name="确认").first.click()
    await modal.wait_for(state="hidden", timeout=20000)


async def ks_declare(page):
    """作者声明下拉 → 内容为AI生成。"""
    await close_ks_guides(page)
    sel = page.locator("label:has-text('作者声明')").locator("xpath=..").locator(".ant-select").first
    await sel.click(force=True)
    await page.locator(".ant-select-item-option:visible").filter(has_text="内容为AI生成").first.click(timeout=5000)
    await page.keyboard.press("Escape")


# ---------------------------------------------------------------- 视频号

async def shipinhao(page, post, log, dry):
    await goto(page, URLS["视频号"])
    await check_login(page, "视频号")
    entry = page.locator("button.weui-desktop-btn", has_text="发表视频").first
    await entry.wait_for(state="visible", timeout=30000)
    await entry.click()

    fr = None   # 发表表单可能在 iframe 里：找到文件框所在的 frame，后面都在它里面操作

    async def find_input():
        nonlocal fr
        for f in page.frames:
            if await f.locator("input[type=file]").count():
                fr = f
                return True
        return False
    await wait_until(find_input, 60, "视频号发表页")
    # 记录进行中的上传请求：「发表」按钮变亮时视频其实还没传完（大文件差几秒），
    # 这时设封面、点发表，封面会被视频号默认截帧顶掉——必须等上传请求都结束
    pending = set()
    is_up = lambda r: "video.qq.com" in r.url and "upload" in r.url.lower()
    page.on("request", lambda r: pending.add(r) if is_up(r) else None)
    page.on("requestfinished", lambda r: pending.discard(r))
    page.on("requestfailed", lambda r: pending.discard(r))

    async def uploads_quiet(sec=4, timeout=UPLOAD_TIMEOUT):
        """上传请求连续 sec 秒都没有了才算传完。"""
        quiet, end = None, time.monotonic() + timeout
        while time.monotonic() < end:
            if pending:
                quiet = None
            elif quiet is None:
                quiet = time.monotonic()
            elif time.monotonic() - quiet >= sec:
                return
            await asyncio.sleep(0.5)
        raise TimeoutError("视频号上传一直没结束")
    await fr.locator("input[type=file]").first.set_input_files(post["video"])
    log("开始上传视频")

    ed = fr.locator("div.input-editor").first
    await ed.wait_for(state="visible", timeout=60000)
    for _ in range(4):   # 偶尔弹「切换视频号」挡住，关掉再点
        try:
            await ed.click(timeout=5000)
            break
        except Exception:
            await dismiss_wx_dialogs(fr)
    await page.keyboard.type(f"{post['title']}\n{post['desc']} ", delay=random.randint(25, 70))
    await type_tags(page, post["tags"])
    log("标题、文案、话题已填（短标题最后填）")
    if AI_LABEL:
        await optional(log, "AI 内容标注", wx_declare(fr))
    if WX_ORIGINAL:
        await optional(log, "声明原创", wx_original(page, fr))

    pub = fr.locator('div.form-btns button:has-text("发表")').first

    async def uploaded():
        return await pub.count() and not await pub.is_disabled() and \
            "disabled" not in (await pub.get_attribute("class") or "")
    await wait_until(uploaded, UPLOAD_TIMEOUT, "视频号视频上传")
    await uploads_quiet()
    log("视频上传完成（上传请求都已结束）")
    if post["cover_4x3"] and await fr.locator("div.horizontal-cover-wrap").count():   # 视频号现在多数只有 3:4 封面，有横版入口才设
        await optional(log, "4:3 封面", wx_cover(page, fr, post["cover_4x3"], ["div.horizontal-cover-wrap"]), 150)
    if post["cover_3x4"]:
        await optional(log, "3:4 封面", wx_cover(page, fr, post["cover_3x4"], ["div.vertical-cover-wrap",
                                                                                'div[class*="cover-wrap"]:has-text("3:4")']), 150)

    await wx_short_title(page, fr, short_title(post["title"]), log)   # 放最后填，免得被后面的操作带改
    await uploads_quiet()   # 封面图也是上传上去的，等它传完再发表，不然封面会变成视频截帧
    if WX_ORIGINAL:   # 发表前再确认一次原创还勾着（之前有一条发出去没带原创标记）
        box = fr.locator("label.ant-checkbox-wrapper", has_text="声明后，作品将展示原创标记").first
        if await box.count() and "checked" not in (await box.get_attribute("class") or ""):
            log("原创没勾上，重新勾")
            await optional(log, "声明原创", wx_original(page, fr))
    if dry:
        return
    for _ in range(10):
        await dismiss_wx_dialogs(fr)
        await pub.click(timeout=5000)
        for _ in range(8):
            await page.wait_for_timeout(1000)
            if "/post/create" not in page.url or not await pub.count():
                return
    raise RuntimeError("点了发表但页面没变化")


async def dismiss_wx_dialogs(fr):
    for sel in ['.changeAccount-dialog button:has-text("取消")', ".changeAccount-dialog .weui-desktop-dialog__close-btn"]:
        b = fr.locator(sel)
        if await visible(b):
            await b.first.click()


async def wx_short_title(page, fr, text, log):
    """短标题：最多 16 个字（超了平台标红「标题超过16字限制」、不让发）。清空后逐字输入，读回核对；
    对不上或平台仍报超长就缩一个字重来，3 次都不行就报错不发。"""
    st = fr.locator('input[placeholder*="短标题"]').first
    if not await st.count():
        log("没找到短标题输入框，跳过")
        return
    text = text[:16]
    for _ in range(3):
        await st.click()
        await page.keyboard.press("Meta+A")
        await page.keyboard.press("Backspace")
        await st.fill("")
        await st.type(text, delay=60)
        await page.wait_for_timeout(800)
        val = await st.input_value()
        too_long = await visible(fr.get_by_text("超过16字", exact=False))
        if val == text and len(val) <= 16 and not too_long:
            log(f"短标题已填：{val}（{len(val)} 字）")
            return
        log(f"短标题不对（框里是「{val}」{len(val)} 字{'，平台报超长' if too_long else ''}），重填")
        text = text[:max(6, min(len(text), 16) - (1 if too_long else 0))]
    raise RuntimeError(f"短标题填不对（要的是「{text}」，框里是「{await st.input_value()}」），没有发表")


async def wx_original(page, fr):
    """声明原创：勾「声明后，作品将展示原创标记…」→ 弹窗里勾「我已阅读并同意《原创声明须知》…」→ 点「声明原创」。"""
    box = fr.locator("label.ant-checkbox-wrapper", has_text="声明后，作品将展示原创标记").first
    await box.scroll_into_view_if_needed()
    if "checked" in (await box.get_attribute("class") or ""):
        return
    await box.click()
    agree = fr.get_by_text("我已阅读并同意", exact=False).first
    await agree.wait_for(state="visible", timeout=8000)
    await agree.click()
    await page.wait_for_timeout(500)
    await fr.get_by_role("button", name="声明原创").first.click(timeout=5000)
    await page.wait_for_timeout(1500)
    if "checked" not in (await box.get_attribute("class") or ""):
        raise RuntimeError("声明原创没勾上")


async def wx_declare(fr):
    await fr.get_by_text("选择视频标注", exact=True).first.click(timeout=5000)
    await fr.get_by_text("含AI生成内容", exact=True).first.click(timeout=5000)


async def wx_cover(page, fr, img, selectors):
    """长视频封面区渲染得慢：等封面入口出现，弹窗没开就重试，最多 3 次。"""
    for attempt in range(3):
        try:
            await fr.locator(", ".join(selectors)).first.wait_for(state="visible", timeout=30000)
            return await wx_cover_once(page, fr, img, selectors)
        except Exception:
            if attempt == 2:
                raise
            await page.keyboard.press("Escape")
            await page.wait_for_timeout(3000)


async def wx_cover_once(page, fr, img, selectors):
    for sel in selectors:
        if await visible(fr.locator(sel)):
            await fr.locator(sel).first.click()
            break
    dialog = fr.locator("div.weui-desktop-dialog:visible").filter(has_text="封面").first
    await dialog.wait_for(state="visible", timeout=15000)
    await dialog.locator("input[type=file]").first.set_input_files(img)
    await page.wait_for_timeout(2000)
    crop = fr.locator("div.weui-desktop-dialog:visible").filter(has_text="裁剪").locator(
        'button.weui-desktop-btn_primary:has-text("确定")')
    if await visible(crop):
        await crop.first.click()
        await page.wait_for_timeout(1000)
    await dialog.locator('button.weui-desktop-btn_primary:has-text("确认")').first.click(timeout=8000)
    await dialog.wait_for(state="hidden", timeout=10000)


# ---------------------------------------------------------------- 发布后取作品链接（红果申词记录回填用）

def title_key(post, n=12):
    return re.sub(r"\s", "", post["title"])[:n]


async def ks_link(ctx, post):
    """快手作品管理页的列表接口里按标题找到作品 workId → https://www.kuaishou.com/short-video/<workId>。"""
    page, found = await ctx.new_page(), {}
    key = title_key(post)

    async def on(r):
        if "/photo/list" in r.url:
            try:
                for it in (await r.json()).get("data", {}).get("list") or []:
                    if key in re.sub(r"\s", "", it.get("title") or "") and it.get("workId"):
                        found.setdefault("id", it["workId"])
            except Exception:
                pass
    page.on("response", on)
    try:
        for _ in range(6):   # 刚发的作品可能要过一会儿才进列表
            await goto(page, "https://cp.kuaishou.com/article/manage/video")
            for _ in range(10):
                await asyncio.sleep(1)
                if found:
                    return f"https://www.kuaishou.com/short-video/{found['id']}"
            await asyncio.sleep(10)
        return ""
    finally:
        await page.close()


async def wx_link(ctx, post):
    """视频号作品列表里找到这条，悬停 → 点「分享」，接口 get_object_short_link 返回 https://weixin.qq.com/sph/xxx。"""
    page, found = await ctx.new_page(), {}
    key = title_key(post)

    async def on(r):
        if "get_object_short_link" in r.url:
            try:
                found.setdefault("url", (await r.json())["data"]["shortUrl"])
            except Exception:
                pass
    page.on("response", on)
    try:
        for _ in range(4):
            await goto(page, "https://channels.weixin.qq.com/platform/post/list")
            row = None
            for _ in range(20):
                await asyncio.sleep(1)
                for f in page.frames:
                    loc = f.get_by_text(key).first
                    try:
                        if await loc.count() and await loc.is_visible():
                            row = loc
                            break
                    except Exception:
                        pass
                if row:
                    break
            if not row:
                await asyncio.sleep(10)
                continue
            box = await row.bounding_box()
            await page.mouse.move(box["x"] + 20, box["y"] + box["height"] / 2)   # 悬停这一行，出现操作按钮
            await asyncio.sleep(1)
            shares = [loc for f in page.frames for loc in await f.locator(":text-is('分享')").all()]
            best = None
            for sh in shares:   # 选和这一行在同一高度、看得见的那个「分享」
                b = await sh.bounding_box()
                if b and abs((b["y"] + b["height"] / 2) - (box["y"] + box["height"] / 2)) < 80:
                    best = b if best is None or b["y"] < best["y"] else best
            if best:
                await page.mouse.click(best["x"] + best["width"] / 2, best["y"] - 20)   # 文字上方是分享图标
                for _ in range(10):
                    await asyncio.sleep(1)
                    if found:
                        return found["url"]
        return ""
    finally:
        await page.close()


async def wx_fix_cover(ctx, post, log=print):
    """已发布的视频号作品换封面：作品列表悬停 →「修改描述和封面」→ 换成我们的 3:4 封面 →「完成」。"""
    page, key = await ctx.new_page(), title_key(post)
    pending = set()
    is_up = lambda r: "video.qq.com" in r.url or "upload" in r.url.lower()
    page.on("request", lambda r: pending.add(r) if is_up(r) else None)
    page.on("requestfinished", lambda r: pending.discard(r))
    page.on("requestfailed", lambda r: pending.discard(r))
    try:
        await goto(page, "https://channels.weixin.qq.com/platform/post/list")
        row = None
        for _ in range(20):
            await asyncio.sleep(1)
            for f in page.frames:
                loc = f.get_by_text(key).first
                if await loc.count():
                    row = loc
                    break
            if row:
                break
        if not row:
            raise RuntimeError(f"作品列表里没找到「{key}」")
        await row.scroll_into_view_if_needed()   # 作品靠下时先滚到看得见，不然悬停/点击都落在屏幕外
        await asyncio.sleep(1)
        box = await row.bounding_box()
        await page.mouse.move(box["x"] + 20, box["y"] + box["height"] / 2)
        await asyncio.sleep(1)
        best = None
        for f in page.frames:
            for e in await f.locator(":text-is('修改描述和封面')").all():
                b = await e.bounding_box()
                if b and abs(b["y"] - box["y"]) < 90:
                    best = b
        if not best:
            raise RuntimeError("没找到「修改描述和封面」按钮")
        await page.mouse.click(best["x"] + best["width"] / 2, best["y"] - 18)   # 文字上方是图标
        try:
            await page.wait_for_url("**/coverEdit**", timeout=20000)
        except Exception:
            shot = os.path.join(os.path.dirname(post["video"]), "..", "发布记录", "视频号_换封面_失败.png")
            await page.screenshot(path=shot)
            texts = []
            for f in page.frames:
                try:
                    texts += await f.evaluate("() => [...document.querySelectorAll('.weui-desktop-dialog, [class*=toast], [class*=dialog]')].filter(e=>e.offsetParent).map(e=>e.innerText.trim().slice(0,150))")
                except Exception:
                    pass
            raise RuntimeError(f"点「修改描述和封面」后没进修改页：{[t for t in texts if t][:3]}（截图 发布记录/视频号_换封面_失败.png）")
        fr = None
        for _ in range(20):   # 编辑页表单在 iframe 里
            await asyncio.sleep(1)
            for f in page.frames:
                if "coverEdit" in f.url and await f.get_by_text("视频封面").count():
                    fr = f
            if fr:
                break
        know = fr.get_by_role("button", name="我知道了")
        if await visible(know):
            await know.first.click()
            await asyncio.sleep(1)
        await wx_cover(page, fr, post["cover_3x4"], ["div.vertical-cover-wrap", 'div[class*="cover-wrap"]:has-text("3:4")',
                                                      "div[class*=cover]:has-text('编辑')"])
        quiet = 0
        for _ in range(60):   # 封面图传完再点完成
            quiet = quiet + 1 if not pending else 0
            if quiet >= 6:
                break
            await asyncio.sleep(0.5)
        done = fr.get_by_role("button", name="完成").first
        await done.click(timeout=10000)
        await asyncio.sleep(3)
        ok = False
        for _ in range(10):   # 二次确认：「仅支持修改一次，修改后不可撤回」→ 确认修改
            for c in ["确认修改", "确定", "确认"]:
                bt = fr.get_by_role("button", name=c, exact=True)
                if await visible(bt):
                    await bt.first.click()
                    await asyncio.sleep(3)
                    ok = True
                    break
            if ok:
                break
            await asyncio.sleep(1)
        if not ok:
            raise RuntimeError("没出现「确认修改」，封面没改成")
        await asyncio.sleep(2)
        if "coverEdit" in page.url and await visible(fr.get_by_role("button", name="完成")):
            raise RuntimeError("点了确认修改，但还停在修改页，可能没保存成功")
        shot = os.path.join(os.path.dirname(post["video"]), "..", "发布记录", "视频号_换封面.png")
        try:   # 截图只是留档，超时不影响结果
            await page.screenshot(path=shot, timeout=10000)
        except Exception:
            pass
        log(f"[视频号] 封面已换成 {os.path.basename(post['cover_3x4'])}（截图 发布记录/视频号_换封面.png）")
    finally:
        await page.close()


LINK_FLOWS = {"快手": ks_link, "视频号": wx_link}


async def fetch_links(ctx, post, plats):
    res = await asyncio.gather(*(LINK_FLOWS[p](ctx, post) for p in plats if p in LINK_FLOWS), return_exceptions=True)
    return {p: (r if isinstance(r, str) else "") for p, r in zip([p for p in plats if p in LINK_FLOWS], res)}


# ---------------------------------------------------------------- 调度

FLOWS = {"抖音": douyin, "快手": kuaishou, "视频号": shipinhao}


async def optional(log, what, coro, timeout=60):
    """可选步骤（封面、AI 声明）：失败只记一笔，不挡住发布。"""
    try:
        await asyncio.wait_for(coro, timeout)
        log(f"{what}已设置")
    except Exception as e:
        log(f"⚠️ {what}没设上（{str(e)[:80]}），继续发布")
        optional.warnings.append(what)


optional.warnings = []


async def run_one(ctx, plat, post, rec_dir, dry):
    log = lambda m: print(f"[{time.strftime('%H:%M:%S')}] [{plat}] {m}", flush=True)
    page = await ctx.new_page()
    t0 = time.time()
    try:
        await FLOWS[plat](page, post, log, dry)
        shot = os.path.join(rec_dir, f"{plat}_{'待发布' if dry else '已发布'}.png")
        await page.screenshot(path=shot)
        log(f"{'已填好（未点发布）' if dry else '✅ 发布成功'}，用时 {time.time() - t0:.0f} 秒")
        return "已填好" if dry else "成功"
    except NotLoggedIn:
        log("❌ 没登录或登录已过期：运行 python3 发布.py login 扫码登录")
        return "未登录"
    except Exception as e:
        if await visible(page.locator(EXPIRED)):
            log("❌ 登录已失效（被平台作废），重新扫码：python3 发布.py login " + plat)
            return "未登录"
        shot = os.path.join(rec_dir, f"{plat}_失败.png")
        try:
            await page.screenshot(path=shot)
        except Exception:
            pass
        log(f"❌ 失败：{str(e)[:200]}（截图 {shot}）")
        return f"失败：{str(e)[:100]}"


async def open_browser(p, headless=False):
    """用本机安装的 Chrome（请求头、TLS 指纹、显卡/字体等都是真的）+ 固定资料夹（同一台"设备"）。
    防检测只做"去掉自动化痕迹"，不伪造任何参数——伪造的值互相对不上，反而更容易被识别：
    - 去掉 --enable-automation 和 AutomationControlled（navigator.webdriver = false、没有"受自动控制"提示条）
    - 不固定页面尺寸（no_viewport），屏幕/窗口/页面大小都是真实值，不会出现"窗口比屏幕大"这种矛盾
    - 不改语言，Accept-Language 用 Chrome 自己的（zh-CN,zh;q=0.9…）
    - 无窗口模式会在 UA 里带 HeadlessChrome，换回同版本正常 UA"""
    os.makedirs(PROFILE, exist_ok=True)
    busy = subprocess.run(["pgrep", "-f", f"user-data-dir={PROFILE}"], capture_output=True, text=True).stdout.split()
    if busy:   # 同一个资料夹只能被一个 Chrome 打开，否则新开的会"在现有会话中打开"后直接退出
        sys.exit("发布用的 Chrome 窗口已经开着（另一个登录/发布还在运行），先把它关掉再试。")
    ctx = await p.chromium.launch_persistent_context(
        PROFILE, channel="chrome", headless=headless, no_viewport=True,
        args=["--disable-blink-features=AutomationControlled", "--lang=zh-CN", "--start-maximized"],
        ignore_default_args=["--enable-automation", "--no-sandbox"])
    if headless:
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        ua = (await page.evaluate("navigator.userAgent")).replace("HeadlessChrome", "Chrome")
        await ctx.close()
        ctx = await p.chromium.launch_persistent_context(
            PROFILE, channel="chrome", headless=True, user_agent=ua, viewport={"width": 1512, "height": 862},
            screen={"width": 1512, "height": 982}, args=["--disable-blink-features=AutomationControlled", "--lang=zh-CN"],
            ignore_default_args=["--enable-automation", "--no-sandbox"])
    return ctx


CHROME_DIR = os.path.expanduser("~/Library/Application Support/Google/Chrome")
# 只导视频号的 cookie。抖音、快手的登录绑定设备：复制过来的登录等于同一个会话在两台"设备"上用，
# 快手直接判失效；抖音能用但发布时触发短信验证，验证后整个会话被风控作废（你平时的 Chrome 也会被踢下线）。
# 所以抖音、快手都要在发布用的浏览器里单独扫码登录（独立会话，和平时的 Chrome 互不影响），也不能再导入覆盖
COOKIE_HOSTS = ("channels.weixin.qq.com",)


def chrome_cookies():
    """从你平时用的 Chrome 读出三个平台的登录 cookie（解密后转成 Playwright 格式）。
    macOS 上 Chrome 的 cookie 用钥匙串里的「Chrome Safe Storage」密码加密：第一次会弹钥匙串授权，点「允许」。"""
    import hashlib, shutil, sqlite3, tempfile
    from Crypto.Cipher import AES
    try:
        pw = subprocess.check_output(["security", "find-generic-password", "-w", "-s", "Chrome Safe Storage",
                                      "-a", "Chrome"], stderr=subprocess.DEVNULL).strip()
    except subprocess.CalledProcessError:
        sys.exit("没拿到 Chrome 的钥匙串密码（钥匙串弹窗要点「允许」）")
    key = hashlib.pbkdf2_hmac("sha1", pw, b"saltysalt", 1003, 16)
    now = time.time()
    cookies = {}
    profiles = [d for d in os.listdir(CHROME_DIR) if d == "Default" or d.startswith("Profile ")]
    for prof in profiles:   # 多个 Chrome 用户都看一遍，同名 cookie 取过期时间最晚的
        src = next((f for f in (os.path.join(CHROME_DIR, prof, "Network", "Cookies"),
                                os.path.join(CHROME_DIR, prof, "Cookies")) if os.path.exists(f)), None)
        if not src:
            continue
        tmp = os.path.join(tempfile.mkdtemp(), "c.db")
        shutil.copy(src, tmp)   # Chrome 开着时库被占用，复制一份再读
        db = sqlite3.connect(tmp)
        ver = int((db.execute("select value from meta where key='version'").fetchone() or [0])[0])
        rows = db.execute("select host_key, name, value, encrypted_value, path, expires_utc, is_secure, "
                          "is_httponly, samesite from cookies").fetchall()
        db.close()
        for host, name, value, enc, path, exp, sec, http, same in rows:
            if not any(host.lstrip(".").endswith(h) for h in COOKIE_HOSTS):
                continue
            expires = exp / 1e6 - 11644473600 if exp else -1   # Chrome 时间从 1601 年起算（微秒）
            if expires != -1 and expires < now:
                continue
            if not value and enc[:3] == b"v10":
                dec = AES.new(key, AES.MODE_CBC, iv=b" " * 16).decrypt(enc[3:])
                dec = dec[:-dec[-1]]
                value = (dec[32:] if ver >= 24 else dec).decode("utf-8", "ignore")   # 新版库值前面带 32 字节域名哈希
            same = {0: "None", 1: "Lax", 2: "Strict"}.get(same, "Lax")
            if same == "None" and not sec:
                same = "Lax"
            c = {"name": name, "value": value, "domain": host, "path": path, "expires": expires,
                 "secure": bool(sec), "httpOnly": bool(http), "sameSite": same}
            k = (host, name, path)
            if k not in cookies or (cookies[k]["expires"] != -1 and (expires == -1 or expires > cookies[k]["expires"])):
                cookies[k] = c
    return list(cookies.values())


async def import_login(p):
    """把你 Chrome 里三个平台的登录状态导入发布用的浏览器，不用再扫码。"""
    cks = chrome_cookies()
    count = {h: sum(c["domain"].lstrip(".").endswith(h) for c in cks) for h in COOKIE_HOSTS}
    print("从你的 Chrome 读到登录 cookie：" + "  ".join(f"{h} {n} 条" for h, n in count.items()))
    ctx = await open_browser(p, headless=True)
    await ctx.add_cookies(cks)
    await ctx.close()
    print("已导入，检查登录状态：")
    await login_status(p)


async def login_status(p):
    """无界面打开三个平台发布页，看是否已登录。"""
    ctx = await open_browser(p, headless=True)

    async def one(plat):
        page = await ctx.new_page()
        try:
            await goto(page, SITES[plat])
            await check_login(page, plat)
            return "✅ 已登录"
        except NotLoggedIn:
            return "❌ 未登录"
        except Exception as e:
            return f"？没判断出来（{e}）"
    res = await asyncio.gather(*(one(plat) for plat in SITES))
    await ctx.close()
    for plat, r in zip(SITES, res):
        print(f"  {plat}：{r}")


async def login(plats=None):
    """打开平台登录页（默认三个都开），扫码登录后关掉浏览器窗口，再自动检查登录状态。"""
    async with async_playwright() as p:
        ctx = await open_browser(p)
        closed = asyncio.Event()
        ctx.on("close", lambda *_: closed.set())

        async def all_tabs_closed():   # macOS 上关掉窗口 Chrome 不会退出，所以也看标签页是不是都关了
            while not closed.is_set():
                await asyncio.sleep(1)
                if not ctx.pages:
                    closed.set()
        for plat in plats or URLS:
            url = SITES[plat]
            page = await ctx.new_page()
            await goto(page, url)
        for pg in ctx.pages:
            if pg.url == "about:blank":
                await pg.close()
        print(f"\n在弹出的 Chrome 里把 {' / '.join(plats or URLS)} 扫码登录好（快手点「立即登录」），"
              "\n全部登好后直接关掉这个 Chrome 窗口，程序会自动检查登录状态。")
        watcher = asyncio.create_task(all_tabs_closed())
        await closed.wait()
        watcher.cancel()
        try:
            await ctx.close()   # 正常关闭，登录状态写进资料夹
        except Exception:
            pass
        print("检查登录状态：")
        await login_status(p)


async def publish_ctx(ctx, out, plats, dry=False, force=False):
    """在已经打开的浏览器里发布（红果自动流程复用同一个浏览器，不用再开一个 Chrome）。返回 {平台: 记录}。"""
    post = load_post(out)
    rec_dir = os.path.join(out, "发布记录")
    os.makedirs(rec_dir, exist_ok=True)
    rec_path = os.path.join(rec_dir, "记录.json")
    rec = json.load(open(rec_path, encoding="utf-8")) if os.path.exists(rec_path) else {}
    todo = [p for p in plats if force or dry or rec.get(p, {}).get("结果") != "成功"]
    for p in set(plats) - set(todo):
        print(f"[{p}] 之前已发布成功（{rec[p]['时间']}），跳过；要重发加 --force")
    if not todo:
        return {p: rec.get(p, {}) for p in plats}
    print(f"发布《{post['title']}》到 {'、'.join(todo)}{'（只填表不发布）' if dry else ''}")
    res = await asyncio.gather(*(run_one(ctx, plat, post, rec_dir, dry) for plat in todo))
    links = {}
    if not dry:
        ok = [plat for plat, r in zip(todo, res) if r == "成功"]
        if any(p in LINK_FLOWS for p in ok):
            print("获取作品链接…")
            links = await fetch_links(ctx, post, ok)
        for plat, r in zip(todo, res):
            rec[plat] = {"结果": r, "时间": time.strftime("%Y-%m-%d %H:%M")}
            if links.get(plat):
                rec[plat]["链接"] = links[plat]
                print(f"[{plat}] 作品链接：{links[plat]}")
        json.dump(rec, open(rec_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("\n结果：" + "  ".join(f"{plat} {r}" for plat, r in zip(todo, res)))
    if optional.warnings:
        print("⚠️ 没设上的可选项：" + "、".join(optional.warnings) + "（可到平台后台手动补）")
        optional.warnings.clear()
    return {p: rec.get(p, {}) for p in plats}


async def publish(out, plats, dry, headless, force):
    async with async_playwright() as p:
        ctx = await open_browser(p, headless)
        try:
            await publish_ctx(ctx, out, plats, dry, force)
        finally:
            await ctx.close()


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = {a for a in sys.argv[1:] if a.startswith("--")}
    if not args:
        sys.exit(__doc__)
    if args[0] == "login":
        asyncio.run(login([a for a in args[1:] if a in SITES] or None))
        return
    if args[0] == "import":
        async def im():
            async with async_playwright() as p:
                await import_login(p)
        asyncio.run(im())
        return
    if args[0] == "link" and len(args) > 1:   # 给已发布的作品补取链接：发布.py link <输出目录>
        async def lk():
            out = os.path.abspath(args[1])
            post, rec_path = load_post(out), os.path.join(out, "发布记录", "记录.json")
            rec = json.load(open(rec_path, encoding="utf-8"))
            ok = [p for p in LINK_FLOWS if rec.get(p, {}).get("结果") == "成功"]
            async with async_playwright() as p:
                ctx = await open_browser(p, True)
                links = await fetch_links(ctx, post, ok)
                await ctx.close()
            for plat, u in links.items():
                print(f"{plat}：{u or '没找到'}")
                if u:
                    rec[plat]["链接"] = u
            json.dump(rec, open(rec_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        asyncio.run(lk())
        return
    if args[0] == "fixcover" and len(args) > 1:   # 已发布的视频号作品换回我们做的封面：发布.py fixcover <输出目录>
        async def fc():
            post = load_post(os.path.abspath(args[1]))
            async with async_playwright() as p:
                ctx = await open_browser(p)
                try:
                    await wx_fix_cover(ctx, post)
                finally:
                    await ctx.close()
        asyncio.run(fc())
        return
    if args[0] == "status":
        async def st():
            async with async_playwright() as p:
                await login_status(p)
        asyncio.run(st())
        return
    plats = [a for a in args[1:] if a in FLOWS] or list(FLOWS)
    asyncio.run(publish(os.path.abspath(args[0]), plats, "--dry" in flags, "--headless" in flags, "--force" in flags))


if __name__ == "__main__":
    main()
