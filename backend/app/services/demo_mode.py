import uuid
from pathlib import Path

from app.services.task_factory import RUNTIME_CONTRACTS, repository_identity


DEMO_MARKER = ".codeforge-demo.json"


def is_demo_repository(repository_path: Path) -> bool:
    marker = Path(repository_path).resolve() / DEMO_MARKER
    if not marker.is_file():
        return False
    try:
        import json

        value = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (
        value.get("demo_fixture") == "codeforge-video-demo"
        and value.get("feature") == "inventory-low-stock-alert"
    )


def demo_candidate(repository_path: Path) -> dict:
    root = Path(repository_path).resolve()
    if not is_demo_repository(root):
        raise ValueError("The repository is not the registered deterministic demo fixture.")

    evidence_path = "src/inventory.py"
    evidence_file = root / evidence_path
    if not evidence_file.is_file():
        raise ValueError("The demo fixture is missing src/inventory.py.")

    return {
        "candidate_id": "feature-1",
        "title": "Add low-stock inventory alerts",
        "problem": "Warehouse staff need a deterministic list of SKUs that need replenishment.",
        "why_here": "Inventory maintains concrete stock quantities and has no low-stock query.",
        "existing_behavior_check": "Inventory has stock setters and current_stock, but no method that identifies low quantities.",
        "evidence": [evidence_path],
        "evidence_details": [
            {
                "path": evidence_path,
                "reason": "The Inventory class stores quantities and already provides stock operations.",
                "symbols": [
                    {"name": "Inventory", "kind": "class", "line": 1, "end_line": 33},
                    {"name": "current_stock", "kind": "function", "line": 32, "end_line": 33},
                ],
            }
        ],
        "expected_implementation_changes": [
            "Add Inventory.low_stock(threshold) returning sorted SKUs whose quantity is below the threshold.",
        ],
        "testability": "Set several quantities and assert low_stock returns the exact sorted SKU list.",
        "acceptance_criteria": [
            "low_stock rejects negative thresholds.",
            "low_stock includes SKUs with quantity below the threshold.",
            "Returned SKU names are sorted.",
            "Existing add, remove, and validation behavior remains unchanged.",
        ],
        "difficulty": "Easy",
        "distinctive_angle": "Adds a genuinely new inventory query with real stock data.",
        "model": "deterministic-local-demo",
    }


def demo_candidate_batch(repository_path: Path) -> dict:
    return {
        "model": "DEMO MODE — Deterministic local fixture, not live AI generation",
        "repository": repository_identity(repository_path),
        "candidates": [demo_candidate(repository_path)],
    }


def demo_task_package(repository_path: Path, candidate: dict) -> dict:
    root = Path(repository_path).resolve()
    if not is_demo_repository(root):
        raise ValueError("The repository is not the registered deterministic demo fixture.")
    if not isinstance(candidate, dict) or candidate.get("candidate_id") != "feature-1":
        raise ValueError("The selected task is not the registered demo feature.")

    identity = repository_identity(root)
    language = identity["language"]
    if language != "python":
        raise ValueError("The deterministic demo fixture requires Python.")

    task_id = str(uuid.uuid4())
    token = task_id.replace("-", "")[:10]
    feature_name = RUNTIME_CONTRACTS["python"]["feature_path"].format(token=token)
    regression_name = RUNTIME_CONTRACTS["python"]["regression_path"].format(token=token)

    reference_patch = (
        "diff --git a/src/inventory.py b/src/inventory.py\n"
        "--- a/src/inventory.py\n"
        "+++ b/src/inventory.py\n"
        "@@ -27,7 +27,17 @@\n"
        "         current = self._stock.get(sku, 0)\n"
        "         if quantity > current:\n"
        "             raise ValueError(\"Cannot remove more stock than exists\")\n"
        "         self.set_stock(sku, current - quantity)\n"
        " \n"
        "     def current_stock(self, sku):\n"
        "         return self._stock.get(sku, 0)\n"
        "+\n"
        "+    def low_stock(self, threshold):\n"
        "+        if not isinstance(threshold, int) or isinstance(threshold, bool):\n"
        "+            raise TypeError(\"Threshold must be an integer\")\n"
        "+        if threshold < 0:\n"
        "+            raise ValueError(\"Threshold cannot be negative\")\n"
        "+        return sorted(\n"
        "+            sku for sku, quantity in self._stock.items()\n"
        "+            if quantity < threshold\n"
        "+        )\n"
    )

    feature_code = (
        "import unittest\n"
        "from inventory import Inventory\n\n"
        "class FeatureTests(unittest.TestCase):\n"
        "    def test_low_stock_returns_sorted_skus(self):\n"
        "        inventory = Inventory()\n"
        "        inventory.set_stock(\"WIDGET\", 2)\n"
        "        inventory.set_stock(\"BOLT\", 5)\n"
        "        inventory.set_stock(\"NUT\", 1)\n"
        "        low_stock = getattr(inventory, \"low_stock\", None)\n"
        "        self.assertTrue(callable(low_stock))\n"
        "        self.assertEqual(low_stock(5), [\"NUT\", \"WIDGET\"])\n"
        "    def test_negative_threshold_is_rejected(self):\n"
        "        inventory = Inventory()\n"
        "        low_stock = getattr(inventory, \"low_stock\", None)\n"
        "        self.assertTrue(callable(low_stock))\n"
        "        with self.assertRaises(ValueError):\n"
        "            low_stock(-1)\n"
    )

    regression_code = (
        "import unittest\n"
        "from inventory import Inventory\n\n"
        "class RegressionTests(unittest.TestCase):\n"
        "    def test_add_and_remove_stock(self):\n"
        "        inventory = Inventory()\n"
        "        inventory.add_stock(\"WIDGET\", 5)\n"
        "        inventory.remove_stock(\"WIDGET\", 2)\n"
        "        self.assertEqual(inventory.current_stock(\"WIDGET\"), 3)\n"
        "    def test_negative_quantity_is_rejected(self):\n"
        "        inventory = Inventory()\n"
        "        with self.assertRaises(ValueError):\n"
        "            inventory.set_stock(\"WIDGET\", -1)\n"
    )

    candidate_details = demo_candidate(root)
    return {
        "task_package": {
            "schema_version": "codeforge.task.v1",
            "task_id": task_id,
            "repository": identity,
            "runtime": {
                "language": "python",
                "project_root": ".",
                "version": "3.12",
                "framework": "pytest",
                "dependencies": ["pytest"],
            },
            "task": {
                "title": candidate_details["title"],
                "summary": "Add a sorted low-stock SKU query to Inventory.",
                "problem_statement": candidate_details["problem"],
                "difficulty": "Easy",
                "requirements": [
                    "Add Inventory.low_stock(threshold).",
                    "Return sorted SKUs with quantities below threshold.",
                    "Reject negative thresholds with ValueError.",
                    "Reject non-integer thresholds with TypeError.",
                ],
                "acceptance_criteria": candidate_details["acceptance_criteria"],
                "evidence": ["src/inventory.py"],
                "evidence_details": candidate_details["evidence_details"],
                "expected_implementation_changes": candidate_details[
                    "expected_implementation_changes"
                ],
                "testability": candidate_details["testability"],
                "existing_behavior_check": candidate_details[
                    "existing_behavior_check"
                ],
                "distinctive_angle": candidate_details["distinctive_angle"],
            },
            "implementation": {
                "patch_file": "reference.patch",
                "affected_files": ["src/inventory.py"],
            },
            "tests": {
                "feature_files": [feature_name],
                "regression_files": [regression_name],
                "feature_code": feature_code,
                "regression_code": regression_code,
                "commands": RUNTIME_CONTRACTS["python"]["commands"],
            },
            "reference_patch": reference_patch,
            "model": "DEMO MODE — Deterministic local fixture, not live AI generation",
        },
        "repository": identity,
    }
