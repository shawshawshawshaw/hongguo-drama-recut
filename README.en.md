# hongguo-drama-recut

[简体中文](README.md) | **English**

A short-drama commentary recut + auto cover + auto publishing tool, built for promoting Hongguo short dramas. For learning and research only.

## Showcase

▶ **Watch the full sample videos online:** https://shawshawshawshaw.github.io/hongguo-drama-recut/

💬 **Questions / custom work / discussion:** scan the WeChat QR code in [Contact the author](#contact-the-author) at the end.

<img src="docs/gifs/guimi-yanhong.gif" width="270"> &nbsp; <img src="docs/gifs/beijing-hugu.gif" width="270">

Cover wall (8 sample dramas):

<table>
<tr>
<td align="center"><img src="docs/covers/bugei-liubaiwan.jpg" width="180"><br>不给六百万，中秋不回家</td>
<td align="center"><img src="docs/covers/buf-changning.jpg" width="180"><br>不负人间长宁</td>
<td align="center"><img src="docs/covers/qiansui-wuyou.jpg" width="180"><br>千岁无忧</td>
<td align="center"><img src="docs/covers/shixiong-fubao.jpg" width="180"><br>师兄，你的福报来了</td>
</tr>
<tr>
<td align="center"><img src="docs/covers/hunmi-liunian.jpg" width="180"><br>昏迷六年，我靠擦鞋救妈妈</td>
<td align="center"><img src="docs/covers/sangru-kaihuang.jpg" width="180"><br>桑葚归乡开荒记</td>
<td align="center"><img src="docs/covers/paohui-xueba.jpg" width="180"><br>炮灰学霸在线保命</td>
<td align="center"><img src="docs/covers/mengshou-gaozhuang.jpg" width="180"><br>猛兽齐告状，我居然听懂了</td>
</tr>
</table>

> Copyright of the sample footage belongs to the original rights holders. It is shown only to demonstrate what the tool produces.

The tool automates the following:

- Finds dramas on the Fanqie Creator Center (番茄达人中心) and downloads the first few episodes
- Transcribes dialogue locally with whisper.cpp
- Calls an LLM once to write the commentary plan and alias candidates
- Recuts, voices over and makes covers locally
- Publishes automatically to Douyin, Kuaishou and WeChat Channels
- Periodically checks alias review results and writes the video links back to the Fanqie Creator Center

Only the "write commentary, pick clips, write copy" step calls an LLM, and it sends dialogue text only. Each drama costs about 25k tokens. Everything else runs on your machine.

> Note: the tool targets Chinese platforms and Chinese-language content. Some command arguments, file names and output folders are in Chinese; they are kept as-is below so the commands work when copied.

---

## Features

- **Auto drama discovery**: picks dramas you have not done yet from Fanqie Creator Center → Hongguo Manju → Newly Listed. Filter by female-oriented, male-oriented or all channels, and de-duplicate against the auto log and alias application records.
- **Download**: downloads the first `max_episodes` episodes (10 by default). Dramas with too few free episodes are skipped.
- **Transcription**: runs locally with whisper.cpp (`whisper-cli` + a ggml model) to get per-line timestamps. Results are cached, so reruns do not transcribe again.
- **AI commentary and aliases**: calls an OpenAI-compatible Chat Completions endpoint (`api_url` in `config.json`; any compatible service works) to generate:
  - Commentary script and clip list
  - On-screen annotations
  - 4–5 character alias candidates
  - Title, description, hashtags and pinned comment
- **Recut**:
  - Visual style:
    - Commentary alternates with original dialogue.
    - Unified color grading, sped up to 1.05×.
    - Red callout annotations pop up on key moments.
  - Commentary subtitles:
    - Original subtitles are blurred while commentary plays.
    - Commentary subtitles are large text, one sentence per line.
  - Landscape / portrait handling:
    - Landscape source: original frame centered.
    - Portrait source: original frame fills the screen.
    - Source orientation is detected automatically.
  - Audio and ending:
    - Background music is ducked underneath.
    - The video ends with a call-to-action screen and voice-over.
- **Two TTS engines**:
  - Cloud: edge-tts (Microsoft online voices; free but unofficial and may be refused).
  - Local: Kokoro (`tts/local_tts.py`, a local service).
  - edge-tts is used first. On 403 or repeated failures it switches to local Kokoro automatically.
- **Covers**:
  - Picks the sharpest frame near the high-impact moment chosen by the AI.
  - Style: large title text + red subtitle bar.
  - Generates three sizes at once: portrait 3:4, landscape 4:3, full-screen 9:16.
- **Multi-platform auto publishing**:
  - Uses Playwright to drive a dedicated Chrome profile and fill in forms step by step.
  - Supports Douyin, Kuaishou and WeChat Channels, publishing to all three in parallel.
  - Sets the cover and the "AI-generated content" declaration automatically.
  - The Fanqie Creator Center is used to apply for aliases and write back post links.
- **Scheduled review checks and link write-back**:
  - Runs `auto.py check` on a schedule via launchd.
  - Alias approved: publishes and writes back the video link.
  - Alias rejected: reapplies with a backup alias and re-renders the video.
- **Multiple versions**: `multi.py` produces 1–20 short commentaries for the same drama in one go. Each has a different narrative structure and voice, while sharing the same transcription and alias.

---

## Pipeline

    ┌──────────────────────────────┐
    │ Fanqie Creator Center →      │  auto.py run
    │ Hongguo Manju, Newly Listed  │  (de-dup via 自动记录.json / alias records)
    │ pick dramas not done yet     │
    └──────────────┬───────────────┘
                   ▼
    ┌──────────────────────────────┐
    │ Download first N episodes    │  → work_dir/<drama>/
    └──────────────┬───────────────┘
                   ▼
    ┌──────────────────────────────┐
    │ whisper.cpp local transcribe │  → <drama>_推广/分析/ (cached)
    └──────────────┬───────────────┘
                   ▼
    ┌──────────────────────────────┐
    │ LLM (single call)            │  commentary plan + clip list + aliases
    │                              │  + title / description / hashtags
    └──────────────┬───────────────┘
                   ▼
    ┌──────────────────────────────┐
    │ Apply for alias on Fanqie    │  post type "解说混剪"; tries AI aliases in
    │                              │  order, falls back to platform suggestions
    └──────────────┬───────────────┘
                   ▼
    ┌──────────────────────────────┐
    │ Recut + TTS + cover          │  make_cuts.py / cover.py
    │                              │  TTS: edge-tts ──fail/403──▶ local Kokoro
    └──────────────┬───────────────┘
                   ▼
    ┌──────────────────────────────┐
    │ Wait for manual alias review │  launchd runs auto.py check periodically
    └──────┬───────────────┬───────┘
   approved│               │rejected
           ▼               ▼
    ┌──────────────┐ ┌─────────────────────────┐
    │ 发布.py      │ │ Reapply with backup     │
    │ Channels /   │ │ alias and re-render     │
    │ Kuaishou     │ └─────────────────────────┘
    │ (/ Douyin)   │
    └──────┬───────┘
           ▼
    ┌──────────────────────────────┐
    │ Write video links back to    │
    │ alias application records    │
    └──────────────────────────────┘

You can also go fully manual: prepare a folder of episode videos yourself, render with `engine.py`, then publish with `发布.py`.

---

## Directory structure

    hongguo-drama-recut/
    ├── engine.py               Single drama: transcribe → AI analysis → recut → cover → copy (optional auto publish)
    ├── auto.py                 Fully automatic: find → download → apply alias → render → check review → publish → write back
    ├── multi.py                Multi-version: N short commentaries in different styles for one drama
    ├── make_cuts.py            Cut and join per cuts.json: grading, subtitles, voice-over, music, ending CTA
    ├── cover.py                Auto-pick frames and generate covers in three sizes
    ├── 发布.py                 One-click publishing (Douyin / Kuaishou / WeChat Channels) and platform login management
    ├── tts/
    │   └── local_tts.py        Local Kokoro TTS service (started in the background on first use)
    ├── launchers/              macOS launchers and scheduled-task examples
    │   ├── hongguo-check.plist.example   Example launchd config for review checks
    │   └── *.applescript                 Double-click launcher sources (set projectDir, then export as an app)
    ├── fonts/                  Font folder (put NotoSansCJKsc-Black.otf here yourself)
    ├── music/                  Background music folder (add royalty-free music; leave empty for none)
    ├── config.example.json     Config template; copy to config.json and fill in
    ├── requirements.txt        Python dependencies
    ├── .gitignore
    ├── LICENSE
    ├── README.md               Chinese README
    └── README.en.md            English README

These are created by you or generated at runtime, and are not tracked in git:

- `config.json`: your actual config.
- `models/`: whisper model files.
- `workspace/`: default work_dir for run outputs.
- `浏览器数据/` (browser data): the dedicated Chrome profile used for publishing, holding each platform's login state.

---

## Supported platforms

- **macOS (Apple Silicon)**: tested and working.
- **Linux**: should work but not fully tested; install ffmpeg, Chrome, CJK fonts etc. yourself.
- **Windows**: native use is not supported yet; WSL2 is recommended.

Reasons:
- `fcntl` file locks (`make_cuts.py`, `tts/local_tts.py`, `auto.py`) are not available on Windows.
- "Import login from Chrome" in `发布.py` relies on the macOS Keychain (`security` command).
- `make_cuts.py` falls back to macOS `say` for voice-over when edge-tts fails.
- Launchers are AppleScript and scheduled tasks use launchd.

## Requirements and installation

### 1. Base environment

- **Python 3**
- **macOS**:
  - Launchers (AppleScript) and scheduled tasks (launchd) only work on macOS.
  - Some features rely on built-in macOS commands: `say` (fallback voice-over when edge-tts fails, voice Tingting) and `security` (used by `发布.py import` to read Chrome's decryption key from the Keychain). These two features are unavailable on other systems.
  - The core scripts run from the command line; the cross-process voice-over lock depends on `fcntl`, so a Unix-like system is required.
- **ffmpeg / ffprobe**: must be on PATH. Install with Homebrew:

      brew install ffmpeg

- **Font**: subtitles and covers use Noto Sans CJK SC Black. The file must be named `NotoSansCJKsc-Black.otf` and placed in `fonts/` at the repo root (`fonts/NotoSansCJKsc-Black.otf`). Commentary subtitles are rendered by ffmpeg/libass, which looks the font up by the name "Noto Sans CJK SC Black", so you also need to install it system-wide (on macOS, double-click the font file). Noto Sans CJK SC is licensed under the SIL Open Font License 1.1 and is free to use and redistribute. The font is not bundled with this repo; download it from https://github.com/notofonts/noto-cjk

### 2. whisper.cpp

1. Build or install whisper.cpp following its official instructions to get the `whisper-cli` executable.
2. Make it findable, either:
   - Put it on PATH, or
   - Set its absolute path in `whisper_cli` in config.json.
3. Download a ggml model such as `ggml-large-v3-turbo.bin` into `models/` at the repo root:

       mkdir -p models
       # put the downloaded ggml-large-v3-turbo.bin into models/

   If you keep it elsewhere, change `whisper_model` in config.json.

### 3. Python dependencies and browser

    cd /path/to/hongguo-drama-recut
    pip install -r requirements.txt
    playwright install chromium

### 4. Local Kokoro TTS (optional)

Local TTS is the backup engine when edge-tts is unavailable. The service script is `tts/local_tts.py`.

- **Install dependencies**: install `kokoro` and its dependencies (including model-related ones) separately, ideally in a dedicated virtual environment.
- **Choose the interpreter**: set that environment's Python path in `local_tts_python` in config.json. If empty, the service starts with the interpreter running the current script.
- **How it runs**:
  - The service starts in the background the first time local voice-over is needed.
  - It exits after 30 minutes idle.
  - The log is `local_tts_server.log` in the system temp folder (`$TMPDIR/local_tts_server.log`).
- **Pin an engine**:
  - Local only: set `TTS_ENGINE` at the top of `make_cuts.py` to `"local"`.
  - Microsoft only: set it to `"edge"`.

---

## Configuration

Copy the template and fill it in:

    cp config.example.json config.json

Without config.json, the main scripts print a message asking you to copy config.example.json to config.json, then exit.

All relative paths in the config are resolved against the **repo root**.

| Field | Default / placeholder | Description |
| --- | --- | --- |
| `api_url` | `"https://your-llm-endpoint.example.com/v1/chat/completions"` | OpenAI-compatible Chat Completions endpoint |
| `api_key` | `"sk-your-api-key"` | Key for that endpoint; use your own and never commit it |
| `model` | `"your-model-name"` | Model name to use |
| `whisper_model` | `"models/ggml-large-v3-turbo.bin"` | whisper.cpp ggml model file; relative to the repo root |
| `whisper_cli` | `"whisper-cli"` | whisper.cpp executable name (on PATH) or absolute path |
| `max_episodes` | `10` | Maximum number of leading episodes to read per drama |
| `tts_voice` | `"zh-CN-YunxiNeural"` | Voice for commentary and voice-over (edge-tts voice name); for a female voice use `zh-CN-XiaoxiaoNeural` |
| `work_dir` | `"workspace"` | Root folder for run outputs, relative to the repo root, created if missing; holds downloaded episodes, the `<drama>_推广` output folders, 自动记录.json, alias de-dup records, logs, etc. |
| `local_tts_python` | `""` | Python interpreter for the local Kokoro TTS service; empty means the interpreter running the current script (`sys.executable`) |

Editing parameters such as color grading, speed, music volume, narration speed and TTS engine are not in config.json; they are constants at the top of `make_cuts.py` that you can change as needed.

---

## Usage

Run all commands from the repo root:

    cd /path/to/hongguo-drama-recut

### 1. Single drama: engine.py

    python3 engine.py <video_folder> <drama_name> [approved_alias] [--publish] [--plan-only]

**Arguments**

| Argument | Description |
| --- | --- |
| `<video_folder>` | Folder of episode videos. Episode numbers are read from the digits in file names; `第1集.mp4`, `1.mp4`, `EP01.mp4` etc. all work; supports mp4 / mov / mkv |
| `<drama_name>` | Drama name, used for the output folder and copy |
| `[approved_alias]` | An alias that has already passed review (optional) |
| `--publish` | Publish to Douyin, Kuaishou and WeChat Channels after rendering; only publishes when an approved alias is given |
| `--plan-only` | Only transcribe and run AI analysis (including alias candidates) without rendering; used by the auto-discovery flow |

**Without an alias**

1. After AI analysis, the terminal lists alias candidates and writes them to `别名候选.txt` (alias candidates).
2. You can submit an alias on the Fanqie Creator Center first, then come back and enter the candidate number or the alias you actually submitted.
3. Rendering starts after you press Enter.

**Reusing the previous analysis**

- Running again with the same drama name (e.g. with a new alias) reuses the previous analysis: no extra tokens, same clips.
- To let the AI pick clips again, delete `分析/plan.json` and rerun.

**Fine-tuning clips**

Edit the timestamps in `cuts.json`, then re-cut on its own:

    python3 make_cuts.py <cuts.json> [index...]

### 2. Multiple versions: multi.py

    python3 multi.py <video_folder> <drama_name> <alias> <count>

- **Output**: 1–20 short commentaries in one run, 30–60 seconds each. Narrative structures (chronological, flashback, cliffhanger, rapid-fire highlights, interleaved, etc.) are paired with different narration voices, with no duplicates.
- **Plan cache**: each version's AI plan is saved as `分析/plan_v01.json` etc., so reruns cost no tokens.
- **Rewrite one version**: delete the matching `plan_vXX.json` and rerun.

### 3. Fully automatic discovery and promotion: auto.py

    python3 auto.py run [count] [--频道=女频|男频|全部] [--平台=视频号,快手,抖音]
    python3 auto.py check
    python3 auto.py list

Option values: `--频道` (channel) = `女频` female-oriented | `男频` male-oriented | `全部` all; `--平台` (platforms) = `视频号` WeChat Channels, `快手` Kuaishou, `抖音` Douyin.

**Subcommands**

- `run`:
  - Finds newly listed dramas you have not done, then downloads, applies for aliases and renders them in turn.
  - Publishes and writes back links once the alias is approved.
  - By default does 1 female-oriented drama and publishes to WeChat Channels and Kuaishou. Douyin is strict about off-site traffic, so it is off by default.
- `check`: checks alias review results.
  - Approved: publishes and writes back the video link.
  - Rejected: reapplies with a backup alias and re-renders.
- `list`: shows how far each drama has progressed.

**Dry-run mode**

With `--dry`, the program only goes as far as filling in the alias form without submitting it, which is handy for checking the flow.

**Prerequisite**

Log in to Fanqie, Kuaishou, WeChat Channels etc. first with `发布.py login` (see the next section).

### 4. Publishing and login: 发布.py

    python3 发布.py login [抖音 快手 视频号 番茄]
    python3 发布.py import
    python3 发布.py status
    python3 发布.py link <output_folder>
    python3 发布.py fixcover <output_folder>
    python3 发布.py <output_folder> [抖音 快手 视频号] [--dry] [--headless] [--force]

Platform arguments: `抖音` Douyin, `快手` Kuaishou, `视频号` WeChat Channels, `番茄` Fanqie Creator Center.

**Login**

- `login`: opens each platform's dashboard for QR-code login. Without platform arguments it logs in to the three publishing platforms. `番茄` is the Fanqie Creator Center, needed for auto discovery and alias applications.
- `import`: imports the WeChat Channels login from your everyday Chrome, no QR scan needed; import again when it expires. Douyin and Kuaishou do not support import (sessions are bound to the device and imported ones are invalidated by risk control); use `login 抖音 快手` to scan instead.
- `status`: shows the login status of each platform.

**After publishing**

- `link`: fetches links for Kuaishou and WeChat Channels posts that published successfully and writes them to `发布记录/记录.json`.
- `fixcover`: switches the cover of a published WeChat Channels post back to the generated 3:4 cover.

**Publishing options**

- Pass an output folder to publish it. Without platform arguments, all three platforms are used.
  - `--dry`: fill in forms without clicking publish, then take screenshots.
  - `--headless`: hide the browser window.
  - `--force`: publish again to platforms that already succeeded. They are skipped by default to avoid duplicates.
- Only output folders with "one finished video per folder" can be published.

**Where login state is stored**

Login state lives in `浏览器数据/` at the repo root. It is a dedicated Chrome profile and does not affect your everyday Chrome.

### 5. Scheduled checks with launchd (macOS)

Use `launchers/hongguo-check.plist.example` to have the system run `auto.py check` periodically. Alias review is done by humans (roughly 8:00–22:00), so checking every 30 minutes is recommended.

1. Copy the example and replace the placeholders:
   - Project path, e.g. `/path/to/hongguo-drama-recut`
   - Python interpreter path
   - Log path (ideally under work_dir)
   - Label, e.g. `com.example.hongguo-check`
2. Install and start:

       cp launchers/hongguo-check.plist.example "$HOME/Library/LaunchAgents/com.example.hongguo-check.plist"
       # edit the file and replace the placeholder paths
       launchctl bootstrap gui/$(id -u) "$HOME/Library/LaunchAgents/com.example.hongguo-check.plist"

3. To stop the scheduled checks:

       launchctl bootout gui/$(id -u)/com.example.hongguo-check

### 6. Double-click launchers (macOS)

The `.applescript` files in `launchers/` are the sources of the double-click launchers.

1. Open one in Script Editor and change the `projectDir` placeholder to your repo path (e.g. `/path/to/hongguo-drama-recut`).
2. Choose File → Export, set File Format to Application, and export. You can then double-click it to run.
3. It asks you to choose the episode folder and enter the drama name and alias. A Terminal window shows progress, and the output folder opens when rendering finishes.
4. On first run macOS may ask whether to allow controlling Terminal; click Allow.

---

## Output

All run outputs are under `work_dir`, by default `<repo root>/workspace/`. The code is the source of truth for exactly how each file is generated.

    workspace/
    ├── 自动记录.json            auto.py progress per drama, keyed by book_id; also used for de-dup
    ├── alias / de-dup records   Alias application records (generated by the code)
    ├── 自动检查.log             Scheduled check log (path set in the launchd config)
    ├── <drama>/                 Automatically downloaded first N episodes
    └── <drama>_推广/            Promotion output
        ├── 成片/                Finished vertical commentary video (about 5–7 minutes for a single drama)
        ├── 封面/                Three covers: portrait 3:4, landscape 4:3, full-screen 9:16
        ├── 别名候选.txt         AI alias candidates when no alias was given
        ├── 发布文案.txt         Final alias, pinned comment, title, description, hashtags
        ├── publish.json         Title, description, hashtags etc. for publishing (generated by the code)
        ├── cuts.json            Clip list; edit and re-cut with make_cuts.py
        ├── 分析/                Transcription cache and AI plans (plan.json, plan_vXX.json)
        ├── 发布记录/            Publishing records (记录.json) and screenshots
        └── 多版本/              Output of multi.py
            ├── v01/, v02/ …     Each version's own 成片/, 封面/, publish.json, cuts.json
            └── 版本说明.txt     Summary of all versions

**Background music**

Put a few royalty-free tracks (mp3 / m4a / wav) into `music/` at the repo root; each video picks one at random. If the folder is empty, no music is added.

---

## Notes

- **Always make original commentary and transformative content.** Platforms may treat plain clip stitching or reposting as infringement and block or throttle it. The tool is designed around commentary linking original clips, but you are responsible for whether the final content complies.
- **Check copyright and licensing yourself.** You need to confirm the rights to all footage, dialogue, music, fonts etc. you use.
- **Platform rules change.** If page layouts, risk-control policies or review rules change, auto discovery, alias applications and publishing may break. Supervise the results; do not batch-publish unattended.
- **edge-tts is not an official API.** It may refuse service (403) at any time, in which case the program switches to local Kokoro. Set up local TTS for stable use.
- **Protect your keys and login data.** `config.json`, `浏览器数据/` and `workspace/` contain keys, login state or run data. Never commit them to a public repo.
- **This project is for learning and research only. Users bear all responsibility arising from its use.**

---

## Contact the author

If you run into problems, want custom features, need a similar automation tool, or just want to chat, scan the QR code to add me on WeChat (note "GitHub"), or join the group.

<table>
<tr>
<td align="center"><img src="docs/contact/wechat.jpg" width="200"><br>Personal WeChat (questions / custom work)</td>
<td align="center"><img src="docs/contact/wechat-group.jpg" width="200"><br>WeChat group</td>
</tr>
</table>

> The group QR code is valid for 7 days. If it has expired, add the personal WeChat and you will be invited.

## Friendly links

[LINUX DO](https://linux.do) — a new ideal community.

## License

This project is open-sourced under the MIT License. See [LICENSE](LICENSE).
