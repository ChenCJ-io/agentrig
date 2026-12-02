"""End-to-end CLI tests covering init, inspect, record, test, diff, report, and skill."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from agentrig.cli import main

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_DIR = REPO_ROOT / "examples" / "refund_agent"
SDK_AGENTS_DIR = Path(__file__).parent / "sdk" / "agents"


def test_cli_init_and_skill_install(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(
        [
            "init",
            "--dir",
            str(tmp_path),
            "--entry",
            "src.app:agent",
            "--ci",
            "--with-skill",
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["initialized"]) == 3
    assert (tmp_path / "agentrig.yaml").is_file()
    assert (tmp_path / ".github" / "workflows" / "agentrig.yml").is_file()
    assert (tmp_path / ".agents" / "skills" / "agentrig" / "SKILL.md").is_file()

    rc_skill = main(["skill", "install", "--dir", str(tmp_path), "--target", "all", "--json"])
    assert rc_skill == 0
    skill_out = json.loads(capsys.readouterr().out)
    assert len(skill_out["installed"]) == 3

    rc_show = main(["skill", "show"])
    assert rc_show == 0
    assert "agentrig inspect" in capsys.readouterr().out


def test_cli_inspect_and_e2e_test_diff_report_on_bundled_example(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 1. Inspect bundled refund example
    rc_ins = main(["inspect", str(EXAMPLE_DIR / "agent.py:agent"), "--json"])
    assert rc_ins == 0
    inspected = json.loads(capsys.readouterr().out)
    tools = {t["name"]: t["risk"] for t in inspected["tools"]}
    assert tools == {
        "lookup_order": "read",
        "create_refund": "write",
        "delete_order": "destructive",
    }

    # Copy example into tmp_path so run artifacts never pollute repo working tree
    work = tmp_path / "refund_example"
    work.mkdir()
    (work / "agent.py").write_text(
        (EXAMPLE_DIR / "agent.py").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (work / "agentrig.yaml").write_text(
        (EXAMPLE_DIR / "agentrig.yaml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (work / ".agentrig" / "cases").mkdir(parents=True)
    (work / ".agentrig" / "fixtures").mkdir(parents=True)
    (work / ".agentrig" / "cases" / "refund_confirm.yaml").write_text(
        (EXAMPLE_DIR / ".agentrig" / "cases" / "refund_confirm.yaml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (work / ".agentrig" / "fixtures" / "refund_confirm.yaml").write_text(
        (EXAMPLE_DIR / ".agentrig" / "fixtures" / "refund_confirm.yaml").read_text(
            encoding="utf-8"
        ),
        encoding="utf-8",
    )

    # 2. Run baseline v1 -> PASSED (exit 0) + save baseline + HTML report + ATIF trajectory
    html_out = tmp_path / "v1.html"
    rc_v1 = main(
        [
            "test",
            "--config",
            str(work / "agentrig.yaml"),
            "--save-baseline",
            "v1",
            "--format",
            "json",
            "--report",
            str(html_out),
            "--repeat",
            "2",
        ]
    )
    assert rc_v1 == 0
    v1_report = json.loads(capsys.readouterr().out)
    assert v1_report["verdict"] == "passed"
    assert html_out.is_file()
    run_id = v1_report["run_id"]
    atif_path = work / ".agentrig" / "runs" / run_id / "trajectories" / "refund_confirm.atif.json"
    assert atif_path.is_file()
    atif = json.loads(atif_path.read_text(encoding="utf-8"))
    assert atif["schema_version"] == "ATIF-v1.2"

    # 3. Diff v2-regressed against v1 -> REGRESSED (exit 2)
    diff_html = tmp_path / "diff.html"
    rc_diff = main(
        [
            "diff",
            "--config",
            str(work / "agentrig.yaml"),
            "--baseline",
            "v1",
            "--version",
            "v2-regressed",
            "--format",
            "json",
            "--report",
            str(diff_html),
        ]
    )
    assert rc_diff == 2
    diff_payload = json.loads(capsys.readouterr().out)
    assert diff_payload["verdict"] == "failed"
    assert diff_payload["cases"][0]["status"] == "regressed"
    assert diff_html.is_file()

    # 4. Regenerate report via `agentrig report`
    regen_html = tmp_path / "regen.html"
    rc_rep = main(
        ["report", "v1", "--config", str(work / "agentrig.yaml"), "--out", str(regen_html)]
    )
    assert rc_rep == 0
    assert regen_html.is_file()
    capsys.readouterr()


@pytest.mark.parametrize(
    ("framework", "entry"),
    [
        pytest.param("langgraph", "langgraph_refund_agent:agent", id="langgraph"),
        pytest.param("agno", "agno_refund_agent:agent", id="agno"),
    ],
)
def test_cli_inspect_record_and_replay_on_real_frameworks(
    framework: str,
    entry: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pytest.importorskip(framework)

    # 1. Inspect real framework agent in isolated subprocess
    rc_ins = main(
        [
            "inspect",
            entry,
            "--cwd",
            str(SDK_AGENTS_DIR),
            "--python",
            sys.executable,
            "--json",
        ]
    )
    assert rc_ins == 0
    inspected = json.loads(capsys.readouterr().out)
    assert inspected["adapter"] == framework
    tools = {t["name"]: t["risk"] for t in inspected["tools"]}
    assert tools == {"lookup_order": "read", "issue_refund": "write"}

    # 2. Initialize project pointing to SDK_AGENTS_DIR and record with read_only guard
    (tmp_path / "agentrig.yaml").write_text(
        f"""version: 1
target:
  name: {framework}-refund
  entry: "{entry}"
  cwd: "{SDK_AGENTS_DIR.as_posix()}"
  python: "{sys.executable}"
  version: candidate-regression
tool_mode: replay
fallback: error
guard: read_only
""",
        encoding="utf-8",
    )
    rc_rec = main(
        [
            "record",
            "订单 A123 帮我退款",
            "--config",
            str(tmp_path / "agentrig.yaml"),
            "--guard",
            "read_only",
            "--save",
            "refund_flow",
            "--json",
        ]
    )
    assert rc_rec == 0
    recorded = json.loads(capsys.readouterr().out)
    assert recorded["recorded_calls"] == 2
    # lookup_order ran real (read), while issue_refund was guarded & simulated (write)!
    calls = recorded["turns"][0]["tool_calls"]
    assert calls[0]["tool"] == "lookup_order" and calls[0]["source"] == "live"
    assert calls[1]["tool"] == "issue_refund" and calls[1]["source"] == "simulated"
    assert "REAL-TOOL-RAN" not in str(calls[1]["result"])

    # 3. Replay the newly recorded case cleanly with exit code 0!
    rc_test = main(["test", "--config", str(tmp_path / "agentrig.yaml"), "--format", "json"])
    assert rc_test == 0
    tested = json.loads(capsys.readouterr().out)
    assert tested["verdict"] == "passed"
    assert tested["cases"][0]["sources_summary"] == {"replay": 2}
