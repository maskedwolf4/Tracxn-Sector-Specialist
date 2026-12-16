"""The only module that touches openpyxl. Every written cell passes through guardrails.sanitize."""

from __future__ import annotations

import csv
import datetime as _dt
import json
import re
import zipfile
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.utils import get_column_letter

from sector_analyst.guardrails.sanitize import sanitize_cell

_EPOCH = _dt.datetime(2000, 1, 1)


def read_table(path: str | Path) -> tuple[list[str], list[dict[str, Any]]]:
    p = Path(path)
    if p.suffix.lower() == ".csv":
        with p.open(newline="", encoding="utf-8-sig") as f:
            reader = csv.reader(f)
            rows = list(reader)
    else:
        wb = openpyxl.load_workbook(p, read_only=True, data_only=True)  # data_only: never evaluate formulas
        ws = wb.worksheets[0]
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        wb.close()
    if not rows:
        return [], []
    header = [str(h).strip() if h is not None else f"col{i}" for i, h in enumerate(rows[0])]
    return header, [dict(zip(header, r, strict=False)) for r in rows[1:]]


def write_names(
    path: str | Path, names: list[Any], header: str = "name", extra: dict[str, list[Any]] | None = None
) -> None:
    """Write a simple input sheet (used by the test-set builder). Names are written as data cells."""
    wb = openpyxl.Workbook()
    ws = wb.active
    cols = [header, *(extra or {})]
    ws.append(cols)
    for i, n in enumerate(names):
        row = [n, *((extra or {})[c][i] for c in (extra or {}))]
        for j, v in enumerate(row, start=1):
            cell = ws.cell(row=i + 2, column=j)
            # Input files must preserve adversarial strings verbatim, so store as explicit strings.
            cell.value = None if v is None else str(v)
            cell.data_type = "s"
    wb.properties.creator = "sector_analyst"
    wb.properties.created = wb.properties.modified = _EPOCH
    wb.save(path)
    _freeze_zip(path)


def _freeze_zip(path: str | Path) -> None:
    """Rewrite the xlsx zip with fixed timestamps so identical content gives identical bytes."""
    p = Path(path)
    with zipfile.ZipFile(p) as z:
        items = [(i.filename, z.read(i.filename)) for i in z.infolist()]
    stamp = rb"\g<1>2000-01-01T00:00:00Z\g<2>"  # openpyxl rewrites `modified` on save
    items = [
        (
            n,
            re.sub(rb"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)", stamp, d)
            if n == "docProps/core.xml"
            else d,
        )
        for n, d in items
    ]
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in items:
            z.writestr(zipfile.ZipInfo(name, date_time=(2000, 1, 1, 0, 0, 0)), data, zipfile.ZIP_DEFLATED)


def write_workbook(path: str | Path, sheets: dict[str, tuple[list[str], list[list[Any]]]]) -> None:
    """Write sheets {name: (headers, rows)}. All values are sanitized; nothing is written as a formula."""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, (headers, rows) in sheets.items():
        ws = wb.create_sheet(title=name[:31])
        ws.append([sanitize_cell(h) for h in headers])
        for r in rows:
            ws.append([sanitize_cell(_flat(v)) for v in r])
        for j, h in enumerate(headers, start=1):
            ws.column_dimensions[get_column_letter(j)].width = min(60, max(10, len(str(h)) + 2))
        ws.freeze_panes = "A2"
    for ws in wb.worksheets:  # openpyxl infers '=...' strings as formulas; force string type
        for row in ws.iter_rows():
            for c in row:
                if isinstance(c.value, str):
                    c.data_type = "s"
    wb.save(path)


def read_workbook_values(path: str | Path) -> dict[str, list[list[Any]]]:
    wb = openpyxl.load_workbook(path, data_only=False)
    out = {ws.title: [[c.value for c in r] for r in ws.iter_rows()] for ws in wb.worksheets}
    out["__formula_cells__"] = [
        [c.coordinate for ws in wb.worksheets for r in ws.iter_rows() for c in r if c.data_type == "f"]
    ]
    return out


def write_sidecar(path: str | Path, sheets: dict[str, tuple[list[str], list[list[Any]]]]) -> list[Path]:
    """Last-resort fallback: one CSV per sheet plus a JSON dump (also sanitized)."""
    base = Path(path)
    written = []
    for name, (headers, rows) in sheets.items():
        p = base.with_name(f"{base.stem}__{name.replace(' ', '_')}.csv")
        with p.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow([sanitize_cell(h) for h in headers])
            w.writerows([[sanitize_cell(_flat(v)) for v in r] for r in rows])
        written.append(p)
    jp = base.with_suffix(".json")
    jp.write_text(
        json.dumps(
            {
                k: {"headers": h, "rows": [[sanitize_cell(_flat(v)) for v in r] for r in rows]}
                for k, (h, rows) in sheets.items()
            },
            default=str,
        )
    )
    written.append(jp)
    return written


def _flat(v: Any) -> Any:
    if isinstance(v, list | tuple | set):
        return "; ".join(str(x) for x in v)
    if isinstance(v, dict):
        return json.dumps(v, default=str)
    return v
