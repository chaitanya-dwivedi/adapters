#!/usr/bin/env python3
"""Symmetric upstream AndroidWorld parity runner for T3A.

Runs upstream ``android_world.agents.t3a.T3A`` against upstream ``android_world``
using the exact same 35-task ``--split parity`` list (or ``--split full``),
exact fixed seeds & pickled task parameters from ``src/androidworld/tasks.json``
(including ``RecipeDeleteMultipleRecipesWithConstraint`` seed index 1), and the
exact same pinned dated model + OpenAI-compatible / Anthropic endpoint settings
as Harbor's ``T3AAgent``.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import os
import pickle
import random
import shutil
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ADAPTER_DIR = Path(__file__).resolve().parents[1]
ADAPTER_SRC = ADAPTER_DIR / "src"
DEFAULT_TASKS_JSON = ADAPTER_SRC / "androidworld" / "tasks.json"
DEFAULT_AW_PATH = Path(os.environ.get("ANDROID_WORLD_PATH", str(ADAPTER_DIR / "android_world")))
SUITE_SEED = 30

if str(ADAPTER_SRC) not in sys.path:
    sys.path.insert(0, str(ADAPTER_SRC))

from androidworld.adapter import parity_subset  # noqa: E402
from androidworld.agents.llm import T3ALlmClient, make_upstream_llm_wrapper  # noqa: E402
from androidworld.agents.t3a_core import (  # noqa: E402
    DEFAULT_MAX_RETRY,
    DEFAULT_MAX_TOKENS,
    DEFAULT_TEMPERATURE,
    allocate_step_budget,
)


def compute_task_seed(name: str, seed_index: int = 0, suite_seed: int = SUITE_SEED) -> int:
    """Mirror ``export_tasks.py`` / ``suite_utils.create_suite`` seed derivation."""
    return (
        int(hashlib.sha256(f"{suite_seed}_{name}_{seed_index}".encode()).hexdigest(), 16)
        % 2**32
    )


def load_task_entries(
    tasks_json: Path = DEFAULT_TASKS_JSON,
    *,
    split: str = "parity",
    task_ids: list[str] | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Load the exact same task entries (and seeds) selected by ``AndroidWorldAdapter``."""
    tasks = json.loads(Path(tasks_json).read_text(encoding="utf-8"))
    if split == "parity":
        tasks = parity_subset(tasks)
    elif split != "full":
        raise ValueError(f"unknown split {split!r}")

    if task_ids:
        wanted = {x.lower() for x in task_ids}
        tasks = [
            t
            for t in tasks
            if t["name"].lower() in wanted
            or _kebab_id(t["name"]) in wanted
        ]
    if limit is not None:
        tasks = tasks[:limit]
    return tasks


def _kebab_id(name: str) -> str:
    import re

    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "-", name)
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def instantiate_task_from_entry(
    entry: dict[str, Any],
    task_registry: dict[str, Any],
) -> Any:
    """Instantiate an upstream ``TaskEval`` matching ``tasks.json`` seed & params."""
    name = entry["name"]
    if name not in task_registry:
        raise KeyError(f"Task {name!r} not found in upstream android_world registry")
    cls = task_registry[name]

    expected_seed = compute_task_seed(name, int(entry.get("seed_index", 0)))
    if int(entry["seed"]) != expected_seed:
        raise ValueError(
            f"Seed mismatch for {name} (seed_index={entry.get('seed_index')}): "
            f"tasks.json has {entry['seed']}, expected {expected_seed}"
        )

    blob = base64.b64decode(entry["params_pickle_b64"])
    params = pickle.loads(blob)
    if int(params.get("seed", -1)) != int(entry["seed"]):
        raise ValueError(
            f"Unpickled params seed mismatch for {name}: "
            f"{params.get('seed')} != {entry['seed']}"
        )

    task = cls(params)
    if entry.get("family") == "abc":
        from android_world.task_evals.information_retrieval import (
            information_retrieval as ir_mod,
            proto_utils,
        )

        # Verify post-init goal on a seeded copy while keeping `task` pre-init
        # for upstream suite_utils.run() -> task.initialize_task(env).
        check_task = cls(pickle.loads(blob))
        random.seed(int(entry["seed"]))
        proto_utils.initialize_proto(check_task.task, check_task.params)
        ir_mod._maybe_replace_date(check_task.params)  # noqa: SLF001
        actual_goal = check_task.goal
    else:
        actual_goal = task.goal

    if actual_goal != entry["goal"]:
        raise ValueError(
            f"Goal mismatch for {name}: {actual_goal!r} != {entry['goal']!r}"
        )
    return task


def build_suite_from_entries(
    entries: list[dict[str, Any]],
    task_registry: dict[str, Any],
    *,
    suite_cls: type | None = None,
) -> Any:
    """Build an upstream ``suite_utils.Suite`` in exact task order."""
    if suite_cls is None:
        from android_world import suite_utils

        suite_cls = suite_utils.Suite

    suite_dict = {
        entry["name"]: [instantiate_task_from_entry(entry, task_registry)]
        for entry in entries
    }
    suite = suite_cls(suite_dict)
    suite.suite_family = "android_world"
    return suite


def find_adb_path(explicit: str | None = None) -> str:
    if explicit:
        return explicit
    which = shutil.which("adb")
    if which:
        return which
    for candidate in (
        os.path.expanduser("~/Library/Android/sdk/platform-tools/adb"),
        os.path.expanduser("~/Android/Sdk/platform-tools/adb"),
        "/opt/android/platform-tools/adb",
    ):
        if os.path.isfile(candidate):
            return candidate
    raise FileNotFoundError("adb binary not found; pass --adb-path explicitly")


def summarize_results(
    entries: list[dict[str, Any]],
    episodes: list[dict[str, Any]],
) -> dict[str, Any]:
    """Summarize upstream ``suite_utils.run`` metadata against ``entries``."""
    by_name = {ep.get("task_template"): ep for ep in episodes}
    per_task = []
    scored_values: list[float] = []
    unscored_names: list[str] = []
    for entry in entries:
        name = entry["name"]
        ep = by_name.get(name, {})
        raw_score = ep.get("is_successful")
        if raw_score is None or (isinstance(raw_score, float) and math.isnan(raw_score)):
            score: float | None = None
            scored = False
            unscored_names.append(name)
        else:
            score = float(raw_score)
            scored = True
            scored_values.append(score)
        per_task.append(
            {
                "name": name,
                "family": entry["family"],
                "seed": entry["seed"],
                "seed_index": entry.get("seed_index", 0),
                "complexity": entry["complexity"],
                "step_budget": allocate_step_budget(entry["complexity"]),
                "scored": scored,
                "score": score,
                "episode_length": ep.get("episode_length"),
                "run_time": ep.get("run_time"),
                "exception_info": ep.get("exception_info"),
            }
        )

    mean = (sum(scored_values) / len(scored_values)) if scored_values else None
    return {
        "total_tasks": len(entries),
        "scored_tasks": len(scored_values),
        "unscored_tasks": {
            "count": len(unscored_names),
            "names": unscored_names,
        },
        "mean_success_rate": mean,
        "tasks": per_task,
    }


def _default_output_dir() -> Path:
    """Return a fresh timestamped run directory so consecutive runs never collide."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return ADAPTER_DIR / "original_parity_runner" / "runs" / f"run_{stamp}_{uuid.uuid4().hex[:6]}"


def _has_prior_run_artifacts(output_dir: Path) -> bool:
    if not output_dir.is_dir():
        return False
    if (output_dir / "parity_summary.json").exists():
        return True
    return any(output_dir.glob("*.pkl.gz")) or any(output_dir.glob("*.pkl"))


def _resolve_output_dir(output_dir: Path | None, *, resume: bool) -> Path:
    """Resolve output directory and prevent accidental checkpoint reuse without --resume."""
    if output_dir is None:
        if resume:
            raise SystemExit("--resume requires an explicit --output-dir.")
        return _default_output_dir()
    if output_dir.exists() and not output_dir.is_dir():
        raise SystemExit(f"--output-dir exists and is not a directory: {output_dir}")
    if _has_prior_run_artifacts(output_dir) and not resume:
        raise SystemExit(
            f"Output directory already contains prior run artifacts: {output_dir}. "
            "Pass a fresh --output-dir or pass --resume explicitly to reuse checkpoints."
        )
    return output_dir


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run upstream AndroidWorld T3A on Harbor's fixed parity split."
    )
    parser.add_argument("--model", required=True, help="Pinned dated model ID.")
    parser.add_argument(
        "--split",
        choices=["parity", "full"],
        default="parity",
        help="parity (35 tasks, up to 2 per family) or full (116 tasks).",
    )
    parser.add_argument(
        "--tasks-json",
        type=Path,
        default=DEFAULT_TASKS_JSON,
        help="Path to src/androidworld/tasks.json.",
    )
    parser.add_argument(
        "--aw-path",
        type=Path,
        default=DEFAULT_AW_PATH,
        help="Path to upstream android_world checkout.",
    )
    parser.add_argument("--task-ids", nargs="+", default=None)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument(
        "--api-format",
        choices=["auto", "openai", "anthropic"],
        default="auto",
    )
    parser.add_argument("--base-url", default=None)
    parser.add_argument("--temperature", type=float, default=DEFAULT_TEMPERATURE)
    parser.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS)
    parser.add_argument("--max-retry", type=int, default=DEFAULT_MAX_RETRY)
    parser.add_argument("--console-port", type=int, default=5554)
    parser.add_argument("--grpc-port", type=int, default=8554)
    parser.add_argument("--adb-path", default=None)
    parser.add_argument("--perform-emulator-setup", action="store_true")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Directory for run checkpoints and parity_summary.json (defaults to a fresh timestamped directory).",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Explicitly resume from existing checkpoints inside --output-dir.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate task list, seeds, and LLM config without running emulator.",
    )
    args = parser.parse_args(argv)

    output_dir = _resolve_output_dir(args.output_dir, resume=args.resume)

    entries = load_task_entries(
        args.tasks_json,
        split=args.split,
        task_ids=args.task_ids,
        limit=args.limit,
    )
    if not entries:
        raise SystemExit("No tasks matched selection.")

    if args.dry_run:
        summary = {
            "split": args.split,
            "model": args.model,
            "output_dir": str(output_dir),
            "temperature": args.temperature,
            "max_tokens": args.max_tokens,
            "task_count": len(entries),
            "tasks": [
                {
                    "name": e["name"],
                    "family": e["family"],
                    "seed": e["seed"],
                    "seed_index": e.get("seed_index", 0),
                    "complexity": e["complexity"],
                    "step_budget": allocate_step_budget(e["complexity"]),
                }
                for e in entries
            ],
        }
        print(json.dumps(summary, indent=2))
        return 0

    if str(args.aw_path) not in sys.path:
        sys.path.insert(0, str(args.aw_path))

    from android_world import checkpointer as checkpointer_lib
    from android_world import registry
    from android_world import suite_utils
    from android_world.agents import t3a
    from android_world.env import env_launcher

    client = T3ALlmClient(
        model_name=args.model,
        api_format=args.api_format,
        base_url=args.base_url,
        temperature=args.temperature,
        max_tokens=args.max_tokens,
        max_retry=args.max_retry,
    )
    llm_wrapper = make_upstream_llm_wrapper(client)

    adb_path = find_adb_path(args.adb_path)
    env = env_launcher.load_and_setup_env(
        console_port=args.console_port,
        emulator_setup=args.perform_emulator_setup,
        adb_path=adb_path,
        grpc_port=args.grpc_port,
    )
    try:
        reg = registry.TaskRegistry().get_registry(
            registry.TaskRegistry.ANDROID_WORLD_FAMILY
        )
        suite = build_suite_from_entries(entries, reg, suite_cls=suite_utils.Suite)
        agent = t3a.T3A(env, llm_wrapper)
        agent.transition_pause = None
        agent.name = f"t3a_{args.model}"

        output_dir.mkdir(parents=True, exist_ok=True)
        episodes = suite_utils.run(
            suite,
            agent,
            checkpointer=checkpointer_lib.IncrementalCheckpointer(str(output_dir)),
            demo_mode=False,
        )
    finally:
        env.close()

    summary = summarize_results(entries, episodes)
    summary.update(
        {
            "split": args.split,
            "model": args.model,
            "endpoint_url": client.endpoint_url,
            "protocol": client.protocol,
            "temperature": args.temperature,
            "max_tokens": args.max_tokens,
        }
    )
    summary_path = output_dir / "parity_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    mean_str = (
        f"{summary['mean_success_rate']:.4f}"
        if summary["mean_success_rate"] is not None
        else "n/a"
    )
    print(
        f"Completed {summary['scored_tasks']}/{summary['total_tasks']} tasks "
        f"(unscored={summary['unscored_tasks']['count']}); "
        f"mean_success_rate={mean_str}; "
        f"wrote {summary_path}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
