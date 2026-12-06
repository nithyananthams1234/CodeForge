import tempfile
import unittest
from pathlib import Path

from app.services.language_support import (
    detect_project_language,
    find_project_root,
)


class LanguageSupportTests(unittest.TestCase):
    def test_detects_agreed_runtime_matrix_from_project_markers(self):
        project_files = {
            "python": ("pyproject.toml", "[project]\nname='fixture'\n"),
            "node": ("package.json", '{"name":"fixture"}'),
            "java": ("pom.xml", "<project/>"),
            "c": ("main.c", "int main(void) { return 0; }\n"),
            "cpp": ("main.cpp", "int main() { return 0; }\n"),
            "csharp": ("app.csproj", "<Project/>"),
            "go": ("go.mod", "module fixture\n"),
            "rust": ("Cargo.toml", "[package]\nname='fixture'\n"),
            "php": ("composer.json", '{"name":"fixture/app"}'),
            "ruby": ("Gemfile", "source 'https://rubygems.org'\n"),
            "kotlin": ("main.kt", "fun main() {}\n"),
        }

        with tempfile.TemporaryDirectory() as directory:
            for language, (filename, contents) in project_files.items():
                project = Path(directory) / language
                project.mkdir()
                (project / filename).write_text(contents, encoding="utf-8")
                with self.subTest(language=language):
                    self.assertEqual(detect_project_language(project), language)

    def test_finds_nested_project_without_descending_into_build_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            generated = root / "build"
            nested = root / "sample"
            generated.mkdir()
            nested.mkdir()
            (generated / "ignored.py").write_text("pass\n", encoding="utf-8")
            (nested / "go.mod").write_text("module sample\n", encoding="utf-8")

            self.assertEqual(find_project_root(root), nested)


if __name__ == "__main__":
    unittest.main()
