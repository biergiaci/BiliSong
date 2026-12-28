<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/banner-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="assets/banner-light.svg" />
    <img src="assets/banner-light.svg" alt="知音 · Resona" width="100%" />
  </picture>
</p>

<br/>

<h2 align="center">听见。找到。即刻响起。</h2>

<p align="center">
  刷视频、听片段、录屏收音，遇到那段抓耳的旋律——立刻找到真正的原曲，并直接从那一句开始播放。<br/>
  就算盖着解说、调快了倍速，或是你硬盘里珍藏的冷门原声，也能轻松找到。
</p>

<p align="center">
  <sub>
    <a href="LICENSE">MIT 协议</a> &nbsp;·&nbsp;
    免费开源 &nbsp;·&nbsp;
    14 国语言 &nbsp;·&nbsp;
    <a href="https://github.com/HerrFaustus/resona/actions/workflows/ci.yml">CI 全绿</a>
  </sub>
</p>

<p align="center">
  <a href="README.md">English</a> &nbsp;·&nbsp;
  <b>简体中文</b> &nbsp;·&nbsp;
  <a href="README.ja.md">日本語</a>
  &nbsp;&nbsp;&nbsp;|&nbsp;&nbsp;&nbsp;
  <a href="#三行命令即刻启程">快速上手</a> &nbsp;·&nbsp;
  <a href="#为每一段抓耳的旋律而生">为什么是知音</a> &nbsp;·&nbsp;
  <a href="#安静得像原生应用">界面体验</a> &nbsp;·&nbsp;
  <a href="#幕后原理与开发者规格">幕后原理</a>
</p>

<br/>

<p align="center">
  <img src="assets/screenshot-spectrum.png" alt="知音 · Resona — 找到那段抓耳旋律，直接从匹配处开播" width="98%" />
  <br/>
  <sub>
    贴上链接、拖入片段，或直接收音。找到原曲的瞬间直接定位到你听见的那一段——可随心切换波形或频谱，按住拖动就能循环单曲里最抓耳的几秒。
  </sub>
</p>

<br/>

---

<br/>

<h2 align="center" id="三行命令即刻启程">三行命令，即刻启程。</h2>

<p align="center">
  在你的电脑上本地运行。无需注册账号，无需配置密钥，装好即用。
</p>

```bash
git clone https://github.com/HerrFaustus/resona.git && cd resona
pip install -e ".[all]"
resona ui
```

<p align="center">
  <sub>
    自动打开 <code>http://127.0.0.1:8765</code> &nbsp;·&nbsp; 支持 Python 3.10+
  </sub>
</p>

<br/>

---

<br/>

<h2 align="center" id="为每一段抓耳的旋律而生">为每一段抓耳的旋律而生。</h2>

<p align="center">
  普通听歌识曲一遇到解说声或微变速就束手无策，甚至自信满满报一首错歌。<br/>
  知音把所有找歌途径摊开同时找，只在真正对上旋律的那一刻把原曲递到你面前。
</p>

<br/>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/bento-zh-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="assets/bento-zh-light.svg" />
    <img src="assets/bento-zh-light.svg" alt="知音核心体验：全网+本地同时找、告别错歌直达那一句、硬盘珍藏离线搜、解说倍速照样听清" width="100%" />
  </picture>
</p>

<br/>

---

<br/>

<h2 align="center" id="安静得像原生应用">安静得像原生应用。</h2>

<p align="center">
  克制的明暗双主题播放器，内置 14 国语言——<br/>
  不打扰、不喧宾夺主，只为你和好听的音乐让出舞台。
</p>

<br/>

<p align="center">
  <img src="assets/screenshot-light.png" alt="知音冰山白天模式：清爽找歌栏与 + 添加本地曲库" width="94%" />
  <br/>
  <sub><b>你的找歌来源，点一下就生效</b> — 单击启停任意来源，点 <code>+ 添加本地曲库</code> 可不断添加你电脑里的游戏原声与歌单目录。</sub>
</p>

<br/>

<p align="center">
  <img src="assets/screenshot-record.png" alt="一键录系统音频与麦克风" width="48%" />&nbsp;<img src="assets/screenshot-settings.png" alt="可选设置" width="48%" />
  <br/>
  <sub><b>顺手录下正在放的旋律</b>（录系统音频 / 录麦克风） &nbsp;&nbsp;·&nbsp;&nbsp; <b>可选扩展商用曲库与哼唱支持</b></sub>
</p>

<br/>

- **找到的瞬间，直达你心动的那一句。** 一旦找到真正的原曲，完整歌曲立刻在底部满宽播放器就绪，直接从绿色高亮的那一拍开始响起。
- **按住拖动，循环最抓耳的几秒。** 波形本身就是进度条——点哪跳哪，一键切换波形或频谱视图，**按住左右一拖就能单段循环**（点段外或按 `Esc` 恢复全曲播放）。
- **听见它的任何方式，丢进来就行。** 粘贴 B 站 / YouTube 链接（哪怕是手机 App 复制的杂乱分享文案）、拖进音视频文件、一次贴多条链接，或直接录下网页里正在播的声音。
- **长视频一整条出歌单。** 切到「整段歌单」，自动把长达几十分钟视频里的每首配乐按时间轴列出来。
- **找过的歌永远不会丢。** 每一次导入、录音与找到的原曲都会安安静静留在左侧列表里，随时回来再听。

<br/>

---

<br/>

<h2 align="center" id="幕后原理与开发者规格">幕后原理与开发者规格</h2>

<p align="center">
  好奇它如何在解说声里揪出原曲、怎么做到几乎零误报，或者想接入命令行、批量接口与 AI Agent？<br/>
  工程师关心的全部细节都收在下面。
</p>

<br/>

<details>
<summary><b>工作原理、来源层级与能力边界</b> &nbsp;—&nbsp; 多源并行竞速、本机波形验真与诚实边界</summary>

<br/>

搜索阶段通过 SSE 让云端曲库、社区线索与用户本地文件夹并行竞速；最终验真 **100% 在本机完成**，首个通过核验的来源绿光弹出并立即取消其余慢源。

| 层级 | 来源 | 运行位置 | 最擅长认什么 |
|---|---|---|---|
| **你的本地曲库** | 首页 `+ 添加本地曲库`（可不断添加） / `resona library add` | **100% 本地离线** | 游戏 OST 专辑、自购素材包、私人曲库 |
| **自带指纹引擎** | **Shazam**、**网易云** *（纯 Python，免 Node/Go/WASM）*、**AudD** | 云端查询 | 欧美流行与影视配乐 + 华语、日系 ACG、东方与游戏原声 |
| **扩展商用曲库** | **ACRCloud** *（选填个人密钥）* | 云端查询 | 补强商用/免版税配乐库 + **支持哼唱识别** |
| **社区线索挖掘** | **YouTube 官方配乐/章节** + **B 站评论/合集弹幕** | 云端查询 | 没进商用库的冷门拆包、同人二创与加长混音 |
| **本机声学裁判** | **120–5000 Hz 带通滑窗 NCC + 12 维 Chroma 旋律核验** | **100% 本地计算** | 拦截假匹配，核出毫秒区间、变速倍率和翻唱 |

**音频预处理与可视化细节：**
- 内置捆绑 `imageio-ffmpeg`（免装系统 `ffmpeg`）。
- 面对解说与剪辑视频自动启用立体声 `L−R` 居中人声相消、HPSS 谐波分离与 `0.90×–1.15×` 变速扫描。
- 本地曲库按 5 fps STFT Chroma（`float16`）增量索引进 SQLite（`local_library.db`），召回后用精确带通 NCC 验真。
- 双层 1D 波形（峰值 + RMS）与 48 频段 `45 Hz–7.8 kHz` 2D Log-Mel 语谱图支持 60fps 联动播放。

**四级结构化结论：**
- **`VERIFIED_MASTER`** · 确认原曲 — 与原曲母带精确到毫秒对齐。
- **`VERIFIED_MODIFIED`** · 加速 / 剪辑版原曲 — 同首母带做过变速，标出还原倍率（如 `1.10×`）。
- **`MELODY_MATCH`** · 翻唱、Live 或改编 — 录音波形不同，但主旋律高度吻合。
- **`CLUES_FOUND` / `UNIDENTIFIED`** · 暂未实锤 — 老实列出社区线索与已排除的假匹配，绝不硬凑。

> **诚实边界：** 没存进本地文件夹且评论区无人提过的冷门罐头商用音乐（配 ACRCloud 或把素材目录加进首页能大幅改善）、全网零线索的未公开私人拆包、未配 ACRCloud 时的清唱/哼唱，以及 DRM / 付费墙 / 需登录资源，均不在绕过或盲猜范围内。

</details>

<details>
<summary><b>支持的输入方式</b> &nbsp;—&nbsp; 链接、分享文案、14 种格式与多行批量</summary>

- **音视频链接**：B 站（`BV...`、`b23.tv` 短链、分 P `?p=3`、空降 `?t=125`）、YouTube（`youtube.com/watch`、`youtu.be`、`&t=`）及直链音频。
- **手机分享文案**：把 B 站/YouTube App 复制的整段杂乱分享文案直接贴进去，自动提取链接。
- **本地文件（14 种格式）**：`.mp3`、`.wav`、`.flac`、`.m4a`、`.aac`、`.ogg`、`.opus`、`.wma`、`.aiff`、`.aif`、`.webm`、`.mp4`、`.mkv`、`.mov`。
- **多行自动批量**：网页搜索框一次贴多条链接（每行一条），自动变成受控并发的批量队列。
- **实时录制**：抓取浏览器标签页/系统播放声（推荐 Chrome / Brave / Edge），或用麦克风收听外放。

</details>

<details>
<summary><b>CLI 命令速查</b> &nbsp;—&nbsp; 14 个子命令</summary>

```bash
# 快速识曲（自动识别 ?t= 空降时间、展开短链，或指定任意时间段）
resona "https://www.bilibili.com/video/BV1n14y1H7ao/"
resona "https://www.bilibili.com/video/BV1n14y1H7ao/?t=125" --duration 30
resona "https://www.bilibili.com/video/BV1n14y1H7ao/" --range 0:00-0:44.5 --export-clip ./intro.mp3 --report ./report.md
resona ./clip.mp4 --json                        # 纯 JSON 输出（默认隐藏本机绝对路径）

# 整段长音视频自动出时间轴歌单
resona tracklist "https://www.bilibili.com/video/BV1n14y1H7ao/" --step 45 --verify

# 本地私有参考曲库（100% 离线）
resona library add ~/Music/OST                  # 增量建立本地指纹索引
resona library list                             # 查看已配置目录与曲目数
resona library index                            # 增量重扫（只处理新增或改动文件）
resona library search ./clip.wav                # 纯离线检索 + 毫秒波形验真
resona library remove ~/Music/OST               # 移除目录并清理对应索引
resona ./clip.mp4 --offline --library-dir ~/Music/OST

# 偏好配置、服务与环境体检
resona config --lang zh-CN --theme auto
resona config --acrcloud-host identify-cn-north-1.acrcloud.cn \
              --acrcloud-key YOUR_KEY --acrcloud-secret YOUR_SECRET
resona ui                                       # 启动本地客户端 + API（127.0.0.1:8765）
resona serve --host 0.0.0.0 --port 8765 --api-key "your-secret"  # 远程安全批量服务
resona mcp                                      # 启动原生 MCP Server (stdio)
resona doctor                                   # 检查 ffmpeg、各引擎与缓存状态
resona cache info && resona cache clear         # 查看或清理 ~/.cache/resona

# 进阶单步拆分命令
resona ingest "<链接>" -o ./out --intro
resona separate ./audio.wav -o ./out --mode side|hpss|demucs
resona match ./audio.wav --engines shazam,ncm,acrcloud --speed-scan
resona clues "https://www.bilibili.com/video/BV1n14y1H7ao/"
resona verify ./clip.wav "https://www.youtube.com/watch?v=..."
```

单声道强解说人声可选装神经网络分离扩展：`pip install -e ".[speech]"`（启用 `--demucs`）。

</details>

<details>
<summary><b>HTTP / SSE 批量接口 &amp; 原生 MCP Server</b> &nbsp;—&nbsp; OpenAPI 文档、7 工具与 Agent Skill</summary>

无头启动接口服务（访问 `http://127.0.0.1:8765/docs` 可在线调试全部接口）：

```bash
resona serve --host 127.0.0.1 --port 8765 --concurrency 2
```

| 接口 | 方法 | 用途 |
|---|---|---|
| `/api/v1/identify` | `POST` | 提交单条识曲（`wait=true` 同步返回，支持 `engines`、`clues`、`library_dirs`、`offline`、`time_range`） |
| `/api/v1/batch` · `/batches/{id}` | `POST/GET` | 批量提交最多 100 条链接，SQLite 持久化 + 受控并发 + 可选 Webhook |
| `/api/v1/tracklist` · `/verify` | `POST` | 生成整段歌单，或独立对任意两段音频做波形验真 |
| `/api/v1/upload?register=1` | `POST` | 上传本地文件（最大 512 MB）并立即归档进左侧曲库 |
| `/api/v1/jobs/{id}/events` | `GET` | SSE 实时流（每源竞速 `source_state`、早期 `clip_ready` 波形、进度与 `done`） |
| `/api/v1/jobs/{id}/waveform` | `GET` | 带磁盘缓存的 1D 波形与 2D Log-Mel 语谱图数据（`source=track\|clip`） |
| `/api/v1/jobs/{id}/track` · `/clip` · `/report.md` | `GET` | 流式试听或下载原曲 MP3、输入片段 MP3、Markdown 报告 |
| `/api/v1/library` · `/pick-folder` · `/index` · `/remove` | `GET/POST` | 管理离线文件夹与系统选目录弹窗（远程模式自动 `403` 防越界） |
| `/api/v1/config` · `/health` | `GET/PUT` | 语言、主题、只写不回显的 ACRCloud 密钥与体检 |

**挂载原生 MCP Server（`resona mcp`）**——贴入 Antigravity / Claude Desktop / Cursor / Codex 配置：

```json
{
  "mcpServers": {
    "resona": {
      "command": "resona",
      "args": ["mcp"]
    }
  }
}
```

共暴露 **7 个结构化工具**：`identify_bgm`、`batch_identify_bgm`、`tracklist_bgm`、`verify_bgm_candidate`、`mine_bilibili_music_clues`、`index_local_music_library`、`check_resona_environment`。  
同时附带通用 Agent Skill：[`skills/resona/SKILL.md`](skills/resona/SKILL.md)。

</details>

<details>
<summary><b>常见问题与隐私安全</b> &nbsp;—&nbsp; 浏览器录音、自动播放、存储位置与安全守卫</summary>

- **为什么 Safari 点「录系统音频」不支持？**  
  Safari 的网页权限不开放抓取标签页/系统音频，请使用 **Chrome、Brave 或 Edge** 并在弹窗里勾选“共享音频”。
- **为什么偶尔命中后没有自动出声？**  
  命中后知音会自动跳到原曲绿段起点并尝试开播；若识别耗时较长触发了浏览器的自动播放限制，底部播放键会柔和脉冲高亮，点一下直接从匹配处开播。
- **我的配置、历史记录和缓存存在哪里？**  
  偏好保存在 `~/.config/resona/config.json`；音频缓存、历史记录（`jobs.db`）和本地曲库指纹（`local_library.db`）都在 `~/.cache/resona/`。
- **ACRCloud 密钥和本机目录安全吗？**  
  安全。`GET /api/v1/config` 与 `resona config --json` **绝不回传密钥明文**；以 `--host 0.0.0.0` 对外提供服务时，本机路径、本地曲库和选目录接口全部自动返回 `403`，配合 `--api-key` 进一步加锁。
- **麦克风模式能认哼唱吗？**  
  自带免费引擎只认外放原声；如需认清唱/哼唱，点首页虚线 **ACRCloud** 胶囊填上个人密钥（启用哼唱功能）即可。

</details>

<br/>

---

<p align="center">
  <sub>
    仅供个人音乐探索与素材溯源使用，仓库内不含任何受版权保护的音频样本与闭源二进制文件。<br/>
    致敬 <a href="https://github.com/Snoop2023/video-background-music-identification-skill">video-background-music-identification-skill</a>（<a href="THIRD_PARTY_NOTICES.txt">声明</a>） &nbsp;·&nbsp;
    <a href="LICENSE">MIT 协议</a> &nbsp;·&nbsp;
    <a href="CHANGELOG.md">更新日志</a>
  </sub>
</p>
