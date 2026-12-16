import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import gaterunner as gr


def write_gate(dirpath: Path, body: str) -> Path:
    p = dirpath / "gate.toml"
    p.write_text(body, encoding="utf-8")
    return p


def py_step(name, code, **extra):
    lines = ['[[step]]', 'name = ' + json.dumps(name),
             'command = ' + json.dumps([sys.executable, '-c', code])]
    for k, v in extra.items():
        if isinstance(v, bool):
            lines.append(f"{k} = {str(v).lower()}")
        else:
            lines.append(f"{k} = {v}")
    return "\n".join(lines)


class RunTests(unittest.TestCase):
    def test_three_passing_steps_exit_0(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            body = '[gate]\nname = "ok"\n' + "\n".join(
                py_step(f"s{i}", "print(1)") for i in range(3))
            gate = gr.load_gate(write_gate(d, body))
            out = io.StringIO()
            code = gr.run_gate(gate, out=out)
            self.assertEqual(code, 0)
            text = out.getvalue()
            self.assertIn("Summary:", text)
            self.assertEqual(text.count("PASS"), 3)
            self.assertIn("[step 1/3", text)

    def test_required_failure_stops_later_steps(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            marker = "marker.txt"
            body = '[gate]\nname = "fail"\n' + "\n".join([
                py_step("boom", "import sys; sys.exit(3)"),
                py_step("later", "open('marker.txt','w').write('x')"),
            ])
            gate = gr.load_gate(write_gate(d, body))
            code = gr.run_gate(gate, out=io.StringIO())
            self.assertEqual(code, 1)
            self.assertFalse((d / marker).exists())

    def test_optional_failure_continues(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            body = '[gate]\nname = "opt"\n' + "\n".join([
                py_step("optfail", "import sys; sys.exit(2)", required=False),
                py_step("after", "open('after.txt','w').write('x')"),
            ])
            gate = gr.load_gate(write_gate(d, body))
            code = gr.run_gate(gate, out=io.StringIO())
            self.assertEqual(code, 0)
            self.assertTrue((d / "after.txt").exists())

    def test_timeout_enforced(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            body = '[gate]\nname = "slow"\n' + py_step(
                "sleep", "import time; time.sleep(30)", timeout_sec=1)
            gate = gr.load_gate(write_gate(d, body))
            out = io.StringIO()
            code = gr.run_gate(gate, out=out)
            self.assertEqual(code, 1)
            self.assertIn("TIMEOUT", out.getvalue())

    def test_timeout_kills_spawned_descendant(self):
        with tempfile.TemporaryDirectory() as td:
            marker = Path(td) / "survived.txt"
            child_code = f"import time; time.sleep(2.5); open({str(marker)!r}, 'w').write('alive')"
            parent_code = (
                "import subprocess,sys,time; "
                f"subprocess.Popen([sys.executable, '-c', {child_code!r}]); "
                "print('READY', flush=True); time.sleep(30)"
            )
            step = gr.Step("tree-timeout", [sys.executable, "-c", parent_code], timeout_sec=1)
            output = io.StringIO()
            started = time.monotonic()
            result, _ = gr._run_one(step, Path(td), output)
            elapsed = time.monotonic() - started
            self.assertEqual(result, "TIMEOUT")
            self.assertIn("READY", output.getvalue(), "child must be spawned before timeout")
            self.assertLess(elapsed, 2.0)
            time.sleep(2.6)
            self.assertFalse(marker.exists(), "timed-out descendant should not outlive the step")

    def test_interrupt_kills_spawned_descendant(self):
        with tempfile.TemporaryDirectory() as td:
            marker = Path(td) / "survived.txt"
            child_code = f"import time; time.sleep(0.7); open({str(marker)!r}, 'w').write('alive')"
            parent_code = (
                "import subprocess,sys,time; "
                f"subprocess.Popen([sys.executable, '-c', {child_code!r}]); "
                "print('READY', flush=True); time.sleep(30)"
            )
            step = gr.Step("tree-interrupt", [sys.executable, "-c", parent_code])
            original_get = gr.queue.Queue.get

            def interrupt_after_ready(queue_obj, *args, **kwargs):
                item = original_get(queue_obj, *args, **kwargs)
                if item is not None:
                    raise KeyboardInterrupt
                return item

            with mock.patch.object(gr.queue.Queue, "get", autospec=True, side_effect=interrupt_after_ready):
                with self.assertRaises(KeyboardInterrupt):
                    gr._run_one(step, Path(td), io.StringIO())
            time.sleep(0.75)
            self.assertFalse(marker.exists(), "interrupted descendant should be terminated")

    def test_string_command_and_env_and_cwd(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "sub").mkdir()
            argv = [sys.executable, '-c', "import os; open('x.txt','w').write(os.environ['GATE_TEST_VALUE'])"]
            shell_command = subprocess.list2cmdline(argv) if os.name == 'nt' else shlex.join(argv)
            body = (
                '[gate]\nname = "misc"\n[[step]]\nname = "shell"\n'
                'command = ' + json.dumps(shell_command) + '\n'
                'cwd = "sub"\n'
                'env = { GATE_TEST_VALUE = "y" }\n'
            )
            gate = gr.load_gate(write_gate(d, body))
            code = gr.run_gate(gate, out=io.StringIO())
            self.assertEqual(code, 0)
            self.assertTrue((d / "sub" / "x.txt").exists())
            self.assertEqual((d / "sub" / "x.txt").read_text(), 'y')

    def test_dry_run_executes_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            body = '[gate]\nname = "dry"\n' + py_step("mk", "open('nope.txt','w').write('x')")
            gate = gr.load_gate(write_gate(d, body))
            out = io.StringIO()
            code = gr.run_gate(gate, dry_run=True, out=out)
            self.assertEqual(code, 0)
            self.assertFalse((d / "nope.txt").exists())
            self.assertIn("Dry run", out.getvalue())


class GateValidationTests(unittest.TestCase):
    def test_invalid_gate_values_are_rejected_with_context(self):
        invalid_bodies = [
            """[[step]]
name = "bad"
command = []
""",
            """[[step]]
name = "bad"
command = ["echo"]
required = "yes"
""",
            """[[step]]
name = "bad"
command = ["echo"]
timeout_sec = 0
""",
            """[[step]]
name = "bad"
command = ["echo"]
env = { FLAG = true }
""",
            """[[step]]
name = "bad"
command = ["echo"]
cwd = "/tmp"
""",
            """[[step]]
name = "bad"
command = ["echo"]
cwd = "C:/tmp"
""",
            """[[step]]
name = "bad"
command = ["echo"]
requird = true
""",
        ]
        for body in invalid_bodies:
            with self.subTest(body=body), tempfile.TemporaryDirectory() as td:
                path = write_gate(Path(td), body)
                with self.assertRaisesRegex(ValueError, r"step 1|unknown"):
                    gr.load_gate(path)

    def test_cli_reports_invalid_gate_without_traceback(self):
        with tempfile.TemporaryDirectory() as td:
            path = write_gate(Path(td), """[[step]]
command = []
""")
            result = subprocess.run(
                [sys.executable, gr.__file__, "run", str(path)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("command must be", result.stderr)
            self.assertNotIn("Traceback", result.stderr)

    def test_missing_executable_is_a_failed_step_not_a_traceback(self):
        with tempfile.TemporaryDirectory() as td:
            path = write_gate(Path(td), """[[step]]
name = "missing"
command = ["definitely-not-a-real-gaterunner-command"]
""")
            result = subprocess.run(
                [sys.executable, gr.__file__, "run", str(path), "--json"],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 1)
            self.assertNotIn("Traceback", result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["steps"][0]["result"], "FAIL")
            self.assertIn("could not start command", result.stderr)


class WarningTests(unittest.TestCase):
    def gate_from_body(self, body):
        with tempfile.TemporaryDirectory() as td:
            return gr.load_gate(write_gate(Path(td), body))

    def test_filtered_cargo_test_detected(self):
        g = self.gate_from_body(
            '[gate]\nname="x"\n[[step]]\nname="t"\ncommand = ["cargo", "test", "--lib", "settings"]\n')
        ws = gr.collect_warnings(g)
        self.assertTrue(any("filtered test run" in w and "PR #11" in w for w in ws), ws)

    def test_positional_filter_detected(self):
        g = self.gate_from_body(
            '[gate]\nname="x"\n[[step]]\nname="t"\ncommand = "cargo test my_test"\n')
        self.assertTrue(any("filtered" in w for w in gr.collect_warnings(g)))

    def test_lib_warning(self):
        g = self.gate_from_body(
            '[gate]\nname="x"\n[[step]]\nname="t"\ncommand = ["cargo", "test", "--lib", "--locked"]\n')
        ws = gr.collect_warnings(g)
        self.assertTrue(any("--lib" in w and "skipped" in w for w in ws), ws)
        # --lib alone (no positional) is not a filtered run
        self.assertFalse(any("filtered" in w for w in ws), ws)

    def test_full_cargo_test_no_warning(self):
        g = self.gate_from_body(
            '[gate]\nname="x"\n[[step]]\nname="t"\ncommand = ["cargo", "test", "--locked"]\n')
        self.assertEqual(gr.collect_warnings(g), [])

    def test_flutter_ordering_warning(self):
        g = self.gate_from_body(
            '[gate]\nname="x"\n'
            '[[step]]\nname="fmt"\ncommand = ["dart", "format", "."]\n'
            '[[step]]\nname="pub"\ncommand = ["flutter", "pub", "get"]\n')
        ws = gr.collect_warnings(g)
        self.assertTrue(any("pub get" in w and "BEFORE" in w for w in ws), ws)

    def test_flutter_correct_order_no_warning(self):
        g = self.gate_from_body(
            '[gate]\nname="x"\n'
            '[[step]]\nname="pub"\ncommand = ["flutter", "pub", "get"]\n'
            '[[step]]\nname="fmt"\ncommand = ["dart", "format", "--set-exit-if-changed", "."]\n')
        self.assertEqual(gr.collect_warnings(g), [])


class EtaTests(unittest.TestCase):
    def test_unknown_before_any_complete(self):
        self.assertEqual(gr.format_eta([], 3), "unknown")

    def test_mean_based(self):
        self.assertEqual(gr.format_eta([60.0, 60.0], 1), "~1m")
        self.assertEqual(gr.format_eta([10.0], 3), "~30s")
        self.assertEqual(gr.format_eta([120.0], 1), "~2m")

    def test_zero_remaining(self):
        self.assertEqual(gr.format_eta([10.0], 0), "~0s")

    def test_hours(self):
        self.assertEqual(gr.format_eta([3600.0], 2), "~2h")


class InitTests(unittest.TestCase):
    def test_every_stack_parseable(self):
        for stack in ("rust", "rust-gui", "python", "dotnet", "flutter"):
            with tempfile.TemporaryDirectory() as td:
                out = Path(td) / "gate.toml"
                code = gr.main(["init", "--stack", stack, "--out", str(out)])
                self.assertEqual(code, 0, stack)
                gate = gr.load_gate(out)
                self.assertTrue(gate.steps, stack)

    def test_rust_has_no_test_filter(self):
        for stack in ("rust", "rust-gui"):
            text = gr.generate_gate(stack)
            gate_text = text
            self.assertIn('["cargo", "test", "--locked"]', gate_text)
            self.assertNotIn('"--lib"', gate_text)
            # windows clippy step is optional
            self.assertIn("required = false", gate_text)

    def test_rust_gui_comment_emphasises_no_lib(self):
        self.assertIn("WITHOUT --lib", gr.generate_gate("rust-gui"))

    def test_flutter_preset_order(self):
        gate_steps = None
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "gate.toml"
            gr.main(["init", "--stack", "flutter", "--out", str(out)])
            gate_steps = [s.name for s in gr.load_gate(out).steps]
        self.assertEqual(gate_steps, ["pub-get", "format", "analyze", "test"])

    def test_init_refuses_overwrite_without_force(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "gate.toml"
            out.write_text("x", encoding="utf-8")
            code = gr.main(["init", "--stack", "rust", "--out", str(out)])
            self.assertEqual(code, 2)



class JsonCliTests(unittest.TestCase):
    def test_downstream_consumer_reads_plan_and_result_contract(self):
        with tempfile.TemporaryDirectory() as td:
            directory = Path(td)
            gate = write_gate(directory, '\n'.join((
                '[gate]',
                'name = "consumer-fixture"',
                py_step(
                    "fails",
                    "from pathlib import Path; Path('marker').touch(); "
                    "print('consumer-' + 'child-marker'); raise SystemExit(7)",
                ),
                py_step("skipped", "print('must not run')"),
            )))
            consumer = Path(__file__).parent / "fixtures" / "json_consumer.py"
            runner = Path(gr.__file__).resolve()

            plan = subprocess.run(
                [sys.executable, str(consumer), str(runner), str(gate), "plan"],
                capture_output=True, text=True,
            )
            self.assertEqual(plan.returncode, 0, plan.stderr + plan.stdout)
            self.assertIn("consumer accepted plan JSON", plan.stdout)
            self.assertFalse(gate.with_name("marker").exists())

            run = subprocess.run(
                [sys.executable, str(consumer), str(runner), str(gate), "run"],
                capture_output=True, text=True,
            )
            self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
            self.assertIn("consumer accepted run JSON", run.stdout)
            self.assertTrue(gate.with_name("marker").exists())


if __name__ == "__main__":
    unittest.main()
