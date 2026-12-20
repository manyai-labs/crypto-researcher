"""Static architectural invariants: Decimal-only financial math AST check & inline JS syntax validation."""

from __future__ import annotations

import ast
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_SCRIPT_RE = re.compile(r"<script(?:\s[^>]*)?>(.*?)</script>", re.DOTALL | re.IGNORECASE)

# Modules where financial/slippage/scoring/probability arithmetic MUST use decimal.Decimal (never float()).
_DECIMAL_STRICT_PATHS: tuple[Path, ...] = (
    Path("src/crux/dashboard/analytics.py"),
    Path("src/crux/ledger/scoring.py"),
    Path("src/crux/ledger/oracle_templates.py"),
    Path("src/crux/verifiers/lvr_lp_audit.py"),
)


def _find_float_calls(py_path: Path) -> list[tuple[int, str]]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "float":
            hits.append((node.lineno, ast.unparse(node)))
    return hits


def test_decimal_strict_financial_modules_forbid_float_casts() -> None:
    """Fail CI immediately if `float(...)` is introduced into Decimal-strict financial/scoring modules."""
    targets = list(_DECIMAL_STRICT_PATHS)
    opp_dir = Path("src/crux/opportunities")
    if opp_dir.exists():
        targets.extend(sorted(p for p in opp_dir.glob("*.py") if p.name != "__init__.py"))
    arena_dir = Path("src/crux/arena")
    if arena_dir.exists():
        targets.extend(sorted(p for p in arena_dir.glob("*.py") if p.name != "__init__.py"))

    violations: list[str] = []
    for path in targets:
        if not path.exists():
            continue
        for lineno, expr in _find_float_calls(path):
            violations.append(f"{path}:{lineno} uses `{expr}` (use Decimal instead)")

    assert not violations, "Decimal-only financial math invariant violated:\n" + "\n".join(violations)


def test_dashboard_inline_js_passes_node_syntax_check(tmp_path: Path) -> None:
    """Extract inline <script> from dashboard index.html and verify syntax via `node --check`."""
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not installed in PATH")

    html_path = Path("src/crux/dashboard/static/index.html")
    html_text = html_path.read_text(encoding="utf-8")
    scripts = _SCRIPT_RE.findall(html_text)
    assert len(scripts) >= 1, "Expected inline <script> block in dashboard index.html"

    for idx, js_src in enumerate(scripts):
        js_file = tmp_path / f"dashboard_inline_{idx}.js"
        js_file.write_text(js_src, encoding="utf-8")
        proc = subprocess.run(
            [node_bin, "--check", str(js_file)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert proc.returncode == 0, f"Inline JS syntax error in index.html script #{idx}:\n{proc.stderr}"


def test_vps_scripts_lf_syntax_and_multisite_compose_guard() -> None:
    """Verify VPS bash scripts stay pure LF (valid syntax) and prod compose keeps Caddy isolated."""
    vps_dir = Path("scripts/vps")
    scripts = sorted(vps_dir.glob("*.sh"))
    assert len(scripts) >= 3, f"Expected backup, health_monitor, and deploy scripts in {vps_dir}"

    bash_bin = shutil.which("bash")
    bash_usable = False
    if bash_bin:
        probe = subprocess.run([bash_bin, "--version"], capture_output=True, text=True, timeout=10)
        bash_usable = probe.returncode == 0

    for script in scripts:
        raw = script.read_bytes()
        assert b"\r\n" not in raw, f"{script} contains CRLF line endings; must be pure LF for Linux VPS"
        if bash_bin and bash_usable:
            proc = subprocess.run([bash_bin, "-n", str(script)], capture_output=True, text=True, timeout=15)
            assert proc.returncode == 0, f"Bash syntax error in {script}:\n{proc.stderr}"

    compose_text = Path("docker/docker-compose.prod.yml").read_text(encoding="utf-8")
    assert 'profiles: ["standalone-https"]' in compose_text
    assert 'profiles: ["https"]' not in compose_text
