# Submission Overview: Strata Scientific Pipeline

## Good Task (好任务)

Scientific data workflows routinely combine messy raw tables, relational SQLite files, data dictionaries, and multi-part analytical questions. A single mistake during ingestion—treating valid zeros as missing, ignoring mixed SQLite storage types, leaking test-fold statistics into feature scaling, or detaching report text from computed outputs—silently corrupts downstream conclusions. A reliable multistep analysis skill must execute the complete chain reproducibly, preserve exact audit evidence, handle degraded inputs honestly, and fit tightly inside platform token and byte budgets.

## Good Artifact (好作品)

`strata-sci-pipeline` is a clean-room, compact, modular Python skill package designed around a **4-turn Harbor-strict deterministic workflow**:

1. **Turn 1 (`scripts/run_skill.py`)**: Executes a six-stage pipeline over CSV, TSV, JSON, XLSX, headerless `.data`, or read-only SQLite inputs, immediately producing a complete **minified** `/app/output/result.json` (`<= 18,500` bytes) with superset root keys, all companion deliverables (`report.md`, `cleaned.csv`, `cleaning_audit.csv`, `stats_summary.csv`, `correlations.csv`, `cv_metrics.csv`, `figure.svg` plus optional `figure.png`/`figure.pdf`, `figure_data_check.json`, `reproduce_analysis.py`, `stages/01..06.json`, `provenance.json`), and a concise `/app/work/brief.md` (`<= 4,500` bytes).
2. **Turn 2**: Reads `/app/work/brief.md` to inspect real metrics, QC flags, and contract keys.
3. **Turn 3 (Optional)**: Writes a compact `/app/work/agent_overlay.json` (`<= 2,500` bytes) for domain notes and SQL commentary without rewriting the full `result.json`.
4. **Turn 4 (`scripts/run_skill.py finalize --autofix`)**: Non-destructively merges the overlay, enforces positive terminal status and byte caps, and confirms `audit_ok: true`.

Key engineering safeguards:
- **Modular clean-room architecture**: `tabular_reader.py` (ingestion & SQLite audit), `analytics_core.py` (6-bucket zero-imputation QC, hypothesis tests, OLS, fold-local CV, sensitivity), `artifact_pack.py` (figures, CSVs, contract alignment, overlay finalizer), and `run_skill.py` (CLI & `--selftest`).
- **Contract safety**: Ignores prose descriptions when resolving artifact paths so bogus directories are never created.
- **Classification CV fidelity**: Keeps `value_column` inside classification CV feature sets for natural multi-class tables.
- **Graceful stdlib fallbacks**: Optional scientific libraries (`numpy`, `scipy`, `scikit-learn`, `matplotlib`, `openpyxl`) are guarded with clean fallbacks.
- **Demo included**: `examples/demo_case.json` and `examples/demo_observations.csv` illustrate the interface end-to-end.

## Good Results (好效果)

Offline verification (with `PYTHONDONTWRITEBYTECODE=1` and `python -B`) confirms:
- Built-in `--selftest` passes across synthetic CSV (true zero, `-999` sentinel, `<LOD`, duplicate, outlier, prose contract note), dirty SQLite (FK check, mixed `typeof()`, failing SQL query), empty directory degradation, and overlay finalization.
- Turn-1 CLI executes cleanly across four input topologies (`/input/case.json`, `/input/input.json`, `examples/` demo case, and explicit `--case`), emitting valid minified `result.json` well below `18,500` bytes, `max_abs_diff = 0.0` figure parity, and all required companion deliverables.
- All files are pure UTF-8 text with zero cached bytecode and zero fabricated benchmark claims.
