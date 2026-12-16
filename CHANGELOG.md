# Changelog

## 0.1.3 - 2026-12-16

- Add a standalone downstream consumer test for the versioned `--json` plan and result contract.
- Publish stable GitHub releases to PyPI without a stored API token. Check the tag, packages and installed command before upload.

## 0.1.2 - 2026-12-16

- Timeouts and Ctrl-C now terminate the step's process tree (POSIX process groups; Windows `taskkill /T`) instead of leaving child processes running.
- Gate files receive strict schema validation; launch errors are reported as failed steps, and malformed gates exit cleanly with code 2.
- CI now runs on Ubuntu and Windows and smoke-tests every preset against a real temporary project (Python, Rust, Rust GUI, .NET, and Flutter).

## 0.1.1 - 2026-11-28

- Local tools can now read the planned steps or results without picking through progress messages.

## 0.1.0 — 2026-10-24

- Initial release.
- `gaterunner.py run [gate.toml] [--dry-run]`: ordered step execution via subprocess, per-step prefixed streaming output, progress % + mean-based ETA before each step, stop on first required failure, optional steps warn and continue, per-step timeouts (`TIMEOUT`), and a final PASS/FAIL/SKIP/TIMEOUT summary table with durations. Exit 1 on required failure.
- `gate.toml` format parsed with `tomllib`: `[gate] name` plus `[[step]]` entries with argv-list or shell-string `command`, `required`, `timeout_sec`, `env`, and relative `cwd`.
- Warnings engine: filtered `cargo test` runs (InstallScope PR #11 lesson), `cargo test --lib` skipping binary/GUI tests, and `dart format` ordered before `flutter pub get`.
- `gaterunner.py init --stack rust|rust-gui|python|dotnet|flutter`: correct-by-construction gate presets — full unfiltered `cargo test --locked`, windows-msvc clippy as an optional step, and the Flutter pub-get → format → analyze → test order.
- Test suite: 21 unittests covering execution, failure/short-circuit, optional steps, timeouts, all warnings, ETA formatting, and every `init` preset.
