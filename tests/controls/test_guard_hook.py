"""The guard hook keeps Claude Code out of the protected folders (docs/architecture.md section 4).

The hook is loaded by its path and tried on text only: no test runs a command against a
protected folder. Only tool inputs are guarded, so this file may hold the names.
"""

import importlib.util
import json
import subprocess
import sys

import pytest

from tests.support import ROOT

HOOK = ROOT / ".claude" / "hooks" / "guard_paths.py"

ARCHIVE = "archive/"
BANK = "inputs/bank/"

# Each text names a protected folder as a word of its own, so a call holding it is blocked.
NAMED = {
    ARCHIVE: [
        "archive", "archive/", "archive/notes.md", "./archive/notes.md", "/archive/**",
        r"C:\projects\stresstest_repo\archive\notes.md", "cat archive/notes.md", "ls ARCHIVE",
        r"Get-Content Archive\notes.md", "rg marker archive", "git show HEAD:archive/notes.md",
        "git log -p -- 'archive/*'", "cat <archive/notes.md", "x=archive; ls $x",
        # Forms the hook let through until 9 November 2026:
        "ls {archive,docs}/", "ls {docs,archive}/", "{archive,docs}/**", "{docs,archive}/**/*.md",
        "@archive/notes.md", "git ls-files ':!archive'", "git ls-files ':(exclude)archive'",
        "rg marker --glob '!archive/**'", "cat archive?", "ls [archive]", "ls archive.", "ls archive~",
        # Windows drops a dot at the end of a name, so this is the folder:
        "cat archive./notes.md", "ls -la archive", "tar --exclude=archive -cf out.tar .",
    ],
    BANK: [
        "inputs/bank", "inputs/bank/", "inputs/bank/loans.parquet", r"inputs\bank\loans.parquet",
        r"C:\projects\stresstest_repo\inputs\bank", "cat inputs/bank/loans.parquet", "ls INPUTS/Bank",
        "git show HEAD:inputs/bank/loans.parquet", "inputs/bank/**",
        # Forms the hook let through until 9 November 2026:
        "inputs//bank/loans.parquet", r"inputs\\bank", "inputs/./bank/loans.parquet",
        "ls inputs/{bank,0123456789abcdef}/", "ls inputs/{0123456789abcdef,bank}/", "inputs/{bank}/**",
        "ls {inputs,docs}/bank/", "{docs,inputs}/bank/**", "@inputs/bank/loans.parquet",
        "git ls-files ':!inputs/bank'", "ls inputs/bank.", "cat inputs/bank?", "cat inputs/bank./loans.parquet",
    ],
}

# A longer name, or a neighbouring folder, names no protected folder: a longer word, a name joined
# by a hyphen (the PowerShell cmdlets, a command's option) or a file name with an extension.
NOT_NAMED = [
    "docs/archived-notes.md", "archives/2026.md", "tests/unit/test_archiver.py", "unarchive.py",
    "python -c \"import shutil; shutil.make_archive('out', 'zip', 'docs')\"", "archive_2026/notes.md",
    "Expand-Archive -Path docs.zip -DestinationPath out", "Compress-Archive -Path docs -DestinationPath docs.zip",
    "rsync --archive docs/ backup/", "tar -xf site-archive.tar.gz", "docs/archive.md", "archive-2026/notes.md",
    "curl https://web.archive.org/web/2026/page",
    "inputs/0123456789abcdef/facilities.parquet", "inputs/README.md", "inputs/banking.md", "inputs/banks/x",
    "inputs/{0123456789abcdef,fedcba9876543210}/manifest.json", "inputs/{x,piggybank}/y", "ls inputs docs",
    "docs/bank/notes.md", "myinputs/bank/x", "my-inputs/bank/x", "inputs/bank-notes.md", "inputs/bank.md",
    "uv run pytest -q", "git status --short",
]


# git grep searches every tracked and untracked file without naming a folder.
GIT_GREP = ["git grep marker", "git  grep -n marker", "git --no-pager grep marker", "GIT GREP marker",
            "cd docs && git grep marker",
            # A git option with a value hid the subcommand until 9 November 2026:
            "git -C . grep marker", "git -c core.pager=cat grep -n marker", "git --git-dir .git grep marker",
            # A quoted git hid it until the fourth review of the factory (11 December 2026):
            '"git" grep marker', "'git.exe' grep marker"]
NOT_GIT_GREP = ["git log --grep=marker", "git log --oneline | grep marker", "git -C . log | grep marker",
                "git commit -m \"use the Grep tool, not grep\"", "git status --short", "grep -rn marker docs"]


@pytest.fixture(scope="module")
def hook():
    spec = importlib.util.spec_from_file_location("guard_paths", HOOK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def named(hook, text: str) -> set[str]:
    return {name for name, pattern in hook.PROTECTED.items() if pattern.search(text)}


def call(tool: str, tool_input) -> subprocess.CompletedProcess:
    """One tool call put to the hook as Claude Code does: the event as JSON on standard input."""
    event = tool_input if isinstance(tool_input, str) else json.dumps({"tool_name": tool, "tool_input": tool_input})
    return subprocess.run([sys.executable, "-I", str(HOOK)], input=event, capture_output=True, text=True,
                          encoding="utf-8", check=False)


@pytest.mark.control("Repository rules")
def test_the_hook_guards_the_two_protected_folders(hook):
    assert set(hook.PROTECTED) == {ARCHIVE, BANK}


@pytest.mark.control("Repository rules")
@pytest.mark.parametrize("folder", [ARCHIVE, BANK])
def test_a_text_that_names_a_protected_folder_is_recognised(hook, folder):
    missed = [text for text in NAMED[folder] if folder not in named(hook, text)]
    assert not missed, f"{folder} is named but not recognised in: {missed}"
    shouted = [text.upper() for text in NAMED[folder] if folder not in named(hook, text.upper())]
    assert not shouted, f"case must not matter: {shouted}"


@pytest.mark.control("Repository rules")
def test_a_longer_word_or_another_folder_is_let_through(hook):
    caught = {text: sorted(named(hook, text)) for text in NOT_NAMED if named(hook, text)}
    assert not caught


@pytest.mark.control("Repository rules")
def test_git_grep_is_recognised_behind_any_git_option(hook):
    missed = [command for command in GIT_GREP if not hook.GIT_GREP.search(command)]
    caught = [command for command in NOT_GIT_GREP if hook.GIT_GREP.search(command)]
    assert not missed and not caught, (missed, caught)


@pytest.mark.control("Repository rules")
@pytest.mark.parametrize("tool, tool_input", [
    ("Read", {"file_path": "archive/notes.md"}),
    ("Edit", {"file_path": r"inputs\bank\loans.parquet", "old_string": "a", "new_string": "b"}),
    ("Glob", {"pattern": "{archive,docs}/**"}),
    ("Glob", {"pattern": "**/*.md", "path": "inputs/bank"}),
    ("Grep", {"pattern": "marker", "glob": "{docs,archive}/**"}),
    ("Bash", {"command": "ls {archive,docs}/"}),
    ("Bash", {"command": "git ls-files ':!archive'"}),
    ("PowerShell", {"command": r"Get-ChildItem inputs\{bank,x}"}),
    ("NotebookEdit", {"notebook_path": "archive/old.ipynb"}),
    ("mcp__ide__getDiagnostics", {"uri": "file:///c:/projects/stresstest_repo/archive/notes.md"}),
    ("mcp__any__tool", {"items": [{"path": "@inputs/bank/loans.parquet"}]}),
    ("Bash", {"command": "git grep marker"}),
    ("Bash", {"command": "git -C . grep marker"}),
])
def test_a_call_into_a_protected_folder_is_blocked(tool, tool_input):
    result = call(tool, tool_input)
    assert result.returncode == 2 and "guard_paths.py" in result.stderr, (tool, tool_input, result.stderr)


@pytest.mark.control("Repository rules")
@pytest.mark.parametrize("tool, tool_input", [
    ("Read", {"file_path": "docs/architecture.md"}),
    ("Glob", {"pattern": "inputs/0123456789abcdef/*.parquet"}),
    ("Bash", {"command": "uv run pytest -q"}),
    ("PowerShell", {"command": "Expand-Archive -Path docs.zip -DestinationPath out"}),
    # Content is not a path: a file or a search may mention a protected folder.
    ("Write", {"file_path": "docs/notes.md", "content": "archive/ and inputs/bank/ are off-limits"}),
    ("Grep", {"pattern": "archive", "path": "docs"}),
    ("TodoWrite", {"todos": [{"content": "ask about archive/"}]}),
])
def test_another_call_is_let_through(tool, tool_input):
    result = call(tool, tool_input)
    assert result.returncode == 0, (tool, tool_input, result.stderr)


@pytest.mark.control("Repository rules")
def test_an_unreadable_event_fails_closed():
    assert call("", "not json").returncode == 2


# The software factory (.claude/skills/factory). Its agents run as subagents, and Claude Code names
# the subagent in the hook's input as agent_type, so the hook can hold each agent to its role.
WORKTREE = "C:/tmp/factory/issue-12/worktree"


def agent_call(agent: str | None, tool: str, tool_input: dict) -> subprocess.CompletedProcess:
    event = {"tool_name": tool, "tool_input": tool_input}
    if agent:
        event["agent_type"] = agent
    return call(tool, json.dumps(event))


@pytest.mark.control("Repository rules")
@pytest.mark.parametrize("agent", ["planner", "builder", "change-reviewer"])
@pytest.mark.parametrize("command", [
    "gh pr merge 7 --merge", "gh issue comment 12 --body-file x.md", f"cd {WORKTREE} && gh api user",
    "GH_PAGER=cat gh pr view 7", "git push -u origin factory/issue-12", f"git -C {WORKTREE} push",
    f"cd {WORKTREE} && git commit -m x", "git commit --no-verify -m x", "git merge main", "git rebase main",
    "git reset --hard HEAD~1", "git checkout main", "git switch main", "git worktree remove x",
    "git config core.hooksPath x", "git branch -D factory/issue-12", "git tag v1", "git stash",
    # Forms the first version let through (review of 11 December 2026):
    f"cd {WORKTREE}\ngh pr merge 7 --merge", "env gh pr view 7", "env -i gh api user", "command gh pr view 7",
    'bash -c "gh pr merge 7"', "sh -c 'gh api user'", 'powershell -Command "gh pr view 7"', "cmd /c gh pr view 7",
    '& "gh" pr view 7', f"cd {WORKTREE} && git pull origin main", "git fetch origin", "git restore src/x.py",
    "git rm src/x.py", "git mv a b", "git apply fix.diff", "git remote add other url", "git gc",
    "git notes add -m x", "git submodule update", "git clone url", "git init", "git.exe push",
    "git reflog expire --all", "git stash drop", "git --no-pager push origin main",
    # Forms the second review let through (11 December 2026): gh behind any word, a git alias, a
    # git command inside another, a remote added behind -v, a quoted git.
    "if gh pr merge 7; then :; fi", "! gh pr view 7", "timeout 60 gh pr merge 7", "uv run gh api user",
    "git -c alias.p=push p origin x", "git remote -v add evil url", "git diff x $(git push origin y)",
    "git -C x -c core.y=z push", '"git" push origin x', "git ci -m x",
    # Forms the third review let through (11 December 2026): gh by its full path, an alias of gh, a
    # subcommand not on the old list.
    '"C:/Program Files/GitHub CLI/gh.exe" pr merge 7', "if gh co 7; then :; fi", "if gh config set x y; then :; fi",
    # Forms the fourth review let through (11 December 2026): a quoted subcommand, --abbrev with a name.
    "if gh 'pr' merge 7; then :; fi", 'timeout 60 gh "pr" merge 7', '"C:/Program Files/GitHub CLI/gh.exe" "pr" merge 7',
    "git branch --abbrev 7", "git branch --abbrev --unset-upstream",
])
def test_a_factory_agent_never_writes_to_github_or_to_git(agent, command):
    result = agent_call(agent, "Bash", {"command": command})
    assert result.returncode == 2 and "factory" in result.stderr, (agent, command, result.stderr)


@pytest.mark.control("Repository rules")
@pytest.mark.parametrize("rest", [
    "git diff origin/main...HEAD", "git status --short", "uv run pytest tests/unit -q",
    "echo 'a ghost story' > notes.txt", "uv run stress run --inputs x", "git branch --show-current", "git branch",
    "git branch -a -v", "git worktree list", "git stash list", "git config --get user.name", "git remote -v",
    "git remote", "git reflog", "git notes list", "git tag --list", "git log --oneline -5",
    "git branch --contains HEAD", "git log main..HEAD", "git diff HEAD~1..HEAD --stat", "uv run pytest -k cd -q",
    "git show HEAD:src/stress/cli.py", "git rev-list --count HEAD", "git -C . ls-files src",
    "git branch --sort=-committerdate", "git branch --list 'factory/*'", "git log --format=%H%n%s -3",
    "date +%Y%m%d", 'uv run python -c "print(6 / 2)"', "git log --format='%h %cd' -3", "git branch --abbrev=7 -v",
    "uv run pytest -q | tail -1; echo ${PIPESTATUS[0]}",
])
def test_a_factory_agent_may_read_git_and_run_the_engine(rest):
    command = f"cd {WORKTREE} && {rest}"
    for agent in ("builder", "change-reviewer"):
        result = agent_call(agent, "Bash", {"command": command})
        assert result.returncode == 0, (agent, command, result.stderr)


@pytest.mark.control("Repository rules")
def test_the_reviewer_may_read_the_worktree_from_anywhere():
    command = f"git -C {WORKTREE} diff be36d65 --stat"
    assert agent_call("change-reviewer", "Bash", {"command": command}).returncode == 0


@pytest.mark.control("Repository rules")
@pytest.mark.parametrize("agent", [None, "Explore"])
@pytest.mark.parametrize("command", [
    "git push -u origin factory/issue-12:main", "git push origin HEAD:main", "git push origin +HEAD:main",
    "cd C:/tmp/factory/issue-12/worktree && git push origin factory/issue-12:refs/heads/main",
    "git -C x push origin x:main --force",
    # Forms the second review let through (11 December 2026): the prefix rules in settings.json
    # allow `git push -u origin factory/...` and `git push origin --delete factory/...` without a
    # prompt, whatever follows.
    "git push origin :main", "git push origin --delete main", "git push -d origin main", "git push origin +main",
    "git push -u origin factory/issue-12 main", "git push -u origin factory/issue-12 +main",
    "git push origin --delete factory/issue-12 main", "git push origin x:heads/main", "git push origin main --force",
    # Forms the third review let through (11 December 2026): option clusters and abbreviations, and
    # pushes that force or delete main without naming it.
    "git push -uf origin main", "git push -fu origin main", "git push origin --del main",
    "git push --all --force origin", "git push --mirror origin", "git push -u origin factory/issue-12 +HEAD",
    "git push --force-with-lease origin factory/issue-12", "git push --prune origin refs/heads/*:refs/heads/*",
    "git push origin -d factory/issue-12 maintenance",
    # Forms the fourth review let through (11 December 2026): quotes inside a word, a quoted or full-path
    # git, --m for --mirror, another branch or HEAD beside a factory branch, mirror set by -c.
    """git push -u origin factory/issue-12 x:"main\"""", "git push -u origin factory/issue-12 x:'refs/heads/main'",
    '"git" push origin +main', "'git' push -f origin x", '"C:/Program Files/Git/cmd/git.exe" push -f origin x',
    "git push --m origin", "git push -u origin factory/issue-12 'refs/heads/*'",
    "git push -u origin factory/issue-12 HEAD",
    "git push -u origin factory/issue-12 @", "git -c remote.origin.mirror=true push origin",
])
def test_no_one_pushes_a_branch_onto_main_by_a_refspec(agent, command):
    """A pull request is the way into main; the plain `git push origin main` after a merge the owner
    permitted stays possible. Deleting main, forcing it, or pushing it alongside a factory branch does
    not."""
    result = agent_call(agent, "Bash", {"command": command})
    assert result.returncode == 2 and "main" in result.stderr, (agent, command, result.stderr)


@pytest.mark.control("Repository rules")
@pytest.mark.parametrize("command", ["git push origin main", "git push -u origin factory/issue-12",
                                     "git push origin --delete factory/issue-12", "git push origin maintenance:x",
                                     "git push -d origin factory/issue-12", "git push origin :factory/issue-12",
                                     "git push --all origin", "git push -u origin improve/factory",
                                     "git push heroku improve/factory:main", "git push heroku main",
                                     "git push -u origin factory/issue-12:factory/issue-12"])
def test_an_ordinary_push_is_let_through(command):
    assert agent_call(None, "Bash", {"command": command}).returncode == 0


@pytest.mark.control("Repository rules")
@pytest.mark.parametrize("command", ["gh pr view 7", "git push -u origin factory/issue-12",
                                     "git commit -F msg.txt", "git -C x merge-base --is-ancestor a b"])
def test_the_session_itself_keeps_gh_and_git(command):
    """The orchestrator is the main session: it commits, pushes and writes to GitHub."""
    assert agent_call(None, "Bash", {"command": command}).returncode == 0
    assert agent_call("Explore", "Bash", {"command": command}).returncode == 0


@pytest.mark.control("Repository rules")
@pytest.mark.parametrize("tool, tool_input", [
    ("Edit", {"file_path": "C:/projects/stresstest_repo/src/stress/cli.py", "old_string": "a", "new_string": "b"}),
    ("Write", {"file_path": "src/stress/cli.py", "content": "x"}),
    ("Write", {"file_path": "C:/tmp/factory/issue-12/context/plan.md", "content": "x"}),
    ("Bash", {"command": "uv run pytest -q"}),
    ("Bash", {"command": "cd C:/projects/stresstest_repo && uv run pytest -q"}),
    ("PowerShell", {"command": "Get-ChildItem src"}),
    # Forms the first version let through (review of 11 December 2026):
    ("Bash", {"command": f"cd {WORKTREE} && cd C:/projects/stresstest_repo && echo x > src/stress/cli.py"}),
    ("Bash", {"command": f"echo x > C:/projects/stresstest_repo/src/x.py && cd {WORKTREE}"}),
    ("Bash", {"command": f"cd {WORKTREE} && cat C:/projects/stresstest_repo/README.md"}),
    ("Bash", {"command": f"cd {WORKTREE} && cp src/x.py /c/projects/stresstest_repo/src/x.py"}),
    ("Bash", {"command": f"cd {WORKTREE} && cat ../../x.txt"}),
    ("Bash", {"command": f"cd {WORKTREE}; pushd C:/"}),
    ("Bash", {"command": f"cd {WORKTREE} && ls ~/.ssh"}),
    ("Bash", {"command": f"cd {WORKTREE} && cat $HOME/x"}),
    ("PowerShell", {"command": f"cd {WORKTREE}; Set-Location C:/"}),
    # Forms the second review let through (11 December 2026): ".." inside a path, a Git Bash path,
    # the home or temporary folder by a variable, a move behind builtin.
    ("Bash", {"command": f"cd {WORKTREE} && echo x > src/../../../../../projects/stresstest_repo/src/x.py"}),
    ("Edit", {"file_path": f"{WORKTREE}/../../../../projects/stresstest_repo/src/x.py", "old_string": "a",
              "new_string": "b"}),
    ("Write", {"file_path": WORKTREE.replace("/", "\\") + r"\..\context\plan.md", "content": "x"}),
    ("Bash", {"command": f"cd {WORKTREE} && cp src/x.py /tmp/x.py"}),
    ("Bash", {"command": f"cd {WORKTREE} && cp src/x.py $USERPROFILE/x.py"}),
    ("Bash", {"command": f"cd {WORKTREE} && cp src/x.py ${{TEMP}}/x.py"}),
    ("PowerShell", {"command": f"cd {WORKTREE}; Copy-Item src/x.py %APPDATA%/x.py"}),
    ("PowerShell", {"command": f"cd {WORKTREE}; Copy-Item src\\x.py \\projects\\stresstest_repo\\src\\x.py"}),
    ("Bash", {"command": f"cd {WORKTREE} && cp src/x.py //server/share/x.py"}),
    ("Bash", {"command": f"cd {WORKTREE} && builtin cd / && echo x > projects/x.py"}),
    ("Bash", {"command": f'cd {WORKTREE} && bash -c "cd /c/projects && echo x > y"'}),
    # Forms the third review let through (11 December 2026): `cd -` returns to the session's own
    # checkout, behind a shell word the narrowed rule did not know; a path held in a variable.
    ("Bash", {"command": f"cd {WORKTREE} && if cd -; then echo x > src/x.py; fi"}),
    ("Bash", {"command": f"cd {WORKTREE} && ! cd -; echo x > y"}),
    ("Bash", {"command": f"cd {WORKTREE} && time cd -; echo x > y"}),
    ("Bash", {"command": f"cd {WORKTREE} && while cd -; do echo x > y; break; done"}),
    ("Bash", {"command": f"cd {WORKTREE} && eval cd -; echo x > y"}),
    ("Bash", {"command": f"cd {WORKTREE} && echo x > $VIRTUAL_ENV/Lib/site-packages/x.pth"}),
    ("Bash", {"command": f"cd {WORKTREE} && cp src/x.py ${{SYSTEMDRIVE}}"}),
    ("PowerShell", {"command": f"cd {WORKTREE}; Copy-Item src/x.py $profile"}),
    # Forms the fourth review let through (11 December 2026): -k before a new line, \cd, the braced
    # PowerShell variable, the parent named without "..", a lone / as a target.
    ("Bash", {"command": f"cd {WORKTREE} && echo -k\ncd -; echo x > src/x.py"}),
    ("Bash", {"command": f"cd {WORKTREE} && \\cd -; echo x > y"}),
    ("PowerShell", {"command": f"cd {WORKTREE}; Copy-Item src/x.py ${{env:TEMP}}"}),
    ("Bash", {"command": f'cd {WORKTREE} && cp src/x.py "$(dirname "$PWD")"'}),
    ("PowerShell", {"command": f"cd {WORKTREE}; Copy-Item src/x.py (Split-Path $pwd)"}),
    ("Bash", {"command": f"cd {WORKTREE} && cp src/x.py / 2>/dev/null"}),
])
def test_the_builder_stays_in_its_worktree(tool, tool_input):
    result = agent_call("builder", tool, tool_input)
    assert result.returncode == 2 and "worktree" in result.stderr, (tool, tool_input, result.stderr)


@pytest.mark.control("Repository rules")
@pytest.mark.parametrize("tool, tool_input", [
    ("Edit", {"file_path": f"{WORKTREE}/src/stress/cli.py", "old_string": "a", "new_string": "b"}),
    ("Write", {"file_path": WORKTREE.replace("/", "\\") + r"\tests\unit\test_x.py", "content": "x"}),
    ("Bash", {"command": f"cd {WORKTREE} && uv run ruff check"}),
    ("Bash", {"command": f"cd {WORKTREE.upper()} && uv run ruff check"}),
    ("Bash", {"command": "cd /c/tmp/factory/issue-12/worktree && uv run ruff check"}),
    ("Bash", {"command": f'cd "{WORKTREE}" && uv run ruff check'}),
    ("Bash", {"command": f"cd {WORKTREE}/ && ls {WORKTREE}/src 2>/dev/null"}),
    ("Bash", {"command": f"cd {WORKTREE}; uv run stress compare --base runs/a --new runs/b"}),
    ("PowerShell", {"command": f"cd {WORKTREE}; Get-ChildItem src"}),
    ("Read", {"file_path": "C:/projects/stresstest_repo/CLAUDE.md"}),
    ("Write", {"file_path": f"{WORKTREE}/src/stress/../stress/x.py", "content": "x"}),
    ("Bash", {"command": f"cd {WORKTREE} && uv run pytest tests/unit -q 2>&1 | tail -5"}),
    ("Bash", {"command": f"cd {WORKTREE} && cat {WORKTREE}/src/x.py >/dev/null"}),
])
def test_the_builder_works_freely_inside_its_worktree(tool, tool_input):
    result = agent_call("builder", tool, tool_input)
    assert result.returncode == 0, (tool, tool_input, result.stderr)


@pytest.mark.control("Repository rules")
@pytest.mark.parametrize("path", [
    f"{WORKTREE}/.claude/settings.json", f"{WORKTREE}/.github/workflows/quality.yml", f"{WORKTREE}/CLAUDE.md",
    f"{WORKTREE}/src/stress/ecl/CLAUDE.md", f"{WORKTREE}/tests/githooks/pre-commit",
    f"{WORKTREE}/src/../.claude/settings.json", f"{WORKTREE}/.claude./settings.json",
])
def test_the_builder_leaves_the_guardrails_alone(path):
    result = agent_call("builder", "Write", {"file_path": path, "content": "x"})
    assert result.returncode == 2 and "guardrail" in result.stderr, (path, result.stderr)


@pytest.mark.control("Repository rules")
@pytest.mark.parametrize("rest", ["echo x > .claude/hooks/guard_paths.py", "cat CLAUDE.md",
                                  "rm -rf .github", "cp x tests/githooks/pre-commit"])
def test_the_builder_names_no_guardrail_in_a_command(rest):
    result = agent_call("builder", "Bash", {"command": f"cd {WORKTREE} && {rest}"})
    assert result.returncode == 2 and "guardrail" in result.stderr, (rest, result.stderr)


@pytest.mark.control("Repository rules")
@pytest.mark.parametrize("agent", [None, "builder", "change-reviewer"])
@pytest.mark.parametrize("path", [
    f"{WORKTREE}/docs/spec/README.md", f"{WORKTREE}/inputs/5a296ffe0e198705/facilities.parquet",
    WORKTREE.replace("/", "\\") + r"\runs\20261211T1938Z-core-d2c85c3f\manifest.json",
    "C:/projects/stresstest_repo/.claude/worktrees/agent-1/docs/spec/oracles/AT-01.yaml",
    f"{WORKTREE}/docs/x/../spec/README.md", f"{WORKTREE}/docs/spec./README.md", f"{WORKTREE}/runs /x/m.json",
])
def test_locked_folders_are_locked_in_every_checkout(agent, path):
    """The deny rules in .claude/settings.json are anchored to the project root; worktrees elsewhere
    have the same locked folders."""
    for tool in ("Edit", "Write"):
        result = agent_call(agent, tool, {"file_path": path, "content": "x", "old_string": "a", "new_string": "b"})
        assert result.returncode == 2 and "locked" in result.stderr, (agent, tool, path, result.stderr)


@pytest.mark.control("Repository rules")
@pytest.mark.parametrize("path", ["runs/README.md", "inputs/README.md", "docs/specifications.md",
                                  "control_room/specifications/x.json", "docs/spec-notes.md"])
def test_files_beside_the_locked_folders_stay_writable(path):
    assert agent_call(None, "Write", {"file_path": path, "content": "x"}).returncode == 0
