"""The software factory's trail: what each agent leaves on GitHub, and where an issue stands.

Used by the /factory skill (SKILL.md beside this file). Standard library only; run it with
`py -3 -I .claude/skills/factory/trail.py <command> ...` from the repository root.

- `comment`: builds an agent's comment from its own transcript. The report is the message the agent
  handed back (its SubagentHandback call; failing that, its last text), word for word; the header names
  the model the transcript shows, and the comment is refused (exit 3) if that is not the role's model,
  or the transcript is another agent's or names no agent. A collapsed action log lists
  every tool call's input, never its result. Protected folder names, secrets and the home folder are
  masked, and the comment is cut to GitHub's limit, the action log first.
  With `--numstat`, the Reviewer's comment also shows the files and rows the change adds and removes,
  counted by git.
- `summary`: the Reviewer's summary for the issue: its verdict, risk, whether the change did what was
  asked, whether results moved and, for a change to a page, its visual check; its Summary and Against
  the request sections word for word, the files and rows git counts, and a link to the full review.
  Refused (exit 4) when the report lacks any of them.
- `report`: the agent's report alone, for the next agent to read.
- `note`: a short comment from the orchestrator itself.
- `issue`: the issue as text for the agents, and its form fields as JSON.
- `form`: checks an issue body drafted by `/factory new` against the issue form, before it is filed.
- `paths`: of the files a pull request changes, those that are guardrails or locked, those that set
  the gate's own rules, whether the change is small as the commit hook counts it, and the pages it
  changes (`ui`), which `visual.py` beside this file screenshots for the Reviewer.
- `next`: the next step for an issue, from the issue and its pull request as `gh` gives them.

Every comment ends in a hidden marker, `<!-- factory:role=... issue=... round=... sha=... verdict=...
sort=... -->`. Only markers in comments written by the repository owner count, and an agent's own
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
from datetime import datetime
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


def lacks(report: str, ui: bool = False) -> list[str]:
    """What a Reviewer's report lacks of the parts the issue's summary quotes; for a change to a page,
    the Visual check line as well."""
    parts = {"the verdict line": verdict(report), "the Risk line": risk(report),
             "the Did what was asked line": asked(report), "## Summary": section(report, "Summary"),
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
           sort: str = "", risk: str = "") -> str:
    return (f"<!-- factory:role={role} issue={issue} round={round} sha={sha} "
            f"verdict={verdict.replace(' ', '_')} sort={sort} risk={risk} -->")


def markers(text: str) -> list[dict]:
    found = []
    for body in MARKER.findall(text or ""):
        values = dict(part.split("=", 1) for part in body.split() if "=" in part)
        values["verdict"] = values.get("verdict", "").replace("_", " ")
        found.append({key: values.get(key, "") for key in ("role", "issue", "round", "sha", "verdict", "sort",
                                                         "risk")})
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
    the role's model. Given the changed files, the Reviewer's comment shows the change's size after the
    report."""
    expected = check_agent(role, transcript)
    title = f"### {expected.title} · `{expected.model}` · issue #{issue} · round {round}"
    if sha:
        title += f" · head {sha[:7]}"
    report = mask(transcript.report, root)
    found = verdict(report) if role == "change-reviewer" else ""
    judged = risk(report) if role == "change-reviewer" else ""
    sort = field(report, "SORT").lower() if role == "planner" else ""
    tail = (f"\n\n<sub>Agent <code>{transcript.agent_id}</code> · model read from its transcript · "
            f"{duration(transcript.seconds)}</sub>\n\n{marker(role, issue, round, sha, found, sort, judged)}\n")
    rows = action_rows(transcript.calls, root)
    counts = {}
    for name, _ in transcript.calls:
        counts[name] = counts.get(name, 0) + 1
    summary = ", ".join(f"{name} {count}" for name, count in sorted(counts.items(), key=lambda item: -item[1]))
    size = (f"\n\n#### What changed, as git counts it\n\n{size_table(changed, root)}"
            if role == "change-reviewer" and changed is not None else "")

    def build(shown: int) -> str:
        log = "\n".join(rows[:shown])
        more = f"\n\n{len(rows) - shown} more calls not shown: the comment would pass GitHub's limit." \
            if shown < len(rows) else ""
        return (f"{title}\n\n{report}{size}\n\n<details><summary>Action log: {len(rows)} tool calls ({summary}), "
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


def summary(transcript: Transcript, *, issue: int | str, pr: int | str, round: int | str, sha: str, link: str,
            changed: list[Changed], root: str | None = None) -> str:
    """The Reviewer's summary for the issue, so the owner reads there how dangerous the change was and
    whether it did what was asked. Every word but the headings and the counts is the Reviewer's own,
    taken from its transcript; the findings stay on the pull request, behind the link. Raises WrongModel
    as `comment` does, and Incomplete when the report lacks a line or section quoted here."""
    expected = check_agent("change-reviewer", transcript)
    report = mask(transcript.report, root)
    ui = bool(ui_pages([item.path for item in changed]))
    missing = lacks(report, ui)
    if missing:
        raise Incomplete(f"the report of transcript {transcript.agent_id} lacks " + ", ".join(missing))
    found = verdict(report)
    table = ("| | |\n|---|---|\n"
             f"| Verdict | **{found}** |\n"
             f"| Did what was asked | {asked(report)} |\n"
             f"| Risk | {risk(report)} |\n"
             f"| Results moved | {results_moved(report) or 'not given'} |"
             + (f"\n| Visual check | {visual(report)} |" if ui else ""))

    def build(said: str, checked: str) -> str:
        return (f"### Reviewer's summary · `{expected.model}` · issue #{issue} · pull request #{pr} · "
                f"head {sha[:7]}\n\n{table}\n\n{said}\n\n#### Against the request\n\n{checked}\n\n"
                f"#### What changed, as git counts it\n\n{size_table(changed, root)}\n\nThe full review, with "
                f"its findings, grounds and action log: {link}\n\n<sub>Taken word for word from the report of "
                f"agent <code>{transcript.agent_id}</code>; the files and rows are git's.</sub>\n\n"
                f"{marker('review-summary', issue, round, sha, found, risk=risk(report))}\n")

    said, checked = section(report, "Summary"), section(report, "Against the request")
    body = build(said, checked)
    if len(body) > GITHUB_LIMIT:  # the two sections share what the rest leaves
        room = max(0, (GITHUB_LIMIT - len(build("", "")) - 100) // 2)
        marked = "\n\n[cut to fit GitHub's limit]"
        body = build(*(text if len(text) <= room else text[:room] + marked for text in (said, checked)))
    return body


def note(text: str, *, issue: int | str, round: int | str = 0, sha: str = "") -> str:
    """A comment from the orchestrator, the /factory session itself."""
    return f"### Orchestrator · issue #{issue}\n\n{mask(text)}\n\n{marker('orchestrator', issue, round, sha)}\n"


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


def ui_pages(paths: list[str]) -> list[str]:
    """The pages a change touches, as visual.py takes them: `control_room` for the control room, and
    each changed HTML page under docs/ by its path."""
    paths = [path.replace("\\", "/") for path in paths]
    room = ["control_room"] if any(ROOM_PAGE.search(path) for path in paths) else []
    return room + [path for path in paths if DOCS_PAGE.search(path)]


# --- the next step ---------------------------------------------------------------------------------

def login(item: dict) -> str:
    return ((item or {}).get("author") or {}).get("login", "")


def next_step(issue: dict, pr: dict | None, owner: str, auto: bool = False) -> tuple[str, str]:
    """What /factory does next for this issue. `issue` is `gh issue view N --json
    number,title,body,labels,author,state,comments`; `pr` is `gh pr view factory/issue-N --json
    number,state,headRefOid,author,body,comments`, or None when there is none."""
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
        return "build", "the plan is approved and there is no open pull request"
    texts = [pr.get("body", "")] if login(pr) == owner else []
    texts += [item.get("body", "") for item in pr.get("comments") or [] if login(item) == owner]
    reviews = [mark for text in texts for mark in markers(text) if mark["role"] == "change-reviewer"]
    head = pr.get("headRefOid", "")
    current = [mark for mark in reviews if mark["sha"] == head]
    if not current:
        return "review", f"head {head[:7]} has no review yet"
    if current[-1]["verdict"] == "APPROVE":
        auto = auto or "auto" in labels or automatic(parse_issue(issue.get("body", "")))
        if not auto:
            return "ready", "the head is approved: merge it on GitHub"
        if current[-1]["risk"] not in AUTOMATIC_RISKS:  # the owner reviews and merges it by hand
            judged = f"the Reviewer judged the risk {current[-1]['risk']}" if current[-1]["risk"] \
                else "the Reviewer gave no risk"
            return "ready", f"the head is approved, but {judged}: review it and merge it on GitHub"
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
    summed.add_argument("--root")
    summed.add_argument("--projects")
    summed.add_argument("--session")
    summed.add_argument("--out", required=True)

    told = commands.add_parser("report", help="an agent's report alone")
    told.add_argument("--agent-id", required=True)
    told.add_argument("--projects")
    told.add_argument("--session")
    told.add_argument("--out", required=True)

    said = commands.add_parser("note", help="a comment from the orchestrator")
    said.add_argument("--issue", required=True)
    said.add_argument("--round", default="0")
    said.add_argument("--sha", default="")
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

    step = commands.add_parser("next", help="the next step for an issue")
    step.add_argument("--issue", required=True, help="gh issue view N --json ... output")
    step.add_argument("--pr", help="gh pr view ... --json ... output; leave out when there is none")
    step.add_argument("--owner", required=True)
    step.add_argument("--auto", action="store_true")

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
        try:
            body = summary(transcript, issue=args.issue, pr=args.pr, round=args.round, sha=args.sha, link=args.link,
                           changed=changed, root=args.root)
        except WrongModel as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 3
        except Incomplete as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 4
        write(args.out, body)
        print(json.dumps({"verdict": verdict(transcript.report), "risk": risk(transcript.report),
                          "asked": asked(transcript.report), "files": len(changed), "characters": len(body)}))
    elif args.command == "report":
        write(args.out, read_transcript(find_transcript(args.agent_id, projects, args.session)).report + "\n")
    elif args.command == "note":
        write(args.out, note(Path(args.source).read_text(encoding="utf-8"), issue=args.issue, round=args.round,
                             sha=args.sha))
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
                          "ui": ui_pages(paths), "files": len(paths)}))
    elif args.command == "next":
        issue = json.loads(Path(args.issue).read_text(encoding="utf-8"))
        pr = json.loads(Path(args.pr).read_text(encoding="utf-8")) if args.pr else None
        name, reason = next_step(issue, pr or None, args.owner, args.auto)
        print(json.dumps({"step": name, "reason": reason}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
