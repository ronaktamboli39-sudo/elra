"""JSON Schemas for every structured LLM call the investigation loop makes.

These are plain (lower-case) JSON Schema dicts; rca.llm's adapters are
responsible for converting them into whatever dialect a given provider's
structured-output feature expects. Keeping them here (rather than inline
in investigate.py) makes the agent's "API surface" with the LLM explicit
and easy to unit test independently.
"""
from __future__ import annotations

from ..contracts import Category

_CATEGORY_VALUES = [c.value for c in Category]

HYPOTHESIS_STATUS_VALUES = ["untested", "open", "confirmed", "rejected"]

# ---------------------------------------------------------------------------
# 1. Orient: pick a handful of initial tool calls to map the territory.
# ---------------------------------------------------------------------------
ORIENT_SCHEMA = {
    "type": "object",
    "properties": {
        "calls": {
            "type": "array",
            "minItems": 1,
            "maxItems": 5,
            "items": {
                "type": "object",
                "properties": {
                    "tool": {"type": "string"},
                    "args": {"type": "object"},
                    "reason": {"type": "string"},
                },
                "required": ["tool", "args", "reason"],
            },
        }
    },
    "required": ["calls"],
}

# ---------------------------------------------------------------------------
# 2. Hypothesis generation: at least 4 competing explanations.
# ---------------------------------------------------------------------------
HYPOTHESES_SCHEMA = {
    "type": "object",
    "properties": {
        "hypotheses": {
            "type": "array",
            "minItems": 4,
            "items": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "enum": _CATEGORY_VALUES},
                    "statement": {"type": "string"},
                    "suspected_asset": {"type": "string"},
                    "is_null_hypothesis": {
                        "type": "boolean",
                        "description": (
                            "true iff this hypothesis says the signal is not a fault at all "
                            "(e.g. a legitimate business change, seasonality, or noise) and "
                            "nothing needs fixing"
                        ),
                    },
                },
                "required": ["category", "statement", "suspected_asset", "is_null_hypothesis"],
            },
        }
    },
    "required": ["hypotheses"],
}

# ---------------------------------------------------------------------------
# 3. Next action: the single most discriminating tool call, or "done".
# ---------------------------------------------------------------------------
NEXT_ACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "done": {
            "type": "boolean",
            "description": "true if no further tool call would usefully discriminate between hypotheses",
        },
        "tool": {"type": "string", "description": "tool name; empty string if done is true"},
        "args": {"type": "object"},
        "reason": {"type": "string"},
        "target_hypothesis_ids": {
            "type": "array",
            "items": {"type": "string"},
            "description": "ids of the hypotheses this call is meant to help confirm or reject",
        },
    },
    "required": ["done", "tool", "args", "reason", "target_hypothesis_ids"],
}

# ---------------------------------------------------------------------------
# 4. Update: fold new evidence into hypothesis statuses.
# ---------------------------------------------------------------------------
UPDATE_SCHEMA = {
    "type": "object",
    "properties": {
        "updates": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "status": {"type": "string", "enum": HYPOTHESIS_STATUS_VALUES},
                    "supporting_add": {"type": "array", "items": {"type": "string"}},
                    "contradicting_add": {"type": "array", "items": {"type": "string"}},
                    "note": {"type": "string"},
                    "category": {"type": "string", "enum": _CATEGORY_VALUES,
                                 "description": "only to correct the category"},
                    "suspected_asset": {"type": "string",
                                        "description": "only to correct where the fault originates"},
                },
                "required": ["id", "status", "supporting_add", "contradicting_add", "note"],
            },
        },
        "new_hypotheses": {
            "type": "array",
            "description": "explanations the evidence suggests that are not listed yet",
            "items": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "enum": _CATEGORY_VALUES},
                    "statement": {"type": "string"},
                    "suspected_asset": {"type": "string"},
                },
                "required": ["category", "statement", "suspected_asset"],
            },
        },
    },
    "required": ["updates"],
}

# ---------------------------------------------------------------------------
# 5. Skeptic: try to falsify the leading hypothesis.
# ---------------------------------------------------------------------------
SKEPTIC_SCHEMA = {
    "type": "object",
    "properties": {
        "attempt_falsification": {"type": "boolean"},
        "tool": {"type": "string"},
        "args": {"type": "object"},
        "reason": {"type": "string"},
    },
    "required": ["attempt_falsification", "tool", "args", "reason"],
}

# ---------------------------------------------------------------------------
# 6. Finalize: narrative fields for the Diagnosis.
# ---------------------------------------------------------------------------
FINALIZE_SCHEMA = {
    "type": "object",
    "properties": {
        "what": {"type": "string"},
        "why": {"type": "string"},
        "causal_chain": {
            "type": "array",
            "description": "ordered steps from root cause to symptom, each citing evidence ids",
            "items": {"type": "object",
                      "properties": {"step": {"type": "string"},
                                     "evidence_ids": {"type": "array", "items": {"type": "string"}}},
                      "required": ["step", "evidence_ids"]},
        },
        "root_change_id": {"type": "string", "description": "empty string if none applies"},
        "suggested_fix": {"type": "string"},
        "missing_information": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["what", "why", "root_change_id", "suggested_fix", "missing_information"],
}
