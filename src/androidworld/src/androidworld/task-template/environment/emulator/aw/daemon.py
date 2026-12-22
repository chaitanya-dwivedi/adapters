"""Isolated sidecar AndroidWorld daemon.

Holds the single AndroidWorld `AsyncEnv` (single `A11yGrpcWrapper` owner) and the
instantiated task object (many `is_successful` implementations depend on state
captured during `initialize_task`, so init and scoring must happen in the same
process).

Runs two HTTP servers sharing `STATE["env"]` under `LOCK`:
1. Private scoring server on 127.0.0.1:5000 (unreachable from `main`):
     GET  /ready  -> 200 once the emulator is up and task.initialize_task() has finished
     POST /score  -> requires `Authorization: Bearer <token>` from `/var/run/aw/score.token` (0600);
                     for state tasks:  {"mode": "state", "score": float}
                     for answer tasks: {"mode": "answer", "match_types": [...],
                                        "tolerance": float|None, "expected_answers": [...]}
2. Non-secret observation/action RPC bridge on 0.0.0.0:5002 (for `main` T3AAgent/oracle):
     GET  /health, /ready -> readiness status only (no secrets)
     POST /reset          -> Wi-Fi-safe Home reset + hide_automation_ui (no env.reset())
     POST /state          -> UI elements, description, logical_screen_size, optional PNG b64
     POST /step           -> executes JSONAction and returns post-action state
   NEVER exposes /score, /oracle, task_spec.json, or ground-truth parameters.
"""
import base64
import datetime
import hmac
import io
import json
import os
import pickle
import secrets
import shutil
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TASK_SPEC_PATH = Path("/opt/aw/task_spec.json")
APPS_MARKER = Path("/opt/aw/.apps_ready")
CACHED_A11Y_APK = Path("/tmp/android_world/app_data/2024.05.13-accessibility_forwarder.apk")
SCORE_TOKEN_PATH = Path(os.environ.get("AW_SCORE_TOKEN_PATH", "/var/run/aw/score.token"))
DAEMON_LOG_PATH = Path(os.environ.get("AW_DAEMON_LOG_PATH", "/logs/aw/daemon.log"))
SCORE_TOKEN = ""
SPEC = None
STATE = {"ready": False, "error": None, "env": None, "task": None}
LOCK = threading.Lock()
DATE_FORMAT = "%B %d %Y"


def _log(msg: str, *, err: bool = False) -> None:
    """Write message to container stdout/stderr (`docker logs`) and append to DAEMON_LOG_PATH."""
    print(msg, file=sys.stderr if err else sys.stdout, flush=True)
    try:
        DAEMON_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with DAEMON_LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(msg + "\n")
    except OSError:
        pass


def _init_score_token() -> str:
    """Generate and atomically persist a per-trial 0600 bearer token for POST /score."""
    global SCORE_TOKEN
    token = secrets.token_hex(32)
    SCORE_TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = SCORE_TOKEN_PATH.with_name(SCORE_TOKEN_PATH.name + ".tmp")
    fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.chmod(fd, 0o600)
        os.write(fd, (token + "\n").encode("ascii"))
    finally:
        os.close(fd)
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, SCORE_TOKEN_PATH)
    os.chmod(SCORE_TOKEN_PATH, 0o600)
    SCORE_TOKEN = token
    return token


def _get_spec() -> dict:
    global SPEC
    if SPEC is None:
        SPEC = json.loads(TASK_SPEC_PATH.read_text(encoding="utf-8"))
    return SPEC


def _install_cached_a11y_apk_hook() -> bool:
    """Use pre-fetched accessibility_forwarder.apk from build-time cache when present."""
    if not CACHED_A11Y_APK.is_file():
        return False
    try:
        from android_env.wrappers import a11y_grpc_wrapper
    except ImportError:
        return False
    if not hasattr(a11y_grpc_wrapper, "_get_accessibility_forwarder_apk"):
        return False
    apk_bytes = CACHED_A11Y_APK.read_bytes()
    a11y_grpc_wrapper._get_accessibility_forwarder_apk = lambda _b=apk_bytes: _b  # noqa: SLF001
    return True


def _reset_home_and_ui(env, go_home: bool = True) -> None:
    """Reset to Home screen and hide automation overlay WITHOUT calling env.reset().

    Calling `env.reset()` invokes `A11yGrpcWrapper.reset()` ->
    `attempt_enable_networking()` -> `adb shell svc wifi enable`, which clobbers
    Wi-Fi-off tasks initialized by `task.initialize_task(env)`.
    """
    if go_home:
        from android_world.env import adb_utils

        adb_utils.press_home_button(env.controller)
    env.hide_automation_ui()


def _build_task(spec: dict | None = None):
    # NB: information-retrieval classes are created dynamically (cls.__module__ == "abc"),
    # so look classes up through the upstream registry rather than by module path.
    from android_world import registry

    spec = spec or _get_spec()
    cls = registry.TaskRegistry().get_registry("android_world")[spec["name"]]
    params = pickle.loads(base64.b64decode(spec["params_pickle_b64"]))
    return cls(params)


def _init(exit_on_error: bool = False):
    try:
        _install_cached_a11y_apk_hook()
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
        task.initialize_task(env)
        assert task.goal == spec["goal"], "goal mismatch vs. exported spec"
        _reset_home_and_ui(env, go_home=bool(getattr(task, "start_on_home_screen", True)))
        STATE.update(env=env, task=task, ready=True)
        _log("[aw-daemon] ready")
    except Exception:  # noqa: BLE001
        STATE["error"] = traceback.format_exc()
        _log(STATE["error"], err=True)
        if exit_on_error:
            os._exit(1)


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


def _fetch_state(env, transition_pause=None, wait_to_stabilize=None):
    if transition_pause is not None:
        pause = float(transition_pause)
        if pause > 0:
            time.sleep(pause)
        return env.get_state(wait_to_stabilize=False)
    stabilize = True if wait_to_stabilize is None else bool(wait_to_stabilize)
    return env.get_state(wait_to_stabilize=stabilize)


def _serialize_ui_element(el) -> dict:
    b = getattr(el, "bbox_pixels", None)
    bbox = (
        {
            "x_min": b.x_min,
            "x_max": b.x_max,
            "y_min": b.y_min,
            "y_max": b.y_max,
        }
        if b is not None
        else None
    )
    return {
        "text": getattr(el, "text", None),
        "content_description": getattr(el, "content_description", None),
        "class_name": getattr(el, "class_name", None),
        "is_visible": getattr(el, "is_visible", True),
        "is_clickable": getattr(el, "is_clickable", False),
        "is_enabled": getattr(el, "is_enabled", True),
        "bbox_pixels": bbox,
    }


def _encode_screenshot_b64(pixels) -> str | None:
    if pixels is None:
        return None
    from PIL import Image

    buf = io.BytesIO()
    Image.fromarray(pixels).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _state_response(
    env,
    *,
    transition_pause=None,
    wait_to_stabilize=None,
    include_screenshot: bool = False,
) -> dict:
    from android_world.agents import t3a

    state = _fetch_state(env, transition_pause, wait_to_stabilize)
    logical_screen_size = env.logical_screen_size
    ui_elements = state.ui_elements
    description = t3a._generate_ui_elements_description_list_full(  # noqa: SLF001
        ui_elements,
        logical_screen_size,
    )
    serialized_elements = [_serialize_ui_element(el) for el in ui_elements]
    screenshot_b64 = _encode_screenshot_b64(state.pixels) if include_screenshot else None
    return {
        "ok": True,
        "ui_elements_description": description,
        "num_ui_elements": len(ui_elements),
        "logical_screen_size": list(logical_screen_size),
        "ui_elements": serialized_elements,
        "screenshot_png_b64": screenshot_b64,
    }


def _bridge_reset(body: dict) -> dict:
    _reset_home_and_ui(STATE["env"], go_home=bool(body.get("go_home", True)))
    return {"ok": True}


def _bridge_state(body: dict) -> dict:
    return _state_response(
        STATE["env"],
        transition_pause=body.get("transition_pause"),
        wait_to_stabilize=body.get("wait_to_stabilize"),
        include_screenshot=bool(body.get("include_screenshot", False)),
    )


def _bridge_step(body: dict) -> dict:
    from android_world.env import json_action

    env = STATE["env"]
    action_dict = body.get("action") or {}
    converted = json_action.JSONAction(**action_dict)
    env.execute_action(converted)
    payload = _state_response(
        env,
        transition_pause=body.get("transition_pause"),
        wait_to_stabilize=body.get("wait_to_stabilize"),
        include_screenshot=bool(body.get("include_screenshot", False)),
    )
    return {
        "ok": True,
        "after_element_list": payload["ui_elements_description"],
        "num_ui_elements": payload["num_ui_elements"],
        "logical_screen_size": payload["logical_screen_size"],
        "ui_elements": payload["ui_elements"],
        "screenshot_png_b64": payload["screenshot_png_b64"],
    }


class H(BaseHTTPRequestHandler):
    """Private localhost-only scoring handler (127.0.0.1:5000)."""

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
        if self.path != "/score":
            return self._send(404, {})
        auth = self.headers.get("Authorization") or ""
        expected = f"Bearer {SCORE_TOKEN}" if SCORE_TOKEN else ""
        if not expected or not hmac.compare_digest(auth, expected):
            return self._send(401, {"error": "unauthorized"})
        if not STATE["ready"]:
            return self._send(503, {"error": STATE["error"] or "not ready"})
        try:
            with LOCK:
                return self._send(200, _score())
        except Exception:  # noqa: BLE001
            return self._send(500, {"error": traceback.format_exc()})

    def log_message(self, *a):  # quiet
        pass


class BridgeHandler(BaseHTTPRequestHandler):
    """Non-secret observation/action RPC bridge handler (0.0.0.0:5002)."""

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path in ("/health", "/ready"):
            if STATE["error"]:
                return self._send(500, {"ok": False, "error": STATE["error"]})
            if STATE["ready"]:
                return self._send(200, {"ok": True, "ready": True})
            return self._send(503, {"ok": False, "ready": False})
        self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        if self.path not in ("/reset", "/state", "/step"):
            return self._send(404, {"error": "not found"})
        if not STATE["ready"]:
            return self._send(503, {"error": STATE["error"] or "not ready"})
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            return self._send(400, {"error": f"invalid json: {exc}"})
        if not isinstance(body, dict):
            return self._send(400, {"error": "JSON body must be an object"})
        try:
            with LOCK:
                if self.path == "/reset":
                    return self._send(200, _bridge_reset(body))
                if self.path == "/state":
                    return self._send(200, _bridge_state(body))
                if self.path == "/step":
                    return self._send(200, _bridge_step(body))
        except Exception:  # noqa: BLE001
            return self._send(500, {"error": traceback.format_exc()})
        self._send(404, {"error": "not found"})

    def log_message(self, *a):  # quiet
        pass


if __name__ == "__main__":
    _get_spec()
    _init_score_token()
    threading.Thread(target=_init, kwargs={"exit_on_error": True}, daemon=True).start()
    bridge_port = int(os.environ.get("AW_BRIDGE_PORT", "5002"))
    bridge_srv = ThreadingHTTPServer(("0.0.0.0", bridge_port), BridgeHandler)
    threading.Thread(target=bridge_srv.serve_forever, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", 5000), H).serve_forever()
