## Overview

> **Status: Oracle-verified (`116/116`), Parity Pending.** All **116/116** deterministic oracles are verified live on a Pixel 6 / Android 13 (API 33) emulator (`arm64-v8a` native HVF), and offline unit/isolation/parity tests pass. Harbor `linux/amd64` container parity experiments are pending Harbor team sign-off and a KVM-enabled `x86_64` Linux host.

AndroidWorld ([paper](https://arxiv.org/abs/2405.14573), [repo](https://github.com/google-research/android_world)) is a dynamic benchmark of **116 tasks across 20 real Android apps** (Contacts, Markor, Simple Calendar Pro, Simple SMS, Expense/Recipe apps, Joplin, OpenTracks, Retro Music, VLC, OsmAnd, Settings, Clock, Camera, ...), run on a Pixel 6 / Android 13 (API 33) emulator. Tasks are parameterized (random names, dates, numbers) and are scored programmatically from device state (SQLite/file/settings checks) or, for question-answering tasks, by comparing the agent's answer to ground truth.

This adapter has **116 tasks = every class in upstream `TaskRegistry('android_world')`** (91 state-changing tasks + 25 information-retrieval tasks). Each Harbor task is one (task class, seed) pair using the upstream suite seed scheme (`create_suite(n_task_combinations=1, seed=30)`: `seed = sha256("30_<Name>_0") mod 2^32`), so goal text and parameters are fixed and reproducible. No tasks are excluded from generation. MiniWoB tasks (a separate upstream family) are out of scope.

Adaptation changes: the agent is a terminal/CLI agent driving the phone through `adb` (AndroidWorld's native M3A/T3A agents use its Python env API instead); instruction text adds an `adb` how-to and, for question tasks, an answer file (`/workspace/answer.txt`) replacing the in-env `answer` action.

## What is AndroidWorld?

A functional Android environment + benchmark for autonomous agents from Google Research. Reward is 1.0/0.0 from each task's `is_successful(env)` (composite tasks can give 0.5). Metric: success rate.

## Adapter Features

- Task list/params exported once from upstream (pinned commit `55ddaf5e`) into `tasks.json` by `scripts/export_tasks.py`; generation itself needs no emulator.
- Isolated multi-container evaluation (Harbor `>= 0.30.0` `environment_mode = "separate"` + `[[verifier.collect]]`):
  - `emulator` sidecar (`environment/emulator/`): Android SDK + pinned `platform-tools_r35.0.2-linux.zip` + API-33 `google_apis` x86_64 AVD + upstream `android_world` (pinned) + pre-fetched benchmark APKs, OsmAnd map data, and `accessibility_forwarder.apk` + in-sidecar `aw/daemon.py` (exec'd as PID 1 by `entrypoint.sh` -> `boot.sh` for fast-fail supervision) holding the single `A11yGrpcWrapper` / `AsyncEnv` instance. Scoring runs strictly on `127.0.0.1:5000` (unreachable from `main`) and requires a per-trial `0600` bearer token (`/var/run/aw/score.token`); a non-secret observation/action RPC bridge on `0.0.0.0:5002` (plus ADB `5037` and CDP `19222`) serves `main`, while emulator gRPC (`8554`) remains strictly local inside the sidecar and is never tunneled to `main`.
  - `main` agent container (`environment/Dockerfile`): lightweight image with matching pinned `platform-tools_r35.0.2-linux.zip` (`adb`), `android_world`, loopback tunnels to `emulator` (ADB `5037` and CDP `9222` only; no gRPC tunnel), and sanitized `task_meta.json` only (no `task_spec.json`, no `oracles.py`, no `daemon.py`). `T3AAgent` (`env_bridge.py`) and `-a oracle` (`solution/run_oracle.py`) proxy UI observations/actions to the sidecar's `5002` bridge without spawning a second `A11yGrpcWrapper`.
  - `solution/` (`oracles.py`, `run_oracle.py`, `oracle_spec.json`, `solve.sh`): uploaded ONLY when running `-a oracle`.
  - Separate verifier (`tests/Dockerfile`, `tests/test.sh`, `tests/grade.py`): lightweight container that grades the sidecar-collected `/var/run/aw/score.json` (and `/workspace/answer.txt` for IR tasks) without booting a second emulator.
- Verifier = original checker (unchanged) via `[[verifier.collect]]` sidecar scoring + strict separate verifier validation.
- Oracle = UI-free reference solutions, see below.
- Scenario 3 Parity Agent = `T3AAgent` (`import_path: androidworld.agents:T3AAgent` under `src/androidworld/agents/`), porting upstream `T3A` prompts, accessibility-tree observation formatting, and JSON action execution over `OPENAI_BASE_URL` / `ANTHROPIC_BASE_URL` with pinned dated models.
- `--split full|parity`.

### Oracle coverage (important)

Upstream ships **no oracle/reference solutions**. This adapter provides a deterministic oracle for **all 116 tasks**, in three kinds (method is recorded in each task's `task.toml` tags `oracle-<method>` / `oracle-kind-<kind>`):

| Method | Tasks | What it does |
|---|---|---|
| `computed` | 25 information-retrieval tasks | answer computed from the task's ground-truth proto and written to `/workspace/answer.txt` |
| `injection` | 76 | end state written directly (adb settings/files, app SQLite DBs, GPX files, generated media files), i.e. the result of the UI work with the UI bypassed, using the same seed-fixed params |
| `ui-script` | 15 | deterministic scripted UI/automation: clock, contacts, SMS (upstream helpers), browser games (Chrome DevTools), Markor+SMS |

Live emulator verification on Pixel 6 / API 33 (`arm64-v8a` HVF): **116/116** tasks pass the real upstream `initialize_task -> oracle -> is_successful == 1.0` loop (`114/116` in the full sequential sweep + `2/2` VLC tasks under both `--setup` and `--no-setup`). Offline verification (`tests/offline_harness.py` + `tests/test_oracle_static.py` + `tests/test_isolation_and_verifier.py` + `tests/test_t3a_agent.py`): `68` state tasks pass on a fake device, `25/25` IR answers are accepted, and all `116/116` oracle handlers, isolation/auth/verifier checks, `T3AAgent` prompts/actions, and in-package `original_parity_runner` checks are unit-tested.

## Generated Task Structure

```
androidworld/
├── {task_id}/                      # kebab-case upstream class name, e.g. markor-create-folder
│   ├── task.toml                   # environment_mode = "separate", [[verifier.collect]], sidecar artifacts
│   ├── instruction.md              # goal + adb how-to (+ answer-file note for QA tasks)
│   ├── environment/
│   │   ├── Dockerfile              # lightweight `main` agent image (adb + android_world + socat; no secrets)
│   │   ├── docker-compose.yaml     # isolated `emulator` sidecar (/dev/kvm + /ready healthcheck) + `main`
│   │   ├── agent_entrypoint.sh     # loopback ADB/CDP tunnels to `emulator` sidecar (no gRPC tunnel)
│   │   ├── wait_for_emulator.sh    # idempotent tunnel + `adb get-state` readiness check
│   │   ├── task_meta.json          # sanitized metadata only (goal, name, seed, complexity, answer_task)
│   │   └── emulator/               # sidecar build context (unreachable from `main`)
│   │       ├── Dockerfile          # linux/amd64, Android SDK + AVD (hw.keyboard=yes) + android_world
│   │       ├── task_spec.json      # class name, seed, pickled params (no oracle code)
│   │       └── aw/                 # daemon.py (127.0.0.1:5000 bearer-auth + 5002 bridge), client.py, boot.sh, entrypoint.sh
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
`parity` = deterministic 35-task subset selecting **up to 2 tasks per app family** ordered by `sha256(name)` (`16×2 + 3×1 = 35`, because 3 families have only 1 task). Note that this family-capped selection is **not proportional to family size** (for example, the 25 information-retrieval tasks and 16 `system` tasks each contribute 2/35 tasks); this is a proposal pending maintainer confirmation and we are open to switching to proportional sampling before running KVM parity.
To regenerate `tasks.json` from upstream: `python scripts/export_tasks.py --aw-path <android_world checkout> --out src/androidworld/tasks.json` (needs `pip install` of upstream deps and compiled protos).

## Comparison with Original Benchmark (Parity)

Harbor-side `linux/amd64` container parity is awaiting a Linux `x86_64` host with `/dev/kvm`. **WIP status:** `parity_experiment.json` remains template-only until Harbor-side KVM runs complete; the original-side 3×35 baseline below was collected early while awaiting KVM access and will be re-run if the parity subset or contract changes.

- **Symmetric split & agent architecture:** On the **original side**, `./original_parity_runner/run_parity.sh` (invoked from `src/androidworld/`) runs **upstream `android_world.agents.t3a.T3A` via `suite_utils.run()`** (sharing only the `T3ALlmClient` HTTP transport and fixed `tasks.json` seeds). Each invocation writes checkpoints and `parity_summary.json` to a fresh timestamped directory under `original_parity_runner/runs/` by default; resuming an interrupted run requires passing `--resume` together with an explicit `--output-dir`. On the **Harbor side**, `harbor run` executes our **`T3AAgent` port** over the Compose sidecar bridge (`5002`).
- **Subset sampling note:** The current 35-task `--split parity` subset selects up to 2 tasks per family (`16×2 + 3×1 = 35`, not proportional to family size — e.g., 25 information-retrieval and 16 `system` tasks each get 2/35); open to switching to proportional sampling before running KVM parity if maintainers prefer.
- **Preliminary original-side baseline:** **3 full 35-task `--split parity` runs** (upstream `T3A` via `suite_utils.run()` + `anthropic/claude-sonnet-4-6` on Apple M5 HVF, `105` total trials, `0` exceptions): `[68.57%, 60.00%, 62.86%]` (`24/35`, `21/35`, `22/35`) → **`63.81% ± 2.52%`**.

```bash
# Harbor side (35-task --split parity subset with Scenario 3 T3AAgent)
cd src/androidworld
uv run androidworld --split parity --output-dir ../../datasets/androidworld-parity --overwrite
cd ../..
harbor run -p datasets/androidworld-parity --agent-import-path androidworld.agents:T3AAgent -m "<provider>/<pinned-dated-model-id>"

# Original upstream side (from src/androidworld/; runs upstream android_world.agents.t3a.T3A via suite_utils.run())
cd src/androidworld
./original_parity_runner/run_parity.sh --split parity --aw-path <android_world checkout> --model "anthropic/claude-sonnet-4-6"
```

| Agent | Model | Metric | Number of Runs | Dataset Size | Original Benchmark Performance | Harbor Adapter Performance |
|-------|-------|--------|------------------|--------------|------------------------------|----------------------------|
| Upstream `T3A` (original) / `T3AAgent` (Harbor) | `anthropic/claude-sonnet-4-6` | success rate | 3 (original) | 35 (parity split) | `63.81% ± 2.52%` (`[68.57%, 60.00%, 62.86%]`) | TBD (needs Linux x86_64 `/dev/kvm`) |

## Notes & Caveats

- **Verified live vs. containerized parity**: All **116/116** deterministic oracles have been verified live on Pixel 6 API-33 (`arm64-v8a` HVF), and offline unit/isolation tests plus `harbor lint` (Harbor `>= 0.30.0`, `0` findings) pass. Running full Harbor `linux/amd64` container parity still requires a Linux `x86_64` host with `/dev/kvm` (Daytona Firecracker microVMs lack `/dev/kvm` and cap disk at 10 GB).
- **Parity subset sampling**: The current 35-task `--split parity` subset selects up to 2 tasks per family (`16×2 + 3×1 = 35`: 3 single-task families) rather than sampling proportionally to family size (e.g., 25 information-retrieval and 16 `system` tasks each receive 2/35 slots). We are open to switching to proportional sampling before running Harbor-side KVM parity if maintainers prefer.
- **`max_steps` termination semantics (`suite_utils.py:261` vs Harbor)**: Upstream `suite_utils.py:261` zeroes reward if `T3A` hits `max_steps` without emitting a `status` action — in our 3×35 saved original-side runs, **32 of 105** trials (`9 + 12 + 11`; 30.5%) reached `step_budget` without emitting `status` (including 3 trials that completed task actions or emitted the exact expected answer on the final step and were zeroed to `0.0`, e.g., Run 2 `SimpleCalendarEventOnDateAtTime`). In Harbor, the sidecar verifier evaluates `task.is_successful(env)` directly so CLI agents (`claude-code`, `codex`) and `-a oracle` work without needing to emit an upstream `status` action.
- **Container & AVD hardening**: Both `environment/Dockerfile` and `environment/emulator/Dockerfile` pin the exact same `platform-tools_r35.0.2-linux.zip` release. `environment/emulator/Dockerfile` sets `hw.keyboard = yes` in AVD `config.ini` (required for `monkey` during upstream `setup_apps`) and `ENV GRPC_VERBOSITY=ERROR GRPC_ENABLE_FORK_SUPPORT=0 GLOG_minloglevel=2` (prevents `grpcio` fork warnings from corrupting `adb_controller` `stdout`); `boot.sh` exports the same env vars, disables Play Protect adb verification (`package_verifier_enable 0`, `verifier_verify_adb_installs 0`), and execs `daemon.py` directly as PID 1 so boot or initialization errors exit the container non-zero immediately.
- `RecipeDeleteMultipleRecipesWithConstraint`: upstream's seed-index-0 instance is degenerate (nothing to delete), so the exporter uses seed index 1.
- Information-retrieval answers are comma-split by upstream's checker, so ground-truth strings that contain commas may not be satisfiable by anyone (including this oracle).
- Date/time is frozen to Oct 2023 by upstream setup; tasks derived from "now" at export time (e.g. `MarkorCreateFolder` folder name) are frozen in `tasks.json`. For information-retrieval tasks, `scripts/export_tasks.py` exports the deterministic post-`initialize_task` goal (matching upstream date rewording) while keeping raw pre-init params in `params_pickle_b64`.
- App APKs, OsmAnd map data (`Liechtenstein_europe.obf`), and `accessibility_forwarder.apk` are pre-fetched into `/tmp/android_world/app_data/` at Docker build time (`environment/emulator/Dockerfile`), so first-boot `setup_apps` installs locally without runtime HTTPS downloads.
- Each generated task includes `environment/docker-compose.yaml` (running an isolated `emulator` sidecar requiring `/dev/kvm` with a `/ready` `healthcheck`, plus a lightweight `main` agent container talking to the sidecar via the non-secret `5002` RPC bridge, `5037` ADB, and `9222` CDP tunnels; emulator gRPC `8554` is never tunneled to `main`, and `POST /score` on `127.0.0.1:5000` is bearer-token authenticated via `/var/run/aw/score.token`). Because Compose mounts `devices: [/dev/kvm]`, running `ANDROIDWORLD_ALLOW_TCG=1` software-emulation debugging requires removing `devices: [/dev/kvm]` from `docker-compose.yaml` and passing `ANDROIDWORLD_ALLOW_TCG=1` explicitly.

## Installation / Prerequisites

- Generation: `uv` + Python 3.12 only.
- Running Harbor `linux/amd64` containers: **Linux `x86_64` host with `/dev/kvm`** (Docker via `environment/docker-compose.yaml`). Note that Daytona Firecracker microVMs lack `/dev/kvm` and cap disk at 10 GB, and hosts without KVM cannot run the `x86_64` emulator at usable speed. Preflight: `scripts/check_emulator_host.sh [task-dir]`.
- Resources per task: ~4 CPU, 8 GB RAM, 30 GB disk. First boot installs the pre-cached benchmark apps onto the fresh AVD and is slow.
- Requires **Harbor `>= 0.30.0`** for `environment_mode = "separate"`, `[[verifier.collect]]` sidecar hooks, and sidecar artifact collection (`harbor lint` passes with `0` findings).

## Troubleshooting

- **Missing `/dev/kvm` or emulator boot timeout (`-accel off`)**: `environment/docker-compose.yaml` mounts `devices: [/dev/kvm]`, so Docker Compose requires a host with `/dev/kvm`. Running the x86_64 API-33 emulator without KVM hardware acceleration is too slow for normal runs; to debug with software emulation (`ANDROIDWORLD_ALLOW_TCG=1`), you must remove `devices: [/dev/kvm]` from `docker-compose.yaml` and pass `ANDROIDWORLD_ALLOW_TCG=1` explicitly. Verify host capability with `scripts/check_emulator_host.sh` before running trials; use a Linux `x86_64` host with `/dev/kvm` rather than Apple Silicon or Daytona sandboxes without `/dev/kvm`.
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
