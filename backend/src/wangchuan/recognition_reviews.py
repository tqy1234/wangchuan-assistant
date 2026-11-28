from __future__ import annotations

import json
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, StrictInt, model_validator

from .annotation_models import RecognitionReview, RecognitionRun
from .annotation_types import WorkflowProblem
from .database import Database
from .models import Character
from .recognition_view import run_detail


class ReviewSubmission(BaseModel):
    slot_id: str = Field(min_length=1, max_length=80)
    expected_revision: StrictInt = Field(ge=0)
    outcome: Literal["confirmed", "unknown"]
    character_id: UUID | None
    note: str = Field(default="", max_length=4000)
    bbox_reviewed: Literal[True]

    @model_validator(mode="after")
    def check_identity(self):
        if self.outcome == "confirmed" and self.character_id is None:
            raise ValueError("确认身份须选择名士")
        if self.outcome == "unknown" and (self.character_id is not None or not self.note.strip()):
            raise ValueError("未知身份须清空名士并填写原因")
        return self


def save_review(db: Database, run_id: str, submission: ReviewSubmission) -> dict:
    with db.write() as session:
        run = session.get(RecognitionRun, run_id)
        if run is None:
            raise WorkflowProblem("识图实验不存在", 404)
        if run.status != "succeeded":
            raise WorkflowProblem("实验尚未完成，不能复核", 409)
        if run.revision != submission.expected_revision:
            raise WorkflowProblem("复核记录已有更新，请刷新后重新核对", 409)
        if not any(row["slot_id"] == submission.slot_id for row in json.loads(run.result_json)["slots"]):
            raise WorkflowProblem("槽位不属于本次实验")
        character_id = str(submission.character_id) if submission.character_id else None
        if character_id and session.get(Character, character_id) is None:
            raise WorkflowProblem("所选名士不在目录中")
        run.revision += 1
        session.add(RecognitionReview(run_id=run_id, slot_id=submission.slot_id, revision=run.revision,
            character_id=character_id, outcome=submission.outcome, note=submission.note.strip() or None,
            bbox_reviewed=True))
        session.flush()
        result = run_detail(session, run_id)
    return result
