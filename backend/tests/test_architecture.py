"""Section 19: the core imports no adapter, framework or third-party library."""
import ast
import sys
from pathlib import Path

CORE = Path(__file__).resolve().parents[1] / "core"
# Standard library modules that would still let the core do I/O it must delegate to adapters.
BANNED_STDLIB = {"sqlite3", "urllib", "http", "socket", "ssl", "subprocess", "importlib", "smtplib", "ftplib"}


def _imports(path: Path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                package = ["backend", *path.relative_to(CORE.parent).parts[:-1]]
                base = package[: len(package) - node.level + 1]
                module = ".".join([*base, node.module] if node.module else base)
            else:
                module = node.module or ""
            for alias in node.names:
                yield node.lineno, f"{module}.{alias.name}"
        elif isinstance(node, ast.Call) and getattr(node.func, "id", "") == "__import__":
            yield node.lineno, "__import__"


def _allowed(name: str) -> bool:
    if name == "backend.core" or name.startswith("backend.core."):
        return True
    root = name.split(".")[0]
    return root in sys.stdlib_module_names and root not in BANNED_STDLIB


def test_core_has_files():
    assert list(CORE.rglob("*.py"))


def test_core_imports_only_stdlib_and_itself():
    violations = [
        f"{path.relative_to(CORE.parent)}:{line} imports {name}"
        for path in CORE.rglob("*.py")
        for line, name in _imports(path)
        if not _allowed(name)
    ]
    assert not violations, "core boundary violated:\n" + "\n".join(violations)
