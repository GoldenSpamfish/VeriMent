"""Unit & integration tests for Veriment V4 UI standard, B-Rep manual renderer,
inline review widget, plot styling, and HyDraw wiring workbench template."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
import pytest

from cad_adapters.solidcraft.engine.manual_renderer import (
    VORON_ACTIVE_PRIMARY,
    VORON_BASE_LIGHT,
    VORON_FASTENER_STEEL,
    build_brep_step_commands,
    crop_drawing_sheet_to_model,
)
from cad_adapters.solidcraft.engine.wiring_lint import find_headless_browser, lint_workbench_html
from env_core.plot_style import detail_level_for_skill, get_palette, render_trust_bar_chart
from env_core.review_widget import ReviewSlide, write_inline_review_widget


REPO_ROOT = Path(__file__).resolve().parents[1]


def test_manual_renderer_command_sequence_and_border_crop(tmp_path: Path) -> None:
    png_p = tmp_path / "step_raw.png"
    svg_p = tmp_path / "step.svg"
    cmds = build_brep_step_commands(
        view={"direction": [-0.8, -0.4, -0.4], "up": [0.0, 0.0, 1.0]},
        scale="2.5:1",
        hide_bodies=["PTFE_Tube"],
        explode_moves=[(["Bolt_0", "Bolt_1"], [0, 0, 20])],
        color_groups=[
            (["Base"], VORON_BASE_LIGHT),
            (["Shroud"], VORON_ACTIVE_PRIMARY),
            (["Bolt_0", "Bolt_1"], VORON_FASTENER_STEEL),
        ],
        png_path=png_p,
        svg_path=svg_p,
    )
    names = [c["command"] for c in cmds]
    assert names[0] == "solid.remove"
    assert "solid.move" in names
    assert names.count("appearance.assign") == 3
    assert "drawing.sheet.set" in names
    view_cmd = next(c for c in cmds if c["command"] == "drawing.view.base")
    assert view_cmd["params"]["visual_style"] == "unlit_visible"
    assert view_cmd["params"]["tangent_edges"] == "hide"

    # Synthetic drawing PNG with ISO outer border frame and centered model
    im = Image.new("RGB", (1000, 700), (255, 255, 255))
    draw = ImageDraw.Draw(im)
    draw.rectangle([15, 15, 985, 685], outline=(0, 0, 0), width=3)  # outer ISO sheet border
    draw.rectangle([400, 250, 620, 450], fill=(123, 165, 220), outline=(20, 23, 26), width=2)
    im.save(png_p)

    cropped_p = tmp_path / "step_clean.png"
    cw, ch = crop_drawing_sheet_to_model(png_p, cropped_p, pad=10)
    assert 230 <= cw <= 255
    assert 210 <= ch <= 235
    arr = np.array(Image.open(cropped_p))
    # Outer corner of cropped model must be pure white (ISO frame stripped cleanly)
    assert tuple(arr[0, 0]) == (255, 255, 255)


def test_inline_review_widget_self_contained_and_pointer_drag(tmp_path: Path) -> None:
    img_a = tmp_path / "before.png"
    img_b = tmp_path / "after.png"
    Image.new("RGB", (320, 200), (30, 40, 50)).save(img_a)
    Image.new("RGB", (320, 200), (80, 120, 180)).save(img_b)

    out_html = tmp_path / "review.html"
    write_inline_review_widget(
        out_html,
        [
            ReviewSlide("Overview", "Updated housing", image_path=img_b),
            ReviewSlide("Before / After", "Wall compare", before_path=img_a, after_path=img_b),
        ],
    )
    txt = out_html.read_text(encoding="utf-8")
    assert "data:image/webp;base64," in txt
    assert "before.png" not in txt and "after.png" not in txt
    assert "setPointerCapture" in txt
    assert 'type="range"' not in txt
    assert "var(--foreground)" in txt
    assert "var(--card-border)" in txt


def test_plot_style_proficiency_and_trust_bar_chart(tmp_path: Path) -> None:
    assert detail_level_for_skill("unset") == "concise"
    assert detail_level_for_skill("learning") == "concise"
    assert detail_level_for_skill("comfortable") == "expert"
    assert detail_level_for_skill("expert") == "expert"
    assert detail_level_for_skill("expert", override="concise") == "concise"
    assert detail_level_for_skill("none", override="expert") == "expert"

    assert get_palette("light")["fig_bg"] == "#FFFFFF"
    assert get_palette("dark")["fig_bg"] == "#141414"

    for theme in ("light", "dark"):
        out_p = render_trust_bar_chart(
            tmp_path / f"trust_{theme}.png",
            title="Conducted noise",
            takeaway="Noise stays 25 dB below the limit, so the tether stays stable.",
            bars=[("Filtered PDU", 21.6, "primary"), ("Class B limit", 46.0, "limit"), ("Unfiltered", 97.9, "baseline")],
            limit_value=46.0,
            xlabel="Peak noise (dBµV)",
            unit="dBµV",
            theme=theme,
        )
        assert out_p.is_file()
        assert Image.open(out_p).size[0] >= 800


def test_templates_follow_v4_visual_rules_and_wiring_lint_zero_errors() -> None:
    wiring_tpl = REPO_ROOT / "templates" / "wiring_workbench.template.html"
    guide_tpl = REPO_ROOT / "templates" / "build_guide.template.html"
    assert wiring_tpl.is_file()
    assert guide_tpl.is_file()

    w_txt = wiring_tpl.read_text(encoding="utf-8")
    g_txt = guide_tpl.read_text(encoding="utf-8")

    # Zero legacy orange header chrome or :root clashes
    assert "#d95a11" not in w_txt.lower()
    assert ":root" not in w_txt
    assert "--vm-" in w_txt
    assert ":root" not in g_txt
    assert "--vm-" in g_txt

    try:
        find_headless_browser()
    except FileNotFoundError:
        pytest.skip("Headless Chromium/Edge not installed")

    report = lint_workbench_html(wiring_tpl, sheets=["#s0"])
    assert report["total_errors"] == 0, f"wiring_lint errors on starter template: {report}"


def test_a_browser_that_hangs_once_gets_a_second_try(monkeypatch):
    import subprocess

    from cad_adapters.solidcraft.engine import wiring_lint as w

    tries = []

    def run(cmd, **_k):
        tries.append(next(a for a in cmd if a.startswith("--user-data-dir=")))
        if len(tries) == 1:
            raise subprocess.TimeoutExpired(cmd, 45)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(w.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="Probe JSON"):  # it got an answer, and an empty one is still reported
        w.lint_workbench_html(Path(__file__).parents[1] / "templates" / "wiring_workbench.template.html", sheets=["#s0"], browser_path="browser")
    assert len(tries) == 2 and tries[0] != tries[1]
