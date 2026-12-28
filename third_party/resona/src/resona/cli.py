"""Quality-of-life CLI entrypoint for `resona` (standalone waveform-verified music identifier).

Supports both zero-friction direct usage:
    resona "https://www.bilibili.com/video/BV1n14y1H7ao/"
and composable subcommands for scripts & any AI agent harness:
    resona run | tracklist | ingest | separate | match | clues | verify | cache | doctor
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import shutil
import sys
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Sequence

from rich.console import Console
from rich.table import Table

from resona import __version__
from resona.audio import (
    create_hpss_harmonic,
    create_side_channel_karaoke,
    demucs_available,
    separate_no_vocals,
)
from resona.cache import cache_stats, clear_cache
from resona.clues.bilibili import mine_bilibili_clues
from resona.config import (
    SUPPORTED_LANGS,
    SUPPORTED_THEMES,
    get_local_library_dirs,
    load_config,
    redact_config_for_api,
    save_config,
)
from resona.library import (
    get_library_stats,
    index_local_library,
    prune_library_directory,
    search_local_library,
)
from resona.media import (
    download_candidate_audio,
    get_audio_metadata,
    ingest_media,
    parse_range,
    parse_timecode,
    resolve_ffmpeg,
    resolve_ffprobe,
)
from resona.pipeline import run_pipeline
from resona.providers import build_providers, run_fingerprint_scan
from resona.report import render_markdown_report, render_rich_report, render_rich_tracklist
from resona.tracklist import build_tracklist
from resona.verify import verify_candidate

SUBCOMMANDS = {
    "run",
    "tracklist",
    "ingest",
    "separate",
    "match",
    "clues",
    "verify",
    "library",
    "cache",
    "config",
    "ui",
    "serve",
    "mcp",
    "doctor",
}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="resona",
        description=(
            "resona — 不依赖 AI、傻瓜直观、全覆盖、带本地波形铁证验真的视频 BGM 识别工具。\n"
            "最简用法: resona \"<B站/YouTube链接(支持?t=与短链)、分享文案或本地视频文件路径>\""
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command")

    # 1. run (default shortcut target)
    p_run = sub.add_parser("run", help="一键全流程识曲（自动裁剪 + 多引擎 + 去人声路由 + 社区线索 + 波形验真）")
    p_run.add_argument("target", help="B站/YouTube 链接（自动认 ?t= 与 b23.tv 短链）、BV号、分享文案或本地音视频")
    p_run.add_argument("--intro", action="store_true", help="强制自动静音检测定位片头曲（覆盖链接中的 ?t=）")
    p_run.add_argument("--range", dest="time_range", help="时间区间，如 0:00-0:44.5 或 1:10-1:40")
    p_run.add_argument("--start", help="起始时间（秒或 mm:ss）")
    p_run.add_argument("--end", help="结束时间（秒或 mm:ss）")
    p_run.add_argument("--duration", type=float, help="截取时长（秒）")
    p_run.add_argument("--engines", default=None, help="指纹引擎列表，逗号分隔 (shazam,ncm,acrcloud,audd；默认自动启用已配置的引擎)")
    p_run.add_argument(
        "--library-dir",
        dest="library_dirs",
        action="append",
        help="附加本地私有参考曲库目录（可多次指定，离线波形优先匹配）",
    )
    p_run.add_argument("--offline", action="store_true", help="纯离线模式：仅检索本地私有参考曲库，不发起任何云端请求")
    p_run.add_argument("--no-speed-scan", action="store_true", help="关闭原速失败后的变速兜底扫描")
    p_run.add_argument("--no-hpss", action="store_true", help="关闭 HPSS 去噪兜底")
    p_run.add_argument("--no-side", action="store_true", help="关闭居中人声相消 (L-R) 自动兜底")
    p_run.add_argument("--side", action="store_true", help="直接优先启用零依赖居中人声相消 (L-R) 轨识曲")
    p_run.add_argument("--demucs", action="store_true", help="启用可选 Demucs 本地去人声（需安装 resona[speech]）")
    p_run.add_argument("--no-clues", action="store_true", help="关闭 B站/YouTube 社区与元数据线索挖掘")
    p_run.add_argument("--no-auto-search-clues", action="store_true", help="仅展示线索，不自动拉取候选原曲验真")
    p_run.add_argument("--max-clue-candidates", type=int, default=5, help="线索自动波形验真最多尝试的候选数")
    p_run.add_argument("--no-cache", action="store_true", help="禁用 ~/.cache/resona 本地音频缓存")
    p_run.add_argument("--export-clip", type=Path, help="将剪好的纯净音频导出到指定路径 (.mp3 或 .wav)")
    p_run.add_argument("--report", type=Path, help="导出 Markdown 格式证据报告到指定路径")
    p_run.add_argument("--work-dir", type=Path, help="保留中间文件的工作目录（默认使用临时目录并自动清理）")
    p_run.add_argument("--json", dest="as_json", action="store_true", help="stdout 仅输出严格 JSON（适合脚本/AI Agent）")
    p_run.add_argument("--include-paths", action="store_true", help="JSON 输出中包含本地绝对路径（默认脱敏）")

    # 2. tracklist
    p_tl = sub.add_parser("tracklist", help="扫描长视频/音乐串烧并生成带时间轴的全片 BGM 歌单")
    p_tl.add_argument("target", help="URL / BV号 / 本地长视频或长音频")
    p_tl.add_argument("--range", dest="time_range", help="限定扫描区间 START-END")
    p_tl.add_argument("--start", help="起始时间")
    p_tl.add_argument("--end", help="结束时间")
    p_tl.add_argument("--step", type=float, default=35.0, help="采样步长（秒，默认 35）")
    p_tl.add_argument("--window", type=float, default=12.0, help="每段识别窗口长度（秒，默认 12）")
    p_tl.add_argument("--max-segments", type=int, default=24, help="最多扫描的分段数（默认 24）")
    p_tl.add_argument("--engines", default="shazam,ncm")
    p_tl.add_argument("--verify", action="store_true", help="对识别出的每首曲目额外下载原曲做本地波形验真")
    p_tl.add_argument("--no-cache", action="store_true")
    p_tl.add_argument("--json", dest="as_json", action="store_true")

    # 3. ingest
    p_ing = sub.add_parser("ingest", help="仅下载并裁剪出纯净音频（含静音自动定位片头与 ?t= 识别）")
    p_ing.add_argument("target", help="URL / BV号 / 本地文件")
    p_ing.add_argument("-o", "--output-dir", type=Path, required=True, help="输出目录")
    p_ing.add_argument("--intro", action="store_true", help="自动检测片头静音切点")
    p_ing.add_argument("--range", dest="time_range", help="时间区间 START-END")
    p_ing.add_argument("--start", help="起始时间")
    p_ing.add_argument("--end", help="结束时间")
    p_ing.add_argument("--duration", type=float, help="时长（秒）")
    p_ing.add_argument("--no-cache", action="store_true")
    p_ing.add_argument("--json", dest="as_json", action="store_true")

    # 4. separate
    p_sep = sub.add_parser("separate", help="音频预处理：HPSS 去噪 / L-R 零依赖居中人声相消 / Demucs 去人声")
    p_sep.add_argument("audio", type=Path, help="输入音频文件")
    p_sep.add_argument("-o", "--output-dir", type=Path, required=True)
    p_sep.add_argument("--mode", choices=("hpss", "side", "demucs"), default="hpss")
    p_sep.add_argument("--margin", type=float, default=6.0, help="HPSS margin 参数")
    p_sep.add_argument("--device", choices=("auto", "cpu", "cuda", "mps"), default="auto")

    # 5. match
    p_mat = sub.add_parser("match", help="对本地音频运行多引擎滑窗指纹识别")
    p_mat.add_argument("audio", type=Path, help="输入音频文件")
    p_mat.add_argument("--engines", default="shazam,ncm")
    p_mat.add_argument("--speed-scan", action="store_true", help="启用变速兜底扫描")
    p_mat.add_argument("--upload-date", help="视频上传日期 YYYYMMDD（用于拦截发行日期晚于视频的误报）")
    p_mat.add_argument("--json", dest="as_json", action="store_true")

    # 6. clues
    p_clu = sub.add_parser("clues", help="挖掘 B 站本集评论、BGM标签与同合集早期分集弹幕线索")
    p_clu.add_argument("url", help="B 站视频链接或 BV 号")
    p_clu.add_argument("--max-time", type=float, default=65.0, help="弹幕时间窗上限（秒）")
    p_clu.add_argument("--no-series", action="store_true", help="仅查本集，不扫描同合集早期分集")
    p_clu.add_argument("--no-comments", action="store_true", help="不扫描评论区")
    p_clu.add_argument("--max-series-eps", type=int, default=5)
    p_clu.add_argument("--json", dest="as_json", action="store_true")

    # 7. verify
    p_ver = sub.add_parser("verify", help="本地双阶波形验真（一阶带通 NCC + 二阶微调速/Chroma）")
    p_ver.add_argument("query", type=Path, help="剪出的待测音频")
    p_ver.add_argument("candidate", help="候选原曲本地路径或播放链接（支持 YouTube/B站/直链）")
    p_ver.add_argument("--title", default="")
    p_ver.add_argument("--artist", default="")
    p_ver.add_argument("--no-cache", action="store_true")
    p_ver.add_argument("--json", dest="as_json", action="store_true")

    # 7.5 library (offline private reference audio library)
    p_lib = sub.add_parser("library", help="管理本地私有参考曲库（纯离线 Chroma 索引 + 精确波形比对）")
    p_lib.add_argument("action", choices=("list", "add", "remove", "index", "search"), default="list", nargs="?")
    p_lib.add_argument("path", nargs="?", help="曲库目录路径（add/remove）或待检索音频片段路径（search）")
    p_lib.add_argument("--top", type=int, default=5, help="search 模式下进入精确波形验真的候选上限（默认 5）")
    p_lib.add_argument("--json", dest="as_json", action="store_true")

    # 8. cache
    p_cac = sub.add_parser("cache", help="查看或清理 ~/.cache/resona 本地音频缓存")
    p_cac.add_argument("action", choices=("info", "clear"), default="info", nargs="?")
    p_cac.add_argument("--json", dest="as_json", action="store_true")

    # 8.5 config (language, theme & ACRCloud credentials)
    p_cfg = sub.add_parser("config", help="查看或设置全局偏好配置（语言 / 主题 / ACRCloud 密钥）")
    p_cfg.add_argument(
        "--lang",
        choices=SUPPORTED_LANGS,
        help=f"设置默认界面语言 ({'/'.join(SUPPORTED_LANGS)})",
    )
    p_cfg.add_argument("--theme", choices=SUPPORTED_THEMES, help="设置默认主题 (auto/light/dark)")
    p_cfg.add_argument("--acrcloud-host", help="可选 ACRCloud 识别域名（如 identify-cn-north-1.acrcloud.cn）")
    p_cfg.add_argument("--acrcloud-key", help="可选 ACRCloud Access Key")
    p_cfg.add_argument("--acrcloud-secret", help="可选 ACRCloud Access Secret")
    p_cfg.add_argument("--clear-acrcloud", action="store_true", help="清除已保存的 ACRCloud 凭证")
    p_cfg.add_argument("--json", dest="as_json", action="store_true")

    # 9. ui (local minimalist macOS Web client + HTTP API)
    p_ui = sub.add_parser("ui", help="启动清爽 macOS 双主题本地 Web 客户端（同时暴露 HTTP/SSE 批量 API）")
    p_ui.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    p_ui.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765）")
    p_ui.add_argument("--concurrency", type=int, default=2, help="批量队列最大并发任务数（默认 2）")
    p_ui.add_argument("--api-key", default=None, help="可选 Bearer API Key 鉴权")
    p_ui.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")

    # 10. serve (headless HTTP REST / SSE batch server for external agents)
    p_srv = sub.add_parser("serve", help="无头启动 HTTP REST / SSE 批量队列服务（供外部 Agent 批量调用）")
    p_srv.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    p_srv.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765）")
    p_srv.add_argument("--concurrency", type=int, default=2, help="批量队列最大并发任务数（默认 2）")
    p_srv.add_argument("--api-key", default=None, help="Bearer / X-API-Key 鉴权密钥（非本机监听强烈建议设置）")
    p_srv.add_argument(
        "--allow-local-paths",
        action="store_true",
        help="允许非本机监听时传入服务器本地文件路径（默认远程模式仅允许 URL 和上传文件）",
    )

    # 11. mcp (Model Context Protocol stdio server)
    sub.add_parser("mcp", help="启动标准 MCP Server (stdio)，供任意 MCP 客户端/Agent 原生挂载")

    # 12. doctor
    p_doc = sub.add_parser("doctor", help="检查本机环境依赖与各识曲引擎状态")
    p_doc.add_argument("--json", dest="as_json", action="store_true")

    return parser


def _resolve_times(args: argparse.Namespace) -> tuple[float | None, float | None, float | None]:
    start = parse_timecode(args.start) if getattr(args, "start", None) else None
    end = parse_timecode(args.end) if getattr(args, "end", None) else None
    dur = getattr(args, "duration", None)
    if getattr(args, "time_range", None):
        r_start, r_end = parse_range(args.time_range)
        start, end, dur = r_start, r_end, None
    return start, end, dur


def _cmd_doctor(as_json: bool) -> int:
    checks: list[dict[str, str | bool]] = []
    try:
        ff = resolve_ffmpeg()
        src = "system PATH" if shutil.which("ffmpeg") else "bundled imageio-ffmpeg"
        checks.append({"item": "ffmpeg", "ok": True, "detail": f"{src} ({Path(ff).name})"})
    except Exception as exc:
        checks.append({"item": "ffmpeg", "ok": False, "detail": str(exc)})

    ffp = resolve_ffprobe()
    checks.append(
        {
            "item": "ffprobe",
            "ok": True,
            "detail": f"system PATH ({ffp})" if ffp else "未安装系统 ffprobe（已启用 soundfile/ffmpeg 自动兜底）",
        }
    )

    has_ytdlp = importlib.util.find_spec("yt_dlp") is not None
    checks.append({"item": "yt-dlp", "ok": has_ytdlp, "detail": "ready" if has_ytdlp else "missing"})

    for prov in build_providers(["shazam", "ncm", "acrcloud", "audd"]):
        ok, msg = prov.is_available()
        item_name = f"optional:{prov.name}" if prov.name == "acrcloud" else f"engine:{prov.name}"
        checks.append({"item": item_name, "ok": ok, "detail": msg})

    loc_dirs = get_local_library_dirs()
    loc_stats = get_library_stats(loc_dirs, sample_limit=0)
    checks.append(
        {
            "item": "local:library",
            "ok": True,
            "detail": f"{loc_stats['total_tracks']} 首已索引 / {len(loc_dirs)} 个目录（resona library add <目录>）",
        }
    )

    checks.append(
        {
            "item": "vocal:side-channel",
            "ok": True,
            "detail": "ready (零依赖 L-R 居中人声相消)",
        }
    )

    has_demucs = demucs_available()
    checks.append(
        {
            "item": "optional:demucs",
            "ok": has_demucs,
            "detail": "ready (神经网络人声分离可用)"
            if has_demucs
            else '未安装（可选，如需深度去人声请运行 pip install "resona[speech]"）',
        }
    )

    has_web = importlib.util.find_spec("fastapi") is not None and importlib.util.find_spec("uvicorn") is not None
    checks.append(
        {
            "item": "optional:web",
            "ok": has_web,
            "detail": "ready (`resona ui` / `resona serve` 可用)"
            if has_web
            else '未安装（如需 Web 客户端与 HTTP 批量接口请运行 pip install "resona[web]"）',
        }
    )

    has_mcp = importlib.util.find_spec("mcp") is not None
    checks.append(
        {
            "item": "optional:mcp",
            "ok": has_mcp,
            "detail": "ready (`resona mcp` 原生 MCP 服务可用)"
            if has_mcp
            else '未安装（如需 MCP Server 请运行 pip install "resona[mcp]"）',
        }
    )

    st = cache_stats()
    mb = float(st["total_bytes"]) / (1024 * 1024)
    checks.append(
        {
            "item": "cache",
            "ok": True,
            "detail": f"{st['file_count']} files ({mb:.1f} MB) @ {st['cache_dir']}",
        }
    )

    if as_json:
        print(json.dumps({"version": __version__, "checks": checks}, ensure_ascii=False, indent=2))
        return 0

    console = Console()
    table = Table(title=f"resona v{__version__} 环境体检")
    table.add_column("组件", style="bold")
    table.add_column("状态", justify="center")
    table.add_column("说明")
    for c in checks:
        is_opt = str(c["item"]).startswith("optional:")
        badge = "[green]OK[/green]" if c["ok"] else ("[yellow]可选[/yellow]" if is_opt else "[red]缺失[/red]")
        table.add_row(str(c["item"]), badge, str(c["detail"]).replace("[", r"\["))
    console.print(table)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)

    # QoL zero-friction shortcut: `resona "<url_or_file>" [flags]` routes directly to `run`.
    if raw_args and raw_args[0] not in SUBCOMMANDS and not raw_args[0].startswith("-"):
        raw_args = ["run", *raw_args]

    parser = _build_parser()
    if not raw_args:
        parser.print_help()
        return 0
    args = parser.parse_args(raw_args)

    # WHY: In --json mode, stdout MUST contain only valid JSON for downstream pipes and AI agents;
    # route all human progress logs exclusively to stderr.
    err_console = Console(stderr=True)
    out_console = Console()

    if args.command == "doctor":
        return _cmd_doctor(args.as_json)

    if args.command == "config":
        updates: dict[str, object] = {}
        if args.lang:
            updates["lang"] = args.lang
        if args.theme:
            updates["theme"] = args.theme
        if args.clear_acrcloud:
            updates["clear_acrcloud"] = True
        elif args.acrcloud_host or args.acrcloud_key or args.acrcloud_secret:
            acr: dict[str, str] = {}
            if args.acrcloud_host:
                acr["host"] = args.acrcloud_host
            if args.acrcloud_key:
                acr["access_key"] = args.acrcloud_key
            if args.acrcloud_secret:
                acr["access_secret"] = args.acrcloud_secret
            updates["acrcloud"] = acr

        cfg = save_config(updates) if updates else load_config()
        safe = redact_config_for_api(cfg)
        if args.as_json:
            print(json.dumps(safe, ensure_ascii=False, indent=2))
        else:
            acr_state = (
                f"[green]已配置 ({safe['acrcloud']['host']})[/green]"
                if safe["acrcloud"]["configured"]
                else "[dim]未配置[/dim]"
            )
            out_console.print(
                f"语言: [bold]{safe['lang']}[/bold] | 主题: [bold]{safe['theme']}[/bold] | "
                f"ACRCloud: {acr_state} | 本地曲库目录: [bold]{len(safe['local_library_dirs'])}[/bold]"
            )
        return 0

    if args.command == "library":
        def _lib_log(msg: str) -> None:
            err_console.print(f"[cyan]▸[/cyan] {msg}")

        if args.action == "add":
            if not args.path:
                err_console.print("[red]请提供要添加的本地曲库目录路径，例如: resona library add ~/Music/OST[/red]")
                return 2
            target_dir = Path(args.path).expanduser().resolve()
            if not target_dir.is_dir():
                err_console.print(f"[red]目录不存在: {target_dir}[/red]")
                return 2
            dirs = get_local_library_dirs()
            if str(target_dir) not in dirs:
                dirs.append(str(target_dir))
                save_config({"local_library_dirs": dirs})
            summary = index_local_library(dirs, on_progress=None if args.as_json else _lib_log)
            if args.as_json:
                print(json.dumps(summary, ensure_ascii=False, indent=2))
            else:
                out_console.print(
                    f"[green]已添加并索引目录[/green]: {target_dir} "
                    f"(新增 {summary['indexed_new']} 首，缓存跳过 {summary['skipped_cached']} 首，总计 {summary['total_tracks']} 首)"
                )
            return 0

        if args.action == "remove":
            if not args.path:
                err_console.print("[red]请提供要移除的目录路径。[/red]")
                return 2
            target_str = str(Path(args.path).expanduser().resolve())
            dirs = [d for d in get_local_library_dirs() if d != target_str]
            save_config({"local_library_dirs": dirs})
            removed = prune_library_directory(target_str)
            if args.as_json:
                print(json.dumps({"removed_dir": target_str, "removed_tracks": removed, "dirs": dirs}, ensure_ascii=False, indent=2))
            else:
                out_console.print(f"[green]已移除目录[/green]: {target_str}（清理索引 {removed} 条）")
            return 0

        if args.action == "index":
            dirs = [args.path] if args.path else get_local_library_dirs()
            if not dirs:
                err_console.print("[yellow]尚未配置本地曲库目录，请先运行 resona library add <目录>[/yellow]")
                return 0
            summary = index_local_library(dirs, on_progress=None if args.as_json else _lib_log)
            if args.as_json:
                print(json.dumps(summary, ensure_ascii=False, indent=2))
            else:
                out_console.print(
                    f"[green]本地曲库索引完成[/green]: 新增 {summary['indexed_new']} / 缓存 {summary['skipped_cached']} / "
                    f"清理 {summary['removed_stale']} / 总计 {summary['total_tracks']} 首"
                )
            return 0

        if args.action == "search":
            if not args.path:
                err_console.print("[red]请提供待检索的音频路径，例如: resona library search ./clip.wav[/red]")
                return 2
            clip_p = Path(args.path).expanduser().resolve()
            if not clip_p.is_file():
                err_console.print(f"[red]音频文件不存在: {clip_p}[/red]")
                return 2
            dirs = get_local_library_dirs()
            winner, verifications, shortlist = search_local_library(
                clip_p,
                dirs or None,
                top_k=args.top,
                auto_index=bool(dirs),
                on_progress=None if args.as_json else _lib_log,
            )
            if args.as_json:
                def _vdict(v):
                    d = asdict(v)
                    d["verdict"] = v.verdict.value
                    return d
                print(
                    json.dumps(
                        {
                            "winner": _vdict(winner) if winner else None,
                            "verifications": [_vdict(v) for v in verifications],
                            "shortlist": shortlist,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            else:
                if winner:
                    out_console.print(
                        f"[bold green]{winner.verdict.value}[/bold green] · "
                        f"[bold]{winner.candidate_title}[/bold] - {winner.candidate_artist} | {winner.summary}"
                    )
                else:
                    out_console.print("[yellow]本地私有曲库中未找到匹配曲目。[/yellow]")
            return 0

        # Default: list
        dirs = get_local_library_dirs()
        stats = get_library_stats(dirs)
        if args.as_json:
            print(json.dumps(stats, ensure_ascii=False, indent=2))
        else:
            out_console.print(f"本地私有曲库共 [bold]{stats['total_tracks']}[/bold] 首已索引曲目（{len(dirs)} 个目录）：")
            for d in dirs:
                cnt = stats["counts_by_dir"].get(d, 0)
                out_console.print(f"  · {d} ({cnt} 首)")
            if not dirs:
                out_console.print("  [dim]暂无目录，运行 resona library add <目录> 开始建立离线索引[/dim]")
        return 0

    if args.command in ("ui", "serve"):
        try:
            import uvicorn
        except ImportError:
            err_console.print('[red]缺少可选扩展 web，请运行: pip install "resona[web]"[/red]')
            return 2
        from resona.server import create_app

        is_loopback = args.host in ("127.0.0.1", "localhost", "::1")
        allow_local = True if is_loopback else bool(getattr(args, "allow_local_paths", False))
        if not is_loopback and not args.api_key:
            err_console.print(
                "[yellow]安全提示：正在监听非本机地址但未设置 --api-key，建议生产/局域网暴露时补充密钥。[/yellow]"
            )
        app = create_app(
            max_concurrency=args.concurrency,
            api_key=args.api_key,
            allow_local_paths=allow_local,
        )
        url = f"http://{args.host}:{args.port}"
        out_console.print(f"[bold green]resona v{__version__}[/bold green] 服务已启动: [cyan]{url}[/cyan]")
        out_console.print(f"  · 可视化客户端: {url}/")
        out_console.print(f"  · OpenAPI 文档: {url}/docs")
        out_console.print(f"  · 批量并发上限: {args.concurrency} | 本地路径读取: {'允许' if allow_local else '禁止(远程安全模式)'}")

        if args.command == "ui" and not args.no_browser:
            import threading
            import webbrowser

            threading.Timer(0.9, lambda: webbrowser.open(url)).start()

        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
        return 0

    if args.command == "mcp":
        from resona.mcp_server import run_mcp_stdio

        run_mcp_stdio()
        return 0

    if args.command == "cache":
        if args.action == "clear":
            removed = clear_cache()
            if args.as_json:
                print(json.dumps({"action": "clear", "removed_files": removed}, ensure_ascii=False))
            else:
                out_console.print(f"[green]已清理缓存文件 {removed} 个。[/green]")
            return 0
        st = cache_stats()
        if args.as_json:
            print(json.dumps(st, ensure_ascii=False, indent=2))
        else:
            mb = float(st["total_bytes"]) / (1024 * 1024)
            out_console.print(f"缓存目录: {st['cache_dir']} | 文件数: {st['file_count']} | 占用: {mb:.2f} MB")
        return 0

    if args.command == "ingest":
        start, end, dur = _resolve_times(args)
        source, clip = ingest_media(
            args.target,
            args.output_dir,
            start=start,
            end=end,
            duration=dur,
            auto_intro=args.intro,
            use_cache=not args.no_cache,
        )
        if args.as_json:
            print(json.dumps({"source": asdict(source), "clip": asdict(clip)}, ensure_ascii=False, indent=2))
        else:
            out_console.print(
                f"[green]提取完成[/green]: {clip.raw_wav} "
                f"({clip.start_seconds:.2f}s–{clip.end_seconds:.2f}s, {clip.duration_seconds:.2f}s)"
            )
        return 0

    if args.command == "separate":
        if args.mode == "hpss":
            out_wav = args.output_dir / "music_harmonic_hpss.wav"
            create_hpss_harmonic(args.audio, out_wav, margin=args.margin)
            out_console.print(f"[green]HPSS 去噪完成[/green]: {out_wav}")
        elif args.mode == "side":
            out_wav = args.output_dir / "music_side_channel.wav"
            res = create_side_channel_karaoke(args.audio, out_wav)
            if res is None:
                err_console.print("[yellow]输入音频为单声道或左右声道完全相同，无法执行 L-R 相消。[/yellow]")
                return 2
            out_console.print(f"[green]L-R 居中人声相消完成[/green]: {res}")
        else:
            out_wav = separate_no_vocals(args.audio, args.output_dir, device=args.device)
            out_console.print(f"[green]Demucs 去人声完成[/green]: {out_wav}")
        return 0

    if args.command == "match":
        dur, _, _ = get_audio_metadata(args.audio)
        with tempfile.TemporaryDirectory(prefix="resona_match_") as td:
            cands = asyncio.run(
                run_fingerprint_scan(
                    args.audio,
                    dur,
                    Path(td),
                    engine_names=[e.strip() for e in args.engines.split(",") if e.strip()],
                    video_upload_date=args.upload_date,
                    speed_scan=args.speed_scan,
                    on_progress=(lambda m: err_console.print(f"[dim]{m}[/dim]")) if not args.as_json else None,
                )
            )
        if args.as_json:
            print(json.dumps([asdict(c) for c in cands], ensure_ascii=False, indent=2))
        else:
            if not cands:
                out_console.print("[yellow]指纹引擎未返回任何命中。[/yellow]")
            for c in cands:
                out_console.print(
                    f"- [{c.source} | {c.plausibility_status}] [bold]{c.title}[/bold] - {c.artist} "
                    f"(hits={len(c.hits)}, consistent={c.offset_consistent}) {c.plausibility_note}"
                )
        return 0

    if args.command == "clues":
        clues, bgm_tags, queries = mine_bilibili_clues(
            args.url,
            max_time=args.max_time,
            scan_series=not args.no_series,
            max_series_eps=args.max_series_eps,
            scan_comments=not args.no_comments,
            on_progress=(lambda m: err_console.print(f"[dim]{m}[/dim]")) if not args.as_json else None,
        )
        if args.as_json:
            print(
                json.dumps(
                    {"bgm_tags": bgm_tags, "suggested_queries": queries, "clues": [asdict(c) for c in clues]},
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            out_console.print(f"[bold]推荐检索词:[/bold] {', '.join(queries[:8]) or '无'}")
            for c in clues[:10]:
                out_console.print(f"  [{c.source} · {c.episode} · {c.timestamp_seconds}s] {c.text}")
        return 0

    if args.command == "verify":
        cand_arg = args.candidate
        cand_path = Path(cand_arg).expanduser()
        with tempfile.TemporaryDirectory(prefix="resona_verify_") as td:
            cand_url = None
            title = args.title
            artist = args.artist
            if not cand_path.is_file():
                cand_url = cand_arg
                cand_path, meta = download_candidate_audio(
                    cand_arg, Path(td), "verify_target", use_cache=not args.no_cache
                )
                title = title or str(meta.get("title") or "")
                artist = artist or str(meta.get("uploader") or "")
            res = verify_candidate(
                args.query,
                cand_path,
                candidate_title=title,
                candidate_artist=artist,
                candidate_url=cand_url,
            )
        if args.as_json:
            d = asdict(res)
            d["verdict"] = res.verdict.value
            print(json.dumps(d, ensure_ascii=False, indent=2))
        else:
            out_console.print(f"[bold]{res.verdict.value}[/bold] | {res.summary}")
        return 0

    if args.command == "tracklist":
        start, end, _ = _resolve_times(args)
        engines = [e.strip() for e in args.engines.split(",") if e.strip()]

        def _tl_log(msg: str) -> None:
            err_console.print(f"[cyan]▸[/cyan] {msg}")

        source, entries = asyncio.run(
            build_tracklist(
                args.target,
                start=start,
                end=end,
                step_seconds=args.step,
                window_seconds=args.window,
                max_segments=args.max_segments,
                engines=engines,
                verify_matches=args.verify,
                use_cache=not args.no_cache,
                on_progress=None if args.as_json else _tl_log,
            )
        )
        if args.as_json:
            print(
                json.dumps(
                    {
                        "source": asdict(source),
                        "entries": [asdict(e) for e in entries],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            render_rich_tracklist(source, entries, out_console)
        return 0

    if args.command == "run":
        start, end, dur = _resolve_times(args)
        engines = [e.strip() for e in args.engines.split(",") if e.strip()] if args.engines else None
        extra_lib = list(args.library_dirs or [])
        merged_lib = [*get_local_library_dirs(), *extra_lib] if extra_lib else None

        def _log(msg: str) -> None:
            err_console.print(f"[cyan]▸[/cyan] {msg}")

        report = asyncio.run(
            run_pipeline(
                args.target,
                start=start,
                end=end,
                duration=dur,
                auto_intro=args.intro,
                engines=engines,
                speed_scan=not args.no_speed_scan,
                use_hpss_fallback=not args.no_hpss,
                use_side_fallback=not args.no_side,
                force_side=args.side,
                use_demucs=args.demucs,
                mine_clues=not args.no_clues,
                auto_search_clues=not args.no_auto_search_clues,
                max_clue_candidates=args.max_clue_candidates,
                use_cache=not args.no_cache,
                export_clip=args.export_clip,
                library_dirs=merged_lib,
                offline=args.offline,
                work_dir=args.work_dir,
                on_progress=None if args.as_json else _log,
            )
        )

        if args.report:
            args.report.expanduser().resolve().write_text(
                render_markdown_report(report), encoding="utf-8"
            )

        if args.as_json:
            print(json.dumps(report.to_dict(include_paths=args.include_paths), ensure_ascii=False, indent=2))
        else:
            render_rich_report(report, out_console)
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
