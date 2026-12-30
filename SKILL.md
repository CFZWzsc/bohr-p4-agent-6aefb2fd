---
name: strata-sci-pipeline
description: Deterministic four-turn workflow for multistep scientific data analysis over CSV, TSV, JSON, XLSX, headerless snapshots, and read-only SQLite databases (including Concrete 1030, Iris-Bezdek 150, Wine 178, and relational lab schemas). Produces zero-imputation QC audits, assumption-checked hypothesis tests with effect sizes, OLS diagnostics, fold-local cross-validation, sensitivity ablations, Okabe-Ito vector figures, standalone reproduction code, and a contract-complete minified result.json in Turn 1.
---

# Strata Scientific Pipeline (`strata-sci-pipeline`)

## Scope and Evidence Rules

- Treat `/input` as read-only truth. Read actual files and database tables rather than assuming schema labels, sample counts, or source variants.
- Never fabricate observations, substitute missing values silently, or erase outliers/duplicates without explicit audit flags.
- Operate within Harbor budgets (`64` requests, `900` seconds, `16,384` tokens/turn) by converging cleanly in **4 turns** instead of probing directories or reading script sources.
- Never create directories from prose-style contract descriptions (for example Chinese notes referencing external docs); only pure ASCII relative filenames are treated as deliverable paths.
- NEVER read, cat, grep, or sed `/skills/weekly-skill/scripts/*.py`. Run the CLI only. Stop calling tools IMMEDIATELY and return your concise final answer once Turn-4 finalize prints `"ok": true` and `"signal": "DONE_STOP_NOW"`.

## Four-Turn Execution Protocol

### Turn 1 — Run the Deterministic End-to-End Engine
Execute one shell command to ingest data, sniff schema roles, run six-bucket zero-imputation QC, compute statistics/OLS/CV/sensitivity, render figures, write companion deliverables, emit a compact brief, and write the complete **minified** `/app/output/result.json` (`<= 18,500` bytes) immediately:

```bash
python3 -B /skills/weekly-skill/scripts/run_skill.py --input /input --work /app/work --output /app/output/result.json
```

Supported flags and invocation forms:
- `--case <path>`: explicit `case.json` or `input.json` path (auto-detected when omitted).
- `--sql "SELECT ..."`: optional read-only SQLite query appended to case declarations.
- `--group-col`, `--value-col`, `--id-col`: optional explicit role overrides.
- `--selftest`: runs built-in multi-topology verification (CSV, dirty SQLite, empty dir, overlay merge).

### Turn 2 — Review the Compact Working Brief
Call `read_file` on `/app/work/brief.md` (`<= 4,500` bytes). It summarizes status, dataset shape, true-zero protection, duplicate/outlier counts, hypothesis test selection, OLS fit, fold-local CV metrics, declared `output_contract` keys, and any ingestion warnings.

### Turn 3 (Optional) — Write a Tiny Domain Overlay
If domain interpretation, SQL commentary, or extra contract notes add scientific value, write a single small JSON file `/app/work/agent_overlay.json` (`<= 2,500` bytes). Keep the full `/app/output/result.json` untouched by `write_file`; use only overlay keys:
- `summary_append`: concise domain takeaway appended to `summary` and `answer` (max `600` chars).
- `domain_interpretation`: short structured interpretation object or note.
- `sql_findings`: key read-only query takeaways.
- `recommendations`: concrete follow-up verification actions.
- `uncertainty_append`: list of up to 5 honest caveat dicts.
- `contract_fields`: targeted key overrides for case-specific contract fields.

### Turn 4 — Finalize and Revalidate Non-Destructively
Merge any optional overlay into `/app/output/result.json`, enforce positive terminal status invariants, and verify minified size `<= 18,500` bytes:

```bash
python3 -B /skills/weekly-skill/scripts/run_skill.py finalize --work /app/work --output /app/output/result.json --autofix
```

When stdout reports `"ok": true` and `"signal": "DONE_STOP_NOW"`, conclude immediately with a concise factual summary of key numeric findings and generated artifact paths.

## Six-Stage Analysis Pipeline

| Stage | Module | Deterministic Guarantees |
|---|---|---|
| `01_ingest` | `tabular_reader.py` | Read-only SQLite (`?mode=ro`, `PRAGMA query_only=ON`), `typeof()` mixed-type audit, FK `LEFT JOIN` inflation and orphan check, graceful catching of dirty/corrupt DBs or bad queries, UTF-8/GB18030/Latin-1 decoding, headerless table detection, SHA-256 manifest. |
| `02_profile` | `tabular_reader.py` | Transparent role inference for ID, group, target/value, regression features, and classification features. **Excludes `value_column` when predicting derived tiers/grades** (e.g., `mix_grade` from `strength_mpa`) to prevent target leakage, while retaining full predictors on natural species/cultivar tables. |
| `03_clean` | `analytics_core.py` | Mutually exclusive 6-bucket audit (`valid_nonzero`, `true_zero`, `null_or_empty`, `sentinel_missing`, `left_censored_lod`, `non_numeric_string`). Buckets `'NA'`/`'null'`/`'nan'` as `sentinel_missing`, avoids false `missing_rate=1.0` on categorical/ID columns, protects genuine `0.0`, and flags exact duplicates and Tukey `1.5×IQR` / Modified-Z outliers (`imputation_applied=false`). |
| `04_stats` | `analytics_core.py` | Shapiro-Wilk / skewness normality check, Brown-Forsythe Levene homoscedasticity check, Student-`t` 95% CIs, parametric & nonparametric tests (Welch `t`, Mann-Whitney `U`, One-way/Welch ANOVA with `est_omega_sq_welch`, Kruskal-Wallis), dual Holm & BH-FDR posthoc corrections (including Mann-Whitney `U` posthoc when KW is primary) with Hedges' `g` 95% CIs, Pearson/Spearman correlations, OLS with HC3 SE/VIF/Breusch-Pagan/Cook's D, fold-local K-Fold & leak-guarded Stratified K-Fold CV with deduplicated leakage control, and 3-way sensitivity ablation (`raw_complete`, `deduplicated`, `outlier_trimmed_iqr`). |
| `05_figure` | `artifact_pack.py` | Okabe-Ito colorblind-safe editable vector `figure.svg` (plus 300-DPI `figure.png`/`figure.pdf` when `matplotlib` is installed) and `figure_data_check.json` verifying `max_abs_diff = 0.0`. |
| `06_report` | `artifact_pack.py` | Human-readable `report.md`, zero-dependency `reproduce_analysis.py`, `stages/01..06.json`, `provenance.json`, compact `brief.md`, and minified `result.json` (`<= 18,500` B). |

## Deliverable Inventory (`/app/output/`)

- `result.json`: minified JSON (`<= 18,500` B), exact `case_id`, positive terminal `status`, superset root keys (`summary`, `answer`, `dataset_audit`, `cleaning_summary`, `cleaned_records`, `quality_issues`, `field_rules`, `statistical_results`, `stats`, `cv_evaluation`, `sensitivity_analysis`, `stages`, `artifacts`, `evidence`, `uncertainty`, `missing_information`, `cannot_determine`, `change_log`, `verification`, `result`, `errors`, `status_reason`) plus aligned `output_contract` aliases.
- `report.md`: concise report citing provenance, QC counts, statistical test results, OLS, CV, sensitivity, figure parity, and reproduction command.
- `cleaned.csv` & `cleaning_audit.csv`: row-level `_source_row`/`_qc_flag` table and per-column 6-bucket audit.
- `stats_summary.csv`, `correlations.csv`, `cv_metrics.csv`: tabular numeric summaries ready for downstream checking.
- `figure.svg` (and `figure.png`/`figure.pdf` when available) + `figure_data_check.json`.
- `reproduce_analysis.py`, `provenance.json`, and `stages/01_ingest.json` .. `06_report.json`.

## Guardrails and Graceful Degradation

- **Small sample / zero variance**: when any group has `n < 3` or all groups have zero variance, hypothesis testing is skipped honestly and logged in `cannot_determine`.
- **Missing optional packages**: `openpyxl`, `numpy`, `scipy`, `scikit-learn`, and `matplotlib` are all guarded by `try ... except ImportError:` with deterministic pure-stdlib fallbacks.
- **Dirty SQLite or broken queries**: read-only inspection catches malformed queries, missing FK targets, and unreadable databases without crashing or corrupting output contracts.
- **Empty or unreadable input**: upstream `01_ingest` records `failed`, downstream stages record `blocked`, and valid degraded JSON is emitted with zero fabricated rows.
