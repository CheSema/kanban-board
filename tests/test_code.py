"""Checks of the code itself: nothing is imported without use."""
import ast
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def unused_imports(source: str) -> list:
    """The names that a module imports and never uses."""
    tree = ast.parse(source)
    imported = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                imported[(a.asname or a.name).split(".")[0]] = node.lineno
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                imported[a.asname or a.name] = node.lineno
    used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    return sorted(name for name in imported if name not in used)


class CodeTest(unittest.TestCase):
    def test_the_check_finds_an_unused_import(self):
        self.assertEqual(unused_imports("import os\nimport re\nfrom a import b, c\nre.compile(c)\n"), ["b", "os"])

    def test_no_module_imports_a_name_it_does_not_use(self):
        files = sorted([*REPO.glob("kanban/*.py"), *REPO.glob("install/*.py"), REPO / "board"])
        self.assertGreater(len(files), 30)
        found = {str(p.relative_to(REPO)): names for p in files if (names := unused_imports(p.read_text(encoding="utf-8")))}
        self.assertEqual(found, {})


if __name__ == "__main__":
    unittest.main()
