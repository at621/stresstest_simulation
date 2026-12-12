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
caller, no push to GitHub (origin) forces, mirrors or prunes, deletes any branch but a factory one, puts a
branch onto main by a refspec, or carries anything beside a factory branch. Paths are judged where they
lead: ".." resolved, and the trailing dots and spaces Windows drops dropped. All of this reads the text
of a command; it is not a sandbox.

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
GIT_OPTIONS = r"\bgit(?:\.exe)?[\"']?(?:\s+-\S+(?:\s+[^-\s|;&]\S*)?)*\s+"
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
# gh followed by any word, behind whatever word or path: if, !, timeout, uv run, C:/Program Files/....
# The agents never need gh, so its subcommands and aliases are not told apart.
GH_ANYWHERE = re.compile(r"(?<![\w.-])gh(?:\.exe)?[\"']?\s+\S", re.IGNORECASE)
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
    "branch": lambda rest: branch_reads(rest),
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
# git branch lists, and shows the current branch, with these words; anything else changes a branch.
BRANCH_FLAGS = {"--list", "-l", "-a", "--all", "-r", "--remotes", "-v", "-vv", "--verbose", "--show-current",
                "--no-color", "--color", "--column", "--no-column", "--ignore-case", "--omit-empty", "--abbrev"}
BRANCH_VALUED = {"--contains", "--no-contains", "--merged", "--no-merged", "--points-at", "--sort", "--format"}
# A git push and a look at what follows it. main is changed only through a pull request. For every
# caller: no forced push (an option cluster with f, --force..., a + refspec), no mirror or pruning push,
# no deletion of anything but a factory branch, no refspec onto main ("x:main", "HEAD:refs/heads/main"),
# and no push of main beside a factory branch, which the allow rules in settings.json let through.
GIT_PUSH = re.compile(GIT_OPTIONS + r"push(?![\w-])(?=([^;&|\n]*))", re.IGNORECASE)
MAIN = r"(?:refs/)?(?:heads/)?main"
FACTORY_REF = re.compile(r"(?:refs/heads/)?factory/[\w./-]+")
FACTORY_SPEC = re.compile(r"(?:refs/heads/)?factory/[\w./-]+(?::(?:refs/heads/)?factory/[\w./-]+)?")
# The push rules guard GitHub: origin, a GitHub address, or no remote named (the upstream, origin here).
# Another remote, such as Heroku's, deploys any branch onto its own main.
GITHUB_REMOTE = re.compile(r"origin|.*github\.com[:/].*", re.IGNORECASE)
PUSH_VALUED = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}
# What the Builder never edits or names in a command: the factory's own rules and checks.
GUARDRAILS = re.compile(r"[\\/](?:\.claude|\.github|tests[\\/]+githooks)[\\/]|(?:^|[\\/])CLAUDE\.md$", re.IGNORECASE)
GUARDRAIL_NAMES = re.compile(r"\.claude\b|\.github\b|githooks|CLAUDE\.md", re.IGNORECASE)
# The Builder's command starts in its worktree and stays there: it moves nowhere else (a move word
# anywhere, but as a test name after -k or -m), names no parent folder, no variable that holds a path
# (the home and temporary folders, $VIRTUAL_ENV and the like) and no path outside the worktree.
BUILDER_START = re.compile(r"^\s*(?:cd|Set-Location)\s+([\"']?)(" + WORKTREE_PATH + r")[\\/]?\1\s*(?:&&|;|\n)",
                           re.IGNORECASE)
MOVES = re.compile(r"(?<![\w./%-])(?:cd|pushd|popd|chdir|Set-Location|Push-Location|Pop-Location|sl)"
                   r"(?![\w./\\-])", re.IGNORECASE)
TEST_NAME = re.compile(r"(?:^|\s)-[km][ \t]+[\"']?$")  # pytest -k cd, python -m ...: a name, not a move
# Naming the worktree's parent without "..".
PARENT_BY_NAME = re.compile(r"(?<![\w-])(?:dirname|Split-Path)(?![\w-])", re.IGNORECASE)
PARENT = re.compile(r"(?<![\w.])\.\.(?![\w.])")
# ~, an environment variable (bash: a name that starts with a capital or _; PowerShell: $env:, $home,
# $pshome, $profile; cmd: %NAME% before a slash or the end). $PWD is the worktree itself.
NO_PATH = r"(?i:PWD|LASTEXITCODE|PIPESTATUS|RANDOM|SECONDS|LINENO|BASHPID|True|False|Null|PSItem|Matches|Args|_)\b"
VARIABLE = re.compile(r"(?:^|[\s\"'=:])~|\$\{?(?!" + NO_PATH + r")[A-Z_]\w*"
                      r"|(?i:\$\{?env:|\$\{?(?:home|pshome|profile)\b)|%[A-Za-z_]\w*%(?=[\\/\s\"']|$)")
# An absolute path: C:/x or C:\x, /x (Git Bash: /c/x, /tmp/x), //server/x, \x\y (the drive's root).
ABSOLUTE = re.compile(r"(?<![\w])[A-Za-z]:[\\/][^\s\"';&|<>]*"
                      r"|(?<![\w.:/\\-])/[^\s\"';&|<>]+|(?<![\w.:/\\-])(?<!\d\s)(?<!\d)/(?=[\s;&|)]|$)"
                      r"|(?<![\w.:/\\-])\\\\?[A-Za-z][^\s\"';&|<>]*\\[^\s\"';&|<>]*")
DEVICES = {"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/stdin"}


def canonical(path: str) -> str:
    """A path in one form, to compare: forward slashes, lower case, Git Bash's /c/ as c:/, and every
    "." and ".." resolved, so that a path is judged by where it leads."""
    text = re.sub(r"[\\/]+", "/", path.strip().strip("\"'")).lower()
    text = re.sub(r"^/([a-z])(?=/|$)", r"\1:", text)
    text = re.sub(r"(?<=[^/.])[. ]+(?=/|$)", "", text)  # Windows drops a name's trailing dots and spaces
    return posixpath.normpath(text) if text else ""


def branch_reads(rest: str) -> bool:
    """Whether git branch with these words only lists or shows: flags that list, an option with its
    value, and patterns after --list."""
    words = [word.strip("\"'") for word in rest.split()]
    listing, value_next = any(word in ("--list", "-l") for word in words), False
    for word in words:
        if value_next:
            value_next = False
            continue
        name = word.split("=", 1)[0]
        if name in BRANCH_VALUED:
            value_next = "=" not in word
        elif name not in BRANCH_FLAGS and (word.startswith("-") or not listing):
            return False
    return True


def git_writes(command: str) -> str:
    """The first git command in the text that a factory agent may not run, or ''."""
    for found in GIT_CALL.finditer(command):
        verb, rest = found.group(2).strip("\"'").lower(), found.group(3)
        read = GIT_READS.get(verb)
        if verb in GIT_READ_VERBS:
            continue
        if read and (read(rest) if callable(read) else re.search(read, rest, re.IGNORECASE)):
            continue
        return f"git {verb}"
    return ""


def push_problem(command: str) -> str:
    """What a git push in the text would do that only a pull request may, or that no one does: ''."""
    for found in GIT_PUSH.finditer(command):
        # Quotes and backslashes anywhere in a word go, as the shell takes them away: x:"main" is x:main.
        words = [re.sub(r"[\"'\\]", "", word) for word in found.group(1).split()]
        refs, options, value_next = [], [], False
        for word in words:
            if value_next:
                value_next = False
            elif word.startswith("-") and word != "-":
                options.append(word)
                value_next = word in PUSH_VALUED
            else:
                refs.append(word)
        short = "".join(option[1:] for option in options if not option.startswith("--"))
        longs = [option.split("=", 1)[0] for option in options if option.startswith("--")]

        def given(name: str, longs: list[str] = longs) -> bool:
            return any(len(flag) > 2 and name.startswith(flag) for flag in longs)  # git takes "--del", "--m"

        if refs and not GITHUB_REMOTE.fullmatch(refs[0]):
            continue
        specs = refs[1:]  # the first is the remote
        if re.search(r"mirror", found.group(0), re.IGNORECASE):  # git -c remote.origin.mirror=true push
            return "a mirror or pruning push"
        if "f" in short or any(given(name) for name in ("--force", "--force-with-lease", "--force-if-includes")) \
                or any(spec.startswith("+") for spec in specs):
            return "a forced push"
        if given("--mirror") or given("--prune"):
            return "a mirror or pruning push"
        deleted = specs if ("d" in short or given("--delete")) else [spec[1:] for spec in specs if spec.startswith(":")]
        if any(not FACTORY_REF.fullmatch(ref) for ref in deleted):
            return "a deletion of a branch that is not a factory branch"
        if any(re.fullmatch(r"\S*:" + MAIN, spec, re.IGNORECASE) for spec in specs):
            return "a refspec onto main"
        if any("factory/" in spec for spec in specs) and not all(FACTORY_SPEC.fullmatch(spec.lstrip(":"))
                                                                for spec in specs):
            return "a push of another branch, HEAD or a pattern beside a factory branch"
    return ""


def outside_worktree(command: str) -> str:
    """Why a Builder's command leaves its worktree, or ''. The command must start by moving into
    the worktree, move nowhere else, and name no path outside it."""
    start = BUILDER_START.match(command)
    if not start:
        return "start it with cd C:/tmp/factory/issue-N/worktree && ..."
    root = canonical(start.group(2))
    rest = command[start.end():]
    if any(not TEST_NAME.search(rest[:found.start()]) for found in MOVES.finditer(rest)):
        return "move into the worktree once, at the start, and nowhere else (cd -, pushd and the like included)"
    if PARENT.search(rest) or PARENT_BY_NAME.search(rest):
        return "name no folder above the worktree (.., dirname, Split-Path)"
    if VARIABLE.search(rest):
        return "name no home folder (~) and no environment variable that holds a path, such as $TEMP or $VIRTUAL_ENV"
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
    pushed = push_problem(command)
    if pushed:
        block(f"a branch reaches main through a pull request, and no one forces, mirrors, prunes or deletes "
              f"beyond the factory's own branches; this push would be {pushed} (CLAUDE.md, How to work).")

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
