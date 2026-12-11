"""PreToolUse guard: keep Claude Code out of protected paths, and the factory's agents in their roles.

Protected: archive/ (never accessed by Claude Code) and inputs/bank/ (real borrower data, OPS-05).
Works alongside the deny rules in .claude/settings.json and covers what they miss: shell commands
(rg, PowerShell, git show), MCP tools such as IDE diagnostics, and git grep.

Locked: docs/spec/, inputs/<hash>/ and runs/<run_id>/ take no Edit or Write in any checkout. The deny
rules are anchored to the project root, so they miss a worktree elsewhere.

The software factory (.claude/skills/factory): Claude Code names a subagent in the hook's input as
agent_type. The Planner, Builder and Reviewer never run gh or a git command that writes; only the
session itself (the orchestrator) commits, pushes and writes to GitHub. The Builder edits and runs
commands only inside its worktree under C:/tmp/factory/, and never edits the guardrails.

Checks only path-like fields, so a file whose *content* mentions a protected path can still be
written. Exit code 2 blocks the tool call; the message on stderr is shown to Claude.
"""

import json
import re
import sys

# A protected name counts wherever it stands as a name of its own, whatever is around it: a slash,
# a quote, a brace or comma ("{archive,docs}/**"), "@", "!" or nothing. Only a longer name does not
# count: a longer word ("archived", "make_archive"), a name joined by a hyphen ("Expand-Archive",
# "--archive") or a file name with an extension ("archive.md"). A dot with nothing after it still
# counts, because Windows drops it: "archive./notes.md" is the folder.
START = r"(?<![\w.-])"
END = r"(?![\w-]|\.\w)"
SEP = r"[\\/]+(?:\.[\\/]+)*"  # one or more slashes of either kind, and "/./"
IN_BRACES_BEFORE = r"(?:[^{}\s]*\})?"  # "{inputs,docs}/bank"
IN_BRACES_AFTER = r"(?:\{[^{}]*?" + START + r")?"  # "inputs/{x,bank}"
PROTECTED = {
    "archive/": re.compile(START + r"archive" + END, re.IGNORECASE),
    "inputs/bank/": re.compile(START + r"inputs" + END + IN_BRACES_BEFORE + SEP + IN_BRACES_AFTER
                               + r"bank" + END, re.IGNORECASE),
}
# "git grep" after any of git's own options, with or without a value: "git -C . grep".
GIT_OPTIONS = r"\bgit(?:\.exe)?(?:\s+-\S+(?:\s+[^-\s|;&]\S*)?)*\s+"
GIT_GREP = re.compile(GIT_OPTIONS + r"grep\b", re.IGNORECASE)

# Locked folders, in whatever checkout: a folder of the name, then a file or folder inside it.
LOCKED = re.compile(r"(?:^|[\\/])(?:docs[\\/]+spec|inputs[\\/]+[^\\/]+|runs[\\/]+[^\\/]+)[\\/]", re.IGNORECASE)

# The software factory's agents, by the name in their file under .claude/agents/.
FACTORY_AGENTS = {"planner", "builder", "change-reviewer"}
WORKTREE_PATH = r"(?:c:|/c)[\\/]+tmp[\\/]+factory[\\/]+issue-\d+[\\/]+worktree"
FACTORY_WORKTREE = re.compile(WORKTREE_PATH + r"(?=[\\/\s\"']|$)", re.IGNORECASE)
# gh where a command starts: at the beginning or a new line, after ; & | ( { or $(, behind VAR=value
# settings, env, command, exec, nohup, time, xargs, a quote, or a shell started with -c.
COMMAND_START = r"(?:^|[;&|(`{]|\$\()\s*"
WRAPPERS = (r"(?:\w+=\S*\s+|(?:env|command|exec|nohup|time|xargs)(?:\s+-\S+)*\s+|[\"']"
            r"|(?:ba|z|da)?sh(?:\.exe)?\s+(?:-\w+\s+)*-c\s+|(?:powershell|pwsh)(?:\.exe)?\s+(?:-\w+\s+)*"
            r"|cmd(?:\.exe)?\s+/[ck]\s+)*")
GH = re.compile(COMMAND_START + WRAPPERS + r"gh(?:\.exe)?(?=[\s\"']|$)", re.IGNORECASE | re.MULTILINE)
# A git command that writes to the repository, a remote or a ref, with what follows it up to the
# next command. Some of these verbs only read in one form, listed in GIT_READS.
GIT_WRITES = re.compile(GIT_OPTIONS + r"(push|commit|merge|rebase|reset|checkout|switch|worktree|config|branch|tag"
                        r"|stash|cherry-pick|revert|am|clean|update-ref|symbolic-ref|filter-branch|pull|fetch"
                        r"|restore|rm|mv|apply|remote|gc|notes|reflog|submodule|clone|init|replace|prune|repack"
                        r"|update-index|read-tree|write-tree|commit-tree|bisect|lfs)(?![\w-])([^;&|\n]*)",
                        re.IGNORECASE)
GIT_READS = {
    "branch": r"^\s*(?:(?:--show-current|--list|-l|-a|--all|-r|--remotes|-vv?|--verbose|--no-color)\s*)*$",
    "worktree": r"^\s*list\b",
    "stash": r"^\s*(?:list|show)\b",
    "config": r"^\s*(?:--(?:global|local|system)\s+)?(?:--get|--get-all|--get-regexp|--list|-l)\b",
    "remote": r"^\s*(?:(?:-v|--verbose|show|get-url)\b.*)?$",
    "reflog": r"^(?!\s*(?:expire|delete)\b)",
    "notes": r"^\s*(?:list|show)\b",
    "tag": r"^\s*(?:(?:-l|--list)\b.*)?$",
    "submodule": r"^\s*(?:(?:status|summary)\b.*)?$",
    "lfs": r"^\s*(?:ls-files|status|env)\b",
}
# A push whose refspec puts something onto main ("x:main", "HEAD:refs/heads/main"): the way into
# main is a pull request.
PUSH_ONTO_MAIN = re.compile(GIT_OPTIONS + r"push\b[^;&|\n]*?\S:(?:refs/heads/)?main(?![\w./-])", re.IGNORECASE)
# What the Builder never edits or names in a command: the factory's own rules and checks.
GUARDRAILS = re.compile(r"[\\/](?:\.claude|\.github|tests[\\/]+githooks)[\\/]|(?:^|[\\/])CLAUDE\.md$", re.IGNORECASE)
GUARDRAIL_NAMES = re.compile(r"\.claude\b|\.github\b|githooks|CLAUDE\.md", re.IGNORECASE)
# The Builder's command starts in its worktree and stays there.
BUILDER_START = re.compile(r"^\s*(?:cd|Set-Location)\s+([\"']?)(" + WORKTREE_PATH + r")[\\/]?\1\s*(?:&&|;|\n)",
                           re.IGNORECASE)
MOVES = re.compile(r"(?<![\w-])(?:cd|pushd|popd|chdir|Set-Location|Push-Location|Pop-Location|sl)(?![\w-])",
                   re.IGNORECASE)
PARENT = re.compile(r"(?:^|[\s\"'=:])\.\.(?:[\\/]|\s|$)")
HOME = re.compile(r"(?:^|[\s\"'=:])~(?:[\\/]|\s|$)|\$HOME|\$\{HOME\}|%USERPROFILE%|\$env:", re.IGNORECASE)
ABSOLUTE = re.compile(r"(?<![\w])[A-Za-z]:[\\/][^\s\"';&|<>]*|(?<![\w./-])/[A-Za-z]/[^\s\"';&|<>]*")


def git_writes(command: str) -> str:
    """The first git command in the text that writes, or ''."""
    for found in GIT_WRITES.finditer(command):
        verb, rest = found.group(1).lower(), found.group(2)
        if not (verb in GIT_READS and re.search(GIT_READS[verb], rest, re.IGNORECASE)):
            return f"git {verb}"
    return ""


def outside_worktree(command: str) -> str:
    """Why a Builder's command leaves its worktree, or ''. The command must start by moving into
    the worktree, move nowhere else, and name no path outside it."""
    start = BUILDER_START.match(command)
    if not start:
        return "start it with cd C:/tmp/factory/issue-N/worktree && ..."
    root = re.sub(r"[\\/]+", "/", start.group(2)).lower()
    rest = command[start.end():]
    if MOVES.search(rest):
        return "move into the worktree once, at the start, and nowhere else"
    if PARENT.search(rest) or HOME.search(rest):
        return "name no folder above the worktree or in the home folder"
    for path in ABSOLUTE.findall(rest):
        normal = re.sub(r"[\\/]+", "/", path).lower()
        if not (normal == root or normal.startswith(root + "/")):
            return f"name no path outside the worktree ({path})"
    return ""

PATH_FIELDS = {
    "Read": ["file_path"],
    "Edit": ["file_path"],
    "Write": ["file_path"],
    "NotebookEdit": ["notebook_path"],
    "Grep": ["path", "glob"],
    "Glob": ["path", "pattern"],
    "Bash": ["command"],
    "PowerShell": ["command"],
}


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def block(reason):
    print(f"Blocked by .claude/hooks/guard_paths.py: {reason}", file=sys.stderr)
    sys.exit(2)


def main():
    try:
        event = json.load(sys.stdin)
    except ValueError as exc:
        block(f"could not parse hook input ({exc}); failing closed")

    tool = event.get("tool_name", "")
    tool_input = event.get("tool_input") or {}

    if tool in PATH_FIELDS:
        values = [str(tool_input.get(field) or "") for field in PATH_FIELDS[tool]]
    elif tool.startswith("mcp__"):
        values = list(strings(tool_input))
    else:
        return

    for value in values:
        for name, pattern in PROTECTED.items():
            if pattern.search(value):
                block(f"{name} is off-limits to Claude Code (see CLAUDE.md). Ask the user instead.")

    command = str(tool_input.get("command") or "") if tool in ("Bash", "PowerShell") else ""
    if GIT_GREP.search(command):
        block("git grep can search archive/ without naming it. Use the Grep tool instead.")
    if PUSH_ONTO_MAIN.search(command):
        block("a branch reaches main through a pull request, not by pushing it onto main (CLAUDE.md, "
              "How to work).")

    written = str(tool_input.get("file_path") or tool_input.get("notebook_path") or "") \
        if tool in ("Edit", "Write", "NotebookEdit") else ""
    if LOCKED.search(written):
        block("docs/spec/, inputs/<hash>/ and runs/<run_id>/ are locked in every checkout; only the "
              "one-off steps and the run write them (docs/architecture.md section 1).")

    agent = event.get("agent_type") or ""
    if agent not in FACTORY_AGENTS:
        return
    writes = "gh" if GH.search(command) else git_writes(command)
    if writes:
        block(f"the factory's {agent} never runs gh or a git command that writes ({writes}): only the "
              "/factory session commits, pushes and writes to GitHub. Put what you need into your report.")
    if agent == "builder":
        if (written and GUARDRAILS.search(written)) or GUARDRAIL_NAMES.search(command):
            block("the factory's builder never edits a guardrail or names one in a command: .claude/, "
                  ".github/, tests/githooks/ or a CLAUDE.md. Read them with the Read tool, and say in your "
                  "report what should change there.")
        if written and not FACTORY_WORKTREE.search(written):
            block("the factory's builder edits only inside its worktree, C:/tmp/factory/issue-N/worktree/.")
        reason = outside_worktree(command) if tool in ("Bash", "PowerShell") else ""
        if reason:
            block(f"the factory's builder runs every command inside its worktree: {reason}.")


if __name__ == "__main__":
    main()
