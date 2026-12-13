# /// script
# requires-python = ">=3.12"
# dependencies = ["playwright>=1.49,<2"]
# ///
"""The software factory's visual check: how a changed page looks, for the Reviewer to inspect.

Used by the /factory skill (SKILL.md beside this file), from the repository root:

    uv run --script .claude/skills/factory/visual.py --root <worktree> --out <folder> --page control_room

uv reads the dependency above, so neither the project's environment nor its lock file changes. Playwright
drives an installed Edge or Chrome; it downloads no browser of its own.

For each page (`control_room`, which starts that checkout's control room, or an HTML file under it) it
makes three views: light and dark at 1280x800, and a phone at 390x844 in light. Each view gives a
screenshot of what fits on the screen and one of the whole page, and, for every visible text, the
colour and background the browser computed and their WCAG contrast. `checks.json` holds it all;
`checks.md` is the summary posted on the pull request. Contrast is measured, never judged here: the
Reviewer opens every screenshot and decides.

A page the change removed is noted, not shown. The control room is shown as it opens, at its first step.

Exit 0 when every view was made, 5 when the check could not be made (no browser, the room did not start,
the browser failed on a page).
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

VIEWS = {
    "light": {"viewport": {"width": 1280, "height": 800}, "color_scheme": "light"},
    "dark": {"viewport": {"width": 1280, "height": 800}, "color_scheme": "dark"},
    "mobile": {"viewport": {"width": 390, "height": 844}, "color_scheme": "light", "is_mobile": True,
               "has_touch": True},
}
# What the browser paints behind a page with no background of its own: white, or Chromium's dark canvas
# when the page declares a dark colour scheme.
CANVAS = {"light": (255.0, 255.0, 255.0, 1.0), "dark": (18.0, 18.0, 18.0, 1.0)}
CHANNELS = ("msedge", "chrome", None)  # None: a Chromium that `playwright install` put there, if any
AA, AA_LARGE = 4.5, 3.0
HEADINGS = ("h1", "h2", "h3")
ROOM_READY = re.compile(r"control room at (http://\S+)")
MOST_UNKNOWN = 50

# Every element with text of its own that the page shows: its text, colour, size, weight, and the
# background colours from it outwards up to the first opaque one, or that a background image stands in
# the way.
COLLECT = """() => {
  const items = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT);
  for (let el = document.body; el && items.length < 3000; el = walker.nextNode()) {
    const own = Array.from(el.childNodes).filter(n => n.nodeType === 3).map(n => n.textContent)
      .join(" ").replace(/\\s+/g, " ").trim();
    if (!own) continue;
    const style = getComputedStyle(el);
    const box = el.getBoundingClientRect();
    if (style.visibility !== "visible" || box.width < 1 || box.height < 1) continue;
    let seen = true;
    for (let up = el; up; up = up.parentElement) {
      if (parseFloat(getComputedStyle(up).opacity) === 0) { seen = false; break; }
    }
    if (!seen) continue;
    const backgrounds = [];
    let image = false;
    for (let up = el; up; up = up.parentElement) {
      const s = getComputedStyle(up);
      if (s.backgroundImage && s.backgroundImage !== "none") { image = true; break; }
      backgrounds.push(s.backgroundColor);
      if (/^rgb\\(/.test(s.backgroundColor)) break;
    }
    items.push({text: own.slice(0, 80), tag: el.tagName.toLowerCase(), color: style.color, backgrounds,
                size: parseFloat(style.fontSize), weight: parseInt(style.fontWeight, 10) || 400, image});
  }
  const root = document.documentElement;
  return {items, colorScheme: getComputedStyle(root).colorScheme || "",
          scrollWidth: root.scrollWidth, innerWidth: window.innerWidth, scrollHeight: root.scrollHeight};
}"""


class Refused(Exception):
    """The check cannot be made as asked."""


# --- colours and contrast --------------------------------------------------------------------------

NUMBER = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?%?"


def _alpha(text: str | None) -> float:
    if text is None:
        return 1.0
    return float(text[:-1]) / 100 if text.endswith("%") else float(text)


def parse_colour(text: str) -> tuple[float, float, float, float] | None:
    """A computed CSS colour as red, green and blue from 0 to 255 and alpha from 0 to 1; None for a
    form this check does not read (oklch, lab and the like)."""
    text = (text or "").strip().lower()
    if text == "transparent":
        return (0.0, 0.0, 0.0, 0.0)
    found = re.fullmatch(rf"rgba?\(\s*({NUMBER})[\s,]+({NUMBER})[\s,]+({NUMBER})\s*(?:[,/]\s*({NUMBER}))?\s*\)", text)
    if found:
        red, green, blue = (float(part) for part in found.groups()[:3])
        return (red, green, blue, _alpha(found.group(4)))
    found = re.fullmatch(rf"color\(\s*srgb\s+({NUMBER})\s+({NUMBER})\s+({NUMBER})\s*(?:/\s*({NUMBER}))?\s*\)", text)
    if found:
        red, green, blue = (float(part) * 255 for part in found.groups()[:3])
        return (red, green, blue, _alpha(found.group(4)))
    return None


def over(top: tuple[float, ...], bottom: tuple[float, ...]) -> tuple[float, float, float]:
    """A colour laid over an opaque one."""
    alpha = top[3]
    return tuple(top[i] * alpha + bottom[i] * (1 - alpha) for i in range(3))


def backdrop(chain: list[str], canvas: tuple[float, ...]) -> tuple[float, float, float] | None:
    """The colour behind a text: its element's background and its ancestors', listed from the element
    outwards, laid over the canvas from the outside in. None when one of them cannot be read."""
    colour = tuple(canvas[:3])
    for text in reversed(chain):
        found = parse_colour(text)
        if found is None:
            return None
        colour = over(found, colour)
    return colour


def luminance(colour: tuple[float, ...]) -> float:
    def channel(value: float) -> float:
        value /= 255
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
    red, green, blue = (channel(value) for value in colour[:3])
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(one: tuple[float, ...], other: tuple[float, ...]) -> float:
    """The WCAG contrast ratio of two opaque colours, from 1 to 21."""
    light, dark = sorted((luminance(one), luminance(other)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def large(size: float, weight: int) -> bool:
    """Large text in WCAG's sense: 18 pt (24 px), or 14 pt (18.66 px) in bold."""
    return size >= 24 or (size >= 18.66 and weight >= 700)


def needed(size: float, weight: int) -> float:
    return AA_LARGE if large(size, weight) else AA


def hex_colour(colour: tuple[float, ...]) -> str:
    return "#" + "".join(f"{min(255, max(0, round(value))):02x}" for value in colour[:3])


def judge(items: list[dict], canvas: tuple[float, ...]) -> dict:
    """Each text's contrast against what lies behind it. The texts below WCAG AA, lowest first, each
    text, colour and background once with how often it appears; the headings; and the texts not
    measured, because a background image stands behind them or a colour could not be read."""
    measured: dict[tuple, dict] = {}
    unknown: list[dict] = []
    for item in items:
        why = "background image" if item.get("image") else ""
        text_colour = parse_colour(item.get("color", ""))
        behind = None if why else backdrop(item.get("backgrounds") or [], canvas)
        if not why and (text_colour is None or behind is None):
            why = "colour not read"
        if why:
            entry = {"text": item.get("text", ""), "tag": item.get("tag", ""), "why": why}
            if entry not in unknown and len(unknown) < MOST_UNKNOWN:
                unknown.append(entry)
            continue
        shown = over(text_colour, behind)
        entry = {"text": item.get("text", ""), "tag": item.get("tag", ""), "colour": hex_colour(shown),
                 "background": hex_colour(behind), "ratio": round(contrast(shown, behind), 2),
                 "needed": needed(float(item.get("size") or 0), int(item.get("weight") or 400)), "count": 0}
        key = (entry["text"], entry["tag"], entry["colour"], entry["background"])
        measured.setdefault(key, entry)["count"] += 1
    entries = list(measured.values())
    below = sorted((entry for entry in entries if entry["ratio"] < entry["needed"]), key=lambda entry: entry["ratio"])
    by_tag = {tag: [entry for entry in entries if entry["tag"] == tag] for tag in HEADINGS}
    return {"texts": len(items), "below_aa": below, "unknown": unknown,
            "lowest": min((entry["ratio"] for entry in entries), default=None),
            "texts_by_tag": {tag: found for tag, found in by_tag.items() if found}}


# --- the pages -------------------------------------------------------------------------------------

def target(root: Path, page: str) -> tuple[str, Path | None]:
    """`control_room`, or an HTML file inside the checkout."""
    if page == "control_room":
        return ("server", None)
    path = Path(root) / page
    inside = Path(root).resolve()
    resolved = path.resolve()
    if resolved != inside and inside not in resolved.parents:
        raise Refused(f"{page} lies outside {root}")
    if resolved.suffix.lower() not in (".html", ".htm"):
        raise Refused(f"{page} is not an HTML page")
    if not resolved.is_file():
        raise Refused(f"{page} does not exist in {root}")
    return ("file", path)


def present(root: Path, pages: list[str]) -> tuple[list[str], list[str]]:
    """The pages to show, and those the change removed: git lists a deleted file among the changed ones,
    and there is nothing of it to show."""
    shown, removed = [], []
    for page in pages:
        (shown if page == "control_room" or (Path(root) / page).exists() else removed).append(page)
    return shown, removed


def slug(page: str) -> str:
    return re.sub(r"[^\w-]+", "-", re.sub(r"\.html?$", "", page, flags=re.IGNORECASE)).strip("-")


class Room:
    """The checkout's own control room, on a free port, for as long as the check needs it."""

    def __init__(self, root: Path):
        python = next((path for path in (root / ".venv" / "Scripts" / "python.exe", root / ".venv" / "bin" / "python")
                       if path.exists()), None)
        command = [str(python)] if python else ["uv", "run", "python"]
        env = {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"}
        self.process = subprocess.Popen([*command, "control_room/server.py", "--no-browser", "--port", "0"],
                                        cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        text=True, encoding="utf-8", errors="replace")
        lines: queue.Queue[str | None] = queue.Queue()
        threading.Thread(target=self._read, args=(lines,), daemon=True).start()
        said = []
        while True:
            try:
                line = lines.get(timeout=300)
            except queue.Empty:
                self.stop()
                raise Refused("the control room did not start within 5 minutes") from None
            if line is None:
                self.stop()
                raise Refused("the control room stopped before it was ready:\n" + "".join(said[-20:]))
            said.append(line)
            found = ROOM_READY.search(line)
            if found:
                self.url = found.group(1)
                return

    def _read(self, lines: queue.Queue) -> None:
        for line in self.process.stdout:
            lines.put(line)
        lines.put(None)

    def stop(self) -> None:
        if self.process.poll() is None:
            if os.name == "nt":  # uv run, if used, has a child of its own
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.process.pid)], capture_output=True, check=False)
            else:
                self.process.terminate()
            self.process.wait(timeout=30)


def launch(playwright):
    from playwright.sync_api import Error

    tried = []
    for channel in CHANNELS:
        try:
            return playwright.chromium.launch(channel=channel, headless=True) if channel \
                else playwright.chromium.launch(headless=True)
        except Error as exc:  # this browser is not there: try the next
            tried.append(f"{channel or 'chromium'}: {str(exc).splitlines()[0]}")
    raise Refused("no browser to drive: install Edge or Chrome, or run "
                  "`uv run --with playwright playwright install chromium` (" + "; ".join(tried) + ")")


def view(browser, url: str, name: str, folder: Path, out: Path) -> dict:
    from playwright.sync_api import TimeoutError as Timeout

    context = browser.new_context(**VIEWS[name])
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error).splitlines()[0][:300]))
    page.on("console", lambda message: errors.append(message.text[:300]) if message.type == "error" else None)
    page.goto(url, wait_until="load", timeout=60_000)
    settled = True
    try:
        page.wait_for_load_state("networkidle", timeout=15_000)
    except Timeout:  # a page that keeps polling is shown as it stands
        settled = False
    page.wait_for_timeout(500)
    shot, full = folder / f"{name}.png", folder / f"{name}-full.png"
    page.screenshot(path=str(shot))
    page.screenshot(path=str(full), full_page=True)
    found = page.evaluate(COLLECT)
    context.close()
    canvas = CANVAS["dark" if name == "dark" and "dark" in found["colorScheme"] else "light"]
    return {"shot": shot.relative_to(out).as_posix(), "full": full.relative_to(out).as_posix(),
            "width": VIEWS[name]["viewport"]["width"], "height": VIEWS[name]["viewport"]["height"],
            "page_height": found["scrollHeight"], "overflow_x": found["scrollWidth"] > found["innerWidth"] + 1,
            "settled": settled, "errors": errors[:20], "judged": judge(found["items"], canvas)}


def check(root: Path, out: Path, pages: list[str]) -> dict:
    shown, removed = present(root, pages)
    targets = [(page, *target(root, page)) for page in shown]
    result = {"pages": [], "removed": removed}
    if not targets:
        return result
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError as exc:
        raise Refused(f"Playwright is not installed; run this with `uv run --script` ({exc})") from exc
    try:
        return shoot(root, out, targets, result, sync_playwright)
    except Error as exc:  # the browser failed on a page: a timeout, a navigation error
        raise Refused(f"the browser failed: {str(exc).splitlines()[0]}") from exc


def shoot(root: Path, out: Path, targets: list[tuple], result: dict, sync_playwright) -> dict:
    with sync_playwright() as playwright:
        browser = launch(playwright)
        result["browser"] = f"{browser.browser_type.name} {browser.version}"
        for page, kind, path in targets:
            folder = out / slug(page)
            folder.mkdir(parents=True, exist_ok=True)
            room = Room(root) if kind == "server" else None
            try:
                url = room.url if room else path.resolve().as_uri()
                views = {name: view(browser, url, name, folder, out) for name in VIEWS}
            finally:
                if room:
                    room.stop()
            result["pages"].append({"page": page, "views": views})
        browser.close()
    return result


# --- the summary for the pull request --------------------------------------------------------------

def cell(text: object) -> str:
    return str(text).replace("|", "\\|").replace("`", "'").replace("\n", " ")


def ratio(value: float | None) -> str:
    return "none measured" if value is None else f"{value:.1f}:1"


def markdown(result: dict) -> str:
    """The check for the owner and the Reviewer: per page and view, the screenshots, the headings'
    colours, the texts below WCAG AA, a page wider than the screen and the page's script errors."""
    lines = ["#### Visual check", "",
             "Screenshots and the colours the browser computed"
             + (f", in {result['browser']}" if result.get("browser") else "")
             + ". Contrast is WCAG's: AA asks 4.5:1 for text, 3:1 for large text. The Reviewer opens every "
               "screenshot before it judges the change.", ""]
    for page in result.get("removed", []):
        lines += [f"Not shown: `{cell(page)}` is not in the checkout; the change removed it.", ""]
    for found in result["pages"]:
        views = found["views"]
        lines += [f"##### `{cell(found['page'])}`", ""]
        if found["page"] == "control_room":
            lines += [("The room is shown as it opens, at its first step; a change to a later step does not show "
                       "in these screenshots."), ""]
        lines += ["| View | Screen | Screenshot | Texts | Below AA | Lowest | Notes |", "|---|---|---|---:|---:|---:|---|"]
        for name, item in views.items():
            judged = item["judged"]
            notes = (["wider than the screen"] if item["overflow_x"] else []) + \
                ([] if item.get("settled", True) else ["still loading after 15 s"]) + \
                ([f"{len(item['errors'])} script errors"] if item["errors"] else []) + \
                ([f"{len(judged['unknown'])} texts not measured"] if judged["unknown"] else [])
            lines.append(f"| {name} | {item['width']}×{item['height']} | `{cell(item['shot'])}` "
                         f"(whole page `{cell(item['full'])}`, {item['page_height']} px) | {judged['texts']} | "
                         f"{len(judged['below_aa'])} | {ratio(judged['lowest'])} | {'; '.join(notes)} |")
        headings = [(name, tag, entry) for name, item in views.items()
                    for tag, entries in item["judged"]["texts_by_tag"].items() for entry in entries[:5]]
        if headings:
            lines += ["", "Headings:", "", "| View | Tag | Text | Colour | Background | Contrast |",
                      "|---|---|---|---|---|---:|"]
            lines += [f"| {name} | {tag} | {cell(entry['text'])} | `{entry['colour']}` | `{entry['background']}` | "
                      f"{ratio(entry['ratio'])} |" for name, tag, entry in headings]
        below = [(name, entry) for name, item in views.items() for entry in item["judged"]["below_aa"]]
        if below:
            lines += ["", "Below AA:", "", "| View | Text | Tag | Colour | Background | Contrast | Needed | Times |",
                      "|---|---|---|---|---|---:|---:|---:|"]
            lines += [f"| {name} | {cell(entry['text'])} | {entry['tag']} | `{entry['colour']}` | "
                      f"`{entry['background']}` | {ratio(entry['ratio'])} | {entry['needed']:.1f}:1 | {entry['count']} |"
                      for name, entry in below[:60]]
            if len(below) > 60:
                lines.append(f"\n{len(below) - 60} more in `checks.json`.")
        errors = [(name, error) for name, item in views.items() for error in item["errors"]]
        if errors:
            lines += ["", "Script errors:", ""] + [f"- {name}: `{cell(error)}`" for name, error in errors]
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def prepare(out: Path) -> None:
    """An empty folder for this check. A folder an earlier check made is emptied; any other is refused."""
    if out.exists() and any(out.iterdir()):
        if not (out / "checks.json").exists() and not (out / "checks.md").exists():
            raise Refused(f"{out} holds files this check did not make")
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--root", required=True, type=Path, help="the checkout whose pages are shown")
    parser.add_argument("--out", required=True, type=Path, help="where the screenshots and checks go")
    parser.add_argument("--page", action="append", required=True,
                        help="control_room, or an HTML file under the root; may be given more than once")
    args = parser.parse_args(argv)
    try:
        prepare(args.out)
        result = check(args.root, args.out, args.page)
    except Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 5
    (args.out / "checks.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    (args.out / "checks.md").write_text(markdown(result), encoding="utf-8")
    print(json.dumps({"pages": [found["page"] for found in result["pages"]], "browser": result.get("browser"),
                      "below_aa": sum(len(item["judged"]["below_aa"]) for found in result["pages"]
                                      for item in found["views"].values()),
                      "checks": (args.out / "checks.md").as_posix()}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
