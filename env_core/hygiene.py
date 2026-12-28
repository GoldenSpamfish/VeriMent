"""Codebase Hygiene, Anti-Bloat, Personal-Path & Skill-Sync Auditor (`env_core.hygiene`).

Runs 5 automated repo-quality gates (`run_hygiene_audit(repo_root)` / `env-hygiene`):
  1. Hardcoded personal paths & private project name leaks in Veriment core
     (`env_core/`, `solvers/`, `cad_adapters/`, `emulation/`, `inventory_core/`).
  2. Bundled HTML/JS size budgets (`review_app.html` / `workbench.html` + inlined assets < 1 MiB)
     and zero external `<script src=` tags in MCP App templates.
  3. Canonical skill & rule parity (`plugin/skills/` == `.claude/skills/`).
  4. HTML UI template inventory (line counts, byte sizes, Python code references, orphan detection).
  5. Python AST syntax & unclosed `np.load` / temp-file leak pattern audit across `env_core/` & `solvers/`.
"""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple


BUNDLE_BUDGET_BYTES = 1_048_576  # 1 MiB

CORE_SCAN_DIRS: Tuple[str, ...] = (
    "env_core",
    "solvers",
    "cad_adapters",
    "emulation",
    "inventory_core",
    "workflows",
    "scripts",
    "plugin",
)

AST_SCAN_DIRS: Tuple[str, ...] = (
    "env_core",
    "solvers",
    "cad_adapters",
    "emulation",
    "inventory_core",
    "scripts",
    "workflows",
)

EXCLUDED_DIR_NAMES = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    "docs",
    "tests",
    "examples",
    "reports",
    "dist",
    "build",
}

EXCLUDED_FILENAMES = {
    "PROMOTION_QUEUE.md",
    "CHANGELOG.md",
}

# Patterns constructed without embedding raw trigger substrings directly in ways that break self-scan;
# hygiene.py itself is also skipped during the leak scan.
_LEAK_PATTERNS: Tuple[Tuple[str, re.Pattern[str], str], ...] = (
    (
        "windows_user_path",
        re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+(?!(?:foo|bar|user|username|example)\b)[A-Za-z0-9._-]+", re.IGNORECASE),
        "FAIL",
    ),
    (
        "windows_engineering_path",
        re.compile(r"[A-Za-z]:[\\/]+Engineering[\\/]+[A-Za-z0-9._-]+", re.IGNORECASE),
        "FAIL",
    ),
    (
        "macos_user_path",
        re.compile(r"(?<![A-Za-z0-9_:])/Users/(?!(?:foo|bar|user|username|example)\b|<)[A-Za-z0-9._-]+/", re.IGNORECASE),
        "FAIL",
    ),
    (
        "linux_home_path",
        re.compile(r"(?<![A-Za-z0-9_:])/home/(?!(?:foo|bar|user|username|example)\b|<)[A-Za-z0-9._-]+/", re.IGNORECASE),
        "FAIL",
    ),
    ("private_project_quadrinator", re.compile(r"Quadrinator", re.IGNORECASE), "FAIL"),
    ("private_project_squidrov", re.compile(r"SquidROV", re.IGNORECASE), "FAIL"),
)

_RETIRED_UI_TOKENS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("retired_dark_orange_hex", re.compile(r"#d95a11", re.IGNORECASE)),
    ("retired_dark_orange_chrome", re.compile(r"dark-orange\s+(?:outer\s+)?chrome", re.IGNORECASE)),
    ("retired_4tab_workbench", re.compile(r"4-tab\s+workbench", re.IGNORECASE)),
)

_SHOWCASE_ASSET_ALLOW_RE = re.compile(r"/docs_assets/[a-zA-Z0-9_.-]+\.(?:png|jpg|webp|svg)", re.IGNORECASE)
_SCRIPT_SRC_RE = re.compile(r"<script\b[^>]*\bsrc\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
_EXTERNAL_URL_RE = re.compile(r"^(?:https?:)?//", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Check 1: Personal Paths & Private Project Leaks
# ---------------------------------------------------------------------------

def _check_personal_path_leaks(repo_root: Path) -> Dict[str, Any]:
    findings: List[Dict[str, Any]] = []
    scanned_files = 0

    for rel_dir in CORE_SCAN_DIRS:
        base = repo_root / rel_dir
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file():
                continue
            if any(part in EXCLUDED_DIR_NAMES for part in p.relative_to(repo_root).parts):
                continue
            if p.name in EXCLUDED_FILENAMES:
                continue
            # Skip hygiene.py itself (contains the leak regex patterns)
            if p.relative_to(repo_root).as_posix() == "env_core/hygiene.py":
                continue
            if p.suffix.lower() not in (".py", ".html", ".js", ".css", ".yaml", ".yml", ".json", ".md", ".txt"):
                continue

            scanned_files += 1
            try:
                text = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue

            rel_posix = p.relative_to(repo_root).as_posix()
            for lineno, line in enumerate(text.splitlines(), start=1):
                for pat_name, rx, default_sev in _LEAK_PATTERNS:
                    if not rx.search(line):
                        continue
                    # Downgrade public bundled docs_assets showcase filenames inside onboarding tour to WARN
                    sev = default_sev
                    if (
                        pat_name == "private_project_quadrinator"
                        and rel_posix == "env_core/user_profile.py"
                        and (_SHOWCASE_ASSET_ALLOW_RE.search(line) or '"id":' in line or '"project_id":' in line)
                    ):
                        sev = "WARN"
                    findings.append(
                        {
                            "file": rel_posix,
                            "line": lineno,
                            "pattern": pat_name,
                            "severity": sev,
                            "snippet": line.strip()[:120],
                        }
                    )

    fail_cnt = sum(1 for f in findings if f["severity"] == "FAIL")
    warn_cnt = sum(1 for f in findings if f["severity"] == "WARN")
    status = "FAIL" if fail_cnt > 0 else ("WARN" if warn_cnt > 0 else "PASS")
    return {
        "id": "personal_path_leaks",
        "label": "Personal paths & private project leaks",
        "status": status,
        "scanned_files": scanned_files,
        "fail_count": fail_cnt,
        "warn_count": warn_cnt,
        "findings": findings,
    }


# ---------------------------------------------------------------------------
# Check 2: Bundled HTML/JS Size Budgets & Zero External <script src=>
# ---------------------------------------------------------------------------

def _check_html_js_budgets(repo_root: Path) -> Dict[str, Any]:
    findings: List[Dict[str, Any]] = []
    bundles: List[Dict[str, Any]] = []

    env_dir = repo_root / "env_core"
    assets_dir = env_dir / "assets"
    sdk_bytes = (assets_dir / "ext_apps_with_deps.js").stat().st_size if (assets_dir / "ext_apps_with_deps.js").is_file() else 0
    three_bytes = (assets_dir / "three_viewer.min.js").stat().st_size if (assets_dir / "three_viewer.min.js").is_file() else 0

    for tpl_name, is_mcp_app in (("workbench.html", True), ("review_app.html", True), ("setup_ui.html", False)):
        tpl_path = env_dir / tpl_name
        if not tpl_path.is_file():
            continue
        txt = tpl_path.read_text(encoding="utf-8", errors="ignore")
        raw_bytes = len(txt.encode("utf-8"))
        total_bytes = raw_bytes
        if "<!--__VERIMENT_EXT_APPS_SDK__-->" in txt:
            total_bytes += sdk_bytes
        if "<!--__VERIMENT_3D_VIEWER__-->" in txt:
            total_bytes += three_bytes

        within_budget = total_bytes < BUNDLE_BUDGET_BYTES
        bundles.append(
            {
                "template": f"env_core/{tpl_name}",
                "raw_bytes": raw_bytes,
                "bundled_bytes": total_bytes,
                "budget_bytes": BUNDLE_BUDGET_BYTES,
                "within_budget": within_budget,
            }
        )
        if not within_budget:
            findings.append(
                {
                    "file": f"env_core/{tpl_name}",
                    "severity": "FAIL",
                    "code": "BUNDLE_SIZE_EXCEEDED",
                    "message": f"Bundled size {total_bytes:,} bytes exceeds 1 MiB budget ({BUNDLE_BUDGET_BYTES:,} bytes).",
                }
            )

        for m in _SCRIPT_SRC_RE.finditer(txt):
            src_val = m.group(1).strip()
            if _EXTERNAL_URL_RE.match(src_val):
                findings.append(
                    {
                        "file": f"env_core/{tpl_name}",
                        "severity": "FAIL",
                        "code": "EXTERNAL_SCRIPT_SRC",
                        "message": f"External <script src=\"{src_val}\"> prohibited in bundled UI template.",
                    }
                )
            elif is_mcp_app:
                findings.append(
                    {
                        "file": f"env_core/{tpl_name}",
                        "severity": "FAIL",
                        "code": "MCP_APP_SCRIPT_SRC",
                        "message": f"MCP App template must inline scripts (found <script src=\"{src_val}\">).",
                    }
                )

    status = "FAIL" if any(f["severity"] == "FAIL" for f in findings) else ("WARN" if findings else "PASS")
    return {
        "id": "bundled_html_js_budgets",
        "label": "Bundled HTML/JS size & external-script audit",
        "status": status,
        "bundles": bundles,
        "findings": findings,
    }


# ---------------------------------------------------------------------------
# Check 3: Skill & Rule Parity (`plugin/skills/` == `.claude/skills/`)
# ---------------------------------------------------------------------------

def _skill_files_map(root: Path) -> Dict[str, bytes]:
    if not root.is_dir():
        return {}
    out: Dict[str, bytes] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            out[p.relative_to(root).as_posix()] = p.read_bytes()
    return out


def _check_skill_and_rule_parity(repo_root: Path) -> Dict[str, Any]:
    diffs: List[str] = []
    # Prefer scripts/sync_skills.check_sync when auditing the canonical Veriment repo itself
    canonical_repo = Path(__file__).resolve().parent.parent
    if repo_root.resolve() == canonical_repo.resolve() and (repo_root / "scripts" / "sync_skills.py").is_file():
        try:
            import importlib.util

            spec = importlib.util.spec_from_file_location("_veriment_sync_skills", repo_root / "scripts" / "sync_skills.py")
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                diffs = list(mod.check_sync())
        except Exception:
            diffs = []
    else:
        src = _skill_files_map(repo_root / "plugin" / "skills")
        dst = _skill_files_map(repo_root / ".claude" / "skills")
        for rel in sorted(set(src) | set(dst)):
            if rel not in src:
                diffs.append(f"EXTRA in .claude/skills: {rel}")
            elif rel not in dst:
                diffs.append(f"MISSING in .claude/skills: {rel}")
            elif src[rel] != dst[rel]:
                diffs.append(f"DRIFTED: {rel}")

    rule_warnings: List[str] = []
    plugin_agents = repo_root / "plugin" / "rules" / "AGENTS.md"
    root_agents = repo_root / "AGENTS.md"
    if (repo_root / "plugin").is_dir() and root_agents.is_file():
        if not plugin_agents.is_file():
            rule_warnings.append("Missing plugin/rules/AGENTS.md")
        elif plugin_agents.read_bytes() != root_agents.read_bytes():
            diffs.append("DRIFTED: plugin/rules/AGENTS.md != AGENTS.md")
    if (repo_root / "skills").is_dir():
        rule_warnings.append("Legacy top-level skills/ directory should stay removed")

    # Version parity across pyproject.toml & plugin/plugin.json when both exist
    pyproject_p = repo_root / "pyproject.toml"
    plugin_json_p = repo_root / "plugin" / "plugin.json"
    if pyproject_p.is_file() and plugin_json_p.is_file():
        try:
            m_ver = re.search(r'^\s*version\s*=\s*"([^"]+)"', pyproject_p.read_text(encoding="utf-8"), flags=re.M)
            p_ver = json.loads(plugin_json_p.read_text(encoding="utf-8")).get("version")
            if m_ver and p_ver and m_ver.group(1) != p_ver:
                diffs.append(f"VERSION DRIFT: pyproject.toml ({m_ver.group(1)}) != plugin/plugin.json ({p_ver})")
        except Exception:
            pass

    # Retired UI token guard across canonical AI rule/skill files
    ui_audit_files = [
        repo_root / "AGENTS.md",
        repo_root / "CLAUDE.md",
        repo_root / "plugin" / "rules" / "AGENTS.md",
        repo_root / "plugin" / "plugin.json",
    ]
    if (repo_root / "plugin" / "skills").is_dir():
        ui_audit_files.extend(sorted((repo_root / "plugin" / "skills").rglob("SKILL.md")))
    for uf in ui_audit_files:
        if not uf.is_file():
            continue
        utxt = uf.read_text(encoding="utf-8", errors="ignore")
        urel = uf.relative_to(repo_root).as_posix()
        for tok_name, rx in _RETIRED_UI_TOKENS:
            if rx.search(utxt):
                diffs.append(f"RETIRED UI TOKEN [{tok_name}] in {urel}")

    status = "FAIL" if diffs else ("WARN" if rule_warnings else "PASS")
    return {
        "id": "skill_rule_parity",
        "label": "Skill & rule parity (plugin/skills == .claude/skills)",
        "status": status,
        "diffs": diffs,
        "rule_warnings": rule_warnings,
    }


# ---------------------------------------------------------------------------
# Check 4: HTML Template Inventory & Reference Audit
# ---------------------------------------------------------------------------

def _check_html_template_inventory(repo_root: Path) -> Dict[str, Any]:
    html_dirs = ("env_core", "inventory_core", "templates", "cad_adapters", "solvers")
    html_files: List[Path] = []
    for d in html_dirs:
        base = repo_root / d
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*.html")):
            if any(part in EXCLUDED_DIR_NAMES for part in p.relative_to(repo_root).parts):
                continue
            html_files.append(p)

    # Read all core Python files + canonical skill markdown once to check references by basename
    py_texts: List[Tuple[str, str]] = []
    for d in CORE_SCAN_DIRS:
        base = repo_root / d
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*.py")):
            if any(part in EXCLUDED_DIR_NAMES for part in p.relative_to(repo_root).parts):
                continue
            if p.relative_to(repo_root).as_posix() == "env_core/hygiene.py":
                continue
            try:
                py_texts.append((p.relative_to(repo_root).as_posix(), p.read_text(encoding="utf-8", errors="ignore")))
            except OSError:
                continue

    skill_texts: List[Tuple[str, str]] = []
    skills_dir = repo_root / "plugin" / "skills"
    if skills_dir.is_dir():
        for p in sorted(skills_dir.rglob("*.md")):
            try:
                skill_texts.append((p.relative_to(repo_root).as_posix(), p.read_text(encoding="utf-8", errors="ignore")))
            except OSError:
                continue

    inventory: List[Dict[str, Any]] = []
    orphans: List[str] = []
    name_counts: Dict[str, int] = {}

    for hp in html_files:
        rel = hp.relative_to(repo_root).as_posix()
        txt = hp.read_text(encoding="utf-8", errors="ignore")
        line_count = txt.count("\n") + (1 if txt and not txt.endswith("\n") else 0)
        byte_size = len(txt.encode("utf-8"))
        py_refs = [py_rel for py_rel, py_txt in py_texts if hp.name in py_txt]
        skill_refs = [sk_rel for sk_rel, sk_txt in skill_texts if hp.name in sk_txt]
        all_refs = py_refs + skill_refs
        name_counts[hp.name] = name_counts.get(hp.name, 0) + 1
        inventory.append(
            {
                "path": rel,
                "name": hp.name,
                "lines": line_count,
                "bytes": byte_size,
                "referenced": bool(all_refs),
                "referenced_by_python": bool(py_refs),
                "referenced_by": all_refs[:6],
            }
        )
        if not all_refs:
            orphans.append(rel)

    duplicates = [nm for nm, cnt in name_counts.items() if cnt > 1]
    status = "WARN" if (orphans or duplicates) else "PASS"
    return {
        "id": "html_template_inventory",
        "label": "HTML UI template inventory & orphan audit",
        "status": status,
        "count": len(inventory),
        "orphans": orphans,
        "duplicate_names": duplicates,
        "templates": inventory,
    }


# ---------------------------------------------------------------------------
# Check 5: Python Syntax, Unclosed `np.load`, & Temp-File Leak AST Audit
# ---------------------------------------------------------------------------

def _is_np_load_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    fn = node.func
    if isinstance(fn, ast.Attribute) and fn.attr == "load":
        if isinstance(fn.value, ast.Name) and fn.value.id in ("np", "numpy"):
            return True
    return False


def _is_leaking_tempfile_call(node: ast.AST) -> Optional[str]:
    if not isinstance(node, ast.Call):
        return None
    fn = node.func
    attr = ""
    if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) and fn.value.id == "tempfile":
        attr = fn.attr
    elif isinstance(fn, ast.Name) and fn.id in ("mkstemp", "mkdtemp", "NamedTemporaryFile"):
        attr = fn.id
    if attr in ("mkstemp", "mkdtemp"):
        return f"tempfile.{attr}"
    if attr == "NamedTemporaryFile":
        for kw in node.keywords:
            if kw.arg == "delete" and isinstance(kw.value, ast.Constant) and kw.value.value is False:
                return "tempfile.NamedTemporaryFile(delete=False)"
    return None


def _function_has_cleanup(func_node: ast.AST, target_var: Optional[str] = None) -> bool:
    for n in ast.walk(func_node):
        if isinstance(n, ast.Attribute) and n.attr in ("close", "unlink", "remove", "rmtree"):
            if target_var is None or (isinstance(n.value, ast.Name) and n.value.id == target_var):
                return True
            if n.attr in ("unlink", "remove", "rmtree"):
                return True
        if isinstance(n, ast.Name) and n.id in ("rmtree", "unlink", "remove"):
            return True
    return False


def _audit_ast_resource_leaks(tree: ast.AST, rel_path: str) -> List[Dict[str, Any]]:
    findings: List[Dict[str, Any]] = []

    # Collect every Call node directly managed by a `with` statement
    with_managed_calls: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if isinstance(item.context_expr, ast.Call):
                    with_managed_calls.add(id(item.context_expr))

    # Map every node to its enclosing function (or module)
    parent_func: Dict[int, ast.AST] = {}
    def _tag_scope(node: ast.AST, scope: ast.AST) -> None:
        parent_func[id(node)] = scope
        next_scope = node if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else scope
        for child in ast.iter_child_nodes(node):
            _tag_scope(child, next_scope)

    _tag_scope(tree, tree)

    # Track assigned variable name for `x = np.load(...)`
    assigned_var: Dict[int, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            assigned_var[id(node.value)] = node.targets[0].id
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            assigned_var[id(node.value)] = node.target.id

    for node in ast.walk(tree):
        if _is_np_load_call(node) and id(node) not in with_managed_calls:
            scope = parent_func.get(id(node), tree)
            var = assigned_var.get(id(node))
            # Allow if explicit `var.close()` exists in the same function scope
            closed = False
            if var:
                for sub in ast.walk(scope):
                    if (
                        isinstance(sub, ast.Call)
                        and isinstance(sub.func, ast.Attribute)
                        and sub.func.attr == "close"
                        and isinstance(sub.func.value, ast.Name)
                        and sub.func.value.id == var
                    ):
                        closed = True
                        break
            if not closed:
                findings.append(
                    {
                        "file": rel_path,
                        "line": getattr(node, "lineno", 0),
                        "severity": "WARN",
                        "code": "UNCLOSED_NP_LOAD",
                        "message": "np.load() called outside a `with` context manager (risks Windows file-handle leak on .npz).",
                    }
                )
            continue

        tf_kind = _is_leaking_tempfile_call(node)
        if tf_kind is not None:
            scope = parent_func.get(id(node), tree)
            if not _function_has_cleanup(scope):
                findings.append(
                    {
                        "file": rel_path,
                        "line": getattr(node, "lineno", 0),
                        "severity": "WARN",
                        "code": "TEMPFILE_LEAK_RISK",
                        "message": f"{tf_kind} used without visible cleanup (unlink/remove/rmtree) in enclosing scope.",
                    }
                )

    return findings


def _check_python_syntax_and_leaks(repo_root: Path) -> Dict[str, Any]:
    syntax_errors: List[Dict[str, Any]] = []
    resource_findings: List[Dict[str, Any]] = []
    checked_files = 0

    for rel_dir in AST_SCAN_DIRS:
        base = repo_root / rel_dir
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*.py")):
            if any(part in EXCLUDED_DIR_NAMES for part in p.relative_to(repo_root).parts):
                continue
            rel = p.relative_to(repo_root).as_posix()
            checked_files += 1
            try:
                src = p.read_text(encoding="utf-8")
                if rel.startswith("workflows/"):
                    tree = compile(src, rel, "exec", flags=ast.PyCF_ONLY_AST | ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
                else:
                    tree = ast.parse(src, filename=rel)
            except SyntaxError as exc:
                syntax_errors.append(
                    {
                        "file": rel,
                        "line": exc.lineno or 0,
                        "severity": "FAIL",
                        "code": "SYNTAX_ERROR",
                        "message": f"SyntaxError: {exc.msg}",
                    }
                )
                continue
            except OSError:
                continue

            if rel != "env_core/hygiene.py":
                resource_findings.extend(_audit_ast_resource_leaks(tree, rel))

    status = "FAIL" if syntax_errors else ("WARN" if resource_findings else "PASS")
    return {
        "id": "python_syntax_and_leaks",
        "label": "Python syntax & np.load/tempfile leak audit",
        "status": status,
        "checked_files": checked_files,
        "syntax_errors": syntax_errors,
        "resource_findings": resource_findings,
    }


# ---------------------------------------------------------------------------
# Unified Audit Entrypoint (`run_hygiene_audit`) & CLI (`env-hygiene`)
# ---------------------------------------------------------------------------

def run_hygiene_audit(repo_root: Optional[str | Path] = None) -> Dict[str, Any]:
    """Run all 5 Veriment codebase hygiene checks and return a structured audit report."""
    root = Path(repo_root).expanduser().resolve() if repo_root is not None else Path(__file__).resolve().parent.parent

    checks = [
        _check_personal_path_leaks(root),
        _check_html_js_budgets(root),
        _check_skill_and_rule_parity(root),
        _check_html_template_inventory(root),
        _check_python_syntax_and_leaks(root),
    ]
    by_id = {c["id"]: c for c in checks}
    fail_checks = [c["id"] for c in checks if c["status"] == "FAIL"]
    warn_checks = [c["id"] for c in checks if c["status"] == "WARN"]
    overall = "FAIL" if fail_checks else ("WARN" if warn_checks else "PASS")

    return {
        "repo_root": str(root),
        "status": overall,
        "passed": overall != "FAIL",
        "fail_checks": fail_checks,
        "warn_checks": warn_checks,
        "checks": checks,
        "checks_by_id": by_id,
    }


def _print_hygiene_report(report: Dict[str, Any]) -> None:
    print(f"\n=== Veriment Codebase Hygiene Audit ({report['repo_root']}) ===")
    print(f"  Overall: {report['status']}  (FAIL={len(report['fail_checks'])}, WARN={len(report['warn_checks'])})")
    print("  " + "-" * 86)
    for chk in report["checks"]:
        print(f"  [{chk['status']:4s}] {chk['label']}")
        if chk["id"] == "personal_path_leaks":
            ordered = sorted(chk["findings"], key=lambda x: (0 if x["severity"] == "FAIL" else 1, x["file"], x["line"]))
            for f in ordered[:12]:
                print(f"         - ({f['severity']}) {f['file']}:{f['line']} [{f['pattern']}] {f['snippet']}")
        elif chk["id"] == "bundled_html_js_budgets":
            for b in chk["bundles"]:
                print(f"         - {b['template']}: {b['bundled_bytes']:,} / {b['budget_bytes']:,} B")
            for f in chk["findings"]:
                print(f"         - ({f['severity']}) {f['file']}: {f['message']}")
        elif chk["id"] == "skill_rule_parity":
            for d in chk["diffs"][:10]:
                print(f"         - {d}")
            for w in chk["rule_warnings"]:
                print(f"         - (WARN) {w}")
        elif chk["id"] == "html_template_inventory":
            for t in chk["templates"]:
                ref_s = f"refs={len(t['referenced_by'])}" if t["referenced"] else "ORPHAN"
                print(f"         - {t['path']:48s} | {t['lines']:4d} lines | {t['bytes']:7,d} B | {ref_s}")
        elif chk["id"] == "python_syntax_and_leaks":
            for e in chk["syntax_errors"]:
                print(f"         - (FAIL) {e['file']}:{e['line']} {e['message']}")
            for r in chk["resource_findings"][:12]:
                print(f"         - ({r['severity']}) {r['file']}:{r['line']} [{r['code']}] {r['message']}")
    print("  " + "-" * 86 + "\n")


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="env-hygiene",
        description="Audit Veriment repo for personal path leaks, bundle bloat, skill drift, HTML orphans, and AST leaks.",
    )
    ap.add_argument("--repo", default=None, help="Repository root to audit (defaults to Veriment repo root).")
    ap.add_argument("--strict", action="store_true", help="Exit non-zero on WARN as well as FAIL.")
    ap.add_argument("--json", action="store_true", help="Emit JSON report.")
    args = ap.parse_args(list(argv) if argv is not None else None)

    rep = run_hygiene_audit(args.repo)
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        _print_hygiene_report(rep)

    if rep["status"] == "FAIL":
        return 1
    if args.strict and rep["status"] != "PASS":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
