# -*- coding: utf-8 -*-
"""Clean-room read-only ingestion, SQLite auditing, and schema sniffing."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote
from xml.etree import ElementTree as ET

try:
    import openpyxl  # type: ignore
except ImportError:
    openpyxl = None

TABULAR_EXTS = {".csv", ".tsv", ".tab", ".json", ".jsonl", ".xlsx", ".data"}
SQLITE_EXTS = {".db", ".sqlite", ".sqlite3"}
TEXT_DOC_EXTS = {".md", ".txt", ".yaml", ".yml"}
SKIP_CASE_NAMES = {
    "case.json", "input.json", "demo_case.json", "result.json",
    "strata_v4_state.json", "strata_v4_synthesis.json", "strata_v4_repro_verify.json",
}
ID_HINTS = ("id", "uuid", "code", "index", "idx", "key", "specimen", "sample_id", "record_id", "row_id")
GROUP_HINTS = ("group", "class", "species", "cultivar", "label", "target_class", "cohort", "treatment", "category", "formulation", "batch", "arm")
DERIVED_GROUP_HINTS = ("grade", "tier", "band", "bucket", "bin", "level", "rating", "rank_group", "strength_class", "mix_grade", "status_class", "high_low")
NATURAL_CLASS_HINTS = ("species", "cultivar", "variety", "strain", "diagnosis", "subtype", "site", "center", "region")
TARGET_HINTS = ("target", "strength", "response", "outcome", "score", "modulus", "yield", "alcohol", "value", "measurement")
UNIT_RE = re.compile(r"[\(\[]([^()\[\]]{1,24})[\)\]]")


@dataclass
class TableData:
    name: str
    origin: str
    source_kind: str
    columns: list[str]
    rows: list[dict[str, Any]]
    digest: str
    notes: list[str] = field(default_factory=list)


@dataclass
class DbInspection:
    rel_path: str
    digest: str
    tables: list[dict[str, Any]] = field(default_factory=list)
    fk_checks: list[dict[str, Any]] = field(default_factory=list)
    query_outputs: list[dict[str, Any]] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)


@dataclass
class WorkspacePacket:
    input_dir: Path
    case_path: Path | None
    case_exists: bool
    case_valid: bool
    case_obj: dict[str, Any]
    manifest: list[dict[str, Any]] = field(default_factory=list)
    tables: list[TableData] = field(default_factory=list)
    db_reports: list[DbInspection] = field(default_factory=list)
    anchors: list[dict[str, str]] = field(default_factory=list)
    data_dictionary: list[dict[str, str]] = field(default_factory=list)
    unit_map: dict[str, str] = field(default_factory=dict)
    fingerprints: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


_HOST_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s\"']+")


def _scrub_path(msg: str) -> str:
    return _HOST_PATH_RE.sub("<path>", str(msg))


def parse_data_dictionary(text: str, rel: str) -> list[dict[str, str]]:
    """Extract structured field definitions and units from markdown/text dictionaries."""
    entries: list[dict[str, str]] = []
    seen: set[str] = set()
    lines = text.splitlines()
    for lno, raw in enumerate(lines, start=1):
        s = raw.strip()
        if not s:
            continue
        # Markdown table row: | field | type/unit | description |
        if s.startswith("|") and s.count("|") >= 3:
            parts = [p.strip().strip("`*") for p in s.strip("|").split("|")]
            head_low = parts[0].lower() if parts else ""
            if not head_low or set(head_low) <= {"-", ":", " "} or head_low in ("field", "column", "variable", "name", "字段", "列名"):
                continue
            fname = parts[0].split()[0].strip("`,:")
            if not fname or len(fname) > 48 or fname.lower() in seen:
                continue
            desc = " | ".join(p for p in parts[1:] if p)[:180]
            um = UNIT_RE.search(desc) or UNIT_RE.search(parts[0])
            entries.append({"field": fname, "description": desc, "unit": um.group(1).strip() if um else "", "source": f"{rel}:L{lno}"})
            seen.add(fname.lower())
            continue
        # Bullet style: - `field`: description (unit)  or  - **field**: description
        m = re.match(r"^[-*]\s+[`*]*([A-Za-z_][A-Za-z0-9_.\-]{0,47})[`*]*\s*[:：\-]\s+(.+)$", s)
        if m:
            fname, desc = m.group(1).strip(), m.group(2).strip()[:180]
            if fname.lower() in seen:
                continue
            um = UNIT_RE.search(desc)
            entries.append({"field": fname, "description": desc, "unit": um.group(1).strip() if um else "", "source": f"{rel}:L{lno}"})
            seen.add(fname.lower())
    return entries[:64]


def file_digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _decode_bytes(raw: bytes) -> tuple[str, str]:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8-replace"


def _read_case_file(case_path: Path | None, input_dir: Path) -> tuple[Path | None, bool, bool, dict[str, Any], str]:
    candidate = case_path
    if candidate is None:
        for name in ("case.json", "input.json", "demo_case.json"):
            p = input_dir / name
            if p.is_file():
                candidate = p
                break
        if candidate is None and input_dir.is_dir():
            matches = sorted(input_dir.glob("*_case.json"))
            if matches:
                candidate = matches[0]
    if candidate is None or not candidate.is_file():
        return candidate, False, False, {}, ""
    raw = candidate.read_bytes()
    text, _ = _decode_bytes(raw)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        return candidate, True, False, {}, f"invalid_case_json:{exc.msg}@line{exc.lineno}"
    if not isinstance(parsed, dict):
        return candidate, True, False, {}, "case_json_not_object"
    return candidate, True, True, parsed, ""


def _normalize_headers(headers: list[Any], width: int) -> list[str]:
    seen: dict[str, int] = {}
    out: list[str] = []
    for i in range(width):
        raw_h = str(headers[i]).strip() if i < len(headers) and headers[i] is not None else ""
        base = raw_h or f"col_{i + 1}"
        cnt = seen.get(base, 0)
        seen[base] = cnt + 1
        out.append(base if cnt == 0 else f"{base}_{cnt + 1}")
    return out


def _looks_numeric_token(val: str) -> bool:
    s = val.strip()
    if not s:
        return False
    try:
        float(s)
        return True
    except ValueError:
        return False


def _parse_delimited(path: Path, rel: str, delim_override: str | None = None) -> TableData:
    raw = path.read_bytes()
    text, enc = _decode_bytes(raw)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return TableData(name=path.stem, origin=rel, source_kind="delimited", columns=[], rows=[], digest=file_digest(path), notes=["empty_file"])
    delim = delim_override
    if delim is None:
        sample = "\n".join(lines[:10])
        if path.suffix.lower() in (".tsv", ".tab"):
            delim = "\t"
        else:
            try:
                dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
                delim = dialect.delimiter
            except csv.Error:
                delim = ","
    reader = csv.reader(io.StringIO("\n".join(lines)), delimiter=delim)
    matrix = [r for r in reader if any(c.strip() for c in r)]
    if not matrix:
        return TableData(name=path.stem, origin=rel, source_kind="delimited", columns=[], rows=[], digest=file_digest(path), notes=["empty_after_parse"])
    width = max(len(r) for r in matrix)
    first = matrix[0]
    headerless = len(matrix) > 1 and all(_looks_numeric_token(c) for c in first if c.strip()) and any(c.strip() for c in first)
    notes = [f"encoding={enc}", f"delim={repr(delim)}"]
    if headerless:
        cols = [f"col_{i + 1}" for i in range(width)]
        data_rows = matrix
        notes.append("headerless_detected")
    else:
        cols = _normalize_headers(first, width)
        data_rows = matrix[1:]
    records = [{cols[i]: (r[i].strip() if i < len(r) else "") for i in range(width)} for r in data_rows]
    return TableData(name=path.stem, origin=rel, source_kind="delimited", columns=cols, rows=records, digest=file_digest(path), notes=notes)


def _parse_json_table(path: Path, rel: str) -> TableData:
    raw = path.read_bytes()
    text, _ = _decode_bytes(raw)
    items: list[dict[str, Any]] = []
    if path.suffix.lower() == ".jsonl":
        for ln in text.splitlines():
            ln = ln.strip()
            if not ln:
                continue
            obj = json.loads(ln)
            if isinstance(obj, dict):
                items.append(obj)
    else:
        obj = json.loads(text)
        if isinstance(obj, list):
            items = [x for x in obj if isinstance(x, dict)]
        elif isinstance(obj, dict):
            for k in ("rows", "data", "records", "items"):
                if isinstance(obj.get(k), list) and obj[k] and isinstance(obj[k][0], dict):
                    items = obj[k]
                    break
            if not items and obj:
                items = [obj]
    cols: list[str] = []
    for rec in items:
        for k in rec.keys():
            ks = str(k)
            if ks not in cols:
                cols.append(ks)
    rows = [{c: rec.get(c, "") for c in cols} for rec in items]
    return TableData(name=path.stem, origin=rel, source_kind="json", columns=cols, rows=rows, digest=file_digest(path))


def _parse_xlsx_stdlib(path: Path) -> tuple[list[str], list[dict[str, Any]]]:
    with zipfile.ZipFile(path, "r") as zf:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
            for si in root.findall("m:si", ns):
                parts = [t.text or "" for t in si.findall(".//m:t", ns)]
                shared.append("".join(parts))
        sheet_names = sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        if not sheet_names:
            return [], []
        sroot = ET.fromstring(zf.read(sheet_names[0]))
        ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        matrix: list[list[str]] = []
        for row_el in sroot.findall(".//m:sheetData/m:row", ns):
            vals: list[str] = []
            for cell in row_el.findall("m:c", ns):
                ctype = cell.attrib.get("t", "")
                v_el = cell.find("m:v", ns)
                txt = ""
                if v_el is not None and v_el.text is not None:
                    if ctype == "s" and v_el.text.isdigit():
                        idx = int(v_el.text)
                        txt = shared[idx] if 0 <= idx < len(shared) else v_el.text
                    else:
                        txt = v_el.text
                vals.append(txt.strip())
            if any(vals):
                matrix.append(vals)
        if not matrix:
            return [], []
        width = max(len(r) for r in matrix)
        cols = _normalize_headers(matrix[0], width)
        rows = [{cols[i]: (r[i] if i < len(r) else "") for i in range(width)} for r in matrix[1:]]
        return cols, rows


def _parse_xlsx(path: Path, rel: str) -> TableData:
    digest = file_digest(path)
    if openpyxl is not None:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            ws = wb.active
            matrix = [[("" if v is None else str(v).strip()) for v in row] for row in ws.iter_rows(values_only=True)]
            matrix = [r for r in matrix if any(r)]
            if not matrix:
                return TableData(name=path.stem, origin=rel, source_kind="xlsx", columns=[], rows=[], digest=digest, notes=["empty_sheet"])
            width = max(len(r) for r in matrix)
            cols = _normalize_headers(matrix[0], width)
            rows = [{cols[i]: (r[i] if i < len(r) else "") for i in range(width)} for r in matrix[1:]]
            return TableData(name=f"{path.stem}::{ws.title}", origin=rel, source_kind="xlsx", columns=cols, rows=rows, digest=digest, notes=["backend=openpyxl"])
        finally:
            wb.close()
    cols, rows = _parse_xlsx_stdlib(path)
    return TableData(name=path.stem, origin=rel, source_kind="xlsx", columns=cols, rows=rows, digest=digest, notes=["backend=stdlib_xml"])


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def inspect_sqlite(
    path: Path,
    rel: str,
    queries: list[str],
    row_cap: int = 50000,
) -> tuple[DbInspection, list[TableData]]:
    digest = file_digest(path)
    report = DbInspection(rel_path=rel, digest=digest)
    extracted: list[TableData] = []
    uri = f"file:{quote(str(path.resolve()))}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=10.0)
    except (sqlite3.Error, OSError, ValueError) as exc:
        report.issues.append(f"sqlite_open_failed:{_scrub_path(str(exc))}")
        return report, extracted

    try:
        conn.execute("PRAGMA query_only=ON")
        cur = conn.cursor()
        try:
            qc_row = cur.execute("PRAGMA quick_check(1)").fetchone()
            qc_val = str(qc_row[0]) if qc_row else "unknown"
            if qc_val.lower() != "ok":
                report.issues.append(f"sqlite_corrupt_quick_check:{_scrub_path(qc_val)[:120]}")
        except (sqlite3.Error, OSError) as exc:
            report.issues.append(f"sqlite_integrity_error:{_scrub_path(str(exc))[:120]}")
            return report, extracted
        tbl_rows = cur.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        table_names = [str(r[0]) for r in tbl_rows]
        for tname in table_names:
            qt = _quote_ident(tname)
            try:
                cnt = int(cur.execute(f"SELECT COUNT(*) FROM {qt}").fetchone()[0])
                info = cur.execute(f"PRAGMA table_info({qt})").fetchall()
                cols = [str(c[1]) for c in info]
                decl_types = {str(c[1]): str(c[2] or "") for c in info}
                mixed_types: dict[str, dict[str, int]] = {}
                for c in cols:
                    qc = _quote_ident(c)
                    tcounts = cur.execute(
                        f"SELECT typeof({qc}), COUNT(*) FROM {qt} GROUP BY typeof({qc})"
                    ).fetchall()
                    tmap = {str(k): int(v) for k, v in tcounts}
                    if len([k for k in tmap if k != "null"]) > 1:
                        mixed_types[c] = tmap
                fks = cur.execute(f"PRAGMA foreign_key_list({qt})").fetchall()
                fk_meta = [{"from": str(f[3]), "to_table": str(f[2]), "to_col": str(f[4] or "id")} for f in fks]
                report.tables.append(
                    {
                        "name": tname,
                        "rows": cnt,
                        "columns": cols,
                        "declared_types": decl_types,
                        "mixed_typeof_columns": mixed_types,
                        "foreign_keys": fk_meta,
                    }
                )
                for fk in fk_meta:
                    target_t = fk["to_table"]
                    if target_t not in table_names:
                        report.issues.append(f"fk_missing_target:{tname}.{fk['from']}->{target_t}")
                        continue
                    qtt = _quote_ident(target_t)
                    qf = _quote_ident(fk["from"])
                    qto = _quote_ident(fk["to_col"])
                    try:
                        joined_cnt = int(
                            cur.execute(f"SELECT COUNT(*) FROM {qt} a LEFT JOIN {qtt} b ON a.{qf}=b.{qto}").fetchone()[0]
                        )
                        orphan_cnt = int(
                            cur.execute(
                                f"SELECT COUNT(*) FROM {qt} a LEFT JOIN {qtt} b ON a.{qf}=b.{qto} WHERE a.{qf} IS NOT NULL AND b.{qto} IS NULL"
                            ).fetchone()[0]
                        )
                        report.fk_checks.append(
                            {
                                "child": tname,
                                "parent": target_t,
                                "fk": fk["from"],
                                "base_rows": cnt,
                                "left_join_rows": joined_cnt,
                                "inflation_ratio": round(joined_cnt / max(cnt, 1), 4),
                                "orphan_keys": orphan_cnt,
                            }
                        )
                    except sqlite3.Error as exc:
                        report.issues.append(f"fk_check_failed:{tname}->{target_t}:{exc}")
                fetch_rows = cur.execute(f"SELECT * FROM {qt} LIMIT {int(row_cap)}").fetchall()
                recs = [{cols[i]: ("" if r[i] is None else r[i]) for i in range(len(cols))} for r in fetch_rows]
                notes = [f"sqlite_table={tname}", f"total_rows={cnt}"]
                if cnt > row_cap:
                    notes.append(f"truncated_at={row_cap}")
                if mixed_types:
                    notes.append(f"mixed_typeof={sorted(mixed_types.keys())}")
                extracted.append(
                    TableData(name=f"{path.name}::{tname}", origin=rel, source_kind="sqlite", columns=cols, rows=recs, digest=digest, notes=notes)
                )
            except sqlite3.Error as exc:
                report.issues.append(f"table_read_failed:{tname}:{exc}")

        for idx, q in enumerate(queries):
            qclean = str(q or "").strip()
            if not qclean:
                continue
            head = qclean.lstrip("(").split(None, 1)[0].upper()
            if head not in ("SELECT", "WITH", "PRAGMA"):
                report.issues.append(f"query_{idx}_blocked_non_readonly")
                continue
            try:
                res_cur = cur.execute(qclean)
                qcols = [d[0] for d in (res_cur.description or [])]
                qrows = res_cur.fetchmany(25)
                report.query_outputs.append(
                    {
                        "query": qclean[:240],
                        "columns": qcols,
                        "sample_rows": [{qcols[i]: r[i] for i in range(len(qcols))} for r in qrows],
                        "row_count_shown": len(qrows),
                    }
                )
            except sqlite3.Error as exc:
                report.issues.append(f"query_{idx}_failed:{exc}")
    except (sqlite3.Error, OSError, ValueError) as exc:
        report.issues.append(f"sqlite_inspect_failed:{_scrub_path(str(exc))[:120]}")
    finally:
        try:
            conn.close()
        except Exception:
            pass
    return report, extracted


def _collect_queries(case_obj: dict[str, Any], extra_sql: str | None) -> list[str]:
    out: list[str] = []
    for k in ("sql_query", "query"):
        v = case_obj.get(k)
        if isinstance(v, str) and v.strip():
            out.append(v.strip())
    for k in ("sql_queries", "queries"):
        v = case_obj.get(k)
        if isinstance(v, list):
            for item in v:
                if isinstance(item, str) and item.strip():
                    out.append(item.strip())
                elif isinstance(item, dict) and isinstance(item.get("sql"), str) and item["sql"].strip():
                    out.append(item["sql"].strip())
    if extra_sql and extra_sql.strip():
        out.append(extra_sql.strip())
    return out


def _detect_fingerprints(tables: list[TableData], case_obj: dict[str, Any]) -> list[str]:
    notes: list[str] = []
    for td in tables:
        n = len(td.rows)
        cols_low = " ".join(c.lower() for c in td.columns)
        if n == 1030 and ("cement" in cols_low or "slag" in cols_low or "strength" in cols_low):
            notes.append(f"{td.name}: UCI Concrete snapshot fingerprint (n=1030)")
        elif n == 178 and ("alcohol" in cols_low and "proline" in cols_low):
            notes.append(f"{td.name}: UCI Wine snapshot fingerprint (n=178)")
        elif n == 150 and ("sepal" in cols_low or "petal" in cols_low):
            r35 = str(list(td.rows[34].values())[:4]) if len(td.rows) > 34 else ""
            variant = "bezdek" if ("3.1" in r35 and "1.5" in r35) else "iris-variant"
            notes.append(f"{td.name}: Iris snapshot fingerprint (n=150, variant={variant})")
    if isinstance(case_obj.get("title"), str) and case_obj["title"].strip():
        notes.append(f"case_title={case_obj['title'].strip()[:80]}")
    return notes


def scan_workspace(input_dir: Path, case_path: Path | None = None, extra_sql: str | None = None) -> WorkspacePacket:
    in_dir = input_dir.resolve()
    cpath, c_exists, c_valid, c_obj, c_err = _read_case_file(case_path, in_dir)
    pkt = WorkspacePacket(input_dir=in_dir, case_path=cpath, case_exists=c_exists, case_valid=c_valid, case_obj=c_obj)
    if c_err:
        pkt.warnings.append(_scrub_path(c_err))
    if not in_dir.exists():
        pkt.warnings.append(f"missing_input_dir:{_scrub_path(str(in_dir))}")
        return pkt

    queries = _collect_queries(c_obj, extra_sql)
    # Candidate files: input_dir tree, plus explicit data_file relative to case_path parent if outside
    seen_paths: set[Path] = set()
    candidates: list[Path] = []
    if cpath is not None and cpath.parent.resolve() != in_dir and cpath.parent.exists():
        scan_roots = [cpath.parent.resolve(), in_dir]
    else:
        scan_roots = [in_dir]

    declared_file = c_obj.get("data_file")
    if isinstance(declared_file, str) and declared_file.strip():
        for root in scan_roots:
            cand = (root / declared_file).resolve()
            if cand.is_file() and cand not in seen_paths:
                seen_paths.add(cand)
                candidates.append(cand)

    for root in scan_roots:
        for p in sorted(root.rglob("*")):
            if not p.is_file() or p.resolve() in seen_paths:
                continue
            if any(part.startswith(".") or part == "__pycache__" for part in p.parts):
                continue
            seen_paths.add(p.resolve())
            candidates.append(p.resolve())

    for fp in candidates:
        try:
            rel = str(fp.relative_to(in_dir)).replace("\\", "/")
        except ValueError:
            rel = fp.name
        ext = fp.suffix.lower()
        size = fp.stat().st_size
        try:
            digest = file_digest(fp)
        except OSError as exc:
            pkt.warnings.append(f"hash_failed:{rel}:{exc}")
            continue
        pkt.manifest.append({"path": rel, "bytes": size, "sha256": digest})

        if fp.name.lower() in SKIP_CASE_NAMES or fp.name.lower().endswith("_case.json"):
            if fp.name.lower() in ("case.json", "input.json", "demo_case.json") and size <= 65536:
                ctxt, _ = _decode_bytes(fp.read_bytes())
                for lno, ln in enumerate(ctxt.splitlines(), start=1):
                    ls = ln.strip()
                    low = ls.lower()
                    if any(tok in low for tok in ("synthetic", "demo", "placeholder", "disclaimer", "illustrative", "not real", "fixture", "示例", "合成", "title", "description")):
                        if len(pkt.anchors) < 16:
                            pkt.anchors.append({"source": f"{rel}:L{lno}", "quote": ls[:160]})
            continue
        if ext in SQLITE_EXTS:
            db_rep, db_tables = inspect_sqlite(fp, rel, queries)
            pkt.db_reports.append(db_rep)
            pkt.tables.extend(db_tables)
            pkt.warnings.extend(db_rep.issues)
        elif ext in TABULAR_EXTS:
            try:
                if ext in (".json", ".jsonl"):
                    pkt.tables.append(_parse_json_table(fp, rel))
                elif ext == ".xlsx":
                    pkt.tables.append(_parse_xlsx(fp, rel))
                else:
                    pkt.tables.append(_parse_delimited(fp, rel))
            except Exception as exc:
                pkt.warnings.append(f"parse_failed:{rel}:{type(exc).__name__}:{exc}")
        elif ext in TEXT_DOC_EXTS and size <= 131072:
            txt, _ = _decode_bytes(fp.read_bytes())
            low_name = fp.name.lower()
            if any(k in low_name for k in ("dict", "schema", "field", "glossary", "metadata", "readme", "task")):
                dict_items = parse_data_dictionary(txt, rel)
                if dict_items:
                    pkt.data_dictionary.extend(dict_items)
                    for di in dict_items:
                        if di.get("unit") and di["field"] not in pkt.unit_map:
                            pkt.unit_map[di["field"]] = di["unit"]
            for lno, ln in enumerate(txt.splitlines(), start=1):
                ls = ln.strip()
                if ls and (ls.startswith("#") or ls.startswith("-") or "?" in ls or "？" in ls):
                    if len(pkt.anchors) < 12:
                        pkt.anchors.append({"source": f"{rel}:L{lno}", "quote": ls[:160]})

    for td in pkt.tables:
        for col in td.columns:
            m = UNIT_RE.search(col)
            if m and col not in pkt.unit_map:
                pkt.unit_map[col] = m.group(1).strip()

    pkt.fingerprints = _detect_fingerprints(pkt.tables, c_obj)
    return pkt


def pick_primary_table(pkt: WorkspacePacket) -> TableData | None:
    if not pkt.tables:
        return None
    wanted = pkt.case_obj.get("table") or pkt.case_obj.get("primary_table") or pkt.case_obj.get("data_file")
    if isinstance(wanted, str) and wanted.strip():
        w = wanted.strip().lower()
        for td in pkt.tables:
            if w in td.name.lower() or w in td.origin.lower():
                if td.rows:
                    return td
    nonempty = [td for td in pkt.tables if td.rows]
    if not nonempty:
        return pkt.tables[0]
    return max(nonempty, key=lambda t: (len(t.rows), len(t.columns)))


def sniff_roles(
    td: TableData,
    case_obj: dict[str, Any],
    unit_map: dict[str, str],
    group_override: str | None = None,
    value_override: str | None = None,
    id_override: str | None = None,
) -> dict[str, Any]:
    cols = td.columns
    n = len(td.rows)
    col_stats: list[dict[str, Any]] = []
    for c in cols:
        vals = [str(r.get(c, "")).strip() for r in td.rows]
        non_empty = [v for v in vals if v != ""]
        num_cnt = sum(1 for v in non_empty if _looks_numeric_token(v))
        uniq = len(set(non_empty))
        col_stats.append(
            {
                "name": c,
                "non_empty": len(non_empty),
                "numeric_ratio": round(num_cnt / max(len(non_empty), 1), 4),
                "unique": uniq,
                "unit": unit_map.get(c, ""),
            }
        )

    id_cols: list[str] = []
    explicit_id = id_override or case_obj.get("id_column")
    if isinstance(explicit_id, str) and explicit_id in cols:
        id_cols.append(explicit_id)
    for cs in col_stats:
        low = cs["name"].lower()
        if cs["name"] in id_cols:
            continue
        if any(h == low or low.endswith("_" + h) for h in ID_HINTS) and cs["unique"] >= max(3, int(0.8 * max(n, 1))):
            id_cols.append(cs["name"])

    numeric_cols = [cs["name"] for cs in col_stats if cs["numeric_ratio"] >= 0.7 and cs["name"] not in id_cols]
    cat_cols = [cs["name"] for cs in col_stats if cs["name"] not in id_cols and 2 <= cs["unique"] <= min(15, max(2, n // 2))]

    group_col = group_override or case_obj.get("group_column")
    group_reason = "declared" if isinstance(group_col, str) and group_col in cols else ""
    if not group_reason:
        group_col = None
        for c in cat_cols:
            if any(h in c.lower() for h in GROUP_HINTS):
                group_col = c
                group_reason = "name_hint"
                break
        if group_col is None:
            text_cats = [c for c in cat_cols if c not in numeric_cols]
            if text_cats:
                group_col = text_cats[0]
                group_reason = "categorical_fallback"

    value_col = value_override or case_obj.get("value_column") or case_obj.get("target_column")
    value_reason = "declared" if isinstance(value_col, str) and value_col in cols else ""
    if not value_reason:
        value_col = None
        for c in numeric_cols:
            if c == group_col:
                continue
            if any(h in c.lower() for h in TARGET_HINTS):
                value_col = c
                value_reason = "name_hint"
                break
        if value_col is None:
            cands = [c for c in numeric_cols if c != group_col]
            if cands:
                value_col = cands[-1]
                value_reason = "last_numeric_fallback"

    reg_features = [c for c in numeric_cols if c not in (value_col, group_col)]
    # Exclude value_column from classification CV when predicting derived tiers/grades (e.g. mix_grade from strength_mpa)
    # to prevent target leakage; retain all numeric features on natural species/cultivar tables.
    g_low = (group_col or "").lower()
    v_low = (value_col or "").lower()
    derived_group = any(h in g_low for h in DERIVED_GROUP_HINTS) and not any(h in g_low for h in NATURAL_CLASS_HINTS)
    explicit_target = bool(case_obj.get("target_column")) or any(h in v_low for h in ("strength", "target", "modulus", "response", "outcome", "yield", "score"))
    exclude_val_from_clf = bool(value_col) and (derived_group or (explicit_target and not any(h in g_low for h in NATURAL_CLASS_HINTS)))
    clf_excluded: list[str] = [value_col] if (exclude_val_from_clf and value_col in numeric_cols) else []
    clf_features = [c for c in numeric_cols if c != group_col and c not in clf_excluded]
    if not clf_features and value_col in numeric_cols and value_col != group_col:
        # Fallback if dataset only has 1 numeric column
        clf_features = [value_col]
        clf_excluded = []
    task_mode = "grouped_and_multivariate" if (group_col and len(numeric_cols) >= 2) else ("regression" if len(numeric_cols) >= 2 else "descriptive")

    return {
        "primary_table": td.name,
        "origin": td.origin,
        "source_kind": td.source_kind,
        "sha256": td.digest,
        "n_rows": n,
        "n_columns": len(cols),
        "columns": col_stats,
        "id_columns": id_cols,
        "numeric_columns": numeric_cols,
        "group_column": group_col,
        "group_reason": group_reason or "none",
        "value_column": value_col,
        "value_reason": value_reason or "none",
        "regression_features": reg_features,
        "classification_features": clf_features,
        "classification_excluded_leak_cols": clf_excluded,
        "task_mode": task_mode,
        "table_notes": td.notes,
    }
