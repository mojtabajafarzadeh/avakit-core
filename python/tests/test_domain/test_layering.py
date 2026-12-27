"""Architecture guard: dependency direction of the host layers (docs/architecture.md §3).

- presentation may depend on application and domain (and FastAPI/Pydantic), never directly on
  infrastructure.
- domain must not import FastAPI, SQLite or other IO/infrastructure modules.
"""
import ast
from pathlib import Path

HOST_ROOT = Path(__file__).resolve().parents[2] / "avakit"


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                found.append(a.name)
        elif isinstance(node, ast.ImportFrom):
            # relative imports: level 1 = sibling package, 2 = avakit.<pkg>, 3 = avakit.<mod>
            mod = node.module or ""
            if node.level == 0:
                found.append(mod)
            elif node.level == 1:
                found.append(f"avakit.{path.parent.name}.{mod}" if mod else f"avakit.{path.parent.name}")
            elif node.level == 2:
                found.append(f"avakit.{mod}")
            else:
                found.append(f"avakit.{mod}" if mod else "avakit")
    return found


def test_presentation_does_not_import_infrastructure():
    offenders = []
    for p in (HOST_ROOT / "presentation").rglob("*.py"):
        for imp in _imports(p):
            if imp.startswith("avakit.infrastructure") or ".infrastructure" in imp:
                offenders.append((str(p.relative_to(HOST_ROOT)), imp))
    assert offenders == [], offenders


def test_domain_is_pure():
    forbidden = ("fastapi", "starlette", "uvicorn", "sqlite3", "httpx", "avakit.infrastructure",
                  "avakit.presentation", "avakit.application")
    offenders = []
    for p in (HOST_ROOT / "domain").rglob("*.py"):
        for imp in _imports(p):
            if any(imp == f or imp.startswith(f + ".") for f in forbidden):
                offenders.append((str(p.relative_to(HOST_ROOT)), imp))
    assert offenders == [], offenders


def _docstring_lines(tree: ast.AST) -> set[int]:
    lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                start = body[0].lineno
                end = body[0].end_lineno or start
                lines.update(range(start, end + 1))
    return lines


def test_no_hardcoded_engine_names_in_host():
    """AGENTS.md rule 7 / architecture §3: the host must not special-case engine ids."""
    names = ("tinyasr", "pokka", "dpdfnet", "bina")
    offenders = []
    for p in HOST_ROOT.rglob("*.py"):
        text = p.read_text(encoding="utf-8")
        tree = ast.parse(text)
        doc_lines = _docstring_lines(tree)
        for i, line in enumerate(text.splitlines(), 1):
            if i in doc_lines:
                continue
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            for n in names:
                if f'"{n}"' in line or f"'{n}'" in line:
                    offenders.append((str(p.relative_to(HOST_ROOT)), i, n, stripped[:100]))
    assert offenders == [], offenders
