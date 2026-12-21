"""Standalone oracle runner executed inside `main` ONLY when `-a oracle` is used.

Loads `/solution/oracle_spec.json`, connects to the `emulator` sidecar via pure
ADB (`AdbController` + `AdbCallParser` over loopback 5037) and the sidecar's
non-secret observation/action HTTP bridge (`AW_EMULATOR_HOST:5002`) — NEVER
instantiating a second `A11yGrpcWrapper` inside `main`. Instantiates the
upstream task class with the seed-fixed params (without calling
`initialize_task` again) and runs `oracles.run(...)`.
"""
import argparse
import base64
import inspect
import json
import os
import pickle
import shutil
import sys
import tempfile
import urllib.request
from pathlib import Path

ORACLE_SPEC_PATH = Path("/solution/oracle_spec.json")


def _resolve_adb_path() -> str:
    sdk_root = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT") or "/opt/android"
    return shutil.which("adb") or os.path.join(sdk_root, "platform-tools", "adb")


def _remote_bridge_base() -> str | None:
    emu_host = os.environ.get("AW_EMULATOR_HOST", "").strip()
    if not emu_host or emu_host in ("127.0.0.1", "localhost"):
        return None
    bridge_port = os.environ.get("AW_EMULATOR_BRIDGE_PORT", "5002").strip() or "5002"
    return f"http://{emu_host}:{bridge_port}"


class RemoteBridgeController:
    """Thin ADB + sidecar-bridge controller avoiding a second `A11yGrpcWrapper`."""

    def __init__(
        self,
        adb_path: str,
        bridge_base: str,
        *,
        adb_server_port: int = 5037,
        device_name: str = "emulator-5554",
    ):
        from android_env.components import adb_call_parser, adb_controller, config_classes

        cfg = config_classes.AdbControllerConfig(
            adb_path=adb_path,
            adb_server_port=adb_server_port,
            device_name=device_name,
        )
        self._adb_controller = adb_controller.AdbController(cfg)
        sig = inspect.signature(adb_call_parser.AdbCallParser.__init__)
        if "tmp_dir" in sig.parameters:
            self._parser = adb_call_parser.AdbCallParser(
                adb_controller=self._adb_controller,
                tmp_dir=tempfile.gettempdir(),
            )
        else:
            self._parser = adb_call_parser.AdbCallParser(
                adb_controller=self._adb_controller,
            )
        self._bridge_base = bridge_base.rstrip("/")
        self.env = self

    def execute_adb_call(self, request):
        return self._parser.parse(request)

    def get_ui_elements(self):
        from android_world.env import representation_utils

        url = f"{self._bridge_base}/state"
        body = json.dumps({"wait_to_stabilize": False, "include_screenshot": False}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            payload = json.loads(resp.read().decode("utf-8"))

        elements = []
        for item in payload.get("ui_elements") or []:
            b = item.get("bbox_pixels")
            bbox = (
                representation_utils.BoundingBox(
                    x_min=b["x_min"],
                    x_max=b["x_max"],
                    y_min=b["y_min"],
                    y_max=b["y_max"],
                )
                if b is not None
                else None
            )
            elements.append(
                representation_utils.UIElement(
                    text=item.get("text"),
                    content_description=item.get("content_description"),
                    class_name=item.get("class_name"),
                    bbox_pixels=bbox,
                    is_visible=item.get("is_visible", True),
                    is_clickable=item.get("is_clickable", False),
                    is_enabled=item.get("is_enabled", True),
                )
            )
        return elements

    def pull_file(self, remote_db_file_path: str, timeout_sec: float | None = None):
        from android_world.utils import file_utils

        return file_utils.tmp_directory_from_device(
            os.path.dirname(remote_db_file_path),
            self,
            timeout_sec,
        )

    def push_file(
        self,
        local_db_file_path: str,
        remote_db_file_path: str,
        timeout_sec: float | None = None,
    ) -> None:
        from android_world.utils import file_utils

        remote_dir = os.path.dirname(remote_db_file_path)
        file_utils.clear_directory(remote_dir, self)
        file_utils.copy_data_to_device(
            local_db_file_path,
            remote_db_file_path,
            self,
            timeout_sec,
        )


class RemoteBridgeEnv:
    """Thin AsyncEnv-compatible wrapper backed by `RemoteBridgeController`."""

    def __init__(self, adb_path: str, bridge_base: str):
        self.controller = RemoteBridgeController(adb_path=adb_path, bridge_base=bridge_base)
        self.interaction_cache = ""

    @property
    def logical_screen_size(self) -> tuple[int, int]:
        from android_world.env import adb_utils

        return adb_utils.get_logical_screen_size(self.controller)

    @property
    def device_screen_size(self) -> tuple[int, int]:
        from android_world.env import adb_utils

        boundary = adb_utils.get_physical_frame_boundary(self.controller)
        return (int(boundary[2]), int(boundary[3]))


def _build_env():
    adb_path = _resolve_adb_path()
    bridge_base = _remote_bridge_base()
    if bridge_base:
        return RemoteBridgeEnv(adb_path=adb_path, bridge_base=bridge_base)

    from android_world.env import env_launcher

    return env_launcher.load_and_setup_env(
        console_port=5554,
        emulator_setup=False,
        freeze_datetime=False,
        adb_path=adb_path,
    )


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
    import oracles

    env = _build_env()
    cls = registry.TaskRegistry().get_registry("android_world")[spec["name"]]
    params = pickle.loads(base64.b64decode(spec["params_pickle_b64"]))
    task = cls(params)
    result = oracles.run(env, task, spec)
    print(json.dumps({"result": result}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
