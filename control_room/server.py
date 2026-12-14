"""Control room: one page that takes a run through four steps.

    uv run python control_room/server.py      # serves and opens http://127.0.0.1:8770

1. Files and settings: the six files the run needs, each one replaceable by hand, the run settings,
   and the engine's own check of all of it (R1 to R4, calculating nothing). The rating transitions,
   one file per segment, come with the saved set.
2. Review the files: each file's contents, each segment's models and settings, and the changes.
3. Run: what will run, Start, and the engine's progress.
4. Outcomes: the sealed run's figures, its reproduction and a comparison.

The page opens on the small or the large dataset, as --dataset or the DATASET environment variable says.

Every action is an engine or one-off command: `stress run`, `stress rerun`, `foundation.synth package`,
`foundation.synth approve`. Files added on the page wait in a temporary folder until the files are
packaged as inputs/<hash>/, so the input folders stay written by the one-off step alone. A setup a
flag cannot say is written as a specification YAML under this folder's specifications/ when its run
starts, and runs with --specification. This server listens on the loopback address and answers only
its own page. Given another --host it is a public site with no sign-in: it answers only over https,
from its own site, and takes added files up to a fixed size only.
"""

import argparse
import csv
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pandas as pd
import pyarrow.parquet as pq
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "notebooks"))  # nbtools

import guide
import preflight
import quality

import nbtools as nb
from stress.cli import EXIT_BLOCKED, EXIT_ERROR, EXIT_NOT_REPRODUCED, EXIT_OK, STEPS
from stress.contracts.errors import BlockingError
from stress.contracts.inputs import DATASETS, MATRIX_DIR, PARAMETER_SET, TABLE_DATASETS, TTC_MATRIX
from stress.contracts.run import (
    COMPARISONS_DIR,
    HORIZON_RUNOFFS,
    LGD_PATHS,
    REPORTS_DIR,
    RESULTS_DIR,
    RUN_LOG,
    RUN_MANIFEST,
    S2_TREATMENTS,
    RunConfig,
)
from stress.contracts.specification import RUN_FIELDS, TOP_FIELDS
from stress.lineage import check_replay_environment, read_manifest

HOST = "127.0.0.1"
PORT = 8770
HERE = Path(__file__).resolve().parent
ROOT = nb.ROOT
PAGE = HERE / "index.html"
SPECS = HERE / "specifications"  # the room's own setups, saved as the engine reads them
BOOKS = {"small": "d86a3b43d8c3bda3", "large": "5a296ffe0e198705"}  # docs/assumptions.md A41
DATASET = "small"  # the book the page opens on, unless --dataset or the DATASET environment variable says otherwise
PAGE_POLICY = ("default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; "
               "script-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'")
# Never listed, read or written here: the protected folders and tool caches.
CLOSED = {"archive", ".git", ".venv", "__pycache__", "node_modules", ".ruff_cache", ".pytest_cache", ".hypothesis"}
CLOSED_PATHS = (Path("inputs/bank"),)
RUN_FILES = {
    "report": (Path(RESULTS_DIR, REPORTS_DIR, "stress_report.xlsx"),
               "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    "summary": (Path(RESULTS_DIR, REPORTS_DIR, "summary.md"), "text/plain; charset=utf-8"),
    "log": (Path(RUN_LOG), "text/plain; charset=utf-8"),
}

REQUIRED_SCENARIO = "baseline"  # adverse reverts toward it; R4 blocks a run without it
# What `stress run` runs when nothing says otherwise (cli.cmd_run). A setup that is silent runs these.
ENGINE_SCENARIOS = ("baseline", "adverse")
ENGINE_VARIANT = "core"
READINGS = (  # the choices the draft leaves open; each default is the design's, docs/assumptions.md C14 to C16
    {"field": "terminal_treatment", "flag": "--terminal-treatment", "label": "After 2029",
     "help": "How the stress fades once the scenario years end.",
     "default": "z", "choices": {"z": "The macro index Z returns to baseline",
                                 "parameters": "PD and LGD return to baseline over six years"}},
    {"field": "s2_treatment", "flag": "--s2-treatment", "label": "Stage 2 provisions",
     "help": "What happens to a Stage 2 provision after the year it is booked.",
     "default": S2_TREATMENTS[0],
     "choices": dict(zip(S2_TREATMENTS, ("Recalculated each year-end", "Held once booked")))},
    {"field": "horizon_runoff", "flag": "--horizon-runoff", "label": "Repayments inside 2027 to 2029",
     "help": "Whether loans run off during the projection years when lifetime losses are valued.",
     "default": HORIZON_RUNOFFS[0], "bullet_only": HORIZON_RUNOFFS[1],
     "choices": dict(zip(HORIZON_RUNOFFS, ("Contractual maturity and prepayment apply",
                                           "Every facility stays alive, no prepayment")))},
    {"field": "lgd_path", "flag": "--lgd-path", "label": "LGD on property-secured loans",
     "help": "Which Z sets the LGD of an adverse default year.",
     "default": LGD_PATHS[0], "choices": dict(zip(LGD_PATHS, ("Z of the default year", "Worst Z of the path")))},
)
SPEC_OF = {spec.name: spec for spec in DATASETS}

HEADLINE = re.compile(r"(\S+): cumulative charge \S+ EUR (-?[\d,.]+)m")  # a net release is a negative charge
STEP_LINE = re.compile(r"stress\.(R\d+)\s+(.*)")
OPENED_LINE = re.compile(r"stress\.R1\s+run (\S+) opened in ")  # R1 names the run folder as soon as it exists
RUN_LINE = re.compile(r"(?:re)?run (\S+): [A-Z_]+$")
PACKAGED_LINE = re.compile(r"input set (?:.*/)?([0-9a-f]{16})$")
OUTCOME_LINE = re.compile(r"blocked at .*|reproduced: .*|NOT reproduced.*|input set .*|approved .*")
# A block as the engine prints it: of a sealed run, or of a run that never got a folder. The page shows the words.
BLOCKED_LINE = re.compile(r"(?:blocked at [^:]+:|stress\s+\[[^\]]+\]) [A-Z][A-Z0-9_]*: (.*)")
RUN_ROUTE = re.compile(r"/api/runs/([^/]+)(?:/(report|summary|log))?")
INPUT_ROUTE = re.compile(r"/api/inputs/([^/]+)(?:/(preview|matrix))?")
RECORDS_ROUTE = re.compile(r"/api/records(\.csv)?")
FILE_ROUTE = re.compile(r"/api/files/([a-z_]+)")
RUN_NAME = re.compile(r"\d{8}T\d{4}Z-[\w+.-]+")
SETUP_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")  # one file name, no path in it
APPROVER = re.compile(r"[\w][\w .@'-]{0,63}")
INPUT_FOLDER = re.compile(r"inputs/[0-9a-f]{16}")
BODY_LIMIT = 256 * 1024
FILE_LIMIT = 8 * 1024 ** 3  # one added file; a local copy, so the limit only guards against a mistake
# Hosted, anyone with the address can add a file, and the dyno holds it in memory to check it.
HOSTED_TABLE_LIMIT = 64 * 1024 ** 2
HOSTED_YAML_LIMIT = 4 * 1024 ** 2
CHUNK = 1024 * 1024
LOG_TAIL = 14
# Ctrl+C reaches every process of a console. The engine gets its own group, so that stopping this
# server cannot leave a run folder unsealed.
DETACHED = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
            else {"start_new_session": True})


@lru_cache(maxsize=64)
def _parsed_yaml(path: Path, stamp: int):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def read_yaml(path: Path):
    return _parsed_yaml(path, path.stat().st_mtime_ns)


def from_root(path: Path) -> str:
    return (path.relative_to(ROOT) if path.is_relative_to(ROOT) else path).as_posix()


def relative_to_folder(target: Path, folder: Path) -> str:
    """A path as a specification in `folder` must state it: relative, with .. where needed."""
    return Path(os.path.relpath(target, folder)).as_posix()


def closed(path: Path) -> bool:
    """A folder this room never lists, reads or writes."""
    relative = path.relative_to(ROOT) if path.is_relative_to(ROOT) else None
    if relative is None:
        return False
    return bool(CLOSED & set(relative.parts)) or any(relative.is_relative_to(p) for p in CLOSED_PATHS)


def _temp_paths() -> re.Pattern:
    """The system's temporary folder, and a folder of this room inside it, as a message can write
    either: with either slash, and doubled where the message quotes the path."""
    slash = r"[\\/]+"
    forms = set()
    for root in {tempfile.gettempdir(), str(Path(tempfile.gettempdir()).resolve())}:
        parts = [part.strip("\\/") for part in Path(root).parts]
        lead = "" if parts[0] else slash  # a POSIX path starts at the root, a Windows one at its drive
        forms.add(lead + slash.join(re.escape(part) for part in parts if part))
    return re.compile(rf"(?<![\w.\\/-])(?:{'|'.join(sorted(forms))})(?:{slash}stress-[\w-]+)?", re.IGNORECASE)


TEMP_PATHS = _temp_paths()


def without_temp_paths(value):
    """An answer on its way to the browser, with no temporary folder of this machine in any text of
    it. Added files, sanity checks and packaging all work in one, and their messages name it."""
    if isinstance(value, str):
        return TEMP_PATHS.sub("(temporary folder)", value)
    if isinstance(value, dict):
        return {key: without_temp_paths(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [without_temp_paths(item) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return without_temp_paths(str(value))  # anything else goes out as its text


def csv_cell(value) -> str:
    """A cell of a CSV a spreadsheet may open: text that starts like a formula is kept as text."""
    if value is None:
        return ""
    text = str(value)
    return "'" + text if isinstance(value, str) and text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def records_csv(held: dict, one: bool) -> bytes:
    """Records as a CSV with a header row. One line's records come with its own columns; all of them
    come with the reason, the file and the problem, and the columns' values together in one cell."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    if one:
        (item,) = held.values()
        writer.writerow(["record_id", "row_in_file", *[csv_cell(c) for c in item["line"]["columns"]]])
        for entry in item["entries"]:
            writer.writerow([csv_cell(entry["id"]), entry["row"], *[csv_cell(v) for v in entry["values"]]])
    else:
        writer.writerow(["reason", "file", "problem", "record_id", "row_in_file", "values"])
        for item in held.values():
            line = item["line"]
            problem = line["detail"] or line["code"].replace("_", " ").lower()
            for entry in item["entries"]:
                shown = "; ".join(f"{c}={'' if v is None else v}" for c, v in zip(line["columns"], entry["values"], strict=True))
                writer.writerow([line["code"], line["file"], csv_cell(problem), csv_cell(entry["id"]), entry["row"], csv_cell(shown)])
    return out.getvalue().encode("utf-8")


def file_limit(name: str, hosted: bool) -> int:
    """The largest file a row takes, in bytes."""
    if not hosted:
        return FILE_LIMIT
    return HOSTED_TABLE_LIMIT if SPEC_OF.get(name) in TABLE_DATASETS else HOSTED_YAML_LIMIT


# --- what is available ---------------------------------------------------------------------------

def contract_gaps(folder: Path) -> list[str]:
    """Columns and sections the input contract needs and this set lacks: R2 would block on each of
    them. A parameter set from before each segment named its models has no portfolios section."""
    gaps = []
    for spec in TABLE_DATASETS:
        present = pq.read_schema(folder / spec.filename).names
        gaps += [f"{spec.name}.{name}" for name in spec.column_names if name not in present]
    if not isinstance(read_yaml(folder / PARAMETER_SET.filename).get("portfolios"), dict):
        return [*gaps, f"{PARAMETER_SET.name}.portfolios"]
    for path in sorted(set(preflight.matrix_files(folder).values())):
        present = pq.read_schema(folder / path).names
        gaps += [f"{TTC_MATRIX.name}.{name}" for name in TTC_MATRIX.column_names if name not in present]
    return gaps


def why_unusable(gaps: list[str]) -> str:
    """In words: what stops today's engine reading an input set."""
    if any(gap.startswith("unreadable") for gap in gaps):
        return "It could not be read."
    by_table: dict[str, list[str]] = {}
    for gap in gaps:
        table, column = gap.split(".", 1)
        by_table.setdefault(table, []).append(column)
    parts = [f"{preflight.FILE_GUIDE[table][0]} file has no {preflight.listed(columns)} "
             f"{'section' if table == PARAMETER_SET.name else 'column'}{'s' if len(columns) > 1 else ''}"
             for table, columns in by_table.items()]
    return f"The {' and the '.join(parts)}, which the engine needs."


def _text(value) -> str:
    """An id or a label as the page lists it. A file can put anything there: a number that is none
    (.nan) has no JSON form, and an alias can stand for a whole tree."""
    if not isinstance(value, str):
        raise TypeError(f"an id or a label is {type(value).__name__}, not text")
    return value


def input_inventory() -> list[dict]:
    """Every input set with what it holds and whether today's engine can read it."""
    rows = [{key: preflight.plain(value) for key, value in row.items()}
            for row in nb.input_sets().to_dict("records")]
    for row in rows:
        folder = nb.INPUTS_DIR / row["inputs"].split("/")[1]
        manifest = folder / "manifest.json"
        row["saved_at"] = datetime.fromtimestamp(manifest.stat().st_mtime).isoformat(timespec="minutes")
        try:
            totals = json.loads(manifest.read_text(encoding="utf-8"))["control_totals"]
            cells = totals["by_portfolio_stage"].values()
            parameters = read_yaml(folder / "parameter_set.yaml")
            gaps = contract_gaps(folder)
            held = {
                "facilities": sum(c["count"] for c in cells), "gca": sum(c["gca"] for c in cells) / nb.MILLION,
                "gaps": gaps, "runnable": not gaps, "why_not": why_unusable(gaps) if gaps else None,
                "scenarios": [{"id": _text(s["id"]), "label": _text(s["label"])}
                              for s in read_yaml(folder / "scenarios.yaml")["scenarios"]],
                "variants": [{"id": _text(name), "label": _text(spec["label"]),
                              "bullet": set(spec["repayment_profile"].values()) == {"bullet"}}
                             for name, spec in parameters["variants"].items()]}
            json.dumps(held, allow_nan=False)  # the state every visitor loads carries this line
            row.update(held)
        except (OSError, KeyError, TypeError, ValueError, AttributeError, yaml.YAMLError) as exc:
            # One unreadable set must not hide the others, or take the page down: it is listed, and
            # it cannot be chosen.
            row.update(facilities=None, gca=None, gaps=[f"unreadable: {exc}"], runnable=False,
                       why_not=why_unusable(["unreadable"]), scenarios=[], variants=[])
    return rows


def check_dataset(dataset: str) -> None:
    """A wrong setting stops the server: a page quietly open on the other book would pass for the chosen one."""
    if dataset not in BOOKS:
        raise Refused(f"the dataset is {' or '.join(BOOKS)}, not {dataset!r}")
    folder = nb.INPUTS_DIR / BOOKS[dataset]
    try:
        preflight.base_of(folder)
        gaps = contract_gaps(folder)
    except (OSError, KeyError, TypeError, ValueError, AttributeError, yaml.YAMLError) as exc:
        gaps = [f"{type(exc).__name__}: {exc}"]
    if gaps:
        raise Refused(f"the {dataset} dataset, inputs/{folder.name}, is missing or the engine cannot read it: {gaps[0]}")


# --- reading runs --------------------------------------------------------------------------------

def _money(value) -> float | None:
    return None if pd.isna(value) else float(value) / nb.MILLION


def _share(numerator: float, denominator: float) -> float | None:
    return float(numerator / denominator) if denominator else None  # no base is no rate, not zero


def scenario_order(names) -> list[str]:
    """As the report's headline: baseline first, then by name."""
    return sorted(set(names), key=lambda s: (s != REQUIRED_SCENARIO, s))


def _listed(path: Path) -> dict:
    """One line of the run history, from the manifest as written; opening a run verifies it."""
    manifest = path / RUN_MANIFEST
    if not manifest.is_file():
        return {"run_id": path.name, "status": "UNSEALED"}
    m = json.loads(manifest.read_text(encoding="utf-8"))
    headline = dict(row.groups() for row in map(HEADLINE.match, m.get("summary", {}).get("headline", [])) if row)
    config = m["config"]
    spec = m.get("specification") or {}  # the setup's own version survives the sealed copy's file name
    return {"run_id": m["run_id"], "status": m["status"], "variant": config["variant"],
            "selected": nb._selected(config), "scenarios": config["scenarios"],
            "balance_sheet": config.get("balance_sheet", "static"),
            "specification": (spec.get("version") or Path(config["specification"]).stem) if config.get("specification") else None,
            "analysis": bool(config.get("analysis")), "input_set": m["input_set_hash"][:16],
            "code_version": m["code_version"], "created_at": m["created_at"], "sealed_at": m.get("sealed_at"),
            "blocked": m.get("blocked"), "headline": headline}


def list_runs(runs_dir: Path) -> list[dict]:
    """Every run folder, newest first."""
    if not runs_dir.is_dir():
        return []
    folders = (p for p in runs_dir.iterdir() if p.is_dir() and p.name != COMPARISONS_DIR)
    return [_listed(path) for path in sorted(folders, key=lambda p: p.name, reverse=True)]


def replay_state(manifest: dict) -> dict:
    """Would `stress rerun` accept this run here? The engine's own check answers."""
    try:
        check_replay_environment(manifest)
    except BlockingError as exc:
        return {"possible": False, "code": str(exc.code), "reason": exc.message}
    return {"possible": True}


def results_of(run: nb.Run) -> dict:
    """The summary figures, built as R10 builds its headline so that the two always agree."""
    impairment = run.report("impairment")
    stages = run.report("impairment_by_stage")
    migration = run.report("stage_migration")
    total = impairment[impairment["portfolio"] == "Total"]
    scenarios = scenario_order(total["scenario"])
    years = sorted(int(y) for y in total["year"].unique())
    first, last = years[0], years[-1]
    by_year, by_stage, kpis = {}, {}, {}
    for name in scenarios:
        path = total[total["scenario"] == name].sort_values("year")
        by_year[name] = [{"year": int(r.year), "opening": _money(r.opening_on + r.opening_off),
                          "charge": _money(r.charge_total), "closing": _money(r.closing_on + r.closing_off),
                          "cumulative": _money(r.cumulative_charge)} for r in path.itertuples()]
        part = stages[stages["scenario"] == name]
        by_stage[name] = []
        for year, cells in part.groupby("year"):
            row = {"year": int(year), "gca": _money(cells["gca"].sum()), "coverage": {}, "stock": {}}
            for stage, cell in cells.groupby("stage"):
                row["stock"][int(stage)] = _money(cell["gca"].sum())
                row["coverage"][int(stage)] = _share(cell["coverage_numerator"].sum(), cell["coverage_denominator"].sum())
            row["coverage"]["all"] = _share(cells["coverage_numerator"].sum(), cells["coverage_denominator"].sum())
            by_stage[name].append(row)
        moved = migration[(migration["scenario"] == name) & (migration["year"] == last)]
        kpis[name] = {"cumulative": by_year[name][-1]["cumulative"], "first_year": by_year[name][0]["charge"],
                      "closing": by_year[name][-1]["closing"], "s3_gca": _money(moved["closing_S3"].sum()),
                      "opening_gca": by_stage[name][0]["gca"], "closing_gca": by_stage[name][-1]["gca"],
                      "coverage": by_stage[name][-1]["coverage"]["all"]}
    names = preflight.portfolio_names()
    portfolios = []
    for portfolio, rows in impairment[impairment["portfolio"] != "Total"].groupby("portfolio"):
        held = stages[stages["portfolio"] == portfolio]
        values = {}
        for name in scenarios:
            final = rows[(rows["scenario"] == name) & (rows["year"] == last)].iloc[0]
            cells = held[(held["scenario"] == name) & (held["year"] == last)]
            values[name] = {"cumulative": _money(final["cumulative_charge"]),
                            "closing": _money(final["closing_on"] + final["closing_off"]),
                            "gca": _money(cells["gca"].sum()),
                            "coverage": _share(cells["coverage_numerator"].sum(), cells["coverage_denominator"].sum())}
        opening = held[held["year"] == held["year"].min()]
        portfolios.append({"portfolio": portfolio, "name": names.get(portfolio, ""), "values": values,
                           "opening_gca": _money(opening[opening["scenario"] == scenarios[0]]["gca"].sum())})
    return {"scenarios": scenarios, "years": years, "first": first, "last": last, "impairment": by_year,
            "stages": by_stage, "kpis": kpis, "portfolios": portfolios}


def run_view(path: Path) -> dict:
    """One sealed run for the page. nb.Run verifies its hashes first, as report and compare do."""
    run = nb.Run(path)
    m = run.manifest
    view = {
        **_listed(path), "label": m["label"], "mode": m["mode"],
        "parameter_set": m.get("parameter_set", {}), "digest": m["outputs_digest"][:16], "verified": True,
        "rejections": m.get("rejections"), "headline_lines": m.get("summary", {}).get("headline", []),
        "replay": replay_state(m), "outputs": len(m["outputs"]),
        "files": {key: (run.path / relative).is_file() for key, (relative, _) in RUN_FILES.items()},
        "results": None, "unreadable": None,
    }
    if not run.blocked:
        try:
            view["results"] = results_of(run)
        except (OSError, KeyError, IndexError) as exc:
            view["unreadable"] = f"this run's reports have an older shape: {exc}"
    return view


# --- the setup ------------------------------------------------------------------------------------

class Refused(ValueError):
    """A request asks for something the page does not offer."""


def _one_of(value, allowed, what: str):
    if value not in allowed:
        raise Refused(f"{what} {value!r} is not on offer")
    return value


def checked_yaml(value) -> Path:
    """A YAML file of the repository, outside the closed folders."""
    if not isinstance(value, str) or not value:
        raise Refused("name a YAML file")
    path = (ROOT / value).resolve()
    if not path.is_relative_to(ROOT) or closed(path) or path.suffix != ".yaml" or not path.is_file():
        raise Refused(f"{value!r} is not a YAML file this room opens")
    return path


def checked_document(form: dict, inputs: list[dict]) -> dict:
    """The setup a request carries, with its shape and its paths checked here. Its contents are the
    engine's to judge: the dry run reads it as R2 would."""
    doc = form.get("document")
    if not isinstance(doc, dict) or not isinstance(doc.get("run"), dict):
        raise Refused("send a setup with a run section")
    if set(doc) - TOP_FIELDS:
        raise Refused(f"unknown sections {sorted(set(doc) - TOP_FIELDS)}")
    run = doc["run"]
    if set(run) - RUN_FIELDS:
        raise Refused(f"unknown run settings {sorted(set(run) - RUN_FIELDS)}")
    listed = {row["inputs"]: row for row in inputs}
    folder = run.get("inputs")
    if not isinstance(folder, str) or not INPUT_FOLDER.fullmatch(folder) or folder not in listed:
        raise Refused(f"input set {folder!r} is not on offer")
    # The variant names the run folder before the engine has judged anything, so on every path, with
    # flags or with a specification, it is one the input set holds. A set that cannot be read offers
    # the engine's default alone, so that the sanity checks still say what is wrong with it.
    variants = {v["id"] for v in listed[folder]["variants"]} or {ENGINE_VARIANT}
    variant = run.get("variant") or ENGINE_VARIANT
    if not isinstance(variant, str) or variant not in variants:
        raise Refused(f"variant {variant!r} is not on offer")
    if run.get("analysis"):
        checked_yaml(run["analysis"])
    for name in ("scenarios", "segments", "terminal_policies", "balance_sheet", "reporting"):
        if name in doc and not isinstance(doc[name], dict):
            raise Refused(f"{name} must be a mapping")
    for name in ("assignments", "additional_values"):
        if name in doc and not isinstance(doc[name], list):
            raise Refused(f"{name} must be a list")
    return doc


def run_arguments(doc: dict, inputs: list[dict]) -> list[str]:
    """The `stress run` flags of a plain setup. Only what the page offers gets through, so no text
    from the browser reaches the command line."""
    run = doc["run"]
    usable = {row["inputs"]: row for row in inputs if row["runnable"]}
    chosen = usable[_one_of(run.get("inputs"), usable, "input set")]
    variants = {v["id"]: v for v in chosen["variants"]}
    variant = _one_of(run.get("variant") or ENGINE_VARIANT, variants, "variant")
    known = [s["id"] for s in chosen["scenarios"]]
    scenarios = run.get("scenarios") or []
    if not isinstance(scenarios, list) or not scenarios:
        raise Refused("choose at least one scenario")
    for name in scenarios:
        _one_of(name, known, "scenario")
    if REQUIRED_SCENARIO not in scenarios:
        raise Refused(f"a run needs {REQUIRED_SCENARIO}: R4 blocks without it")
    args = ["run", "--inputs", chosen["inputs"], "--scenarios",
            ",".join(name for name in known if name in scenarios), "--variant", variant]
    for reading in READINGS:
        value = run.get(reading["field"]) or reading["default"]
        _one_of(value, reading["choices"], reading["label"])
        if value == reading.get("bullet_only") and not variants[variant]["bullet"]:
            raise Refused(f"{value} works on bullet schedules only: R5 blocks on {variant}")
        if value != reading["default"]:
            args += [reading["flag"], value]
    if run.get("analysis"):
        args += ["--analysis", from_root(checked_yaml(run["analysis"]))]
    return args


def run_config(doc: dict) -> RunConfig:
    """A plain setup as cli.cmd_run would build it, with absolute paths so that a dry run does not
    depend on where the server was started."""
    run = doc["run"]
    readings = {r["field"]: run.get(r["field"]) or r["default"] for r in READINGS}
    return RunConfig(inputs=str(ROOT / run["inputs"]), scenarios=tuple(run.get("scenarios") or []),
                     variant=run.get("variant") or ENGINE_VARIANT, balance_sheet=run.get("balance_sheet") or "static",
                     analysis=str(ROOT / run["analysis"]) if run.get("analysis") else None, **readings)


def specification_config(path: Path) -> RunConfig:
    """A run from a specification file as cli.cmd_run builds it: wherever the file is silent, the
    engine's own defaults, so that a sanity check judges the run that Start would start."""
    return RunConfig(inputs="", scenarios=ENGINE_SCENARIOS, variant=ENGINE_VARIANT, specification=str(path))


def specification_text(doc: dict, folder: Path | None) -> str:
    """The YAML of a setup as a file in `folder` must state it: its paths relative to that folder.
    With no folder the paths are absolute, for a file that may sit on another drive than the
    repository, as a sanity check's temporary copy can."""
    def stated(value: str) -> str:
        return (ROOT / value).as_posix() if folder is None else relative_to_folder(ROOT / value, folder)

    run = doc["run"]
    analysis = stated(run["analysis"]) if run.get("analysis") else None
    return preflight.yaml_text(preflight.specification_document(doc, stated(run["inputs"]), analysis))


def checked_name(name) -> str:
    if not isinstance(name, str) or not SETUP_NAME.fullmatch(name):
        raise Refused("a setup name is letters, digits, dots, dashes and underscores, 64 at most")
    return name


def checked_approver(name) -> str:
    if not isinstance(name, str) or not APPROVER.fullmatch(name.strip()):
        raise Refused("an approver is a name of up to 64 letters, digits, spaces, dots, dashes or @")
    return name.strip()


def save_specification(name: str, doc: dict) -> Path:
    """One file under specifications/, written exactly as the engine will read it."""
    path = SPECS / f"{checked_name(name)}.yaml"
    SPECS.mkdir(exist_ok=True)
    stamp = datetime.now().astimezone().isoformat(timespec="minutes")
    header = f"# Written by the control room on {stamp}. A synthetic run setup; not an estimate.\n"
    path.write_text(header + specification_text(doc, SPECS), encoding="utf-8", newline="\n")
    return path


def document_of_config(config: dict, input_set_hash: str, name: str) -> dict:
    """A sealed run's config.yaml as a setup: what a plain run was started with. Its heading is
    filled in as the page fills in a new setup, so that it is whole once a change makes it a
    specification: the engine reads none without a source, a version and its input set's hash."""
    run = {"inputs": f"inputs/{input_set_hash[:16]}", "scenarios": list(config["scenarios"]),
           "variant": config["variant"], "balance_sheet": config.get("balance_sheet", "static")}
    run.update({r["field"]: config.get(r["field"], r["default"]) for r in READINGS})
    return {"schema_version": 1, "status": "SYNTHETIC", "source": f"Control room, {datetime.now():%Y-%m-%d}",
            "version": name, "input_set_hash": input_set_hash, "run": run}


def setup_of(query: dict, runs_dir: Path) -> dict:
    """What an earlier run was started with, as a setup to change and run again."""
    run_id = str(query.get("run"))
    folder = runs_dir / run_id
    if not RUN_NAME.fullmatch(run_id) or not folder.is_dir():
        raise Refused(f"no run {run_id}")
    manifest = read_manifest(folder)
    name = f"setup-{run_id[:8]}-{run_id[9:13]}"
    sealed = folder / "data" / "specification.yaml"
    notes = []
    if sealed.is_file():
        doc = preflight.parse_yaml(sealed.read_text(encoding="utf-8"), None)
        doc["run"]["inputs"] = f"inputs/{manifest['input_set_hash'][:16]}"
    else:
        doc = document_of_config(manifest["config"], manifest["input_set_hash"], name)
    if manifest["config"].get("analysis"):
        original = Path(manifest["config"]["analysis"])
        try:
            doc["run"]["analysis"] = from_root(checked_yaml(from_root(original)))
        except Refused:
            doc["run"].pop("analysis", None)
            notes.append(f"its analysis package {from_root(original)} is no longer there, so it is left out")
    return {"document": doc, "name": name, "from": run_id, "notes": notes}


# --- starting a job ------------------------------------------------------------------------------

@dataclass
class Job:
    """One engine or one-off process. Its own output lines are its progress."""

    kind: str
    shown: str
    started: float = field(default_factory=time.time)
    lines: deque = field(default_factory=lambda: deque(maxlen=400))
    reached: list = field(default_factory=lambda: ["R1"])
    step: str = "R1"
    detail: str = STEPS["R1"]
    run_id: str | None = None
    input_set: str | None = None
    outcome: str | None = None
    exit_code: int | None = None
    finished: float | None = None
    after: Callable[[], None] | None = None  # what follows a clean end, before the page can see it

    def add(self, line: str) -> None:
        self.lines.append(line)
        reached = STEP_LINE.match(line)
        if reached:
            code, text = reached.groups()
            if code != self.step or text.startswith("start: "):
                self.step = code
                self.detail = text.removeprefix("start: ") if text.startswith("start: ") else STEPS[code]
            if code not in self.reached:
                self.reached.append(code)
        named = OPENED_LINE.match(line) or RUN_LINE.match(line)
        if named:
            self.run_id = named[1]
        packaged = PACKAGED_LINE.match(line)
        if packaged:
            self.input_set = packaged[1]
        outcome = OUTCOME_LINE.match(line)
        if outcome:
            self.outcome = line

    def finish(self, exit_code: int) -> None:
        self.exit_code, self.finished = exit_code, time.time()

    @property
    def state(self) -> str:
        if self.exit_code is None:
            return "running"
        if self.kind in ("package", "approve"):
            return "done" if self.exit_code == 0 else "fault"
        return {EXIT_OK: "sealed", EXIT_BLOCKED: "blocked",
                EXIT_NOT_REPRODUCED: "not_reproduced"}.get(self.exit_code, "fault")

    @property
    def message(self) -> str | None:
        """The job's last word as the page shows it. A block reads as its message, as it does on a
        sealed run: the step and the block code stay in the log."""
        tail = list(self.lines)
        said = self.outcome or (tail[-1] if tail else None)
        stopped = BLOCKED_LINE.fullmatch(said) if said else None
        return stopped[1] if stopped else said

    def as_dict(self) -> dict:
        """The job for the page. The command is left out: packaging names a temporary folder in it."""
        return {"kind": self.kind, "state": self.state, "step": self.step,
                "detail": self.detail, "reached": self.reached, "run_id": self.run_id, "input_set": self.input_set,
                "exit_code": self.exit_code, "elapsed": (self.finished or time.time()) - self.started,
                "log": list(self.lines)[-LOG_TAIL:], "message": self.message}


class Busy(RuntimeError):
    """The engine is already running; one job at a time."""


class Control:
    """What the page's requests share: where runs go, the book it opens on, and the one job in hand."""

    def __init__(self, runs_dir: Path, dataset: str = DATASET, hosted: bool = False):
        self.runs_dir = runs_dir
        self.opening = f"inputs/{BOOKS[dataset]}"
        self.hosted = hosted  # anyone with the address is on the page, so an added file has a size it may not pass
        self.job: Job | None = None
        self.lock = threading.Lock()
        self._holding = tempfile.TemporaryDirectory(prefix="stress-room-files-", ignore_cleanup_errors=True)
        self.held = Path(self._holding.name)  # files added on the page, until they join a set
        self.added: dict[str, dict] = {}
        # The records behind the latest sanity check, kept here so that a page of them or a CSV is not another
        # run of the engine. A request for an earlier check is refused: its records are no longer these files'.
        self._checks = threading.Lock()
        self.checked = 0
        self.kept: dict[int, dict] = {}
        # A held file, its check and its line on the list change together. Taken before `lock`, never after.
        self._files = threading.Lock()

    def command(self, args: list[str]) -> tuple[list[str], str]:
        """(what is executed, what the page shows). The two differ only in how stress is called."""
        where = [] if self.runs_dir == nb.RUNS_DIR else ["--runs-dir", str(self.runs_dir)]
        full = [*args, *where]
        return [sys.executable, "-m", "stress.cli", *full], "uv run stress " + " ".join(full)

    @staticmethod
    def one_off(args: list[str]) -> tuple[list[str], str]:
        return [sys.executable, "-m", "foundation.synth", *args], "uv run python -m foundation.synth " + " ".join(args)

    def run_argument(self, run_id: str) -> str:
        return from_root(self.runs_dir / run_id)

    def file_limit(self, name: str) -> int:
        return file_limit(name, self.hosted)

    def _refuse_if_busy(self) -> None:
        if self.job and self.job.exit_code is None:
            raise Busy(f"a {self.job.kind} is already in progress")

    def start(self, kind: str, command: list[str], shown: str, after: Callable[[], None] | None = None,
              before: Callable[[], None] | None = None) -> Job:
        """Start the one job. `before` writes what the job will read, and runs only once the start is
        certain: a start refused because a job is in progress has written nothing, so it cannot
        replace the file that job is about to read."""
        with self.lock:
            self._refuse_if_busy()
            if before:
                before()
            self.job = job = Job(kind, shown, after=after)
            try:
                process = subprocess.Popen(
                    command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                    encoding="utf-8", errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                    **DETACHED)
            except OSError as exc:
                job.add(f"could not start: {exc}")
                job.finish(EXIT_ERROR)
                return job
        threading.Thread(target=self._follow, args=(job, process), daemon=True).start()
        return job

    @staticmethod
    def _follow(job: Job, process: subprocess.Popen) -> None:
        """Read the job to its end. Whatever happens here, the job ends: one left as running would
        refuse every later start."""
        code = EXIT_ERROR
        try:
            for line in process.stdout:
                job.add(line.rstrip())
            code = process.wait()
            if code == 0 and job.after:
                job.after()
        except Exception as exc:  # noqa: BLE001 - the job's own outcome stands; what went wrong after it is logged
            job.lines.append(f"after the job: {type(exc).__name__}: {exc}")
        finally:
            job.finish(code)

    def folder(self, run_id: str) -> Path | None:
        path = self.runs_dir / run_id
        return path if RUN_NAME.fullmatch(run_id) and path.is_dir() else None

    def plan(self, form: dict) -> tuple[dict, list[str] | None, str]:
        """The checked setup, its arguments if no new file is needed, and the name it would be saved under."""
        inputs = input_inventory()
        doc = checked_document(form, inputs)
        name = checked_name(form.get("name") or "setup")
        if preflight.needs_specification(doc):
            return doc, None, name
        return doc, run_arguments(doc, inputs), name

    def preflight(self, form: dict) -> dict:
        """What the engine says about a setup before anything is calculated, and what it would run."""
        try:
            doc, flags, name = self.plan(form)
        except Refused:
            # An input set today's engine cannot read is still judged by the engine, so that the page
            # shows its block (R2, the missing column) rather than a refusal; Start still refuses it.
            inputs = input_inventory()
            doc = checked_document(form, inputs)
            if preflight.needs_specification(doc) or next(r for r in inputs if r["inputs"] == doc["run"]["inputs"])["runnable"]:
                raise
            verdict = self.remember(preflight.dry_run(run_config(doc)))
            return {**verdict, "needs_specification": False, "shown": "", "yaml": specification_text(doc, SPECS)}
        if flags is None:
            with tempfile.TemporaryDirectory(prefix="stress-preflight-") as temp:
                path = Path(temp) / "specification.yaml"
                path.write_text(specification_text(doc, None), encoding="utf-8", newline="\n")
                verdict = self.remember(preflight.dry_run(specification_config(path)))
            shown = self.command(["run", "--specification", from_root(SPECS / f"{name}.yaml")])[1]
        else:
            verdict = self.remember(preflight.dry_run(run_config(doc)))
            shown = self.command(flags)[1]
        return {**verdict, "needs_specification": flags is None, "shown": shown,
                "yaml": specification_text(doc, SPECS)}

    def remember(self, verdict: dict) -> dict:
        """Number this check and keep the records behind its lines, taking them out of the answer: the
        page asks for them twelve at a time. Only the latest check's records are kept."""
        data = verdict["quality"]
        held = {line["id"]: {"line": {k: v for k, v in line.items() if k != "entries"}, "entries": line.pop("entries")}
                for line in data.get("lines", [])}
        with self._checks:
            self.checked += 1
            data["check"] = self.checked
            self.kept = {self.checked: held}
        return verdict

    def records_of(self, check: int, line: int | None) -> dict | None:
        """One line's records of the latest check, or every line's when no line is named. None when
        `check` is not the latest, or the line is not in it."""
        with self._checks:
            held = self.kept.get(check)
        if held is None or (line is not None and line not in held):
            return None
        return held if line is None else {line: held[line]}

    def start_run(self, form: dict) -> Job:
        """Start exactly what the page showed: the flags, or the file saved under the name shown. The
        file is written as part of the start, so a start that is refused leaves the folder as it was."""
        doc, flags, name = self.plan(form)
        if flags is not None:
            return self.start("run", *self.command(flags))
        command = self.command(["run", "--specification", from_root(SPECS / f"{name}.yaml")])
        return self.start("run", *command, before=lambda: save_specification(name, doc))

    def add_file(self, name: str, original: str, stream, length: int) -> dict:
        """A file the page sends for one of the dataset places. It waits here, and only `use_files` puts
        it into a set. A file that fails its check stays listed, with what is wrong with it, because
        that is what the person needs to see; it cannot be used."""
        spec = SPEC_OF.get(name)
        if spec is None:
            raise Refused(f"the run has no file called {name}")
        target = self.held / spec.filename
        # Each transfer writes a file of its own: two for the same place at once must not share one.
        handle, partial = tempfile.mkstemp(dir=self.held, prefix=f"{spec.name}-", suffix=".part")
        try:
            with os.fdopen(handle, "wb") as out:
                left = length
                while left:
                    chunk = stream.read(min(CHUNK, left))
                    if not chunk:
                        raise Refused("the file did not arrive in full")
                    out.write(chunk)
                    left -= len(chunk)
            shown = Path(original.replace("\\", "/")).name[:200] or spec.filename  # shown, never a path
            view = {"name": name, "original": shown, "bytes": length, **preflight.inspected(spec, Path(partial))}
            with self._files:  # the file takes its place and its line together
                os.replace(partial, target)  # a transfer that broke off leaves the earlier file in place
                with self.lock:
                    self.added[name] = view
        finally:
            Path(partial).unlink(missing_ok=True)
        return view

    def remove_file(self, name: str) -> None:
        spec = SPEC_OF.get(name)
        if spec is None:
            raise Refused(f"the run has no file called {name}")
        with self._files:
            with self.lock:
                self.added.pop(name, None)
            (self.held / spec.filename).unlink(missing_ok=True)

    def use_files(self, form: dict) -> Job:
        """O-step: the files added here, with the saved set's files for the other places and its matrix
        files, frozen as inputs/<hash>/ with pending approval. A set with the same contents comes back
        unchanged."""
        base = form.get("base") or None
        saved = None
        if base is not None:
            saved = nb.INPUTS_DIR / _one_of(base, {row["inputs"] for row in input_inventory()}, "saved set").split("/")[1]
        with self._files:  # no held file changes while it is copied, and no second copy starts beside this one
            with self.lock:
                self._refuse_if_busy()
                used = dict(self.added)
            assembled = self.held / "assembled"
            shutil.rmtree(assembled, ignore_errors=True)
            assembled.mkdir()
            absent = []
            for spec in DATASETS:
                source = self.held / spec.filename if spec.name in used else saved and saved / spec.filename
                if source and source.is_file():
                    shutil.copyfile(source, assembled / spec.filename)
                else:
                    absent.append(preflight.FILE_GUIDE[spec.name][0])
            if saved is not None and (saved / MATRIX_DIR).is_dir():
                shutil.copytree(saved / MATRIX_DIR, assembled / MATRIX_DIR)
            else:
                absent.append(preflight.FILE_GUIDE[TTC_MATRIX.name][0])
            if absent:
                raise Refused(f"still missing: {', '.join(absent)}")
            wrong = [f"{preflight.FILE_GUIDE[f['name']][0]}: {f['problem']}"
                     for f in preflight.prepared_status(assembled)["files"] if f["problem"]]
            if wrong:
                raise Refused(" ".join(wrong))

            def release() -> None:  # a file added while the packaging ran stays on the list
                with self._files:
                    for name, view in used.items():
                        with self.lock:
                            if self.added.get(name) is not view:
                                continue
                            del self.added[name]
                        (self.held / SPEC_OF[name].filename).unlink(missing_ok=True)

            package =["package", "--source", str(assembled), "--out", from_root(nb.INPUTS_DIR)]
            return self.start("package", *self.one_off(package), after=release)

    def approve(self, form: dict) -> Job:
        """O-step: record the owner's approval beside an input set. The data files are not touched."""
        listed = {row["inputs"] for row in input_inventory()}
        folder = _one_of(form.get("inputs"), listed, "input set")
        approver = checked_approver(form.get("approver"))
        return self.start("approve", *self.one_off(["approve", from_root(nb.INPUTS_DIR / folder.split("/")[1]),
                                                    "--approver", approver]))

    def state(self) -> dict:
        """Everything the page shows that does not belong to one run or one input set."""
        runs = list_runs(self.runs_dir)
        job = self.job
        if job and job.exit_code is None and job.run_id:  # its folder is there and not sealed yet: not a failure
            for run in runs:
                run["in_progress"] = run["status"] == "UNSEALED" and run["run_id"] == job.run_id
        roles = [{**role, "limit": self.file_limit(role["name"])} for role in preflight.file_roles()]
        return {
            "steps": STEPS, "runs": runs, "readings": READINGS,
            "inputs": input_inventory(), "opening": self.opening, "roles": roles, "added": self.added,
            "anchor": REQUIRED_SCENARIO, "default_scenarios": ENGINE_SCENARIOS, "inputs_dir": from_root(nb.INPUTS_DIR),
        }


def input_view(folder: Path) -> dict:
    """One input set: its files as they stand, and, when they can be read, what they offer and hold."""
    view = {"folder": f"inputs/{folder.name}", "files": preflight.files_of(folder), "base": None, "summary": None,
            "approval": preflight.approval_of(folder), "error": None}
    try:
        view["base"] = preflight.base_of(folder)
        view["summary"] = preflight.table_summary(folder)
    except (OSError, KeyError, ValueError, TypeError, AttributeError) as exc:
        view["error"] = f"{type(exc).__name__}: {exc}"
    return view


# --- serving -------------------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    """A loopback server is still reachable from any page open in the browser. So a request counts
    only with this server's own Host (no DNS rebinding) and no foreign Origin (no cross-site start).
    Hosted, the server sits behind a router that ends TLS, so a request counts only over https and
    with no foreign Origin. There is no sign-in: whoever has the address has the page."""

    control: Control
    hosted: bool = False
    server_version = "StressControlRoom"

    def log_message(self, *_) -> None:
        pass

    def _send(self, status: int, body: bytes, content_type: str, **headers) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for name, value in headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:
            pass  # the page went away

    def _json(self, status: int, payload) -> None:
        self._send(status, json.dumps(without_temp_paths(payload), allow_nan=False).encode(), "application/json")

    def _ours(self) -> bool:
        if self.hosted:
            return self._ours_hosted()
        hosts = {f"{HOST}:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        origin = self.headers.get("Origin")
        if self.headers.get("Host") in hosts and (origin is None or origin in {f"http://{h}" for h in hosts}):
            return True
        self._json(403, {"error": "this server answers only its own page"})
        return False

    def _ours_hosted(self) -> bool:
        host = self.headers.get("Host", "")
        if self.headers.get("X-Forwarded-Proto") != "https":
            self._send(308, b"", "text/plain", Location=f"https://{host}{self.path}")
        elif self.headers.get("Origin") not in (None, f"https://{host}"):
            self._json(403, {"error": "this server answers only its own page"})
        else:
            return True
        return False

    def do_GET(self) -> None:
        if self._ours():
            self._answering(self._get)

    def _answering(self, handle) -> None:
        """A request that fails says why; it must not read as an empty answer."""
        try:
            handle()
        except Refused as exc:
            self._json(400, {"error": str(exc)})
        except BlockingError as exc:  # a file the engine refuses to read
            self._json(400, {"error": f"{exc.code}: {exc.message}"})
        except (OSError, KeyError, IndexError, TypeError, ValueError, RecursionError) as exc:
            self._json(500, {"error": f"{type(exc).__name__}: {exc}"})

    def _get(self) -> None:
        parts = urlsplit(self.path)
        path = parts.path
        query = {key: values[0] for key, values in parse_qs(parts.query).items()}
        run = RUN_ROUTE.fullmatch(path)
        inputs = INPUT_ROUTE.fullmatch(path)
        control = self.control
        if path == "/":
            self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8", Content_Security_Policy=PAGE_POLICY)
        elif path == "/api/state":
            self._json(200, control.state())
        elif path == "/api/job":
            self._json(200, control.job.as_dict() if control.job else {"state": "idle"})
        elif path == "/api/guide":
            self._json(200, guide.step_one())
        elif path == "/api/setup":
            self._json(200, setup_of(query, control.runs_dir))
        elif RECORDS_ROUTE.fullmatch(path):
            self._records(path.endswith(".csv"), query)
        elif inputs:
            self._inputs(unquote(inputs[1]), inputs[2], query)
        elif run:
            self._run(unquote(run[1]), run[2])
        else:
            self._json(404, {"error": "not found"})

    def _records(self, as_csv: bool, query: dict) -> None:
        """The records behind one line of the latest sanity check, a page of them or as a CSV."""
        try:
            check = int(query["check"])
            line = int(query["line"]) if "line" in query else None
            offset = max(0, int(query.get("offset", "0")))
        except (KeyError, ValueError) as exc:
            raise Refused("name the check, and the line if it is one") from exc
        if not as_csv and line is None:
            raise Refused("name the line")
        held = self.control.records_of(check, line)
        if held is None:
            self._json(409, {"error": "These records belong to an earlier check. Check again, and then look at them."})
        elif not as_csv:
            shown, entries = held[line]["line"], held[line]["entries"]
            self._json(200, {"check": check, "line": line, "total": len(entries), "offset": offset,
                             "page": quality.RECORDS_PAGE, "columns": shown["columns"],
                             "rows": entries[offset:offset + quality.RECORDS_PAGE]})
        else:
            name = f"records-check-{check}" + ("" if line is None else f"-line-{line}")
            self._send(200, records_csv(held, line is not None), "text/csv; charset=utf-8",
                       Content_Disposition=f'attachment; filename="{name}.csv"')

    def _inputs(self, name: str, what: str | None, query: dict) -> None:
        """One input set by its hash. Only a name of that form reaches a file, as in nbtools."""
        folder = nb.INPUTS_DIR / name
        if not nb.INPUT_SET_NAME.fullmatch(name) or not folder.is_dir():
            self._json(404, {"error": f"no input set {name}"})
        elif what == "preview":
            try:
                offset = int(query.get("offset", "0"))
            except ValueError:
                offset = 0
            body = preflight.preview(folder, query.get("table", ""), offset, query.get("q", ""))
            self._json(200 if body else 404, body or {"error": "no such table"})
        elif what == "matrix":
            body = preflight.matrix_of(folder, query.get("segment", ""))
            self._json(200 if body else 404, body or {"error": "no such segment"})
        else:
            self._json(200, input_view(folder))

    def _run(self, run_id: str, name: str | None) -> None:
        folder = self.control.folder(run_id)
        if folder is None:
            self._json(404, {"error": f"no run {run_id}"})
        elif name:
            relative, content_type = RUN_FILES[name]
            target = folder / relative
            if not target.is_file():
                self._json(404, {"error": f"this run has no {name}"})
                return
            headers = {}
            if name == "report":
                headers["Content_Disposition"] = f'attachment; filename="{run_id}-{target.name}"'
            self._send(200, target.read_bytes(), content_type, **headers)
        else:
            try:
                self._json(200, run_view(folder))
            except BlockingError as exc:  # a sealed file changed, or the folder was never sealed
                self._json(409, {"error": f"{exc.code}: {exc.message}"})

    def _refuse_unread(self, status: int, message: str, length: int) -> None:
        """Refuse a request without using its body. A sender still writing when the line closes may
        never see the answer, so a body of modest size is read off the line and dropped first; a
        larger one is left, and the line closes on it."""
        try:
            if 0 < length <= CHUNK:
                self.rfile.read(length)
        except OSError:
            pass  # the sender went away
        self._json(status, {"error": message})

    def do_POST(self) -> None:
        if not self._ours():
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0:  # read as it stands, a negative length would read until the sender hangs up
            self._json(400, {"error": "Content-Length must be a whole number, zero or more"})
            return
        path = urlsplit(self.path).path
        kind = self.headers.get_content_type()
        added = FILE_ROUTE.fullmatch(path)
        if added:  # a file's bytes, not a form. Neither type can come from a plain cross-site form.
            limit = self.control.file_limit(added[1])
            if kind != "application/octet-stream":
                self._refuse_unread(415, "send the file's bytes", length)
            elif not 0 < length <= limit:
                megabytes = limit // 1024 ** 2
                self._refuse_unread(413, f"that file is empty, or larger than the {megabytes:,} MB this page takes", length)
            else:
                original = unquote(self.headers.get("X-File-Name") or "")
                self._answering(lambda: self._json(200, self.control.add_file(added[1], original, self.rfile, length)))
        elif kind != "application/json":
            self._refuse_unread(415, "send JSON", length)
        elif length > BODY_LIMIT:
            self._refuse_unread(413, "too large", length)
        else:
            body = self.rfile.read(length)
            self._answering(lambda: self._post(path, body))

    def _post(self, path: str, body: bytes) -> None:
        control = self.control
        try:
            form = json.loads(body or b"{}")
            if not isinstance(form, dict):
                raise Refused("send an object")
            if path == "/api/preflight":
                self._json(200, control.preflight(form))
            elif path == "/api/yaml":
                text = form.get("yaml")
                if not isinstance(text, str):
                    raise Refused("send the YAML text")
                self._json(200, {"document": preflight.parse_yaml(text, SPECS)})
            elif path == "/api/start":
                self._json(202, control.start_run(form).as_dict())
            elif path == "/api/rerun":
                run_id = str(form.get("run_id"))
                if control.folder(run_id) is None:
                    raise Refused(f"no run {run_id}")
                command, shown = control.command(["rerun", "--run", control.run_argument(run_id)])
                self._json(202, control.start("rerun", command, shown).as_dict())
            elif path == "/api/remove-file":
                control.remove_file(str(form.get("name")))
                self._json(200, {"added": control.added})
            elif path == "/api/use-files":
                self._json(202, control.use_files(form).as_dict())
            elif path == "/api/approve":
                self._json(202, control.approve(form).as_dict())
            else:
                self._json(404, {"error": "not found"})
        except ValueError as exc:  # a Refused is one; so is bad JSON
            self._json(400, {"error": str(exc)})
        except Busy as exc:
            self._json(409, {"error": str(exc)})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"  # on Windows the option lets a second server share the port


def serve(runs_dir: Path, port: int = PORT, host: str = HOST, dataset: str = DATASET) -> Server:
    check_dataset(dataset)
    hosted = host != HOST
    handler = type("BoundHandler", (Handler,), {"control": Control(runs_dir, dataset, hosted), "hosted": hosted})
    return Server((host, port), handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Control room for the stress engine.")
    parser.add_argument("--host", default=HOST, help=f"listen here instead; anything but {HOST} is a public site with no sign-in")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--runs-dir", type=Path, default=nb.RUNS_DIR, help="where runs are read and written")
    parser.add_argument("--no-browser", action="store_true", help="do not open the page")
    parser.add_argument("--dataset", default=os.environ.get("DATASET", DATASET),
                        help=f"the book the page opens on, {' or '.join(BOOKS)}; default DATASET from the environment, else {DATASET}")
    args = parser.parse_args(argv)
    try:
        server = serve(args.runs_dir.resolve(), args.port, args.host, args.dataset)
    except Refused as exc:
        parser.error(str(exc))
    except OSError as exc:
        print(f"could not listen on {args.host}:{args.port}: {exc}", file=sys.stderr)
        return 1
    url = f"http://{args.host}:{server.server_port}"
    print(f"control room at {url} (Ctrl+C stops it; a run in progress finishes on its own)", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
