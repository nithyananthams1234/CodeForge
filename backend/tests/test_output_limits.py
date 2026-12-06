import sys
import unittest

from app.services.output_limits import MAX_OUTPUT_BYTES, limit_output, run_bounded


class OutputLimitTests(unittest.TestCase):
    def test_large_output_is_truncated_at_the_configured_byte_limit(self):
        source = "x" * (MAX_OUTPUT_BYTES + 10)
        limited = limit_output(source)

        self.assertTrue(limited.startswith("x" * MAX_OUTPUT_BYTES))
        self.assertTrue(limited.endswith("[output truncated]"))
        self.assertLessEqual(len(limited.encode("utf-8")), MAX_OUTPUT_BYTES + 32)

    def test_non_string_results_are_left_unchanged(self):
        self.assertIsNone(limit_output(None))
        self.assertEqual(limit_output({"status": "passed"}), {"status": "passed"})

    def test_subprocess_capture_is_bounded_and_keeps_final_diagnostics(self):
        source = (
            "import sys; "
            f"sys.stdout.write('x' * {MAX_OUTPUT_BYTES + 100} + 'SUMMARY'); "
            f"sys.stderr.write('e' * {MAX_OUTPUT_BYTES + 100} + 'ERROR')"
        )
        result = run_bounded([sys.executable, "-c", source], timeout=10)

        self.assertIn("SUMMARY", result.stdout)
        self.assertIn("ERROR", result.stderr)
        self.assertTrue(result.stdout.endswith("[output truncated]"))
        self.assertLessEqual(len(result.stdout.encode("utf-8")), MAX_OUTPUT_BYTES + 32)
        self.assertLessEqual(len(result.stderr.encode("utf-8")), MAX_OUTPUT_BYTES + 32)


if __name__ == "__main__":
    unittest.main()
