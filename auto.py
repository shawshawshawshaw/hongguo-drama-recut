#!/usr/bin/env python3
"""红果漫剧全自动推广：番茄达人中心找剧 → 下载前 10 集 → AI 起别名并申请 → 出片 → 别名审核通过后发布到视频号、快手 → 回填发文链接。

用法：
  auto.py run [数量] [--频道=女频|男频|全部] [--平台=视频号,快手,抖音]
                       找最新上架、没做过的剧（默认 1 部、女频、发视频号+快手），下载 → 申请别名 → 出片 → 过审就发布回填
  auto.py check        查别名审核：通过的发布 + 回填链接；被拒的换备选别名重新申请并重新出片
  auto.py list         看每部剧做到哪一步了
  加 --dry：只演练到「填好别名表单」为止，不点提交（检查用）

登录：番茄、快手、视频号用桌面「视频一键发布」→ 扫码登录平台（和发布.py 共用同一套登录）。
记录：<work_dir>/自动记录.json（work_dir 见 config.json，默认仓库根目录下的 workspace/；按 book_id 记每部剧的进度，也用来去重）。
"""
import asyncio, datetime, importlib.util, json, os, re, subprocess, sys, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "config.json")
if not os.path.exists(CONFIG):
    print("未找到 config.json，请复制 config.example.json 为 config.json 并填写", file=sys.stderr)
    sys.exit(1)
cfg = json.load(open(CONFIG, encoding="utf-8"))
WORK_DIR = os.path.abspath(os.path.join(HERE, cfg.get("work_dir", "workspace")))   # 运行产物目录：剧集、成片、记录、日志
os.makedirs(WORK_DIR, exist_ok=True)
STATE = os.path.join(WORK_DIR, "自动记录.json")
PUBLISHER = os.path.join(HERE, "发布.py")
PLATS = ["视频号", "快手"]                                     # 默认发布平台（抖音站外导流判得严，默认不发）
ALL_PLATS = ["视频号", "快手", "抖音"]
GENDERS = {"女频": "0", "男频": "1", "全部": None}               # 番茄内容库的频道筛选（接口参数 gender）
DEFAULT_GENDER = "女频"                                          # 女频看的人多，默认只挑女频
EPISODES = 10
MIN_EPISODES = 3      # 免费集数少于这个就跳过这部（素材不够剪 5～7 分钟解说）
RECOMMEND = "推荐"
STATUS_OK, STATUS_REJECT = 1, 4   # 申词记录 alias_status：1 生效中，4 审核不通过，6 已删除，其他是审核中   # AI 别名都不行时，用平台推荐的别名（秒过审）
CONTENT = "https://kol.fanqieopen.com/page/content?tab_type=16&top_tab_genre=-1"
RECORDS = "https://kol.fanqieopen.com/page/promotion-list?tab_type=16&top_tab_genre=-1"
DETAIL = "https://kol.fanqieopen.com/page/content/book-detail?tab_type=16&top_tab_genre=-1&book_id={}&genre=205"

_spec = importlib.util.spec_from_file_location("fb", PUBLISHER)   # 复用发布程序的浏览器（同一套登录）
fb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fb)
from playwright.async_api import async_playwright   # noqa: E402


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load_state():
    return json.load(open(STATE, encoding="utf-8")) if os.path.exists(STATE) else {}


def save_state(st):
    json.dump(st, open(STATE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def safe(name):
    return re.sub(r'[\\/:*?"<>|]', "", name).strip()


class SkipBook(Exception):
    """这部剧不适合做（免费集太少等），记为跳过，以后不再选。"""


class Session:
    """整次运行共用一个浏览器（发布程序同一个已登录的 Chrome 资料夹）：每部剧各开一个标签页并行操作，
    发布也在这个浏览器里做（资料夹同时只能一个 Chrome 用，所以不再另开）。"""

    async def __aenter__(self):
        self.pw = await async_playwright().start()
        self.ctx = await fb.open_browser(self.pw, headless=False)
        return self

    async def __aexit__(self, *a):
        await self.ctx.close()
        await self.pw.stop()

    async def tab(self):
        return Tab(await self.ctx.new_page())


class Tab:
    """番茄达人中心的一个标签页。用完 close()。"""

    def __init__(self, page):
        self.page = page

    async def close(self):
        await self.page.close()

    async def page_text(self, n=120):
        """出错时给人看：页面上的提示/正文开头。"""
        try:
            toast = await self.page.locator(".arco-message:visible, .arco-notification:visible").all_inner_texts()
            body = await self.page.evaluate("document.body.innerText")
            return " | ".join(t.strip() for t in toast if t.strip()) or re.sub(r"\s+", " ", body)[:n]
        except Exception:
            return "（读不到页面）"

    async def capture(self, part, action, timeout=20):
        """执行 action，同时抓 url 含 part 的接口返回（json 列表）。"""
        got = []

        async def on(r):
            if part in r.url:
                try:
                    got.append(await r.json())
                except Exception:
                    pass
        self.page.on("response", on)
        try:
            await action()
            end = time.monotonic() + timeout
            while not got and time.monotonic() < end:
                await asyncio.sleep(0.5)
            await asyncio.sleep(1)
        finally:
            self.page.remove_listener("response", on)
        return got

    async def ensure_login(self):
        await fb.goto(self.page, CONTENT)
        try:
            await fb.check_login(self.page, "番茄")
        except fb.NotLoggedIn:
            sys.exit("番茄达人中心没登录：双击桌面「视频一键发布」→ 扫码登录平台 → 选番茄")

    # ------------------------------------------------ 找剧
    async def latest_books(self, need, skip, gender=DEFAULT_GENDER):
        """红果漫剧 →（女频/男频）→ 最新上架，往下翻页，返回没做过、能申请别名的剧。"""
        await self.ensure_login()
        books, code = [], GENDERS[gender]
        if code is not None:
            await self.page.get_by_text(gender, exact=True).first.click()   # 频道筛选
            await asyncio.sleep(2)
        urls = []
        self.page.on("request", lambda r: urls.append(r.url) if "sort_key=3" in r.url else None)
        pages = await self.capture("sort_key=3", lambda: self.page.get_by_text("最新上架", exact=True).first.click())
        if code is not None and not any(f"gender={code}" in u for u in urls):
            raise RuntimeError(f"「{gender}」筛选没生效（页面可能改版），为免挑错频道先停下")
        for _ in range(8):   # 最多翻 8 页（80 部）
            for d in pages:
                for b in d.get("data", {}).get("book_list") or []:
                    if b["book_id"] not in skip and not b.get("disable_alias") and b["book_id"] not in [x["book_id"] for x in books]:
                        books.append(b)
            if len(books) >= need:
                break
            await self.page.mouse.move(700, 500)   # 列表到底「上拉加载更多」
            pages = await self.capture("sort_key=3", lambda: self.page.mouse.wheel(0, 6000))
            if not pages:
                break
        return books[:need]

    async def my_aliases(self):
        """申词记录（红果漫剧）：[{book_id, alias_name, alias_status, audit_reason, post_num, 状态文字}]"""
        recs = []

        async def grab():   # 当前这一页：接口数据 + 表格里显示的状态文字（接口只有数字）
            for r in page_recs:
                try:
                    row = self.page.locator("tr", has_text=r["book_id"]).first
                    r["状态文字"] = (await row.inner_text(timeout=3000)).replace("\n", " ")
                except Exception:
                    r["状态文字"] = ""
            recs.extend(page_recs)
        got = await self.capture("promotion/plan/list", lambda: fb.goto(self.page, RECORDS))
        page_recs = [r for d in got for r in d.get("data", {}).get("promotion_list") or []]
        await grab()
        for _ in range(30):   # 一页 10 条，翻到最后一页
            nxt = self.page.locator("li.arco-pagination-item-next").first
            if not await nxt.count() or "disabled" in (await nxt.get_attribute("class") or ""):
                break
            got = await self.capture("promotion/plan/list", lambda: nxt.click())
            page_recs = [r for d in got for r in d.get("data", {}).get("promotion_list") or []]
            if not page_recs:
                break
            await grab()
        return recs

    # ------------------------------------------------ 下载前 10 集
    async def download(self, book, folder, n=EPISODES):
        """下载前 n 集（默认 10）。只下免费可看的：分集接口里 pay_info=True 是付费集，没有下载地址，
        所以实际下载数 = 开头连续免费集数和 n 取小（比如只有前 6 集免费就下 6 集）。返回下载的集数。"""
        os.makedirs(folder, exist_ok=True)
        urls, chapters = {}, []

        async def on(r):
            try:
                if "chapter/list" in r.url:
                    chapters.extend((await r.json())["data"]["chapter_list"])
                elif "chapter/detail" in r.url:
                    d = (await r.json())["data"]
                    if d.get("video_download_url"):
                        urls[d["index"]] = d["video_download_url"]
            except Exception:
                pass
        self.page.on("response", on)
        await fb.goto(self.page, DETAIL.format(book["book_id"]))

        async def listed():
            return bool(chapters) or got_list
        got_list = False

        async def on_list(r):
            nonlocal got_list
            if "chapter/list" in r.url:
                got_list = True
        self.page.on("response", on_list)
        try:
            await fb.wait_until(listed, 60, "分集列表接口")
        except TimeoutError:
            raise RuntimeError(f"详情页 60 秒没返回分集列表，页面显示：{await self.page_text()}")
        await asyncio.sleep(1)
        if not chapters:
            raise SkipBook("番茄上这部剧没有可看的分集")
        free = 0
        for c in sorted(chapters, key=lambda c: c["index"]):   # 从第 1 集起连续的免费集
            if c.get("pay_info") or c["index"] != free + 1:
                break
            free += 1
        n = min(n, free)
        if n < MIN_EPISODES:
            self.page.remove_listener("response", on)
            raise SkipBook(f"只有 {free} 集免费可看，素材不够（至少 {MIN_EPISODES} 集）")
        if free < EPISODES:
            log(f"  《{book['book_name']}》只有前 {free} 集免费，下载 {n} 集")
        todo = [i for i in range(1, n + 1) if not os.path.exists(os.path.join(folder, f"第{i}集.mp4"))]
        # 目录里的第 i 条（按位置点，不按名字）：有的剧目录从「第101集」「第206集」开始编号，还有重名的（两个「第31集」）
        items = self.page.locator(
            "xpath=//*[normalize-space(text())='目录']/ancestor::*[count(.//*[starts-with(normalize-space(text()),'第')"
            " and contains(text(),'集')])>1][1]//*[starts-with(normalize-space(text()),'第') and contains(text(),'集') and not(*)]")
        for i in todo:
            if i not in urls:   # 点目录第 i 条，页面会请求这集的详情（含下载地址）；存盘仍叫 第1集、第2集…
                await items.nth(i - 1).click()

                async def got(i=i):
                    return i in urls
                await fb.wait_until(got, 20, f"第{i}集下载地址")
        self.page.remove_listener("response", on)

        def fetch(i):
            dst = os.path.join(folder, f"第{i}集.mp4")
            req = urllib.request.Request(urls[i], headers={"User-Agent": "Mozilla/5.0", "Referer": "https://kol.fanqieopen.com/"})
            data = urllib.request.urlopen(req, timeout=300).read()
            open(dst + ".part", "wb").write(data)
            os.replace(dst + ".part", dst)
            return len(data)
        sizes = await asyncio.gather(*(asyncio.to_thread(fetch, i) for i in todo))   # 各集同时下
        log(f"  《{book['book_name']}》下载完 {len(todo)} 集，共 {sum(sizes) / 1e6:.0f}MB")
        return n

    # ------------------------------------------------ 申请别名
    async def apply_alias(self, book, alias, dry=False):
        """内容库搜 BookID → 别名推广 → 填别名、发文类型选解说混剪 → 提交。返回 (成功?, 平台提示, 实际用的别名)。
        alias 传 RECOMMEND 就点平台给的「推荐别名」（秒过审）。"""
        await self.ensure_login()
        box = self.page.locator('input[placeholder*="BookID"]').first
        await box.fill(book["book_id"])
        await box.press("Enter")
        await fb.wait_until(lambda: self.page.get_by_text(book["book_name"], exact=True).count(), 20, "搜到这部剧")
        await self.page.locator("button:has-text('别名推广')").first.click()
        dlg = self.page.locator(".arco-modal:visible").filter(has_text="申请别名").first
        await dlg.wait_for(state="visible", timeout=10000)
        await dlg.locator(".arco-select").first.click()
        await self.page.locator(".arco-select-option:visible").filter(has_text="解说混剪").first.click()
        await asyncio.sleep(0.5)
        inp = dlg.locator('input[placeholder*="别名"]').first   # 「请填写别名（使用下面推荐别名秒过审）」
        if alias == RECOMMEND:
            chip = dlg.locator("text=推荐别名").locator("xpath=following-sibling::*[1]").first
            try:
                alias = (await chip.inner_text(timeout=5000)).strip()
            except Exception:
                await dlg.get_by_role("button", name="取消").click()
                return False, "这部剧平台没给推荐别名", "（推荐别名）"
            log(f"  《{book['book_name']}》平台推荐别名：{alias}（秒过审）")
        for _ in range(3):
            await inp.click()
            await inp.fill(alias)
            await asyncio.sleep(0.3)
            if await inp.input_value() == alias:
                break
        else:
            return False, "别名没填进输入框", alias
        if dry:
            await self.page.screenshot(path=os.path.join(WORK_DIR, "别名表单_演练.png"))
            await dlg.get_by_role("button", name="取消").click()
            return False, "演练：已填好未提交（截图 别名表单_演练.png）", alias
        res = await self.capture("/api/platform/promotion",
                                 lambda: dlg.get_by_role("button", name="提交").click(), timeout=15)
        res = [r for r in res if "code" in r]
        msg = ""
        try:   # 页面上的提示（成功/失败原因）
            msg = await self.page.locator(".arco-message:visible").first.inner_text(timeout=3000)
        except Exception:
            pass
        ok = bool(res) and res[-1].get("code") == 0 and not await dlg.is_visible()
        if not ok and await dlg.is_visible():
            await dlg.get_by_role("button", name="取消").click()
        return ok, msg or (res[-1].get("message") if res else "没有响应"), alias

    # ------------------------------------------------ 回填发文链接
    async def backfill(self, book_id, links):
        """申词记录 → 这部剧的「查看」→ 回填发文：删掉空的抖音行，在「其他平台发文」逐条填日期 + 链接 → 提交。"""
        await fb.goto(self.page, RECORDS)
        box = self.page.locator('input[placeholder*="搜索"]').first   # 左边下拉默认就是 BookID
        await box.wait_for(timeout=30000)
        await box.fill(book_id)
        await box.press("Enter")
        row = self.page.locator("tr", has_text=book_id).first   # 申词记录多了会分页，搜出来就不用翻页找
        await row.wait_for(timeout=30000)
        await row.get_by_text("查看", exact=True).click()
        await self.page.locator(".arco-modal:visible, .arco-drawer:visible").last.get_by_text("回填发文", exact=True).click()
        dr = self.page.locator(".arco-drawer:visible").filter(has_text="其他平台发文").last
        await dr.wait_for(timeout=10000)
        try:   # 抖音那栏是空的，删掉免得校验不过
            await dr.get_by_text("删除", exact=True).first.click(timeout=3000)
        except Exception:
            pass
        today = datetime.date.today().isoformat()
        for i, url in enumerate(links):
            if i:
                await dr.get_by_text("添加发文").last.click()
                await asyncio.sleep(0.5)
            date = dr.locator('input[placeholder*="发文日期"]').last
            await date.click()
            cell = self.page.locator(".arco-picker-cell-today:visible").first
            if await cell.count():
                await cell.click()
            else:
                await date.fill(today)
                await date.press("Enter")
            await dr.locator('input[placeholder="输入发文链接"]').last.fill(url)
        res = await self.capture("/api/platform/promotion", lambda: dr.get_by_role("button", name="提交").click(), timeout=15)
        res = [r for r in res if "code" in r]
        ok = bool(res) and res[-1].get("code") == 0
        return ok, (res[-1].get("message") if res else "没有响应")


# ------------------------------------------------------------ 本地：分析、出片、发布

ENGINE_PARALLEL = 2   # 同时跑几个识别/剪辑（whisper、ffmpeg 很吃 CPU，再多只会互相抢）
DOWNLOAD_PARALLEL = 4  # 同时几部剧开详情页拿下载地址（10 部一起开，番茄页面会加载超时）
_engine_sem = _publish_lock = _download_sem = None


def limits():
    global _engine_sem, _publish_lock, _download_sem
    if _engine_sem is None:
        _engine_sem, _publish_lock = asyncio.Semaphore(ENGINE_PARALLEL), asyncio.Lock()
        _download_sem = asyncio.Semaphore(DOWNLOAD_PARALLEL)
    return _engine_sem, _publish_lock


async def engine(folder, name, alias="", plan_only=False):
    """调生成器 engine.py：plan_only 只做识别 + AI 分析（返回别名候选）；带别名就出片。输出在 <work_dir>/<剧名>_推广/。
    几部剧同时跑时输出会混在一起，所以每部剧的详细输出写到 <work_dir>/日志/<剧名>.log。"""
    cmd = [sys.executable, "-W", "ignore", os.path.join(HERE, "engine.py"), folder, safe(name)] + \
          ([alias] if alias else []) + (["--plan-only"] if plan_only else [])
    os.makedirs(os.path.join(WORK_DIR, "日志"), exist_ok=True)
    logpath = os.path.join(WORK_DIR, "日志", f"{safe(name)}.log")
    if limits()[0].locked():
        log(f"《{name}》排队等{'分析' if plan_only else '出片'}（同时最多 {ENGINE_PARALLEL} 部在识别/剪辑，前面的做完就开始）")
    async with limits()[0]:
        log(f"《{name}》开始{'识别台词 + AI 分析' if plan_only else '剪辑'}，详细进度：日志/{safe(name)}.log")
        with open(logpath, "a", encoding="utf-8") as f:
            f.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} {'分析' if plan_only else '出片'} =====\n")
            f.flush()
            proc = await asyncio.create_subprocess_exec(*cmd, stdout=f, stderr=subprocess.STDOUT,
                                                        env=dict(os.environ, NO_OPEN="1"))
            if await proc.wait():
                lines = [l.strip() for l in open(logpath, encoding="utf-8", errors="ignore").read().splitlines() if l.strip()]
                err = next((l for l in reversed(lines) if re.search(r"Error|Exception|失败|错误", l)), lines[-1] if lines else "")
                raise RuntimeError(f"生成器出错：{err}（完整日志：日志/{safe(name)}.log）")
    plan = json.load(open(os.path.join(WORK_DIR, f"{safe(name)}_推广", "分析", "plan.json"), encoding="utf-8"))
    cs = [plan.get("alias")] + list(plan.get("alias_backup") or [])
    cs = [re.sub(r"[^一-鿿]", "", c or "") for c in cs]
    return [c for c in dict.fromkeys(cs) if 4 <= len(c) <= 5]   # 只要 4～5 个汉字的


ALIAS_TRIES = 10   # AI 别名最多试 10 个（4～5 字），都不行再用平台推荐别名


def more_aliases(item, n):
    """让 AI 再起 n 个 4～5 字别名（避开已用/被拒的）。老剧分析时只给了 4 个候选，不够 10 个就靠这里补。"""
    sys.path.insert(0, HERE)
    import engine as eg
    used = item.get("用过的别名", []) + item.get("别名候选", [])
    prompt = (f"给红果漫剧《{item['剧名']}》起 {n} 个推广别名。剧情简介：{item.get('简介') or '（无）'}\n"
              f"要求：每个 4～5 个汉字，用剧里具体、口语化、好记的梗或台词；不能用剧名、人物名、热门词；"
              f"不能像书名（「称号+动词+地名」这类会被判与热门书籍相似）；不涉黄涉政、不低俗；互不相同。\n"
              f"这些已经用过或被平台拒了，不要重复也不要太像：{'、'.join(used) or '无'}\n"
              f'只输出 JSON：{{"aliases": ["别名1", "别名2"]}}')
    res = eg.ask_llm(prompt)
    cs = [re.sub(r"[^一-鿿]", "", c or "") for c in res.get("aliases") or []]
    return [c for c in dict.fromkeys(cs) if 4 <= len(c) <= 5 and c not in used]


async def apply_any(tab, item, book, dry):
    """按顺序申请：AI 别名（4～5 字）一个个轮换，当场被拒（撞名/相似/审核不通过）就换下一个，
    候选不够 10 个就让 AI 再起；10 个都不行再用平台推荐别名（秒过审，有的剧没有）。"""
    used = item.setdefault("用过的别名", [])
    reasons = []
    while True:
        ai_used = [u for u in used if u != RECOMMEND]
        todo = [c for c in item.get("别名候选", []) if c not in used]
        if not todo and len(ai_used) < ALIAS_TRIES:
            need = ALIAS_TRIES - len(ai_used)
            log(f"《{book['book_name']}》AI 别名用完了，再让 AI 起 {need} 个")
            try:
                extra = await asyncio.to_thread(more_aliases, item, need)
            except (Exception, SystemExit) as e:
                extra = []
                log(f"《{book['book_name']}》补别名失败：{e}")
            item["别名候选"] = item.get("别名候选", []) + extra
            todo = extra
        if todo and len(ai_used) < ALIAS_TRIES:
            alias = todo[0]
        elif RECOMMEND not in used:
            alias = RECOMMEND
        else:
            break
        ok, msg, real = await tab.apply_alias(book, alias, dry)
        log(f"《{book['book_name']}》申请别名「{real}」：{'已提交' if ok else '未成功'}（{msg}）")
        if dry:
            return None
        used.append(alias)
        if ok:
            return real
        reasons.append(f"{real}：{msg}")
    raise RuntimeError("别名全部没申请成功——" + "；".join(reasons[-4:]))


async def with_tab(sess, fn):
    """开一个标签页做事；出错就截图（日志/出错_时间.png），并把页面上的提示带进报错，方便看到底哪里不对。"""
    tab = await sess.tab()
    try:
        return await fn(tab)
    except SkipBook:
        raise
    except Exception as e:
        os.makedirs(os.path.join(WORK_DIR, "日志"), exist_ok=True)
        shot = os.path.join(WORK_DIR, "日志", f"出错_{time.strftime('%m%d_%H%M%S')}.png")
        try:
            await tab.page.screenshot(path=shot)
        except Exception:
            shot = "（截图失败）"
        raise RuntimeError(f"{str(e).splitlines()[0][:150]}；页面：{await tab.page_text()}；截图 {shot}") from e
    finally:
        await tab.close()


# ------------------------------------------------------------ 一部剧的流水线（多部剧同时跑）

async def pipeline(sess, b, st, dry):
    """下载 → AI 分析 → 申请别名 → 出片 → 审核过了就发布回填。每部剧独立，出错只影响自己。"""
    name, item = b["book_name"], st[b["book_id"]]
    try:
        if item.get("进度") in (None, "下载失败"):
            log(f"《{name}》下载免费集（最多 {EPISODES} 集）")
            try:
                limits()
                async with _download_sem:
                    for attempt in range(2):   # 页面偶尔加载超时，重试一次
                        try:
                            item["集数"] = await with_tab(sess, lambda t: t.download(b, item["视频"]))
                            break
                        except SkipBook:
                            raise
                        except Exception as e:
                            if attempt:
                                raise
                            log(f"《{name}》下载出错（{e}），重试一次")
                item["进度"] = "已下载"
            except SkipBook as e:
                item["进度"] = f"跳过：{e}"
                log(f"《{name}》跳过：{e}")
                return
            except Exception:
                item["进度"] = "下载失败"
                raise
            finally:
                save_state(st)
        if not item.get("别名候选"):
            log(f"《{name}》AI 分析、起别名（识别台词 + 一次大模型）")
            item["别名候选"] = await engine(item["视频"], name, plan_only=True)
            item["进度"] = "已分析"
            save_state(st)
        log(f"《{name}》别名候选：{'、'.join(item['别名候选'])}")
        if item.get("进度") == "审核中" and item.get("别名"):   # 别名已提交、上次出片没完成：直接出片
            alias = item["别名"]
        else:
            try:
                alias = await with_tab(sess, lambda t: apply_any(t, item, b, dry))
            except RuntimeError as e:
                if "别名全部没申请成功" not in str(e):
                    raise
                item.update({"进度": "别名申请失败", "失败原因": str(e)[:300]})
                log(f"《{name}》❌ {e}")
                return
        if dry:
            return
        if not alias:
            return
        item.update({"别名": alias, "进度": "审核中", "申请时间": time.strftime("%Y-%m-%d %H:%M")})
        save_state(st)
        log(f"《{name}》用别名「{alias}」出片（约 10 分钟）")
        await engine(item["视频"], name, alias)
        item.update({"输出": os.path.join(WORK_DIR, f"{safe(name)}_推广"), "进度": "待审核（已出片）"})
        save_state(st)
        log(f"《{name}》出片完成")
        await finish(sess, b["book_id"], item, st)   # 出完片马上查审核，过了就发
    except Exception as e:
        log(f"《{name}》❌ 出错：{e}（进度停在「{item.get('进度')}」，下次 run 接着做）")
    finally:
        save_state(st)


async def finish(sess, bid, item, st, rec=None):
    """查这部剧的别名审核：通过 → 发布（同一时间只发一部）→ 回填；被拒 → 换别名重新申请 + 重新出片；否则等下次。"""
    name = item["剧名"]
    if rec is None:
        recs = await with_tab(sess, lambda t: t.my_aliases())
        rec = next((r for r in recs if r["book_id"] == bid), None)
    text = (rec or {}).get("状态文字", "")
    if rec and rec.get("alias_name") != item.get("别名"):   # 一部剧可能有好几条别名记录，只认这部剧当前用的那个
        rec, text = None, ""
    if rec and rec.get("alias_status") == STATUS_OK:
        plats = item.get("发布平台") or PLATS   # 每部剧按开始时选的平台发
        log(f"《{name}》别名「{item['别名']}」审核通过，排队发布到 {'、'.join(plats)}")
        async with limits()[1]:   # 发布一部一部来（同一部的几个平台还是同时发）
            log(f"《{name}》开始发布")
            res = await fb.publish_ctx(sess.ctx, item["输出"], plats)
        item["发布"] = res
        links = [v.get("链接") for v in res.values() if v.get("链接")]
        missing = [p for p, v in res.items() if v.get("结果") == "成功" and not v.get("链接")]
        if not links:
            log(f"《{name}》{'发布成功但还没拿到链接' if missing else '发布没成功'}，下次 check 再试")
            if missing:
                item.update({"进度": "已发布（待补链接）", "待补链接": missing})
            return
        save_state(st)
        try:
            ok, msg = await with_tab(sess, lambda t: t.backfill(bid, links))
        except Exception as e:
            ok, msg = False, str(e)
        log(f"《{name}》回填 {len(links)} 条链接：{'成功' if ok else '❌ 失败'}（{msg}）")
        if not ok:
            item["失败原因"] = f"回填失败：{msg[:200]}"
        if ok and missing:   # 快手长视频处理得慢，刚发完列表里还没有，定时检查时再取链接补回填
            item.update({"进度": "已发布（待补链接）", "待补链接": missing})
            log(f"《{name}》{'、'.join(missing)} 的链接还没出来，之后定时检查会补回填")
        else:
            item["进度"] = "已完成" if ok else "已发布（回填失败）"
    elif rec and rec.get("alias_status") == STATUS_REJECT:   # 只有状态码 4（审核不通过）才算被拒；生效中的也可能带 audit_reason
        log(f"《{name}》别名「{item.get('别名')}」被拒（{rec.get('audit_reason') or text}），换备选别名重新申请")
        try:
            alias = await with_tab(sess, lambda t: apply_any(t, item, {"book_id": bid, "book_name": name}, False))
        except RuntimeError as e:
            item.update({"进度": "别名申请失败", "失败原因": str(e)[:300]})
            log(f"《{name}》❌ {e}")
            alias = None
        if alias:
            item.update({"别名": alias, "申请时间": time.strftime("%Y-%m-%d %H:%M")})
            save_state(st)
            await engine(item["视频"], name, alias)   # 复用分析结果，只按新别名重新出片
    else:
        log(f"《{name}》别名「{item.get('别名')}」还在审核（{text or '申词记录里还没出现'}），定时检查会接着处理")
    save_state(st)


# ------------------------------------------------------------ 命令

async def run(n, dry, gender=DEFAULT_GENDER, plats=PLATS):
    st = load_state()
    # 先接着做上次没做完的，不够 n 部再去找新剧
    books = [{"book_id": k, "book_name": v["剧名"]} for k, v in st.items()
             if v.get("进度") in ("已下载", "已分析", "审核中", "下载失败")][:n]
    async with Session() as sess:
        if len(books) < n:
            async def pick(t):
                mine = await t.my_aliases()
                skip = set(st) | {r["book_id"] for r in mine}   # 自己做过的、申词记录里已有的都跳过
                return await t.latest_books(n - len(books), skip, gender)
            new = await with_tab(sess, pick)
            log(f"{gender}最新上架里挑到 {len(new)} 部没做过的：{'、'.join(b['book_name'] for b in new)}")
            for b in new:
                st[b["book_id"]] = {"剧名": b["book_name"], "简介": b.get("book_abstract", ""), "频道": gender,
                                    "视频": os.path.join(WORK_DIR, safe(b["book_name"])), "发布平台": plats}
            books += new
            save_state(st)
        if books:
            log(f"开始并行处理 {len(books)} 部（识别/剪辑最多同时 {ENGINE_PARALLEL} 部，发布一部一部来；"
                f"新挑的剧发到 {'、'.join(plats)}）")
        await asyncio.gather(*(pipeline(sess, b, st, dry) for b in books))
        if not dry:   # 以前出过片、还在等审核的也顺便查一下
            await check_in(sess, st, skip={b["book_id"] for b in books})


async def resume_unfinished(sess, st):
    """别名已提交、但上次出片没做完（进度停在「审核中」）的：定时检查时也接着出片 → 过审就发布回填。"""
    todo = [{"book_id": k, "book_name": v["剧名"]} for k, v in st.items() if v.get("进度") == "审核中" and v.get("别名")]
    if todo:
        log(f"接着做上次没出完片的：{'、'.join(b['book_name'] for b in todo)}")
        await asyncio.gather(*(pipeline(sess, b, st, False) for b in todo))


async def fill_links(sess, bid, item, st):
    """已发布但有平台的链接还没拿到：再去平台取，取到就补回填这几条。"""
    name, post = item["剧名"], fb.load_post(item["输出"])
    rec_path = os.path.join(item["输出"], "发布记录", "记录.json")
    rec = json.load(open(rec_path, encoding="utf-8"))
    got = {}
    for p in item.get("待补链接", []):
        u = await fb.LINK_FLOWS[p](sess.ctx, post)
        if u:
            got[p] = u
            rec.setdefault(p, {})["链接"] = u
            item.setdefault("发布", {}).setdefault(p, {})["链接"] = u
    if not got:
        log(f"《{name}》{'、'.join(item['待补链接'])} 的链接还没出来，下次再试")
        return
    json.dump(rec, open(rec_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    ok, msg = await with_tab(sess, lambda t: t.backfill(bid, list(got.values())))
    log(f"《{name}》补回填 {'、'.join(got)} 链接：{'成功' if ok else '失败'}（{msg}）")
    if ok:
        item["待补链接"] = [p for p in item["待补链接"] if p not in got]
        if not item["待补链接"]:
            item["进度"] = "已完成"
            item.pop("待补链接")
    save_state(st)


async def check_in(sess, st, skip=()):
    links = {k: v for k, v in st.items() if v.get("进度") == "已发布（待补链接）" and k not in skip}
    for bid, item in links.items():
        try:
            await fill_links(sess, bid, item, st)
        except Exception as e:
            log(f"《{item['剧名']}》补链接出错：{e}")
    for bid, item in st.items():   # 发布了但回填失败的：用记下的链接重新回填
        if item.get("进度") != "已发布（回填失败）" or bid in skip:
            continue
        links = [v.get("链接") for v in (item.get("发布") or {}).values() if v.get("链接")]
        try:
            ok, msg = await with_tab(sess, lambda t, bid=bid, links=links: t.backfill(bid, links))
        except Exception as e:
            ok, msg = False, str(e)
        log(f"《{item['剧名']}》重新回填 {len(links)} 条链接：{'成功' if ok else '❌ 失败'}（{msg[:200]}）")
        if ok:
            item["进度"] = "已完成"
            item.pop("失败原因", None)
        save_state(st)
    todo = {k: v for k, v in st.items() if v.get("进度", "").startswith("待审核") and k not in skip}
    if not todo:
        return
    all_recs = await with_tab(sess, lambda t: t.my_aliases())
    recs = {(r["book_id"], r["alias_name"]): r for r in all_recs}   # 按 剧 + 别名 对应

    async def safe_finish(bid, item):
        try:
            await finish(sess, bid, item, st, recs.get((bid, item.get("别名"))) or {})
        except Exception as e:
            log(f"《{item['剧名']}》❌ 出错：{e}（下次检查接着处理）")
            save_state(st)
    await asyncio.gather(*(safe_finish(bid, item) for bid, item in todo.items()))


async def check():
    st = load_state()
    if not any(v.get("进度", "").startswith("待审核") or v.get("进度") in ("已发布（待补链接）", "已发布（回填失败）", "审核中")
               for v in st.values()):
        log("没有等审核的剧")
        return
    async with Session() as sess:
        await resume_unfinished(sess, st)
        await check_in(sess, st)


def show():
    for bid, v in load_state().items():
        print(f"{v['剧名']}（{bid}）：{v.get('进度')}  别名 {v.get('别名', '-')}  " + (f"原因：{v['失败原因']}  " if v.get("失败原因") else "")
              + "  ".join(f"{p} {r.get('链接') or r.get('结果', '')}" for p, r in (v.get("发布") or {}).items()))


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    dry = "--dry" in sys.argv
    if not args:
        sys.exit(__doc__)
    if args[0] in ("run", "check"):   # 同一时间只跑一个（定时检查和手动运行撞上会重复发布）
        import fcntl
        global _lock
        _lock = open(os.path.join(WORK_DIR, ".auto.lock"), "w")
        try:
            fcntl.flock(_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            sys.exit(f"[{time.strftime('%H:%M:%S')}] 另一个红果自动任务正在运行，这次跳过")
    if args[0] == "run":
        opt = dict(a[2:].split("=", 1) for a in sys.argv[1:] if a.startswith("--") and "=" in a)
        gender = opt.get("频道", DEFAULT_GENDER)
        plats = [p for p in re.split(r"[,，、 ]+", opt.get("平台", "")) if p in ALL_PLATS] or PLATS
        if gender not in GENDERS:
            sys.exit(f"频道只能是 {'/'.join(GENDERS)}")
        asyncio.run(run(int(args[1]) if len(args) > 1 else 1, dry, gender, plats))
    elif args[0] == "check":
        asyncio.run(check())
    elif args[0] == "list":
        show()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
