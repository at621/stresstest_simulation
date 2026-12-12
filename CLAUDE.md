# Stress engine (EBA 2027 preparation)

A deterministic credit stress-test engine. It projects stage migration, PD, LGD, EAD and provisions for a synthetic €11bn EUR, amortised-cost book over 2027–2029, in a baseline and an adverse scenario.

v1 is complete and working. The work now is improving it, not building it: every change starts from a working, tested engine and must leave it that way.

## Where to look

| For | Read |
|---|---|
| How the engine works | `docs/stress-engine-code-flow.html`, the design |
| What the engine must do, and the acceptance cases | `docs/spec/EBA_2027_Credit_Portfolio_Stress_Test_Requirements.md` |
| Code and repository rules; open items awaiting the owner | `docs/architecture.md` (§2 and §6) |
| Assumptions taken and conflicts between documents | `docs/assumptions.md` |
| Running, rerunning and rebuilding inputs | `docs/runbook.md` |
| Each requirement's status, tests and code; the source register | `docs/traceability/traceability-matrix.md`, `docs/source-register/source-register.md`; regenerate with `uv run python -m tests.traceability` |
| Rules for one step | the `CLAUDE.md` in that step's folder, where there is one |
| Items to fix or settle in the future, each with its open decisions and steps | `TODO.md` at the root |
| The software factory: a GitHub issue planned, built and reviewed by agents on different models | `docs/factory/README.md` and `.claude/skills/factory/SKILL.md` |

The design leads. If another document disagrees with it, follow the design and tell the user about the conflict so it can be resolved.

## How to work

- Do each improvement on its own branch, never directly on `main`. Commit to that branch without asking. Every change reaches `main` through a pull request with a green `gate` and a `factory-review` status; branch protection on GitHub enforces this once the user has set it (`docs/runbook.md`, "The software factory"). It merges only when the user explicitly permits it, or when they chose automatic approvals for that issue at the start (`/factory N --auto`, or "Automatic" in the issue form).
- `/factory new <idea>` drafts a GitHub issue with the user and files it on their yes. A change filed as a GitHub issue goes through `/factory N`: the `planner`, `builder` and `change-reviewer` agents, the `builder` on a model of its own so that no model reviews code it wrote, and every report posted on GitHub. The label `build` on the issue, or automatic approvals chosen at the start, is the user's approval of the plan's scope and of the full test suite for it.
- Sort every change first, and say which kind it is in one line. If it could be either, ask in one line.
  - **Small:** it touches only `control_room/`, `docs/` (not `docs/spec/`), `README.md`, `TODO.md`, `CLAUDE.md` or `Procfile`, changes no result, and adds no new statement about what the engine does. Examples: page wording or layout, a button, a document. Make it, run `uv run pytest control_room` if the room changed, look at the page if it changed, and commit. It needs no `/improve` and no full run, and the pre-commit gate skips the full test suite. Push it and open a pull request; `/factory pr N` gives it the light review and the status `main` requires.
  - **Major:** everything else, including the engine, the one-off steps, input data, a new capability, or text that says what the engine does or accepts. Give the user the scope in one line and wait for their approval before building. Then use `/improve`: tests first, then the gate, then a full run compared against the last one, then review by `change-reviewer`. Test any claims about the engine yourself before review.
- The full test suite runs only with the user's permission: as part of a major change they approved, or when they ask for it. If any other commit would trigger it in the pre-commit gate, ask first.
- Keep to the code rules in `docs/architecture.md` §2. A change that alters results must say so, with `stress compare` output; a change that is not meant to alter results must reproduce them.
- Record any new assumption, or conflict with the design, in `docs/assumptions.md`. When behaviour or commands change, update `README.md` and `docs/runbook.md` to match. A change that departs from the design needs the user's agreement first, and the design is updated with it.
- Keep `README.md` for durable project information, capabilities, setup and usage. Never put temporary implementation status, progress updates, pending owner approvals/sign-offs, open-action lists or delivery tracking there. Record those in `TODO.md`, `docs/architecture.md` §6 or the relevant review/implementation document under `docs/`.
- When something is unclear or a tool call is blocked, ask instead of guessing or working around it.
- Never add a folder at the repository root without the user's permission. This includes folders a tool creates as a side effect, such as a test or cache folder: ask first, or configure the tool to write inside an existing folder.
- Keep each document together with everything that belongs to it in its own folder under `docs/`. The technical implementation document lives in `docs/technical-implementation/`: its markdown source, the PDF made from it, `images/` and `figure-sources/` all stay in that folder, and nothing of it goes anywhere else.

## Layout

- `foundation/`: the one-off steps O1–O4. They build the spec data and the synthetic input set once, and their only products are files.
- `src/stress/`: the engine. One package per run step R1–R11, plus `contracts/` for the tables the steps share, `models/` for each segment's PD, LGD and prepayment models (one module per portfolio, coefficients inside each function), and `cli.py`, which wires the steps.
- `tests/`: `unit/`, `acceptance/` (one test per AT) and `controls/`.
- `notebooks/`: Jupyter notebooks that start runs through `stress.cli` and read sealed runs back; shared helpers in `nbtools.py`. See `notebooks/README.md`.
- `control_room/`: the page that takes a run through four steps, with its own tests. It stays outside `src/`, because everything there changes the engine's code identity. See `control_room/README.md`.
- `docs/spec/`, `inputs/<hash>/`, `runs/<run_id>/`: written only by code; see below.

## Protected folders

| Path | Rule |
|---|---|
| `archive/` | Never read, list, search, write or reference it, and never run a tool against it. If something you need seems to be there, ask. |
| `inputs/bank/` | Never read it. |
| `docs/spec/`, `inputs/<hash>/`, `runs/<run_id>/` | Never edit by hand. Only the one-off steps (O1–O4) and the run (R1–R11) write them. |

`.claude/settings.json` and `.claude/hooks/guard_paths.py` enforce these rules.

## Commands

After `uv sync`:

- `uv run pytest -n auto`: all tests, one worker per core, as every gate runs them; add `-m at` for acceptance cases only. Without `-n auto` they run one at a time, about three times slower
- `uv run lint-imports --cache-dir tests/.import_linter_cache`: import rules; the option keeps its cache out of the root
- `uv run ruff check`: lint
- `uv run stress run --inputs inputs/<hash> --scenarios baseline,adverse --variant core`: a full run (current input set `5a296ffe0e198705`); `stress report`, `stress rerun` and `stress compare` read sealed runs
- `uv run python -m foundation.transcribe` (O1) and `uv run python -m foundation.synth` (O2–O4): rebuild the one-off material
- `/factory N`, `/factory N --auto`, `/factory new <idea>`, `/factory pr N`: take issue N through the software factory, with approvals automatic, or draft and file a new issue with you and take it through, or review pull request N only; needs the GitHub CLI (`gh auth login`)
- `uv run python control_room/server.py`: the control room, on the small dataset unless given `--dataset large` or `DATASET=large`; `uv run pytest control_room`: its tests, which `uv run pytest` does not run
