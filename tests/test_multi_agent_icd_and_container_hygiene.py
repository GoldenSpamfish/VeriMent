"""Tests for frozen multi-agent ICD validation, pairwise boundary checks, and Docker container hygiene."""

from __future__ import annotations

from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from env_core import backends
from env_core.multi_agent_icd import (
    build_icr_message,
    load_icd,
    run_pairwise_boundary_suite,
    validate_icd,
)


REPO_ROOT = Path(__file__).resolve().parent.parent


def test_validate_icd_template_passes() -> None:
    icd_path = REPO_ROOT / "templates" / "interfaces.template.yaml"
    data = load_icd(icd_path)
    res = validate_icd(data)
    assert res["valid"] is True, f"Unexpected validation errors: {res['errors']}"
    assert res["subsystem_count"] == 2
    assert res["owned_cad_files"] == 2
    assert res["seam_count"] == 1


def test_validate_icd_catches_ownership_datum_seam_and_keepout_errors() -> None:
    broken = {
        "version": "1.0",
        "world_datum": {"origin_mm": [0.0, 0.0]},  # missing Z component
        "subsystems": {
            "agent_a": {
                "owner": "Lead_A",
                "cad_files": ["cad/part_a.sc", "cad/shared.sc"],
                "keepout_envelopes": ["cad/keepout_zone.sc"],  # missing Ref_KeepOut_ prefix
            },
            "agent_b": {
                "owner": "Lead_B",
                "cad_files": ["cad/shared.sc"],
            },
        },
        "shared_seams": [
            {
                "id": "bad_seam",
                "a": "agent_a",
                "b": "agent_ghost",
                "fastener_owner": "agent_c",
                "clearance_mm": -0.25,
            },
            {
                "id": "no_fastener_seam",
                "a": "agent_a",
                "b": "agent_b",
                "clearance_mm": 0.2,
            },
        ],
    }
    res = validate_icd(broken)
    assert res["valid"] is False
    error_codes = {e["code"] for e in res["errors"]}
    warning_codes = {w["code"] for w in res["warnings"]}
    assert "MISSING_WORLD_DATUM" in error_codes
    assert "DUPLICATE_FILE_OWNERSHIP" in error_codes
    assert "UNKNOWN_SEAM_SUBSYSTEM" in error_codes
    assert "INVALID_FASTENER_OWNER" in error_codes
    assert "MISSING_FASTENER_OWNER" in error_codes
    assert "SEAM_CLEARANCE_NEGATIVE" in error_codes
    assert "KEEPOUT_NAMING_CONVENTION" in warning_codes
    assert "TIGHT_SEAM_CLEARANCE" in warning_codes


class _FakeSCClient:
    def __init__(self, scenarios: dict[str, dict]) -> None:
        self._scenarios = scenarios
        self.calls: list[tuple[str, dict]] = []

    def eval_design(self, path: str | Path) -> dict:
        key = Path(path).name
        scen = self._scenarios[key]
        return {"ok": True, "bodies": scen.get("bodies", [])}

    def check_interference(
        self,
        path: str | Path,
        *,
        skip_within: str = "occurrence",
        budget_s: float = 180.0,
        run_canary: bool = True,
    ) -> dict:
        key = Path(path).name
        self.calls.append((key, {"skip_within": skip_within, "budget_s": budget_s, "run_canary": run_canary}))
        return dict(self._scenarios[key]["interference"])


def test_pairwise_boundary_suite_and_icr_generation(tmp_path: Path) -> None:
    sc_ok = tmp_path / "pair_ok.sc"
    sc_hit = tmp_path / "pair_hit.sc"
    sc_timeout = tmp_path / "pair_timeout.sc"
    for p in (sc_ok, sc_hit, sc_timeout):
        p.write_text("{}", encoding="utf-8")

    fake_sc = _FakeSCClient(
        {
            "pair_ok.sc": {
                "bodies": [{"name": f"B{i}"} for i in range(12)],
                "interference": {
                    "pass": True,
                    "filtered_hits": 0,
                    "interferences": [],
                    "budget_exceeded": False,
                    "canary_verified": True,
                },
            },
            "pair_hit.sc": {
                "bodies": [{"name": f"B{i}"} for i in range(45)],
                "interference": {
                    "pass": False,
                    "filtered_hits": 1,
                    "interferences": [
                        {
                            "a": "Flange_A",
                            "b": "Arm_B",
                            "volume_mm3": 14.2,
                            "center": [10.0, -5.0, 22.5],
                        }
                    ],
                    "budget_exceeded": False,
                    "canary_verified": True,
                },
            },
            "pair_timeout.sc": {
                "bodies": [{"name": "B0"}],
                "interference": {
                    "pass": True,  # budget_exceeded must fail closed!
                    "filtered_hits": 0,
                    "interferences": [],
                    "budget_exceeded": True,
                    "canary_verified": True,
                },
            },
        }
    )

    report = run_pairwise_boundary_suite(
        [
            {"pair_id": "top_to_mid", "sc_path": "pair_ok.sc", "seam_id": "seam_1"},
            {"pair_id": "mid_to_bot", "sc_path": "pair_hit.sc", "seam_id": "seam_2"},
            {"pair_id": "timeout_pair", "sc_path": "pair_timeout.sc", "seam_id": "seam_3"},
        ],
        base_dir=tmp_path,
        max_bodies_per_pair=40,
        sc_client=fake_sc,
    )

    assert report["all_pass"] is False
    assert report["pairs_checked"] == 3
    assert report["failed_pairs"] == ["mid_to_bot", "timeout_pair"]
    assert len(report["icrs"]) == 2

    by_id = {r["pair_id"]: r for r in report["results"]}
    assert by_id["top_to_mid"]["pass"] is True
    assert "icr" not in by_id["top_to_mid"]

    assert by_id["mid_to_bot"]["pass"] is False
    assert by_id["mid_to_bot"]["exceeds_max_bodies"] is True
    icr = by_id["mid_to_bot"]["icr"]
    assert icr["kind"] == "INTERFACE_CHANGE_REQUEST"
    assert icr["pair_id"] == "mid_to_bot"
    assert icr["seam_id"] == "seam_2"
    assert icr["filtered_hits"] == 1
    assert icr["collisions"][0]["a"] == "Flange_A"

    assert by_id["timeout_pair"]["pass"] is False
    assert by_id["timeout_pair"]["budget_exceeded"] is True

    direct_icr = build_icr_message("pair_x", {"filtered_hits": 2, "interferences": []}, sender="agent_x")
    assert direct_icr["kind"] == "INTERFACE_CHANGE_REQUEST"
    assert direct_icr["sender"] == "agent_x"
    assert direct_icr["filtered_hits"] == 2


def test_run_in_docker_named_container_hygiene_and_timeout_cleanup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    quick_calls: list[list[str]] = []
    run_calls: list[list[str]] = []

    monkeypatch.setattr(backends.shutil, "which", lambda exe: "docker" if exe == "docker" else None)

    def fake_run_quick(cmd: list[str], timeout: int = 8) -> tuple[int, str]:
        quick_calls.append(list(cmd))
        return 0, "27.0.0"

    monkeypatch.setattr(backends, "_run_quick", fake_run_quick)

    def fake_subprocess_run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        run_calls.append(list(args))
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")  # type: ignore[return-value]

    monkeypatch.setattr(backends.subprocess, "run", fake_subprocess_run)

    res = backends.run_in_docker(
        "ccx -i job",
        tmp_path,
        container_name="veriment ccx/job!",
        env_vars={"OMP_NUM_THREADS": "4"},
    )
    assert res.returncode == 0
    assert quick_calls[0] == ["docker", "version", "--format", "{{.Server.Version}}"]
    assert quick_calls[1] == ["docker", "rm", "-f", "veriment_ccx_job"]
    cmd = run_calls[0]
    assert "--name" in cmd and cmd[cmd.index("--name") + 1] == "veriment_ccx_job"
    assert "-e" in cmd and cmd[cmd.index("-e") + 1] == "OMP_NUM_THREADS=4"

    # Timeout triggers post-failure docker rm -f cleanup
    quick_calls.clear()

    def fake_timeout(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd=args, timeout=5)

    monkeypatch.setattr(backends.subprocess, "run", fake_timeout)

    with pytest.raises(subprocess.TimeoutExpired):
        backends.run_in_docker("ccx -i job", tmp_path, container_name="veriment_ccx_99", timeout=5)

    rm_calls = [c for c in quick_calls if c[:3] == ["docker", "rm", "-f"]]
    assert len(rm_calls) == 2
    assert all(c[3] == "veriment_ccx_99" for c in rm_calls)
