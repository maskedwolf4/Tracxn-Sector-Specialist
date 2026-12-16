"""Shared pydantic schemas (AGENTS.md §2). Enum values come from config/rubrics.json."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, Field, create_model

from sector_analyst.config import load_settings

_E = load_settings().rubrics.enums
CustomerType = StrEnum("CustomerType", {v: v for v in _E["customer_type"]})  # type: ignore[misc]
Stage = StrEnum("Stage", {v: v for v in _E["stage"]})  # type: ignore[misc]
BusinessModelEnum = StrEnum("BusinessModelEnum", {v: v for v in _E["business_model"]})  # type: ignore[misc]
TerminalStatus = StrEnum("TerminalStatus", {v: v for v in _E["terminal_status"]})  # type: ignore[misc]
ReasonCode = StrEnum("ReasonCode", {v: v for v in _E["reason_codes"]})  # type: ignore[misc]
TERMINAL = frozenset(_E["terminal_status"])

T = TypeVar("T")


def now() -> datetime:
    return datetime.now(UTC)


class Evidence(BaseModel):
    url: str
    quote: str
    retrieved_at: datetime = Field(default_factory=now)


class Grounded(BaseModel, Generic[T]):
    value: T | None = None
    status: Literal["grounded", "inferred", "unknown"] = "unknown"
    evidence: list[Evidence] = Field(default_factory=list)


class InputRow(BaseModel):
    company_id: str
    row_index: int
    raw_name: str
    norm_name: str
    hints: dict[str, str] = Field(default_factory=dict)
    status: str | None = None  # set when the row is already terminal at ingest (skipped_invalid, duplicate)
    reason_codes: list[str] = Field(default_factory=list)
    duplicate_of: str | None = None
    flags: list[str] = Field(default_factory=list)


class SourceDoc(BaseModel):
    url: str
    domain: str
    text: str
    title: str = ""
    retrieved_at: datetime = Field(default_factory=now)
    kind: Literal["page", "snippet"] = "page"
    injection_flag: bool = False


class Candidate(BaseModel):
    domain: str
    url: str
    score: float
    title: str = ""


class Resolution(BaseModel):
    domain: str | None
    website: str | None
    candidates: list[Candidate] = Field(default_factory=list)
    identity_confidence: float = 0.0
    ambiguity_margin: float = 0.0


class CompanyProfile(BaseModel):
    company_id: str
    input_name: str
    canonical_name: Grounded[str] = Field(default_factory=Grounded[str])
    website: Grounded[str] = Field(default_factory=Grounded[str])
    summary: Grounded[str] = Field(default_factory=Grounded[str])
    hq_country: Grounded[str] = Field(default_factory=Grounded[str])
    hq_city: Grounded[str] = Field(default_factory=Grounded[str])
    founded_year: Grounded[int] = Field(default_factory=Grounded[int])
    products: Grounded[list[str]] = Field(default_factory=Grounded[list[str]])
    customer_type: Grounded[CustomerType] = Field(default_factory=Grounded[CustomerType])
    revenue_model: Grounded[str] = Field(default_factory=Grounded[str])
    stage: Grounded[Stage] = Field(default_factory=Grounded[Stage])
    funding_total_usd: Grounded[float] = Field(default_factory=Grounded[float])
    founders: Grounded[list[str]] = Field(default_factory=Grounded[list[str]])
    identity_confidence: float = 0.0
    confidence: float = 0.0
    sources: list[str] = Field(default_factory=list)
    card: str = ""


PROFILE_FIELDS = [
    "canonical_name",
    "website",
    "summary",
    "hq_country",
    "hq_city",
    "founded_year",
    "products",
    "customer_type",
    "revenue_model",
    "stage",
    "funding_total_usd",
    "founders",
]


class CardDoc(BaseModel):
    """A company card passed to global LLM steps. Cards quote web text, so they go in as untrusted sources."""

    url: str  # card://<company_id>
    text: str


class TaxonomyNode(BaseModel):
    id: str
    name: str
    definition: str = ""
    inclusion_rule: str = ""
    children: list[TaxonomyNode] = Field(default_factory=list)


class FrozenTaxonomy(BaseModel):
    version: int
    nodes: list[TaxonomyNode]
    source: str = "proposed"
    degraded: bool = False
    frozen_at: datetime = Field(default_factory=now)

    def leaves(self) -> list[TaxonomyNode]:
        out: list[TaxonomyNode] = []

        def walk(n: TaxonomyNode) -> None:
            if n.children:
                for c in n.children:
                    walk(c)
            else:
                out.append(n)

        for n in self.nodes:
            walk(n)
        return out

    def leaf_ids(self) -> list[str]:
        return [n.id for n in self.leaves()]

    def parent_of(self, leaf_id: str) -> str:
        return leaf_id.split(".")[0]


def leaf_choice_model(leaf_ids: list[str], name: str = "LeafChoice") -> type[BaseModel]:
    """Enum-constrained classifier output built from the frozen taxonomy's leaf IDs."""
    leaf_t = Literal[tuple(leaf_ids)]  # type: ignore[valid-type]
    return create_model(
        name,
        leaf_id=(leaf_t, ...),
        alt_leaf_id=(leaf_t | None, None),
        confidence=(float, Field(ge=0, le=1)),
        rationale=(str, Field(max_length=400)),
    )


class ClassificationResult(BaseModel):
    company_id: str
    taxonomy_version: int
    leaf_id: str
    alt_leaf_id: str | None = None
    confidence: float
    rationale: str = ""
    knn_agreement: bool | None = None
    pass_used: Literal["primary", "second_pass", "unclassified", "correction"] = "primary"


class SubScore(BaseModel):
    score: int | None = Field(default=None, ge=1, le=5)
    evidence: list[Evidence] = Field(default_factory=list)
    rationale: str = ""


class BusinessModelAssessment(BaseModel):
    company_id: str
    taxonomy_version: int
    primary_model: BusinessModelEnum
    secondary_model: BusinessModelEnum | None = None
    sustainability: SubScore
    market_size: SubScore
    capital_efficiency: SubScore


class Competitor(BaseModel):
    name: str
    domain: str
    relation: Literal["same_node_peer", "search"] = "search"
    source: str = ""


class CompetitorSet(BaseModel):
    company_id: str
    taxonomy_version: int
    competitors: list[Competitor] = Field(default_factory=list)
    differentiation: SubScore = Field(default_factory=SubScore)


class Claim(BaseModel):
    text: str = Field(max_length=300)
    evidence: list[Evidence] = Field(min_length=1)


class Opinion(BaseModel):
    company_id: str
    taxonomy_version: int
    bull_points: list[Claim] = Field(default_factory=list)
    bear_points: list[Claim] = Field(default_factory=list)
    risks: list[Claim] = Field(default_factory=list)
    sub_scores: dict[str, SubScore] = Field(default_factory=dict)
    vc_score: int | None = None
    label: str = ""


class AgentResult(BaseModel):
    status: Literal["ok", "ok_degraded", "needs_review", "unresolvable", "failed", "skipped_budget"]
    output: Any = None
    degraded: bool = False
    reason_codes: list[str] = Field(default_factory=list)
    cost_usd: float = 0.0
    tokens: int = 0
    evidence_refs: list[str] = Field(default_factory=list)
