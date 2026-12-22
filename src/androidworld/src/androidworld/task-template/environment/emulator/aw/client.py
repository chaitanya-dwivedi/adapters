"""Tiny sidecar-only client for the AndroidWorld daemon: `client.py wait|score [--out PATH]`."""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:5000"
DEFAULT_SCORE_TOKEN_PATH = "/var/run/aw/score.token"


def _read_score_token() -> str:
    token_path = Path(os.environ.get("AW_SCORE_TOKEN_PATH", DEFAULT_SCORE_TOKEN_PATH))
    try:
        token = token_path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise RuntimeError(f"missing score token at {token_path}: {exc}") from exc
    if not token:
        raise RuntimeError(f"empty score token at {token_path}")
    return token


def call(path, method="GET", timeout=900, headers=None):
    req = urllib.request.Request(
        BASE + path,
        method=method,
        data=b"" if method == "POST" else None,
        headers=headers or {},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        raw = e.read() or b"{}"
        try:
            return e.code, json.loads(raw)
        except Exception:  # noqa: BLE001
            return e.code, {"error": raw.decode(errors="replace")}


def wait(max_s=1500):
    t0 = time.time()
    while time.time() - t0 < max_s:
        try:
            code, body = call("/ready", timeout=10)
            if code == 200:
                return True
            if code == 500:
                print(body.get("error"), file=sys.stderr)
                return False
        except Exception:  # noqa: BLE001
            pass
        time.sleep(5)
    return False


def _write_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("wait")
    p_score = sub.add_parser("score")
    p_score.add_argument("--out", default=None, help="Atomically write valid score JSON to this path")
    args = parser.parse_args(argv)

    if args.cmd == "wait":
        return 0 if wait() else 1

    out_path = Path(args.out) if args.out else None
    if out_path is not None:
        out_path.unlink(missing_ok=True)

    if not wait():
        print("daemon never became ready", file=sys.stderr)
        return 2

    try:
        token = _read_score_token()
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    code, body = call("/score", "POST", headers={"Authorization": f"Bearer {token}"})
    valid = code == 200 and isinstance(body, dict) and not body.get("error")
    if not valid:
        if isinstance(body, dict) and body.get("error"):
            print(body["error"], file=sys.stderr)
        print(json.dumps(body))
        return 1

    if out_path is not None:
        _write_atomic(out_path, body)
    print(json.dumps(body))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
