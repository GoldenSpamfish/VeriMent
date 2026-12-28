"""Unadorned Matplotlib light, MATLAB R2025a dark, and proficiency-adaptive trust plot styling.

Implements Veriment's visual standard (`docs/UI_STYLE_GUIDE.md`):
  - Strictly one chart per image (4:3 or 1:1) for narrow side panes and mobile readability.
  - Authentic Matplotlib light default + optional MATLAB R2025a dark (#141414 / #1E1E1E).
  - Proficiency-adaptive detail mapped to `user_profile.SKILL_CATALOG` levels:
      * `unset` / `none` / `learning` -> concise trust comparison visual + "this shows X, therefore Y".
      * `comfortable` / `expert`      -> full engineering plot with limit curves and margins.
"""

from __future__ import annotations

from pathlib import Path
import threading
from typing import Any, Mapping, Optional, Sequence, Tuple

_PLOT_LOCK = threading.RLock()
FAST_PNG_KWARGS: dict[str, Any] = {"compress_level": 1}


def safe_savefig(fig: Any, out_path: str | Path, **kwargs: Any) -> Path:
    """Save a Matplotlib figure with fast PNG compression (`compress_level=1`) and parent dir creation."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    fmt = str(kwargs.get("format") or "").strip().lower()
    is_png = fmt == "png" or (not fmt and out.suffix.lower() == ".png")
    if is_png:
        pil_kw = dict(kwargs.get("pil_kwargs") or {})
        pil_kw.setdefault("compress_level", 1)
        kwargs["pil_kwargs"] = pil_kw
    with _PLOT_LOCK:
        fig.savefig(out, **kwargs)
    return out


def _wrap_fast_png_savefig(fig: Any) -> None:
    """Ensure `fig.savefig(*.png)` uses fast Pillow `compress_level=1` and thread-safe locking."""
    try:
        if getattr(fig, "_veriment_fast_png_wrapped", False):
            return
        orig_savefig = getattr(fig, "savefig", None)
        if not callable(orig_savefig):
            return

        def _fast_savefig(fname: Any, *args: Any, **kwargs: Any) -> Any:
            fmt = str(kwargs.get("format") or "").strip().lower()
            is_png = fmt == "png" or (
                not fmt and isinstance(fname, (str, Path)) and str(fname).lower().endswith(".png")
            )
            if is_png:
                pil_kw = dict(kwargs.get("pil_kwargs") or {})
                pil_kw.setdefault("compress_level", 1)
                kwargs["pil_kwargs"] = pil_kw
            with _PLOT_LOCK:
                return orig_savefig(fname, *args, **kwargs)

        fig.savefig = _fast_savefig
        fig._veriment_fast_png_wrapped = True
    except Exception:
        pass


LIGHT_PALETTE = {
    "fig_bg": "#FFFFFF",
    "ax_bg": "#FFFFFF",
    "fg": "#14171A",
    "muted": "#4B5563",
    "spine": "#6B7280",
    "grid": "#E5E7EB",
    "primary": "#1F77B4",
    "secondary": "#E08D8D",
    "tertiary": "#2E8B57",
    "limit": "#14171A",
    "band": "#FEF3C7",
    "bar_muted": "#CBD5E1",
    "bar_limit": "#6B7280",
}

DARK_PALETTE = {
    "fig_bg": "#141414",
    "ax_bg": "#1E1E1E",
    "fg": "#E6E6E6",
    "muted": "#A6A6A6",
    "spine": "#4B4B4B",
    "grid": "#2D2D2D",
    "primary": "#38B6FF",
    "secondary": "#B4532A",
    "tertiary": "#5FB38A",
    "limit": "#E6E6E6",
    "band": "#3A311D",
    "bar_muted": "#475569",
    "bar_limit": "#94A3B8",
}


def detail_level_for_skill(
    skill_level: Optional[str],
    override: str = "auto",
) -> str:
    """Resolve plot detail level (`'concise'` or `'expert'`) from user profile skill proficiency."""
    ov = (override or "auto").strip().lower()
    if ov in ("concise", "simple", "trust"):
        return "concise"
    if ov in ("expert", "detailed", "full"):
        return "expert"
    lvl = (skill_level or "unset").strip().lower()
    if lvl in ("comfortable", "expert", "advanced", "proficient"):
        return "expert"
    return "concise"


def get_palette(theme: str = "light") -> dict[str, str]:
    """Return the Veriment plot color palette for `'light'` (Matplotlib) or `'dark'` (MATLAB)."""
    return dict(DARK_PALETTE if (theme or "light").strip().lower() == "dark" else LIGHT_PALETTE)


def apply_veriment_plot_style(
    fig: Any,
    ax: Any,
    *,
    theme: str = "light",
    title: Optional[str] = None,
    xlabel: Optional[str] = None,
    ylabel: Optional[str] = None,
    grid_axis: str = "both",
    despine_top_right: bool = False,
) -> dict[str, str]:
    """Apply clean, unadorned Veriment styling to a single Matplotlib figure/axes pair."""
    pal = get_palette(theme)
    fig.patch.set_facecolor(pal["fig_bg"])
    ax.set_facecolor(pal["ax_bg"])

    ax.tick_params(colors=pal["fg"], labelsize=10)
    for side, spine in ax.spines.items():
        if despine_top_right and side in ("top", "right"):
            spine.set_visible(False)
        else:
            spine.set_visible(True)
            spine.set_color(pal["spine"])
            spine.set_linewidth(0.8)

    ax.grid(True, axis=grid_axis, which="major", color=pal["grid"], linewidth=0.75, alpha=0.9)
    ax.set_axisbelow(True)

    if title:
        ax.set_title(title, color=pal["fg"], fontsize=13, fontweight="bold", pad=10)
    if xlabel:
        ax.set_xlabel(xlabel, color=pal["fg"], fontsize=10.5, labelpad=6)
    if ylabel:
        ax.set_ylabel(ylabel, color=pal["fg"], fontsize=10.5, labelpad=6)
    _wrap_fast_png_savefig(fig)
    return pal


def render_trust_bar_chart(
    out_png: str | Path,
    *,
    title: str,
    takeaway: str,
    bars: Sequence[Tuple[str, float, str]],
    limit_value: Optional[float] = None,
    xlabel: str = "",
    unit: str = "",
    theme: str = "light",
    figsize: Tuple[float, float] = (6.0, 4.8),
    dpi: int = 160,
) -> Path:
    """Render a clean low-proficiency trust comparison chart with a 1-line plain-English takeaway.

    Args:
        out_png: Destination PNG file path.
        title: Short plain title (e.g., ``"Conducted noise"``).
        takeaway: One plain-English "this shows X, therefore Y" sentence.
        bars: Sequence of ``(label, value, role)`` where ``role`` is ``"primary"``,
            ``"limit"``, or ``"baseline"``.
        limit_value: Optional vertical dashed reference threshold.
        xlabel: Bottom axis label.
        unit: Unit suffix for inline bar value labels (e.g. ``"dBµV"``).
        theme: ``"light"`` or ``"dark"``.
    """
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    pal = get_palette(theme)
    fig, ax = plt.subplots(figsize=figsize, dpi=dpi)
    apply_veriment_plot_style(
        fig,
        ax,
        theme=theme,
        xlabel=xlabel,
        grid_axis="x",
        despine_top_right=True,
    )

    labels = [b[0] for b in bars]
    vals = [float(b[1]) for b in bars]
    role_map = {
        "primary": pal["primary"],
        "limit": pal["bar_limit"],
        "baseline": pal["bar_muted"],
    }
    colors = [role_map.get(b[2], pal["bar_muted"]) for b in bars]

    if not bars:
        ax.set_yticks([])
        ax.set_xlim(0.0, 1.0)
        ax.text(0.5, 0.5, "No values to display", ha="center", va="center", fontsize=10.5, color=pal["muted"], transform=ax.transAxes)
    else:
        y_pos = list(range(len(bars)))
        ax.barh(y_pos, vals, height=0.42, color=colors, edgecolor="none")
        ax.set_yticks(y_pos)
        ax.set_yticklabels(labels, fontsize=10.5, color=pal["fg"])
        ax.invert_yaxis()

        all_x = list(vals) + ([float(limit_value)] if limit_value is not None else [])
        vmin = min(0.0, min(all_x))
        vmax = max(0.0, max(all_x))
        if vmax <= vmin:
            vmax = vmin + 1.0
        span = vmax - vmin
        x_lo = (vmin - span * 0.22) if vmin < 0.0 else 0.0
        x_hi = vmax + span * 0.22
        ax.set_xlim(x_lo, x_hi)
        if vmin < 0.0:
            ax.axvline(0.0, color=pal["spine"], linewidth=0.9)

        if limit_value is not None:
            ax.axvline(float(limit_value), color=pal["limit"], linestyle="--", linewidth=1.4)

        suffix = f" {unit}" if unit else ""
        pad = span * 0.02
        for y, v in zip(y_pos, vals):
            val_txt = f"{v:.0f}{suffix}" if abs(v - round(v)) < 0.05 else f"{v:.1f}{suffix}"
            if v < 0.0:
                ax.text(v - pad, y, val_txt, va="center", ha="right", fontsize=10, color=pal["fg"])
            else:
                ax.text(v + pad, y, val_txt, va="center", ha="left", fontsize=10, color=pal["fg"])

    fig.text(0.06, 0.93, title, fontsize=13.5, fontweight="bold", color=pal["fg"])
    fig.text(0.06, 0.865, takeaway, fontsize=10.0, color=pal["muted"])
    fig.subplots_adjust(left=0.24, right=0.95, top=0.78, bottom=0.14)

    out = safe_savefig(fig, out_png, dpi=dpi, facecolor=pal["fig_bg"])
    with _PLOT_LOCK:
        plt.close(fig)
    return out
