"""Tiny independent consumer for GateRunner's version-1 --json contract."""
import json
import subprocess
import sys
from pathlib import Path


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"JSON consumer contract violation: {message}")


def main() -> int:
    if len(sys.argv) != 4:
        raise SystemExit("usage: json_consumer.py GATERUNNER GATE.toml plan|run")
    runner, gate, mode = sys.argv[1:]
    require(mode in {"plan", "run"}, "mode must be plan or run")
    gate_path = Path(gate)
    command = [sys.executable, runner, "run", str(gate_path), "--json"]
    if mode == "plan":
        command.append("--dry-run")

    completed = subprocess.run(command, capture_output=True, text=True, check=False)
    require(completed.returncode == (0 if mode == "plan" else 1),
            f"unexpected process exit code {completed.returncode}")
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"stdout must contain one JSON document: {exc}") from exc

    require(set(payload) == {"version", "gate", "dry_run", "warnings", "steps"},
            "top-level fields changed")
    require(payload["version"] == 1, "unsupported JSON schema version")
    require(payload["gate"] == "consumer-fixture", "wrong gate name")
    require(payload["dry_run"] is (mode == "plan"), "dry_run flag mismatch")
    require(isinstance(payload["warnings"], list), "warnings must be a list")
    require(len(payload["steps"]) == 2, "expected two steps")
    require([step["name"] for step in payload["steps"]] == ["fails", "skipped"],
            "unexpected step order")

    if mode == "plan":
        require(all(set(step) == {"name", "command", "required", "cwd", "timeout_sec"}
                    for step in payload["steps"]), "plan step fields changed")
        require(all(step["required"] is True for step in payload["steps"]),
                "required flag missing from plan")
        require("consumer-child-marker" not in completed.stderr,
                "dry-run unexpectedly executed a child command")
        require("consumer-child-marker" not in completed.stdout,
                "child output leaked into JSON stdout")
    else:
        require(all(set(step) == {"name", "result", "duration", "required"}
                    for step in payload["steps"]), "result step fields changed")
        require([step["result"] for step in payload["steps"]] == ["FAIL", "SKIP"],
                "expected failing and skipped step results")
        require(all(step["required"] is True for step in payload["steps"]),
                "required flag missing from results")
        require("consumer-child-marker" in completed.stderr,
                "child output was not sent to stderr")
        require("consumer-child-marker" not in completed.stdout,
                "child output contaminated JSON stdout")

    require("[step" in completed.stderr, "progress messages should be on stderr")
    print(f"consumer accepted {mode} JSON")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
