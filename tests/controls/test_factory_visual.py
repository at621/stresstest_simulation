"""The software factory's visual check (.claude/skills/factory/visual.py).

A change to a page is judged by how the page looks in a browser: screenshots in light, dark and mobile
views, and the colours the browser computes for every visible text, with their contrast. The colour
arithmetic is tested here without a browser; one test drives a real browser where one is installed.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support import ROOT

VISUAL = ROOT / ".claude" / "skills" / "factory" / "visual.py"

pytestmark = pytest.mark.control("Repository rules")


@pytest.fixture(scope="module")
def visual():
    spec = importlib.util.spec_from_file_location("factory_visual", VISUAL)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    yield module
    sys.modules.pop(spec.name, None)


def test_the_script_names_its_own_dependency_and_imports_the_browser_only_to_use_it():
    """`uv run --script` reads the dependency from the script, so the project's own environment and lock
    file stay as they are, and the colour arithmetic loads without Playwright."""
    text = VISUAL.read_text(encoding="utf-8")
    assert text.startswith("# /// script\n") and '"playwright>=1.49,<2"' in text.split("# ///", 2)[1]
    assert "\nfrom playwright" not in text and "\nimport playwright" not in text


@pytest.mark.parametrize("text, colour", [
    ("rgb(255, 214, 10)", (255, 214, 10, 1.0)),
    ("rgba(0, 0, 0, 0)", (0, 0, 0, 0.0)),
    ("rgba(23, 32, 43, 0.5)", (23, 32, 43, 0.5)),
    ("rgb(10 20 30 / 0.25)", (10, 20, 30, 0.25)),
    ("rgb(10 20 30 / 40%)", (10, 20, 30, 0.4)),
    ("color(srgb 1 0.5 0 / 0.5)", (255, 127.5, 0, 0.5)),
    ("transparent", (0, 0, 0, 0.0)),
    ("oklch(0.7 0.1 200)", None),
    ("", None),
])
def test_a_computed_colour_is_read(visual, text, colour):
    found = visual.parse_colour(text)
    assert found == (pytest.approx(colour) if colour else None)


@pytest.mark.parametrize("fg, bg, ratio", [
    ((0, 0, 0), (255, 255, 255), 21.0),
    ((255, 255, 255), (255, 255, 255), 1.0),
    ((0x76, 0x76, 0x76), (255, 255, 255), 4.54),  # the WCAG's own example of a grey that just passes AA
])
def test_contrast_is_the_wcag_ratio(visual, fg, bg, ratio):
    assert visual.contrast(fg, bg) == pytest.approx(ratio, abs=0.01)
    assert visual.contrast(bg, fg) == pytest.approx(ratio, abs=0.01)


def test_a_see_through_background_is_laid_over_what_is_behind_it(visual):
    canvas = (255, 255, 255, 1.0)
    assert visual.backdrop(["rgba(0, 0, 0, 0)", "rgb(255, 214, 10)", "rgb(0, 0, 0)"], canvas) == (255, 214, 10)
    assert visual.backdrop(["rgba(0, 0, 0, 0.5)"], canvas) == pytest.approx((127.5, 127.5, 127.5))
    assert visual.backdrop([], (18, 18, 18, 1.0)) == (18, 18, 18)
    assert visual.backdrop(["oklch(0.7 0.1 200)"], canvas) is None


@pytest.mark.parametrize("size, weight, large", [(24, 400, True), (18.67, 700, True), (18.67, 400, False),
                                                 (17, 700, False), (13.5, 400, False)])
def test_large_text_needs_less_contrast(visual, size, weight, large):
    assert visual.large(size, weight) is large
    assert visual.needed(size, weight) == (3.0 if large else 4.5)


def item(text, color, backgrounds, size=13.5, weight=400, image=False, tag="p"):
    return {"text": text, "tag": tag, "color": color, "backgrounds": backgrounds, "size": size, "weight": weight,
            "image": image}


def test_the_texts_below_aa_are_listed_lowest_first_and_each_once(visual):
    items = [
        item("Stress engine control room", "rgb(26, 26, 26)", ["rgb(255, 214, 10)"], 17, 600, tag="h1"),
        item("faint", "rgb(200, 200, 200)", ["rgba(0, 0, 0, 0)", "rgb(255, 255, 255)"]),
        item("faint", "rgb(200, 200, 200)", ["rgb(255, 255, 255)"]),
        item("grey", "rgb(150, 150, 150)", ["rgb(255, 255, 255)"]),
        item("big grey", "rgb(140, 140, 140)", ["rgb(255, 255, 255)"], 24),
        item("on a picture", "rgb(0, 0, 0)", ["rgba(0, 0, 0, 0)"], image=True),
        item("odd colour", "oklch(0.5 0.1 20)", ["rgb(255, 255, 255)"]),
    ]
    judged = visual.judge(items, (255, 255, 255, 1.0))
    assert judged["texts"] == 7
    assert [entry["text"] for entry in judged["below_aa"]] == ["faint", "grey"]
    assert judged["below_aa"][0]["ratio"] < judged["below_aa"][1]["ratio"] < 4.5
    assert judged["below_aa"][0]["count"] == 2
    assert judged["unknown"] == [{"text": "on a picture", "tag": "p", "why": "background image"},
                                 {"text": "odd colour", "tag": "p", "why": "colour not read"}]
    assert judged["lowest"] == judged["below_aa"][0]["ratio"]
    title = next(entry for entry in judged["texts_by_tag"]["h1"])
    assert title["colour"] == "#1a1a1a" and title["background"] == "#ffd60a" and title["ratio"] > 4.5


def test_a_page_is_the_control_room_or_an_html_file_inside_the_checkout(visual, tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "flow.html").write_text("<p>x</p>", encoding="utf-8")
    assert visual.target(tmp_path, "control_room") == ("server", None)
    assert visual.target(tmp_path, "docs/flow.html") == ("file", tmp_path / "docs" / "flow.html")
    for page in ("docs/missing.html", "../outside.html", "docs/notes.md"):
        with pytest.raises(visual.Refused):
            visual.target(tmp_path, page)


def test_the_summary_for_the_owner_names_each_view_and_what_fell_short(visual):
    result = {"pages": [{"page": "control_room", "views": {
        "light": {"shot": "control_room/light.png", "full": "control_room/light-full.png", "width": 1280,
                  "height": 800, "page_height": 2400, "overflow_x": False, "errors": [],
                  "judged": {"texts": 40, "below_aa": [], "unknown": [], "lowest": 5.1,
                             "texts_by_tag": {"h1": [{"text": "Stress engine control room", "colour": "#1a1a1a",
                                                      "background": "#ffd60a", "ratio": 13.9, "needed": 4.5}]}}},
        "mobile": {"shot": "control_room/mobile.png", "full": "control_room/mobile-full.png", "width": 390,
                   "height": 844, "page_height": 5000, "overflow_x": True, "errors": ["TypeError: x is undefined"],
                   "judged": {"texts": 40, "below_aa": [{"text": "faint", "tag": "p", "colour": "#c8c8c8",
                                                         "background": "#ffffff", "ratio": 1.7, "needed": 4.5,
                                                         "count": 2}],
                              "unknown": [], "lowest": 1.7, "texts_by_tag": {}}}}}]}
    text = visual.markdown(result)
    assert text.startswith("#### Visual check")
    for part in ("control_room", "light", "mobile", "`control_room/light.png`", "Stress engine control room",
                 "13.9:1", "faint", "1.7:1", "wider than the screen", "TypeError: x is undefined"):
        assert part in text, part


def browser():
    """An installed Edge or Chrome, which Playwright drives without downloading a browser of its own."""
    for path in (Path(os.environ.get("PROGRAMFILES(X86)", "C:/Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe",
                 Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "Google/Chrome/Application/chrome.exe"):
        if path.exists():
            return path
    return shutil.which("google-chrome") or shutil.which("microsoft-edge")


@pytest.mark.skipif(bool(os.environ.get("CI")) or not browser() or not shutil.which("uv"),
                    reason="needs uv and an installed Edge or Chrome; CI has no browser for it")
def test_a_page_is_screenshot_in_three_views_and_its_contrast_measured(tmp_path):
    (tmp_path / "page.html").write_text(
        "<!doctype html><meta name='viewport' content='width=device-width'>"
        "<style>body{background:#fff;color:#111} @media (prefers-color-scheme: dark){body{background:#111;"
        "color:#eee}} .faint{color:#ccc} h1{background:#ffd60a;color:#1a1a1a}</style>"
        "<h1>Title</h1><p>Plain text</p><p class='faint'>Faint text</p>", encoding="utf-8")
    out = tmp_path / "visual"
    result = subprocess.run(["uv", "run", "--script", str(VISUAL), "--root", str(tmp_path), "--out", str(out),
                             "--page", "page.html"], capture_output=True, text=True, encoding="utf-8",
                            check=False, timeout=300)
    assert result.returncode == 0, result.stderr
    checks = json.loads((out / "checks.json").read_text(encoding="utf-8"))
    views = checks["pages"][0]["views"]
    assert set(views) == {"light", "dark", "mobile"}
    for name, view in views.items():
        assert (out / view["shot"]).stat().st_size > 1000, name
        assert (out / view["full"]).exists(), name
    assert views["mobile"]["width"] == 390
    assert [entry["text"] for entry in views["light"]["judged"]["below_aa"]] == ["Faint text"]
    assert views["dark"]["judged"]["below_aa"] == [], "#ccc on #111 is readable"
    assert views["dark"]["judged"]["texts_by_tag"]["h1"][0]["background"] == "#ffd60a"
    assert "Faint text" in (out / "checks.md").read_text(encoding="utf-8")


def test_a_page_the_change_removed_is_noted_not_refused(visual, tmp_path):
    """git lists a deleted page among the changed files; there is nothing to show, so the check notes it and
    goes on, rather than stopping the run (first review of pull request #10)."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "kept.html").write_text("<p>x</p>", encoding="utf-8")
    assert visual.present(tmp_path, ["control_room", "docs/kept.html", "docs/gone.html"]) == (
        ["control_room", "docs/kept.html"], ["docs/gone.html"])
    text = visual.markdown({"pages": [], "removed": ["docs/gone.html"]})
    assert "`docs/gone.html`" in text and "not in the checkout" in text


def test_the_control_room_is_shown_at_its_first_step_and_says_so(visual):
    text = visual.markdown({"pages": [{"page": "control_room", "views": {}}]})
    assert "first step" in text
