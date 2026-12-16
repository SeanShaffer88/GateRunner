"""Smoke-test a generated preset against a tiny, real Python project."""
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import gaterunner as gr


class TemplateIntegrationTests(unittest.TestCase):
    def test_python_preset_runs_compile_and_real_test_suite(self):
        with tempfile.TemporaryDirectory() as td:
            project = Path(td)
            (project / "sample.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
            (project / "test_sample.py").write_text(
                "import unittest\nimport sample\n\n"
                "class SampleTests(unittest.TestCase):\n"
                "    def test_answer(self):\n"
                "        self.assertEqual(sample.answer(), 42)\n\n"
                "if __name__ == '__main__':\n"
                "    unittest.main()\n",
                encoding="utf-8",
            )
            gate_path = project / "gate.toml"
            gate_path.write_text(gr.generate_gate("python"), encoding="utf-8")
            gate = gr.load_gate(gate_path)
            output = io.StringIO()

            self.assertEqual(gr.run_gate(gate, out=output), 0, output.getvalue())
            self.assertIn("Ran 1 test", output.getvalue())
            self.assertIn("OK", output.getvalue())


if __name__ == "__main__":
    unittest.main()
