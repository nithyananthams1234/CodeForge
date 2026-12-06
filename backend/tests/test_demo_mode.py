import tempfile
import unittest
from pathlib import Path

from app.services.demo_mode import (
    demo_candidate_batch,
    demo_task_package,
    is_demo_repository,
)


class DemoModeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        (self.root / "src").mkdir()
        (self.root / "tests").mkdir()
        (self.root / ".codeforge-demo.json").write_text(
            '{"demo_fixture":"codeforge-video-demo","feature":"inventory-low-stock-alert"}',
            encoding="utf-8",
        )
        (self.root / "src" / "inventory.py").write_text(
            "class Inventory:\n"
            "    def __init__(self):\n"
            "        self._stock = {}\n"
            "    def current_stock(self, sku):\n"
            "        return self._stock.get(sku, 0)\n",
            encoding="utf-8",
        )
        (self.root / "tests" / "test_inventory.py").write_text(
            "import unittest\n"
            "class RegressionTests(unittest.TestCase):\n"
            "    def test_inventory(self):\n"
            "        self.assertTrue(True)\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.temporary.cleanup()

    def test_demo_mode_requires_registered_marker_and_returns_one_candidate(self):
        self.assertTrue(is_demo_repository(self.root))
        batch = demo_candidate_batch(self.root)
        self.assertEqual(len(batch["candidates"]), 1)
        self.assertIn("Deterministic local fixture", batch["model"])

    def test_demo_task_package_contains_patch_and_behavioral_tests(self):
        batch = demo_candidate_batch(self.root)
        result = demo_task_package(self.root, batch["candidates"][0])
        package = result["task_package"]
        self.assertEqual(package["schema_version"], "codeforge.task.v1")
        self.assertIn("diff --git a/src/inventory.py b/src/inventory.py", package["reference_patch"])
        self.assertIn("low_stock", package["tests"]["feature_code"])
        self.assertIn("assertEqual", package["tests"]["feature_code"])
