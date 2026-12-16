"""Run generated presets against tiny real projects.

Used by CI after installing each project's toolchain; kept separate from the
standard-library-only test suite so local Python tests need no extra SDKs.
"""
import argparse
import io
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import gaterunner as gr


def run_gate_in(project: Path, stack: str) -> str:
    gate_path = project / "gate.toml"
    gate_path.write_text(gr.generate_gate(stack), encoding="utf-8")
    gate = gr.load_gate(gate_path)
    output = io.StringIO()
    code = gr.run_gate(gate, out=output)
    text = output.getvalue()
    if code != 0:
        raise AssertionError(f"{stack} preset failed:\n{text}")
    return text


def smoke_rust_template(stack: str) -> None:
    with tempfile.TemporaryDirectory() as td:
        project = Path(td)
        (project / "src").mkdir()
        (project / "Cargo.toml").write_text(
            '[package]\nname = "gaterunner-template-smoke"\n'
            'version = "0.1.0"\nedition = "2021"\n',
            encoding="utf-8",
        )
        (project / "src" / "main.rs").write_text(
            "fn main() {}\n\n"
            "#[cfg(test)]\nmod tests {\n"
            "    #[test]\n"
            "    fn binary_target_test_proof() {\n"
            "        assert_eq!(2 + 2, 4);\n"
            "    }\n"
            "}\n",
            encoding="utf-8",
        )
        subprocess.run(
            ["cargo", "generate-lockfile", "--manifest-path", str(project / "Cargo.toml")],
            cwd=project,
            check=True,
        )
        text = run_gate_in(project, stack)
        if "binary_target_test_proof" not in text:
            raise AssertionError(f"{stack} preset did not run its binary-target test:\n{text}")
        print(f"{stack} preset passed and ran the binary-target test")


def smoke_dotnet_template() -> None:
    with tempfile.TemporaryDirectory() as td:
        project = Path(td)
        (project / "Gaterunner.Smoke.csproj").write_text(
            """<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <TargetFramework>net8.0</TargetFramework>
    <IsPackable>false</IsPackable>
    <IsTestProject>true</IsTestProject>
    <ImplicitUsings>enable</ImplicitUsings>
    <Nullable>enable</Nullable>
  </PropertyGroup>
  <ItemGroup>
    <PackageReference Include="Microsoft.NET.Test.Sdk" Version="17.8.0" />
    <PackageReference Include="xunit" Version="2.5.3" />
    <PackageReference Include="xunit.runner.visualstudio" Version="2.5.3" />
  </ItemGroup>
</Project>
""",
            encoding="utf-8",
        )
        (project / "SmokeTests.cs").write_text(
            "using Xunit;\n\n"
            "public class SmokeTests {\n"
            "    [Fact]\n"
            "    public void SmokePasses() => Assert.Equal(4, 2 + 2);\n"
            "}\n",
            encoding="utf-8",
        )
        text = run_gate_in(project, "dotnet")
        if "SmokePasses" not in text and "Passed" not in text:
            raise AssertionError(f"dotnet test output did not show a passing test:\n{text}")
        print("dotnet preset passed and ran its test project")


def run_flutter_tool(command: list[str], project: Path) -> None:
    result = subprocess.run(command, cwd=project, capture_output=True, text=True)
    if result.returncode != 0:
        details = (result.stdout + "\n" + result.stderr).strip()
        raise RuntimeError(f"{command!r} failed with exit {result.returncode}:\n{details}")


def smoke_flutter_template() -> None:
    with tempfile.TemporaryDirectory() as td:
        project = Path(td)
        (project / "lib").mkdir()
        (project / "test").mkdir()
        (project / "pubspec.yaml").write_text(
            "name: gaterunner_template_smoke\n"
            "description: GateRunner preset smoke fixture\n"
            "publish_to: none\n"
            "version: 1.0.0+1\n"
            "environment:\n  sdk: '>=3.0.0 <4.0.0'\n"
            "dependencies:\n  flutter:\n    sdk: flutter\n"
            "dev_dependencies:\n  flutter_test:\n    sdk: flutter\n"
            "flutter:\n  uses-material-design: true\n",
            encoding="utf-8",
        )
        (project / "lib" / "main.dart").write_text(
            "import 'package:flutter/material.dart';\n\n"
            "void main() => runApp(const SmokeApp());\n\n"
            "class SmokeApp extends StatelessWidget {\n"
            "  const SmokeApp({super.key});\n\n"
            "  @override\n"
            "  Widget build(BuildContext context) => const MaterialApp(\n"
            "        home: Scaffold(body: Text('smoke')),\n"
            "      );\n"
            "}\n",
            encoding="utf-8",
        )
        (project / "test" / "widget_test.dart").write_text(
            "import 'package:flutter_test/flutter_test.dart';\n"
            "import 'package:gaterunner_template_smoke/main.dart';\n\n"
            "void main() {\n"
            "  testWidgets('smoke widget renders', (tester) async {\n"
            "    await tester.pumpWidget(const SmokeApp());\n"
            "    expect(find.text('smoke'), findsOneWidget);\n"
            "  });\n"
            "}\n",
            encoding="utf-8",
        )
        # Give the formatter the package metadata it expects, and start with a
        # formatted fixture so the preset's format --check step tests the gate
        # rather than failing on our hand-written sample source.
        run_flutter_tool(["flutter", "pub", "get"], project)
        run_flutter_tool(["dart", "format", "lib", "test"], project)
        # A zero gate exit proves the analyze and widget-test steps passed;
        # Flutter's progress wording differs across SDK releases.
        run_gate_in(project, "flutter")
        print("flutter preset passed and ran its widget test")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--stack", choices=("rust", "rust-gui", "dotnet", "flutter"), required=True
    )
    args = parser.parse_args()
    try:
        if args.stack in ("rust", "rust-gui"):
            smoke_rust_template(args.stack)
        elif args.stack == "dotnet":
            smoke_dotnet_template()
        else:
            smoke_flutter_template()
    except Exception as exc:
        # Surface actionable SDK diagnostics in the check annotations too;
        # some log viewers do not expose the full runner output.
        detail = str(exc)[:4000].replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        print(f"::error title={args.stack} template smoke::{detail}")
        raise
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
