"""Render one self-contained daily chart with the noninteractive Agg backend."""

from __future__ import annotations

from math import nan
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from matplotlib import font_manager, patheffects
from matplotlib.axes import Axes
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.ticker import EngFormatter, MaxNLocator
from matplotlib.transforms import Bbox

from onefinance._clock import get_clock
from onefinance.charts import Chart
from onefinance.charts.analysis import Level
from onefinance.core.errors import InvalidArgumentError
from onefinance.indicators.structure import change

_BG, _MUTED, _TEXT = "#131722", "#99a8bf", "#edf2fa"
_FORECAST = "#ffcd73"
_UP, _DOWN = "#22c5a5", "#f06072"
_MA = {
    "ema9": "#ffc857",
    "ema21": "#5aabff",
    "ema50": "#c58cff",
    "ma20": "#e8eef8",
    "ma200": "#35c8ad",
    "avwap": "#ff88d1",
}
_COLORS = {
    "call2": "#d8ab7e",
    "put2": "#82b7cd",
    "max_pain": "#e9d099",
    "gamma_flip": "#ca9dff",
    "call": "#ffad71",
    "put": "#71d8f2",
    "support": "#47d8b6",
    "resistance": "#ff8593",
    "fib": "#b6bfe2",
    "stop": "#ff6c75",
    "target": "#8cdd87",
    "entry": "#6cb8ff",
    "high": "#e7edf8",
    "low": "#e7edf8",
}
_NAMES = {
    "max_pain": ("Max Pain", "Max Pain"),
    "gamma_flip": ("Gamma Flip 估算", "Gamma Flip est."),
    "support": ("支撑", "Support"),
    "resistance": ("阻力", "Resistance"),
    "high": ("波段高", "Swing H"),
    "low": ("波段低", "Swing L"),
    "stop": ("止损", "Stop"),
    "target": ("目标", "Target"),
    "entry": ("入场", "Entry"),
}


def _price(value: float) -> str:
    return f"{value:.2f}" if value >= 1 else f"{value:.4g}"


def _font(lang: str) -> str | None:
    if lang == "zh":
        installed = {f.name for f in font_manager.fontManager.ttflist}
        for name in (
            "Noto Serif CJK SC",
            "Noto Sans CJK SC",
            "PingFang SC",
            "Songti SC",
            "Microsoft YaHei",
            "SimHei",
            "WenQuanYi Zen Hei",
            "Arial Unicode MS",
        ):
            if name in installed:
                return name
    return None


def _caption(level: Level, zh: bool) -> str:
    kind = level.kind
    if level.oi:
        name = kind.rstrip("2").title()
        suffix = (" 次墙" if zh else " #2") if kind.endswith("2") else " Wall"
        return f"{name}{suffix}  {level.oi:,}" + (" 张" if zh else "")
    if level.ratio:
        return f"Fib  {level.ratio * 100:g}%"
    label = _NAMES[kind][0 if zh else 1]
    if kind in ("high", "low"):
        label += f"  {level.anchors[0].date:%m/%d}"
    if len(level.anchors) > 1:
        label += f"  ×{len(level.anchors)}"
    return label


def _labels(ax: Axes, chart: Chart, font: str, zh: bool, layout: dict[str, Any]) -> None:
    """Stack labels in the left margin in price order, preserving true line heights."""
    levels = chart.geometry.levels.copy()
    for pivot in chart.geometry.swing or ():
        levels.append(Level(pivot.kind, pivot.price, (pivot,)))
        ax.scatter(pivot.index, pivot.price, s=84, facecolor=_BG, edgecolor=_TEXT, zorder=6)
    if chart.entry:
        ax.axhspan(*chart.entry, color=_COLORS["entry"], alpha=0.18)
        levels.append(Level("entry", sum(chart.entry) / 2))
    groups: list[list[Level]] = []
    price_per_pixel = (ax.get_ylim()[1] - ax.get_ylim()[0]) / ax.bbox.height
    for level in sorted(levels, key=lambda x: x.price):
        y = level.price
        if level.kind != "entry":
            ax.axhline(y, color=_COLORS[level.kind], lw=0.9, ls=(0, (5, 5)), alpha=0.62, zorder=1)
        if (
            groups
            and y - groups[-1][0].price <= 2 * price_per_pixel
            and "entry" not in (level.kind, groups[-1][0].kind)
        ):
            groups[-1].append(level)
        else:
            groups.append([level])

    # Allocate space in pixels. A forward and backward pass keeps labels inside
    # both edges even if many levels coincide near the highest price.
    heights = [28 * len(g) + 8 for g in groups]
    bottom = ax.bbox.y0
    positions = []
    for group, height in zip(groups, heights):
        center = max(float(ax.transData.transform((0, group[0].price))[1]), bottom + height / 2)
        positions.append(center)
        bottom = center + height / 2
    top = ax.bbox.y1
    for i in reversed(range(len(groups))):
        positions[i] = min(positions[i], top - heights[i] / 2)
        top = positions[i] - heights[i] / 2
    for group, center in zip(groups, positions):
        if len(group) > 1:
            layout["merged_labels"].append([item.kind for item in group])
        y = group[0].price
        pixel_y = float(ax.transData.transform((0, y))[1])
        color = _COLORS[group[0].kind]
        ax.annotate(
            "",
            (0, y),
            xycoords=ax.get_yaxis_transform(),
            xytext=(-38, center - pixel_y),
            textcoords="offset pixels",
            arrowprops=dict(arrowstyle="-", color=color, alpha=0.65, lw=0.9),
        )
        for i, item in enumerate(group):
            row = (center - ax.bbox.y0 + 28 * (i - (len(group) - 1) / 2)) / ax.bbox.height
            price = _price(item.price)
            if item.kind == "entry" and chart.entry:
                price = "–".join(map(_price, chart.entry))
            label = _caption(item, zh)
            if chart.compact:
                cells = [(f"{label}    {price}", 0, 265)]
            else:
                delta = f"{change(item.price, chart.bars[-1].close):+.2f}%"
                cells = [(label, 179, 185), (price, 91, 80), (delta, 0, 86)]
                if item.kind == "entry":
                    cells = [(label, 179, 185), (price, 0, 170)]
            for value, offset, max_width in cells:
                artist = ax.text(
                    -0.03 - offset / ax.bbox.width,
                    row,
                    value,
                    transform=ax.transAxes,
                    ha="right",
                    va="center",
                    fontfamily=font,
                    fontsize=12,
                    color=_COLORS[item.kind],
                    bbox=dict(
                        facecolor="#202838", alpha=0.84, edgecolor="none", boxstyle="round,pad=.2"
                    ),
                )
                size = 12.0
                while artist.get_window_extent().width > max_width and size > 8:
                    size -= 0.5
                    artist.set_fontsize(size)


def _trends(ax: Axes, chart: Chart, font: str, zh: bool, layout: dict[str, Any]) -> None:
    """Collect solid segments first, then route callouts in vertical order."""
    labels: list[tuple[float, float, str, str, str, str]] = []
    last = len(chart.bars) - 1
    for line in chart.geometry.trendlines:
        up = line.kind != "descending"
        color = {"ascending": "#62e5c8", "descending": "#ffa286", "rebound": "#f8d16b"}[line.kind]
        if zh:
            title = {"ascending": "上升支撑", "descending": "下降趋势", "rebound": "反弹趋势"}[
                line.kind
            ]
            status = (
                ("已跌破" if up else "已突破") if line.broken_on else ("未跌破" if up else "未突破")
            )
        else:
            title = {"ascending": "Rising", "descending": "Falling", "rebound": "Rebound"}[
                line.kind
            ]
            status = "Broken" if line.broken_on else "Intact"
        if chart.intraday and not line.broken_on and line.beyond_now:
            status = ("盘中跌破" if up else "盘中突破") if zh else "Testing"
        if line.broken_on and not line.beyond_now:
            status = ("已收复" if up else "已回落") if zh else "Reclaimed"
        for upper in (False, True):
            if upper and not line.parallel:
                continue
            end = line.through
            kind = str(line.kind)
            dates = f"{line.start.date:%m/%d}  –  {line.end.date:%m/%d}"
            if upper and line.parallel:
                kind = "channel_upper"
                title = "通道上轨" if zh else "Upper"
                status = (
                    ("已突破" if zh else "Broken")
                    if line.channel_breakout
                    else ("未突破" if zh else "Intact")
                )
                dates = ("平行锚点  " if zh else "Anchor  ") + f"{line.parallel.date:%m/%d}"
                end = next(
                    (i for i, b in enumerate(chart.bars) if b.date == line.channel_breakout), end
                )
            first = line.start.index
            ax.plot(
                [first, end],
                [line.at(first, parallel=upper), line.at(end, parallel=upper)],
                color=color,
                lw=1.15,
                zorder=5,
            )
            if end < last:
                ax.plot(
                    [end, last],
                    [line.at(end, parallel=upper), line.at(last, parallel=upper)],
                    color=color,
                    lw=1.05,
                    alpha=0.42,
                    zorder=4,
                )
            # Attach to a visible point on the solid segment, away from the
            # anchor dots. Use trading-session coordinates throughout.
            origin = line.parallel.index if upper and line.parallel else line.end.index
            low, high = ax.get_ylim()
            per_px = (high - low) / ax.bbox.height
            index = origin
            for i in range(end, first, -1):
                value = line.at(i, parallel=upper)
                if abs(i - origin) < 2 or not low < value < high:
                    continue
                if index == origin:
                    index = i
                # On a broken trend find a clear landing point for the arrowhead.
                if end == last:
                    break
                b = chart.bars[i]
                clearance = min(
                    max(value - b.high, b.low - value),
                    *(abs(value - v.price) for v in chart.geometry.levels),
                    abs(value - chart.bars[-1].close),
                )
                if clearance > 11 * per_px and all(
                    (ma := curve[i]) is None or abs(value - ma) > 6 * per_px
                    for curve in chart.averages.values()
                ):
                    index = i
                    break
            labels.append(
                (line.at(index, parallel=upper), index, kind, f"{title} · {status}", dates, color)
            )
        for p in (line.start, line.end, line.parallel):
            if p:
                ax.scatter(p.index, p.price, s=39, facecolor=color, edgecolor=_BG, zorder=7)
    _leaders(ax, sorted(labels), font, layout)


def _leaders(
    ax: Axes,
    labels: list[tuple[float, float, str, str, str, str]],
    font: str,
    layout: dict[str, Any],
) -> None:
    """Place labels inside their own column between candles and price ticks."""
    layout["trend_labels"] = []
    if not labels:
        return
    height, width = ax.bbox.height, ax.bbox.width
    points = [
        ax.transAxes.inverted().transform(ax.transData.transform((x, y))) for y, x, *_ in labels
    ]
    # Spread a tight cluster around its original midpoint, then clamp to the frame.
    step = 63.0
    centers = [float(p[1]) * height + (34 if p[0] < 0.93 else 0) for p in points]
    for i in range(len(centers)):
        j = i
        while j and centers[j] - centers[j - 1] < step:
            j -= 1
        if j < i:
            middle = sum(centers[j : i + 1]) / (i - j + 1)
            for k in range(j, i + 1):
                centers[k] = middle + (k - (i + j) / 2) * step
    for i in reversed(range(len(centers))):
        ceiling = height - 29 if i == len(centers) - 1 else centers[i + 1] - step
        centers[i] = min(centers[i], ceiling)
    for i, (center, point, label) in enumerate(zip(centers, points, labels, strict=True)):
        y, x, kind, title, dates, color = label
        centers[i] = max(center, 29 if i == 0 else centers[i - 1] + step)
        row = centers[i] / height
        # Dashed leader runs to the line itself. No leader enters the price
        # tick strip or the OI profile.
        ax.annotate(
            "",
            xy=(point[0], point[1]),
            xycoords=ax.transAxes,
            xytext=(1 + 44 / width, row),
            textcoords=ax.transAxes,
            annotation_clip=False,
            arrowprops=dict(
                arrowstyle="-|>",
                lw=1,
                linestyle=(0, (3, 3)),
                color=color,
                mutation_scale=10,
                shrinkA=0,
                shrinkB=0,
            ),
            zorder=8,
        )
        text_x = 1 + 52 / width
        caption = ax.text(
            text_x,
            row + 10 / height,
            title,
            ha="left",
            va="center",
            fontfamily=font,
            color=color,
            fontsize=12.4,
            transform=ax.transAxes,
            bbox=dict(fc=color + "12", ec="none", boxstyle="round,pad=.22"),
        )
        size = 12.4
        while caption.get_window_extent().width > 153 and size > 8:
            size -= 0.5
            caption.set_fontsize(size)
        ax.text(
            text_x,
            row - 14 / height,
            dates,
            ha="left",
            va="center",
            fontfamily=font,
            color=_MUTED,
            fontsize=10.5,
            transform=ax.transAxes,
        )
        layout["trend_labels"].append(
            dict(kind=kind, text=title, anchor_dates=dates, index=x, price=y, y_fraction=row)
        )


def _volume(ax: Axes, chart: Chart, colors: list[str], zh: bool, families: list[str]) -> None:
    volumes = [b.volume for b in chart.bars]
    live = chart.intraday
    forecast = live.estimated_volume if live else None
    interval = live.volume_interval_80 if live and forecast else None
    tip = max(forecast or volumes[-1], interval[1] if interval else 0)
    heights = [*volumes[:-1], tip]
    top = max(1, max(heights), max(v or 0 for v in chart.volume.ma20))
    shades = []
    for color, r in zip(colors, chart.volume.rvol, strict=True):
        if r is not None and r >= 3:
            shades.append("#c58aff")
        elif r is not None and r >= 2:
            shades.append("#38bdf8")
        else:
            alpha = "a8" if r is None or 0.5 <= r < 1.5 else ("ff" if r >= 1.5 else "58")
            shades.append(color + alpha)
    if chart.intraday:
        shades[-1] = colors[-1]
    ax.bar(range(len(volumes)), volumes, width=0.70, color=shades)
    if forecast:
        # Hatch only the untraded portion. The cap is exactly at the projected
        # total, including when the remaining amount is less than one pixel.
        last = len(volumes) - 1
        ax.bar(
            last,
            forecast - volumes[-1],
            bottom=volumes[-1],
            width=0.70,
            color="#55432d",
            edgecolor=_FORECAST,
            linewidth=0,
            hatch="////",
            zorder=3,
        )
        ax.hlines(forecast, last - 0.46, last + 0.46, color=_FORECAST, lw=1.6, zorder=4)
        if interval:
            # Draw the absolute bounds independently of the forecast. Empirical
            # quantiles can be asymmetric or even lie on one side of the estimate.
            cap = min(11.0, 0.88 * ax.bbox.width / len(volumes) * 72 / ax.figure.dpi)
            ax.plot(
                [last, last],
                interval,
                marker="_",
                markersize=cap,
                markeredgewidth=1.35,
                lw=1.25,
                color="white",
                zorder=5,
                path_effects=[patheffects.withStroke(linewidth=2.6, foreground=_BG)],
                gid="volume-interval-80",
            )
    ax.plot([v if v is not None else nan for v in chart.volume.ma20], lw=1.35, color="#bdc8de")
    ax.set_ylim(0, top * 1.39)
    ax.yaxis.set_major_locator(MaxNLocator(nbins=3, prune="lower"))
    ax.yaxis.set_major_formatter(EngFormatter(places=0, sep=""))
    occupied: list[Bbox] = []
    if forecast:
        # Place a separate badge above the nearest bars. Offset the leader
        # to the right so it never reads as part of the bar's height.
        badge = ("预估  " if zh else "EST  ") + _volume_number(forecast)
        if live and live.estimated_rvol20 is not None:
            badge += f"  ·  RVOL {live.estimated_rvol20:.2f}×"
        estimate_label = ax.annotate(
            badge,
            (last, forecast),
            xytext=(5, 8),
            textcoords="offset points",
            color=_BG,
            fontfamily=families,
            fontsize=10.5,
            va="bottom",
            ha="right",
            bbox=dict(fc=_FORECAST, ec="none", boxstyle="round,pad=0.25"),
        )
        # The RVOL suffix changes the badge width. Clear every bar and MA
        # segment underneath it, including on compact and narrow panels.
        left_px = estimate_label.get_window_extent().x0 - 5
        left_data = ax.transData.inverted().transform((left_px, 0))[0]
        first = max(0, int(left_data))
        ceiling = max(max(heights[first:]), max(v or 0 for v in chart.volume.ma20[first:]))
        estimate_label.xy = (last, ceiling)
        occupied.append(estimate_label.get_window_extent().padded(5))
        if ceiling > tip:
            ax.plot(
                [last + 0.46, last + 0.90, last + 0.90],
                [forecast, forecast, ceiling],
                color=_FORECAST,
                lw=0.8,
            )
    for i in chart.volume.spikes:
        if chart.intraday and i == len(volumes) - 1:
            continue
        r = chart.volume.rvol[i]
        if r is None:
            continue
        label = f"{_volume_number(volumes[i])}  {r:.1f}×"
        for rise in (6, 22, 38):
            artist = ax.annotate(
                label,
                (i, volumes[i]),
                xytext=(0, rise),
                textcoords="offset points",
                fontsize=10.5,
                color=shades[i],
                ha="center",
                va="bottom",
                bbox=dict(fc=_BG, alpha=0.82, ec="none", pad=1),
            )
            box = artist.get_window_extent().padded(2)
            # A label must not obscure a taller adjacent bar.
            if any(
                box.x0 <= x <= box.x1 and y > box.y0
                for x, y in ax.transData.transform(list(enumerate(heights)))
            ):
                artist.remove()
                continue
            if (
                ax.bbox.contains(*box.min)
                and ax.bbox.contains(*box.max)
                and not any(box.overlaps(other) for other in occupied)
            ):
                occupied.append(box)
                if rise > 6:
                    ax.annotate(
                        "",
                        (i, volumes[i]),
                        xytext=(0, rise),
                        textcoords="offset points",
                        arrowprops=dict(arrowstyle="-", color=shades[i], lw=0.7),
                    )
                break
            artist.remove()


def _volume_number(value: float) -> str:
    if value >= 1e6:
        return f"{value / 1e6:.2f}M"
    if value >= 1000:
        return f"{value / 1000:.1f}K"
    return f"{value:.0f}"


def _profile(fig: Figure, ax: Axes, chart: Chart) -> None:
    """Mirror put and call OI at the exact strike, sharing price coordinates."""
    panel = fig.add_axes((0.878, ax.get_position().y0, 0.101, ax.get_position().height))
    panel.set_facecolor("#161d2a")
    panel.spines[:].set_visible(False)
    panel.set_ylim(*ax.get_ylim())
    panel.set_yticks([])
    panel.set_xticks([])
    panel.axvline(0, color="#485369", lw=0.8)
    low, high = ax.get_ylim()
    visible = [(k, c, p) for k, c, p in chart.walls.profile if low <= k <= high]
    maximum = max((max(c, p) for _, c, p in visible), default=1)
    panel.set_xlim(-1.06 * maximum, 1.06 * maximum)
    for k, calls, puts in visible:
        for amount, side, sign in ((puts, "put", -1), (calls, "call", 1)):
            if amount:
                panel.hlines(
                    k,
                    0,
                    sign * amount,
                    color=_COLORS[side],
                    alpha=0.86,
                    lw=2.6 if amount > maximum * 0.1 else 1.3,
                )
    for level in chart.geometry.levels:
        if level.kind in {"put", "call", "put2", "call2"}:
            panel.axhline(level.price, ls=":", lw=0.85, color=_COLORS[level.kind], alpha=0.55)
    panel.axhline(chart.bars[-1].close, ls=":", color=_TEXT, lw=1, alpha=0.65)
    for x, label, color in (
        (0.21, "PUT", _COLORS["put"]),
        (0.5, "OI", _MUTED),
        (0.79, "CALL", _COLORS["call"]),
    ):
        panel.text(
            x,
            1.037,
            label,
            transform=panel.transAxes,
            ha="center",
            va="center",
            fontsize=11,
            weight="bold",
            color=color,
        )
    panel.text(
        0.5,
        -0.028,
        "± " + _volume_number(maximum),
        color=_MUTED,
        ha="center",
        fontsize=11,
        transform=panel.transAxes,
    )


def _badges(fig: Figure, chart: Chart, zh: bool, families: list[str]) -> None:
    stats = chart.stats
    badges: list[tuple[str, str]] = []
    if stats["stage"] and chart.stages is None:
        stage = stats["stage"]
        title = f"均线阶段 {stage}" if zh else f"MA stage {stage}"
        badges.append((title, {2: _UP, 4: _DOWN}.get(stage, _MUTED)))
    alignment = stats["alignment"]
    if alignment:
        name, color = {
            "bullish": ("多头排列" if zh else "Bullish MAs", _UP),
            "bearish": ("空头排列" if zh else "Bearish MAs", _DOWN),
            "mixed": ("均线交错" if zh else "Mixed MAs", _MUTED),
        }[alignment]
        badges.append((name, color))
    ratio, chg = stats["rvol20"], stats["change_pct"]
    if not chart.intraday and ratio and chg and (ratio >= 1.5 or ratio < 0.8):
        if zh:
            name = ("放量" if ratio >= 1.5 else "缩量") + ("上涨" if chg > 0 else "下跌")
        else:
            name = ("Heavy" if ratio >= 1.5 else "Light") + (" up" if chg > 0 else " down")
        badges.append((name, _UP if chg > 0 else _DOWN))
    if stats["vcp"] in ("contracting", "broken_out"):
        name = (
            ("VCP 收缩" if zh else "VCP base")
            if stats["vcp"] == "contracting"
            else ("VCP 突破" if zh else "VCP break")
        )
        badges.append((name, "#c4a7ff"))
    if chart.rs and chart.rs[0].change_20_pct is not None:
        rs = chart.rs[0]
        value = rs.change_20_pct or 0
        badges.append((f"RS20 / {rs.symbol}  {value:+.1f}%", _UP if value >= 0 else _DOWN))
    right = 0.976
    for title, color in reversed(badges):
        item = fig.text(
            right,
            0.963,
            title,
            color=color,
            fontsize=13.5,
            fontfamily=families,
            ha="right",
            va="center",
            bbox=dict(fc=color + "1a", ec=color + "50", lw=0.8, boxstyle="round,pad=.42"),
        )
        right -= item.get_window_extent().width / fig.bbox.width + 0.025


def _figure_labels(
    fig: Figure,
    chart: Chart,
    zh: bool,
    families: list[str],
    price: Axes,
    vol: Axes,
    rs_ax: Axes | None,
) -> None:
    bars = chart.bars
    last = bars[-1]
    stats = chart.stats
    compact = chart.compact
    live = chart.intraday

    def text(
        x: float,
        y: float,
        label: str,
        color: str = _MUTED,
        size: float = 13,
        align: str = "left",
        bold: bool = False,
    ) -> None:
        fig.text(
            x,
            y,
            label,
            color=color,
            fontsize=size,
            fontfamily=families,
            va="center",
            ha=align,
            weight="bold" if bold else "normal",
        )

    text(0.022, 0.962, chart.symbol, _TEXT, min(26, 185 / len(chart.symbol)), bold=True)
    text(0.147, 0.962, ("日线" if zh else "1D") + f"   {bars[0].date}  –  {last.date}", _TEXT, 16)
    if live:
        text(
            0.386,
            0.962,
            ("盘中" if zh else "Intraday") + f"  {live.fetched_at:%H:%M} ET",
            _FORECAST,
            14,
        )
    if not compact:
        _badges(fig, chart, zh, families)

    def signed(value: float | None) -> tuple[str, str]:
        return (
            (f"{value:+.2f}%", _UP if value >= 0 else _DOWN) if value is not None else ("—", _MUTED)
        )

    delta, dc = signed(stats["change_pct"])
    gap, gc = signed(stats["from_ema9_pct"])
    if compact:
        text(
            0.945,
            0.962,
            (("现价" if zh else "Last") if live else ("收盘" if zh else "Close"))
            + f"   {_price(last.close)}   {delta}",
            dc,
            18,
            "right",
        )
    else:
        for i, (key, val) in enumerate(
            [
                ("O", last.open),
                ("H", last.high),
                ("L", last.low),
                (("现" if zh else "P") if live else "C", last.close),
            ]
        ):
            text(0.022 + i * 0.086, 0.918, f"{key}  {_price(val)}", dc if i == 3 else _TEXT, 14)
        text(0.366, 0.918, delta, dc, 15, bold=True)
        text(
            0.454, 0.918, "Vol  " + (_volume_number(last.volume) if last.volume else "—"), _TEXT, 14
        )
        ratio = stats["rvol20"]
        text(
            0.59,
            0.918,
            (("累计 RVOL  " if zh else "RVOL so far  ") if live else "RVOL  ")
            + (f"{ratio:.2f}×" if ratio else "—"),
            "#70c4ff" if ratio and ratio >= 1.5 else _TEXT,
            14,
        )
        text(0.715, 0.918, ("距 EMA9  " if zh else "vs EMA9  ") + gap, gc, 14)
        atr = stats["atr14_pct"]
        text(
            0.978,
            0.918,
            "ATR14  " + (f"{atr:.2f}%" if atr is not None else "—"),
            _TEXT,
            14,
            "right",
        )
    left = price.get_position().x0
    y = price.get_position().y1 + 0.02
    if chart.geometry.trendlines:
        text(
            price.get_position().x1 + 52 / fig.bbox.width,
            y,
            "趋势线与锚点" if zh else "TREND LINES",
            _MUTED,
            12,
        )
    if not compact:
        text(0.022, y, "关键价位" if zh else "LEVELS", _MUTED, 12)
        reference = ("距现价" if zh else "vs last") if live else ("距收盘" if zh else "vs close")
        text(left - 0.021, y, reference, _MUTED, 12, "right")
    for i, (name, curve) in enumerate(chart.averages.items()):
        value = _price(curve[-1]) if curve[-1] is not None else "—"
        text(
            left + i * price.get_position().width / len(chart.averages),
            y,
            f"{name.upper()}   {value}",
            _MA[name],
            13,
        )
    vpos = vol.get_position()
    title = ("盘中累计量" if zh else "VOL SO FAR") if live else ("成交量" if zh else "VOLUME")
    text(0.022, vpos.y0 + vpos.height * 0.78, title, _MUTED, 13)
    text(
        0.022,
        vpos.y0 + vpos.height * 0.53,
        _volume_number(last.volume) if last.volume else "—",
        _TEXT,
        17,
    )
    ma = stats["volume_ma20"]
    interval = live.volume_interval_80 if live else None
    if interval:
        low, high = interval
        text(
            0.022,
            vpos.y0 + vpos.height * 0.075,
            ("80% 预测区间   " if zh else "80% PI   ")
            + f"{_volume_number(low)} – {_volume_number(high)}",
            _TEXT,
            11,
        )
    text(
        0.022,
        vpos.y0 + vpos.height * 0.29,
        (
            ("动态预估   " if zh else "EST. VOL   ") + _volume_number(live.estimated_volume)
            if interval and live and live.estimated_volume
            else "MA20   " + (_volume_number(ma) if ma else "—")
        ),
        _FORECAST if interval else _MUTED,
        12,
    )
    if live and live.estimated_volume and not interval:
        label = "预计收盘量" if zh else "EST. VOL"
        if live.method == "linear":
            label = "线性预估" if zh else "LINEAR EST."
        text(
            0.022,
            vpos.y0 + vpos.height * 0.075,
            label + "   " + _volume_number(live.estimated_volume),
            _FORECAST,
            12,
        )
    elif not interval and not chart.missing_volume and not chart.compact:
        text(0.022, vpos.y0 + vpos.height * 0.075, "■  ≥ 2×", "#38bdf8", 11)
        text(0.079, vpos.y0 + vpos.height * 0.075, "■  ≥ 3×", "#c58aff", 11)
    if chart.missing_volume and not (live and live.estimated_volume):
        text(
            0.022,
            vpos.y0 + vpos.height * 0.09,
            "部分量缺失或为零" if zh else "Missing / zero volume",
            size=10,
        )
    if rs_ax is not None:
        rpos = rs_ax.get_position()
        text(
            0.022,
            rpos.y0 + rpos.height * 0.80,
            (
                ("相对强弱   ·   截至昨收" if zh else "RS   ·   prior close")
                if live
                else ("相对强弱   ·   起点 100" if zh else "RS   ·   base 100")
            ),
        )
        for i, comp in enumerate(chart.rs):
            color = ("#41d8ad", "#cb96ff")[i]
            rs_ax.plot(comp.values, lw=1.85, color=color)
            text(
                0.022,
                rpos.y0 + rpos.height * (0.52 - i * 0.26),
                f"vs {comp.symbol}    {comp.values[-1]:.2f}",
                color,
                13,
            )
        rs_ax.axhline(100, color=_MUTED, ls=(0, (4, 5)), lw=0.9)
        rs_ax.margins(y=0.16)
        rs_ax.yaxis.set_major_locator(MaxNLocator(nbins=4, prune="both"))
    note = "收盘数据 · 非实时" if zh else "Daily close · Not live"
    if live:
        note = (
            "盘中快照 · 可能延迟 · 斜纹为预计增量"
            if zh
            else "Intraday · May lag · Hatched = projected"
        )
        if live.estimated_volume is None:
            note = "盘中快照 · 可能延迟 · 暂无估算量" if zh else "Intraday · May lag · No forecast"
    elif chart.market_open:
        note = (
            "今日尚未收盘 · 已排除盘中数据" if zh else "Market open · Incomplete session excluded"
        )
    text(0.022, 0.019, note + "    /    " + ", ".join(sorted({b.source for b in bars})), size=11)
    quality = (
        ("完整" if zh else "complete")
        if len(bars) == chart.window
        else ("历史不足" if zh else "short history")
    )
    if live:
        quality = "今日未收盘" if zh else "partial today"
    sessions = f"{len(bars)} 个交易日" if zh else f"{len(bars)} sessions"
    if "avwap" in stats:
        if price.get_position().x1 < 0.78:
            text(
                0.978,
                vpos.y0 + vpos.height * 0.65,
                f"{sessions}   /   {quality}",
                size=12,
                align="right",
            )
            text(
                0.978,
                vpos.y0 + vpos.height * 0.38,
                (
                    (("现价距" if zh else "Last vs") if live else ("收盘距" if zh else "Close vs"))
                    + " AVWAP   "
                )
                + f"{stats['avwap']['from_avwap_pct']:+.2f}%",
                _MA["avwap"],
                12,
                "right",
            )
        vw = stats["avwap"]
        label = "日线估算" if zh else "daily estimate"
        anchor = vw["anchor"]
        text(0.49, 0.019, f"AVWAP   {anchor:%m/%d}   ·   {label}", _MA["avwap"], 11, "center")
    else:
        text(0.48, 0.019, f"{sessions}   /   {quality}", size=11, align="center")
    walls = chart.walls
    if walls.status == "ok":
        info = (
            f"期权未平仓量   ·   {len(walls.expirations)} 个到期日"
            if zh
            else f"Option OI   ·   {len(walls.expirations)} expirations"
        )
        info += f"   {walls.expirations[0]:%m/%d} – {walls.expirations[-1]:%m/%d}"
    elif walls.wall_status == "disabled":
        info = "期权墙已关闭" if zh else "Options disabled"
    elif walls.wall_status == "missing_side":
        info = "部分期权墙缺失" if zh else "Incomplete option walls"
    else:
        info = "期权数据不可用 · 未绘制期权墙" if zh else "Option data unavailable · Walls omitted"
    text(0.978, 0.019, info, size=11, align="right")


def _weekly_strip(
    ax: Axes, strip: Axes, data: dict[str, Any], zh: bool, families: list[str]
) -> None:
    colors = {
        "1": "#86bfff",
        "2": _UP,
        "3": "#f6c66c",
        "4": "#ff8590",
        "0": _MUTED,
        "unknown": "#68768a",
    }
    names = {"1": "筑底", "2": "上升", "3": "筑顶", "4": "下降", "0": "过渡", "unknown": "未知"}
    strip.set_axis_off()
    strip.text(
        -0.016,
        0.5,
        "周线阶段" if zh else "WEEKLY STAGE",
        transform=strip.transAxes,
        ha="right",
        va="center",
        color=_MUTED,
        family=families,
        size=10,
    )
    pixels = strip.bbox.width / (ax.get_xlim()[1] - ax.get_xlim()[0])
    for seg in data["segments"]:
        start, end = seg["first_index"] - 0.5, seg["last_index"] + 0.5
        stage = seg["stage"]
        strip.axvspan(start, end, color=colors[stage], linewidth=0)
        width = pixels * (end - start)
        if width < 30:
            continue
        title = "?" if stage == "unknown" else f"S{stage}"
        if width >= (84 if zh else 150):
            title += "  " + (names[stage] if zh else seg["phase"].capitalize())
        strip.text(
            (start + end) / 2,
            0.5,
            title,
            ha="center",
            va="center",
            color=_BG,
            family=families,
            size=10,
            weight="bold",
        )
    for event in data["transitions"]:
        ax.axvline(
            event["index"], linestyle="--", color=colors[event["to_stage"]], alpha=0.55, linewidth=1
        )


def draw(chart: Chart, directory: Path, lang: str) -> tuple[Path, dict[str, Any]]:
    font = _font(lang)
    zh = font is not None
    families = ["DejaVu Sans", font] if font else ["DejaVu Sans"]
    face = font or "DejaVu Sans"
    layout: dict[str, Any] = dict(language="zh" if zh else "en", merged_labels=[], hidden_labels=[])
    compact = chart.compact
    fig = Figure(figsize=(18, 12) if compact else (20, 15), dpi=100, facecolor=_BG)
    canvas = FigureCanvasAgg(fig)
    left = 0.18 if compact else 0.205
    label_width = 218 if chart.geometry.trendlines else 0
    right = (0.823 if chart.walls.profile else 0.937) - label_width / fig.bbox.width
    width = right - left
    height = 0.63 if compact else (0.539 if chart.rs else 0.637)
    bottom = (0.877 if compact else 0.86) - height
    gap = 0.032 if chart.stages else 0.0
    ax = fig.add_axes((left, bottom + gap, width, height - gap))
    vol_bottom = 0.204 if chart.rs else 0.078
    vol = fig.add_axes((left, vol_bottom, width, bottom - vol_bottom - 0.012), sharex=ax)
    rs_ax = fig.add_axes((left, 0.076, width, 0.115), sharex=ax) if chart.rs else None
    if rs_ax is not None:
        vol.tick_params(labelbottom=False)
    bars = chart.bars
    n = len(bars)
    last = bars[-1]
    for panel in [ax, vol] + ([rs_ax] if rs_ax is not None else []):
        panel.set_facecolor(_BG)
        panel.spines[:].set_visible(False)
        panel.yaxis.tick_right()
        panel.tick_params(colors=_MUTED, labelsize=12, length=0, pad=10)
        panel.grid(color="#293143", linewidth=0.65)
        panel.set_axisbelow(True)
    ax.tick_params(labelbottom=False)
    ax.tick_params(axis="y", pad=10 + label_width * 72 / fig.dpi)
    ax.yaxis.set_major_locator(MaxNLocator(nbins=10))
    ax.set_xlim(-1.5, n + 1)
    if chart.stages:
        strip = fig.add_axes((left, bottom - 0.004, width, 0.028), sharex=ax)
        _weekly_strip(ax, strip, chart.stages, zh, families)

    ticks = sorted({round(i * (n - 1) / 9) for i in range(10)})
    vol.set_xticks(ticks, [f"{bars[i].date:%m/%d}" for i in ticks])
    colors = [_UP if b.close >= b.open else _DOWN for b in bars]
    _volume(vol, chart, colors, zh, families)
    if not compact:
        ax.text(
            0.5,
            0.5,
            chart.symbol,
            transform=ax.transAxes,
            color=_TEXT,
            alpha=0.04,
            fontsize=min(115, 700 / len(chart.symbol)),
            ha="center",
            va="center",
            weight="bold",
            zorder=0.3,
        )
    ax.vlines(
        range(n), [b.low for b in bars], [b.high for b in bars], colors=colors, lw=1, zorder=3
    )
    candle_width = min(12, 0.62 * ax.bbox.width / (n + 2) * 72 / 100)
    ax.vlines(
        range(n),
        [b.open for b in bars],
        [b.close for b in bars],
        colors=colors,
        lw=candle_width,
        zorder=3,
    )
    prices = (
        [b.high for b in bars] + [b.low for b in bars] + [v.price for v in chart.geometry.levels]
    )
    prices.extend(chart.entry or ())
    for name, curve in chart.averages.items():
        prices.extend(x for x in curve if x is not None)
        ax.plot(
            range(n),
            [nan if v is None else v for v in curve],
            color=_MA[name],
            lw=1.9 if name == "avwap" else 1.35,
            alpha=0.95,
            zorder=4,
        )
    if "avwap" in chart.stats:
        anchor_index = chart.stats["avwap"]["index"]
        ax.scatter(
            anchor_index,
            chart.averages["avwap"][anchor_index],
            marker="D",
            s=42,
            facecolor=_MA["avwap"],
            edgecolor=_BG,
            zorder=7,
        )
    # Do not expand the scale for arbitrary extrapolations of long-broken lines.
    for line in chart.geometry.trendlines:
        if not line.broken_on:
            prices.append(line.projected_price)
        if line.parallel and not line.broken_on and not line.channel_breakout:
            prices.append(line.at(n - 1, parallel=True))
    margin = max(max(prices) - min(prices), last.close * 0.02) * 0.07
    ax.set_ylim(min(prices) - margin, max(prices) + margin)
    for i, b in enumerate(bars):
        if abs(b.open - b.close) < (ax.get_ylim()[1] - ax.get_ylim()[0]) / ax.bbox.height:
            ax.hlines(b.close, i - 0.32, i + 0.32, color=colors[i], lw=1.2, zorder=3)
    close_color = _DOWN if (chart.stats["change_pct"] or 0) < 0 else _UP
    ax.axhline(last.close, color=close_color, alpha=0.7, ls=":", lw=1.0)
    ax.text(
        1.005 + label_width / ax.bbox.width,
        last.close,
        _price(last.close),
        transform=ax.get_yaxis_transform(),
        va="center",
        color=_BG,
        fontsize=12,
        weight="bold",
        zorder=9,
        bbox=dict(boxstyle="round,pad=0.24", fc=close_color, ec="none"),
    )
    for tick, value in zip(ax.get_yticklabels(), ax.get_yticks()):
        if abs(value - last.close) * ax.bbox.height / (ax.get_ylim()[1] - ax.get_ylim()[0]) < 28:
            tick.set_visible(False)

    _figure_labels(fig, chart, zh, families, ax, vol, rs_ax)
    if chart.walls.profile:
        _profile(fig, ax, chart)
    canvas.draw()  # type: ignore[no-untyped-call]
    _labels(ax, chart, face, zh, layout)
    _trends(ax, chart, face, zh, layout)
    stamp = get_clock().now().strftime("%Y%m%d_%H%M%S_%f")
    try:
        directory = directory.expanduser().resolve()
        directory.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            prefix=f"{chart.symbol}_1D_{stamp}_",
            suffix=".png",
            dir=directory,
            delete=False,
        ) as stream:
            path = Path(stream.name)
            try:
                canvas.print_png(stream)  # type: ignore[no-untyped-call]
            except Exception:
                path.unlink(missing_ok=True)
                raise
    except OSError as exc:
        raise InvalidArgumentError("Cannot write PNG. Check --output-dir.") from exc
    return path, layout
