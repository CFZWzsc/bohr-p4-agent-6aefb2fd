---
name: strata-sci-pipeline
description: Single-command scientific data analysis for CSV, TSV, JSON, XLSX, headerless snapshots, and read-only SQLite databases with zero-imputation QC, hypothesis tests, OLS diagnostics, leak-guarded CV, Okabe-Ito SVG figures, and complete result.json.
---

# Strata Scientific Pipeline

## Core Boundaries

- **Run the CLI directly**: Do NOT read `SUBMISSION.md` or any `/skills/weekly-skill/scripts/*.py` source code before or after running.
- **Stop immediately on `DONE_STOP_NOW`**: Do NOT inspect generated files, re-read package docs, or run extra verification commands after stdout prints `"signal": "DONE_STOP_NOW"` — summarize `final_summary` and end your turn immediately.
- Run `/skills/weekly-skill/scripts/run_skill.py` directly on `/input`.
- Treat `/input` as strictly read-only source truth.
- Never impute missing values silently or coerce genuine zeros to missing.
- Never drop duplicates or outliers without explicit audit flags.
- Use `/app/work/strata_v4_*` only for intermediate files.
- Never emit host absolute drive paths in JSON or Markdown outputs.
- Never fabricate directories from prose-style contract notes.
- All CLI entrypoints wrap `main()` in `try/except` and always exit `0`.

## Single-Command Execution

**Run the single command below right away and write your final answer directly from its `final_summary` stdout JSON — STOP immediately once it prints `"signal": "DONE_STOP_NOW"`.**

All deliverable sizes, missing keys (`[]`), 64-hex SHA-256 checks, host-path scrub, and figure parity are already verified inside stdout JSON, so no post-run file verification is needed.

```bash
python3 -B /skills/weekly-skill/scripts/run_skill.py --input /input --work /app/work --output /app/output/result.json
```

Optional CLI flags:
- `--case <path>`: explicit `case.json` or `input.json` path.
- `--sql "SELECT ..."`: extra read-only SQLite `SELECT`/`WITH`/`PRAGMA` query.
- `--group-col`, `--value-col`, `--id-col`: explicit role overrides.
- `--selftest`: run built-in verification suite.

Stdout fields returned immediately:
- `signal`: `"DONE_STOP_NOW"` and `next_action`: `"STOP_AND_SUMMARIZE"`
- `final_summary`: `case_id`, `status`, `primary_table`, `shape`, `summary`, `key_stats`
- `deliverables_verified`: `{filename: bytes}` map under `/app/output/`
- `missing_contract_keys`: `[]` when all contract keys are populated
- `all_sources_sha256_64hex`: 64-hex SHA-256 manifest verification boolean
- `host_path_leak`: `false` when host paths are scrubbed clean
- `parity_summary`: `figure_max_abs_diff`, `points_checked`, `imputation_applied`

## Six-Stage Pipeline

- `01_ingest` (`tabular_reader.py`): read-only SQLite, `PRAGMA quick_check(1)`, corrupt-DB tolerance, `typeof()` audit, FK orphan/inflation check, data-dictionary parsing, UTF-8/GB18030/Latin-1 decoding, headerless detection, SHA-256 manifest.
- `02_profile` (`tabular_reader.py`): role inference for ID, group, target, regression, and classification features; excludes `value_column` on derived tiers/grades to prevent leakage.
- `03_clean` (`analytics_core.py`): 6-bucket zero-imputation QC (`valid_nonzero`, `true_zero`, `null_or_empty`, `sentinel_missing`, `left_censored_lod`, `non_numeric_string`), duplicate and Tukey `1.5×IQR` / Modified-Z flags; blank invalid numeric cells in `cleaned.csv`, raw strings in `cleaning_audit.csv`.
- `04_stats` (`analytics_core.py`): Shapiro/skewness, Brown-Forsythe Levene, Student-`t` 95% CIs, Welch `t`/MWU/ANOVA/Welch ANOVA/Kruskal-Wallis, dual Holm & BH-FDR posthoc with Hedges' `g` 95% CIs, Pearson/Spearman, OLS (HC3 SE, VIF, BP, Shapiro, Cook's D), collinearity pairs (`|r| >= 0.90`), fold-local K-Fold/Stratified CV with dedup leakage control and confusion matrices, and 3-way sensitivity ablation.
- `05_figure` (`artifact_pack.py`): Okabe-Ito multi-panel `figure.svg`, optional 300-DPI PNG/PDF, and `figure_data_check.json` (`max_abs_diff = 0.0`).
- `06_report` (`artifact_pack.py`): `report.md` (`Status: complete`), standalone `reproduce_analysis.py` (writes `/app/work/strata_v4_repro_verify.json`), `stages/01..06.json`, `provenance.json`, and minified `result.json` (`100..19,000` B).

## Outputs (`/app/output/`)

- `result.json`: `status="complete"`, top-pinned `case_id`, `status`, `report_path`, `figure_path`, `repro_script_path`.
- `report.md`: human-readable report with `Status: complete` and SHA-256 manifest.
- `cleaned.csv`, `cleaning_audit.csv`, `stats_summary.csv`, `correlations.csv`, `cv_metrics.csv`.
- `figure.svg` (plus optional `figure.png`/`figure.pdf`) and `figure_data_check.json`.
- `reproduce_analysis.py`, `provenance.json`, and `stages/01_ingest.json` .. `06_report.json`.

## Graceful Degradation & Safety

- Corrupt/anomalous SQLite: caught safely; healthy files still complete.
- Small sample / zero variance: skips inference honestly via `cannot_determine`.
- Optional packages (`openpyxl`, `numpy`, `scipy`, `sklearn`, `matplotlib`) degrade to stdlib.
- Empty/unreadable input: exits `0` honestly with zero fabricated data.
- Fixed deterministic `seed=42` with fold-local standardization.
- Zero-imputation invariant: `imputation_applied=false` across all outputs.

## Optional Post-Run Footer

Not needed for standard runs. To merge optional `/app/work/strata_v4_synthesis.json` or `/app/work/strata_v4_report_draft.md` (`<= 8,000` B each):

```bash
python3 -B /skills/weekly-skill/scripts/run_skill.py finalize --work /app/work --output /app/output/result.json --autofix
```

Exits `0` with `"signal": "DONE_STOP_NOW"` and keeps existing outputs intact even when optional files are absent.
