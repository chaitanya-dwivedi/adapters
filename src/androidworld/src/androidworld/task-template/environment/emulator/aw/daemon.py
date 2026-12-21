"""Isolated sidecar AndroidWorld daemon (bound strictly to 127.0.0.1:5000).

Holds the AndroidWorld `env` and the instantiated task object (many `is_successful`
implementations depend on state captured during `initialize_task`, so init and scoring
must happen in the same process). Endpoints (127.0.0.1:5000 only):
  GET  /ready   -> 200 once the emulator is up and task.initialize_task() has finished
  POST /score   -> for state tasks:  {"mode": "state", "score": float}
                   for answer tasks: {"mode": "answer", "match_types": [...],
                                      "tolerance": float|None, "expected_answers": [...]}
"""
import base64
import datetime
import json
import os
import pickle
import shutil
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TASK_SPEC_PATH = Path("/opt/aw/task_spec.json")
APPS_MARKER = Path("/opt/aw/.apps_ready")
SPEC = None
STATE = {"ready": False, "error": None, "env": None, "task": None}
LOCK = threading.Lock()
DATE_FORMAT = "%B %d %Y"


def _get_spec() -> dict:
    global SPEC
    if SPEC is None:
        SPEC = json.loads(TASK_SPEC_PATH.read_text(encoding="utf-8"))
    return SPEC


def _build_task(spec: dict | None = None):
    # NB: information-retrieval classes are created dynamically (cls.__module__ == "abc"),
    # so look classes up through the upstream registry rather than by module path.
    from android_world import registry

    spec = spec or _get_spec()
    cls = registry.TaskRegistry().get_registry("android_world")[spec["name"]]
    params = pickle.loads(base64.b64decode(spec["params_pickle_b64"]))
    return cls(params)


def _init():
    try:
        from android_world.env import env_launcher

        spec = _get_spec()
        first = not APPS_MARKER.exists()
        sdk_root = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT") or "/opt/android"
        adb_path = shutil.which("adb") or os.path.join(sdk_root, "platform-tools", "adb")
        env = env_launcher.load_and_setup_env(
            console_port=5554,
            emulator_setup=first,
            freeze_datetime=True,
            adb_path=adb_path,
        )
        if first:
            APPS_MARKER.touch()
        task = _build_task(spec)
        assert task.goal == spec["goal"], "goal mismatch vs. exported spec"
        task.initialize_task(env)
        env.reset(go_home=bool(getattr(task, "start_on_home_screen", True)))
        env.hide_automation_ui()
        STATE.update(env=env, task=task, ready=True)
        print("[aw-daemon] ready", flush=True)
    except Exception:  # noqa: BLE001
        STATE["error"] = traceback.format_exc()
        print(STATE["error"], file=sys.stderr, flush=True)


def _fmt_expected_answer(a) -> str:
    if isinstance(a, datetime.datetime):
        return a.strftime(DATE_FORMAT + " %H:%M")
    if isinstance(a, datetime.date):
        return a.strftime(DATE_FORMAT)
    if isinstance(a, datetime.time):
        return a.strftime("%H:%M")
    if isinstance(a, float):
        return str(int(a)) if a == int(a) else repr(a)
    return str(a)


def _score() -> dict:
    spec = _get_spec()
    env, task = STATE["env"], STATE["task"]
    if spec.get("answer_task"):
        from android_world.task_evals.information_retrieval import proto_utils
        from android_world.task_evals.information_retrieval.proto import task_pb2

        expectations = list(task.task.success_criteria.expectations)
        match_types = [
            task_pb2.Expectation.MatchType.Name(exp.match_type)
            for exp in expectations
        ]
        tolerance = (
            float(expectations[0].tolerance)
            if expectations and expectations[0].HasField("tolerance")
            else None
        )
        expected_answers = [
            _fmt_expected_answer(a)
            for a in proto_utils.get_expected_answer(task.task)
        ]
        return {
            "mode": "answer",
            "match_types": match_types,
            "tolerance": tolerance,
            "expected_answers": expected_answers,
        }
    return {"mode": "state", "score": float(task.is_successful(env))}


class H(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path == "/ready":
            if STATE["error"]:
                return self._send(500, {"error": STATE["error"]})
            return self._send(200 if STATE["ready"] else 503, {"ready": STATE["ready"]})
        self._send(404, {})

    def do_POST(self):  # noqa: N802
        if not STATE["ready"]:
            return self._send(503, {"error": STATE["error"] or "not ready"})
        try:
            with LOCK:
                if self.path == "/score":
                    return self._send(200, _score())
        except Exception:  # noqa: BLE001
            return self._send(500, {"error": traceback.format_exc()})
        self._send(404, {})

    def log_message(self, *a):  # quiet
        pass


if __name__ == "__main__":
    _get_spec()
    threading.Thread(target=_init, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", 5000), H).serve_forever()
