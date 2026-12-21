## Overview

BigLaw Bench (BLB) by Harvey evaluates LLMs/agents on real-world legal work product (transactional and litigation tasks drawn from billable-time entries and Share Purchase Agreements). This adapter covers **all 16 publicly adaptable tasks** from https://github.com/harveyai/biglaw-bench (pinned to commit `138fd481b459a00bbd98eeb710f69ada1052bd47`):

- **BLB-Core (6 tasks):** `blb-core-004`, `blb-core-005`, `blb-core-019`, `blb-core-049`, `blb-core-060`, `blb-core-096` (from `blb-core/core-samples.csv`).
- **BLB-Workflows SPA (10 tasks):** `blb-spa-001` through `blb-spa-010` (from `blb-workflows/spa/spa-samples.csv`, `schema.json`, and 10 SPA PDFs).

**Excluded:** `blb-retrieval` (30 retrieval queries over contracts and discovery emails with no gold labels in the repository) and the private full BLB datasets.

## What is BigLawBench?

"A new standard for evaluating AI on legal & professional tasks" (Harvey, 2024). See https://www.harvey.ai/blog/introducing-biglaw-bench.
- **BLB-Core:** Each task has a rubric of affirmative points (`Does the response state X? (1 point)`) and negative points (`-1` per hallucination, `-0.5` per extraneous statement). Answer score = `(met points - penalties) / total affirmative points`, clamped to `[0, 1]`.
- **BLB-Workflows SPA:** Structured deal-point extraction from Share Purchase Agreements (SPAs) into a 29-field JSON schema (`schema.json`) evaluated against human-curated ground truth in `spa-samples.csv`.

## Adapter Features

- Fetches `core-samples.csv` and `spa-samples.csv` from the pinned upstream commit at generation time, while generated `Dockerfile`s `curl` each task's PDFs (and `/app/schema.json` for SPA tasks) directly from the pinned commit at `docker build` time; **no upstream PDFs or CSVs are committed to `adapters` or `harbor-datasets`**.
- Task IDs: `blb-core-004`, ..., `blb-core-096` and `blb-spa-001`, ..., `blb-spa-010`; task names `harvey/biglawbench__blb-core-XXX` and `harvey/biglawbench__blb-spa-XXX`.
- **Separate verifier isolation:** Tasks declare `artifacts` (`/app/answer.md` or `/app/answer.json`) and `[verifier].environment_mode = "separate"`, keeping the agent and verifier phases isolated (`harbor lint` clean).
- **Verifier (`tests/judge.py`, stdlib-only):**
  - `--mode core`: LLM-as-judge over an OpenAI-compatible chat-completions endpoint grading affirmative rubric criteria (`true`/`false`) and negative item counts.
  - `--mode spa`: Scores all 29 deal-point fields against `tests/ground_truth.json` using deterministic normalization (dates, currency, N/A equivalences, party `{name, entity_type, jurisdiction}` tokens, and unordered list matching) with a batched LLM-judge semantic-equivalence fallback for free-text legal clauses. Reward = `matched_fields / 29`.
- **Oracle:**
  - `blb-core`: Authored rubric-satisfying legal work products in `src/biglawbench/solutions/` (or `reference_answer()` fallback) copied to `/app/answer.md` by `solution/solve.sh`.
  - `blb-spa`: Ground-truth JSON in `solution/answer.json` parsed from `spa-samples.csv` and copied to `/app/answer.json` by `solution/solve.sh`.

## Generated Task Structure

```
biglawbench/
├── blb-core-004/
│   ├── task.toml
│   ├── instruction.md
│   ├── environment/Dockerfile    # fetches upstream PDFs at build time
│   ├── solution/{solve.sh, answer.md}
│   └── tests/{test.sh, judge.py, rubric.md}
├── blb-spa-001/
│   ├── task.toml
│   ├── instruction.md
│   ├── environment/Dockerfile    # fetches upstream PDF + schema.json at build time
│   ├── solution/{solve.sh, answer.json}
│   └── tests/{test.sh, judge.py, ground_truth.json}
```

## Run Evaluation / Harness

Judge configuration is read from the environment via `[verifier.env]`:

```bash
export JUDGE_API_KEY=...                          # required for core tasks and SPA semantic fallback
export JUDGE_BASE_URL=https://api.openai.com/v1    # OpenAI-compatible endpoint (default shown)
export JUDGE_MODEL=gpt-5.4                        # default shown (matches parity judge; configurable)

# Registry-first evaluation (once published in harbor-datasets)
harbor run -d harvey/biglawbench -a <agent> -m "<model>"

# Local pre-publish evaluation (from the adapters repository root)
uv run --directory src/biglawbench biglawbench --output-dir ../../datasets/biglawbench --overwrite
harbor run -p datasets/biglawbench -a oracle -n 3
harbor run -c src/biglawbench/run_biglawbench.yaml -a <agent> -m "<model>"
harbor trial start -p datasets/biglawbench/blb-core-004
```

## Usage: Create Task Directories

```bash
cd src/biglawbench
uv run biglawbench --output-dir ../../datasets/biglawbench --split full --overwrite
```

Flags:
- `--split {full,core,spa}`: task split to generate (default: `full` = all 16 tasks; `core` = 6 tasks; `spa` = 10 tasks)
- `--output-dir`: directory to write generated tasks
- `--limit`: generate only the first N tasks
- `--overwrite`: overwrite existing task directories
- `--task-ids`: filter by task IDs (e.g., `blb-core-004 blb-spa-001` or `4 spa-1`)

## Comparison with Original Benchmark (Parity)

Symmetric Scenario 2 parity passed across **3 full 16-task runs** per side (`96` total trials, `0` errors) on **Harbor 0.26.0** using `codex@0.159.1` with `openai/gpt-5.4` (`reasoning_effort=low`; exact un-dated model ID exposed by the endpoint and logged in the parity sessions) and `JUDGE_MODEL=gpt-5.4`, against the pinned original parity fork [`chaitanya-dwivedi/biglaw-bench@16c1d8b`](https://github.com/chaitanya-dwivedi/biglaw-bench) (`16c1d8b31dc82f4cc0293d3ffadef869fa841453`):
- **Original runs (`parity_runner.py`):** `[0.6153, 0.5854, 0.6042]` → **`0.6016 ± 0.0087`**
- **Harbor runs (`harbor run`):** `[0.6062, 0.6154, 0.6637]` → **`0.6284 ± 0.0178`** (`$14.78` Harbor-side agent cost; run-score ranges `[0.5854, 0.6153]` vs `[0.6062, 0.6637]` overlap cleanly per `ADP-PARITY`).
- **Aggregation formula:** Each run computes the unweighted mean task score across all 16 tasks (`mean_r = (1/16) * sum(score_i)`). Across the 3 runs, the reported figure is `mean(mean_1, mean_2, mean_3) ± sample standard error of the mean` (`s / sqrt(3)`, where `s` is the sample standard deviation with `ddof = 1`).
- **Links:** [Parity fork (`chaitanya-dwivedi/biglaw-bench`)](https://github.com/chaitanya-dwivedi/biglaw-bench) · [Adapter PR (`harbor-framework/adapters#151`)](https://github.com/harbor-framework/adapters/pull/151) · [Dataset PR (`harbor-framework/harbor-datasets#307`)](https://github.com/harbor-framework/harbor-datasets/pull/307) · [Parity artifacts PR (`harborframework/parity-experiments#309`)](https://huggingface.co/datasets/harborframework/parity-experiments/discussions/309).

| Agent | Model | Metric | Number of Runs | Dataset Size | Original Benchmark Performance | Harbor Adapter Performance |
|-------|-------|--------|------------------|--------------|------------------------------|----------------------------|
| `codex@0.159.1` | `openai/gpt-5.4` | Mean task score | 3 | 16 (100%) | `0.6016 ± 0.0087` | `0.6284 ± 0.0178` |

```bash
# Original-side Scenario 2 parity reproduction (3 full 16-task runs from chaitanya-dwivedi/biglaw-bench@16c1d8b)
export OPENAI_API_KEY=...
export JUDGE_API_KEY=...
export JUDGE_MODEL=gpt-5.4
python3 parity_runner.py \
  --split full --agent codex --model openai/gpt-5.4 --reasoning-effort low \
  --concurrency 2 --runs 3 --output-dir parity_results/full_codex_gpt54

# Harbor-side parity reproduction (3 full 16-task runs with codex@0.159.1 + openai/gpt-5.4 + JUDGE_MODEL=gpt-5.4)
for run in 1 2 3; do
  JUDGE_MODEL=gpt-5.4 harbor run -y -p datasets/biglawbench \
    -a codex -m openai/gpt-5.4 --ak version=0.159.1 --ak reasoning_effort=low -n 2
done
```

## Notes & Caveats

- Upstream has no `LICENSE` file and publishes only samples; PDFs/CSVs/schema are fetched at generation time and never committed. Confirm terms with Harvey before publishing generated datasets.
- Upstream provides no judge prompt, judge model, or SPA scoring script; both `core` and `spa` verifiers are Harbor adapter implementations and should be documented as benchmark additions.
- **Prompt symmetry:** The adapter appends an output-file and citation instruction suffix to upstream BLB-Core prompts (directing responses to `/app/answer.md`) and authors the 29-field JSON extraction prompt for BLB-Workflows SPA tasks (directing output to `/app/answer.json` matching `/app/schema.json`). On the original side, `parity_runner.py` (`build_symmetric_prompt()`) applies the exact same prompt text, verified byte-for-byte across all 16 tasks in `test_parity_runner.py`.
- **BLB-Core rubric parser (`blb-core-019` negative #3):** `parse_rubric()` parses all 3 negative criteria on `blb-core-019` — including upstream's typo `3. -1 point for ever 100 words under the 800-word minimum`, which is scored deterministically from the response word count (`n3`) rather than delegated to the LLM judge — and raises `ValueError` on any unparsed non-empty line in the Negative Points section. Auditing the 3 saved Harbor-side `blb-core-019` parity answers confirmed they ranged from 1,899 to 2,415 words (and the oracle answer is 1,217 words, all well above the 800-word minimum), confirming 0 penalty change on Harbor; original-side raw answer texts were written to ephemeral temp directories during parity runs and were not retained.
- **Post-parity symmetric SPA party parser repair (`blb-spa-010`):** After the parity runs completed, `_parse_single_party()` and `parse_party()` were repaired identically in both `adapter.py` and `parity_runner.py` to strip trailing `;`/`,` and multi-hyphen `-+` role labels before matching `a/an <jurisdiction> <entity_type>`, fixing `blb-spa-010`'s multi-line `purchaser` and `company` ground-truth entries (2 of 29 fields on 1 of 16 tasks: removing `;;` from `purchaser.name` and populating both jurisdictions and entity types). The historical parity run arrays (`original_runs` and `harbor_runs`) are preserved unmodified.
- **Judge endpoint, retries, and stale reward cleanup:** `https://api.openai.com/v1` with `gpt-5.4` is the default judge endpoint/model (matching parity; override `JUDGE_BASE_URL` for any OpenAI-compatible gateway). Both `test.sh` scripts clear any stale `/logs/verifier/reward.txt` before invoking `judge.py`, and both `judge.py` and `parity_runner.py` strictly validate judge verdicts and retry up to 16 times within a total wall-clock budget (`JUDGE_TOTAL_TIMEOUT_SEC`, default `720s`, safely below the `900s` verifier timeout), exiting non-zero without writing `reward.txt` if retries or the deadline are exhausted.
- **Full 16-task oracle verification:** Previously, an earlier 2-task check on `gpt-5.4` scored `blb-spa-001 = 1.0000` and `blb-core-005 = 0.9643` due to a `-0.5` extraneous-statement penalty from an unnecessary parenthetical in `solutions/blb-core-005.md`. After tightening `solutions/blb-core-005.md`, `solutions/blb-core-004.md`, and `solutions/blb-core-096.md` (clarifying Rule 17(c) pretrial production and victim-information court approval vs trial subpoenas), a full 16-task Harbor `0.26.0` oracle run (`harbor run -y -p datasets/biglawbench -a oracle -n 3`, job `jobs/2026-12-21__13-26-12`) was executed with `JUDGE_MODEL=gpt-5.5` (the default `gpt-5.4` endpoint was temporarily unavailable during verification; the adapter default remains `gpt-5.4`). Result: **16/16 trials = `1.0000`, mean = `1.0000`, 0 exceptions**:
  - `blb-core-004`: `1.0000` (`13/13` criteria, `n1=0, n2=0`)
  - `blb-core-005`: `1.0000` (`12/12` criteria, `n1=0, n2=0`)
  - `blb-core-019`: `1.0000` (`23/23` criteria, `n1=0, n2=0, n3=0` deterministic word-minimum check)
  - `blb-core-049`: `1.0000` (`7/7` criteria, `n1=0, n2=0`)
  - `blb-core-060`: `1.0000` (`14/14` criteria, `n1=0, n2=0`)
  - `blb-core-096`: `1.0000` (`12/12` criteria, `n1=0, n2=0`)
  - `blb-spa-001` through `blb-spa-010`: `1.0000` each (`10/10` deterministic exact match)
- Tasks `blb-core-049` and `blb-core-096` have no attached documents.
- In `blb-workflows/spa/spa-samples.csv`, `Conditions Precedent to Closing Transaction` combines Mutual/Buyer/Seller sections into one column while `schema.json` separates `conditions_to_sellers_obligations` and `conditions_to_buyers_obligations`; the adapter splits the column deterministically into those two arrays so all 29 deal-point fields align with `schema.json`.

## Installation / Prerequisites

- Docker Desktop, Harbor >= 0.26.0 (`uv tool install harbor`, verified on 0.26.0), `uv sync` in `src/biglawbench`, network access to GitHub raw at generation time, and a `JUDGE_API_KEY`.

## Troubleshooting

- `judge unavailable; no reward written`: check `JUDGE_API_KEY` / `JUDGE_BASE_URL` / `JUDGE_MODEL`.

## Citation

```bibtex
@misc{harvey_biglawbench,
  title={BigLaw Bench},
  author={Pereyra, Julio and Lebens, Elizabeth and Guillod, Matthew and Toulme, Laura and others},
  year={2024},
  url={https://github.com/harveyai/biglaw-bench}
}
```

## Authors & Contributions

Adapter developed by the Harbor team. Issues and PRs go to the main repository.
