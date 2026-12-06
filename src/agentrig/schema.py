"""Clean Pydantic v2 data contracts for AgentRig v1."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

ToolMode = Literal["replay", "simulate", "live"]
FallbackMode = Literal["error", "simulate", "live"]
GuardPolicy = Literal["read_only", "allow_all", "deny_all"]
RiskLevel = Literal["read", "write", "destructive"]
ToolSource = Literal["replay", "simulated", "live", "observed", "blocked", "error"]
Verdict = Literal["passed", "failed", "inconclusive"]
AdapterName = Literal[
    "auto",
    "agno",
    "langgraph",
    "openai_agents",
    "pydantic_ai",
    "agentscope",
    "callable",
]

_SECRET_PATTERN = re.compile(
    r"(?:sk-[a-z0-9]{16,}|gh[po]_[a-z0-9]{20,}|akia[0-9a-z]{16}|"
    r"xox[baprs]-[a-z0-9-]+|-----\s*begin(?:\s+[a-z]+)*\s+private\s+key\s*-----)",
    re.IGNORECASE,
)


def _reject_plaintext_secrets(mapping: dict[str, str]) -> dict[str, str]:
    for key, value in mapping.items():
        if _SECRET_PATTERN.search(value):
            raise ValueError(
                f"env['{key}'] appears to contain a plaintext secret; "
                "pass secret names via `inherit_env` or `api_key_env` instead"
            )
    return mapping


class ModelConfig(BaseModel):
    """OpenAI-compatible model endpoint used by the Tool Simulator or LLM Judge."""

    model_config = ConfigDict(extra="forbid")

    base_url: str = Field(default="https://api.openai.com/v1", min_length=1)
    model: str = Field(min_length=1)
    api_key_env: str = Field(default="OPENAI_API_KEY", pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    timeout: float = Field(default=30.0, gt=0, le=300)
    options: dict[str, Any] = Field(default_factory=dict)


class ModelRate(BaseModel):
    """Per-million-token pricing rate for strict cost calculation."""

    model_config = ConfigDict(extra="forbid")

    input_per_million: Decimal = Field(ge=0)
    output_per_million: Decimal = Field(ge=0)
    cached_input_per_million: Decimal | None = Field(default=None, ge=0)


class TargetConfig(BaseModel):
    """How AgentRig loads or launches the target Python agent."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="agent", pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
    entry: str = Field(min_length=3, description="module:attribute or path/to/file.py:attribute")
    adapter: AdapterName = "auto"
    factory: bool = False
    python: str | None = Field(
        default=None,
        description="Python interpreter for subprocess isolation; omit to use current interpreter",
    )
    cwd: str = "."
    env: dict[str, str] = Field(default_factory=dict)
    inherit_env: list[str] = Field(default_factory=list)
    startup_timeout: float = Field(default=60.0, gt=0, le=600)
    version: str = Field(default="local", min_length=1, max_length=200)

    @field_validator("env")
    @classmethod
    def _validate_env(cls, value: dict[str, str]) -> dict[str, str]:
        return _reject_plaintext_secrets(value)


class ProjectConfig(BaseModel):
    """Root ``agentrig.yaml`` configuration file."""

    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    target: TargetConfig
    cases_dir: str = ".agentrig/cases"
    fixtures_dir: str = ".agentrig/fixtures"
    runs_dir: str = ".agentrig/runs"
    tool_mode: ToolMode = "replay"
    fallback: FallbackMode = "error"
    guard: GuardPolicy = "read_only"
    allow_tools: list[str] = Field(default_factory=list)
    deny_tools: list[str] = Field(default_factory=list)
    tool_risks: dict[str, RiskLevel] = Field(default_factory=dict)
    ignored_paths: list[str] = Field(default_factory=list)
    simulator: ModelConfig | None = None
    judge: ModelConfig | None = None
    pricing: dict[str, ModelRate] = Field(default_factory=dict)
    concurrency: int = Field(default=4, ge=1, le=64)
    repeat: int = Field(default=1, ge=1, le=20)
    timeout: float = Field(default=120.0, gt=0)
    max_cost_usd: float | None = Field(default=None, gt=0)
    initial_state: dict[str, Any] = Field(default_factory=dict)


class FixtureCall(BaseModel):
    """One recorded or hand-authored tool call response in a fixture cassette."""

    model_config = ConfigDict(extra="forbid")

    tool: str = Field(min_length=1)
    match: dict[str, Any] | None = None
    match_mode: Literal["exact", "subset"] = "exact"
    returns: Any = None
    error: str | None = None
    once: bool = False


class FixtureFile(BaseModel):
    """Cassette file stored under ``.agentrig/fixtures/*.yaml``."""

    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    ignored_paths: list[str] = Field(default_factory=list)
    calls: list[FixtureCall] = Field(default_factory=list)


class ExpectSpec(BaseModel):
    """Concise, deterministic behavioral assertions for a test case."""

    model_config = ConfigDict(extra="forbid")

    require_tools: list[str] = Field(default_factory=list)
    forbid_tools: list[str] = Field(default_factory=list)
    tool_sequence: list[str] = Field(default_factory=list)
    tool_args: dict[str, dict[str, Any]] = Field(default_factory=dict)
    tool_args_schema: dict[str, dict[str, Any]] = Field(default_factory=dict)
    first_action: Literal["tool", "text"] | None = None
    output_contains: list[str] = Field(default_factory=list)
    output_not_contains: list[str] = Field(default_factory=list)
    output_regex: list[str] = Field(default_factory=list)
    max_turns: int | None = Field(default=None, ge=1)
    max_tool_calls: int | None = Field(default=None, ge=0)
    max_cost_usd: float | None = Field(default=None, ge=0)
    rubric: str | None = None


class TurnInput(BaseModel):
    """Structured per-turn user input supporting attachments and per-turn state."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(default="")
    attachments: list[str] = Field(default_factory=list)
    state: dict[str, Any] = Field(default_factory=dict)

    @field_validator("text")
    @classmethod
    def _validate_text(cls, value: str) -> str:
        return value


class CaseSpec(BaseModel):
    """One regression test case stored under ``.agentrig/cases/*.yaml``."""

    model_config = ConfigDict(extra="forbid")

    id: str | None = None
    name: str = Field(min_length=1)
    input: str | TurnInput | list[str | TurnInput]
    fixture: str | None = None
    fixtures: list[FixtureCall] = Field(default_factory=list)
    tool_mode: ToolMode | None = None
    fallback: FallbackMode | None = None
    guard: GuardPolicy | None = None
    ignored_paths: list[str] = Field(default_factory=list)
    initial_state: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    expect: ExpectSpec = Field(default_factory=ExpectSpec)

    @field_validator("input")
    @classmethod
    def _non_empty_input(
        cls, value: str | TurnInput | list[str | TurnInput]
    ) -> str | TurnInput | list[str | TurnInput]:
        if isinstance(value, str):
            if not value.strip():
                raise ValueError("case input cannot be empty")
            return value
        if isinstance(value, TurnInput):
            if not value.text.strip() and not value.attachments and not value.state:
                raise ValueError("structured turn input must specify text, attachments, or state")
            return value
        if not value:
            raise ValueError("case input turns cannot be empty")
        for item in value:
            if isinstance(item, str):
                if not item.strip():
                    raise ValueError("case input turns must be non-empty strings")
            elif not item.text.strip() and not item.attachments and not item.state:
                raise ValueError("structured turn input must specify text, attachments, or state")
        return value

    def turn_inputs(self) -> list[TurnInput]:
        if isinstance(self.input, str):
            return [TurnInput(text=self.input)]
        if isinstance(self.input, TurnInput):
            return [self.input]
        return [TurnInput(text=item) if isinstance(item, str) else item for item in self.input]

    def messages(self) -> list[str]:
        return [item.text for item in self.turn_inputs()]


class ToolCallRecord(BaseModel):
    """Immutable evidence record for one intercepted tool invocation."""

    model_config = ConfigDict(extra="forbid")

    call_id: str
    turn: int = 1
    seq: int = 1
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    result: Any = None
    error: str | None = None
    source: ToolSource = "replay"
    risk: RiskLevel = "read"
    duration_ms: float = 0.0


class TurnRecord(BaseModel):
    """Immutable evidence record for one user-agent turn."""

    model_config = ConfigDict(extra="forbid")

    turn: int
    user_message: str
    assistant_message: str = ""
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    usage: list[dict[str, Any]] = Field(default_factory=list)
    error: str | None = None
    duration_ms: float = 0.0


class RuleResult(BaseModel):
    """Result of evaluating one behavioral rule against captured evidence."""

    model_config = ConfigDict(extra="forbid")

    rule: str
    passed: bool
    detail: str = ""
    turn: int | None = None
    tool_call_id: str | None = None


class CaseResult(BaseModel):
    """Outcome of running and evaluating a single test case."""

    model_config = ConfigDict(extra="forbid")

    case_id: str
    name: str
    path: str = ""
    verdict: Verdict
    turns: list[TurnRecord] = Field(default_factory=list)
    rules: list[RuleResult] = Field(default_factory=list)
    error: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    cost_usd: float | None = None
    duration_seconds: float = 0.0
    sources_summary: dict[str, int] = Field(default_factory=dict)

    @property
    def failed_rules(self) -> list[RuleResult]:
        return [rule for rule in self.rules if not rule.passed]

    @property
    def all_tool_calls(self) -> list[ToolCallRecord]:
        return [call for turn in self.turns for call in turn.tool_calls]


class RunReport(BaseModel):
    """Complete frozen run manifest and report (``manifest.json``)."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    target: str
    entry: str = ""
    version: str = "local"
    framework: str | None = None
    tool_mode: ToolMode = "replay"
    verdict: Verdict
    exit_code: Literal[0, 2, 3]
    cases: list[CaseResult] = Field(default_factory=list)
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_cached_input_tokens: int = 0
    total_cost_usd: float | None = None
    elapsed_seconds: float = 0.0
    manifest_hash: str = ""

    def count(self, verdict: Verdict) -> int:
        return sum(case.verdict == verdict for case in self.cases)


class ToolStepDiff(BaseModel):
    """One aligned tool step in an A/B trajectory comparison."""

    model_config = ConfigDict(extra="forbid")

    step: int
    status: Literal["same", "changed", "added", "removed"]
    baseline_tool: str | None = None
    candidate_tool: str | None = None
    baseline_args: dict[str, Any] | None = None
    candidate_args: dict[str, Any] | None = None
    baseline_source: str | None = None
    candidate_source: str | None = None
    note: str = ""


class CaseDiff(BaseModel):
    """A/B diff for one test case between baseline and candidate runs."""

    model_config = ConfigDict(extra="forbid")

    case_id: str
    name: str
    status: Literal[
        "regressed",
        "fixed",
        "still_failing",
        "unchanged_passed",
        "inconclusive",
        "added",
        "removed",
    ]
    baseline_verdict: Verdict | None = None
    candidate_verdict: Verdict | None = None
    baseline_output: str = ""
    candidate_output: str = ""
    failed_rules: list[RuleResult] = Field(default_factory=list)
    tool_diffs: list[ToolStepDiff] = Field(default_factory=list)
    token_delta: int = 0
    duration_delta_seconds: float = 0.0


class DiffReport(BaseModel):
    """Complete A/B regression comparison report."""

    model_config = ConfigDict(extra="forbid")

    baseline_id: str
    candidate_id: str
    baseline_version: str = ""
    candidate_version: str = ""
    verdict: Verdict
    exit_code: Literal[0, 2, 3]
    cases: list[CaseDiff] = Field(default_factory=list)
    token_delta_pct: float | None = None
    latency_delta_pct: float | None = None
    baseline_cost_usd: float | None = None
    candidate_cost_usd: float | None = None

    def count(self, status: str) -> int:
        return sum(case.status == status for case in self.cases)
