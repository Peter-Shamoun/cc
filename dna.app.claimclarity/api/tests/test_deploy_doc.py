import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]
DOC = (ROOT / "docs" / "frontend" / "deploy.md").read_text()


def _env_vars_read_by_api() -> set[str]:
    found: set[str] = set()
    for f in (ROOT / "api").rglob("*.py"):
        if "tests" in f.parts:
            continue
        found |= set(re.findall(r"[\"'](CLAIMCLARITY_[A-Z0-9_]*[A-Z0-9])[\"']", f.read_text()))
    return found


def test_every_api_env_var_is_in_the_deploy_checklist():
    names = _env_vars_read_by_api()
    assert {"CLAIMCLARITY_API_ANALYZER_MODEL", "CLAIMCLARITY_API_ALLOW_PAID_API"} <= names
    missing = sorted(n for n in names if f"`{n}`" not in DOC)
    assert missing == [], f"add these to docs/frontend/deploy.md §8: {missing}"
