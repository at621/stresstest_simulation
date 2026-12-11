"""PreToolUse guard: keep Claude Code out of protected paths, and the factory's agents in their roles.

Protected: archive/ (never accessed by Claude Code) and inputs/bank/ (real borrower data, OPS-05).
Works alongside the deny rules in .claude/settings.json and covers what they miss: shell commands
(rg, PowerShell, git show), MCP tools such as IDE diagnostics, and git grep.

Locked: docs/spec/, inputs/<hash>/ and runs/<run_id>/ take no Edit or Write in any checkout. The deny
rules are anchored to the project root, so they miss a worktree elsewhere.

The software factory (.claude/skills/factory): Claude Code names a subagent in the hook's input as
agent_type. The Planner, Builder and Reviewer never run gh, and of git only the commands that read;
only the session itself (the orchestrator) commits, pushes and writes to GitHub. The Builder edits and
runs commands only inside its worktree under C:/tmp/factory/, and never edits the guardrails. For every
caller, a push never deletes or forces main, puts a branch onto it, or carries it beside a factory
branch. Paths are judged where they lead, ".." resolved. All of this reads the text of a command; it is
not a sandbox.

Checks only path-like fields, so a file whose *content* mentions a protected path can still be
written. Exit code 2 blocks the tool call; the message on stderr is shown to Claude.
"""

import json
import posixpath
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
IN_WORKTREE = re.compile(r"^c:/tmp/factory/issue-\d+/worktree/")  # on a path canonical() has made
# gh where a command starts: at the beginning or a new line, after ; & | ( { or $(, behind VAR=value
# settings, env, command, exec, nohup, time, xargs, a quote, or a shell started with -c.
COMMAND_START = r"(?:^|[;&|(`{]|\$\()\s*"
WRAPPERS = (r"(?:\w+=\S*\s+|(?:env|command|exec|nohup|time|xargs)(?:\s+-\S+)*\s+|[\"']"
            r"|(?:ba|z|da)?sh(?:\.exe)?\s+(?:-\w+\s+)*-c\s+|(?:powershell|pwsh)(?:\.exe)?\s+(?:-\w+\s+)*"
            r"|cmd(?:\.exe)?\s+/[ck]\s+)*")
GH = re.compile(COMMAND_START + WRAPPERS + r"gh(?:\.exe)?(?=[\s\"']|$)", re.IGNORECASE | re.MULTILINE)
# gh with one of its subcommands, behind whatever word: if, then, !, timeout, uv run.
GH_ANYWHERE = re.compile(r"(?<![\w./-])gh(?:\.exe)?[\"']?\s+(?:alias|api|attestation|auth|browse|cache|codespace"
                         r"|extension|gist|gpg-key|issue|label|org|pr|project|release|repo|ruleset|run|secret"
                         r"|ssh-key|variable|workflow)(?![\w-])", re.IGNORECASE)
# A git command: git's own options (the value of -C, -c and the like is not the verb), the verb, and
# a look at what follows it up to the next command. Only a look, so that a git command inside this
# one's arguments is found as well.
GIT_CALL = re.compile(r"\bgit(?:\.exe)?[\"']?((?:\s+(?:-[Cc]|--git-dir|--work-tree|--namespace|--config-env"
                      r"|--attr-source)\s+[^\s;&|]+|\s+-[^\s;&|]+)*)\s+([^\s;&|]+)(?=([^;&|\n]*))", re.IGNORECASE)
# What a factory agent may run of git: the verbs that only read, and a few more in the forms that only
# read (GIT_READS). Anything else is refused, an alias included, since git expands it unseen.
GIT_READ_VERBS = {
    "status", "diff", "log", "show", "rev-parse", "ls-files", "ls-tree", "blame", "annotate", "merge-base",
    "describe", "cat-file", "shortlog", "name-rev", "rev-list", "show-ref", "for-each-ref", "show-branch",
    "diff-tree", "diff-files", "diff-index", "range-diff", "cherry", "whatchanged", "check-ignore", "check-attr",
    "count-objects", "version", "help", "var",
}
GIT_READS = {
    "branch": r"^\s*(?:(?:--show-current|--list|-l|-a|--all|-r|--remotes|-vv?|--verbose|--no-color|--column"
              r"|--no-column)\s*|(?:--contains|--no-contains|--merged|--no-merged|--points-at|--sort|--format)"
              r"(?:[=\s]+[^\s-]\S*)?\s*)*$",
    "worktree": r"^\s*list\b",
    "stash": r"^\s*(?:list|show)\b",
    "config": r"^\s*(?:--(?:global|local|system)\s+)?(?:--get|--get-all|--get-regexp|--list|-l)\b",
    "remote": r"^\s*(?:(?:-v|--verbose)\s*)*(?:(?:show|get-url)\b.*)?$",
    "reflog": r"^(?!\s*(?:expire|delete)\b)",
    "notes": r"^\s*(?:list|show)\b",
    "tag": r"^\s*(?:(?:-l|--list)\b.*)?$",
    "submodule": r"^\s*(?:(?:status|summary)\b.*)?$",
    "lfs": r"^\s*(?:ls-files|status|env)\b",
}
# A git push and a look at what follows it. main is changed only through a pull request: no refspec
# onto it ("x:main", "HEAD:refs/heads/main", ":main"), no forced push or deletion of it, and no push
# of it alongside a factory branch, which the allow rules in settings.json let through unasked.
GIT_PUSH = re.compile(GIT_OPTIONS + r"push(?![\w-])(?=([^;&|\n]*))", re.IGNORECASE)
MAIN = r"(?:refs/)?(?:heads/)?main"
# What the Builder never edits or names in a command: the factory's own rules and checks.
GUARDRAILS = re.compile(r"[\\/](?:\.claude|\.github|tests[\\/]+githooks)[\\/]|(?:^|[\\/])CLAUDE\.md$", re.IGNORECASE)
GUARDRAIL_NAMES = re.compile(r"\.claude\b|\.github\b|githooks|CLAUDE\.md", re.IGNORECASE)
# The Builder's command starts in its worktree and stays there: it moves nowhere else (where a command
# starts, or behind builtin, command or a quote), names no parent folder, no home or temporary folder
# and no path outside the worktree.
BUILDER_START = re.compile(r"^\s*(?:cd|Set-Location)\s+([\"']?)(" + WORKTREE_PATH + r")[\\/]?\1\s*(?:&&|;|\n)",
                           re.IGNORECASE)
MOVES = re.compile(r"(?:^|[;&|(`{\"'\n]|\$\(|\b(?:then|do|else)\s)\s*(?:(?:builtin|command)\s+)?"
                   r"(?:cd|pushd|popd|chdir|Set-Location|Push-Location|Pop-Location|sl)(?![\w-])", re.IGNORECASE)
PARENT = re.compile(r"(?<![\w.])\.\.(?![\w.])")
HOME = re.compile(r"(?:^|[\s\"'=:])~|\$\{?(?:HOME|USERPROFILE|HOMEDRIVE|HOMEPATH|TEMP|TMP|TMPDIR|APPDATA|LOCALAPPDATA"
                  r"|PROGRAMDATA|ALLUSERSPROFILE|PUBLIC|OLDPWD)\b|%\w+%|\$env:", re.IGNORECASE)
# An absolute path: C:/x or C:\x, /x (Git Bash: /c/x, /tmp/x), //server/x, \x\y (the drive's root).
ABSOLUTE = re.compile(r"(?<![\w])[A-Za-z]:[\\/][^\s\"';&|<>]*|(?<![\w.:/\\-])/[^\s\"';&|<>]*"
                      r"|(?<![\w.:/\\-])\\\\?[A-Za-z][^\s\"';&|<>]*\\[^\s\"';&|<>]*")
DEVICES = {"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/stdin"}


def canonical(path: str) -> str:
    """A path in one form, to compare: forward slashes, lower case, Git Bash's /c/ as c:/, and every
    "." and ".." resolved, so that a path is judged by where it leads."""
    text = re.sub(r"[\\/]+", "/", path.strip().strip("\"'")).lower()
    text = re.sub(r"^/([a-z])(?=/|$)", r"\1:", text)
    return posixpath.normpath(text) if text else ""


def git_writes(command: str) -> str:
    """The first git command in the text that a factory agent may not run, or ''."""
    for found in GIT_CALL.finditer(command):
        verb, rest = found.group(2).strip("\"'").lower(), found.group(3)
        if verb in GIT_READ_VERBS or (verb in GIT_READS and re.search(GIT_READS[verb], rest, re.IGNORECASE)):
            continue
        return f"git {verb}"
    return ""


def push_to_main(command: str) -> str:
    """How a git push in the text would change main other than by a pull request, or ''."""
    for found in GIT_PUSH.finditer(command):
        words = [word.strip("\"'") for word in found.group(1).split()]
        for word in words:
            if re.fullmatch(r":" + MAIN, word, re.IGNORECASE):
                return "a deletion of main"
            if re.fullmatch(r"\S*:" + MAIN, word, re.IGNORECASE):
                return "a refspec onto main"
            if re.fullmatch(r"\+" + MAIN, word, re.IGNORECASE):
                return "a forced push of main"
        if not any(re.fullmatch(MAIN, word, re.IGNORECASE) for word in words):
            continue
        if any(word in ("--delete", "-d") for word in words):
            return "a deletion of main"
        if any(word in ("-f", "--force") or word.startswith(("--force-with-lease", "--force-if-includes"))
               for word in words):
            return "a forced push of main"
        if any("factory/" in word for word in words):
            return "a push of main alongside a factory branch"
    return ""


def outside_worktree(command: str) -> str:
    """Why a Builder's command leaves its worktree, or ''. The command must start by moving into
    the worktree, move nowhere else, and name no path outside it."""
    start = BUILDER_START.match(command)
    if not start:
        return "start it with cd C:/tmp/factory/issue-N/worktree && ..."
    root = canonical(start.group(2))
    rest = command[start.end():]
    if MOVES.search(rest):
        return "move into the worktree once, at the start, and nowhere else"
    if PARENT.search(rest) or HOME.search(rest):
        return "name no folder above the worktree, and no home or temporary folder"
    for path in ABSOLUTE.findall(rest):
        normal = canonical(path)
        if normal not in DEVICES and not (normal == root or normal.startswith(root + "/")):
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
    pushed = push_to_main(command)
    if pushed:
        block(f"a branch reaches main through a pull request; this push would be {pushed} (CLAUDE.md, "
              "How to work).")

    written = str(tool_input.get("file_path") or tool_input.get("notebook_path") or "") \
        if tool in ("Edit", "Write", "NotebookEdit") else ""
    lands = canonical(written) if written else ""
    if LOCKED.search(lands):
        block("docs/spec/, inputs/<hash>/ and runs/<run_id>/ are locked in every checkout; only the "
              "one-off steps and the run write them (docs/architecture.md section 1).")

    agent = event.get("agent_type") or ""
    if agent not in FACTORY_AGENTS:
        return
    writes = "gh" if GH.search(command) or GH_ANYWHERE.search(command) else git_writes(command)
    if writes:
        block(f"the factory's {agent} never runs gh or a git command that writes ({writes}): only the "
              "/factory session commits, pushes and writes to GitHub. Git commands that only read are "
              "allowed. Put what you need into your report.")
    if agent == "builder":
        if (lands and GUARDRAILS.search(lands)) or GUARDRAIL_NAMES.search(command):
            block("the factory's builder never edits a guardrail or names one in a command: .claude/, "
                  ".github/, tests/githooks/ or a CLAUDE.md. Read them with the Read tool, and say in your "
                  "report what should change there.")
        if lands and not IN_WORKTREE.match(lands + "/"):
            block("the factory's builder edits only inside its worktree, C:/tmp/factory/issue-N/worktree/.")
        reason = outside_worktree(command) if tool in ("Bash", "PowerShell") else ""
        if reason:
            block(f"the factory's builder runs every command inside its worktree: {reason}.")


if __name__ == "__main__":
    main()
