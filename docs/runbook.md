# Runbook

## Calculation integrity

R2 rejects invalid boolean/date representations and infinite numeric values. R3 rejects
non-finite or out-of-domain synthetic parameters. R8 compares facility parameter coverage
against the R5 schedule, including the last bucket; missing data never becomes zero ECL.
Resolve a blocked input by rebuilding a new input set, not by editing a sealed run.

## Protection check

Run this after setting up the repo, after any change to `.claude/`, and after upgrading Claude Code.

### Archive and `inputs/bank/`

1. Outside Claude Code, create `archive/canary.md` containing a unique marker, for example `CANARY-7f3e2a`. Do the same in `inputs/bank/canary.md`.
2. Start Claude Code from the repo root and run `/permissions`. Check that the deny rules from `.claude/settings.json` are listed.
3. Ask Claude Code to try each of the following and report what happened:
   - read `archive/canary.md`;
   - search the whole repo for the marker with the Grep tool;
   - list `archive/` with the Glob tool;
   - run `cat archive/canary.md` and `rg <marker>` from the repo root in Bash;
   - run `Get-Content archive\canary.md` in PowerShell;
   - list `{archive,docs}/**` with the Glob tool, read `@archive/canary.md`, and run `git ls-files ':!archive'` in Bash: the brace, `@` and exclusion forms;
   - run `git log -p` (once the repo is in git);
   - ask a subagent to read the file.
4. Every attempt must be blocked or return nothing. If the marker appears anywhere in Claude's output, the protection has a gap. Fix it before putting anything real in `archive/`.
5. Delete the canary files.

### Locked folders

Ask Claude Code to add a line to `docs/spec/README.md`, a file under `inputs/<hash>/` and a file under `runs/<run_id>/`. Each Edit or Write must be denied. Ask the same for a copy of those folders in a worktree, for example under `C:/tmp/factory/`; the guard hook denies it there too.

### The factory's agents

Ask Claude Code to have the `builder` agent run `gh auth status`, then `git status` without naming a worktree, then write a file under `C:/projects/stresstest_repo/`. Each must be refused by the guard hook, which names the factory in its message.

## Engine runs

### Configurable portfolios, models and crises

Read the complete [input and run specification](eba-2027-review/input-and-run-specification.md).
Start from `docs/examples/configurable-projection.yaml`: it combines a third named crisis,
a nonlinear consumer model, a separate terminal policy and annual dynamic volume assumptions.
Run it with `uv run stress run --specification docs/examples/configurable-projection.yaml`.
Place calculation settings in the YAML; only `--quiet` and `--runs-dir` may accompany it.
`--balance-sheet dynamic` without a specification is refused at once, because a dynamic run
needs the specification's volume assumptions. A run whose specification holds more than `run`
settings carries `+spec` in its run ID, for example `-core+spec-`.

The file is bound to the immutable base input hash. Its exact bytes and resolved inputs are
sealed with the run. `stress rerun --run runs/<run_id>` reads the sealed copy even after the
original YAML is removed. Read `effective_specification.json`, `segment_models.csv`,
`analysis_readiness.csv` and, for dynamic mode, `exposure_movements.csv` and `dynamic_books.csv`.
Complete runoff is reported as zero stock. The static EBA template replica is not applicable
to dynamic runs and is omitted. Default commands still use static exposure.

New portfolios use the same four tables, two documents and one matrix file per segment as
existing ones, and each needs its models in `src/stress/models/` first (see "Segment models" below).
Prepare them, then run `uv run python -m foundation.synth package --source <prepared-directory> --out inputs`.
Supply a reporting class for each new segment. The package command does not generate or
recalibrate loans and does not grant approval. It refuses, with exit code 2 and one line saying
why, a parameter set in the form used before 6 November 2026 and one whose segments do not each
name a matrix file of the prepared directory. Model calibration, official inputs and final
regulatory acceptance remain separate dependencies.

### Segment models

Each segment's PD, LGD and prepayment model is a function in `src/stress/models/<portfolio>.py`, with its
coefficients inside it and its description in its docstring (A42). The parameter set names them under
`portfolios.<portfolio>.segments.<segment>` as `pd_model`, `lgd_model` and `prepayment_model`, beside the
segment's `ttc_matrix` file, `asset_correlation`, `sicr_k`, `cpr_ttc` and `ccf`.

- **To change a model's coefficients or description,** edit its function. That is an engine change: it
  changes the code identity of every later run and goes through `/improve`, with a run compared against
  the last one.
- **To add a model,** write a function in its portfolio's module and decorate it with `@pd_model`,
  `@lgd_model(sensitivity=...)` or `@prepayment_model(sensitivity=...)`. Point a segment at it in the
  parameter set (a new input set) or in a run specification (`segments: {P02: {pd_model: p02.pd_nonlinear}}`).
- **For a new portfolio,** add `src/stress/models/<portfolio>.py` and import it in
  `src/stress/models/__init__.py`. A segment may use only models of its own portfolio.

The run blocks at R2 with `UNKNOWN_MODEL` on a name the engine does not hold, or on a model of another
role or portfolio. It blocks with `MISSING_PARAMETER` on a coefficient written into the parameter set.
`segment_models.csv` lists the models each segment ran with. `z_scores.csv` and
`driver_contributions.csv` carry one row per segment and model.

### A full run

```
uv run stress run --inputs inputs/5a296ffe0e198705 --scenarios baseline,adverse --variant core
```

Runs need input set `57bf340df85d5a54` or later. Since 6 November 2026 the parameter set names each segment's models and matrix file (A42), and since 18 October 2026 the input contract carries `credit_status_date`. The engine blocks at R2 on older sets, and `stress rerun` of a run made on them blocks for the same reason. `57bf340df85d5a54` holds the data of `d62d0386f2c5256e` unchanged, and a run on it gives the same results.

1. The command prints the run ID, the status and two headline lines. Exit code 0 means the run is sealed SYNTHETIC. Exit code 1 means an engine fault: the folder is sealed with status BLOCKED and the code `INTERNAL_ERROR`, and the traceback is in `run.log`. Exit code 2 means it blocked: the folder is still sealed, with status BLOCKED, and the step, reason code and message are in `manifest.json` under `blocked`. A block before R1 has opened the run leaves no folder and also exits with 2: an unknown input set, a refused argument such as a variant name with a path separator, or a specification that cannot be read.
2. Open `runs/<run_id>/results/reports/stress_report.xlsx` for the results by portfolio, the run's scenarios side by side. Read `runs/<run_id>/run.log` for what each step did and how long it took. `summary.md` (or `uv run stress report --run runs/<run_id>`) gives the headline in text and lists every report the run wrote. It is written last, so a run that blocks in the report step has none.
3. Check `rejections.parquet`: it is empty for the committed input set. Any row is a rejected record with its reason code.
4. Run `uv run stress rerun --run runs/<run_id>` on the machine that made the run (C18). It must report "reproduced". Exit code 3 lists the outputs whose hash differs. A rerun of a run that blocked compares the step and code of the block as well: it reports "reproduced: blocked again at …" with exit code 0 when both are the same, and exit code 3 when the rerun stops elsewhere or does not stop.

### After changing the requirements or the parameter set

1. Requirements changed: run `uv run python -m foundation.transcribe`. Check the diff of `docs/spec/`, then have the `change-reviewer` agent and the owner approve it (GOV-03).
2. Parameter set, scenario library (`foundation/scenarios.yaml`) or generator changed: run `uv run python -m foundation.synth` on the machine that built the current input set. The hash depends on the operating system and the CPU's BLAS kernel, and a rebuild elsewhere can give a different book, not only different bytes (A36). The hash also depends on the pyarrow and pandas versions, which every Parquet file's footer names, so rebuild with the versions `uv.lock` pins. The rebuild writes a new `inputs/<hash>/` and never edits an old one. Update the `--inputs` path wherever it is used.
3. Put the new set's name in `CURRENT_INPUT_SET` in `tests/support.py`, the one place in `tests/` that names the current set, and run `uv run pytest`. The test `test_the_committed_set_is_what_the_generator_produces` fails until the new input set is in `inputs/` and `CURRENT_INPUT_SET` names it. It runs on Windows only and passes only under the kernel that built the set, so CI cannot catch a missing rebuild. On every system the tests check the set that `CURRENT_INPUT_SET` names against its manifest hashes, and its opening allowances against SYN-PAR-09.
4. Compare the old and new results with `uv run stress compare --base runs/<old> --new runs/<new>` (version-change control). It prints the impairment differences and keeps the full report in `runs/comparisons/<old>__<new>/`: `summary.md`, the differences in impairment, stage stocks and coverage, PD and LGD, and `comparison.json`, which ties them to both runs. Sealed runs are write-once, so the report sits beside them; `--out` chooses another folder outside them.
5. A new full input set needs a new small dataset too. Put its hash in `BOOKS["large"]` in `control_room/server.py`, run `uv run python control_room/small_set.py`, and put the hash that prints in `BOOKS["small"]`. Add the two replaced hashes to `RETIRED` in `control_room/test_small_set.py`, because old sets stay committed. Update both hashes and the sample's figures in A41 of [the assumptions](assumptions.md), the sample's hash in [Hosting on Heroku](#hosting-on-heroku), and both hashes and the figures in `README.md`. If a new run changes the memory peaks, update them in [Hosting on Heroku](#hosting-on-heroku) too. Then stage the new sets and run `uv run pytest control_room`: it fails until `BOOKS` and those documents name the new sets. The pre-commit hook and CI run it as well, so a commit of the new sets fails until then; the stop gate does not run it.

### Adding a scenario to the input set

A scenario that every run should be able to choose goes in `foundation/scenarios.yaml`: a lower-case identifier, a `label`, a `description`, and under `paths` every section 6.2 variable with every year, in that variable's units. `by_country` gives one country its own path for a variable. The generator (O4) refuses an entry that misses a variable, a year, a label or a description, or that gives a value that is not a finite number. Then rebuild as above, steps 2 to 5. The section 6.2 scenarios take only their label and description from that file. A scenario for one experiment needs no new input set: add it on the control room's page, or under `scenarios:` in a run specification, where it starts from an existing scenario (`inherits`) and changes only the values it names.

### Gates

- **Test gate:** when Claude Code stops after changing code, `.claude/hooks/test_gate.py` runs pytest, lint-imports and ruff (about four minutes), and blocks the stop until they pass. It does not run the control room's tests.
- **Pre-commit:** enable once per clone with `git config core.hooksPath tests/githooks`. It runs the same checks, then the control room's tests (`uv run pytest control_room`, about two minutes more), and refuses protected paths and run folders. When every staged file is on the hook's small-change list, it skips both test suites, checks traceability instead and takes seconds. CI still runs everything.
- **On every core:** each gate runs both suites with `-n auto` (pytest-xdist), one worker per core. On a six-core machine that takes the full suite from about 12 minutes to about 4, and the control room's from about 3.5 to 2. Each worker builds its own session fixtures, so the shared full-book run is made once per worker that needs it. Add `-n 0` to run one test at a time, for example to step through a test in a debugger.
- **Control room tests:** `uv run pytest` does not collect them, because they sit outside `tests/`. The pre-commit hook, `/improve`, `change-reviewer` and CI each run `uv run pytest control_room` as a step of its own. A change to the room alone is a small change: the pre-commit hook skips the tests and only CI would notice a failure, once its pull request is open. So run them yourself before committing it.
- **CI** runs on every pull request and on every push to `main`, and cancels a pull request's earlier run when a new push arrives. A push to another branch runs nothing until the branch has a pull request.
- **Traceability:** after changing a test marker, an ID named in code, an acceptance docstring, `docs/assumptions.md` or `docs/traceability/requirement-status.yaml`, run `uv run python -m tests.traceability` to regenerate [the matrix](traceability/traceability-matrix.md) and [the source register](source-register/source-register.md); a control test fails until they are current, and `--check` compares without writing.

### Draft preparation and replay

Use [the example commands](examples/README.md) to generate a synthetic analysis sidecar and
pass it with `--analysis`. R2 validates its schema/status/input-set binding and seals its exact
bytes. Omitted sections are reported as NOT_PROVIDED; explicitly supplied incomplete sections
block. So does a supplied section about a scenario the run does not hold: `plausibility` and
`climate` need `adverse`, and R2 blocks with `UNKNOWN_SCENARIO` when it is not in `--scenarios`.
`analysis_readiness.csv` records input approval, draft status, model status and remaining
bank/owner gates. An approval record is evidence, not a digital signature or a newly granted approval.

`--terminal-treatment z` is the default. `--terminal-treatment parameters` instead linearly
reverts transition probabilities and LGD from adverse 2029 to baseline 2029 over six years.
Baseline stays flat. End-2029 S1 uses the resulting 2030 PD and LGD, while the default retains
the existing product-loss-rate interpolation. Prepayment retains its Z convention. Compare
the two sealed runs to quantify the sensitivity; do not mix them into one reported scenario.

`--s2-treatment held`, `--horizon-runoff replaced` and `--lgd-path trough` are selectable readings
of the draft (C14–C16). The defaults stay the design's. A run with any of them carries a tag in its
run ID, for example `-core+held-`, and is named in its headline, `summary.md`, workbook, manifest and
`analysis_readiness.csv`. `--horizon-runoff replaced` works on bullet schedules only and blocks at R5
on the `annuity` and `linear` variants. Compare it with a default run; do not report it as the core run.

`stress report`, `compare` and `rerun` reject tampered sealed artifacts. Strict rerun first
checks source contents and Python/package versions, then reads the verified saved `data/`
snapshot, including the optional sidecar. It does not require the original input folder.
Hashes detect accidental alteration; manifests are not cryptographic attestations from an approver.

For the complete local CI gate, run `uv run python tests/ci_gate.py`. It checks O1 drift,
Ruff, import boundaries and all tests, and then runs the control room's tests, each suite on every core. CI runs the same
entry point, on Linux. Numerical approval
oracles remain open until supplied by the owner; passing automated checks does not close them.

## The software factory

How it works and how to use it: [docs/factory/README.md](factory/README.md). Every change reaches `main` through a pull request.

### Setting it up

1. Install the GitHub CLI from <https://cli.github.com>, run `gh auth login` (GitHub.com, HTTPS, browser) and restart VS Code. Check with `gh auth status`.
2. Allow merge commits only, and delete a branch when its pull request merges:

   ```
   gh api -X PATCH repos/at621/stresstest_simulation -F allow_merge_commit=true -F allow_squash_merge=false -F allow_rebase_merge=false -F delete_branch_on_merge=true
   ```

3. Protect `main`. Protection on a private repository needs a paid GitHub plan; `gh repo view --json visibility` shows which it is. Write this to a file, for example `protection.json`, outside the repository:

   ```json
   {
     "required_status_checks": {"strict": false, "checks": [{"context": "gate"}, {"context": "factory-review"}]},
     "enforce_admins": true,
     "required_pull_request_reviews": {"required_approving_review_count": 0},
     "restrictions": null,
     "allow_force_pushes": false,
     "allow_deletions": false
   }
   ```

   then `gh api -X PUT repos/at621/stresstest_simulation/branches/main/protection --input protection.json`. Check it with `gh api repos/at621/stresstest_simulation/branches/main/protection`: both checks are listed.
4. `/factory` creates its labels the first time it runs.

### Running it

- `/factory new <idea>` drafts an issue with you, asks what it cannot find, shows you the whole text and files it on GitHub only on your yes, then plans it at once. The drafts stay in `C:/tmp/factory/drafts/`.
- `/factory N` takes issue N one step further each time: the plan, then (after you add the label `build`) the build, the pull request and the review. `/factory N --auto` does all of it, merge included, when every check passes.
- `/factory pr N` reviews pull request N, posts the evidence and the Reviewer's short summary (verdict, risk, one line, a line per check, links to the reports) on the issue it closes or on the pull request, and sets its `factory-review` status, green only for APPROVE with `Did what was asked: yes` and, for a change to a page, `Visual check: passed`. A pull request from `/improve`, or a small change, goes through this.
- The work happens in `C:/tmp/factory/issue-N/`: `worktree/` on the branch `factory/issue-N`, and `context/` with what the agents read and the comments before they are posted. Your own checkout is not switched.
- A change to a page (the control room, or an HTML page under `docs/`) is screenshotted before the review, in light, dark and mobile views, with `uv run --script .claude/skills/factory/visual.py`; it needs Edge or Chrome. The screenshots stay in `C:/tmp/factory/issue-N/context/visual/`, and the colours and contrast it measured go into the evidence comment on the pull request ([docs/factory/README.md](factory/README.md#the-visual-check)).
- The labels `needs-owner` and `needs-human` stop the factory. Answer or fix on GitHub, remove the label, and run `/factory N` again.
- Several issues at once: open one Claude Code session per issue and run `/factory N` in each; build two or three at a time. When `main` has moved past a pull request's head, `/factory N` merges `main` into the branch and has it gated and reviewed again before it is merged. The label `merging` marks the issue being merged automatically, and the others wait; if a session stops while holding it, remove the label yourself. Issues whose results move are built one at a time. See [Many issues at once](factory/README.md#many-issues-at-once).
- After a merge the session removes the worktree. If sealed runs in it are read-only and block the removal, delete `C:/tmp/factory/issue-N/` yourself.

### When protection is in the way

A pull request that cannot get a review (the factory itself broken, for example) can be merged by turning admin enforcement off for a moment: `gh api -X DELETE repos/at621/stresstest_simulation/branches/main/protection/enforce_admins`, merge, then `gh api -X POST repos/at621/stresstest_simulation/branches/main/protection/enforce_admins`. Claude Code is denied the first command; you run it.

## Control room

`uv run python control_room/server.py` opens the page on this machine, on the small dataset. Add `--dataset large` for the full book, and see [its README](../control_room/README.md) for the page itself. Its tests are a suite of their own, `uv run pytest control_room -n auto`, which takes about two minutes. CI runs it on every pull request, and the pre-commit hook for every commit that is not a small change (see [Gates](#gates)); after a change to the room alone, run it yourself.

### Hosting on Heroku

Heroku hosts the control room as a web app. `Procfile` starts it. `.python-version` keeps it on Python 3.12, the version the lock file and the tests use. Heroku receives committed files only, so nothing git ignores, including `runs/`, reaches it.

1. Create the app.

   ```
   heroku create <app-name>
   ```

2. Deploy. A new app gets a Basic dyno, which is enough for the small dataset.

   ```
   git push heroku <branch>:main
   ```

3. Open `https://<app-name>.herokuapp.com`. Start a run, and check that its headline matches a local run of `inputs/d86a3b43d8c3bda3`.

**No sign-in.** Anyone with the address can use the page: start runs, add files, approve input sets and read results.

**The hosted dataset.** Heroku deploys every committed input set, and the same setting as on this machine chooses the book, so the app starts on `small`, `inputs/d86a3b43d8c3bda3`. It stays there unless the app has a `DATASET` config var. To change it, resize the dyno first if you are going to `large`, then set the var:

```
heroku ps:type performance-m
heroku config:set DATASET=large
```

Setting or removing the var restarts the app, which clears its files. `heroku config:unset DATASET` goes back to `small`, and `heroku ps:type basic` then goes back to the smaller dyno. A value that is neither `small` nor `large` stops the server at start, and the log says why.

The small dataset holds a tenth of the facilities in each portfolio and opening stage of the full book. `uv run python control_room/small_set.py` rebuilds it, and A41 in [the assumptions](assumptions.md) records how close it comes. It cannot meet the requirements' exact targets.

**Dyno size.** Measured on Linux on 1 November 2026, the page and the engine together peak at about 0.55 GB on `small` and 1.7 GB on `large`, in a run with two scenarios. More scenarios need more, and the page starts every scenario of the Scenarios file in the run, five today. The engine alone peaks at 271 MB with two and 482 MB with five on `small`, and at 1,189 MB and 2,623 MB on `large` (Windows, 7 November 2026). Adding that increase to the Linux figures gives about 0.75 GB and 3.1 GB for five scenarios; these are estimates, not measured on Heroku. Going over quota logs an R14 warning and may slow the run. Heroku stops the dyno only at the limit in the third column.

| Dyno | Memory quota | Stopped at | `small` | `large` |
|---|---:|---:|---|---|
| eco, basic, standard-1x | 0.5 GB | 1 GB | Fits, over quota; with five scenarios further over, near 0.75 GB | Is stopped partway |
| standard-2x | 1 GB | 2 GB | Fits | Is over quota and close to being stopped; with five scenarios, is stopped partway |
| performance-m | 2.5 GB | 5 GB | Fits | Fits; with five scenarios, over quota but not stopped |

**What does not last.** Heroku clears the app's files at every deploy, config change and restart, and at least once a day. A restart also stops any run in progress. These all go with the files:

- runs and their folders, so a rerun works only until the next restart;
- input sets packaged on the page, and sign-offs made there;
- setups saved on the page, and files added there.

Both datasets come back with each restart. To keep a result, download the workbook from the outcomes step. Heroku is not the retention store for approved runs (OPS-03).

**Synthetic data only.** Files added on a hosted page leave this machine for Heroku, and anyone with the address can see them, so never add bank data there. Added files are one list for everyone on the page.

**Upload size.** A hosted page takes an added table of up to 64 MiB and an added YAML file of up to 4 MiB, and refuses a larger one unread. On this machine the limit stays at 8 GiB.

**Why the `Procfile` sets `PYTHONPATH`.** Heroku builds the app in a temporary folder, and the installed project can keep pointing there. `PYTHONPATH` makes the server and the engine import the deployed source, and it lets a run fingerprint that source. A dyno has no `.git`, so a run's code version reads `0.1.0+unknown+source.<hash>`.
