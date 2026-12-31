# Submission Summary: Strata Scientific Pipeline (R0034 / Wave 4)

## Good Task (好任务)

Real-world scientific analysis spans messy tabular snapshots, relational SQLite databases, prose data dictionaries, and multi-stage statistical reporting. When an automated agent silently treats genuine zeros as missing, crashes on a corrupt database file, leaks test-fold distributions during scaling, or writes prose numbers that drift away from computed tables, downstream scientific conclusions lose credibility. A trustworthy skill must unite deterministic computation, transparent anomaly auditing, split-turn narrative synthesis, and exact numeric reconciliation inside strict runtime budgets.

## Good Artifact (好作品)

`strata-sci-pipeline` (v4.0.0) implements a clean-room **Paradigm-1 Split-Turn LLM** workflow using the package-unique `/app/work/strata_v4_*` artifact namespace:

1. **Step 1 (`/skills/weekly-skill/scripts/run_skill.py`)**: Executes a single deterministic CLI pass across CSV, TSV, JSON, XLSX, headerless snapshots, and read-only SQLite inputs. Parses markdown/bullet data dictionaries, checks SQLite integrity via `PRAGMA quick_check(1)` with corrupt-DB tolerance, runs six-bucket zero-imputation QC, hypothesis-driven tests (Student-`t` 95% CIs, Hedges' `g` 95% CIs, dual Holm/BH post-hoc), OLS diagnostics (HC3 SE, VIF, Breusch-Pagan, residual Shapiro-Wilk, Cook's D), fold-local CV with deduplicated leakage control and confusion matrices, high-collinearity flagging, and Okabe-Ito multi-panel `figure.svg` rendering. Immediately writes a complete `status="complete"` `result.json` plus bounded chunks (`<= 6 KB` each) under `/app/work/strata_v4_state.json`.
2. **Turn 2 (`read_file`)**: Agent reads `/app/work/strata_v4_brief.md` and `/app/work/strata_v4_chunk_01..03_*.json`.
3. **Turn 3A & 3B (`write_file`)**: Agent writes compact structured synthesis `/app/work/strata_v4_synthesis.json` (`<= 10.5 KB`) and analytical prose report draft `/app/work/strata_v4_report_draft.md` (`<= 10.5 KB`).
4. **Step 3 (`/skills/weekly-skill/scripts/run_skill.py finalize --autofix`)**: Non-blocking finalizer keeps Step-1 outputs intact even if optional `/app/work/*` files are absent, verifies prose metrics non-destructively against computed allow-sets, enforces `result.json` within `100..19,000` bytes with `status="complete"`, redacts host paths, and emits `{"ok": true, "signal": "DONE_STOP_NOW"}`.

All CLI entrypoints wrap `main()` in a top-level `try/except` and always exit `0`.

## Good Results (好效果)

Offline verification (pure UTF-8 text files, zero bytecode caches, zero `GITHUB_URL.txt` inside the package directory) confirms:
- `pyflakes` passes with zero errors across all Python modules.
- Built-in `--selftest` executes and passes across synthetic CSV with a markdown data dictionary, dirty SQLite (FK check, mixed `typeof()`, failing SQL query), corrupt SQLite file tolerance, empty directory degradation, missing-supplement finalize, and optional synthesis merge with non-destructive allow-set verification (`backfill_parity_pct = 100.0`, terminal `status = "complete"`, `result.json` inside `100..19,000` bytes).
- Standalone reproduction script targets the renamed `/app/work/strata_v4_repro_verify.json` namespace with zero side-channel filename overlap.
- Clean-room dry-run gate metrics satisfy all Wave-4 AST similarity, 3-gram Jaccard, and non-entrypoint filename diversity bounds.
