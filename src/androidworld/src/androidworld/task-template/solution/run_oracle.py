"""Standalone oracle runner executed inside `main` ONLY when `-a oracle` is used.

Loads `/solution/oracle_spec.json`, connects to the `emulator` sidecar over the
loopback ADB/gRPC tunnels, instantiates the upstream task class with the seed-fixed
params (without calling `initialize_task` again), and runs `oracles.run(...)`.
"""
import argparse
import base64
import json
import os
import pickle
import shutil
import sys
from pathlib import Path

ORACLE_SPEC_PATH = Path("/solution/oracle_spec.json")


def _resolve_adb_path() -> str:
    sdk_root = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT") or "/opt/android"
    return shutil.which("adb") or os.path.join(sdk_root, "platform-tools", "adb")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--spec", default=str(ORACLE_SPEC_PATH))
    args = parser.parse_args(argv)

    spec_path = Path(args.spec)
    spec = json.loads(spec_path.read_text(encoding="utf-8"))

    sol_dir = str(Path(__file__).resolve().parent)
    if sol_dir not in sys.path:
        sys.path.insert(0, sol_dir)

    from android_world import registry
    from android_world.env import env_launcher
    import oracles

    env = env_launcher.load_and_setup_env(
        console_port=5554,
        emulator_setup=False,
        freeze_datetime=False,
        adb_path=_resolve_adb_path(),
    )
    cls = registry.TaskRegistry().get_registry("android_world")[spec["name"]]
    params = pickle.loads(base64.b64decode(spec["params_pickle_b64"]))
    task = cls(params)
    result = oracles.run(env, task, spec)
    print(json.dumps({"result": result}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
