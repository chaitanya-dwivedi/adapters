"""Comprehensive tests for evaluation isolation, separate verifier grading,
daemon Home reset, standalone oracles, CLI flag validation, and clean-clone pytest."""

from __future__ import annotations

import base64
import datetime
import importlib.util
import io
import json
import os
import pickle
import socket
import subprocess
import sys
import tomllib
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

TESTS_DIR = Path(__file__).resolve().parent
PROJECT_DIR = TESTS_DIR.parent
ADAPTER_SRC = PROJECT_DIR / "src"
TEMPLATE_DIR = ADAPTER_SRC / "androidworld" / "task-template"
AW_DIR = TEMPLATE_DIR / "environment" / "emulator" / "aw"
SOLUTION_DIR = TEMPLATE_DIR / "solution"
VERIFIER_DIR = TEMPLATE_DIR / "tests"

for p in (str(ADAPTER_SRC), str(SOLUTION_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import oracles  # noqa: E402
from androidworld.adapter import AndroidWorldAdapter  # noqa: E402


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# 1. Evaluation Isolation & Generated Task Schema Invariants
# ---------------------------------------------------------------------------


def test_generated_task_isolation_invariants(tmp_path: Path) -> None:
    adapter = AndroidWorldAdapter(
        tmp_path,
        task_ids=["system-wifi-turn-on", "simple-calendar-events-on-date"],
        overwrite=True,
    )
    adapter.run()

    for tid, is_ir in [
        ("system-wifi-turn-on", False),
        ("simple-calendar-events-on-date", True),
    ]:
        task_dir = tmp_path / tid
        assert task_dir.is_dir()

        # No stale bytecode copied into generated task
        assert not list(task_dir.rglob("*.pyc"))
        assert not list(task_dir.rglob("__pycache__"))

        # Main agent environment: sanitized metadata ONLY, zero secrets/oracles/daemon
        env_dir = task_dir / "environment"
        main_df = (env_dir / "Dockerfile").read_text(encoding="utf-8")
        assert "task_meta.json" in main_df
        for forbidden in ("oracles.py", "task_spec.json", "daemon.py", "/oracle", "params_pickle_b64"):
            assert forbidden not in main_df, f"{forbidden} leaked into main Dockerfile"

        assert not (env_dir / "task_spec.json").exists()
        assert not (env_dir / "aw").exists()
        assert (env_dir / "agent_entrypoint.sh").is_file()
        assert (env_dir / "wait_for_emulator.sh").is_file()

        meta = json.loads((env_dir / "task_meta.json").read_text(encoding="utf-8"))
        assert set(meta.keys()) == {
            "name",
            "family",
            "seed",
            "goal",
            "complexity",
            "answer_task",
            "start_on_home_screen",
        }
        assert meta["answer_task"] is is_ir
        for forbidden in ("params_pickle_b64", "params_repr", "oracle", "oracle_method"):
            assert forbidden not in meta

        # Emulator sidecar: has task_spec.json & aw/{daemon,client,boot,entrypoint}, NO oracles
        emu_dir = env_dir / "emulator"
        assert (emu_dir / "Dockerfile").is_file()
        assert not (emu_dir / "aw" / "oracles.py").exists()
        assert not list(emu_dir.rglob("*oracle*"))
        emu_spec = json.loads((emu_dir / "task_spec.json").read_text(encoding="utf-8"))
        assert "params_pickle_b64" in emu_spec
        assert "oracle" not in emu_spec
        assert "oracle_method" not in emu_spec
        assert emu_spec["answer_task"] is is_ir
        daemon_src = (emu_dir / "aw" / "daemon.py").read_text(encoding="utf-8")
        assert '"/oracle"' not in daemon_src
        assert "def _oracle" not in daemon_src

        # Solution dir: uploaded only for -a oracle
        sol_dir = task_dir / "solution"
        assert (sol_dir / "solve.sh").is_file()
        assert (sol_dir / "run_oracle.py").is_file()
        assert (sol_dir / "oracles.py").is_file()
        oracle_spec = json.loads((sol_dir / "oracle_spec.json").read_text(encoding="utf-8"))
        assert "params_pickle_b64" in oracle_spec
        assert "oracle" in oracle_spec
        assert "oracle_method" in oracle_spec

        # Separate verifier dir
        tests_dir = task_dir / "tests"
        assert (tests_dir / "Dockerfile").is_file()
        assert (tests_dir / "test.sh").is_file()
        assert (tests_dir / "grade.py").is_file()

        # Instruction does not expose /opt/aw/client.py or /opt/aw/boot.sh
        instr = (task_dir / "instruction.md").read_text(encoding="utf-8")
        assert "/opt/aw/client.py" not in instr
        assert "/opt/aw/boot.sh" not in instr
        assert "/opt/aw/wait_for_emulator.sh" in instr


def test_task_toml_and_docker_compose_schema_v030(tmp_path: Path) -> None:
    adapter = AndroidWorldAdapter(
        tmp_path,
        task_ids=["system-wifi-turn-on"],
        overwrite=True,
    )
    adapter.run()
    task_dir = tmp_path / "system-wifi-turn-on"

    # 1) task.toml structure + Harbor v0.30.0 TaskConfig validation when installed
    toml_data = tomllib.loads((task_dir / "task.toml").read_text(encoding="utf-8"))
    assert toml_data["verifier"]["environment_mode"] == "separate"
    assert "docker_image" not in toml_data["verifier"]["environment"]
    assert toml_data["verifier"]["environment"]["cpus"] == 1
    assert toml_data["verifier"]["environment"]["memory_mb"] == 512

    collect = toml_data["verifier"]["collect"]
    assert len(collect) == 1
    assert collect[0]["service"] == "emulator"
    assert collect[0]["command"] == "python3 /opt/aw/client.py score --out /var/run/aw/score.json"

    artifacts = toml_data["artifacts"]
    assert "/workspace/answer.txt" in artifacts
    assert {"source": "/var/run/aw/score.json", "service": "emulator"} in artifacts

    try:
        from harbor.models.task.config import TaskConfig

        cfg = TaskConfig.model_validate(toml_data)
        assert cfg.verifier.environment_mode == "separate"
        assert len(cfg.verifier.collect) == 1
        assert cfg.verifier.collect[0].service == "emulator"
    except ImportError:
        pass

    # 2) docker-compose.yaml structural validation
    compose_text = (task_dir / "environment" / "docker-compose.yaml").read_text(encoding="utf-8")
    assert "privileged: true" not in compose_text
    assert "cap_add" not in compose_text
    try:
        import yaml

        compose = yaml.safe_load(compose_text)
        assert set(compose["services"].keys()) == {"emulator", "main"}
        emu = compose["services"]["emulator"]
        main = compose["services"]["main"]
        assert emu["build"]["context"] == "./emulator"
        assert "/dev/kvm" in emu["devices"]
        assert "command" not in emu
        assert "environment" not in emu or "ANDROIDWORLD_ALLOW_TCG" not in (emu.get("environment") or {})
        assert "http://127.0.0.1:5000/ready" in " ".join(emu["healthcheck"]["test"])
        assert main["build"]["context"] == "."
        assert main["depends_on"]["emulator"]["condition"] == "service_healthy"
        assert main["environment"]["AW_EMULATOR_HOST"] == "emulator"
        assert str(main["environment"]["AW_EMULATOR_ADB_PORT"]) == "5037"
        assert "AW_EMULATOR_GRPC_PORT" not in main["environment"]
        assert str(main["environment"]["AW_EMULATOR_BRIDGE_PORT"]) == "5002"
        assert str(main["environment"]["AW_EMULATOR_CDP_PORT"]) == "19222"
    except ImportError:
        assert "context: ./emulator" in compose_text
        assert "context: ." in compose_text
        assert "condition: service_healthy" in compose_text
    assert "sleep infinity" not in compose_text
    assert "ANDROIDWORLD_ALLOW_TCG" not in compose_text
    assert "18554" not in compose_text

    # 3) Double-socat CDP tunnel scripts in main & emulator (and NO cross-container 18554/8554 gRPC tunnel)
    for sh_name in ("agent_entrypoint.sh", "wait_for_emulator.sh"):
        sh_txt = (task_dir / "environment" / sh_name).read_text(encoding="utf-8")
        assert "TCP-LISTEN:9222,bind=127.0.0.1,reuseaddr,fork" in sh_txt
        assert "AW_EMULATOR_CDP_PORT:-19222" in sh_txt
        assert "TCP-LISTEN:8554" not in sh_txt
        assert "18554" not in sh_txt
        assert "AW_EMULATOR_GRPC_PORT" not in sh_txt
    boot_txt = (task_dir / "environment" / "emulator" / "aw" / "boot.sh").read_text(encoding="utf-8")
    assert "TCP-LISTEN:19222,bind=0.0.0.0,reuseaddr,fork TCP:127.0.0.1:9222" in boot_txt
    assert "TCP-LISTEN:18554" not in boot_txt
    assert "18554" not in boot_txt
    assert "-grpc 8554" in boot_txt
    assert "exec python3 /opt/aw/daemon.py" in boot_txt
    assert "exec >>/logs/aw/daemon.log" not in boot_txt
    ep_txt = (task_dir / "environment" / "emulator" / "aw" / "entrypoint.sh").read_text(encoding="utf-8")
    assert "exec /opt/aw/boot.sh" in ep_txt
    assert "nohup" not in ep_txt

    # 4) Verify Dockerfiles install OpenCV/GL/dbus runtime libs, smoke-check imports,
    #    bulletproof hw.keyboard, and parse all python3 -c snippets cleanly.
    import ast
    import re

    main_df_raw = (task_dir / "environment" / "Dockerfile").read_text(encoding="utf-8")
    emu_df_raw = (task_dir / "environment" / "emulator" / "Dockerfile").read_text(encoding="utf-8")
    smoke_cmd = 'python3 -c "import cv2; from android_world import registry; from android_world.agents import t3a"'
    for df_raw in (main_df_raw, emu_df_raw):
        assert "libgl1" in df_raw
        assert "libglib2.0-0" in df_raw
        assert smoke_cmd in df_raw
        df_collapsed = re.sub(r"\\\n", "", df_raw)
        for q_pat in (r"python3 -c '([^']+)'", r'python3 -c "([^"]+)"'):
            for snip in re.findall(q_pat, df_collapsed):
                ast.parse(snip)
    assert "libdbus-glib-1-2" in emu_df_raw
    assert 'ENTRYPOINT ["/opt/aw/entrypoint.sh"]' in emu_df_raw
    assert 'CMD ["sleep", "infinity"]' not in emu_df_raw
    assert "s/^hw\\.keyboard = no$/hw.keyboard = yes/" not in emu_df_raw
    assert "/^hw\\.keyboard[[:space:]]*=/d" in emu_df_raw
    assert "echo 'hw.keyboard = yes' >> /root/.android/avd/AndroidWorldAvd.avd/config.ini" in emu_df_raw
    emu_df_collapsed = re.sub(r"\\\n", "", emu_df_raw)
    m = re.search(r"RUN python3 -c '([^']+)'", emu_df_collapsed)
    assert m is not None, "Expected RUN python3 -c '...' prefetch command in emulator/Dockerfile"
    ast.parse(m.group(1))


# ---------------------------------------------------------------------------
# 2. Strict Verifier (`tests/test.sh` & `tests/grade.py`) + `client.py` Tests
# ---------------------------------------------------------------------------


def _run_sandboxed_test_sh(
    tmp_path: Path,
    score_content: str | None,
    answer_content: str | None = None,
    preexisting_reward: str | None = None,
) -> tuple[int, Path, str, str]:
    sandbox = tmp_path / "sandbox"
    (sandbox / "var" / "run" / "aw").mkdir(parents=True, exist_ok=True)
    (sandbox / "workspace").mkdir(parents=True, exist_ok=True)
    (sandbox / "logs" / "verifier").mkdir(parents=True, exist_ok=True)
    (sandbox / "tests").mkdir(parents=True, exist_ok=True)

    grade_dst = sandbox / "tests" / "grade.py"
    grade_dst.write_text((VERIFIER_DIR / "grade.py").read_text(encoding="utf-8"), encoding="utf-8")

    score_file = sandbox / "var" / "run" / "aw" / "score.json"
    score_file.unlink(missing_ok=True)
    if score_content is not None:
        score_file.write_text(score_content, encoding="utf-8")

    answer_file = sandbox / "workspace" / "answer.txt"
    answer_file.unlink(missing_ok=True)
    if answer_content is not None:
        answer_file.write_text(answer_content, encoding="utf-8")

    reward_file = sandbox / "logs" / "verifier" / "reward.txt"
    reward_file.unlink(missing_ok=True)
    if preexisting_reward is not None:
        reward_file.write_text(preexisting_reward, encoding="utf-8")

    script_text = (VERIFIER_DIR / "test.sh").read_text(encoding="utf-8")
    rewritten = (
        script_text.replace("/logs/verifier", str(sandbox / "logs" / "verifier"))
        .replace("/var/run/aw/score.json", str(score_file))
        .replace("/workspace/answer.txt", str(answer_file))
        .replace("/tests/grade.py", str(grade_dst))
    )
    run_sh = sandbox / "tests" / "test.sh"
    run_sh.write_text(rewritten, encoding="utf-8")
    run_sh.chmod(0o755)

    res = subprocess.run(["bash", str(run_sh)], capture_output=True, text=True, check=False)
    return res.returncode, reward_file, res.stdout, res.stderr


def test_test_sh_strict_error_handling_and_valid_state_scores(tmp_path: Path) -> None:
    test_sh_src = (VERIFIER_DIR / "test.sh").read_text(encoding="utf-8")
    assert "set -euo pipefail" in test_sh_src
    assert "rm -f /logs/verifier/reward.txt" in test_sh_src
    assert "echo 0 > /logs/verifier/reward.txt" not in test_sh_src

    # Missing score.json -> non-zero exit & removes stale reward.txt
    rc, reward_file, _, stderr = _run_sandboxed_test_sh(
        tmp_path / "missing", score_content=None, preexisting_reward="0.9\n"
    )
    assert rc == 1
    assert not reward_file.exists()
    assert "missing" in stderr.lower()

    # Malformed / error / out-of-range / non-numeric state payloads -> exit 1 & NO reward.txt
    bad_payloads = [
        "{not valid json",
        "[]",
        '"1.0"',
        json.dumps({"error": "boot failed"}),
        json.dumps({"mode": "state", "score": 1.0, "error": "boom"}),
        json.dumps({"score": 1.0}),  # missing mode
        json.dumps({"mode": "bogus", "score": 1.0}),
        json.dumps({"mode": "state"}),  # missing score
        json.dumps({"mode": "state", "score": "1.0"}),
        json.dumps({"mode": "state", "score": True}),
        json.dumps({"mode": "state", "score": False}),
        json.dumps({"mode": "state", "score": None}),
        '{"mode": "state", "score": NaN}',
        '{"mode": "state", "score": Infinity}',
        json.dumps({"mode": "state", "score": -0.1}),
        json.dumps({"mode": "state", "score": 1.5}),
    ]
    for idx, payload in enumerate(bad_payloads):
        rc, rf, _, _ = _run_sandboxed_test_sh(
            tmp_path / f"bad_{idx}", score_content=payload, preexisting_reward="1.0\n"
        )
        assert rc == 1, f"Expected failure for payload {payload!r}"
        assert not rf.exists(), f"reward.txt should not exist for payload {payload!r}"

    # Valid state scores 0.0, 0.5, 1.0
    for expected in (0.0, 0.5, 1.0):
        rc, rf, _, stderr = _run_sandboxed_test_sh(
            tmp_path / f"ok_{expected}",
            score_content=json.dumps({"mode": "state", "score": expected}),
        )
        assert rc == 0, stderr
        assert rf.is_file()
        assert float(rf.read_text(encoding="utf-8").strip()) == expected


def test_grade_py_answer_mode_matches_upstream_proto_utils(tmp_path: Path) -> None:
    # 1) STRING_MATCH: fuzzy >= 0.9 passes, < 0.9 fails, case-insensitive passes
    str_payload = json.dumps({
        "mode": "answer",
        "match_types": ["STRING_MATCH"],
        "tolerance": None,
        "expected_answers": ["Quarterly Planning Meeting"],
    })
    rc, rf, _, _ = _run_sandboxed_test_sh(tmp_path / "str_exact", str_payload, "quarterly planning meeting\n")
    assert rc == 0 and float(rf.read_text().strip()) == 1.0

    # 1 char typo in 26 chars -> ratio ~ 0.96 >= 0.9
    rc, rf, _, _ = _run_sandboxed_test_sh(tmp_path / "str_fuzzy_ok", str_payload, "Quarterly Planning Meetin")
    assert rc == 0 and float(rf.read_text().strip()) == 1.0

    # Distant string -> ratio < 0.9
    rc, rf, _, _ = _run_sandboxed_test_sh(tmp_path / "str_fuzzy_bad", str_payload, "Weekly Sync")
    assert rc == 0 and float(rf.read_text().strip()) == 0.0

    # 2) NUMBER_MATCH with tolerance (strict `< tolerance`, matching proto_utils)
    num_payload = json.dumps({
        "mode": "answer",
        "match_types": ["NUMBER_MATCH"],
        "tolerance": 0.5,
        "expected_answers": ["12.0"],
    })
    rc, rf, _, _ = _run_sandboxed_test_sh(tmp_path / "num_in_tol", num_payload, "12.4")
    assert rc == 0 and float(rf.read_text().strip()) == 1.0
    rc, rf, _, _ = _run_sandboxed_test_sh(tmp_path / "num_at_tol", num_payload, "12.5")
    assert rc == 0 and float(rf.read_text().strip()) == 0.0
    rc, rf, _, _ = _run_sandboxed_test_sh(tmp_path / "num_bad_fmt", num_payload, "twelve")
    assert rc == 0 and float(rf.read_text().strip()) == 0.0

    # 3) DATE_MATCH, TIME_MATCH, DATE_MATCH + TIME_MATCH
    date_payload = json.dumps({
        "mode": "answer",
        "match_types": ["DATE_MATCH"],
        "tolerance": None,
        "expected_answers": ["October 15 2023"],
    })
    rc, rf, _, _ = _run_sandboxed_test_sh(tmp_path / "date_ok", date_payload, "October 15 2023")
    assert rc == 0 and float(rf.read_text().strip()) == 1.0
    rc, rf, _, _ = _run_sandboxed_test_sh(tmp_path / "date_bad", date_payload, "2023-10-15")
    assert rc == 0 and float(rf.read_text().strip()) == 0.0

    time_payload = json.dumps({
        "mode": "answer",
        "match_types": ["TIME_MATCH"],
        "tolerance": None,
        "expected_answers": ["14:30"],
    })
    rc, rf, _, _ = _run_sandboxed_test_sh(tmp_path / "time_ok", time_payload, "14:30")
    assert rc == 0 and float(rf.read_text().strip()) == 1.0

    dt_payload = json.dumps({
        "mode": "answer",
        "match_types": ["DATE_MATCH", "TIME_MATCH"],
        "tolerance": None,
        "expected_answers": ["October 15 2023 14:30"],
    })
    rc, rf, _, _ = _run_sandboxed_test_sh(tmp_path / "dt_ok", dt_payload, "October 15 2023 14:30")
    assert rc == 0 and float(rf.read_text().strip()) == 1.0
    rc, rf, _, _ = _run_sandboxed_test_sh(tmp_path / "dt_wrong", dt_payload, "October 15 2023 15:00")
    assert rc == 0 and float(rf.read_text().strip()) == 0.0

    # 4) Comma-separated multi-answer (order-independent; wrong length fails)
    multi_payload = json.dumps({
        "mode": "answer",
        "match_types": ["STRING_MATCH"],
        "tolerance": None,
        "expected_answers": ["Alpha Event", "Beta Event"],
    })
    rc, rf, _, _ = _run_sandboxed_test_sh(tmp_path / "multi_ok", multi_payload, "Beta Event, Alpha Event")
    assert rc == 0 and float(rf.read_text().strip()) == 1.0
    rc, rf, _, _ = _run_sandboxed_test_sh(tmp_path / "multi_short", multi_payload, "Alpha Event")
    assert rc == 0 and float(rf.read_text().strip()) == 0.0

    # 5) Missing or empty answer.txt -> valid 0.0 reward
    rc, rf, _, _ = _run_sandboxed_test_sh(tmp_path / "ans_missing", str_payload, None)
    assert rc == 0 and float(rf.read_text().strip()) == 0.0
    rc, rf, _, _ = _run_sandboxed_test_sh(tmp_path / "ans_empty", str_payload, "   \n")
    assert rc == 0 and float(rf.read_text().strip()) == 0.0

    # 6) Malformed answer-mode score.json -> exit 1 & NO reward.txt
    malformed_ir = [
        json.dumps({"mode": "answer", "match_types": ["BOGUS"], "tolerance": None, "expected_answers": ["x"]}),
        json.dumps({"mode": "answer", "match_types": ["STRING_MATCH", "NUMBER_MATCH"], "tolerance": None, "expected_answers": ["x"]}),
        json.dumps({"mode": "answer", "match_types": ["DATE_MATCH"], "tolerance": None, "expected_answers": ["not-a-date"]}),
        json.dumps({"mode": "answer", "match_types": ["NUMBER_MATCH"], "tolerance": True, "expected_answers": ["1"]}),
        json.dumps({"mode": "answer", "match_types": ["STRING_MATCH"], "tolerance": None, "expected_answers": "not-a-list"}),
    ]
    for idx, bad_ir in enumerate(malformed_ir):
        rc, rf, _, _ = _run_sandboxed_test_sh(
            tmp_path / f"bad_ir_{idx}", score_content=bad_ir, answer_content="x", preexisting_reward="1.0\n"
        )
        assert rc == 1
        assert not rf.exists()


def test_client_py_score_out_atomic_and_error_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client_mod = _load_module("aw_client_atomic", AW_DIR / "client.py")
    out_file = tmp_path / "var" / "run" / "aw" / "score.json"
    token_file = tmp_path / "var" / "run" / "aw" / "score.token"
    token_file.parent.mkdir(parents=True, exist_ok=True)
    token_file.write_text("deadbeef1234\n", encoding="utf-8")
    monkeypatch.setenv("AW_SCORE_TOKEN_PATH", str(token_file))

    seen_headers: list[dict[str, str] | None] = []

    def _ok_call(path, method="GET", timeout=900, headers=None):
        seen_headers.append(headers)
        return (200, {"mode": "state", "score": 1.0})

    # Success attaches Bearer token and writes atomically
    monkeypatch.setattr(client_mod, "wait", lambda max_s=1500: True)
    monkeypatch.setattr(client_mod, "call", _ok_call)
    rc = client_mod.main(["score", "--out", str(out_file)])
    assert rc == 0
    assert seen_headers == [{"Authorization": "Bearer deadbeef1234"}]
    assert json.loads(out_file.read_text(encoding="utf-8")) == {"mode": "state", "score": 1.0}
    assert not (out_file.with_name(out_file.name + ".tmp")).exists()

    # Error removes stale file and exits non-zero
    monkeypatch.setattr(client_mod, "call", lambda path, method="GET", timeout=900, headers=None: (500, {"error": "crash"}))
    rc = client_mod.main(["score", "--out", str(out_file)])
    assert rc == 1
    assert not out_file.exists()

    # Missing or empty token fails cleanly without writing --out
    token_file.write_text("   \n", encoding="utf-8")
    rc = client_mod.main(["score", "--out", str(out_file)])
    assert rc == 1
    assert not out_file.exists()

    token_file.unlink()
    rc = client_mod.main(["score", "--out", str(out_file)])
    assert rc == 1
    assert not out_file.exists()


def test_daemon_score_bearer_auth_and_token_permissions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import stat
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    daemon_mod = _load_module("aw_daemon_auth_test", AW_DIR / "daemon.py")
    client_mod = _load_module("aw_client_auth_test", AW_DIR / "client.py")
    token_path = tmp_path / "run" / "score.token"
    monkeypatch.setattr(daemon_mod, "SCORE_TOKEN_PATH", token_path)
    token = daemon_mod._init_score_token()
    assert len(token) == 64
    assert token_path.read_text(encoding="utf-8").strip() == token
    assert stat.S_IMODE(token_path.stat().st_mode) == 0o600
    assert daemon_mod.SCORE_TOKEN == token

    daemon_mod.SPEC = {"name": "FakeTask", "goal": "G", "answer_task": False}
    daemon_mod.STATE.update(ready=False, error=None, env=SimpleNamespace(), task=SimpleNamespace(is_successful=lambda _e: 1.0))

    srv = ThreadingHTTPServer(("127.0.0.1", 0), daemon_mod.H)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        def _req(method: str, path: str, headers: dict[str, str] | None = None):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}",
                method=method,
                data=b"" if method == "POST" else None,
                headers=headers or {},
            )
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode("utf-8"))

        # GET /ready is unauthenticated (503 before ready, 200 after ready)
        code, body = _req("GET", "/ready")
        assert code == 503 and body == {"ready": False}
        daemon_mod.STATE["ready"] = True
        code, body = _req("GET", "/ready")
        assert code == 200 and body == {"ready": True}

        # POST /score without token -> 401
        code, body = _req("POST", "/score")
        assert code == 401 and body == {"error": "unauthorized"}

        # POST /score with wrong token -> 401
        code, body = _req("POST", "/score", {"Authorization": "Bearer wrong-token"})
        assert code == 401 and body == {"error": "unauthorized"}

        # POST /score with valid token -> 200
        code, body = _req("POST", "/score", {"Authorization": f"Bearer {token}"})
        assert code == 200 and body == {"mode": "state", "score": 1.0}

        # End-to-end client.py score against live H server
        out_file = tmp_path / "score.json"
        monkeypatch.setattr(client_mod, "BASE", f"http://127.0.0.1:{port}")
        monkeypatch.setenv("AW_SCORE_TOKEN_PATH", str(token_path))
        assert client_mod.main(["score", "--out", str(out_file)]) == 0
        assert json.loads(out_file.read_text(encoding="utf-8")) == {"mode": "state", "score": 1.0}

        # Missing token fails cleanly via client.py
        monkeypatch.setenv("AW_SCORE_TOKEN_PATH", str(tmp_path / "missing.token"))
        assert client_mod.main(["score", "--out", str(out_file)]) == 1
        assert not out_file.exists()
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------------------
# 3. Daemon Post-initialize_task Home Reset & /score Mode Tests
# ---------------------------------------------------------------------------


def test_daemon_init_resets_home_and_hides_ui_and_scores_both_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for start_on_home in (True, False):
        daemon_mod = _load_module(f"aw_daemon_test_{start_on_home}", AW_DIR / "daemon.py")
        events: list[tuple[str, Any]] = []

        class _FakeEnv:
            controller = SimpleNamespace(name="fake_ctrl")

            def reset(self, go_home: bool = False) -> None:
                raise AssertionError("env.reset() must NOT be called (it triggers svc wifi enable)")

            def hide_automation_ui(self) -> None:
                events.append(("hide_automation_ui", None))

        class _FakeTask:
            goal = "Pre-init Goal"
            start_on_home_screen = start_on_home

            def initialize_task(self, env: Any) -> None:
                events.append(("initialize_task", env))
                # Mimic IR date rewording during initialize_task; daemon must check goal AFTER init.
                self.goal = "Test Goal"

            def is_successful(self, env: Any) -> float:
                return 0.5

        fake_env = _FakeEnv()
        fake_task = _FakeTask()

        # Stub android_world.env.env_launcher + adb_utils + cached a11y apk hook
        aw_pkg = types.ModuleType("android_world")
        aw_pkg.__path__ = []  # type: ignore[attr-defined]
        aw_env_pkg = types.ModuleType("android_world.env")
        aw_env_pkg.__path__ = []  # type: ignore[attr-defined]
        launcher_mod = types.ModuleType("android_world.env.env_launcher")
        launcher_mod.load_and_setup_env = lambda **kw: fake_env  # type: ignore[attr-defined]
        adb_utils_mod = types.ModuleType("android_world.env.adb_utils")
        adb_utils_mod.press_home_button = lambda ctrl: events.append(("press_home_button", ctrl))  # type: ignore[attr-defined]

        a11y_pkg = types.ModuleType("android_env")
        a11y_pkg.__path__ = []  # type: ignore[attr-defined]
        a11y_wrap_pkg = types.ModuleType("android_env.wrappers")
        a11y_wrap_pkg.__path__ = []  # type: ignore[attr-defined]
        a11y_mod = types.ModuleType("android_env.wrappers.a11y_grpc_wrapper")
        a11y_mod._get_accessibility_forwarder_apk = lambda: (_ for _ in ()).throw(AssertionError("should use cached APK"))  # type: ignore[attr-defined]

        monkeypatch.setitem(sys.modules, "android_world", aw_pkg)
        monkeypatch.setitem(sys.modules, "android_world.env", aw_env_pkg)
        monkeypatch.setitem(sys.modules, "android_world.env.env_launcher", launcher_mod)
        monkeypatch.setitem(sys.modules, "android_world.env.adb_utils", adb_utils_mod)
        monkeypatch.setitem(sys.modules, "android_env", a11y_pkg)
        monkeypatch.setitem(sys.modules, "android_env.wrappers", a11y_wrap_pkg)
        monkeypatch.setitem(sys.modules, "android_env.wrappers.a11y_grpc_wrapper", a11y_mod)

        cached_apk = tmp_path / f"2024.05.13-accessibility_forwarder_{start_on_home}.apk"
        cached_apk.write_bytes(b"PK-FAKE-A11Y-APK")
        monkeypatch.setattr(daemon_mod, "CACHED_A11Y_APK", cached_apk)

        spec_path = tmp_path / f"spec_{start_on_home}.json"
        spec_path.write_text(
            json.dumps({"name": "FakeTask", "goal": "Test Goal", "answer_task": False}),
            encoding="utf-8",
        )
        marker_path = tmp_path / f".apps_ready_{start_on_home}"
        monkeypatch.setattr(daemon_mod, "TASK_SPEC_PATH", spec_path)
        monkeypatch.setattr(daemon_mod, "APPS_MARKER", marker_path)
        monkeypatch.setattr(daemon_mod, "_build_task", lambda spec=None: fake_task)

        daemon_mod._init()
        assert daemon_mod.STATE["ready"] is True
        assert daemon_mod.STATE["error"] is None
        assert a11y_mod._get_accessibility_forwarder_apk() == b"PK-FAKE-A11Y-APK"
        if start_on_home:
            assert [e[0] for e in events] == ["initialize_task", "press_home_button", "hide_automation_ui"]
            assert events[1][1] is fake_env.controller
        else:
            assert [e[0] for e in events] == ["initialize_task", "hide_automation_ui"]
        assert daemon_mod._score() == {"mode": "state", "score": 0.5}

    # IR answer mode payload extraction
    daemon_ir = _load_module("aw_daemon_ir_test", AW_DIR / "daemon.py")
    ir_spec = tmp_path / "spec_ir.json"
    ir_spec.write_text(json.dumps({"name": "IrTask", "goal": "Q?", "answer_task": True}), encoding="utf-8")
    monkeypatch.setattr(daemon_ir, "TASK_SPEC_PATH", ir_spec)

    class _FakeMatchType:
        @staticmethod
        def Name(val: int) -> str:
            return {1: "DATE_MATCH", 2: "TIME_MATCH"}[val]

    fake_exp1 = SimpleNamespace(match_type=1, HasField=lambda f: False)
    fake_exp2 = SimpleNamespace(match_type=2, HasField=lambda f: False)
    fake_proto_task = SimpleNamespace(
        success_criteria=SimpleNamespace(expectations=[fake_exp1, fake_exp2])
    )
    daemon_ir.STATE["task"] = SimpleNamespace(task=fake_proto_task)
    daemon_ir.STATE["env"] = SimpleNamespace()

    ir_pkg = types.ModuleType("android_world.task_evals.information_retrieval")
    ir_pkg.__path__ = []  # type: ignore[attr-defined]
    ir_proto_pkg = types.ModuleType("android_world.task_evals.information_retrieval.proto")
    ir_proto_pkg.__path__ = []  # type: ignore[attr-defined]
    task_pb2_mod = types.ModuleType("android_world.task_evals.information_retrieval.proto.task_pb2")
    task_pb2_mod.Expectation = SimpleNamespace(MatchType=_FakeMatchType)  # type: ignore[attr-defined]
    proto_utils_mod = types.ModuleType("android_world.task_evals.information_retrieval.proto_utils")
    proto_utils_mod.get_expected_answer = lambda _t: [datetime.datetime(2023, 10, 15, 14, 30)]  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "android_world.task_evals", types.ModuleType("android_world.task_evals"))
    monkeypatch.setitem(sys.modules, "android_world.task_evals.information_retrieval", ir_pkg)
    monkeypatch.setitem(sys.modules, "android_world.task_evals.information_retrieval.proto", ir_proto_pkg)
    monkeypatch.setitem(sys.modules, "android_world.task_evals.information_retrieval.proto.task_pb2", task_pb2_mod)
    monkeypatch.setitem(sys.modules, "android_world.task_evals.information_retrieval.proto_utils", proto_utils_mod)

    payload = daemon_ir._score()
    assert payload == {
        "mode": "answer",
        "match_types": ["DATE_MATCH", "TIME_MATCH"],
        "tolerance": None,
        "expected_answers": ["October 15 2023 14:30"],
    }


def test_daemon_init_exit_on_error_calls_os_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    daemon_mod = _load_module("aw_daemon_exit_on_err", AW_DIR / "daemon.py")
    log_path = tmp_path / "logs" / "daemon.log"
    monkeypatch.setattr(daemon_mod, "TASK_SPEC_PATH", tmp_path / "missing_spec.json")
    monkeypatch.setattr(daemon_mod, "DAEMON_LOG_PATH", log_path)
    exit_codes: list[int] = []
    monkeypatch.setattr(daemon_mod.os, "_exit", lambda code: exit_codes.append(code))

    # Default exit_on_error=False records STATE["error"] and logs to BOTH stderr and DAEMON_LOG_PATH
    daemon_mod._init()
    assert daemon_mod.STATE["error"] is not None
    assert exit_codes == []
    captured = capsys.readouterr()
    assert "Traceback (most recent call last):" in captured.err
    assert daemon_mod.STATE["error"].strip() in captured.err
    assert log_path.is_file()
    assert daemon_mod.STATE["error"].strip() in log_path.read_text(encoding="utf-8")

    # exit_on_error=True writes error to both stderr & DAEMON_LOG_PATH, then calls os._exit(1)
    log_path.unlink()
    daemon_mod._init(exit_on_error=True)
    assert exit_codes == [1]
    captured2 = capsys.readouterr()
    assert daemon_mod.STATE["error"].strip() in captured2.err
    assert daemon_mod.STATE["error"].strip() in log_path.read_text(encoding="utf-8")

    # _log(err=False) writes to both stdout and DAEMON_LOG_PATH
    daemon_mod._log("[aw-daemon] ready")
    captured3 = capsys.readouterr()
    assert "[aw-daemon] ready" in captured3.out
    assert "[aw-daemon] ready" in log_path.read_text(encoding="utf-8")


def test_tasks_json_post_init_ir_goals() -> None:
    tasks_path = ADAPTER_SRC / "androidworld" / "tasks.json"
    by_name = {t["name"]: t for t in json.loads(tasks_path.read_text(encoding="utf-8"))}

    # 6 updated full-split IR post-init goals
    assert by_name["SimpleCalendarAnyEventsOnDate"]["goal"] == (
        "Do I have any events October 28 in Simple Calendar Pro? "
        "Answer with the titles only. If there are multiples titles, format your answer in a comma separated list."
    )
    assert by_name["SimpleCalendarEventsInTimeRange"]["goal"] == (
        "Do I have any events between 4:15pm and 8pm Friday in Simple Calendar Pro? "
        "Answer with the titles only. If there are multiples titles, format your answer in a comma separated list."
    )
    assert by_name["SimpleCalendarEventsOnDate"]["goal"] == (
        "What events do I have October 24 in Simple Calendar Pro? "
        "Answer with the titles only. If there are multiple titles, format your answer as a comma separated list."
    )
    assert by_name["SportsTrackerActivitiesOnDate"]["goal"] == (
        "What activities did I do October 01 in the OpenTracks app? "
        "Answer with the activity type only. If there are multiple types, format your answer in a comma separated list."
    )
    assert by_name["SportsTrackerTotalDistanceForCategoryOverInterval"]["goal"] == (
        "What was the total distance covered for kayaking activities in the OpenTracks app from October 09 2023 to October 10 2023? "
        "Express your answer as a single number in meters rounded to the nearest integer."
    )
    assert by_name["TasksIncompleteTasksOnDate"]["goal"] == (
        "What incomplete tasks do I have still have to do by Thursday in Tasks app? "
        "Answer with the titles only. If there are multiples titles, format your answer in a comma separated list."
    )

    # 2 parity IR goals unchanged (October 27 2023 and October 16 2023)
    assert by_name["SimpleCalendarEventOnDateAtTime"]["goal"] == (
        "What is on my schedule for October 27 2023 at 8:00pm in Simple Calendar Pro? "
        "Answer with the titles only. If there are multiples titles, format your answer in a comma separated list."
    )
    assert by_name["TasksCompletedTasksForDate"]["goal"] == (
        "Which tasks have I completed for October 16 2023 in Tasks app? "
        "Answer with the titles only. If there are multiples titles, format your answer in a comma separated list."
    )


def test_readme_section_order_and_adapter_metadata_schema() -> None:
    readme = (PROJECT_DIR / "README.md").read_text(encoding="utf-8")
    h2_headings = [line.strip() for line in readme.splitlines() if line.startswith("## ")]
    assert h2_headings == [
        "## Overview",
        "## What is AndroidWorld?",
        "## Adapter Features",
        "## Generated Task Structure",
        "## Run Evaluation / Harness",
        "## Usage: Create Task Directories",
        "## Comparison with Original Benchmark (Parity)",
        "## Notes & Caveats",
        "## Installation / Prerequisites",
        "## Troubleshooting",
        "## Citation",
        "## Authors & Contributions",
    ]
    assert "### Oracle coverage (important)" in readme
    assert "(downloads APKs)" not in readme
    assert "32 of 105" in readme

    meta = json.loads((PROJECT_DIR / "adapter_metadata.json").read_text(encoding="utf-8"))
    assert meta[0]["original_benchmark"][0]["harness"] == "agent"
    assert meta[0]["harbor_adapter"][0]["added_agents"] == ["t3a-agent@0.1.0"]
    assert meta[0]["harbor_adapter"][0]["parity_unmatching_agents"] == []


def test_daemon_port_5002_bridge_isolation_and_env_bridge_remote_proxy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify daemon BridgeHandler (port 5002) exposes ONLY non-secret observation/action RPCs,
    rejects /score, /oracle, /task_spec with 404, never calls env.reset(), and works end-to-end
    with agents/env_bridge.py remote proxy mode without calling env_launcher.load_and_setup_env()."""
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer
    from PIL import Image

    from androidworld.agents import env_bridge

    daemon_mod = _load_module("aw_daemon_bridge_5002", AW_DIR / "daemon.py")
    events: list[tuple[str, Any]] = []

    class _FakePixels:
        pass

    class _FakeEnv:
        controller = SimpleNamespace(tag="sidecar_ctrl")
        logical_screen_size = (1080, 2400)

        def reset(self, go_home: bool = False) -> None:
            raise AssertionError("Bridge /reset must NOT call env.reset() (clobbers Wi-Fi)")

        def hide_automation_ui(self) -> None:
            events.append(("hide_automation_ui", None))

        def get_state(self, wait_to_stabilize: bool = False):
            events.append(("get_state", wait_to_stabilize))
            el = SimpleNamespace(
                text="Wi-Fi",
                content_description="Wi-Fi switch",
                class_name="android.widget.Switch",
                is_visible=True,
                is_clickable=True,
                is_enabled=True,
                bbox_pixels=SimpleNamespace(x_min=10, x_max=210, y_min=100, y_max=180),
            )
            return SimpleNamespace(ui_elements=[el], pixels=_FakePixels())

        def execute_action(self, action: Any) -> None:
            events.append(("execute_action", action))

    # Stub Pillow Image.fromarray for _FakePixels and upstream android_world modules
    orig_fromarray = Image.fromarray

    def _fake_fromarray(obj, *a, **kw):
        if isinstance(obj, _FakePixels):
            return Image.new("RGB", (4, 4), (10, 20, 30))
        return orig_fromarray(obj, *a, **kw)

    monkeypatch.setattr(Image, "fromarray", _fake_fromarray)

    aw_pkg = types.ModuleType("android_world")
    aw_pkg.__path__ = []  # type: ignore[attr-defined]
    aw_env_pkg = types.ModuleType("android_world.env")
    aw_env_pkg.__path__ = []  # type: ignore[attr-defined]
    aw_agents_pkg = types.ModuleType("android_world.agents")
    aw_agents_pkg.__path__ = []  # type: ignore[attr-defined]
    adb_utils_mod = types.ModuleType("android_world.env.adb_utils")
    adb_utils_mod.press_home_button = lambda ctrl: events.append(("press_home_button", ctrl))  # type: ignore[attr-defined]
    launcher_mod = types.ModuleType("android_world.env.env_launcher")
    launcher_mod.load_and_setup_env = lambda **kw: (_ for _ in ()).throw(AssertionError("load_and_setup_env must NOT be called in remote mode"))  # type: ignore[attr-defined]

    class _FakeJSONAction:
        def __init__(self, **kw):
            self.data = kw
            self.action_type = kw.get("action_type")
            self.text = kw.get("text")

    json_action_mod = types.ModuleType("android_world.env.json_action")
    json_action_mod.JSONAction = _FakeJSONAction  # type: ignore[attr-defined]
    t3a_mod = types.ModuleType("android_world.agents.t3a")
    t3a_mod._generate_ui_elements_description_list_full = (  # type: ignore[attr-defined]
        lambda elems, sz: f"UI element 0: {elems[0].text} ({sz[0]}x{sz[1]})"
    )

    monkeypatch.setitem(sys.modules, "android_world", aw_pkg)
    monkeypatch.setitem(sys.modules, "android_world.env", aw_env_pkg)
    monkeypatch.setitem(sys.modules, "android_world.agents", aw_agents_pkg)
    monkeypatch.setitem(sys.modules, "android_world.env.adb_utils", adb_utils_mod)
    monkeypatch.setitem(sys.modules, "android_world.env.env_launcher", launcher_mod)
    monkeypatch.setitem(sys.modules, "android_world.env.json_action", json_action_mod)
    monkeypatch.setitem(sys.modules, "android_world.agents.t3a", t3a_mod)

    daemon_mod.SCORE_TOKEN = "SECRET_SCORE_BEARER_TOKEN_12345"
    daemon_mod.SPEC = {
        "name": "SystemWifiTurnOff",
        "goal": "Turn off Wi-Fi",
        "params_pickle_b64": "SECRET_PICKLE_PAYLOAD",
        "params_repr": "{'secret': 'value'}",
        "answer_task": False,
    }
    daemon_mod.STATE.update(ready=True, error=None, env=_FakeEnv(), task=SimpleNamespace())

    srv = ThreadingHTTPServer(("127.0.0.1", 0), daemon_mod.BridgeHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        def _req(method: str, path: str, body: dict | None = None):
            data = None if method == "GET" else json.dumps(body or {}).encode("utf-8")
            headers = {} if method == "GET" else {"Content-Type": "application/json"}
            req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status, r.read().decode("utf-8")
            except urllib.error.HTTPError as e:
                return e.code, e.read().decode("utf-8")

        # 1) Health & ready endpoints
        code, raw = _req("GET", "/health")
        assert code == 200 and json.loads(raw) == {"ok": True, "ready": True}
        code, raw = _req("GET", "/ready")
        assert code == 200 and json.loads(raw) == {"ok": True, "ready": True}

        # 2) Forbidden / secret endpoints MUST return 404 on port 5002
        for method, bad_path in [
            ("POST", "/score"),
            ("GET", "/score"),
            ("POST", "/oracle"),
            ("GET", "/oracle"),
            ("GET", "/task_spec"),
            ("POST", "/task_spec"),
        ]:
            code, raw = _req(method, bad_path)
            assert code == 404, f"{method} {bad_path} should be 404 on port 5002, got {code}"
            assert "SECRET_PICKLE_PAYLOAD" not in raw
            assert "SECRET_SCORE_BEARER_TOKEN_12345" not in raw
            assert "params_repr" not in raw

        # 3) Reset with go_home=False skips press_home_button, still hides UI, never calls env.reset()
        code, raw = _req("POST", "/reset", {"go_home": False})
        assert code == 200 and json.loads(raw) == {"ok": True}
        assert ("hide_automation_ui", None) in events
        assert not any(e[0] == "press_home_button" for e in events)

        # 4) End-to-end env_bridge remote proxy mode pointing at our live BridgeHandler
        meta_file = tmp_path / "task_meta.json"
        meta_file.write_text(json.dumps({"name": "SystemWifiTurnOff", "goal": "Turn off Wi-Fi", "complexity": 1.0}), encoding="utf-8")
        answer_file = tmp_path / "answer.txt"
        before_png = tmp_path / "imgs" / "before.png"
        after_png = tmp_path / "imgs" / "after.png"

        monkeypatch.setattr(env_bridge, "TASK_META_PATH", meta_file)
        monkeypatch.setattr(env_bridge, "ANSWER_FILE", answer_file)
        monkeypatch.setattr(env_bridge, "_ENV", None)
        monkeypatch.setenv("AW_EMULATOR_HOST", "127.0.0.1")
        monkeypatch.setenv("AW_EMULATOR_BRIDGE_PORT", str(port))

        reset_res = env_bridge._handle_reset({"go_home": True})
        assert reset_res["ok"] is True
        assert reset_res["task_spec"]["goal"] == "Turn off Wi-Fi"
        assert "params_pickle_b64" not in json.dumps(reset_res)
        assert any(e[0] == "press_home_button" for e in events)

        state_res = env_bridge._handle_state({"save_screenshot_path": str(before_png)})
        assert state_res["num_ui_elements"] == 1
        assert state_res["logical_screen_size"] == [1080, 2400]
        assert "UI element 0: Wi-Fi" in state_res["ui_elements_description"]
        assert before_png.is_file() and before_png.read_bytes().startswith(b"\x89PNG")

        exec_res = env_bridge._handle_execute({
            "action": {"action_type": "answer", "text": "Wi-Fi off"},
            "save_screenshot_path": str(after_png),
        })
        assert exec_res["ok"] is True
        assert answer_file.read_text(encoding="utf-8") == "Wi-Fi off"
        assert after_png.is_file() and after_png.read_bytes().startswith(b"\x89PNG")
        assert env_bridge._ENV is None  # never instantiated local env
    finally:
        srv.shutdown()
        srv.server_close()


def test_run_oracle_remote_bridge_env_and_controller(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify solution/run_oracle.py RemoteBridgeEnv uses AdbController + AdbCallParser +
    sidecar /state bridge (NEVER env_launcher.load_and_setup_env) when AW_EMULATOR_HOST=emulator."""
    import dataclasses
    import urllib.request

    run_oracle_mod = _load_module("aw_run_oracle_mod", SOLUTION_DIR / "run_oracle.py")

    # Stub android_env.components + android_world.env + android_world.utils.file_utils
    ae_pkg = types.ModuleType("android_env")
    ae_pkg.__path__ = []  # type: ignore[attr-defined]
    ae_comp_pkg = types.ModuleType("android_env.components")
    ae_comp_pkg.__path__ = []  # type: ignore[attr-defined]

    created_cfgs: list[dict[str, Any]] = []
    parsed_reqs: list[Any] = []

    class _FakeCfg:
        def __init__(self, **kw):
            created_cfgs.append(kw)
            self.__dict__.update(kw)

    class _FakeAdbCtrl:
        def __init__(self, cfg):
            self.cfg = cfg

    class _FakeParser:
        def __init__(self, adb_controller):
            self.adb_controller = adb_controller

        def parse(self, req):
            parsed_reqs.append(req)
            return SimpleNamespace(status=0, req=req)

    cfg_mod = types.ModuleType("android_env.components.config_classes")
    cfg_mod.AdbControllerConfig = _FakeCfg  # type: ignore[attr-defined]
    adb_ctrl_mod = types.ModuleType("android_env.components.adb_controller")
    adb_ctrl_mod.AdbController = _FakeAdbCtrl  # type: ignore[attr-defined]
    parser_mod = types.ModuleType("android_env.components.adb_call_parser")
    parser_mod.AdbCallParser = _FakeParser  # type: ignore[attr-defined]

    @dataclasses.dataclass
    class _FakeBBox:
        x_min: int
        x_max: int
        y_min: int
        y_max: int

    @dataclasses.dataclass
    class _FakeUIElement:
        text: str | None = None
        content_description: str | None = None
        class_name: str | None = None
        bbox_pixels: Any = None
        is_visible: bool = True
        is_clickable: bool = False
        is_enabled: bool = True

    aw_pkg = types.ModuleType("android_world")
    aw_pkg.__path__ = []  # type: ignore[attr-defined]
    aw_env_pkg = types.ModuleType("android_world.env")
    aw_env_pkg.__path__ = []  # type: ignore[attr-defined]
    rep_mod = types.ModuleType("android_world.env.representation_utils")
    rep_mod.BoundingBox = _FakeBBox  # type: ignore[attr-defined]
    rep_mod.UIElement = _FakeUIElement  # type: ignore[attr-defined]
    launcher_mod = types.ModuleType("android_world.env.env_launcher")
    launcher_mod.load_and_setup_env = lambda **kw: (_ for _ in ()).throw(AssertionError("must NOT call load_and_setup_env"))  # type: ignore[attr-defined]
    adb_utils_mod = types.ModuleType("android_world.env.adb_utils")
    adb_utils_mod.get_logical_screen_size = lambda ctrl: (1080, 2400)  # type: ignore[attr-defined]
    adb_utils_mod.get_physical_frame_boundary = lambda ctrl: (0, 0, 1080, 2400)  # type: ignore[attr-defined]

    file_ops: list[tuple[str, Any]] = []
    utils_pkg = types.ModuleType("android_world.utils")
    utils_pkg.__path__ = []  # type: ignore[attr-defined]
    fu_mod = types.ModuleType("android_world.utils.file_utils")
    fu_mod.tmp_directory_from_device = lambda d, c, t: (file_ops.append(("pull", d)), str(tmp_path))[1]  # type: ignore[attr-defined]
    fu_mod.clear_directory = lambda d, c: file_ops.append(("clear", d))  # type: ignore[attr-defined]
    fu_mod.copy_data_to_device = lambda l, r, c, t: file_ops.append(("copy", (l, r)))  # type: ignore[attr-defined]

    for k, v in {
        "android_env": ae_pkg,
        "android_env.components": ae_comp_pkg,
        "android_env.components.config_classes": cfg_mod,
        "android_env.components.adb_controller": adb_ctrl_mod,
        "android_env.components.adb_call_parser": parser_mod,
        "android_world": aw_pkg,
        "android_world.env": aw_env_pkg,
        "android_world.env.representation_utils": rep_mod,
        "android_world.env.env_launcher": launcher_mod,
        "android_world.env.adb_utils": adb_utils_mod,
        "android_world.utils": utils_pkg,
        "android_world.utils.file_utils": fu_mod,
    }.items():
        monkeypatch.setitem(sys.modules, k, v)

    monkeypatch.setenv("AW_EMULATOR_HOST", "emulator")
    monkeypatch.setenv("AW_EMULATOR_BRIDGE_PORT", "5002")

    env = run_oracle_mod._build_env()
    assert isinstance(env, run_oracle_mod.RemoteBridgeEnv)
    assert created_cfgs == [{"adb_path": run_oracle_mod._resolve_adb_path(), "adb_server_port": 5037, "device_name": "emulator-5554"}]
    assert env.controller.env is env.controller

    # execute_adb_call delegates to parser.parse
    resp = env.controller.execute_adb_call("FAKE_REQ")
    assert resp.req == "FAKE_REQ"
    assert parsed_reqs == ["FAKE_REQ"]

    # pull_file / push_file delegate to file_utils
    assert env.controller.pull_file("/data/data/app/databases/app.db", 10) == str(tmp_path)
    env.controller.push_file("/tmp/local.db", "/data/data/app/databases/app.db", 10)
    assert file_ops == [
        ("pull", "/data/data/app/databases"),
        ("clear", "/data/data/app/databases"),
        ("copy", ("/tmp/local.db", "/data/data/app/databases/app.db")),
    ]
    assert env.logical_screen_size == (1080, 2400)
    assert env.device_screen_size == (1080, 2400)

    # get_ui_elements POSTs http://emulator:5002/state and reconstructs UIElement + BoundingBox
    seen_req: list[tuple[str, dict]] = []

    def _fake_urlopen(req, timeout=120):
        seen_req.append((req.full_url, json.loads(req.data.decode("utf-8"))))
        body = {
            "ok": True,
            "ui_elements": [
                {
                    "text": "Send",
                    "content_description": "Send SMS",
                    "class_name": "android.widget.Button",
                    "is_visible": True,
                    "is_clickable": True,
                    "is_enabled": True,
                    "bbox_pixels": {"x_min": 10, "x_max": 90, "y_min": 20, "y_max": 60},
                }
            ],
        }
        return io.BytesIO(json.dumps(body).encode("utf-8"))

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    elems = env.controller.get_ui_elements()
    assert seen_req == [("http://emulator:5002/state", {"wait_to_stabilize": False, "include_screenshot": False})]
    assert len(elems) == 1
    assert elems[0].text == "Send"
    assert elems[0].bbox_pixels == _FakeBBox(10, 90, 20, 60)


# ---------------------------------------------------------------------------
# 4. Standalone Oracle Tests (without prior `initialize_task` in same process)
# ---------------------------------------------------------------------------


def test_standalone_oracles_markor_sql_ir_and_browser_sidecar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1) markor_delete_newest without initial_file_list_sorted
    aw_pkg = types.ModuleType("android_world")
    aw_pkg.__path__ = []  # type: ignore[attr-defined]
    env_pkg = types.ModuleType("android_world.env")
    env_pkg.__path__ = []  # type: ignore[attr-defined]
    dc_mod = types.ModuleType("android_world.env.device_constants")
    dc_mod.MARKOR_DATA = "/storage/emulated/0/Documents/Markor"  # type: ignore[attr-defined]
    utils_pkg = types.ModuleType("android_world.utils")
    utils_pkg.__path__ = []  # type: ignore[attr-defined]
    fu_mod = types.ModuleType("android_world.utils.file_utils")
    fu_mod.get_file_list_with_metadata = lambda path, ctrl: [  # type: ignore[attr-defined]
        SimpleNamespace(file_name="older.md", change_time=100),
        SimpleNamespace(file_name="newest.md", change_time=300),
        SimpleNamespace(file_name="middle.md", change_time=200),
    ]
    monkeypatch.setitem(sys.modules, "android_world", aw_pkg)
    monkeypatch.setitem(sys.modules, "android_world.env", env_pkg)
    monkeypatch.setitem(sys.modules, "android_world.env.device_constants", dc_mod)
    monkeypatch.setitem(sys.modules, "android_world.utils", utils_pkg)
    monkeypatch.setitem(sys.modules, "android_world.utils.file_utils", fu_mod)

    sh_cmds: list[tuple[str, ...]] = []
    monkeypatch.setattr(oracles.Dev, "sh", lambda self, *args: (sh_cmds.append(args), "")[1])
    oracles.markor_delete_newest(SimpleNamespace(controller=SimpleNamespace()), SimpleNamespace(), {"name": "MarkorDeleteNewestNote"})
    assert any("newest.md" in " ".join(c) for c in sh_cmds)

    # 2) sql_delete and sql_delete_duplicate without pre-set rows_to_delete
    sv_mod = types.ModuleType("android_world.task_evals.common_validators.sqlite_validators")
    sv_mod.ROW_OBJECTS = "row_objects"  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "android_world.task_evals", types.ModuleType("android_world.task_evals"))
    monkeypatch.setitem(sys.modules, "android_world.task_evals.common_validators", types.ModuleType("android_world.task_evals.common_validators"))
    monkeypatch.setitem(sys.modules, "android_world.task_evals.common_validators.sqlite_validators", sv_mod)

    deleted_batches: list[list[int]] = []
    monkeypatch.setattr(oracles, "_delete_ids", lambda env, task, ids: deleted_batches.append(list(ids)))

    rows = [SimpleNamespace(id=1), SimpleNamespace(id=2), SimpleNamespace(id=3), SimpleNamespace(id=4)]
    sql_task = SimpleNamespace(
        db_key="id",
        rows_to_delete=[],
        params={"row_objects": ["r1", "r2"]},
        list_rows=lambda env: rows,
    )
    oracles.sql_delete(SimpleNamespace(), sql_task, {"name": "ExpenseDeleteMultiple"})
    oracles.sql_delete_duplicate(SimpleNamespace(), sql_task, {"name": "ExpenseDeleteDuplicates"})
    assert deleted_batches == [[3, 4], [3]]

    # 3) answer_from_ground_truth initializes proto standalone (and stays idempotent)
    init_calls: list[dict[str, Any]] = []
    dtu_mod = types.ModuleType("android_world.task_evals.information_retrieval.datetime_utils")
    dtu_mod.DATE_FORMAT = "%B %d %Y"  # type: ignore[attr-defined]
    pu_mod = types.ModuleType("android_world.task_evals.information_retrieval.proto_utils")

    def _fake_init_proto(proto_task, params):
        init_calls.append(dict(params))
        proto_task.ready = True

    pu_mod.initialize_proto = _fake_init_proto  # type: ignore[attr-defined]
    pu_mod.get_expected_answer = lambda pt: ["42"] if pt.ready else ["UNINITIALIZED"]  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "android_world.task_evals.information_retrieval", types.ModuleType("android_world.task_evals.information_retrieval"))
    monkeypatch.setitem(sys.modules, "android_world.task_evals.information_retrieval.datetime_utils", dtu_mod)
    monkeypatch.setitem(sys.modules, "android_world.task_evals.information_retrieval.proto_utils", pu_mod)

    ans_file = tmp_path / "answer.txt"
    monkeypatch.setattr(oracles, "ANSWER_FILE", ans_file)
    ir_task = SimpleNamespace(initialized=False, params={"seed": 7, "x": "y"}, task=SimpleNamespace(ready=False))
    assert oracles.answer_from_ground_truth(None, ir_task, {"name": "IrTask"}) == "42"
    assert ans_file.read_text(encoding="utf-8").strip() == "42"
    assert len(init_calls) == 1
    # Calling again is idempotent (does not re-initialize)
    assert oracles.answer_from_ground_truth(None, ir_task, {"name": "IrTask"}) == "42"
    assert len(init_calls) == 1

    # 4) Browser oracle with AW_EMULATOR_HOST=emulator
    monkeypatch.setenv("AW_EMULATOR_HOST", "emulator")
    monkeypatch.setattr(oracles.time, "sleep", lambda _s: None)
    monkeypatch.setattr(socket, "gethostbyname", lambda _h: "172.20.0.5")
    seen_chrome_urls: list[str] = []
    monkeypatch.setattr(oracles.Dev, "cat", lambda self, path: "<html>task</html>")
    monkeypatch.setattr(
        oracles.Dev,
        "sh",
        lambda self, *args: (seen_chrome_urls.append(args[5]) if len(args) > 5 and args[0] == "am" else None, "")[1],
    )
    monkeypatch.setattr(oracles.Dev, "tap_label", lambda self, *a, **k: False)

    srv, web = oracles._open_task_html_in_chrome(oracles.Dev(SimpleNamespace(controller=SimpleNamespace())))
    try:
        assert len(seen_chrome_urls) == 1
        assert seen_chrome_urls[0].startswith("http://172.20.0.5:")
        assert seen_chrome_urls[0].endswith("/task.html")
    finally:
        srv.shutdown()
        srv.server_close()

    # _cdp_session ALWAYS queries http://127.0.0.1:<port>/json (Host check), matches task.html,
    # and keeps ws://127.0.0.1:<port>/... (rewriting ws://localhost: -> ws://127.0.0.1:, NEVER ws://emulator:)
    ws_connected: list[str] = []
    json_urls: list[str] = []
    adb_cmds: list[list[str]] = []
    monkeypatch.setattr(oracles.subprocess, "run", lambda cmd, **kw: (adb_cmds.append(list(cmd)), SimpleNamespace(returncode=0))[1])

    import urllib.request

    def _fake_urlopen(url, timeout=5):
        json_urls.append(url)
        tabs = [
            {"type": "page", "url": "chrome://newtab/", "webSocketDebuggerUrl": "ws://localhost:9222/devtools/page/0"},
            {"type": "page", "url": "http://172.20.0.5:43210/task.html", "webSocketDebuggerUrl": "ws://localhost:9222/devtools/page/1"},
        ]
        return io.BytesIO(json.dumps(tabs).encode("utf-8"))

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    ws_mod = types.ModuleType("websocket")
    ws_mod.create_connection = lambda url, timeout=30: (ws_connected.append(url), SimpleNamespace(close=lambda: None))[1]  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "websocket", ws_mod)

    oracles._cdp_session(port=9222, timeout=4)
    assert json_urls == ["http://127.0.0.1:9222/json"]
    assert ws_connected == ["ws://127.0.0.1:9222/devtools/page/1"]

    # All 3 browser oracles under AW_EMULATOR_HOST=emulator use fixed port=9222 (never _free_port())
    monkeypatch.setattr(oracles, "_free_port", lambda: (_ for _ in ()).throw(AssertionError("_free_port must not be called for remote emulator")))
    cdp_ports: list[int] = []

    class _FakeWS:
        def __init__(self):
            self.last_expr = ""

        def send(self, payload: str) -> None:
            self.last_expr = json.loads(payload)["params"]["expression"]

        def recv(self) -> str:
            val = json.dumps([[" ", "#"], [" ", "$"]]) if "mazeLayout" in self.last_expr else 1
            return json.dumps({"id": 1, "result": {"result": {"value": val}}})

        def close(self) -> None:
            pass

    monkeypatch.setattr(oracles, "_cdp_session", lambda port=9222, timeout=60: (cdp_ports.append(port), _FakeWS())[1])
    fake_env = SimpleNamespace(controller=SimpleNamespace())
    oracles.browser_maze(fake_env, SimpleNamespace(params={}), {"name": "BrowserMaze"})
    oracles.browser_multiply(fake_env, SimpleNamespace(params={}), {"name": "BrowserMultiply"})
    oracles.browser_draw(fake_env, SimpleNamespace(params={}), {"name": "BrowserDraw"})
    assert cdp_ports == [9222, 9222, 9222]


# ---------------------------------------------------------------------------
# 5. Adapter CLI Flag Validation Tests (`--limit` and `--task-ids`)
# ---------------------------------------------------------------------------


def test_adapter_cli_flag_validation(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="--limit must be >= 1"):
        AndroidWorldAdapter(tmp_path, limit=0)._select()

    with pytest.raises(ValueError, match="--limit must be >= 1"):
        AndroidWorldAdapter(tmp_path, limit=-1)._select()

    with pytest.raises(ValueError, match=r"Unknown --task-ids:.*bogus-task-id"):
        AndroidWorldAdapter(tmp_path, task_ids=["system-wifi-turn-on", "bogus-task-id"])._select()

    # Valid --limit 1 and valid --task-ids (kebab-case and class name)
    limited = AndroidWorldAdapter(tmp_path, limit=1)._select()
    assert len(limited) == 1

    by_ids = AndroidWorldAdapter(
        tmp_path,
        task_ids=["system-wifi-turn-on", "BrowserMaze"],
    )._select()
    assert {t["id"] for t in by_ids} == {"system-wifi-turn-on", "browser-maze"}


# ---------------------------------------------------------------------------
# 6. Clean-Clone Simulation Test (No `ref/android_world`, No `original_parity_runner`)
# ---------------------------------------------------------------------------


def test_clean_clone_pytest_collects_and_passes_without_external_dirs(tmp_path: Path) -> None:
    """Simulate a fresh clone of `adapters/src/androidworld` where external `ref/android_world`
    does not exist (while in-package `original_parity_runner/` is present): pytest must collect
    0 errors and pass."""
    probe = tmp_path / "probe.py"
    probe.write_text(
        f"""import sys
from pathlib import Path
import pytest

# Override REF_AW_ROOT / UPSTREAM_T3A_PY after import via a tiny pytest plugin
class _HideRefPlugin:
    def pytest_collection_modifyitems(self, session, config, items):
        for mod_name in ("test_t3a_agent", "test_oracle_static"):
            mod = sys.modules.get(mod_name)
            if mod is not None:
                if hasattr(mod, "REF_AW_ROOT"):
                    mod.REF_AW_ROOT = Path("/nonexistent/ref/android_world")
                if hasattr(mod, "UPSTREAM_T3A_PY"):
                    mod.UPSTREAM_T3A_PY = Path("/nonexistent/ref/android_world/t3a.py")

rc = pytest.main([
    "-q",
    {str(TESTS_DIR / "test_t3a_agent.py")!r},
    {str(TESTS_DIR / "test_oracle_static.py")!r},
], plugins=[_HideRefPlugin()])
raise SystemExit(rc)
""",
        encoding="utf-8",
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = f"{PROJECT_DIR}{os.pathsep}{ADAPTER_SRC}"
    res = subprocess.run(
        [sys.executable, str(probe)],
        cwd=str(PROJECT_DIR),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"Clean-clone pytest failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
