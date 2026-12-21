## AndroidWorld → Harbor Adapter

> **Status: Oracle-verified (`116/116`), Parity Pending.** All **116/116** deterministic oracles are verified live on a Pixel 6 / Android 13 (API 33) emulator (`arm64-v8a` native HVF), and **44/44** offline unit/isolation/parity tests pass. Harbor `linux/amd64` container parity experiments are pending Harbor team sign-off and a KVM-enabled `x86_64` Linux host.

## Overview

AndroidWorld ([paper](https://arxiv.org/abs/2405.14573), [repo](https://github.com/google-research/android_world)) is a dynamic benchmark of **116 tasks across 20 real Android apps** (Contacts, Markor, Simple Calendar Pro, Simple SMS, Expense/Recipe apps, Joplin, OpenTracks, Retro Music, VLC, OsmAnd, Settings, Clock, Camera, ...), run on a Pixel 6 / Android 13 (API 33) emulator. Tasks are parameterized (random names, dates, numbers) and are scored programmatically from device state (SQLite/file/settings checks) or, for question-answering tasks, by comparing the agent's answer to ground truth.

This adapter has **116 tasks = every class in upstream `TaskRegistry('android_world')`** (91 state-changing tasks + 25 information-retrieval tasks). Each Harbor task is one (task class, seed) pair using the upstream suite seed scheme (`create_suite(n_task_combinations=1, seed=30)`: `seed = sha256("30_<Name>_0") mod 2^32`), so goal text and parameters are fixed and reproducible. No tasks are excluded from generation. MiniWoB tasks (a separate upstream family) are out of scope.

Adaptation changes: the agent is a terminal/CLI agent driving the phone through `adb` (AndroidWorld's native M3A/T3A agents use its Python env API instead); instruction text adds an `adb` how-to and, for question tasks, an answer file (`/workspace/answer.txt`) replacing the in-env `answer` action.

## What is AndroidWorld?

A functional Android environment + benchmark for autonomous agents from Google Research. Reward is 1.0/0.0 from each task's `is_successful(env)` (composite tasks can give 0.5). Metric: success rate.

## Adapter Features

- Task list/params exported once from upstream (pinned commit `55ddaf5e`) into `tasks.json` by `scripts/export_tasks.py`; generation itself needs no emulator.
- Isolated multi-container evaluation (Harbor `>= 0.30.0` `environment_mode = "separate"` + `[[verifier.collect]]`):
  - `emulator` sidecar (`environment/emulator/`): Android SDK + API-33 `google_apis` x86_64 AVD + upstream `android_world` (pinned) + pre-fetched benchmark APKs, OsmAnd map data, and `accessibility_forwarder.apk` + in-sidecar `aw/daemon.py` holding the single `A11yGrpcWrapper` / `AsyncEnv` instance. Scoring runs strictly on `127.0.0.1:5000` (unreachable from `main`); a non-secret observation/action RPC bridge on `0.0.0.0:5002` (plus ADB `5037`, emulator gRPC `18554`, and CDP `19222`) serves `main`.
  - `main` agent container (`environment/Dockerfile`): lightweight image with `adb` (`platform-tools`), `android_world`, loopback tunnels to `emulator` (ADB `5037`, gRPC `8554`, CDP `9222`), and sanitized `task_meta.json` only (no `task_spec.json`, no `oracles.py`, no `daemon.py`). `T3AAgent` (`env_bridge.py`) and `-a oracle` (`solution/run_oracle.py`) proxy UI observations/actions to the sidecar's `5002` bridge without spawning a second `A11yGrpcWrapper`.
  - `solution/` (`oracles.py`, `run_oracle.py`, `oracle_spec.json`, `solve.sh`): uploaded ONLY when running `-a oracle`.
  - Separate verifier (`tests/Dockerfile`, `tests/test.sh`, `tests/grade.py`): lightweight container that grades the sidecar-collected `/var/run/aw/score.json` (and `/workspace/answer.txt` for IR tasks) without booting a second emulator.
- Verifier = original checker (unchanged) via `[[verifier.collect]]` sidecar scoring + strict separate verifier validation.
- Oracle = UI-free reference solutions, see below.
- Scenario 3 Parity Agent = `T3AAgent` (`import_path: androidworld.agents:T3AAgent` under `src/androidworld/agents/`), porting upstream `T3A` prompts, accessibility-tree observation formatting, and JSON action execution over `OPENAI_BASE_URL` / `ANTHROPIC_BASE_URL` with pinned dated models.
- `--split full|parity`.

## Oracle coverage (important)

Upstream ships **no oracle/reference solutions**. This adapter provides a deterministic oracle for **all 116 tasks**, in three kinds (method is recorded in each task's `task.toml` tags `oracle-<method>` / `oracle-kind-<kind>`):

| Method | Tasks | What it does |
|---|---|---|
| `computed` | 25 information-retrieval tasks | answer computed from the task's ground-truth proto and written to `/workspace/answer.txt` |
| `injection` | 76 | end state written directly (adb settings/files, app SQLite DBs, GPX files, generated media files), i.e. the result of the UI work with the UI bypassed, using the same seed-fixed params |
| `ui-script` | 15 | deterministic scripted UI/automation: clock, contacts, SMS (upstream helpers), browser games (Chrome DevTools), Markor+SMS |

Live emulator verification on Pixel 6 / API 33 (`arm64-v8a` HVF): **116/116** tasks pass the real upstream `initialize_task -> oracle -> is_successful == 1.0` loop (`114/116` in the full sequential sweep + `2/2` VLC tasks under both `--setup` and `--no-setup`). Offline verification (`tests/offline_harness.py` + `tests/test_oracle_static.py` + `tests/test_isolation_and_verifier.py`): `68` state tasks pass on a fake device, `25/25` IR answers are accepted, and all `116/116` oracle handlers, isolation/verifier checks, and `T3AAgent` prompts/actions are unit-tested (**44/44** pytest).

## Generated Task Structure

```
androidworld/
├── {task_id}/                      # kebab-case upstream class name, e.g. markor-create-folder
│   ├── task.toml                   # environment_mode = "separate", [[verifier.collect]], sidecar artifacts
│   ├── instruction.md              # goal + adb how-to (+ answer-file note for QA tasks)
│   ├── environment/
│   │   ├── Dockerfile              # lightweight `main` agent image (adb + android_world + socat; no secrets)
│   │   ├── docker-compose.yaml     # isolated `emulator` sidecar (/dev/kvm + /ready healthcheck) + `main`
│   │   ├── agent_entrypoint.sh     # loopback ADB/gRPC tunnels to `emulator` sidecar
│   │   ├── wait_for_emulator.sh    # idempotent tunnel + `adb get-state` readiness check
│   │   ├── task_meta.json          # sanitized metadata only (goal, name, seed, complexity, answer_task)
│   │   └── emulator/               # sidecar build context (unreachable from `main`)
│   │       ├── Dockerfile          # linux/amd64, Android SDK + AVD (hw.keyboard=yes) + android_world
│   │       ├── task_spec.json      # class name, seed, pickled params (no oracle code)
│   │       └── aw/                 # daemon.py (127.0.0.1:5000 only), client.py, boot.sh, entrypoint.sh
│   ├── solution/                   # uploaded ONLY when `-a oracle` runs
│   │   ├── solve.sh                # runs run_oracle.py against the emulator sidecar
│   │   ├── run_oracle.py           # standalone oracle entrypoint
│   │   ├── oracles.py              # deterministic reference solutions
│   │   └── oracle_spec.json        # task params + oracle kind
│   └── tests/                      # separate lightweight verifier image
│       ├── Dockerfile              # python:3.11-slim-bookworm with /tests/ baked in
│       ├── test.sh                 # strict entrypoint (`set -euo pipefail`, no pre-written reward)
│       └── grade.py                # validates collected score.json and grades IR /workspace/answer.txt
```

## Installation / Prerequisites

- Generation: `uv` + Python 3.12 only.
- Running Harbor `linux/amd64` containers: **Linux `x86_64` host with `/dev/kvm`** (Docker via `environment/docker-compose.yaml`). Note that Daytona Firecracker microVMs lack `/dev/kvm` and cap disk at 10 GB, and hosts without KVM cannot run the `x86_64` emulator at usable speed. Preflight: `scripts/check_emulator_host.sh [task-dir]`.
- Resources per task: ~4 CPU, 8 GB RAM, 30 GB disk. First boot installs the benchmark apps (downloads APKs) and is slow.
- Requires **Harbor `>= 0.30.0`** for `environment_mode = "separate"`, `[[verifier.collect]]` sidecar hooks, and sidecar artifact collection (`harbor lint` passes with `0` findings).

## Run Evaluation / Harness

```bash
# Oracle on the full set (needs Linux x86_64 host with /dev/kvm)
cd src/androidworld
uv run androidworld --output-dir ../../datasets/androidworld --overwrite
cd ../..
harbor run -p datasets/androidworld -a oracle

# Single task
harbor trial start -p datasets/androidworld/system-wifi-turn-on -a oracle

# Any agent on the full set (config in src/androidworld/run_androidworld.yaml)
harbor run -c src/androidworld/run_androidworld.yaml -a <agent> -m "<model>"
```

## Usage: Create Task Directories

```bash
cd src/androidworld
uv run androidworld --output-dir ../../datasets/androidworld
```

Flags: `--output-dir`, `--limit`, `--overwrite`, `--task-ids` (kebab id or upstream class name), `--split {full,parity}`.
`parity` = deterministic stratified subset (up to 2 tasks per app family, ordered by sha256(name), 35 tasks); a proposal pending team confirmation.
To regenerate `tasks.json` from upstream: `python scripts/export_tasks.py --aw-path <android_world checkout> --out src/androidworld/tasks.json` (needs `pip install` of upstream deps and compiled protos).

## Comparison with Original Benchmark (Parity)

Harbor-side `linux/amd64` container parity is awaiting a Linux `x86_64` host with `/dev/kvm`. On the original upstream side, **3 full 35-task `--split parity` runs** (`T3AAgent` + `anthropic/claude-sonnet-4-6` on Apple M5 HVF, `105` total trials, `0` exceptions) completed cleanly: `[68.57%, 60.00%, 62.86%]` (`24/35`, `21/35`, `22/35`) → **`63.81% ± 2.52%`**. See `parity_experiment.json`.

```bash
# Harbor side (35-task --split parity subset with Scenario 3 T3AAgent)
cd src/androidworld
uv run androidworld --split parity --output-dir ../../datasets/androidworld-parity --overwrite
cd ../..
harbor run -p datasets/androidworld-parity --agent-import-path androidworld.agents:T3AAgent -m "<provider>/<pinned-dated-model-id>"

# Original upstream side (external symmetric 35-task --split parity runner script;
# lives alongside the upstream android_world checkout, outside this adapter repo)
./original_parity_runner/run_parity.sh --split parity --model "anthropic/claude-sonnet-4-6"
```

| Agent | Model | Metric | Number of Runs | Dataset Size | Original Benchmark Performance | Harbor Adapter Performance |
|-------|-------|--------|------------------|--------------|------------------------------|----------------------------|
| `T3AAgent` | `anthropic/claude-sonnet-4-6` | success rate | 3 (original) | 35 (parity split) | `63.81% ± 2.52%` (`[68.57%, 60.00%, 62.86%]`) | TBD (needs Linux x86_64 `/dev/kvm`) |

## Notes & Caveats

- **Verified live vs. containerized parity**: All **116/116** deterministic oracles have been verified live on Pixel 6 API-33 (`arm64-v8a` HVF), and offline unit/isolation tests plus `harbor lint` (Harbor `>= 0.30.0`, `0` findings) pass. Running full Harbor `linux/amd64` container parity still requires a Linux `x86_64` host with `/dev/kvm` (Daytona Firecracker microVMs lack `/dev/kvm` and cap disk at 10 GB).
- **Container & AVD hardening**: `environment/emulator/Dockerfile` sets `hw.keyboard = yes` in AVD `config.ini` (required for `monkey` during upstream `setup_apps`) and `ENV GRPC_VERBOSITY=ERROR GRPC_ENABLE_FORK_SUPPORT=0 GLOG_minloglevel=2` (prevents `grpcio` fork warnings from corrupting `adb_controller` `stdout`); `boot.sh` exports the same env vars and disables Play Protect adb verification (`package_verifier_enable 0`, `verifier_verify_adb_installs 0`).
- `RecipeDeleteMultipleRecipesWithConstraint`: upstream's seed-index-0 instance is degenerate (nothing to delete), so the exporter uses seed index 1.
- Information-retrieval answers are comma-split by upstream's checker, so ground-truth strings that contain commas may not be satisfiable by anyone (including this oracle).
- Date/time is frozen to Oct 2023 by upstream setup; tasks derived from "now" at export time (e.g. `MarkorCreateFolder` folder name) are frozen in `tasks.json`.
- App APKs, OsmAnd map data (`Liechtenstein_europe.obf`), and `accessibility_forwarder.apk` are pre-fetched into `/tmp/android_world/app_data/` at Docker build time (`environment/emulator/Dockerfile`), so first-boot `setup_apps` installs locally without runtime HTTPS downloads.
- Each generated task includes `environment/docker-compose.yaml` (running an isolated `emulator` sidecar with `/dev/kvm` and a `/ready` `healthcheck`, plus a lightweight `main` agent container talking to the sidecar via the non-secret `5002` RPC bridge, `5037` ADB, and `9222` CDP tunnels). If `/dev/kvm` is absent, `boot.sh` fails fast unless `ANDROIDWORLD_ALLOW_TCG=1` is set explicitly for slow multi-threaded software emulation debugging.

## Troubleshooting

- **Missing `/dev/kvm` or emulator boot timeout (`-accel off`)**: Running the x86_64 API-33 emulator without KVM hardware acceleration is too slow and typically hits boot timeouts (`boot.sh` fails fast when `/dev/kvm` is absent unless `ANDROIDWORLD_ALLOW_TCG=1` is set). Verify host capability with `scripts/check_emulator_host.sh` before running trials; use a Linux `x86_64` host with `/dev/kvm` (Docker via `environment/docker-compose.yaml` or bare-metal/VM KVM) rather than Apple Silicon or Daytona sandboxes without `/dev/kvm`.
- **First-boot app setup failures**: Benchmark APKs, OsmAnd maps, and `accessibility_forwarder.apk` are pre-cached in the `emulator` image during `docker build`, so `setup_apps` installs from `/tmp/android_world/app_data/` without runtime network access. Inspect `/logs/aw/emulator.log` and `/logs/aw/daemon.log` inside the `emulator` sidecar container if initialization fails.
- **Harbor version compatibility**: Generated tasks use Harbor `>= 0.30.0` `environment_mode = "separate"` with `[[verifier.collect]]` sidecar scoring and sidecar artifact collection. Ensure `harbor>=0.30.0` is installed when running `harbor lint` or `harbor run`.

## Citation

```bibtex
@misc{rawles2024androidworld,
  title={AndroidWorld: A Dynamic Benchmarking Environment for Autonomous Agents},
  author={Christopher Rawles and Sarah Clinckemaillie and Yifan Chang and Jonathan Waltz and Gabrielle Lau and Marybeth Fair and Alice Li and William Bishop and Wei Li and Folawiyo Campbell-Ajala and Daniel Toyama and Robert Berry and Divya Tyamagundlu and Timothy Lillicrap and Oriana Riva},
  year={2024}, eprint={2405.14573}, archivePrefix={arXiv}
}
```

## Authors & Contributions

Adapter built for Harbor-Index v2.0 (WIP). Original benchmark by the AndroidWorld authors (Google Research / DeepMind).
