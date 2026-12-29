"""Shared contract. Copy verbatim into rca/contracts.py. Do not edit."""
from __future__ import annotations
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable
import yaml
from pydantic import BaseModel, Field


class Category(str, Enum):
    DATA_QUALITY = "data_quality"
    SCHEMA_CHANGE = "schema_change"
    CODE_CHANGE = "code_change"
    CONFIG_CHANGE = "config_change"
    PIPELINE_FAILURE = "pipeline_failure"
    INFRASTRUCTURE = "infrastructure"
    PERMISSION_AUTH = "permission_auth"
    UPSTREAM_SOURCE = "upstream_source"
    BUSINESS_CHANGE = "business_change"
    UNKNOWN = "unknown"


class Signal(BaseModel):
    id: str
    detected_at: datetime
    asset: str  # "table:<dataset>.<name>", "pipeline:<name>", "service:<name>" or "unknown"
    metric: str
    observed: float | None = None
    expected: float | None = None
    description: str


class ToolSpec(BaseModel):
    name: str  # unique across connectors
    description: str
    parameters: dict  # JSON Schema of the args object


class ToolResult(BaseModel):
    ok: bool
    summary: str
    data: Any = None  # JSON-serialisable
    error: str | None = None


class Evidence(BaseModel):
    id: str  # "E1", "E2", ...
    tool: str
    args: dict
    result: ToolResult
    collected_at: datetime


class Hypothesis(BaseModel):
    id: str
    category: Category
    statement: str
    suspected_asset: str
    supporting: list[str] = Field(default_factory=list)  # Evidence ids
    contradicting: list[str] = Field(default_factory=list)
    status: Literal["untested", "open", "confirmed", "rejected"] = "untested"


class CausalStep(BaseModel):
    step: str
    evidence_ids: list[str]


class TimelineEvent(BaseModel):
    time: str
    event: str
    evidence_id: str


class Diagnosis(BaseModel):
    signal_id: str
    status: Literal["diagnosed", "inconclusive", "no_incident"]
    what: str
    where: str  # asset id where the fault originated
    why: str
    category: Category
    root_change_id: str | None = None  # change_id or run_id that caused it
    confidence: float  # 0..1
    confidence_breakdown: dict[str, float]
    evidence: list[Evidence]
    hypotheses: list[Hypothesis]
    suggested_fix: str
    missing_information: list[str] = Field(default_factory=list)
    tool_calls: int
    duration_seconds: float
    severity: str = "medium"  # critical | high | medium | low | none
    severity_reason: str = ""
    causal_chain: list[CausalStep] = Field(default_factory=list)
    timeline: list[TimelineEvent] = Field(default_factory=list)


class AgentEvent(BaseModel):
    type: Literal["step", "tool_call", "tool_result", "hypothesis", "diagnosis", "error"]
    message: str
    payload: dict = Field(default_factory=dict)


@runtime_checkable
class Connector(Protocol):
    name: str
    def tools(self) -> list[ToolSpec]: ...
    def call(self, tool: str, args: dict) -> ToolResult: ...  # never raises


@runtime_checkable
class LLMClient(Protocol):
    def complete_json(self, system: str, user: str, schema: dict) -> dict: ...


def load_config(path: str | Path) -> dict:
    path = Path(path).resolve()
    cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    local = cfg.get("local")
    if local and "world_dir" in local:
        local["world_dir"] = str((path.parent / local["world_dir"]).resolve())
    return cfg
