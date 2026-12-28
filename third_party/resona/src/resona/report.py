"""Human-friendly Rich terminal rendering and Markdown report export."""

from __future__ import annotations

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from resona.models import IdentificationReport, SourceInfo, TracklistEntry, Verdict


def _fmt_mmss(seconds: float) -> str:
    m, s = divmod(max(0.0, seconds), 60.0)
    return f"{int(m):02d}:{s:05.2f}"


def _verdict_badge(verdict: Verdict) -> tuple[str, str]:
    mapping = {
        Verdict.VERIFIED_MASTER: ("原母带实锤匹配 (VERIFIED_MASTER)", "bold green"),
        Verdict.VERIFIED_MODIFIED: ("变速/剪辑版匹配 (VERIFIED_MODIFIED)", "bold cyan"),
        Verdict.MELODY_MATCH: ("同旋律不同版本 (MELODY_MATCH)", "bold yellow"),
        Verdict.CLUES_FOUND: ("未完成波形实锤，但找到高价值社区线索 (CLUES_FOUND)", "bold yellow"),
        Verdict.UNIDENTIFIED: ("暂未识别出匹配曲目 (UNIDENTIFIED)", "bold red"),
    }
    return mapping[verdict]


def render_rich_report(report: IdentificationReport, console: Console) -> None:
    label, style = _verdict_badge(report.verdict)

    lines: list[str] = []
    if report.source.title:
        uploader = f" · UP主/作者: {report.source.uploader}" if report.source.uploader else ""
        lines.append(f"[bold]来源视频:[/bold] {report.source.title}{uploader}")
    if report.clip:
        if report.clip.used_url_timestamp:
            auto_tag = " (按链接时间戳 ?t= 自动定位)"
        elif report.clip.auto_intro_detected:
            auto_tag = " (静音检测自动定位)"
        else:
            auto_tag = ""
        lines.append(
            f"[bold]分析区间:[/bold] {_fmt_mmss(report.clip.start_seconds)} – "
            f"{_fmt_mmss(report.clip.end_seconds)} ({report.clip.duration_seconds:.2f}s){auto_tag}"
        )
    if report.exported_clip:
        lines.append(f"[bold]已导出音频:[/bold] {report.exported_clip}")

    if report.winner:
        w = report.winner
        lines.append("")
        lines.append(f"[bold green]识别曲目:[/bold green] [bold]{w.candidate_title}[/bold]")
        if w.candidate_artist:
            lines.append(f"[bold]作者/频道:[/bold] {w.candidate_artist}")
        if w.candidate_url:
            lines.append(f"[bold]直达链接:[/bold] {w.candidate_url}")
        lines.append(
            f"[bold]原曲对应段:[/bold] {_fmt_mmss(w.best_start_seconds)} – {_fmt_mmss(w.best_end_seconds)}"
            + (f" (还原倍速约 {1.0/w.speed_factor:.2f}x)" if abs(w.speed_factor - 1.0) > 0.005 else " (原速 1.00x)")
        )
        lines.append(
            f"[bold]波形铁证:[/bold] NCC = [bold]{w.best_ncc:+.4f}[/bold] | "
            f"背景 P99 = {w.background_p99:.4f} | 峰值信噪比 = [bold]{w.peak_to_p99_ratio:.1f}x[/bold]"
        )
        if w.summary:
            lines.append(f"[dim]{w.summary}[/dim]")
    else:
        lines.append("")
        lines.append("[yellow]未能通过本地波形验证确认最终曲目。[/yellow]")
        if report.suggested_queries:
            lines.append(f"[bold]推荐检索线索:[/bold] {', '.join(report.suggested_queries[:5])}")

    console.print(Panel("\n".join(lines), title=f"[{style}]{label}[/{style}]", border_style=style.split()[-1]))

    # Verification comparison table
    if report.verifications:
        table = Table(title="本地波形验真对比（防误报审核）", show_lines=False)
        table.add_column("候选曲目", style="bold", max_width=44)
        table.add_column("NCC", justify="right")
        table.add_column("峰值/P99", justify="right")
        table.add_column("对齐区间", justify="center")
        table.add_column("结论")
        for v in report.verifications:
            ok = v.verdict in (Verdict.VERIFIED_MASTER, Verdict.VERIFIED_MODIFIED)
            status_txt = f"[green]{v.verdict.value}[/green]" if ok else f"[dim]{v.verdict.value}[/dim]"
            table.add_row(
                f"{v.candidate_title}" + (f" - {v.candidate_artist}" if v.candidate_artist else ""),
                f"{v.best_ncc:+.4f}",
                f"{v.peak_to_p99_ratio:.1f}x",
                f"{_fmt_mmss(v.best_start_seconds)}–{_fmt_mmss(v.best_end_seconds)}",
                status_txt,
            )
        console.print(table)

    # Rejected / raw fingerprint candidates summary (exclude the verified winner itself)
    winner_norm = report.winner.candidate_title.strip().lower() if report.winner else ""
    rejected = [
        c
        for c in report.fingerprint_candidates
        if c.plausibility_status != "ok" and c.title.strip().lower() != winner_norm
    ]
    if rejected and report.winner:
        rej_text = "；".join(f"{c.title} ({c.source}: {c.plausibility_note})" for c in rejected[:4])
        console.print(f"[dim]已自动过滤的疑似假匹配: {rej_text}[/dim]")

    # Top community clues if any
    if report.clues:
        clue_table = Table(title="挖掘到的社区/元数据线索 (Top 5)", show_lines=False)
        clue_table.add_column("来源", style="cyan")
        clue_table.add_column("分集", max_width=26)
        clue_table.add_column("时间", justify="right")
        clue_table.add_column("内容", max_width=52)
        for c in report.clues[:5]:
            ts = f"{c.timestamp_seconds:.1f}s" if c.timestamp_seconds is not None else "-"
            clue_table.add_row(c.source, c.episode or "-", ts, c.text)
        console.print(clue_table)


def render_markdown_report(report: IdentificationReport) -> str:
    label, _ = _verdict_badge(report.verdict)
    out: list[str] = [
        f"# 识曲证据报告 — {label}",
        "",
        "## 1. 视频与分析区间",
        f"- **来源**：{report.source.title or report.source.input_raw}",
    ]
    if report.source.uploader:
        out.append(f"- **UP 主 / 作者**：{report.source.uploader}")
    if report.source.resolved_url:
        out.append(f"- **原链接**：{report.source.resolved_url}")
    if report.clip:
        out.append(
            f"- **分析音频区间**：`{_fmt_mmss(report.clip.start_seconds)}` – "
            f"`{_fmt_mmss(report.clip.end_seconds)}`（时长 `{report.clip.duration_seconds:.2f}s`）"
        )

    out.append("")
    out.append("## 2. 识别结论")
    if report.winner:
        w = report.winner
        out.extend(
            [
                f"- **曲名**：`{w.candidate_title}`",
                f"- **作者 / 频道**：{w.candidate_artist or '未知'}",
                f"- **播放链接**：{w.candidate_url or '无'}",
                f"- **原曲精确对应区间**：`{_fmt_mmss(w.best_start_seconds)}` – `{_fmt_mmss(w.best_end_seconds)}`",
                f"- **波形验证指标**：`NCC = {w.best_ncc:+.4f}`，`背景 P99 = {w.background_p99:.4f}`，`峰值/P99 = {w.peak_to_p99_ratio:.1f}x`",
                f"- **判定说明**：{w.summary}",
            ]
        )
    else:
        out.append("- 暂未通过本地波形验真确认最终曲目。")
        if report.suggested_queries:
            out.append(f"- **建议检索线索**：{', '.join(report.suggested_queries[:6])}")

    if report.verifications:
        out.extend(
            [
                "",
                "## 3. 本地波形验真对比记录",
                "| 候选曲目 | NCC | 背景 P99 | 峰值/P99 | 对齐区间 | 判定 |",
                "|---|---:|---:|---:|---|---|",
            ]
        )
        for v in report.verifications:
            out.append(
                f"| {v.candidate_title} | `{v.best_ncc:+.4f}` | `{v.background_p99:.4f}` | "
                f"`{v.peak_to_p99_ratio:.1f}x` | `{_fmt_mmss(v.best_start_seconds)}–{_fmt_mmss(v.best_end_seconds)}` | "
                f"`{v.verdict.value}` |"
            )

    if report.clues:
        out.extend(["", "## 4. 社区与元数据线索"])
        for c in report.clues[:8]:
            ts = f"`{c.timestamp_seconds:.1f}s` " if c.timestamp_seconds is not None else ""
            out.append(f"- [{c.source} · {c.episode or '-'}] {ts}{c.text}")

    return "\n".join(out) + "\n"


def render_rich_tracklist(
    source: SourceInfo, entries: list[TracklistEntry], console: Console
) -> None:
    title = f"全片 BGM 歌单 — {source.title or source.input_raw}"
    if not entries:
        console.print(Panel("[yellow]扫描范围内未识别出稳定的背景音乐曲目。[/yellow]", title=title))
        return
    table = Table(title=title, show_lines=False)
    table.add_column("时间段", style="cyan", justify="center")
    table.add_column("曲名", style="bold")
    table.add_column("作者 / 歌手")
    table.add_column("引擎 / 置信度", justify="center")
    table.add_column("波形验真", justify="right")
    for e in entries:
        span = f"{_fmt_mmss(e.start_seconds)}–{_fmt_mmss(e.end_seconds)}"
        ver = f"[green]{e.ncc:+.3f} ({e.verdict})[/green]" if e.ncc is not None else "[dim]-[/dim]"
        table.add_row(span, e.title, e.artist, f"{e.engine} / {e.confidence}", ver)
    console.print(table)
