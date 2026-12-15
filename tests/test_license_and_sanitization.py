# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from personal_context_node.cli import app
from personal_context_node.config import AppConfig
from personal_context_node.license_info import COMMERCIAL_USE_ALLOWED, LICENSE_SPDX, PRODUCT_NAME
from personal_context_node.web.app import create_app


REPO_ROOT = Path(__file__).resolve().parents[1]

# Guard against accidentally re-introducing personal home paths or private network addresses.
_FORBIDDEN_PATTERNS = [
    re.compile(r"/Users/[A-Za-z0-9._-]+/"),
    re.compile(r"C:\\\\Users\\\\[A-Za-z0-9._-]+\\\\"),
    re.compile(r"\b10\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"),
]


def test_required_license_and_governance_files_exist() -> None:
    license_text = (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "PolyForm Noncommercial License 1.0.0" in license_text
    assert "Noncommercial Purposes" in license_text

    commercial = (REPO_ROOT / "COMMERCIAL_LICENSE.md").read_text(encoding="utf-8")
    assert "PolyForm-Noncommercial-1.0.0" in commercial

    notices = (REPO_ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert "LGPL-2.1" in notices
    assert "imageio-ffmpeg" in notices

    for required in ("CLA.md", "CONTRIBUTING.md", "SECURITY.md", "CHANGELOG.md", "README.md", "README.zh-CN.md"):
        assert (REPO_ROOT / required).is_file(), f"missing required public file: {required}"


def test_pyproject_license_and_gpl_ffmpeg_isolation() -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]
    assert project["license"] == LICENSE_SPDX
    assert project["readme"] == "README.md"
    assert (REPO_ROOT / project["readme"]).is_file()

    # GPL-compiled ffmpeg wrapper must never be in default required runtime dependencies.
    runtime_deps = [d.lower() for d in project["dependencies"]]
    assert not any(d.startswith("imageio-ffmpeg") for d in runtime_deps)
    assert "ffmpeg-bundled" in project["optional-dependencies"]


def test_all_core_python_sources_carry_spdx_header() -> None:
    missing: list[str] = []
    for path in sorted((REPO_ROOT / "src" / "personal_context_node").rglob("*.py")):
        head = "\n".join(path.read_text(encoding="utf-8").splitlines()[:3])
        if f"SPDX-License-Identifier: {LICENSE_SPDX}" not in head:
            missing.append(str(path.relative_to(REPO_ROOT)))
    assert missing == [], f"Missing SPDX license header in: {missing}"


def test_no_personal_or_org_leaks_in_public_tree() -> None:
    violations: list[str] = []
    scan_roots = [
        REPO_ROOT / "src",
        REPO_ROOT / "config",
        REPO_ROOT / "web" / "src",
        REPO_ROOT / "README.md",
        REPO_ROOT / "README.zh-CN.md",
    ]
    self_path = Path(__file__).resolve()
    for root in scan_roots:
        files = [root] if root.is_file() else [p for p in root.rglob("*") if p.is_file()]
        for p in files:
            if p.resolve() == self_path or p.suffix in {".png", ".jpg", ".wav", ".ico", ".svg", ".woff2"}:
                continue
            try:
                content = p.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            for pat in _FORBIDDEN_PATTERNS:
                if pat.search(content):
                    violations.append(f"{p.relative_to(REPO_ROOT)} matched {pat.pattern}")
    assert violations == [], f"Sanitization regression detected: {violations}"


def test_cli_license_version_and_demo_commands(tmp_path: Path) -> None:
    runner = CliRunner()

    ver = runner.invoke(app, ["version"])
    assert ver.exit_code == 0
    assert PRODUCT_NAME in ver.stdout
    assert LICENSE_SPDX in ver.stdout

    lic = runner.invoke(app, ["license", "--json"])
    assert lic.exit_code == 0
    payload = json.loads(lic.stdout)
    assert payload["license"] == LICENSE_SPDX
    assert payload["commercial_use_allowed"] is False

    demo_dir = tmp_path / "demo_run"
    demo = runner.invoke(app, ["demo", "--dir", str(demo_dir)])
    assert demo.exit_code == 0, demo.stdout
    demo_data = json.loads(demo.stdout)
    assert demo_data["status"] == "ok"
    assert demo_data["imported_files"] == 1
    assert Path(demo_data["config_path"]).is_file()


def test_web_health_exposes_noncommercial_license_metadata(tmp_path: Path) -> None:
    cfg = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "PersonalContext")
    with TestClient(create_app(config=cfg)) as client:
        resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["product"] == PRODUCT_NAME
    assert body["license"] == LICENSE_SPDX
    assert body["commercial_use_allowed"] is COMMERCIAL_USE_ALLOWED
