import ast
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PRODUCTION_PACKAGES = ("api", "analyzer", "claimclarity_lake", "claimclarity_sim", "bench", "jobs")
TRACKED_PACKAGES = ("api", "analyzer", "claimclarity_lake", "jobs")
LOCAL_ONLY_PACKAGES = ("claimclarity_sim", "bench", "demo")


def _production_modules(packages=PRODUCTION_PACKAGES):
    for package in packages:
        for path in sorted((REPO / package).rglob("*.py")):
            relative = path.relative_to(REPO)
            if "tests" in relative.parts or path.name.startswith("test_"):
                continue
            yield relative, ast.parse(path.read_text())


def _imported_modules(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.module


def test_production_python_never_imports_the_demo():
    offenders = sorted(f"{path}: {module}" for path, tree in _production_modules() for module in _imported_modules(tree)
                       if module == "demo" or module.startswith("demo."))
    assert not offenders, "production imports demo/: " + "; ".join(offenders)


def test_tracked_python_never_imports_local_only_packages():
    offenders = sorted(f"{path}: {module}" for path, tree in _production_modules(TRACKED_PACKAGES)
                       for module in _imported_modules(tree) if module.split(".")[0] in LOCAL_ONLY_PACKAGES)
    assert not offenders, "tracked code imports a local-only package: " + "; ".join(offenders)
