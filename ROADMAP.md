# GateRunner Roadmap

GateRunner reads an ordered list of project checks, shows which checks ran, and stops after a required check fails. The [guide](README.md) covers dry runs, templates, and JSON results.

## Completed in 0.1.2

- Timeout and Ctrl-C cleanup now targets the complete process tree; regression tests cover spawned descendants.
- Gate TOML is validated before execution, and command-launch failures are reported cleanly.
- CI is configured for Ubuntu and Windows on Python 3.11 and 3.12.
- Real-project smoke checks exercise all five presets: Python, Rust, Rust GUI, .NET, and Flutter. Rust GUI includes a binary-target test; .NET and Flutter fixtures include actual test cases.
- CI is configured to run Rust and .NET template smoke checks on Ubuntu and Windows, with Flutter on Ubuntu.

## Next

- Review the first Windows CI run for process-tree timeout and cancellation behavior; Windows cleanup uses `taskkill /T`.
- Continue checking JSON output with downstream scripts as the result schema evolves.
- Continue checking JSON output with downstream scripts as the result schema evolves.

Keep the runner local and free of extra dependencies.
