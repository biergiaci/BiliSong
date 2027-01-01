# BiliSong — B 站听歌助手

<img src="static/icon-512.png" width="96" alt="BiliSong 图标">

**把 B 站视频里的歌曲识别出来，整理并收藏到网易云音乐、QQ 音乐或酷狗音乐。**

支持 Windows 桌面版和 Android 独立版。粘贴视频链接、BV 号或分享文本，即可从标题、简介、置顶评论等文字中提取歌单；没有可用文字歌单时，再用音频识别兜底。

[下载最新版](https://github.com/biergiaci/BiliSong/releases/latest) · [MIT License](LICENSE)

## 下载

| 平台 | 下载文件 | 说明 |
| --- | --- | --- |
| Windows | Releases 中的 `BiliSong-*-windows.zip` | 源码运行包；需要 Python 3.10+，解压后双击 `启动.bat` |
| Android | Releases 中的 `BiliSongMobile-*.apk` | Android 7.0+，仅 `arm64-v8a`；独立运行，不需要电脑常开 |

所有版本都在 **[Releases](https://github.com/biergiaci/BiliSong/releases/latest)** 页面下载。首次启动会自动创建虚拟环境并安装依赖。

## 能做什么

- **文字优先，音频兜底**：从标题、简介、标签、置顶评论、评论和分 P 标题中提取歌单；文字里找不到可用歌曲时，再识别视频音轨。
- **音频扫描强度与长视频自动加密**：按视频时长均匀抽样，扫描强度分为快速 / 标准 / 细致；长视频会按视频时长自动增加段数，短/中视频分别最多抽样 6/12/18 段。任务支持显示进度、随时取消和超时停止。
- **三平台匹配**：网易云音乐、QQ 音乐、酷狗音乐并行搜索，按平台展示候选；可以单独换平台、换版本或重新匹配，不会因为一个平台出错就丢掉整首歌。
- **更准确的歌曲匹配**：兼容「歌名-歌手 / 歌手-歌名」、简繁体、合作歌手、OST、Live / 翻唱标记等写法，并优先把原唱排在前面。
- **直接保存到歌单**：勾选识别结果，登录对应音乐平台后写入已有歌单或新建歌单。登录状态位于本机，不会上传到其他服务器。
- **双端独立使用**：Windows 桌面窗口与 Android 独立应用各自保存设置和历史，手机端不需要连接电脑。

## 怎么用

1. **打开程序**：Windows 解压后双击 `启动.bat`；Android 安装 APK 后打开。
2. **粘贴内容**：输入 B 站视频链接、BV 号或分享文本，等待解析和识别完成。
3. **核对候选**：检查歌名、歌手和版本；有误时展开候选，直接换平台或换版本。
4. **保存歌单**：登录音乐平台，勾选歌曲，选择已有歌单或新建歌单。

> 音频识别针对**视频里的音轨**，不是麦克风听歌识曲。视频没有清晰音乐片段、平台曲库未收录或接口限流，都可能导致识别不到；页面会显示具体失败原因或受限提示。

## 注意事项

- 桌面版数据保存在项目根目录的 `data/`；Android 数据保存在应用私有目录。卸载或清除应用数据会清空手机端登录和历史。
- 桌面版与 Android 版互不同步；Android 版不是桌面端的遥控器。
- 音乐平台接口可能随时变化或触发风控；请遵守各平台用户协议，仅用于个人管理自己有权使用的账号和歌单。
- 音轨识别、扫码登录和歌单写入依赖 B 站及各音乐平台的在线接口，无法保证在所有账号或地区始终可用。

## 开发

需要 Python 3.10+：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

已安装依赖后也可以直接运行 `python app.py`。桌面窗口由 `desktop.pyw` 打开，默认服务地址为 `http://127.0.0.1:8765`。

运行测试：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

当前版本 2.6.2，后端 323 项单元测试通过。主要目录：`app.py` / `backend/` 为服务与识别链路，`static/` 为桌面和移动端页面，`android/` 为 Android 工程，`tests/` 为测试，`third_party/` 为第三方组件与许可证。

<details>
<summary>近期更新日志</summary>

- **2.6.0**：改进网易云、QQ 音乐与酷狗的歌曲召回和匹配排序；音频识别支持多源结果统计、限流退避与备用音源兜底；完善 Android 网络、下载和界面稳定性。
- **2.6.1**：匹配支持拉丁重音折叠与简繁归一，避免内嵌歌手字段误判；跨平台合并时严格命中优先于放宽候选；QQ 搜索不再伪造缺失的专辑/时长并支持同曲元数据回填；音频匹配增加时间预算与未完成标注，歌单保存移除固定 40 秒总超时；修复前端解析/取消/登录竞态，并加固任务历史、图片代理与远程图片读取边界。
- **2.6.2**：严格搜索改为强命中即停、弱命中继续尝试备选查询词；音频单曲结果按最可信的识曲目标重排原唱与翻唱，并保留全部平台候选；胜出结果缺少歌手时改用网易云指纹歌手信息。
- **2.5.7**：修复 Android 音频识别报错 `No module named 'numpy.core._multiarray_tests'`（打包时保留 NumPy 运行时依赖的测试扩展模块）；每段指纹窗口提升到 12 秒，网易云指纹请求改为全局每秒最多一次并支持限流重试；对翻唱、AI 翻唱、DJ 混音等候选增加惩罚排序。
- **2.5.6**：长视频音频识别自适应加密抽样（按扫描强度自动增加段数）；长视频置顶歌单续帖解析更完整；APK 体积从约 38.9 MB 缩减到约 24.7 MB。

</details>

<details>
<summary>Android 构建与打包</summary>

需要 JDK 17+（当前使用 JDK 21）、Android SDK platform 35 / build-tools 35+、Gradle 9.1.0、Python 3.12 64 位。

1. 在 `android/local.properties` 中指定构建用 Python 3.12，或设置环境变量 `CHAQUOPY_BUILD_PYTHON`：

   ```properties
   buildPython=C:/Python312/python.exe
   ```

2. 在 `android/keystore.properties` 中配置自己的签名密钥（不要提交到仓库）：

   ```properties
   storeFile=signing/bilisong-mobile.jks
   storePassword=你的密钥库密码
   keyAlias=你的别名
   keyPassword=你的密钥密码
   ```

3. 在项目根目录执行：

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\android\build.ps1
   ```

脚本会把根目录的 `app.py`、`backend/`、`static/` 同步到 `android/app/src/main/python/`，构建并校验签名，最后把 APK 输出到 `android/dist/` 和 `static/download/`。请勿直接修改 Android 工程中的同步副本。

构建脚本会优先使用项目旁 `tools/` 目录中的本机 JDK、SDK 和 Gradle 缓存，也可以通过 `-JavaHome`、`-Sdk`、`-Gradle` 参数显式指定。发布版本时同步修改 `app.py` 的 `APP_VERSION` 与 `android/app/build.gradle` 的 `versionName`，并递增 `versionCode`。

</details>

## 开源协议与免责声明

- 本项目以 [MIT License](LICENSE) 开源；`third_party/` 中的第三方组件保留各自许可证。
- 本项目为个人学习与自用工具，与哔哩哔哩、网易云音乐、QQ 音乐、酷狗音乐均无关联，也未获得其官方授权。
- 项目通过公开或非官方接口访问相关服务，因平台接口变化、风控或使用产生的账号及数据风险由使用者自行承担；软件按“现状”提供，不附带任何明示或暗示的担保。
