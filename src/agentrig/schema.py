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


class DiffGates(BaseModel):
    """Non-functional CI regression gates evaluated during ``agentrig diff``."""

    model_config = ConfigDict(extra="forbid")

    max_token_increase_pct: float | None = Field(default=None, ge=0)
    max_cost_increase_pct: float | None = Field(default=None, ge=0)
    max_cost_per_case_usd: float | None = Field(default=None, ge=0)
    min_cache_hit_rate: float | None = Field(default=None, ge=0, le=1)
    max_p95_latency_increase_pct: float | None = Field(default=None, ge=0)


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
    gates: DiffGates | None = None
    concurrency: int = Field(default=4, ge=1, le=64)
    repeat: int = Field(default=1, ge=1, le=20)
    warmup: bool = False
    retry_inconclusive: int = Field(default=0, ge=0, le=5)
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
    rubrics: list[str] = Field(default_factory=list)

    def all_rubrics(self) -> list[str]:
        items: list[str] = []
        if self.rubric:
            items.append(self.rubric)
        for item in self.rubrics:
            if item and item not in items:
                items.append(item)
        return items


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
    attachments: list[str] = Field(default_factory=list)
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
    tags: list[str] = Field(default_factory=list)
    verdict: Verdict
    turns: list[TurnRecord] = Field(default_factory=list)
    rules: list[RuleResult] = Field(default_factory=list)
    error: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    cost_usd: float | None = None
    cost_complete: bool = True
    unpriced_models: list[str] = Field(default_factory=list)
    duration_seconds: float = 0.0
    sources_summary: dict[str, int] = Field(default_factory=dict)
    attempts: int = 1
    passed_attempts: int | None = None
    flaky: bool = False
    retried: bool = False
    retry_count: int = 0

    @property
    def failed_rules(self) -> list[RuleResult]:
        return [rule for rule in self.rules if not rule.passed]

    @property
    def all_tool_calls(self) -> list[ToolCallRecord]:
        return [call for turn in self.turns for call in turn.tool_calls]

    @property
    def cache_hit_rate(self) -> float | None:
        if self.input_tokens <= 0:
            return None
        return self.cached_input_tokens / self.input_tokens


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
    cost_complete: bool = True
    unpriced_models: list[str] = Field(default_factory=list)
    elapsed_seconds: float = 0.0
    manifest_hash: str = ""

    def count(self, verdict: Verdict) -> int:
        return sum(case.verdict == verdict for case in self.cases)

    @property
    def cache_hit_rate(self) -> float | None:
        if self.total_input_tokens <= 0:
            return None
        return self.total_cached_input_tokens / self.total_input_tokens

    def latency_stats(self) -> tuple[float | None, float | None, float | None]:
        """Return ``(avg, p50, p95)`` per-case duration in seconds."""
        return latency_stats_for_cases(self.cases)

    def tag_summary(self) -> dict[str, dict[str, int]]:
        """Aggregate ``{tag: {passed, failed, inconclusive, total}}`` across cases."""
        summary: dict[str, dict[str, int]] = {}
        for case in self.cases:
            for tag in case.tags:
                bucket = summary.setdefault(
                    tag,
                    {"passed": 0, "failed": 0, "inconclusive": 0, "total": 0},
                )
                bucket[case.verdict] += 1
                bucket["total"] += 1
        return dict(sorted(summary.items()))

    def repeat_summary(self) -> dict[str, int] | None:
        """Return ``{attempts, pass_at_k, pass_all_k, flaky, total}`` when repeated."""
        if not any(case.attempts > 1 for case in self.cases):
            return None
        max_attempts = max(case.attempts for case in self.cases)
        pass_at_k = 0
        pass_all_k = 0
        flaky = 0
        for case in self.cases:
            passed_n = (
                case.passed_attempts
                if case.passed_attempts is not None
                else (case.attempts if case.verdict == "passed" else 0)
            )
            if passed_n >= 1:
                pass_at_k += 1
            if passed_n == case.attempts:
                pass_all_k += 1
            if case.flaky or (0 < passed_n < case.attempts):
                flaky += 1
        return {
            "attempts": max_attempts,
            "pass_at_k": pass_at_k,
            "pass_all_k": pass_all_k,
            "flaky": flaky,
            "total": len(self.cases),
        }


def latency_stats_for_cases(
    cases: list[CaseResult],
) -> tuple[float | None, float | None, float | None]:
    """Compute ``(avg, p50, p95)`` duration in seconds across *cases*."""
    durations = sorted(case.duration_seconds for case in cases)
    if not durations:
        return None, None, None
    avg = round(sum(durations) / len(durations), 3)
    p50 = round(_percentile(durations, 0.50), 3)
    p95 = round(_percentile(durations, 0.95), 3)
    return avg, p50, p95


def _percentile(sorted_values: list[float], fraction: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = fraction * (len(sorted_values) - 1)
    low = int(rank)
    high = min(low + 1, len(sorted_values) - 1)
    weight = rank - low
    return sorted_values[low] * (1.0 - weight) + sorted_values[high] * weight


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
    tags: list[str] = Field(default_factory=list)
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
    compared_cases: int = 0
    token_delta_pct: float | None = None
    latency_delta_pct: float | None = None
    baseline_cost_usd: float | None = None
    candidate_cost_usd: float | None = None
    baseline_cost_complete: bool = True
    candidate_cost_complete: bool = True
    unpriced_models: list[str] = Field(default_factory=list)
    baseline_input_tokens: int = 0
    candidate_input_tokens: int = 0
    baseline_cached_input_tokens: int = 0
    candidate_cached_input_tokens: int = 0
    baseline_output_tokens: int = 0
    candidate_output_tokens: int = 0
    baseline_cache_hit_rate: float | None = None
    candidate_cache_hit_rate: float | None = None
    baseline_avg_seconds: float | None = None
    candidate_avg_seconds: float | None = None
    baseline_p50_seconds: float | None = None
    candidate_p50_seconds: float | None = None
    baseline_p95_seconds: float | None = None
    candidate_p95_seconds: float | None = None
    gate_results: list[RuleResult] = Field(default_factory=list)

    def count(self, status: str) -> int:
        return sum(case.status == status for case in self.cases)

    @property
    def failed_gates(self) -> list[RuleResult]:
        return [gate for gate in self.gate_results if not gate.passed]

    def tag_summary(self) -> dict[str, dict[str, int]]:
        """Aggregate candidate pass/fail/regressed/fixed counts by tag."""
        summary: dict[str, dict[str, int]] = {}
        for item in self.cases:
            for tag in item.tags:
                bucket = summary.setdefault(
                    tag,
                    {"passed": 0, "failed": 0, "regressed": 0, "fixed": 0, "total": 0},
                )
                bucket["total"] += 1
                if item.candidate_verdict == "passed":
                    bucket["passed"] += 1
                elif item.candidate_verdict in {"failed", "inconclusive"}:
                    bucket["failed"] += 1
                if item.status == "regressed":
                    bucket["regressed"] += 1
                elif item.status == "fixed":
                    bucket["fixed"] += 1
        return dict(sorted(summary.items()))
