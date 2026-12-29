# BiliSong — B站识别歌曲收藏助手

<img src="static/icon-512.png" width="120" alt="BiliSong 图标">

一个开源的小工具：粘贴 B 站视频链接/分享文本，解析标题、简介和评论里的歌单；也可以直接识别视频里的音频，再把歌曲收藏到网易云音乐、QQ 音乐或酷狗音乐的歌单。

当前版本：**2.5.7** ｜ [MIT License](LICENSE)

现在有两个可以各自独立使用的形态：

- **Windows 桌面版**：本地启动的桌面窗口，负责识歌、候选核对与歌单写入。
- **Android 独立版**：手机 APK。自己的 Python 后端和界面都在手机里，不依赖电脑常开，也不需要用电脑扫码配对。登录、歌单、历史都保存在手机自己的应用数据里。

> 两个形态各自保存数据，互相同步需要以后另行实现。Android 版不是桌面端的遥控器。

---

## 功能

- 输入 B 站视频 URL、BV 号或分享文本，自动解析视频信息并选择封面。
- **文字优先**：智能模式先从标题、简介、标签、置顶评论、评论和分P标题中解析歌单，通常几秒完成；只有文字里没有可用歌单时才用音频兜底。
- **音频扫描强度与长视频自动加密**：「音频识别」和「智能」兜底会对长视频全片均匀抽样。扫描强度分快速/标准/细致：短/中视频分别最多抽样 6/12/18 段；长视频会按视频时长自动增加段数、保持均匀覆盖，细致抽样会全程加密，尽量覆盖整段歌单。短视频仍优先单次识曲；识别任务可随时取消，卡住或超时会自动停止。Android 版用 MediaCodec 在本机解码，不依赖 FFmpeg。
- **三平台匹配**：网易云音乐、QQ 音乐、酷狗概念版默认全选。各平台并行检索且互不阻塞，单个平台超时、风控或报错时只影响当前这首歌并自动采用其他平台结果，下一首歌仍会重新尝试该平台；匹配后可对任意一首歌独立更换平台/版本或重新搜索其他版本，也可在部分平台受限、任务失败或取消后保留原输入和设置重新匹配。
- **候选按平台分组**：每首歌曲显示当前匹配平台、各平台结果数量，候选下拉框按平台分组；没有候选的歌曲会禁用勾选。
- **脏歌名容错**：自动去掉 `.lrc` 等文件后缀、拆分 `fileEPlazma` 这类粘连英文、尝试去掉括号别名并简繁统一；兼容「歌名-歌手」和「歌手-歌名」两种歌单行格式（默认顺序没有可靠命中时自动交换歌名与歌手重试，并按平台原始字段核对方向）；无结果时自动用清洗后的歌名/歌手重搜，并过滤歌手不符或版本跑偏的候选。
- 三平台登录：网易云音乐（扫码或导入 Cookie）、QQ 音乐（扫码）、酷狗概念版（扫码）。账号面板与标题栏显示当前各平台昵称与登录状态。
- 登录状态和历史记录按平台隔离保存。历史页可按全部/网易云/QQ/酷狗筛选；旧版未带平台的历史按网易云兼容读取。
- 识别并勾选整批歌曲后，直接查看各平台歌单，选择已有歌单或新建歌单写入；不再有本地收藏、星标或“先收藏再保存”的多余步骤。
- 识别任务可随时手动取消；单平台搜索最多等 15 秒，卡住或超时会自动停止并保留取消/失败历史。
- 支持小写 `bv` 前缀输入；智能模式下文字歌单解析到歌曲但全部匹配不到候选时，会自动改用音频识别兜底。
- 手机窄屏界面和独立 Android App；Android 版保留返回键和系统分享入口。

> 音频识别针对**视频里的音轨**，不是麦克风录歌。识别准确性取决于视频里有没有清晰、足够的音乐片段、平台曲库是否收录。

## 更新日志

- **2.5.7**：修复 Android 2.5.6 音频识别报错 `No module named 'numpy.core._multiarray_tests'`（打包裁剪时保留 NumPy 运行时依赖的测试扩展模块）；长视频音频抽样更密、每段指纹窗口提升到 12 秒（例如 1433 秒视频细致抽样 120 段、约每 12 秒一段，4 小时视频快速/标准/细致预算上限 68/90/113 段）；网易云指纹请求改为全局每秒最多一次并支持限流重试/提前提示；对网易云返回的翻唱、AI 翻唱、DJ 混音和小时串烧候选项增加惩罚排序，避免把翻唱误当原曲导致 QQ/酷狗搜索不到。
- **2.5.6**：长视频音频识别自适应加密抽样（按扫描强度自动增加段数，4 小时视频约 84 / 125 / 166 段）；长视频置顶歌单续帖解析更完整；APK 体积从约 38.9 MB 缩减到约 24.7 MB。

---

## Windows 桌面版

### 下载与启动

在 [Releases](https://github.com/biergiaci/BiliSong/releases) 页面可以下载 Windows 桌面版压缩包和 Android APK。也可以直接克隆本仓库运行源码。

双击项目根目录的 **`启动.bat`**，或在终端里：

```powershell
.\.venv\Scripts\python.exe app.py
```

脚本会自动创建 `.venv`、安装依赖（使用阿里云 PyPI 镜像），然后启动桌面窗口。首次启动需要电脑已安装 Python 3.10 或更高版本，并且能访问互联网。

也可以直接运行：

```powershell
.\.venv\Scripts\python.exe .\desktop.pyw
```

桌面程序默认在本机 `127.0.0.1:8765` 提供服务。

### 桌面版界面

桌面版与手机版使用同一套配色和卡片样式，并针对电脑窗口做了适配：

- 顶栏带图标导航，支持在「识歌」「最近记录」之间快速切换。
- 搜索卡在最小窗口宽度下会自动把识别方式和操作按钮换行；输入框支持 `Ctrl + Enter` 快速识歌。
- 历史记录显示解析来源、状态和歌曲预览标签，点开后可继续换候选和保存歌单。
- 页脚和提示文案不再出现识别技术栈名称，统一说明识歌与歌单操作都在本机完成。

### 桌面版：下载手机版与手机浏览器访问

点桌面版右上角 **「下载手机版」**，弹窗会读取 `static/download/` 里版本号最高的 APK，显示版本、大小，并提供电脑下载按钮、手机下载二维码和下载页链接。源码仓库不包含二进制 APK；请从 Releases 下载后放到 `static/download/`，或自行构建。

- 手机与电脑不在同一局域网，或 DSH 文件卡片、局域网链接在手机上打不开时：在 `data/apk_mirror.txt` 第一行写入一个手机能访问的公网下载页地址（也可以用环境变量 `BILISONG_APK_PUBLIC_URL`）；弹窗二维码和「复制链接」会自动使用它。
- 没有配置公网下载页时，二维码退回使用同一 Wi-Fi 的局域网 `/download/apk` 地址。
- 弹窗底部的 **「用手机浏览器打开电脑版」** 可选功能仍保留：在同一 Wi-Fi 下扫码打开手机页面（局域网访问由访问码保护），不安装 App；它不是 Android 独立版的替代品，Android 独立版完全不需要它。

### 数据位置

桌面版的数据在根目录 `data/` 下，包括：

- `config.json`：各音乐平台的本地登录状态
- `history/`：分析历史（保存用户选择的匹配平台与每首歌的候选平台信息）
- `mobile_access.txt`：可选的手机浏览器访问码
- `apk_mirror.txt`：可选的手机版公网下载页地址（一行）

---

## Android 独立版

### 下载 / 安装

从 [Releases](https://github.com/biergiaci/BiliSong/releases) 下载 `BiliSongMobile-2.5.7.apk` 传到手机安装即可。自行构建时，安装包会输出到 `android/dist/` 和 `static/download/`（内容相同）。

桌面页面的「下载手机版」弹窗和 `/download/apk` 也会提供 `static/download/` 里最新的 `BiliSongMobile-*.apk`。电脑可以点弹窗里的下载按钮拿到 APK，再发送到手机；手机也可以扫描弹窗里的公网下载页二维码，或复制弹窗显示的公网链接打开下载页。把 APK 传到 Android 手机安装即可。

- 最低 Android 版本：Android 7.0（API 24）
- CPU 架构：`arm64-v8a`（为减小安装包体积，不再内置 `x86_64`）
- 首次联网需要手机能访问 B 站、各音乐平台和网易云识歌接口
- 发布版 APK 使用项目自己的签名密钥签名；签名密钥不会提交到仓库，自行构建时请生成并保管自己的 keystore

### 它怎么工作

- APK 内置 Python 3.12（Chaquopy）以及 FastAPI/Uvicorn、httpx、qrcode、cryptography、NumPy。网易云 AES 加密使用 cryptography，网易云和酷狗二维码直接生成 SVG，音乐平台封面直接上传原图，因此无需打包 Pillow、PyCryptodome 或图片缩放库。
- `MainActivity` 启动 `bilisong_server.start(data_dir)`：在手机本机回环地址 `127.0.0.1` 的临时端口启动后端，再让应用内 WebView 加载 `http://127.0.0.1:<端口>/m`。
- 后端只监听回环地址，里面没有「桌面配对」「扫码连接电脑」这类逻辑；手机不需要与电脑在同一局域网。
- 音频识别：`AudioDecoder.java` 用 `MediaExtractor` + `MediaCodec` 把 B 站音频流解码成 16 kHz 单声道 PCM，再交给 `backend/mobile_recognizer.py` 计算指纹、请求识歌接口并查找内置曲库。
- 数据目录由 `BILISONG_DATA` 环境变量指向应用私有存储：`/data/data/com.bilisong.mobile/files/data/`。卸载应用或清除应用数据会清空手机端登录和历史。
- 应用不索取录音权限，不做麦克风听歌识曲；识歌用的是 B 站视频音频流。

### 在 Android 上登录和写入

在 Android 应用内打开「音乐平台」，分别登录网易云、QQ 音乐、酷狗，然后在分析结果页面把歌曲写入已选歌单。登录与写入都在手机请求平台接口完成，不需要电脑在线。

各平台接口、登录状态和客户端版本可能随平台更新而变化；遇到风控或接口失效时，页面会给出对应的错误提示。请遵守平台用户协议，仅管理你自己有权使用的账号和歌单。

---

## 项目结构

```text
BiliSong/
├─ app.py                    # FastAPI 后端：解析、识歌、登录、歌单、历史
├─ desktop.pyw               # Windows 桌面窗口
├─ 启动.bat                  # Windows 一键启动
├─ requirements.txt          # 桌面版 Python 依赖
├─ backend/
│  ├─ bilibili.py            # B 站视频、音频、封面
│  ├─ parser.py              # 文本解析
│  ├─ recognizer.py          # 音频识别入口（桌面 / 移动端）
│  ├─ mobile_recognizer.py   # 移动端音频指纹、识歌和内置曲库
│  ├─ netease.py             # 网易云登录、歌单、写入
│  ├─ qqmusic.py             # QQ 音乐登录、歌单、写入（直接 httpx 实现）
│  └─ kugou.py               # 酷狗登录、歌单、写入
├─ static/
│  ├─ index.html / app.js / style.css     # 桌面端界面
│  ├─ mobile.html / mobile.css            # 独立版/移动端界面
│  ├─ app.js 等静态资源
│  └─ download/                           # 最新 APK 下载目录
├─ android/
│  ├─ app/src/main/java/...               # MainActivity、AudioDecoder
│  ├─ app/src/main/python/bilisong_server.py  # Android 专用服务入口；其余后端/static 由构建脚本同步
│  ├─ app/build.gradle                    # Chaquopy 打包配置
│  ├─ build.ps1                           # 一键同步、Gradle 构建、签名核验、分发 APK
│  └─ app/src/main/                       # Android 清单、布局、资源与 Java 源码
├─ tests/                                 # 后端单元测试
├─ third_party/                           # 内置的 resona 等第三方源码与许可证
├─ LICENSE                                # MIT License
└─ 启动.bat / requirements.txt             # Windows 一键启动与 Python 依赖
```

---

## 开发

### Python 桌面端

建议使用 Python 3.10+ 创建虚拟环境并安装依赖：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

基础语法/导入检查：

```powershell
.\.venv\Scripts\python.exe -m compileall -q app.py backend
```

运行测试：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

### Android 版

前置环境：

- JDK 17 或更高版本（项目当前使用 JDK 21）
- Android SDK：platform 35、build-tools 35+
- Gradle（项目当前使用 Gradle 9.1.0）
- Python 3.12 64 位（Chaquopy 构建用；不是桌面 `.venv` 的 Python）
- 首次构建需要能下载 Gradle/Android/Gradle 依赖

构建前需要在 `android/local.properties` 里指定本机的 Python 3.12 可执行文件（也可以设置环境变量 `CHAQUOPY_BUILD_PYTHON`）：

```properties
buildPython=C:/Python312/python.exe
```

签名配置从 `android/keystore.properties` 读取（该文件与 `android/signing/` 都不在仓库中）：

```properties
storeFile=signing/bilisong-mobile.jks
storePassword=你的密钥库密码
keyAlias=你的别名
keyPassword=你的密钥密码
```

可以用 JDK 自带工具生成自己的密钥：

```powershell
keytool -genkeypair -keystore android/signing/bilisong-mobile.jks -alias bilisong -keyalg RSA -keysize 2048 -validity 10000
```

在项目根目录执行：

```powershell
powershell -ExecutionPolicy Bypass -File .\android\build.ps1
```

脚本会：

1. 把根目录的 `app.py`、`backend/`、`static/` 同步进 `android/app/src/main/python/`（跳过 `__pycache__` 和 `static/download/`）；Android 专用的 `bilisong_server.py` 保留在该目录中，不参与覆盖。
2. 用 Gradle 执行 `assembleRelease`（Chaquopy 打包 Python 依赖与代码，release 构建使用 `android/signing/bilisong-mobile.jks`；同时启用原生库压缩存放，并运行 `android/prune_python_requirements.py` 裁剪第三方依赖中不参与运行的测试、文档和开发头文件）。
3. 用 SDK 里的 `apksigner` 校验签名。
4. 把 APK 复制为 `android/dist/BiliSongMobile-<版本>.apk` 和 `static/download/BiliSongMobile-<版本>.apk`，同时清理这两个目录里旧的 BiliSongMobile APK。

脚本会优先在项目旁边的 `tools/` 目录查找本机的 JDK/SDK/Gradle 缓存。也可以显式传参：

```powershell
powershell -ExecutionPolicy Bypass -File .\android\build.ps1 `
  -JavaHome "C:\Java\jdk-21" `
  -Sdk "C:\Android\Sdk" `
  -Gradle "C:\gradle\bin\gradle.bat"
```

构建前的关键改动请记得同步检查：根目录 `backend/`、`static/` 是源码，`android/app/src/main/python/` 是同步副本。直接修改 Android 副本会在下一次构建时被覆盖。

### 版本与下载

- 版本号在 `app.py` 的 `APP_VERSION` 和 `android/app/build.gradle` 的 `versionName` 中，需要同步修改；发布新 APK 时同时递增 `versionCode`。
- `/download/apk` 和「下载手机版」弹窗优先选择 `static/download/` 下版本号最高的 `BiliSongMobile-*.apk`；版本相同时取修改时间最新的文件。
- 旧的 1.4.0 配对版 APK、ZXing 依赖和手写 aapt2/d8 构建脚本已不在构建链路中；当前有效流程只有上面的 Gradle 构建脚本。

### 当前验证范围

- 2.5.7 后端单元测试共 148 项通过，覆盖文字匹配与搜索清洗、歌名/歌手顺序兼容、三平台搜索熔断与降级、酷狗/网易云/QQ 搜索结果解析、BV 输入、音频识别兜底、长视频覆盖规划与超时预算、网易云指纹限流/候选排序、置顶评论续帖解析、歌单保存失败处理和前端静态资源检查等。
- 桌面与手机页面共享同一套 API；页面不保存平台密码，登录态保存在本机 `data/` 或手机应用私有目录。
- QQ 音乐、酷狗、网易云的扫码登录与真实账号歌单写入依赖用户账号和平台实时风控，未在自动化测试中伪造真实登录态。
- Android 2.5.7 APK 完成 Gradle/Chaquopy 构建、签名校验和包内容检查（仅 `arm64-v8a`，约 25 MB）。

---

## 开源协议与致谢

- 本项目以 [MIT License](LICENSE) 开源。
- `third_party/resona/` 以 MIT License 引入，版权归 FloatingFaust (HerrFaustus) 所有，详见 `third_party/resona/LICENSE`。
- `third_party/bili2ncm-LICENSE.txt` 保留其原始 MIT 许可。

## 免责声明

- 本项目是个人学习与自用工具，与哔哩哔哩、网易云音乐、QQ 音乐、酷狗音乐均无任何关联，也未获得其官方授权。
- 本项目通过公开或非官方的接口访问上述服务，接口和客户端版本可能随时变化；请遵守各平台的用户协议与相关法律法规，仅用于个人管理自己的账号和歌单，不要用于批量抓取、商业用途或任何侵权用途。
- 因使用本工具产生的账号风险、平台风控或数据/歌单变化由使用者自行承担。软件按“现状”提供，不附带任何明示或暗示的担保。
