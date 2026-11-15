# SQLDiagnose: Project Status and Roadmap

Audit date: 15 November 2026. This is a handoff and prioritized backlog, not a claim that every feature was exhaustively tested. The current repository is a substantial research prototype and local demo. It is not yet ready for an untrusted shared deployment or a final paper submission. Agree with the project owner on which production and research goals are in scope before estimating a release date.

## Start here

1. Read this handoff, then `README.md`, `docs/DEMO.md`, `data/processed/dataset_report.md`, and `reports/evaluation_report.md`.
2. Set up the project using `make setup`, `make model`, and `make api`; open `http://localhost:8000`. `make data` downloads Spider data and is needed to execute queries against example databases and reproduce the full evaluation. The generator downloads on its first request. Check `/api/v1/health` for model and data availability.
3. Run `make test`, `make lint`, and, after fixing item P1 below, `make e2e`. Avoid exposing the API publicly while the security work below is open.
4. Work through the prioritized tasks, adding focused regression tests. Keep the owner informed when a task changes the intended scope or research claims.

The current local workspace contains raw data and trained models, but `data/raw/`, `models/checkpoints/`, `data/workspace/`, frontend build/dependencies, and some course materials are ignored by Git. A fresh clone does not automatically contain them. `make model` downloads the released classifier; verify availability and integrity when setting up a new environment. Do not commit user databases, credentials, or local workspace data.

## What is implemented

- **Analyzer:** SQLite compilation against an empty schema and sqlglot rules detect syntax, name, type, ambiguity, policy and selected semantic issues. It does not execute the user's query during diagnosis.
- **Diagnosis and repair:** the analyzer and optional classifier are combined; candidate repairs are re-analyzed, including multi-step fixes. A policy denial is reported rather than repaired.
- **Models and training:** schema-aware CodeBERTa classifier, confidence and token attributions, Qwen and T5 SQL generators, configurable training and evaluation pipelines. The analyzer remains usable without the classifier checkpoint.
- **Data and evaluation:** Spider-based, analyzer-filtered mutations and database-disjoint splits; baseline, classification, repair, policy, NL-to-SQL, calibration, significance and latency reports.
- **Interfaces:** FastAPI, CLI, React UI for diagnosis, questions, batch checks, schema imports, query execution, history, research results and status. SQLite query execution has read-only controls, a timeout and row limits. Live PostgreSQL/MySQL schema import is optional.
- **Delivery:** Docker, Compose, a Hugging Face Space deployment script, demo tunnel, Python/frontend tests and CI. The generator job queue is in-process and single-worker.
- **Paper:** `reports/paper_draft.md` contains an end-to-end research draft. A more complete IEEE-style LaTeX, HTML and PDF package exists locally in `reports/ieee/`, but that directory is ignored by Git and may not be present in a clone. `docs/references/` contains supporting reference PDFs; local course case-study files are also ignored.

## Known fixes and prioritized project backlog

Each task below includes an expected result. The P0/P1 labels express priority for this handoff, not an existing project policy.

### P0 — before shared or untrusted use

- [ ] **Enforce access policies during execution.** `deployment/api/routes.py` `/execute` calls `services/executor.py` without applying a policy; `frontend/src/components/QueryRunner.tsx` sends no policy. Diagnosis restrictions therefore do not prevent data being returned. Decide with the owner whether policies are a security boundary or a diagnostic simulation. For a security boundary, use authenticated, server-controlled policy and enforce table/column permissions in SQLite's authorizer, including views, aliases and `SELECT *`; fail closed. Test direct API calls, saved schemas, table/column restrictions, joins and indirect access. Client-supplied policy alone is not authorization.
- [ ] **Add authentication and workspace authorization for shared use.** `X-Client-Id` is a caller-provided identifier, not a secret or login. Ensure one user cannot enumerate or access another user's schemas, history, database files or jobs, and define retention/deletion rules. Test cross-user access through direct API requests.
- [ ] **Secure live database introspection.** `configs/api_config.yaml` enables it by default; it accepts user-directed hosts. Disable it by default for shared deployments or implement authentication, an approved destination policy, DNS/IP and network controls, connection timeouts, and safe error handling. Compose already disables it. Test internal addresses and redirects/resolution as appropriate.
- [ ] **Bound resource consumption.** CSV and SQLite upload routes call `file.read()` before their size checks; CSV is parsed into memory and the upload path does not apply the batch size cap. Add streaming byte limits, CSV row limits, request-size limits, rate limits and sensible query/schema bounds. Test rejection before excessive memory use and preserve clear error responses.

### P1 — fix reliability and misleading behavior

- [ ] **Fix local Playwright startup.** `frontend/playwright.config.ts` sets `cwd: '..'` while running `../.venv/bin/python`; `npm --prefix frontend run e2e` failed with executable not found. Correct the path or use a portable interpreter strategy. Confirm both automatic startup and `E2E_BASE_URL` against an already running server, including CI.
- [ ] **Explain verification accurately.** A verified repair passes this analyzer; it is not proof of intended meaning, engine compatibility, or safety. Make this explicit in UI, README, demo and paper, show changed SQL, and let users review before execution. Revisit absolute claims such as the demo's suggestion that the engine never guesses when intent is unclear.
- [ ] **Increase integration coverage.** Existing CI uses lightweight dependencies without real checkpoints or Spider data; its NL-to-SQL browser test stubs the generator. Add an opt-in, appropriately resourced integration workflow for the actual classifier, generator, sample database, policy enforcement, uploads and Docker. Document what is mocked and what remains manual.
- [ ] **Make setup reproducible.** Python dependencies are mostly lower bounds, so new releases may change behavior. Record a tested lock/constraints file and supported Python/Node versions; test clean installation, model download/checksum, frontend build, API and Docker. Record any platform-specific requirements.
- [ ] **Improve background jobs.** `services/jobs.py` keeps jobs in memory, expires finished jobs, supports cancelling queued jobs only and requires one process. For a multi-user/restart-resilient deployment, add a persistent queue, ownership, timeouts, cancellation and recovery, and test restart/concurrency behavior. A single-process demo can retain the current design if documented.

### P2 — product and research improvements

- [ ] Improve `UNKNOWN_COLUMN` recall, datatype repairs and semantic repairs; collect error examples and compare against a fixed held-out benchmark. Show uncertainty and require review for ambiguous changes.
- [ ] Improve NL-to-SQL schema linking, generation latency and intent accuracy; compare quality and resources before changing models. Evaluate on more than one benchmark and realistic user questions.
- [ ] Add dialect-specific validation and tests using real PostgreSQL/MySQL engines; document unsupported syntax and differences from SQLite. DDL import in multiple dialects does not mean full execution/validation support for them.
- [ ] Add operational logging, monitoring, health/readiness, workspace backup/retention, dependency security checks, deployment documentation and measured capacity limits. Avoid logging credentials and sensitive queries by default.
- [ ] Review accessibility, keyboard flows, responsive layout, error messages, large-schema performance and browser coverage. Add targeted tests based on observed issues.

## Paper status, evidence and remaining work

### Existing results (reported, not independently reproduced in this audit)

`reports/evaluation_report.md` reports a balanced test split of 1,400 synthetic queries from 20 unseen Spider databases. The schema-aware classifier reports 87.4% accuracy and 87.6 macro-F1; TF-IDF reports 53.1% and 51.3. Repair is analyzer-verified on 87.9% of 1,200 erroneous test queries and structurally matches the source in 63.4%. On 150 Spider-dev questions, Qwen's reported execution accuracy rises from 40.0% to 54.7% after verification/selection/repair, while analyzer validity rises from 54.0% to 88.0%. Classifier mean CPU latency is reported as 333 ms. These are specific experimental results, not general performance guarantees.

The repair metric called exact recovery normalizes aliases and literal values in `evaluation/evaluate.py`; it is structural matching under that normalization, not byte-for-byte or guaranteed semantic equivalence. Permission accuracy is evaluated on 400 generated policy/query pairs; this is separate from security enforcement in `/execute`.

### Paper checklist

- [ ] **Choose and preserve the authoritative manuscript.** Compare `reports/paper_draft.md` with the locally ignored `reports/ieee/SQLDiagnose_IEEE.tex`, HTML and PDF. Confirm with the owner which is the submission source, put the agreed source and build instructions in an accessible shared location, and regenerate derived PDF/HTML from that source. The renderer `reports/ieee/render.cjs` renders HTML to PDF, so the LaTeX and HTML can diverge; it also overwrites the architecture figure.
- [ ] **Reconcile reproducibility.** The Markdown draft evaluates `codeberta-small/best`, while README/Makefile identify `codeberta-small-ft/best` as the released final model. The draft describes about seven hours of training, while the IEEE LaTeX states 727 + 164 minutes. Check the actual logs and checkpoint provenance, fix the commands and times in all versions, record seed, package versions, hardware, data/checkpoint hashes and cache settings, and reproduce into a separate output directory to avoid overwriting published results.
- [ ] **Describe the schema ablation precisely.** `evaluation/evaluate.py` evaluates the same schema-trained checkpoint with its schema omitted; it does not train a separate query-only model. Label it as an inference-time removal ablation, or train and report an independent query-only baseline before calling it a query-only model. Interpret the comparison accordingly.
- [ ] **Strengthen independent validation.** Analyzer-generated labels are not independent ground truth. The 96.5% pass rate on human-written Spider queries alone does not establish that every flagged query is genuinely wrong or measure false negatives. Audit a representative sample with independent human labels and adjudication; report sampling, disagreements, false positives/negatives and confidence intervals. Avoid unsupported claims that all flagged queries are genuine errors.
- [ ] **Improve generalization evidence.** Evaluate naturally occurring user/model errors and, if in scope, BIRD or another external dataset; use database-disjoint splits and disclose distribution shifts, sample sizes and data licenses. Add a real-engine dialect comparison if claiming support beyond SQLite-based checks.
- [ ] **Assess intended-query correctness.** Report analyzer validity separately from structural recovery and execution/semantic correctness. Consider multiple test databases or test-suite evaluation to reduce accidental result matches; manually inspect representative wrong-but-valid repairs and NL-to-SQL outputs.
- [ ] **Complete experimental comparisons where justified.** The historical `docs/design/execution_roadmap.md` proposed BIRD, further model and focal-loss comparisons, Wilcoxon tests, eight-model latency/accuracy plots and an under-100 ms end-to-end target. Current work includes TF-IDF, an inference-time schema removal comparison, confidence intervals and McNemar tests; do not present the other proposed items as completed. Agree which are necessary for the target venue; report measured latency without claiming the original target was met.
- [ ] **Finish publication review.** Check all citations, related-work claims, figures, captions, table units, statistical assumptions, limitations, dataset/model licenses and reproducibility instructions. Confirm attribution methods and avoid treating attributions as causal explanations. Define a target venue, template, authorship, contribution statements and submission checklist with the owner.

The original documents under `docs/design/` are historical plans, not the authoritative description of the implementation. Some planned choices changed (React instead of Streamlit, analyzer-confirmed labels, policy class outside the classifier). Do not assume every original milestone is a current requirement.

## Repository map: where to work

| Area | Purpose and main files |
|---|---|
| Root | `README.md` usage and architecture; `Makefile` setup, training, test and deployment commands; `cli.py` CLI; `requirements*.txt` dependencies; `.github/workflows/tests.yml` CI; `.gitignore` and `.dockerignore` packaging rules. |
| `analysis/` | `analyzer.py` error checks and priority; `schema.py` schema representation, SQLite schema creation and policy handling. |
| `repair/` | `repair_engine.py` candidate generation, ranking and iterative verification. |
| `models/` | `classifier.py` schema serialization and classifier; `generator.py` Qwen/T5 generation; `domain/` labels, entities and interfaces. Checkpoints are local/ignored. |
| `services/` | `diagnosis.py` fusion; `nl2sql.py` generation/verification; `executor.py` read-only SQLite execution; `jobs.py` in-memory queue; `schema_registry.py` bundled/inline schemas; `workspace.py` SQLite history and saved schemas. |
| `deployment/` | `api/main.py` app, config and frontend serving; `api/routes.py` endpoints; `api/schemas.py` request/response models; Docker, Compose and Hugging Face image. |
| `frontend/` | `src/pages/` user workflows; `components/` editor, results, schema browser and execution; `state/` shared database/policy, theme and session; `lib/` API/types and utilities; `e2e/` Playwright; package/config files for build, lint and tests. |
| `data_pipeline/` | `spider.py` download/load; `mutator.py` errors; `sql_text.py` span editing; `build_dataset.py` generation/splits; `schema_parser.py` DDL, SQLite and live imports. |
| `data/` | `processed/` tracked splits, schemas, policy set and dataset report; `raw/` downloaded Spider data and `workspace/` local user data are ignored. |
| `training/`, `configs/`, `utils/` | Training loop, optimizer/loss options and seed management; YAML defaults for training and API. `notebooks/train_codebert_gpu.ipynb` is the GPU training route. |
| `evaluation/`, `reports/` | Metrics, baseline, attribution, evaluation pipeline; machine-readable results, figures, generated evaluation report and Markdown paper. `reports/cache/` contains generator evaluation caches; ensure they match the experiment before reuse. Locally ignored `reports/ieee/` holds another manuscript package. |
| `tests/` | Python tests for analysis, repair, data, schema, services and API; frontend unit/component tests live under `frontend/src/`. |
| `docs/`, `scripts/` | Demo instructions, screenshots, reference PDFs, historical design notes; model download, tunnel and Hugging Face deployment scripts. Local `docs/case_study/` is ignored course material. |

## Verification recorded for this audit

- `.venv/bin/python -m pytest -q`: **150 passed**.
- `npm --prefix frontend test`: **14 passed** in two files.
- `npm --prefix frontend run lint` and `npm --prefix frontend run typecheck`: **passed**.
- `npm --prefix frontend run e2e`: **failed before tests started** because the configured Python path was not found; browser behavior was not verified in this run.
- Full training, model/generator inference, Docker build, a clean clone, published figures and paper results were not independently reproduced during this audit. Passing tests does not prove all features are correct or secure.

## Suggested handoff deliverables

For each completed item, submit a small change with its issue description, implementation, focused tests, commands/results and documentation updates. For paper changes, include experiment configuration, data/checkpoint versions, raw outputs and a concise explanation of any changed claim. Before marking the overall project complete, the owner should approve an explicit scope and acceptance criteria for the demo, any shared deployment, and the target paper venue.
