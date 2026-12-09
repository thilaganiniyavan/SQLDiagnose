# Verified SQL Error Diagnosis and Repair with Schema-Aware Code Transformers

**Authors:** [author names to be filled in]

## Abstract

Database error messages tell a user *that* a query failed, rarely *why*, and they say nothing about queries that
run successfully but are logically wrong. We present SQLDiagnose, a system that assigns a SQL query to one of
eight error classes, explains the decision at token level, and proposes a repair that is verified before it is
returned. The core is a deterministic analyzer that compiles the query against an empty in-memory database built
from the target schema and then applies portable AST rules. The analyzer acts as the label oracle for a dataset of
9,450 queries, built by injecting 28 span-level error operators into Spider gold queries and keeping only samples
whose label the analyzer independently confirms. A code transformer (CodeBERTa-small-v1, trained on a 2-core
laptop CPU) that reads the query together with a compact schema description reaches **87.4% accuracy and 87.6
macro-F1 on databases that never appear in training**, against 53.1% / 51.3 for a TF-IDF baseline; removing the
schema input drops accuracy to 47.1%, which isolates the value of schema context. A generate-and-verify repair
engine fixes 87.9% of erroneous test queries and restores the exact original query in 63.4% of cases (mean repair
time 33 ms). Wrapping a 0.5B-parameter code LLM with the same verify-and-repair loop raises valid SQL from 54.0%
to 88.0% and execution accuracy from 40.0% to 54.7% on 150 Spider-dev questions. We describe the serving design
that exposes this pipeline, including batch diagnosis with live progress streaming.

## 1. Introduction

A failing query produces a message such as `near "x": syntax error`. A query that compares a column with `= NULL`,
omits a join condition, or selects non-grouped columns often produces no message at all. Users of SQL learning
tools, query editors and text-to-SQL systems need a finer answer: which kind of error, where, and how to fix it.

Two properties of the problem shape the design. First, several error classes are not decidable from the query text
alone. `SELECT nme FROM singer` is well-formed; whether `nme` exists is a question about the schema. Second, a
proposed fix is only useful if something checks it. A generative model asked to repair SQL will happily emit a
query that is still invalid, and the user has no way to tell without running it.

We make four contributions:

1. **Verified labels.** A deterministic analyzer (SQLite compilation of the query against an empty in-memory
   database holding the schema, plus AST rules for portability, type, join and grouping errors, plus an
   access-policy check) serves as the label oracle. A synthetic sample enters the dataset only if the analyzer
   independently assigns the intended class. The analyzer itself is audited on 8,034 human-written Spider queries
   rather than scored against its own labels.
2. **Schema-aware classification.** The classifier reads `query </s></s> schema` and is evaluated on
   database-disjoint splits. A one-variable ablation quantifies how much of the result depends on the schema input.
3. **Verified repair.** Class-specific candidate generators feed a verify-and-select loop, so a reported repair
   always passes the analyzer. Multi-error queries are repaired by iterating the loop.
4. **A serving design for the whole pipeline.** The same diagnosis and repair path is exposed for single queries,
   for batches, and for background NL-to-SQL jobs, with bounded parallelism and progress reporting. Batch
   inference is also the mechanism that makes evaluation over the full test split practical.

## 2. Related work

### 2.1 Error detection for text-to-SQL

Spider [1] and BIRD [2] established the benchmarks that drive text-to-SQL research, and Test Suite [3] showed that
execution accuracy alone is a weak signal of correctness. Chen et al. [6] treat error detection as its own task:
a parser-independent model encodes the question and the generated SQL with CodeBERT and adds a graph attention
network over the question dependency tree and the SQL abstract syntax tree. The approach works, and it also
illustrates the cost: parsing ASTs and dependency graphs at request time is slow, and accuracy follows the quality
of those parses.

### 2.2 Confidence and calibration

Somov and Tutubalina [7] frame the problem as selective classification. They show that encoder-decoder models are
better calibrated for rejection than decoder-only models, and that entropy-based selection can reject incorrect
queries with high precision. This is a filter, not a diagnosis: a rejected query gets no class and no fix. Their
results motivate our reporting of expected calibration error (ECE) alongside accuracy, since a probability that
cannot be trusted is not usable for a rejection threshold.

### 2.3 Self-correction and execution feedback

DIN-SQL [8] decomposes text-to-SQL into sub-problems and adds self-correction; Self-Debug [9] teaches models to
debug their own output using execution feedback; CycleSQL [20] grounds translation in data-based self-explanations.
These methods improve the generator, and their feedback signal is the model's own reasoning or the database's
answer. Neither produces a per-class diagnosis of the failure, and neither guarantees that the emitted query
parses against the schema.

### 2.4 Language models for code

CodeBERT [10] and RoBERTa [11] provide the pretrained encoders; CodeBERTa-small-v1 [12] is the small RoBERTa
variant we fine-tune. Qwen2.5-Coder [5] is the code LLM we use as the default generator, and T5 [4] supplies the
comparison generator. We use the Hugging Face Transformers library [17] for training and inference, AdamW [15] for
optimisation, integrated gradients [16] for token attributions, and the calibration analysis of Guo et al. [18] to
interpret ECE. sqlglot [14] and SQLFluff [13] are the SQL parsing and linting tools our analyzer builds on.

### 2.5 Research gaps

The reviewed work leaves four gaps, which this paper addresses.

1. **Direct multi-class diagnosis is rare.** Existing work is either binary security classification or correction
   of a generator's mistakes. Classifying a raw query into actionable classes such as `SYNTAX_ERROR`,
   `UNKNOWN_TABLE`, `UNKNOWN_COLUMN`, `DATATYPE_MISMATCH` and `AMBIGUOUS_REFERENCE` is not the target of the
   surveyed systems.
2. **Schema awareness is usually absent.** General code models are pretrained on code text with no database
   catalog. A query can be syntactically perfect and still reference a nonexistent column, and no amount of code
   pretraining settles that question.
3. **Structural extensions cost latency.** Graph-based hybrids buy structure with request-time parsing, which is
   difficult to serve in an editor or a gateway.
4. **Repair is proposed, not verified.** The surveyed systems either reject a query or ask a model to regenerate
   one. We found no system in this group that re-checks a proposed fix against a deterministic oracle before
   returning it, which means the user cannot distinguish a fix from another guess.

## 3. Error taxonomy

| Class | Decided by | Typical cause |
|---|---|---|
| CORRECT | analyzer | no problem found |
| SYNTAX_ERROR | engine | misspelled or missing keyword, comma, parenthesis, quote, operand |
| UNKNOWN_TABLE | engine | typo, singular/plural confusion, table from another database |
| UNKNOWN_COLUMN | engine | typo, column belonging to another table, undefined qualifier |
| DATATYPE_MISMATCH | AST rules + column types | numeric column compared with a text literal, text column compared with a number, SUM or AVG over text |
| AMBIGUOUS_REFERENCE | engine + AST | unqualified column present in several joined tables, reused alias |
| PERMISSION_DENIED | access policy | restricted table or column, including access through `*` |
| SEMANTIC_ERROR | engine + AST | aggregate in WHERE, GROUP BY violation, `= NULL`, missing join condition, arity mismatch, unknown function, self-comparison |

`PERMISSION_DENIED` depends on an external policy rather than on the query text, so the policy check alone decides
it (100.0% on 400 query/policy pairs). It is excluded from the learned classes and evaluated separately.

## 4. Dataset

Correct queries are Spider [1] gold queries that pass the analyzer: 96.5% of all gold queries do, and the
remainder are genuine problems such as non-portable GROUP BY usage, type mismatches under declared column types,
and joins without conditions.

Mutation operators edit exact character spans of a correct query, so only the error itself changes. Keyword case,
spacing, numeric literals and alias names are randomised for every class so that they carry no label signal. The
dataset contains 9,450 queries with database-disjoint splits:

| Class | train | validation | test |
|---|---|---|---|
| CORRECT | 1000 | 150 | 200 |
| SYNTAX_ERROR | 1000 | 150 | 200 |
| UNKNOWN_TABLE | 1000 | 150 | 200 |
| UNKNOWN_COLUMN | 1000 | 150 | 200 |
| DATATYPE_MISMATCH | 1000 | 150 | 200 |
| AMBIGUOUS_REFERENCE | 1000 | 150 | 200 |
| SEMANTIC_ERROR | 1000 | 150 | 200 |
| **Total** | **7000** | **1050** | **1400** |

Training uses 119 Spider-train databases, validation 21, and the test split uses the 20 Spider-dev databases, none
of which appear in training. The 28 operators cover ten
syntax operators (`syn_drop_keyword`, `syn_keyword_typo`, `syn_parenthesis`, `syn_unclosed_quote`), ten semantic
operators (`sem_null_compare`, `sem_aggregate_in_where`, `sem_drop_join_condition`), three datatype operators,
three ambiguity operators (`amb_unqualify`, `amb_duplicate_alias`, `amb_self_join`), and one each for table and
column renaming.

## 5. Method

### 5.1 Deterministic analyzer

The analyzer compiles the query with SQLite against an in-memory database created from the schema, using `EXPLAIN`
so that nothing executes. Compilation yields grammar, name-resolution and several semantic errors with the
engine's own precision. Rules over the sqlglot AST [14] then add the conditions SQLite tolerates but portable SQL
rejects: `= NULL`, non-grouped columns, missing join conditions, type mismatches, duplicate aliases,
self-comparisons. The access-policy check runs last. Without a schema the analyzer still checks grammar and
schema-independent semantics. Average analyzer cost is 0.9 ms per query.

### 5.2 Schema-aware classifier

The classifier is CodeBERTa-small-v1 [12] (6 layers) fine-tuned on `query </s></s> schema` to predict the seven
learnable classes. The schema segment lists the columns and coarse types of the tables the query mentions, then
the names of the remaining tables, which keeps the input inside the 256-token budget. Training ran for 3 epochs
(batch 16, learning rate 5e-5, linear schedule), then 2 further epochs from the best checkpoint at 2e-5, keeping
the checkpoint with the best validation macro-F1 (0.842 to 0.872). Total compute was about 7 hours on a 2-core
laptop CPU. The model returns calibrated probabilities and integrated-gradients [16] attributions.

The analyzer's verdict takes precedence whenever it finds a problem. The classifier is decisive only when no
schema is available, and otherwise flags disagreement, which keeps a learned approximation from overriding a
decision that compilation already settled.

### 5.3 Verified repair engine

For the analyzer's primary issue, the engine proposes candidates: edit-distance keyword correction, fuzzy and
foreign-key-aware table and column matching, alias qualification, foreign-key join inference, AST rewrites
(`IS NULL`, `HAVING`, `GROUP BY`, scalar subqueries, casts), and a bounded single-edit search. Every candidate is
re-analyzed, and the engine keeps the candidate that removes the issue with the smallest edit, then iterates for
multi-error queries. A repair is reported as verified only when the candidate passes the analyzer, so the
reported success rate and the analyzer's accuracy are linked by construction rather than by assertion.

### 5.4 NL-to-SQL with verification

A question is sent to a code LLM with the schema as CREATE TABLE statements. The pipeline verifies the first
candidate, requests alternatives only when the first is rejected, and repairs the best candidate when none is
valid. The default generator is Qwen2.5-Coder-0.5B-Instruct [5]; T5-small fine-tuned for text-to-SQL [4] is the
comparison generator. Both answer the same 150 questions.

### 5.5 System and deployment

The pipeline is served as a FastAPI application that also hosts the React interface from the same origin. The
request path is shared: `diagnose_batch` takes a list of queries and schemas and runs classifier inference in
batches (`batch_size=32`), which is what the evaluation harness uses across the 1,400-query test split and what
the HTTP endpoints use for many queries at once.

Three shapes are exposed to clients:

- single queries (`/diagnose`, `/repair`, `/analyze`), synchronous;
- batch diagnosis (`/batch`) for many queries against one schema with optional repair, synchronous;
- asynchronous batch (`/batch/async`), which returns a batch id immediately and processes the work in a background
  worker while the client follows progress over server-sent events at `/batch/{id}/events`.

Repair candidates run in a bounded thread pool. Progress entries are pruned after a time to live so that a
long-running service does not accumulate state, and a batch's progress and results are readable only by the
client that submitted it. A batch is registered before its worker starts, so a client that polls immediately
receives progress rather than a missing-id error. The service is designed for one worker process because jobs
and models live in the process; behind it, a reverse proxy is expected to terminate TLS.

Deployment hardening is enforced in-process where it can be. Clients identify themselves with an HMAC-signed
identifier issued by `/session` and valid for 24 hours; workspaces are keyed by that identity, and a per-client
token bucket caps requests per window (60 by default). CORS
fails closed: without an explicit allow-list only same-origin requests are served, which suffices because the
interface ships from the same origin. Uploads are bounded by a per-client disk quota (500 MB), and the job queue
persists to SQLite, so completed work survives a restart and handler-based jobs resume instead of being dropped.
`/live` and `/ready` separate process liveness from readiness. Schemas can be read from SQLite files and from
PostgreSQL and MySQL connections.

Query execution, where offered, is read-only by construction: the database is opened read-only, an SQLite
authorizer permits reads only, a progress handler stops long queries, and a row cap bounds the response.

## 6. Results

### 6.1 Classification on unseen databases

| System | Accuracy | Macro-F1 (95% CI) | Macro ROC-AUC | ECE | Throughput |
|---|---|---|---|---|---|
| TF-IDF + logistic regression | 53.1 | 51.3 (48.7-53.7) | 87.6 | 0.120 | n/a |
| **CodeBERTa-small-v1 (query + schema)** | **87.4** | **87.6 (86.0-89.2)** | **98.5** | **0.071** | 2 q/s |
| CodeBERTa-small-v1 (query only, ablation) | 47.1 | 47.0 (45.0-48.9) | 82.9 | 0.456 | 5 q/s |

The transformer is correct on 525 test queries where TF-IDF fails and wrong on 45 where TF-IDF succeeds
(McNemar [19] exact p = 8.2e-105). Against the query-only ablation the gap is wider: 571 queries only the schema-aware
model gets right, 6 the reverse (p = 2e-160). Removing the schema costs 40.6 macro-F1 points and raises ECE from
0.071 to 0.456, which is the clearest evidence that the schema-dependent classes are not decidable from query
text.

Single-query CPU latency of the classifier is 333 ms mean and 559 ms at p95. The analyzer costs 0.9 ms, so the
classifier dominates response time.

| Class | Precision | Recall | F1 | Support |
|---|---|---|---|---|
| CORRECT | 61.1 | 81.0 | 69.7 | 200 |
| SYNTAX_ERROR | 98.3 | 88.5 | 93.2 | 200 |
| UNKNOWN_TABLE | 97.5 | 96.5 | 97.0 | 200 |
| UNKNOWN_COLUMN | 81.4 | 63.5 | 71.3 | 200 |
| DATATYPE_MISMATCH | 93.3 | 97.0 | 95.1 | 200 |
| AMBIGUOUS_REFERENCE | 94.8 | 92.0 | 93.4 | 200 |
| SEMANTIC_ERROR | 94.0 | 93.5 | 93.7 | 200 |

The weakest class is `UNKNOWN_COLUMN` (recall 63.5%); most misses are predicted CORRECT, meaning the model does
not notice that a plausible-looking column is absent from the listed columns. Table-level errors require matching
against a short list of table names and are recognised almost perfectly.

![Confusion matrix](figures/confusion_matrix.png)
![Per-class F1](figures/per_class_f1.png)
![Reliability](figures/reliability.png)

### 6.2 Analyzer audit on human-written queries

Of 8,034 human-written Spider gold queries, 96.5% pass the analyzer. The remaining 285 are flagged as
`DATATYPE_MISMATCH` (163), `SEMANTIC_ERROR` (119), `SYNTAX_ERROR` (2) and `UNKNOWN_TABLE` (1); inspection shows
these are genuine problems, including non-portable GROUP BY usage, text columns compared with unquoted numbers,
and joins without conditions. This audit matters because the analyzer supplies the labels: if it over-flagged
human queries, the dataset would encode its mistakes.

The access-policy check is 100.0% correct on 400 query/policy pairs, 200 of which violate the policy.

### 6.3 Repair

| Class | n | Verified fix | Exact recovery |
|---|---|---|---|
| SYNTAX_ERROR | 200 | 98.0 | 93.0 |
| UNKNOWN_TABLE | 200 | 97.5 | 95.5 |
| UNKNOWN_COLUMN | 200 | 79.0 | 68.0 |
| DATATYPE_MISMATCH | 200 | 60.5 | 9.0 |
| AMBIGUOUS_REFERENCE | 200 | 93.0 | 84.0 |
| SEMANTIC_ERROR | 200 | 99.5 | 31.0 |
| **ALL** | **1200** | **87.9** | **63.4** |

Grammar and table errors are almost always restored exactly. `DATATYPE_MISMATCH` has low exact recovery by
design: the intended value behind `age > 'young'` cannot be inferred, so the engine repairs only when the value is
recoverable (`'5'`, `'thirty'`, an explicit cast). `SEMANTIC_ERROR` is the opposite case: the engine almost always
produces a query that passes the analyzer (99.5%), but a dropped join condition admits many valid repairs, so only
31% reproduce the original.

Mean repair time is 33 ms (p95 210 ms), which is two orders of magnitude below classifier inference.

![Repair by class](figures/repair_by_class.png)

### 6.4 Text-to-SQL with verification and repair

| Generator | Pipeline | Valid SQL | Execution accuracy | Time / question |
|---|---|---|---|---|
| Qwen2.5-Coder-0.5B-Instruct | raw top-1 | 54.0 | 40.0 | 47.6 s |
| Qwen2.5-Coder-0.5B-Instruct | + verify & select | 74.0 | 49.3 | |
| **Qwen2.5-Coder-0.5B-Instruct** | **+ repair** | **88.0** | **54.7** | |
| t5-small-awesome-text-to-sql | raw top-1 | 34.7 | 16.0 | 4.1 s |
| t5-small-awesome-text-to-sql | + verify & select | 43.3 | 20.0 | |
| t5-small-awesome-text-to-sql | + repair | 66.7 | 22.0 | |

Verification and repair help both generators, and the gains are larger in validity than in execution accuracy. A
valid query is not necessarily the intended one, so the generator's reading of the question remains the limiting
factor. The observed failure cases are dominated by `UNKNOWN_COLUMN`, which matches the
classifier's weakest class.

![NL-to-SQL pipeline](figures/nl2sql_pipeline.png)

### 6.5 Token attributions

Integrated gradients over the query tokens produce usable evidence for the predicted class, for example
`Musical_ID` and `Major_Record_Format` in an `UNKNOWN_COLUMN` case, `s` in
`FROM players s birth_date` for `SYNTAX_ERROR`, and `counts` in `counts(DISTINCT template_id)` for
`SEMANTIC_ERROR`. The attributions are descriptive: they show which tokens the model used, not why the query is
wrong, which is what the analyzer's message reports.

![Attributions: unknown column](figures/xai_unknown_column.png)
![Attributions: syntax error](figures/xai_syntax_error.png)
![Attributions: semantic error](figures/xai_semantic_error.png)

### 6.6 Error detection and selective classification

Two further measurements position the system against work that frames the problem differently. Both reuse the
same test split and the same trained model, so neither involves retraining.

Error-detection work asks only whether a query is wrong, so the seven classes collapse into erroneous against
correct, and the score becomes one minus the probability of `CORRECT`. The reported decision is the argmax one;
the best F1 reachable by thresholding that score is 95.1 at a threshold of 0.15.

| System | Accuracy | Precision | Recall | F1 | ROC-AUC | PR-AUC |
|---|---|---|---|---|---|---|
| TF-IDF + LogReg | 83.8 | 86.4 | 96.2 | 91.0 | 72.0 | 94.1 |
| Schema-aware classifier | 89.9 | 96.7 | 91.4 | 94.0 | 95.3 | 99.2 |
| Classifier without schema | 85.8 | 85.8 | 100.0 | 92.3 | 53.4 | 86.3 |
| Always erroneous (reference) | 85.7 | 85.7 | 100.0 | 92.3 | 50.0 | 85.7 |

Errors are 85.7% of the split, so a detector that answers "erroneous" unconditionally already reaches that
accuracy and an F1 of 92.3. Accuracy and F1 therefore say very little here, and the schema-free ablation is
indistinguishable from that trivial detector, with a ROC-AUC of 53.4 against 50.0. Detection is possible because
the schema is supplied, not because the label set is small. Against the informative columns the schema-aware
model separates the two populations: ROC-AUC 95.3, PR-AUC 99.2 and precision 96.7 against 85.7.

For selective classification, confidence is the maximum class probability, queries are accepted
most-confident-first, and the remainder can be routed to a human. AURC is the mean risk over all coverages.

| System | AURC | Accuracy at 50% coverage | at 80% | at 90% | at 100% |
|---|---|---|---|---|---|
| TF-IDF + LogReg | 0.273 | 68.7 | 59.1 | 56.3 | 53.0 |
| Schema-aware classifier | 0.020 | 99.9 | 96.1 | 92.7 | 87.4 |
| Classifier without schema | 0.557 | 48.0 | 47.9 | 47.3 | 47.1 |

The schema-aware model holds 95% accuracy up to 83.4% coverage, so it can answer five of every six queries
without supervision and defer the rest. The schema-free ablation sits at chance over the whole range, and the
classical baseline degrades as soon as it is asked to accept more than a tenth of the split. This is the
practical form of the calibration result: an ECE of 0.071 is what makes the confidence ordering usable rather
than merely well behaved on paper.

One caveat applies to both tables. The comparison to prior work is by metric family and not by shared
benchmark, because no published system reports seven-class SQL error diagnosis on this split; the binary view is
a bridge for comparability, not a head-to-head result. The timings reported elsewhere in this section are
wall-clock measurements on a shared CPU and vary with machine load.

![Risk-coverage](figures/risk_coverage.png)

## 7. Limitations

- Errors in the training and test splits are injected synthetically. The NL-to-SQL study is the check on
  naturally occurring, model-generated mistakes, and it is complementary rather than equivalent.
- Labels come from the analyzer, so the classifier approximates the analyzer rather than exceeding it when a
  schema is available. The classifier's value lies in the schema-free setting, in calibrated probabilities and in
  attributions. The analyzer is audited against human-written queries (Section 6.2) instead of being scored on
  its own labels.
- Checks follow SQLite semantics plus portable rules; engine-specific behaviour in other dialects can differ.
- A verified repair is a valid query, not necessarily the intended one. The exact-recovery column measures that
  gap, and the interface states it explicitly to the user.
- The classifier is small (6 layers) and `UNKNOWN_COLUMN` recall is the visible cost. A larger encoder is
  expected to close part of it.
- NL-to-SQL with the 0.5B code LLM takes tens of seconds per question on a laptop CPU. The generator is the
  latency bottleneck, not the analyzer or the repair engine.
- The service is single-process by design and has no user accounts. Workspace separation rests on an
  HMAC-signed client identifier with a time to live, plus per-client rate limits and a disk quota, which keep
  tenants from disturbing each other by accident rather than defending against a determined attacker; a shared
  deployment is still expected to sit behind a reverse proxy.

## 8. Reproducibility

The classifier results and the repair results both come from the same three-stage pipeline: build the dataset,
train the classifier, and run the evaluation over the held-out test split. Training is resumable, so an
interrupted run continues from its last checkpoint instead of restarting.

## References

1. Yu, T., Zhang, R., Yang, K., et al. Spider: A large-scale human-labeled dataset for complex and cross-domain
   semantic parsing and text-to-SQL task. EMNLP 2018.
2. Li, J., Hui, B., Qu, G., et al. Can LLM already serve as a database interface? A BIg bench for large-scale
   database grounded text-to-SQLs. NeurIPS 2023.
3. Zhong, R., Yu, T., Klein, D. Semantic evaluation for text-to-SQL with distilled test suites. EMNLP 2020.
4. Raffel, C., Shazeer, N., Roberts, A., et al. Exploring the limits of transfer learning with a unified
   text-to-text transformer. JMLR 2020.
5. Hui, B., Yang, J., Cui, Z., et al. Qwen2.5-Coder technical report. arXiv 2024.
6. Chen, S., Chen, Z., Sun, H., Su, Y. Error detection for text-to-SQL semantic parsing. Findings of EMNLP 2023.
7. Somov, O., Tutubalina, E. Confidence estimation for error detection in text-to-SQL systems. AAAI 2025.
8. Pourreza, M., Rafiei, D. DIN-SQL: Decomposed in-context learning of text-to-SQL with self-correction.
   NeurIPS 2023.
9. Chen, X., Lin, M., Schärli, N., Zhou, D. Teaching large language models to self-debug. ICLR 2024.
10. Feng, Z., Guo, D., Tang, D., et al. CodeBERT: A pre-trained model for programming and natural languages.
    Findings of EMNLP 2020.
11. Liu, Y., Ott, M., Goyal, N., et al. RoBERTa: A robustly optimized BERT pretraining approach. arXiv 2019.
12. CodeBERTa-small-v1. Hugging Face model card (software).
13. SQLFluff. SQL linter and formatter (software).
14. sqlglot. SQL parser and transpiler (software).
15. Loshchilov, I., Hutter, F. Decoupled weight decay regularization. ICLR 2019.
16. Sundararajan, M., Taly, A., Yan, Q. Axiomatic attribution for deep networks. ICML 2017.
17. Wolf, T., Debut, L., Sanh, V., et al. Transformers: State-of-the-art natural language processing.
    EMNLP 2020 (System Demonstrations).
18. Guo, C., Pleiss, G., Sun, Y., Weinberger, K. On calibration of modern neural networks. ICML 2017.
19. McNemar, Q. Note on the sampling error of the difference between correlated proportions or percentages.
    Psychometrika 1947.
20. Fan, Z., et al. Grounding natural language to SQL translation with data-based self-explanations (CycleSQL).
    arXiv 2024.
