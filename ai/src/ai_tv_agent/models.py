from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

FLAG_VALUES = (
    "age_concern",
    "missing_metadata",
    "low_information",
    "possible_spam",
    "adult_content",
    "other",
)
Flag = Literal[
    "age_concern",
    "missing_metadata",
    "low_information",
    "possible_spam",
    "adult_content",
    "other",
]
Confidence = Literal["low", "medium", "high"]
FeedbackLabel = Literal["like", "dislike", "skip"]
FEEDBACK_LABELS = ("like", "dislike", "skip")
CONFIDENCE_ORDER = {"low": 0, "medium": 1, "high": 2}
Topic = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)
]


class EvaluationItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str = Field(min_length=1, max_length=160)
    score: int = Field(ge=0, le=100)
    confidence: Confidence
    topics: list[Topic] = Field(default_factory=list, max_length=5)
    reason: str = Field(min_length=1, max_length=500)
    flags: list[Flag] = Field(default_factory=list, max_length=8)


class EvaluationBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evaluations: list[EvaluationItem] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def unique_ids(self) -> "EvaluationBatch":
        ids = [item.candidate_id for item in self.evaluations]
        if len(ids) != len(set(ids)):
            raise ValueError("candidate_id повторяются")
        return self
