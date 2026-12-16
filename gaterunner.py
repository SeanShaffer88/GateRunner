#!/usr/bin/env python3
"""GateRunner — a unified local quality-gate runner.

Python 3.11+ (uses tomllib), standard library only, zero dependencies.

A gate is declared in a gate.toml file:

    [gate]
    name = "my-project"

    [[step]]
    name = "tests"
    command = ["cargo", "test", "--locked"]
    required = true          # default
    timeout_sec = 600        # optional
    # env = { FOO = "1" }    # optional extra environment variables
    # cwd = "sub/dir"        # optional, relative to the gate file

Commands may be an argv list (preferred, safer — no shell involved) or a
single string, which is run through the shell. String commands come from
the user's own gate.toml; that file is trusted configuration (see README).

Lessons encoded as warnings (see collect_warnings):
  * filtered `cargo test` runs can miss failures (InstallScope PR #11);
  * `cargo test --lib` skips binary-target tests, where GUI tests live;
  * `dart format` before `flutter pub get` rewrites files in an old style.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import queue
import shlex
import signal
import subprocess
import sys
import threading
import time
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path, PureWindowsPath

__version__ = "0.1.3"

# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class Step:
    name: str
    command: list[str] | str
    required: bool = True
    timeout_sec: float | None = None
    env: dict[str, str] = field(default_factory=dict)
    cwd: str | None = None

    def command_display(self) -> str:
        if isinstance(self.command, list):
            return " ".join(shlex.quote(str(c)) for c in self.command)
        return self.command


@dataclass
class Gate:
    name: str
    steps: list[Step]
    path: Path | None = None


@dataclass
class StepResult:
    name: str
    result: str  # PASS | FAIL | SKIP | TIMEOUT
    duration: float = 0.0


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def load_gate(path: str | Path) -> Gate:
    p = Path(path)
    with p.open("rb") as fh:
        data = tomllib.load(fh)

    if not isinstance(data, dict):
        raise ValueError("gate file must contain a TOML table")
    unknown_top = set(data) - {"gate", "step"}
    if unknown_top:
        raise ValueError(f"unknown top-level key(s): {', '.join(sorted(unknown_top))}")

    gate_info = data.get("gate", {})
    if not isinstance(gate_info, dict):
        raise ValueError("[gate] must be a TOML table")
    unknown_gate = set(gate_info) - {"name"}
    if unknown_gate:
        raise ValueError(f"unknown [gate] key(s): {', '.join(sorted(unknown_gate))}")
    name = gate_info.get("name", p.stem)
    if not isinstance(name, str) or not name.strip():
        raise ValueError("[gate].name must be a non-empty string")

    raw_steps = data.get("step", [])
    if not isinstance(raw_steps, list):
        raise ValueError("[[step]] entries must be an array of tables")
    steps: list[Step] = []
    step_keys = {"name", "command", "required", "timeout_sec", "env", "cwd"}
    for index, raw in enumerate(raw_steps, start=1):
        label = f"step {index}"
        if not isinstance(raw, dict):
            raise ValueError(f"{label} must be a TOML table")
        unknown_step = set(raw) - step_keys
        if unknown_step:
            raise ValueError(f"{label}: unknown key(s): {', '.join(sorted(unknown_step))}")
        cmd = raw.get("command")
        if isinstance(cmd, str):
            if not cmd.strip():
                raise ValueError(f"{label}: command must not be empty")
            command: list[str] | str = cmd
        elif isinstance(cmd, list) and cmd and all(isinstance(arg, str) for arg in cmd):
            if not cmd[0].strip():
                raise ValueError(f"{label}: command executable must not be empty")
            command = cmd
        else:
            raise ValueError(f"{label}: command must be a non-empty string or argv list of strings")

        step_name = raw.get("name", command if isinstance(command, str) else " ".join(command))
        if not isinstance(step_name, str) or not step_name.strip():
            raise ValueError(f"{label}: name must be a non-empty string")
        required = raw.get("required", True)
        if not isinstance(required, bool):
            raise ValueError(f"{label}: required must be a boolean")

        timeout = raw.get("timeout_sec")
        if timeout is not None:
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
                raise ValueError(f"{label}: timeout_sec must be a positive number")
            timeout = float(timeout)
            if not math.isfinite(timeout) or timeout <= 0:
                raise ValueError(f"{label}: timeout_sec must be a finite positive number")

        env = raw.get("env", {})
        if not isinstance(env, dict) or any(
            not isinstance(key, str) or not key or "=" in key or "\x00" in key
            or not isinstance(value, str) or "\x00" in value
            for key, value in env.items()
        ):
            raise ValueError(f"{label}: env must be a table of string keys and values")

        cwd = raw.get("cwd")
        if cwd is not None:
            if not isinstance(cwd, str) or not cwd.strip():
                raise ValueError(f"{label}: cwd must be a non-empty relative path")
            windows_path = PureWindowsPath(cwd)
            if Path(cwd).is_absolute() or windows_path.drive or windows_path.root:
                raise ValueError(f"{label}: cwd must be relative to the gate file")

        steps.append(Step(step_name, command, required, timeout, env.copy(), cwd))

    if not steps:
        raise ValueError("gate must contain at least one [[step]]")
    return Gate(name=name, steps=steps, path=p)


# ---------------------------------------------------------------------------
# ETA (pure)
# ---------------------------------------------------------------------------


def format_eta(completed_durations: list[float], remaining_count: int) -> str:
    """Mean-based ETA string.

    Pure function. Returns "unknown" when nothing has completed yet (or
    nothing remains to estimate against a mean), otherwise a rounded
    "~Ns" / "~Nm" / "~Nm Ns" / "~Nh Nm" string for mean * remaining.
    """
    if not completed_durations or remaining_count <= 0:
        if remaining_count <= 0 and completed_durations:
            return "~0s"
        return "unknown"
    mean = sum(completed_durations) / len(completed_durations)
    total = int(round(mean * remaining_count))
    if total < 60:
        return f"~{total}s"
    if total < 3600:
        minutes, seconds = divmod(total, 60)
        return f"~{minutes}m" if seconds == 0 else f"~{minutes}m {seconds}s"
    hours, rem = divmod(total, 3600)
    minutes = rem // 60
    return f"~{hours}h" if minutes == 0 else f"~{hours}h {minutes}m"


# ---------------------------------------------------------------------------
# Warnings engine
# ---------------------------------------------------------------------------

# Flags for `cargo test` that consume the following token as their value.
_CARGO_VALUE_FLAGS = {
    "--target", "--features", "--package", "-p", "--manifest-path",
    "--color", "--jobs", "-j", "--profile", "--target-dir",
}


def _command_tokens(command: list[str] | str) -> list[str]:
    if isinstance(command, list):
        return [str(c) for c in command]
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def _cargo_test_warnings(step: Step) -> list[str]:
    tokens = _command_tokens(step.command)
    warnings: list[str] = []
    # Find a `cargo ... test` invocation.
    try:
        cargo_idx = tokens.index("cargo")
    except ValueError:
        return warnings
    rest = tokens[cargo_idx + 1:]
    if "test" not in rest:
        return warnings
    after = rest[rest.index("test") + 1:]

    # Collect positional (filter) arguments: non-flag tokens that are not a
    # value for a preceding value-flag, stopping at `--`.
    positional: list[str] = []
    i = 0
    while i < len(after):
        tok = after[i]
        if tok == "--":
            break
        if tok in _CARGO_VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        positional.append(tok)
        i += 1

    if positional:
        warnings.append(
            f"step '{step.name}': filtered test run — full suite required "
            f"(PR #11 lesson): `cargo test` has filter argument(s) "
            f"{positional}; a filtered run once missed a golden-fixture failure"
        )
    if "--lib" in after:
        warnings.append(
            f"step '{step.name}': `cargo test --lib` runs library tests only — "
            "GUI/binary-target tests may be skipped; prefer a full "
            "`cargo test --locked` without --lib"
        )
    return warnings


def _flutter_warnings(steps: list[Step]) -> list[str]:
    warnings: list[str] = []
    first_format: int | None = None
    first_pubget: int | None = None
    format_step_name = ""
    for idx, step in enumerate(steps):
        disp = step.command_display()
        if "dart format" in disp and first_format is None:
            first_format = idx
            format_step_name = step.name
        if "flutter pub get" in disp and first_pubget is None:
            first_pubget = idx
    if first_format is not None and (first_pubget is None or first_format < first_pubget):
        warnings.append(
            f"step '{format_step_name}': `dart format` is ordered before any "
            "`flutter pub get` step — run `flutter pub get` BEFORE "
            "`dart format`, or the formatter rewrites files in an old style "
            "(Flutter ordering lesson)"
        )
    return warnings


def collect_warnings(gate: Gate) -> list[str]:
    warnings: list[str] = []
    for step in gate.steps:
        warnings.extend(_cargo_test_warnings(step))
    warnings.extend(_flutter_warnings(gate.steps))
    return warnings


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------


def _kill_process_tree(proc: subprocess.Popen) -> None:
    """Best-effort termination of a step and processes it spawned."""
    if os.name == "nt":
        # Popen.kill() only stops the direct child on Windows. taskkill /T
        # includes descendants; fall back to Popen.kill if taskkill is absent.
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            if proc.poll() is None:
                proc.kill()
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError:
            if proc.poll() is None:
                proc.kill()


def _run_one(step: Step, base_dir: Path, out) -> tuple[str, float]:
    """Run one step, streaming output prefixed with the step name.

    Returns (result, duration) where result is PASS / FAIL / TIMEOUT.
    A step is started in its own process group so timeout/cancellation can
    stop descendants as well as the immediate child.
    """
    env = dict(os.environ)
    env.update(step.env)
    cwd = (base_dir / step.cwd) if step.cwd else base_dir
    kwargs: dict = dict(
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        env=env,
        cwd=str(cwd),
    )
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True

    started = time.monotonic()
    try:
        if isinstance(step.command, list):
            proc = subprocess.Popen(step.command, **kwargs)
        else:
            proc = subprocess.Popen(step.command, shell=True, **kwargs)
    except (OSError, ValueError) as exc:
        out.write(f"[{step.name}] ERROR: could not start command: {exc}\n")
        out.flush()
        return "FAIL", time.monotonic() - started

    lines: queue.Queue[str | None] = queue.Queue()

    def reader() -> None:
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                lines.put(line)
        except (OSError, ValueError):
            # The main thread may close the pipe after a descendant escaped
            # process-tree termination; don't leak a reader-thread traceback.
            pass
        finally:
            lines.put(None)

    reader_thread = threading.Thread(target=reader, daemon=True)
    reader_thread.start()

    timed_out = False
    done_reading = False
    try:
        while True:
            if (not timed_out and step.timeout_sec is not None
                    and time.monotonic() - started >= step.timeout_sec):
                timed_out = True
                _kill_process_tree(proc)
            try:
                line = lines.get(timeout=0.05)
            except queue.Empty:
                if proc.poll() is not None and done_reading:
                    break
                continue
            if line is None:
                done_reading = True
                if proc.poll() is not None:
                    break
                continue
            out.write(f"[{step.name}] {line}")
            out.flush()
    except KeyboardInterrupt:
        _kill_process_tree(proc)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        raise
    finally:
        reader_thread.join(timeout=5)
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass

    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        _kill_process_tree(proc)
        proc.wait()
    duration = time.monotonic() - started
    if timed_out:
        return "TIMEOUT", duration
    return ("PASS" if proc.returncode == 0 else "FAIL"), duration


def run_gate(gate: Gate, dry_run: bool = False, out=None, *, json_out=None) -> int:
    out = out or sys.stdout
    warnings = collect_warnings(gate)
    total = len(gate.steps)
    print(f"Gate: {gate.name} ({total} step{'s' if total != 1 else ''})", file=out)
    for w in warnings:
        print(f"WARNING: {w}", file=out)

    if dry_run:
        print("Dry run — plan only, nothing will be executed:", file=out)
        for i, step in enumerate(gate.steps, start=1):
            pct = round((i - 1) / total * 100) if total else 100
            print(
                f"[step {i}/{total} — {pct}% — ETA unknown] "
                f"{step.name}: {step.command_display()}"
                f"{'' if step.required else ' (optional)'}",
                file=out,
            )
        if json_out is not None:
            print(json.dumps({
                "version": 1, "gate": gate.name, "dry_run": True, "warnings": warnings,
                "steps": [dict(name=s.name, command=s.command, required=s.required,
                               cwd=s.cwd, timeout_sec=s.timeout_sec) for s in gate.steps],
            }), file=json_out)
        return 0

    base_dir = gate.path.parent if gate.path else Path.cwd()
    results: list[StepResult] = []
    durations: list[float] = []
    failed_required = False

    for i, step in enumerate(gate.steps, start=1):
        if failed_required:
            results.append(StepResult(step.name, "SKIP", 0.0))
            continue
        pct = round((i - 1) / total * 100) if total else 100
        eta = format_eta(durations, total - (i - 1))
        eta_text = "ETA unknown" if eta == "unknown" else f"ETA {eta} based on completed steps"
        print(f"[step {i}/{total} — {pct}% — {eta_text}] {step.name}: {step.command_display()}", file=out, flush=True)
        result, duration = _run_one(step, base_dir, out)
        durations.append(duration)
        results.append(StepResult(step.name, result, duration))
        if result != "PASS":
            if step.required:
                print(f"Step '{step.name}' {result} (required) — stopping gate.", file=out)
                failed_required = True
            else:
                print(f"Step '{step.name}' {result} (optional) — continuing.", file=out)

    print("\nSummary:", file=out)
    print(f"{'Step':<30} {'Result':<8} Duration", file=out)
    print(f"{'-' * 30} {'-' * 8} --------", file=out)
    for r in results:
        print(f"{r.name:<30} {r.result:<8} {r.duration:.2f}s", file=out)
    if json_out is not None:
        print(json.dumps({
            "version": 1, "gate": gate.name, "dry_run": False, "warnings": warnings,
            "steps": [asdict(result) | {"required": step.required}
                      for result, step in zip(results, gate.steps)],
        }), file=json_out)
    return 1 if failed_required else 0


# ---------------------------------------------------------------------------
# init presets — correct by construction
# ---------------------------------------------------------------------------

_RUST_CLIPPY_WINDOWS_COMMENT = (
    "# The windows-msvc clippy step is required=false: the target may be\n"
    "# absent on a non-Windows / unprepared machine. Install it with\n"
    "# `rustup target add x86_64-pc-windows-msvc` and flip required to true\n"
    "# when every gate machine has it.\n"
)

PRESETS: dict[str, str] = {
    "rust": """\
[gate]
name = "rust-gate"

[[step]]
name = "fmt"
command = ["cargo", "fmt", "--all", "--", "--check"]

[[step]]
name = "clippy-host"
command = ["cargo", "clippy", "--all-targets", "--", "-D", "warnings"]

{windows_comment}[[step]]
name = "clippy-windows-msvc"
command = ["cargo", "clippy", "--target", "x86_64-pc-windows-msvc", "--all-targets", "--", "-D", "warnings"]
required = false

[[step]]
name = "test"
# FULL suite, no filter argument — a filtered run once missed a
# golden-fixture failure (InstallScope PR #11 lesson).
command = ["cargo", "test", "--locked"]
""",
    "rust-gui": """\
[gate]
name = "rust-gui-gate"

[[step]]
name = "fmt"
command = ["cargo", "fmt", "--all", "--", "--check"]

[[step]]
name = "clippy-host"
command = ["cargo", "clippy", "--all-targets", "--", "-D", "warnings"]

{windows_comment}[[step]]
name = "clippy-windows-msvc"
command = ["cargo", "clippy", "--target", "x86_64-pc-windows-msvc", "--all-targets", "--", "-D", "warnings"]
required = false

[[step]]
name = "test"
# GUI projects: tests live in the BINARY target as well as the library.
# This step is `cargo test --locked` WITHOUT --lib on purpose — a --lib
# gate silently skips all binary-target (GUI) tests. FULL suite, no filter.
command = ["cargo", "test", "--locked"]
""",
    "python": """\
[gate]
name = "python-gate"

[[step]]
name = "compileall"
command = ["python", "-m", "compileall", "."]

[[step]]
name = "test"
command = ["python", "-m", "unittest", "discover"]
""",
    "dotnet": """\
[gate]
name = "dotnet-gate"

[[step]]
name = "build"
command = ["dotnet", "build"]

[[step]]
name = "test"
command = ["dotnet", "test"]
""",
    "flutter": """\
[gate]
name = "flutter-gate"

# Order matters: `flutter pub get` MUST come before `dart format`, or the
# formatter falls back to an old style and rewrites files.
[[step]]
name = "pub-get"
command = ["flutter", "pub", "get"]

[[step]]
name = "format"
command = ["dart", "format", "--set-exit-if-changed", "."]

[[step]]
name = "analyze"
command = ["flutter", "analyze"]

[[step]]
name = "test"
command = ["flutter", "test"]
""",
}


def generate_gate(stack: str) -> str:
    if stack not in PRESETS:
        raise ValueError(f"unknown stack {stack!r}; choose from {sorted(PRESETS)}")
    return PRESETS[stack].replace("{windows_comment}", _RUST_CLIPPY_WINDOWS_COMMENT)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gaterunner", description=__doc__)
    parser.add_argument("--version", action="version", version=f"gaterunner {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="run a gate")
    p_run.add_argument("gate", nargs="?", default="gate.toml")
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--json", action="store_true", help="Send JSON to stdout and progress to stderr")

    p_init = sub.add_parser("init", help="generate a gate.toml for a stack")
    p_init.add_argument("--stack", required=True, choices=sorted(PRESETS))
    p_init.add_argument("--out", default="gate.toml")
    p_init.add_argument("--force", action="store_true")

    args = parser.parse_args(argv)

    if args.cmd == "init":
        out_path = Path(args.out)
        if out_path.exists() and not args.force:
            print(f"error: {out_path} exists (use --force to overwrite)", file=sys.stderr)
            return 2
        out_path.write_text(generate_gate(args.stack), encoding="utf-8", newline="\n")
        print(f"Wrote {out_path} for stack '{args.stack}'.")
        return 0

    if args.cmd == "run":
        try:
            gate = load_gate(args.gate)
        except FileNotFoundError:
            print(f"error: gate file not found: {args.gate}", file=sys.stderr)
            return 2
        except OSError as exc:
            print(f"error: cannot read gate file {args.gate}: {exc}", file=sys.stderr)
            return 2
        except (tomllib.TOMLDecodeError, ValueError) as exc:
            print(f"error: cannot parse {args.gate}: {exc}", file=sys.stderr)
            return 2
        try:
            return run_gate(gate, dry_run=args.dry_run,
                            out=sys.stderr if args.json else None,
                            json_out=sys.stdout if args.json else None)
        except KeyboardInterrupt:
            print("\nGateRunner interrupted.", file=sys.stderr)
            return 130

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
