# GateRunner Roadmap

GateRunner reads an ordered list of project checks, shows which checks ran, and stops after a required check fails. The [guide](README.md) covers dry runs, templates, and JSON results.

## Next

- Test the Rust, Python, .NET, and Flutter templates in small real projects. For the Rust GUI template, confirm the checks run the application tests, not just the library tests.
- Check timeouts and cancellation on Windows and Linux. Confirm that optional failures stay visible and that the report distinguishes a skipped check from one that passed.
- Test JSON output with a script that reads it. Keep check output separate so it cannot break the report.

Keep the runner local and free of extra dependencies.
