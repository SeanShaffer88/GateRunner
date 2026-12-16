# GateRunner Roadmap

GateRunner reads an ordered list of project checks, shows which checks ran, and stops after a required check fails. The [guide](README.md) covers dry runs, templates, and JSON results.

## Completed in 0.1.2

- Timeout and Ctrl-C cleanup now targets the complete process tree; regression tests cover spawned descendants.
- Gate TOML is validated before execution, and command-launch failures are reported cleanly.
- CI is configured for Ubuntu and Windows on Python 3.11 and 3.12.
- Real-project smoke checks exercise all five presets: Python, Rust, Rust GUI, .NET, and Flutter. Rust GUI includes a binary-target test; .NET and Flutter fixtures include actual test cases.

## Completed after 0.1.2

- A standalone downstream consumer parses both `--json` dry-run plans and execution results, and verifies the versioned schema and output-channel separation.
- Future published GitHub releases are configured to build, validate, and publish distributions to PyPI using OIDC trusted publishing.

## Next

- Configure PyPI's trusted publisher for this repository and the `pypi` GitHub environment; the workflow will not publish until this one-time account-side setup is complete.
- Keep checking JSON output with downstream scripts as the result schema evolves.

Keep the runner local and free of extra runtime dependencies.
