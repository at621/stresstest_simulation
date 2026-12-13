"""The software factory's trail: what each agent leaves on GitHub, and where an issue stands.

Used by the /factory skill (SKILL.md beside this file). Standard library only; run it with
`py -3 -I .claude/skills/factory/trail.py <command> ...` from the repository root.

- `comment`: builds an agent's comment from its own transcript. The report is the message the agent
  handed back (its SubagentHandback call; failing that, its last text), word for word, its sections
  folded but for those the owner acts on; the header names
  the model the transcript shows, and the comment is refused (exit 3) if that is not the role's model,
  or the transcript is another agent's or names no agent. A collapsed action log lists
  every tool call's input, never its result. Protected folder names, secrets and the home folder are
  masked, and the comment is cut to GitHub's limit, the action log first.
  With `--numstat`, the Reviewer's comment also shows the files and rows the change adds and removes,
  counted by git.
- `summary`: the Reviewer's summary for the issue, to read at a glance: the verdict, the risk and what
  happens next, the Reviewer's one line, a line per check (the tests the gate ran, the visual check of a
  page, engine code, results, whether it did what was asked), the files, rows and time, and links to the
  plan, the build, the review and the evidence. The Reviewer's Summary and Against the request sections
  and git's file table follow, folded. Refused (exit 4) when the report lacks a part it quotes.
- `evidence`: the evidence comment for the pull request: the gate the head passed and, for a change to a
  page, the visual check's summary.
- `restate`: a summary kept for an automatic merge, with "Automatically merged" or why it stopped in its
  head.
- `report`: the agent's report alone, for the next agent to read.
- `note`: a short comment from the orchestrator itself.
- `issue`: the issue as text for the agents, and its form fields as JSON.
- `form`: checks an issue body drafted by `/factory new` against the issue form, before it is filed.
- `paths`: of the files a pull request changes, those that are guardrails or locked, those that set
  the gate's own rules, whether the change is small as the commit hook counts it, and the pages it
  changes (`ui`), which `visual.py` beside this file screenshots for the Reviewer.
  With `--root`, it also lists the files that still hold git's conflict markers.
- `conflicts`: the files a merge of main left in conflict, sorted into those regenerated, guardrails and
  gate rules (the run stops), and the rest, which the Builder resolves.
- `ids`: the block of assumption and conflict numbers an issue reserves, above the highest in
  docs/assumptions.md and every other open issue's block, or the block it reserved already.
- `next`: the next step for an issue, from the issue and its pull request as `gh` gives them, whether
  main has moved past the head (`--behind`), and the other open issues with the label build (`--others`).

Every comment ends in a hidden marker, `<!-- factory:role=... issue=... round=... sha=... verdict=...
sort=... -->`; a plan's marker adds whether results move (`results=`), and a reservation the numbers
it holds (`ids=`). Only markers in comments written by the repository owner count, and an agent's own
text never carries one: `<!--` in it is shown, not hidden.
"""

from __future__ import annotations

import argparse
import json
import posixpath
import re
import sys
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple


class Role(NamedTuple):
    title: str
    model: str


# The Builder never shares a model with the Planner or the Reviewer, so no model reviews code it wrote;
# the Planner and the Reviewer may share one. The agent files under .claude/agents/ name the same
# models; a test holds them together.
ROLES = {
    "planner": Role("Planner", "claude-opus-5-5"),
    "builder": Role("Builder", "claude-sonnet-5-5"),
    "change-reviewer": Role("Reviewer", "claude-opus-5-5"),
}
FORM = Path(__file__).resolve().parents[3] / ".github" / "ISSUE_TEMPLATE" / "change-request.yml"
GITHUB_LIMIT = 65_536
MAX_CHANGE_ROUNDS = 2  # send-backs after the first review; the third CHANGES REQUESTED stops the run
FORM_FIELDS = ("What", "Why", "Kind", "Results", "IDs", "Done when", "Out of scope", "Approvals")
# The Reviewer's two lines for the owner, in .claude/agents/change-reviewer.md: how dangerous the change
# is, and whether it does what the issue asked.
RISKS = ("low", "medium", "high")
AUTOMATIC_RISKS = ("low", "medium")  # a high-risk change, or one with no risk given, is merged by the owner
ASKED = ("yes", "partly", "no")
# The Reviewer's judgement of a page change, after it has opened every screenshot visual.py made.
VISUAL = ("passed", "failed", "not needed")
# What happens next, as the head of the issue's summary says it.
STATES = {
    "ready": "Ready for you to merge",
    "owner": "High risk: you review and merge",
    "rules": "It touches a guardrail or the gate's own rules: you review and merge",
    "merging": "Merging automatically once CI's gate is green",
    "merged": "Automatically merged",
    "fix": "Sent back to the Builder",
    "stopped": "Stopped: {reason}",
}
VERDICT_WORDS = {"APPROVE": "APPROVED", "CHANGES REQUESTED": "CHANGES REQUESTED"}
# The sections of each agent's report shown open in its comment: what the owner acts on. Every other
# section is folded, word for word, behind a collapsed one.
OPEN_SECTIONS = {"planner": ("Plan",), "builder": ("Effect on results", "Deviations from the plan"),
                 "change-reviewer": ("Findings",)}
STOP_SORTS = {"needs-owner", "local-only"}
STOP_LABELS = ("needs-owner", "needs-human")

PROTECTED = [
    re.compile(r"(?<![\w.-])archive(?![\w-]|\.\w)", re.IGNORECASE),
    re.compile(r"(?<![\w.-])inputs[\\/]+(?:\.[\\/]+)*bank(?![\w-]|\.\w)", re.IGNORECASE),
]
SECRETS = re.compile(
    r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|sk-ant-[\w-]{10,}|sk-[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}"
    r"|AIza[\w-]{30,}|xox[abprs]-[\w-]{10,}")
MARKER = re.compile(r"<!-- factory:(.*?) -->")

# What the Builder never changes and an automatic merge never takes: the factory's own rules and
# checks, and the folders only code writes.
GUARDED = re.compile(r"^(?:\.claude/|\.github/|tests/githooks/|docs/spec/|inputs/[^/]+/|runs/[^/]+/)"
                     r"|(?:^|/)CLAUDE\.md$")
# The files that set what the gate checks: its settings and lock file, the CI script, the marker and
# traceability rules, and the controls. The Builder may change them where the plan says so, but an
# automatic merge never takes such a change.
GATE_RULES = re.compile(r"^(?:pyproject\.toml$|uv\.lock$|tests/(?:ci_gate|traceability|conftest)\.py$|tests/controls/)")
# The commit hook's small-change list (tests/githooks/pre-commit).
SMALL = re.compile(r"^(?:control_room/|docs/(?!spec/)|README\.md$|TODO\.md$|CLAUDE\.md$|Procfile$)")
# A change to a page: the control room's page or code (its tests and notes aside), or an HTML page under
# docs/ outside docs/spec/. visual.py screenshots the control room, or opens the HTML file.
ROOM_PAGE = re.compile(r"^control_room/(?!test_[^/]*\.py$|README\.md$)[^/]+$")
DOCS_PAGE = re.compile(r"^docs/(?!spec/).+\.html?$", re.IGNORECASE)
# The engine and the one-off steps: a change here can move a result.
ENGINE = re.compile(r"^(?:src/stress|foundation)/")
# Files code writes from the rest of the repository: a conflict in them is never resolved by hand, but
# regenerated (`uv run python -m tests.traceability`).
GENERATED = re.compile(r"^docs/(?:traceability/traceability-matrix|source-register/source-register)\.md$")
# The lines git leaves where a merge conflicts. Its `=======` line is left out: a Markdown heading uses it.
CONFLICT_MARKER = re.compile(r"^(?:<{7}|>{7})(?: |$)", re.MULTILINE)
# An assumption or conflict row of docs/assumptions.md, and a block of them reserved by an issue.
ID_ROW = re.compile(r"^\|\s*([AC])(\d+)\s*\|", re.MULTILINE)
ID_BLOCK = re.compile(r"([AC])(\d+)-[AC](\d+)")
ID_SIZES = {"A": 3, "C": 2}  # numbers each issue reserves; any left unused stay as gaps
# A line pytest prints at the end of a run: "1062 passed, 7 warnings in 314.06s (0:05:14)".
TEST_RUN = re.compile(r"\b\d+ (?:passed|failed)\b.*\bin [\d.]+s\b")
UNSTATED = "see the notes on the pull request"
HEADING = re.compile(r"##[ \t]+(.+?)[ \t]*$", re.MULTILINE)


class WrongModel(Exception):
    """The transcript is not the role's agent on the role's model."""


class Incomplete(Exception):
    """The Reviewer's report lacks a line or section the issue's summary quotes."""


class Changed(NamedTuple):
    """One file of a change, as `git diff --numstat` counts it; a binary file has no row counts."""
    path: str
    added: int | None
    removed: int | None


@dataclass
class Transcript:
    agent_id: str
    agent_type: str
    report: str
    models: set[str] = dataclass_field(default_factory=set)
    calls: list[tuple[str, dict]] = dataclass_field(default_factory=list)
    seconds: int = 0


# --- transcripts -----------------------------------------------------------------------------------

def find_transcript(agent_id: str, projects: Path | None = None, session: str | None = None) -> Path:
    """The subagent's transcript, in whichever session folder Claude Code put it. `latest:<role>`
    finds the newest transcript of that agent in the given session instead, for when the agent's id
    is not at hand; another session's agent on the same model would otherwise pass for it."""
    projects = Path(projects or Path.home() / ".claude" / "projects")
    if agent_id.startswith("latest:"):
        role = agent_id.split(":", 1)[1]
        if not session:
            raise ValueError("latest:<role> needs the session it ran in (--session)")
        found = []
        for meta in projects.glob(f"*/{session}/subagents/agent-*.meta.json"):
            transcript = meta.with_name(meta.name[: -len(".meta.json")] + ".jsonl")
            if transcript.exists() and json.loads(meta.read_text(encoding="utf-8")).get("agentType") == role:
                found.append((transcript.stat().st_mtime, transcript))
        if not found:
            raise FileNotFoundError(f"no transcript of a {role} agent under {projects}")
        return max(found)[1]
    found = sorted(projects.glob(f"*/*/subagents/agent-{agent_id}.jsonl"))
    if not found:
        raise FileNotFoundError(f"no transcript for agent {agent_id} under {projects}")
    return found[-1]


def read_transcript(path: Path) -> Transcript:
    """The agent's report, models and tool calls. Only entries of type "assistant" are the agent's
    own turns: Claude Code also stores each request it sent, earlier turns included, as
    "api-request-blob" entries, which would repeat every call. The report is the message of the
    agent's SubagentHandback call, the way Claude Code 2.1.345 delivers a custom agent's report;
    without one, the agent's last text."""
    path = Path(path)
    meta_path = path.with_name(path.name[: -len(".jsonl")] + ".meta.json")
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    models, calls, stamps, text, handed, seen = set(), [], [], "", "", set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        entry = json.loads(line)
        if entry.get("timestamp"):
            stamps.append(entry["timestamp"])
        message = entry.get("message") or {}
        if entry.get("type") != "assistant" or message.get("role") != "assistant":
            continue
        model = message.get("model") or ""
        if model and not model.startswith("<"):  # "<synthetic>" marks a message Claude Code made itself
            models.add(model)
        content = message.get("content")
        if not isinstance(content, list):
            continue
        texts = [block.get("text", "") for block in content if block.get("type") == "text"]
        if any(part.strip() for part in texts):
            text = "\n".join(texts).strip()
        for block in content:
            if block.get("type") != "tool_use" or block.get("id") in seen:
                continue
            seen.add(block.get("id"))
            calls.append((block.get("name", ""), block.get("input") or {}))
            if block.get("name") == "SubagentHandback":
                handed = str((block.get("input") or {}).get("message", "")).strip()
    report = handed or text
    seconds = 0
    if len(stamps) > 1:
        first, last = (datetime.fromisoformat(stamp) for stamp in (stamps[0], stamps[-1]))
        seconds = int((last - first).total_seconds())
    return Transcript(path.name[len("agent-"): -len(".jsonl")], meta.get("agentType", ""), report, models,
                      calls, seconds)


# --- masking and the action log --------------------------------------------------------------------

def mask(text: str, root: str | None = None) -> str:
    text = str(text)
    if root:
        forward = root.replace("\\", "/")
        forms = {forward, root.replace("/", "\\")}
        if re.match(r"^[A-Za-z]:/", forward):  # Git Bash writes C:/x as /c/x
            forms.add(f"/{forward[0].lower()}{forward[2:]}")
        for form in forms:  # a path inside the root loses it; the root alone becomes "."
            text = re.sub(re.escape(form.rstrip("/\\")) + r"(?:[\\/]+|(?![\w.-]))",
                          lambda found: "" if found.group(0)[-1] in "/\\" else ".", text, flags=re.IGNORECASE)
    home = str(Path.home())
    for form in {home, home.replace("\\", "/")}:
        text = re.sub(re.escape(form), "~", text, flags=re.IGNORECASE)
    for pattern in PROTECTED:
        text = pattern.sub("[protected]", text)
    text = text.replace("<!--", "&lt;!--")  # nothing an agent writes is hidden, or passes for a marker
    return SECRETS.sub("[secret]", text)


def target(name: str, tool_input: dict) -> str:
    if name in ("Read", "Edit", "Write"):
        return str(tool_input.get("file_path", ""))
    if name == "NotebookEdit":
        return str(tool_input.get("notebook_path", ""))
    if name == "Grep":
        where = tool_input.get("path") or tool_input.get("glob") or "."
        return f"{tool_input.get('pattern', '')}  in {where}"
    if name == "Glob":
        return f"{tool_input.get('pattern', '')}" + (f"  in {tool_input['path']}" if tool_input.get("path") else "")
    if name in ("Bash", "PowerShell"):
        return str(tool_input.get("command", ""))
    if name == "SubagentHandback":
        return f"hand-back: {len(str(tool_input.get('message', '')).strip())} characters"
    return json.dumps(tool_input, ensure_ascii=False)


def canonical(path: str) -> str:
    """A path in one form, to compare: forward slashes, lower case, Git Bash's /c/ as c:/, and every
    "." and ".." resolved, so that a path is judged by where it leads. The guard hook does the same."""
    text = re.sub(r"[\\/]+", "/", path.strip().strip("\"'")).lower()
    text = re.sub(r"^/([a-z])(?=/|$)", r"\1:", text)
    text = re.sub(r"(?<=[^/.])[. ]+(?=/|$)", "", text)  # Windows drops a name's trailing dots and spaces
    return posixpath.normpath(text) if text else ""


def outside(calls: list[tuple[str, dict]], root: str) -> list[str]:
    """The files an agent edited outside the given worktree: another issue's, or the main checkout."""
    home = canonical(root)
    found = []
    for name, tool_input in calls:
        if name in ("Edit", "Write", "NotebookEdit"):
            path = str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
            if not canonical(path).startswith(home + "/"):
                found.append(path)
    return found


def action_rows(calls: list[tuple[str, dict]], root: str | None = None) -> list[str]:
    rows = []
    for number, (name, tool_input) in enumerate(calls, 1):
        text = mask(target(name, tool_input), root)
        text = " ⏎ ".join(part.strip() for part in text.splitlines() if part.strip())
        text = text.replace("`", "'").replace("|", "\\|")
        if len(text) > 200:
            text = text[:197] + "..."
        rows.append(f"| {number} | {name} | `{text}` |")
    return rows


# --- reports ---------------------------------------------------------------------------------------

def field(report: str, name: str) -> str:
    """The value of a 'NAME: value' line, such as SORT, OUTCOME or COMMIT. The name may be a list item,
    and in bold or backticks, with the colon inside or outside them."""
    found = re.search(rf"^\s*(?:[-*]\s+)?[*`]*{re.escape(name)}[*`]*\s*:[*`]*\s*(.+?)\s*$", report,
                      re.MULTILINE | re.IGNORECASE)
    return found.group(1).strip("* ") if found else ""


def verdict(report: str) -> str:
    """The Reviewer's verdict: its report starts with APPROVE or CHANGES REQUESTED."""
    first = next((line.strip().strip("*#` ") for line in report.splitlines() if line.strip()), "")
    for word in ("CHANGES REQUESTED", "APPROVE"):
        if first.upper().startswith(word):
            return word
    return ""


def results_moved(report: str) -> str:
    return field(report, "Results moved").lower()


def plan_results(report: str, sort: str) -> str:
    """`fixed` when the Planner's plan says results must not move, or the change is small; otherwise
    `move`. A plan that does not say is taken to move them, so it holds the lane for such changes."""
    if sort == "small" or field(report, "Results").lower().startswith("must not move"):
        return "fixed"
    return "move"


def choice(report: str, name: str, allowed: tuple[str, ...]) -> str:
    """The first word of a 'NAME: value' line, if it is one of the allowed values; otherwise ""."""
    words = field(report, name).lower().split()
    word = words[0].strip(".,;:*`") if words else ""
    return word if word in allowed else ""


def risk(report: str) -> str:
    """How dangerous the Reviewer judges the change: low, medium or high."""
    return choice(report, "Risk", RISKS)


def asked(report: str) -> str:
    """Whether the change does what the issue asked, as the Reviewer judges it: yes, partly or no."""
    return choice(report, "Did what was asked", ASKED)


def section(report: str, heading: str) -> str:
    """The text under a report's `## heading`, up to the next `##` heading."""
    found = re.search(rf"^##[ \t]+{re.escape(heading)}[ \t]*$(.*?)(?=^##[ \t]|\Z)", report,
                      re.MULTILINE | re.DOTALL)
    return found.group(1).strip() if found else ""


def visual(report: str) -> str:
    """The Reviewer's judgement of how a changed page looks: passed, failed or not needed; otherwise ""."""
    value = re.sub(r"[*`_]", "", field(report, "Visual check")).lower().strip()
    return next((word for word in VISUAL if re.match(rf"{word}(?![\w-])", value)), "")


def headline(report: str) -> str:
    """The Reviewer's one sentence for the owner, which heads the issue's summary."""
    return field(report, "In one line")


def lacks(report: str, ui: bool = False) -> list[str]:
    """What a Reviewer's report lacks of the parts the issue's summary quotes; for a change to a page,
    the Visual check line as well."""
    parts = {"the verdict line": verdict(report), "the Risk line": risk(report),
             "the Did what was asked line": asked(report), "the In one line line": headline(report),
             "## Summary": section(report, "Summary"),
             "## Against the request": section(report, "Against the request")}
    if ui:
        parts["the Visual check line"] = visual(report)
    return [name for name, value in parts.items() if not value]


def passes(report: str, ui: bool = False) -> bool:
    """A review the status `factory-review` may mark success: it approves, judges the risk, finds that the
    change does what was asked, and has every part the issue's summary quotes. A change to a page passes
    only when the Reviewer, having opened its screenshots, finds that the visual check passed."""
    return (verdict(report) == "APPROVE" and asked(report) == "yes" and not lacks(report, ui)
            and (not ui or visual(report) == "passed"))


def diff_size(numstat: str) -> list[Changed]:
    """The files of a change and their rows added and removed, from `git diff --numstat` output."""
    changed = []
    for line in numstat.splitlines():
        parts = line.split("\t", 2)
        if len(parts) < 3 or not parts[2].strip():
            continue
        binary = parts[0] == "-" or parts[1] == "-"
        changed.append(Changed(parts[2].strip(), None if binary else int(parts[0]),
                               None if binary else int(parts[1])))
    return changed


def plural(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")


def size_table(changed: list[Changed], root: str | None = None, most: int = 200) -> str:
    """The change's size for the owner: a line of totals, then one row per file, the first `most` of them."""
    if not changed:
        return "No file changed."
    added = sum(item.added or 0 for item in changed)
    removed = sum(item.removed or 0 for item in changed)
    rows = []
    for item in changed[:most]:
        path = mask(item.path, root).replace("`", "'").replace("|", "\\|")
        counts = ("binary", "binary") if item.added is None else (item.added, item.removed)
        rows.append(f"| `{path}` | {counts[0]} | {counts[1]} |")
    return (f"**{plural(len(changed), 'file')} changed: {plural(added, 'row')} added, "
            f"{plural(removed, 'row')} removed.**\n\n| File | Rows added | Rows removed |\n|---|---:|---:|\n"
            + "\n".join(rows) + (f"\n\n{len(changed) - most} more files not listed." if len(changed) > most else ""))


def marker(role: str, issue: int | str, round: int | str, sha: str = "", verdict: str = "",
           sort: str = "", risk: str = "", results: str = "", ids: str = "") -> str:
    extra = (f" results={results}" if results else "") + (f" ids={ids}" if ids else "")
    return (f"<!-- factory:role={role} issue={issue} round={round} sha={sha} "
            f"verdict={verdict.replace(' ', '_')} sort={sort} risk={risk}{extra} -->")


def markers(text: str) -> list[dict]:
    found = []
    for body in MARKER.findall(text or ""):
        values = dict(part.split("=", 1) for part in body.split() if "=" in part)
        values["verdict"] = values.get("verdict", "").replace("_", " ")
        found.append({key: values.get(key, "") for key in ("role", "issue", "round", "sha", "verdict", "sort",
                                                         "risk", "results", "ids")})
    return found


def duration(seconds: int) -> str:
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes} min {seconds} s" if minutes else f"{seconds} s"


def check_agent(role: str, transcript: Transcript) -> Role:
    """The role, once the transcript is shown to be its agent on its model, with a report; otherwise
    WrongModel."""
    expected = ROLES[role]
    if transcript.agent_type != role:
        raise WrongModel(f"transcript {transcript.agent_id} is the {transcript.agent_type or 'unknown'} agent, "
                         f"not {role}")
    if transcript.models != {expected.model}:
        shown = ", ".join(sorted(transcript.models)) or "no model"
        raise WrongModel(f"{role} must run on {expected.model}; transcript {transcript.agent_id} shows {shown}")
    if not transcript.report:
        raise WrongModel(f"transcript {transcript.agent_id} has no report")
    return expected


def comment(role: str, transcript: Transcript, *, issue: int | str, round: int | str, sha: str = "",
            root: str | None = None, changed: list[Changed] | None = None) -> str:
    """The agent's comment for GitHub. Raises WrongModel unless the transcript is the role's agent on
    the role's model. The report is word for word, its sections folded but for those the owner acts on
    (`fold`). Given the changed files, the Reviewer's comment shows the change's size after the report."""
    expected = check_agent(role, transcript)
    title = f"### {expected.title} · `{expected.model}` · issue #{issue} · round {round}"
    if sha:
        title += f" · head {sha[:7]}"
    report = mask(transcript.report, root)
    found = verdict(report) if role == "change-reviewer" else ""
    judged = risk(report) if role == "change-reviewer" else ""
    sort = field(report, "SORT").lower() if role == "planner" else ""
    moves = plan_results(report, sort) if role == "planner" else ""
    tail = (f"\n\n<sub>Agent <code>{transcript.agent_id}</code> · model read from its transcript · "
            f"{duration(transcript.seconds)}</sub>\n\n{marker(role, issue, round, sha, found, sort, judged, moves)}\n")
    rows = action_rows(transcript.calls, root)
    counts = {}
    for name, _ in transcript.calls:
        counts[name] = counts.get(name, 0) + 1
    summary = ", ".join(f"{name} {count}" for name, count in sorted(counts.items(), key=lambda item: -item[1]))
    size = (f"\n\n<details><summary>What changed, as git counts it</summary>\n\n{size_table(changed, root)}"
            "\n\n</details>" if role == "change-reviewer" and changed is not None else "")

    def build(shown: int) -> str:
        log = "\n".join(rows[:shown])
        more = f"\n\n{len(rows) - shown} more calls not shown: the comment would pass GitHub's limit." \
            if shown < len(rows) else ""
        return (f"{title}\n\n{fold(report, role)}{size}\n\n<details><summary>Action log: {len(rows)} tool calls ({summary}), "
                f"from the agent's transcript</summary>\n\n| # | Tool | Input |\n|---|---|---|\n{log}{more}\n"
                f"</details>{tail}")

    shown = len(rows)
    body = build(shown)
    while len(body) > GITHUB_LIMIT and shown:
        shown = max(0, shown - max(1, (len(body) - GITHUB_LIMIT) // 60))
        body = build(shown)
    if len(body) > GITHUB_LIMIT:  # the report alone is too long
        keep = GITHUB_LIMIT - len(build(0)) + len(report) - 200
        report = report[:keep] + "\n\n[report cut to fit GitHub's limit]"
        body = build(0)
    return body


def headings(report: str) -> list[re.Match]:
    """The report's `## ` headings, leaving out lines inside a fenced code block."""
    found, fenced = [], False
    for line in re.finditer(r"^.*$", report, re.MULTILINE):
        if line.group(0).lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced:
            heading = re.match(r"##[ \t]+(.+?)[ \t]*$", line.group(0))
            if heading:
                found.append(HEADING.match(report, line.start()))
    return found


def fold(report: str, role: str) -> str:
    """The report word for word, its lines before the first `## ` heading shown, and each section after
    shown as written when the owner acts on it (OPEN_SECTIONS), folded behind a collapsed section named
    by its heading otherwise. A heading inside a fenced code block is not a section."""
    found = headings(report)
    if not found:
        return report
    parts = [report[:found[0].start()].rstrip()]
    for index, heading in enumerate(found):
        end = found[index + 1].start() if index + 1 < len(found) else len(report)
        name = heading.group(1).strip()
        if name in OPEN_SECTIONS.get(role, ()):
            parts.append(report[heading.start():end].rstrip())
        else:
            body = report[heading.end():end].strip()
            parts.append(f"<details><summary>{name}</summary>\n\n{body}\n\n</details>")
    return "\n\n".join(part for part in parts if part)


def gate_line(gate: str) -> str:
    """What the gate's log says of the tests: how many passed in the full suite and in the control room,
    or that it skipped them for a small change. Only pytest's own summary lines count, the last two of
    them, in the order the gate runs the suites: a count in prose, such as an earlier commit's, does not."""
    if not gate.strip():
        return "❔ The gate's log was not read"
    if "small change, full test suite skipped" in gate or "pre-commit gate for a small change" in gate:
        return "➖ The gate skipped the test suites: a small change"
    runs = [line for line in gate.splitlines() if TEST_RUN.search(line)][-2:]
    failed = [int(count) for line in runs for count in re.findall(r"\b(\d+) failed\b", line)]
    passed = [int(found.group(1)) for line in runs for found in [re.search(r"\b(\d+) passed\b", line)] if found]
    if any(failed):
        return f"❌ {plural(sum(failed), 'test')} failed"
    if not passed:
        return "❔ No test count in the gate's log"
    return f"✅ {passed[0]} tests passed" + (f", and {passed[1]} in the control room" if len(passed) > 1 else "")


def check_lines(report: str, changed: list[Changed], gate: str = "") -> list[str]:
    """A line per check for the owner: the tests, the visual check of a changed page, engine code,
    results, and whether the change did what was asked. The judgements are the Reviewer's, the counts
    the gate's and git's."""
    paths = [item.path for item in changed]
    lines = [gate_line(gate)]
    if ui_pages(paths):
        lines.append({"passed": "✅ Visual check passed: light, dark and mobile",
                      "failed": "❌ Visual check failed"}.get(visual(report), "❔ Visual check not given"))
    engine = [path for path in paths if ENGINE.search(path.replace("\\", "/"))]
    lines.append(f"⚠️ Engine code changed: {plural(len(engine), 'file')}" if engine else "✅ No engine code changed")
    lines.append({"none": "✅ No numerical impact", "as planned": "⚠️ Results moved, as planned",
                  "not as planned": "❌ Results moved, not as planned"}.get(results_moved(report),
                                                                          "❔ Results moved: not given"))
    lines.append({"yes": "✅ Did all that was asked", "partly": "⚠️ Did part of what was asked",
                  "no": "❌ Did not do what was asked"}.get(asked(report), "❔ Did what was asked: not given"))
    return lines


def state_for(report: str, changed: list[Changed], auto: bool) -> str:
    """What happens next, as /factory's merge rules have it (SKILL.md, merge): a review that does not
    pass stops; with approvals automatic, a low or medium risk change that touches no guardrail and none
    of the gate's rules is merged once CI's gate is green, and any other is left to the owner."""
    paths = [item.path for item in changed]
    if verdict(report) == "CHANGES REQUESTED":
        return "fix"
    if not passes(report, bool(ui_pages(paths))):
        return "stopped"
    if not auto:
        return "ready"
    if risk(report) not in AUTOMATIC_RISKS:
        return "owner"
    if guarded(paths) or gate_rules(paths):
        return "rules"
    return "merging"


def heading(report: str, state: str, reason: str = "") -> str:
    found = VERDICT_WORDS.get(verdict(report), "NO VERDICT")
    judged = f"{risk(report).capitalize()} risk" if risk(report) else "No risk given"
    return f"### {found} · {judged} · " + STATES[state].format(reason=reason or UNSTATED)


def restate(body: str, state: str, reason: str = "") -> str:
    """A summary with what happened next in its head: merged, or stopped and why. The rest is unchanged.
    Only an APPROVED summary can be merged."""
    first, _, rest = body.partition("\n")
    parts = first.split(" · ")
    if not first.startswith("### ") or len(parts) < 3 or parts[0][4:] not in VERDICT_WORDS.values():
        raise ValueError("not a Reviewer's summary")
    if state == "merged" and parts[0][4:] != VERDICT_WORDS["APPROVE"]:
        raise ValueError(f"only an APPROVED summary is restated as merged, not {parts[0][4:]}")
    return " · ".join(parts[:2]) + " · " + STATES[state].format(reason=reason or UNSTATED) + "\n" + rest


def owned(issue_json: dict | None, owner: str = "") -> list[dict]:
    """The issue's comments, only the owner's when the owner is given: as for `next_step`, a marker in
    anyone else's comment counts for nothing."""
    return [item for item in (issue_json or {}).get("comments") or [] if not owner or login(item) == owner]


def started(issue_json: dict | None, owner: str = "") -> datetime | None:
    """When the factory first wrote on the issue."""
    for item in owned(issue_json, owner):
        if markers(item.get("body", "")) and item.get("createdAt"):
            return datetime.fromisoformat(item["createdAt"])
    return None


def plan_link(issue_json: dict | None, owner: str = "") -> str:
    links = [item.get("url", "") for item in owned(issue_json, owner)
             if any(mark["role"] == "planner" for mark in markers(item.get("body", "")))]
    return links[-1] if links else ""


def summary(transcript: Transcript, *, issue: int | str, pr: int | str, round: int | str, sha: str, link: str,
            changed: list[Changed], root: str | None = None, gate: str = "", issue_json: dict | None = None,
            pr_json: dict | None = None, evidence: str = "", auto: bool = False, state: str = "",
            reason: str = "", now: datetime | None = None, owner: str = "") -> str:
    """The Reviewer's summary for the issue, short enough to read at a glance: the verdict, the risk and
    what happens next; the Reviewer's one line; a line per check; the files, rows and time; links to the
    plan, the build, the review and the evidence. The Reviewer's Summary, its check against the request
    and git's file table follow, folded. Every judgement is the Reviewer's, taken from its transcript; the
    findings stay on the pull request. Raises WrongModel as `comment` does, and Incomplete when the report
    lacks a line or section quoted here."""
    expected = check_agent("change-reviewer", transcript)
    report = mask(transcript.report, root)
    ui = bool(ui_pages([item.path for item in changed]))
    missing = lacks(report, ui)
    if missing:
        raise Incomplete(f"the report of transcript {transcript.agent_id} lacks " + ", ".join(missing))
    found = verdict(report)
    state = state or state_for(report, changed, auto)
    added = sum(item.added or 0 for item in changed)
    removed = sum(item.removed or 0 for item in changed)
    size = f"{plural(len(changed), 'file')} · +{added} / −{removed}"
    begun = started(issue_json, owner)
    if begun:
        size += f" · {duration(int(((now or datetime.now(UTC)) - begun).total_seconds()))}"
    links = [(name, url) for name, url in (("Plan", plan_link(issue_json, owner)),
                                           ("Implementation", (pr_json or {}).get("url", "")),
                                           ("Review", link), ("Evidence", evidence)) if url]
    linked = " · ".join(f"[{name}]({url})" for name, url in links)

    def build(said: str, checked: str) -> str:
        return (f"{heading(report, state, reason)}\n\n{headline(report)}\n\n" + "\n".join(check_lines(report, changed, gate))
                + f"\n\n{size}\n\n{linked}\n\n<details><summary>The Reviewer's summary and its check against the "
                f"request</summary>\n\n{said}\n\n#### Against the request\n\n{checked}\n\n</details>\n\n"
                f"<details><summary>What changed, as git counts it</summary>\n\n{size_table(changed, root)}\n\n"
                f"</details>\n\n<sub>Reviewer `{expected.model}` · agent <code>{transcript.agent_id}</code> · "
                f"pull request #{pr} · head {sha[:7]}. The verdict, risk, judgements and sentences are the "
                f"Reviewer's, word for word; the test counts are the gate's, the files and rows git's.</sub>\n\n"
                f"{marker('review-summary', issue, round, sha, found, risk=risk(report))}\n")

    said, checked = section(report, "Summary"), section(report, "Against the request")
    body = build(said, checked)
    if len(body) > GITHUB_LIMIT:  # the two sections share what the rest leaves
        room = max(0, (GITHUB_LIMIT - len(build("", "")) - 100) // 2)
        marked = "\n\n[cut to fit GitHub's limit]"
        body = build(*(text if len(text) <= room else text[:room] + marked for text in (said, checked)))
    return body


def evidence(*, issue: int | str, round: int | str, sha: str, gate: str, visual: str = "") -> str:
    """What the review rests on besides the code, for the owner: the gate the head passed, in the hook's
    own words, and for a change to a page the visual check's summary."""
    return (f"### Evidence · issue #{issue} · head {sha[:7]}\n\n#### The gate\n\n```\n{mask(gate).strip()}\n```"
            + (f"\n\n{mask(visual).strip()}" if visual.strip() else "")
            + f"\n\n{marker('evidence', issue, round, sha)}\n")


def note(text: str, *, issue: int | str, round: int | str = 0, sha: str = "", ids: str = "") -> str:
    """A comment from the orchestrator, the /factory session itself; with `ids`, the issue's reservation."""
    tail = marker("orchestrator", issue, round, sha, ids=ids)
    return f"### Orchestrator · issue #{issue}\n\n{mask(text)}\n\n{tail}\n"


# --- the issue and the changed files ---------------------------------------------------------------

def parse_issue(body: str) -> dict[str, str]:
    """The fields of an issue filed with .github/ISSUE_TEMPLATE/change-request.yml."""
    fields, name, lines = {}, None, []
    for line in (body or "").splitlines():
        heading = re.match(r"^###\s+(.+?)\s*$", line)
        if heading:
            if name:
                fields[name] = "\n".join(lines).strip()
            name, lines = heading.group(1), []
        elif name:
            lines.append(line)
    if name:
        fields[name] = "\n".join(lines).strip()
    return {key: ("" if value == "_No response_" else value) for key, value in fields.items()}


def automatic(fields: dict[str, str]) -> bool:
    return fields.get("Approvals", "").lower().startswith("automatic")


def form_options(path: Path | None = None) -> dict[str, list[str]]:
    """The issue form's dropdowns and the options each offers, read line by line: trail.py uses the
    standard library only."""
    options, label, indent = {}, None, None
    for line in Path(path or FORM).read_text(encoding="utf-8").splitlines():
        if indent is not None:
            item = re.match(r"^(\s*)-\s+(.+?)\s*$", line)
            if item and len(item.group(1)) > indent:
                options[label].append(item.group(2).strip("\"'"))
                continue
            if line.strip():
                indent = None
        named = re.match(r"^\s*label:\s*(.+?)\s*$", line)
        if named:
            label = named.group(1).strip("\"'")
        listed = re.match(r"^(\s*)options:\s*$", line)
        if listed and label:
            options[label], indent = [], len(listed.group(1))
    return options


def form_title(path: Path | None = None) -> str:
    """The title the issue form starts with, a placeholder the owner replaces."""
    found = re.search(r"^title:\s*(.+?)\s*$", Path(path or FORM).read_text(encoding="utf-8"), re.MULTILINE)
    return found.group(1).strip("\"'") if found else ""


def title_problems(title: str) -> list[str]:
    """Why a title would not reach GitHub as one plain line the owner recognises."""
    problems = []
    if not title.strip():
        problems.append("the title is empty")
    if "\n" in title.strip():
        problems.append("the title must be one line")
    if len(title.strip()) > 72:
        problems.append(f"the title has {len(title.strip())} characters; at most 72")
    if title.strip() == form_title():
        problems.append("the title is still the form's placeholder")
    return problems


def check_form(body: str, options: dict[str, list[str]], title: str | None = None) -> dict:
    """What a drafted issue lacks before it is filed: a required field left empty, one of the form's
    headings absent or out of the form's order, a dropdown value the form does not offer, a heading the
    form does not have, or a title that is not one plain line. A form-filed issue has all eight headings,
    in order, `_No response_` under an empty one."""
    fields = parse_issue(body)
    missing = [name for name in ("What", "Why", "Done when", "Approvals") if not fields.get(name)]
    absent = [name for name in FORM_FIELDS if name not in fields]
    in_order = [name for name in fields if name in FORM_FIELDS] == [name for name in FORM_FIELDS if name in fields]
    unknown = {name: fields[name] for name, offered in options.items()
               if fields.get(name) and fields[name] not in offered}
    extra = [name for name in fields if name not in FORM_FIELDS]
    titled = title_problems(title) if title is not None else []
    return {"ok": not (missing or absent or unknown or extra or titled) and in_order, "missing": missing,
            "absent": absent, "in_order": in_order, "unknown": unknown, "extra": extra, "title": titled,
            "automatic": automatic(fields), "fields": fields}


def pull_request(issue: dict, body: str, branch: str) -> dict:
    """The pull request as GitHub's API takes it: the title is the issue's, word for word."""
    return {"title": issue.get("title", ""), "head": branch, "base": "main", "body": body}


def guarded(paths: list[str]) -> list[str]:
    return [path for path in paths if GUARDED.search(path.replace("\\", "/"))]


def gate_rules(paths: list[str]) -> list[str]:
    return [path for path in paths if GATE_RULES.search(path.replace("\\", "/"))]


def small(paths: list[str]) -> bool:
    return bool(paths) and all(SMALL.search(path.replace("\\", "/")) for path in paths)


def conflicts(paths: list[str]) -> dict[str, list[str]]:
    """The files a merge of main left in conflict: those code regenerates, the guardrails and gate rules
    (the run stops for the owner), and the rest, for the Builder."""
    paths = [path.replace("\\", "/") for path in paths]
    generated = [path for path in paths if GENERATED.search(path)]
    held = [path for path in paths if path not in generated and (guarded([path]) or gate_rules([path]))]
    return {"generated": generated, "guarded": held,
            "other": [path for path in paths if path not in generated and path not in held]}


def conflict_markers(paths: list[str], root: str | Path) -> list[str]:
    """The files, under `root`, that still hold a line git writes where a merge conflicts."""
    left = []
    for path in paths:
        target = Path(root) / path
        if target.is_file() and CONFLICT_MARKER.search(target.read_bytes().decode("utf-8", errors="ignore")):
            left.append(path)
    return left


def ui_pages(paths: list[str]) -> list[str]:
    """The pages a change touches, as visual.py takes them: `control_room` for the control room, and
    each changed HTML page under docs/ by its path."""
    paths = [path.replace("\\", "/") for path in paths]
    room = ["control_room"] if any(ROOM_PAGE.search(path) for path in paths) else []
    return room + [path for path in paths if DOCS_PAGE.search(path)]


# --- the next step ---------------------------------------------------------------------------------

def login(item: dict) -> str:
    return ((item or {}).get("author") or {}).get("login", "")


def labels_of(issue: dict) -> set[str]:
    return {label.get("name", "") for label in issue.get("labels") or []}


def latest_plan(issue: dict, owner: str) -> dict | None:
    """The marker of the issue's latest plan, from the owner's comments."""
    plans = [mark for item in owned(issue, owner) for mark in markers(item.get("body", ""))
             if mark["role"] == "planner"]
    return plans[-1] if plans else None


def moves_results(plan: dict | None) -> bool:
    """A plan made before plans said whether results move counts as moving them, unless it is small."""
    return bool(plan) and (plan["results"] == "move" or (not plan["results"] and plan["sort"] != "small"))


def reserved(issue: dict, owner: str) -> str:
    """The block of assumption and conflict numbers the issue reserved, or ""."""
    blocks = [mark["ids"] for item in owned(issue, owner) for mark in markers(item.get("body", ""))
              if mark["role"] == "orchestrator" and mark["ids"]]
    return blocks[-1] if blocks else ""


def rivals(issue: dict, others: list[dict], owner: str) -> list[dict]:
    """The other open issues the owner filed: markers count only on those."""
    return [other for other in others or [] if login(other) == owner and other.get("number") != issue.get("number")
            and other.get("state", "OPEN") != "CLOSED"]


def next_ids(assumptions: str, others: list[dict], owner: str) -> str:
    """The next free block: above the highest number in docs/assumptions.md and in every block an open
    issue of the owner's reserved."""
    highest = {"A": 0, "C": 0}
    for kind, number in ID_ROW.findall(assumptions):
        highest[kind] = max(highest[kind], int(number))
    for other in others or []:
        if login(other) != owner:
            continue
        for kind, _, last in ID_BLOCK.findall(reserved(other, owner)):
            highest[kind] = max(highest[kind], int(last))
    return ",".join(f"{kind}{highest[kind] + 1}-{kind}{highest[kind] + size}" for kind, size in ID_SIZES.items())


def next_step(issue: dict, pr: dict | None, owner: str, auto: bool = False, behind: bool = False,
              others: list[dict] | None = None) -> tuple[str, str]:
    """What /factory does next for this issue. `issue` is `gh issue view N --json
    number,title,body,labels,author,state,comments`; `pr` is `gh pr view factory/issue-N --json
    number,state,headRefOid,author,body,comments`, or None when there is none. `behind` is true when main
    has moved past the pull request's head; `others` is `gh issue list --state open --label build --json
    number,labels,author,state,comments`: the issues that hold the merge lock or the lane for changes
    that move results."""
    if login(issue) != owner:
        return "refuse", f"issue #{issue.get('number')} was filed by {login(issue) or 'someone else'}, not by {owner}"
    labels = {label.get("name", "") for label in issue.get("labels") or []}
    if issue.get("state") == "CLOSED" or (pr and pr.get("state") == "MERGED"):
        return "done", "the issue is closed or its pull request merged"
    for label in STOP_LABELS:
        if label in labels:
            return "stop", f"{label}: the label is on the issue; remove it to go on"

    owned = [item for item in issue.get("comments") or [] if login(item) == owner]
    plans = [(index, mark) for index, item in enumerate(owned) for mark in markers(item.get("body", ""))
             if mark["role"] == "planner"]
    if not plans:
        return "plan", "the issue has no plan yet"
    index, plan = plans[-1]
    answered = any(not markers(item.get("body", "")) for item in owned[index + 1:])
    if "build" not in labels:
        if answered:
            return "plan", "you commented after the plan, so it is planned again"
        if plan["sort"] in STOP_SORTS:
            return "stop", f"{plan['sort']}: the plan needs you; answer on the issue, then run /factory again"
        auto = auto or "auto" in labels or automatic(parse_issue(issue.get("body", "")))
        return ("approve", "approvals are automatic") if auto else ("wait", "add the label build to approve the plan")

    if not pr or pr.get("state") == "CLOSED":
        if moves_results(plan):
            for other in rivals(issue, others, owner):
                held = labels_of(other)
                if "build" not in held or held & set(STOP_LABELS) or not moves_results(latest_plan(other, owner)):
                    continue  # a stopped issue waits for the owner and holds nothing
                mine, theirs = bool(reserved(issue, owner)), bool(reserved(other, owner))
                if (theirs and not mine) or (theirs == mine and other.get("number", 0) < issue.get("number", 0)):
                    return "wait", (f"issue #{other.get('number')} also moves results; one at a time: run "
                                    f"/factory {issue.get('number')} again once it is merged")
        return "build", "the plan is approved and there is no open pull request"
    texts = [pr.get("body", "")] if login(pr) == owner else []
    texts += [item.get("body", "") for item in pr.get("comments") or [] if login(item) == owner]
    reviews = [mark for text in texts for mark in markers(text) if mark["role"] == "change-reviewer"]
    head = pr.get("headRefOid", "")
    current = [mark for mark in reviews if mark["sha"] == head]
    stale = ("refresh", (f"main has moved past head {head[:7]}: bring main into the branch, then gate and "
                         "review it again"))
    if not current:
        return stale if behind else ("review", f"head {head[:7]} has no review yet")
    if current[-1]["verdict"] == "APPROVE":
        if behind:
            return stale
        auto = auto or "auto" in labels or automatic(parse_issue(issue.get("body", "")))
        if not auto:
            return "ready", "the head is approved: merge it on GitHub"
        if current[-1]["risk"] not in AUTOMATIC_RISKS:  # the owner reviews and merges it by hand
            judged = f"the Reviewer judged the risk {current[-1]['risk']}" if current[-1]["risk"] \
                else "the Reviewer gave no risk"
            return "ready", f"the head is approved, but {judged}: review it and merge it on GitHub"
        merging = [other for other in rivals(issue, others, owner) if "merging" in labels_of(other)]
        if merging:
            return "wait", (f"issue #{merging[0].get('number')} is merging; run /factory {issue.get('number')} "
                            "again once it is done")
        return "merge", "the head is approved"
    if sum(mark["verdict"] == "CHANGES REQUESTED" for mark in reviews) > MAX_CHANGE_ROUNDS:
        return "stop", "needs-human: two rounds of changes did not settle the review"
    return "fix", f"the review of head {head[:7]} requested changes"


# --- command line ----------------------------------------------------------------------------------

def write(path: str, text: str) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(text, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)

    made = commands.add_parser("comment", help="an agent's comment, from its transcript")
    made.add_argument("--role", required=True, choices=sorted(ROLES))
    made.add_argument("--agent-id", required=True)
    made.add_argument("--issue", required=True)
    made.add_argument("--round", default="1")
    made.add_argument("--sha", default="")
    made.add_argument("--root", help="the worktree, so paths in the action log are relative")
    made.add_argument("--projects", help="Claude Code's projects folder (tests)")
    made.add_argument("--session", help="this session's id, for --agent-id latest:<role>")
    made.add_argument("--numstat", help="git diff --numstat of the change, for the Reviewer's comment and to "
                      "tell whether it changes a page")
    made.add_argument("--out", required=True)

    summed = commands.add_parser("summary", help="the Reviewer's summary for the issue (exit 4 if incomplete)")
    summed.add_argument("--agent-id", required=True)
    summed.add_argument("--issue", required=True)
    summed.add_argument("--pr", required=True)
    summed.add_argument("--round", default="1")
    summed.add_argument("--sha", required=True)
    summed.add_argument("--link", required=True, help="the link to the Reviewer's comment on the pull request")
    summed.add_argument("--numstat", required=True, help="git diff --numstat of the change")
    summed.add_argument("--gate", help="the gate the head passed ($C/gate.txt), for the test counts")
    summed.add_argument("--issue-json", help="gh issue view N --json ... output, for the plan's link and the time")
    summed.add_argument("--pr-json", help="gh pr view ... --json ... output, for the pull request's link")
    summed.add_argument("--evidence", default="", help="the link to the evidence comment on the pull request")
    summed.add_argument("--owner", default="", help="the repository owner: only their comments time and link it")
    summed.add_argument("--auto", action="store_true", help="approvals are automatic for this issue")
    summed.add_argument("--state", choices=sorted(STATES), help="what happens next, if not as the merge rules say")
    summed.add_argument("--reason", default="", help="why it stopped, with --state stopped")
    summed.add_argument("--root")
    summed.add_argument("--projects")
    summed.add_argument("--session")
    summed.add_argument("--out", required=True)

    shown = commands.add_parser("evidence", help="the evidence comment: the gate and the visual check")
    shown.add_argument("--issue", required=True)
    shown.add_argument("--round", default="1")
    shown.add_argument("--sha", required=True)
    shown.add_argument("--gate", required=True)
    shown.add_argument("--visual", help="the visual check's checks.md, for a change to a page")
    shown.add_argument("--out", required=True)

    again = commands.add_parser("restate", help="a kept summary, with what happened next in its head")
    again.add_argument("--in", dest="source", required=True)
    again.add_argument("--state", required=True, choices=("merged", "stopped"))
    again.add_argument("--reason", default="")
    again.add_argument("--out", required=True)

    told = commands.add_parser("report", help="an agent's report alone")
    told.add_argument("--agent-id", required=True)
    told.add_argument("--projects")
    told.add_argument("--session")
    told.add_argument("--out", required=True)

    said = commands.add_parser("note", help="a comment from the orchestrator")
    said.add_argument("--issue", required=True)
    said.add_argument("--round", default="0")
    said.add_argument("--sha", default="")
    said.add_argument("--ids", default="", help="the numbers the issue reserves, from the ids command")
    said.add_argument("--in", dest="source", required=True)
    said.add_argument("--out", required=True)

    read = commands.add_parser("issue", help="the issue as text, and its form fields as JSON")
    read.add_argument("--json", dest="source", required=True)
    read.add_argument("--out", required=True)

    drafted = commands.add_parser("form", help="check a drafted issue against the issue form (exit 4 if it fails)")
    drafted.add_argument("--body", required=True, help="the drafted body, in the shape of a form-filed issue")
    drafted.add_argument("--title-file", help="the drafted title, alone in a file")
    drafted.add_argument("--out", help="where to write the issue as GitHub's API takes it, if the check passes")

    opened = commands.add_parser("pull", help="a pull request as GitHub's API takes it, titled as the issue")
    opened.add_argument("--issue", required=True, help="gh issue view N --json number,title,... output")
    opened.add_argument("--body", required=True)
    opened.add_argument("--branch", required=True)
    opened.add_argument("--out", required=True)

    changed = commands.add_parser("paths", help="guardrails and gate rules among the changed files; small or not")
    changed.add_argument("--files", required=True, help="a file with one changed path per line")
    changed.add_argument("--root", help="the worktree, to find files that still hold conflict markers")

    split = commands.add_parser("conflicts", help="sort the files a merge of main left in conflict")
    split.add_argument("--files", required=True, help="git diff --name-only --diff-filter=U output")

    held = commands.add_parser("ids", help="the assumption and conflict numbers an issue reserves")
    held.add_argument("--assumptions", required=True, help="docs/assumptions.md in the worktree")
    held.add_argument("--issue", required=True, help="gh issue view N --json ... output")
    held.add_argument("--others", required=True, help="gh issue list --state open --label build --json ... output")
    held.add_argument("--owner", required=True)

    step = commands.add_parser("next", help="the next step for an issue")
    step.add_argument("--issue", required=True, help="gh issue view N --json ... output")
    step.add_argument("--pr", help="gh pr view ... --json ... output; leave out when there is none")
    step.add_argument("--owner", required=True)
    step.add_argument("--auto", action="store_true")
    step.add_argument("--behind", action="store_true", help="main has moved past the pull request's head")
    step.add_argument("--others", help="gh issue list --state open --label build --json ... output")

    args = parser.parse_args(argv)
    projects = Path(args.projects) if getattr(args, "projects", None) else None
    if args.command == "comment":
        if args.role == "change-reviewer" and not args.numstat:  # without it a page change would pass unseen
            print("refused: the Reviewer's comment needs --numstat, to tell whether the change is to a page",
                  file=sys.stderr)
            return 4
        transcript = read_transcript(find_transcript(args.agent_id, projects, args.session))
        changed = diff_size(Path(args.numstat).read_text(encoding="utf-8")) if args.numstat else None
        pages = ui_pages([item.path for item in changed or []])
        try:
            body = comment(args.role, transcript, issue=args.issue, round=args.round, sha=args.sha, root=args.root,
                           changed=changed)
        except WrongModel as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 3
        write(args.out, body)
        report = transcript.report
        print(json.dumps({"verdict": verdict(report), "results_moved": results_moved(report),
                          "sort": field(report, "SORT").lower(), "outcome": field(report, "OUTCOME"),
                          "commit": field(report, "COMMIT"), "questions": field(report, "Questions for the owner"),
                          "risk": risk(report), "asked": asked(report), "visual": visual(report), "ui": pages,
                          "passes": passes(report, bool(pages)),
                          "lacks": lacks(report, bool(pages)) if args.role == "change-reviewer" else [],
                          "models": sorted(transcript.models),
                          "calls": len(transcript.calls), "characters": len(body),
                          "outside": outside(transcript.calls, args.root) if args.root else []}))
    elif args.command == "summary":
        transcript = read_transcript(find_transcript(args.agent_id, projects, args.session))
        changed = diff_size(Path(args.numstat).read_text(encoding="utf-8"))

        def read(path: str | None, as_json: bool = False):
            if not path:
                return None if as_json else ""
            text = Path(path).read_text(encoding="utf-8")
            return json.loads(text) if as_json else text
        state = args.state or state_for(transcript.report, changed, args.auto)
        try:
            body = summary(transcript, issue=args.issue, pr=args.pr, round=args.round, sha=args.sha, link=args.link,
                           changed=changed, root=args.root, gate=read(args.gate),
                           issue_json=read(args.issue_json, True), pr_json=read(args.pr_json, True),
                           evidence=args.evidence, state=state, reason=args.reason, owner=args.owner)
        except WrongModel as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 3
        except Incomplete as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 4
        write(args.out, body)
        print(json.dumps({"verdict": verdict(transcript.report), "risk": risk(transcript.report),
                          "asked": asked(transcript.report), "state": state, "files": len(changed),
                          "characters": len(body)}))
    elif args.command == "evidence":
        page_check = Path(args.visual).read_text(encoding="utf-8") if args.visual else ""
        write(args.out, evidence(issue=args.issue, round=args.round, sha=args.sha,
                                 gate=Path(args.gate).read_text(encoding="utf-8"), visual=page_check))
    elif args.command == "restate":
        try:
            body = restate(Path(args.source).read_text(encoding="utf-8"), args.state, args.reason)
        except ValueError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 4
        write(args.out, body)
    elif args.command == "report":
        write(args.out, read_transcript(find_transcript(args.agent_id, projects, args.session)).report + "\n")
    elif args.command == "note":
        write(args.out, note(Path(args.source).read_text(encoding="utf-8"), issue=args.issue, round=args.round,
                             sha=args.sha, ids=args.ids))
    elif args.command == "issue":
        data = json.loads(Path(args.source).read_text(encoding="utf-8"))
        fields = parse_issue(data.get("body", ""))
        write(args.out, f"# #{data.get('number')} {data.get('title', '')}\n\n{data.get('body', '')}\n")
        print(json.dumps({"fields": fields, "automatic": automatic(fields), "author": login(data),
                          "missing": [name for name in ("What", "Why", "Done when") if not fields.get(name)]}))
    elif args.command == "form":
        if args.out and not args.title_file:
            print("refused: --out writes the issue, so it needs --title-file", file=sys.stderr)
            return 4
        body = Path(args.body).read_text(encoding="utf-8")
        title = Path(args.title_file).read_text(encoding="utf-8").strip() if args.title_file else None
        checked = check_form(body, form_options(), title)
        print(json.dumps(checked))
        if not checked["ok"]:
            return 4
        if args.out:  # the title travels inside a JSON file, so no shell ever reads it
            write(args.out, json.dumps({"title": title or "", "body": body, "labels": ["plan"]}, ensure_ascii=False))
    elif args.command == "pull":
        issue = json.loads(Path(args.issue).read_text(encoding="utf-8"))
        made = pull_request(issue, Path(args.body).read_text(encoding="utf-8"), args.branch)
        write(args.out, json.dumps(made, ensure_ascii=False))
    elif args.command == "paths":
        paths = [line.strip() for line in Path(args.files).read_text(encoding="utf-8").splitlines() if line.strip()]
        print(json.dumps({"guarded": guarded(paths), "gate_rules": gate_rules(paths), "small": small(paths),
                          "ui": ui_pages(paths), "markers": conflict_markers(paths, args.root) if args.root else [],
                          "files": len(paths)}))
    elif args.command == "conflicts":
        paths = [line.strip() for line in Path(args.files).read_text(encoding="utf-8").splitlines() if line.strip()]
        print(json.dumps(conflicts(paths)))
    elif args.command == "ids":
        issue = json.loads(Path(args.issue).read_text(encoding="utf-8"))
        kept = reserved(issue, args.owner)
        others = json.loads(Path(args.others).read_text(encoding="utf-8"))
        print(json.dumps({"ids": kept or next_ids(Path(args.assumptions).read_text(encoding="utf-8"),
                                                  rivals(issue, others, args.owner), args.owner),
                          "new": not kept}))
    elif args.command == "next":
        issue = json.loads(Path(args.issue).read_text(encoding="utf-8"))
        pr = json.loads(Path(args.pr).read_text(encoding="utf-8")) if args.pr else None
        others = json.loads(Path(args.others).read_text(encoding="utf-8")) if args.others else []
        name, reason = next_step(issue, pr or None, args.owner, args.auto, args.behind, others)
        print(json.dumps({"step": name, "reason": reason}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
