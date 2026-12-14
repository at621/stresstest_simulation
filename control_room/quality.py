"""Step 2 of the page, Data quality: what the engine's own check found in the files in use.

Everything here is built from the objects the one dry run already holds (what R2 loaded, what R3
routed, and the block or fault that stopped it), so the engine is never run a second time for the
same setup and no file is read. Every figure is the engine's verdict, or a sum of file values grouped
by that verdict. The page curates no list of rules: a line is a reason R3 gave, and a column's
"left out" count is how many of its missing values sit in rows R3 left out.

The two lists kept here are `COLUMNS`, which columns to show for each reason (a test holds every
reason and column to the engine's contracts), and `SETTINGS`, the two codes that name a fault in the
settings, which step 1 keeps.
"""

import numpy as np
import pandas as pd

from stress import validate
from stress.contracts.errors import RUN_BLOCKING_REASONS, Block, BlockingError, Reason
from stress.contracts.inputs import TABLE_DATASETS
from stress.contracts.status import ALL_STATUSES, ValueStatus

# An error in what was typed or chosen, not in the files: step 1 keeps these (errors.py, specification.py).
SETTINGS = frozenset({str(Block.INVALID_SPECIFICATION), str(Block.INVALID_ARGUMENT)})
RECORDS_PAGE = 12
STATUSES = tuple(str(s) for s in (ValueStatus.SUPPLIED, ValueStatus.ZERO, ValueStatus.NOT_APPLICABLE,
                                  ValueStatus.ESTIMATED, ValueStatus.MISSING))
assert set(STATUSES) == {str(s) for s in ALL_STATUSES}
UNLINKED = "(not linked to a facility)"
NO_FACILITIES = "(no facilities)"
SHOWN_MISSING = 12  # the scenario values named one by one

# What a rejection's record_type names: its file, and the column that is its id.
RECORD_FILES = {"facility": ("facilities", "facility_id"), "obligor": ("obligors", "obligor_id"),
                "commitment": ("commitments", "commitment_id"),
                "opening_provision": ("opening_provisions", "facility_id")}
# The column a file's records are linked on, and the file a linked column is read from:
# (file, other file) -> (column in file, column in the other file).
LINKS = {("facilities", "obligors"): ("obligor_id", "obligor_id"),
         ("facilities", "commitments"): ("facility_id", "facility_id"),
         ("commitments", "facilities"): ("facility_id", "facility_id"),
         ("opening_provisions", "facilities"): ("facility_id", "facility_id")}

_FAC_AMOUNTS = ("principal", "accrued_interest", "gca", "contractual_limit")
_PROV_AMOUNTS = ("allowance_on", "provision_off", "overlay_amount")
_GRADES = ("current_grade", "origination_grade")
_STAGE = ("ifrs_stage",)
_CREDIT = ("ifrs_stage", "current_grade", "origination_grade", "dpd", "watchlist", "forborne")
_CCF = ("nominal_undrawn", "accounting_ccf")

# For each reason and record type, the columns that show the problem. `file.column` is a column of the
# file the record links to. Every reason R3 can give has an entry; a test holds each column to its file's contract.
COLUMNS: dict[Reason, dict[str, tuple[str, ...]]] = {
    Reason.DUPLICATE_FACILITY: {"facility": ("facility_id", "obligor_id", "gca")},
    Reason.DUPLICATE_OBLIGOR: {"obligor": ("obligor_id", "group_id")},
    Reason.DUPLICATE_COMMITMENT: {"commitment": ("commitment_id", "facility_id", "nominal_undrawn")},
    Reason.DUPLICATE_OPENING_PROVISION: {"opening_provision": ("facility_id", "allowance_on", "provision_off")},
    Reason.ORPHAN_FACILITY: {"facility": ("obligor_id", "gca")},
    Reason.ORPHAN_COMMITMENT: {"commitment": ("facility_id", "nominal_undrawn")},
    Reason.ORPHAN_OPENING_PROVISION: {"opening_provision": ("facility_id", "allowance_on", "provision_off")},
    Reason.MISSING_OPENING_PROVISION: {"facility": ("portfolio", "gca")},
    Reason.MISSING_CURRENCY: {"facility": ("currency",), "commitment": ("currency",), "opening_provision": ("currency",)},
    Reason.NON_EUR_CURRENCY: {"facility": ("currency",), "commitment": ("currency",), "opening_provision": ("currency",)},
    Reason.MISSING_ACCOUNTING_CATEGORY: {"facility": ("accounting_category",)},
    Reason.NON_AC_ON_BALANCE: {"facility": ("accounting_category",)},
    Reason.OFF_BALANCE_CATEGORY: {"commitment": ("asset_category",)},
    Reason.POCI_NOT_IN_V1: {"facility": ("poci",)},
    Reason.CENTRAL_BANK_NOT_IN_V1: {"facility": ("obligors.counterparty_sector",)},
    Reason.MISSING_PORTFOLIO: {"facility": ("portfolio", "segment")},
    Reason.UNKNOWN_SEGMENT: {"facility": ("segment", "portfolio")},
    Reason.UNMAPPED_COUNTRY: {"facility": ("obligors.country",)},
    Reason.UNKNOWN_PRODUCT: {"facility": ("product",)},
    Reason.INVALID_STAGE: {"facility": _STAGE},
    Reason.MISSING_GRADE: {"facility": _GRADES},
    Reason.UNKNOWN_GRADE: {"facility": _GRADES},
    Reason.STAGE_GRADE_CONFLICT: {"facility": _CREDIT},
    Reason.SICR_OVERRIDE_CONFLICT: {"facility": (*_CREDIT, "segment")},
    Reason.DEFAULT_STAGE_CONFLICT: {"facility": (*_STAGE, "obligors.regulatory_default")},
    Reason.MISSING_TTC_LGD: {"facility": ("ttc_lgd",)},
    Reason.TTC_LGD_OUT_OF_RANGE: {"facility": ("ttc_lgd",)},
    Reason.MISSING_RATE: {"facility": (*_STAGE, "interest_rate")},
    Reason.INVALID_RATE: {"facility": (*_STAGE, "interest_rate")},
    Reason.INVALID_MATURITY: {"facility": (*_STAGE, "residual_maturity")},
    Reason.UNKNOWN_REPAYMENT_PROFILE: {"facility": (*_STAGE, "repayment_profile")},
    Reason.NEGATIVE_AMOUNT: {"facility": _FAC_AMOUNTS, "commitment": ("nominal_undrawn",), "opening_provision": _PROV_AMOUNTS},
    Reason.MISSING_AMOUNT: {"facility": _FAC_AMOUNTS, "commitment": ("nominal_undrawn",), "opening_provision": _PROV_AMOUNTS},
    Reason.GCA_COMPONENTS_MISMATCH: {"facility": ("gca", "principal", "accrued_interest", "accrued_in_gca")},
    Reason.LIMIT_BREACH: {"facility": ("principal", "contractual_limit", "commitments.nominal_undrawn")},
    Reason.MISSING_CCF: {"commitment": _CCF},
    Reason.CCF_OUT_OF_RANGE: {"commitment": _CCF},
    Reason.CCF_MISMATCH: {"commitment": (*_CCF, "facilities.segment")},
    Reason.UNDRAWN_ON_TERM_PRODUCT: {"commitment": ("nominal_undrawn", "facilities.product")},
    Reason.LINKED_RECORD_REJECTED: {"facility": ("gca",), "commitment": ("nominal_undrawn",),
                                    "opening_provision": ("allowance_on", "provision_off")},
    Reason.MISSING_FLAG: {"facility": ("poci", "accrued_in_gca", "dpd", "watchlist", "forborne",
                                       "obligors.regulatory_default")},
    Reason.INVALID_CREDIT_STATUS_DATE: {"facility": ("credit_status_date", "snapshot_date")},
    Reason.INVALID_DPD: {"facility": ("dpd",)},
}


def cell(value):
    """A value the page can show: text or a number, and missing is None, never a number."""
    if isinstance(value, np.generic):
        value = value.item()
    if value is None or value is pd.NA or value is pd.NaT or (isinstance(value, float) and not np.isfinite(value)):
        return None
    return value if isinstance(value, (str, bool, int, float)) else str(value)


def _number(value) -> float | None:
    value = cell(value)
    return None if value is None else float(value)


def is_settings(code) -> bool:
    return str(code) in SETTINGS


def _table(loaded, name):
    return getattr(loaded, name)


def _spec(name):
    return next(s for s in TABLE_DATASETS if s.name == name)


def _shown(loaded, name: str, data: pd.DataFrame, column: str) -> pd.Series:
    """One column for the given rows of a file: its own, or a linked file's, read through the link."""
    if "." not in column:
        return data[column]
    other, linked = column.split(".")
    here, there = LINKS[name, other]
    source = _table(loaded, other).data.drop_duplicates(there).set_index(there)[linked]
    return data[here].map(source)


def _named(values: pd.Series) -> pd.Series:
    return values.notna() & (values.astype("string").str.strip() != "").fillna(False)


def _rows_by_portfolio(loaded) -> dict[str, pd.DataFrame]:
    """For each file, the portfolios of each row: its facility's, and for an obligor those of all its
    facilities (so an obligor with facilities in two portfolios is in both)."""
    fac = loaded.facilities.data
    named = fac["portfolio"].where(_named(fac["portfolio"]), validate.NO_PORTFOLIO).astype(str)
    out = {"facilities": pd.DataFrame({"row": np.arange(len(fac)), "portfolio": named.to_numpy()})}
    by_facility = pd.Series(named.to_numpy(), index=fac["facility_id"].to_numpy())
    by_facility = by_facility[~by_facility.index.duplicated()]
    for name in ("commitments", "opening_provisions"):
        data = _table(loaded, name).data
        out[name] = pd.DataFrame({"row": np.arange(len(data)),
                                  "portfolio": data["facility_id"].map(by_facility).fillna(UNLINKED).astype(str).to_numpy()})
    obl = loaded.obligors.data
    pairs = pd.DataFrame({"obligor_id": fac["obligor_id"].to_numpy(), "portfolio": named.to_numpy()}).drop_duplicates()
    joined = pd.DataFrame({"row": np.arange(len(obl)), "obligor_id": obl["obligor_id"].to_numpy()}).merge(
        pairs, on="obligor_id", how="left")
    joined["portfolio"] = joined["portfolio"].fillna(NO_FACILITIES).astype(str)
    out["obligors"] = joined[["row", "portfolio"]]
    return out


def _exposure(name: str, data: pd.DataFrame) -> pd.Series | None:
    """What a left-out record holds: GCA of a facility, nominal undrawn of a commitment, allowance plus
    provision of an opening provision. An obligor holds none."""
    if name == "facilities":
        return data["gca"]
    if name == "commitments":
        return data["nominal_undrawn"]
    if name == "opening_provisions":
        return data["allowance_on"].add(data["provision_off"])  # missing if either is
    return None


def _lines(loaded, routed, labels, by_portfolio) -> list[dict]:
    """One line per reason, file and detail R3 gave, each with its records."""
    rej = routed.rejections
    lines = []
    for reason in Reason:
        hits = rej[rej["reason_code"] == str(reason)]
        for (kind, detail), part in hits.groupby(["record_type", "detail"], sort=True, dropna=False):
            name, id_column = RECORD_FILES[kind]
            rows = part["row"].to_numpy(dtype=int)
            data = _table(loaded, name).data.iloc[rows]
            wanted = COLUMNS.get(reason, {}).get(kind) or (id_column,)
            shown = {c: _shown(loaded, name, data, c) for c in wanted}
            exposure = _exposure(name, data)
            known = None if exposure is None else exposure.dropna()
            records = [{"id": str(rid), "row": int(row), "values": [cell(shown[c].iloc[i]) for c in wanted]}
                       for i, (rid, row) in enumerate(zip(part["record_id"], rows))]
            ex = by_portfolio[name]
            hit = sorted(set(ex.loc[ex["row"].isin(rows), "portfolio"]))
            lines.append({
                "id": len(lines), "code": str(reason), "detail": detail if isinstance(detail, str) else None,
                "kind": kind, "file": labels[name], "records": len(rows),
                "exposure": None if known is None or known.empty else float(known.sum()),
                "exposure_unknown": 0 if exposure is None else int(len(exposure) - len(known)),
                "portfolios": hit, "stops": reason in RUN_BLOCKING_REASONS,
                "columns": [f"{labels[c.split('.')[0]]}: {c.split('.')[1]}" if "." in c else c for c in wanted],
                "entries": records,
            })
    return lines


def _missing(loaded, routed, labels, by_portfolio) -> dict:
    """The status of every value, as the engine reads it, by file and column; and how many of the
    missing ones sit in rows R3 left out."""
    left = {}
    if routed is not None:
        for kind, (name, _) in RECORD_FILES.items():
            rows = routed.rejections.loc[routed.rejections["record_type"] == kind, "row"]
            left[name] = np.isin(np.arange(len(_table(loaded, name).data)), rows.to_numpy(dtype=int))
    files, values, columns, in_left = [], 0, 0, 0
    for spec in TABLE_DATASETS:
        status = _table(loaded, spec.name).status
        rows = len(status)
        out = left.get(spec.name)
        shown, folded = [], []
        for column in spec.column_names:
            s = status[column]
            counts = {k: int((s == k).sum()) for k in STATUSES}
            if counts["supplied"] == rows:
                folded.append(column)
                continue
            gone = s.eq(str(ValueStatus.MISSING)).to_numpy()
            out_here = None if out is None else int((gone & out).sum())
            if counts["missing"]:
                values += counts["missing"]
                columns += 1
                in_left += out_here or 0
            ex = by_portfolio[spec.name]
            split = pd.crosstab(ex["portfolio"], s.to_numpy()[ex["row"].to_numpy()])
            shown.append({"column": column, "counts": counts, "left_out": out_here,
                          "by_portfolio": {str(p): {k: int(r.get(k, 0)) for k in STATUSES} for p, r in split.iterrows()}})
        files.append({"table": spec.name, "file": labels[spec.name], "rows": rows, "columns": shown, "folded": folded})
    return {"statuses": list(STATUSES), "files": files,
            "values": values, "columns": columns, "in_left_out": in_left if routed is not None else None}


def _reconciliation(routed) -> dict | None:
    """The engine's starting point by portfolio and stage, with a total for each portfolio and overall."""
    if routed is None:
        return None
    frame = routed.reconciliation.copy()
    frame["rejected_undrawn"] = frame["loaded_undrawn"] - frame["accepted_undrawn"]
    measures = [f"{p}_{m}" for p in ("loaded", "accepted", "rejected") for m in ("count", "gca", "undrawn")
                if f"{p}_{m}" in frame]
    def amount(measure, value):
        return None if _number(value) is None else int(value) if measure.endswith("count") else float(value)

    def of(row):
        return {m: amount(m, row[m]) for m in measures}

    rows = [{"portfolio": str(r["portfolio"]), "stage": int(r["stage"]), **of(r)} for _, r in frame.iterrows()]
    sums = frame.groupby("portfolio", sort=True)[measures].sum()
    return {"rows": rows, "portfolios": [{"portfolio": str(p), **of(r)} for p, r in sums.iterrows()],
            "total": of(frame[measures].sum())}


CONTROL_ITEMS = (("Facility rows", ("rows", "facilities")), ("Commitment rows", ("rows", "commitments")),
                 ("Opening provision rows", ("rows", "opening_provisions")),
                 ("Gross carrying amount", ("gca_total",)), ("Undrawn", ("undrawn_total",)),
                 ("Allowances on balance", ("allowance_on_total",)), ("Provisions off balance", ("provision_off_total",)))


def _controls(loaded) -> list[dict]:
    """The totals frozen with the files against those read from them."""
    def pick(source, path):
        for key in path:
            source = (source or {}).get(key)
        return _number(source)

    controls = loaded.load_controls
    return [{"item": label, "frozen": pick(controls.get("manifest"), path), "read": pick(controls.get("loaded"), path)}
            for label, path in CONTROL_ITEMS]


def _matrices(loaded) -> list[dict]:
    """Each segment's rating transition file, checked by the engine's own check on that segment's cells."""
    tolerance = loaded.parameter_set["tolerances"]["probability_identity"]["abs"]
    matrix = loaded.ttc_pd_matrix
    out = []
    for segment, settings in sorted(loaded.parameter_set["segments"].items()):
        cells = matrix[matrix["segment"] == segment]
        row = {"segment": segment, "file": settings.get("ttc_matrix"),
               "grades": int(cells["from_grade"].nunique()) if len(cells) else None, "ok": False, "message": None}
        if cells.empty:
            row["message"] = "The parameter set names no rating transition file for this segment."
        else:
            try:
                validate.matrix_set(cells, tolerance)
                row["ok"] = True
            except BlockingError as exc:
                row["message"] = exc.message
        out.append(row)
    return out


def _scenarios(loaded) -> list[dict]:
    """For each scenario and variable, the values present out of countries times projection years."""
    values = loaded.scenario_values
    meta = loaded.scenario_meta
    years = sorted(int(y) for y in loaded.parameter_set["horizon"]["projection_years"])
    countries = sorted(set(values["country"]))
    scenarios = {s["id"]: s for s in meta.get("scenarios", []) if isinstance(s, dict) and "id" in s}
    variables = {v["id"]: v for v in meta.get("variables", []) if isinstance(v, dict) and "id" in v}
    out = []
    for scenario in sorted(set(values["scenario"]), key=lambda s: (list(scenarios).index(s) if s in scenarios else 10**6, s)):
        mine = values[values["scenario"] == scenario]
        source = " · ".join(str(x) for x in (scenarios.get(scenario, {}).get("source_type"), meta.get("source")) if x)
        for variable in list(variables) + sorted(set(mine["variable"]) - set(variables)):
            part = mine[(mine["variable"] == variable) & mine["year"].isin(years)]
            present = part[part["value_status"] != str(ValueStatus.MISSING)]
            have = set(zip(present["country"], present["year"].astype(int)))
            absent = [f"{c} {y}" for c in countries for y in years if (c, y) not in have]
            units = part["unit"] if len(part) else mine.loc[mine["variable"] == variable, "unit"]
            unit = variables.get(variable, {}).get("unit") or (str(units.iloc[0]) if len(units) else None)
            out.append({"scenario": scenario, "variable": variable, "present": len(have), "of": len(countries) * len(years),
                        "unit": unit, "source": source or None, "absent": absent[:SHOWN_MISSING],
                        "absent_more": max(0, len(absent) - SHOWN_MISSING)})
    return out


def _words(code) -> str:
    return str(code).replace("_", " ").lower()


def build(loaded, routed, blocked, fault, labels: dict[str, str]) -> dict:
    """Step 2's whole answer for one dry run. `labels` names each file as the page does."""
    stop = blocked.message if blocked else fault["message"] if fault else None
    answer = {"read": loaded is not None, "stops": None, "lines": [], "total": None, "tiles": None, "verdict": None,
              "missing": None, "reconciliation": None, "controls": None, "matrices": None, "scenarios": None}
    if loaded is not None:
        by_portfolio = _rows_by_portfolio(loaded)
        answer["missing"] = _missing(loaded, routed, labels, by_portfolio)
        answer["controls"] = _controls(loaded)
        answer["matrices"] = _matrices(loaded)
        answer["scenarios"] = _scenarios(loaded)
        answer["reconciliation"] = _reconciliation(routed)
        if routed is not None:
            answer["lines"] = _lines(loaded, routed, labels, by_portfolio)
    gca = None if loaded is None else _number(loaded.facilities.data["gca"].sum())
    out_rows = None
    if routed is not None:
        out_rows = sorted(set(routed.rejections.loc[routed.rejections["record_type"] == "facility", "row"].astype(int)))
        data = loaded.facilities.data.iloc[out_rows]
        known = data["gca"].dropna()
        ex = by_portfolio["facilities"]
        answer["total"] = {"facilities": len(out_rows), "exposure": float(known.sum()),
                           "portfolios": sorted(set(ex.loc[ex["row"].isin(out_rows), "portfolio"]))}
    left_rows = None if routed is None else len(routed.rejections)
    miss = answer["missing"]
    answer["tiles"] = {
        "loaded": None if loaded is None else len(loaded.facilities.data),
        "accepted": None if routed is None else len(routed.portfolio),
        "left_out": None if out_rows is None else len(out_rows),
        "exposure_out": None if answer["total"] is None else answer["total"]["exposure"],
        "exposure_total": gca,
        "share": None if not gca or answer["total"] is None else answer["total"]["exposure"] / gca,
        "stops": stop,
        "missing_values": None if miss is None else miss["values"],
        "missing_columns": None if miss is None else miss["columns"],
        "missing_in_left_out": None if miss is None else miss["in_left_out"],
    }
    answer["stops"] = None if stop is None else {
        "message": stop, "lines": [line["id"] for line in answer["lines"] if line["stops"]]}
    answer["verdict"] = _verdict(answer, stop, left_rows)
    return answer


def _verdict(answer: dict, stop: str | None, left_rows: int | None) -> dict:
    tiles = answer["tiles"]
    if stop is not None:
        return {"kind": "stop", "text": f"✕ The run cannot start: {stop}"}
    if not left_rows:
        return {"kind": "ok", "text": "✓ Sanity checks done, no errors observed"}
    total = answer["total"]
    if not total["facilities"]:
        return {"kind": "warn", "text": f"✓ The run can start. All {tiles['loaded']:,} facilities go in; "
                                         f"{left_rows:,} other record{'' if left_rows == 1 else 's'} are left out"}
    share = "" if tiles["share"] is None else f", {tiles['share'] * 100:.1f}%"
    return {"kind": "warn", "text": (
        f"✓ The run can start. {tiles['accepted']:,} of {tiles['loaded']:,} facilities go in; {total['facilities']:,} "
        f"{'is' if total['facilities'] == 1 else 'are'} left out (€{total['exposure'] / 1e6:,.1f}m of €{tiles['exposure_total'] / 1e6:,.0f}m{share})")}
