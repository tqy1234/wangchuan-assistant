from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator


class WorkflowProblem(ValueError):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


class SourceInfo(BaseModel):
    model_config = ConfigDict(extra="allow")
    filename: str = Field(min_length=1, max_length=255)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    width: int = Field(gt=0, le=20000)
    height: int = Field(gt=0, le=20000)
    byte_size: int = Field(gt=0, le=20 * 1024 * 1024)
    page_type: Literal["bp_complete"]


class Coordinates(BaseModel):
    origin: Literal["top_left"]
    unit: Literal["original_image_pixels"]
    bbox_format: Literal["xyxy"]
    right_bottom_exclusive: Literal[True]


class LayoutInfo(BaseModel):
    type: Literal["five_pick_completed"]
    confirmed_for_sample: Literal[True]
    my_screen_side: Literal["left", "right"] | None
    order_source: Literal["user_confirmed_layout"]


class SlotLabel(BaseModel):
    model_config = ConfigDict(extra="allow")
    slot_id: str = Field(min_length=1, max_length=80)
    screen_side: Literal["left", "right"]
    slot_index: int = Field(ge=1, le=5)
    side: Literal["me", "opponent"] | None
    pick_index: int = Field(ge=1, le=5)
    bbox_px: tuple[StrictInt, StrictInt, StrictInt, StrictInt]
    geometry_confirmed: Literal[True]
    character_id: UUID | None
    character_name: str | None = Field(max_length=80)
    skin: str | None = Field(default=None, max_length=2000)
    annotation_status: Literal["confirmed", "confirmed_unknown"]
    label_source: Literal["manual_ui"]
    note: str | None = Field(default=None, max_length=4000)
    template_enabled: Literal[False] = False


class ReviewedAnnotation(BaseModel):
    model_config = ConfigDict(extra="allow")
    schema_version: Literal[1]
    case_id: str = Field(min_length=1, max_length=160)
    annotation_status: Literal["human_labeled", "reviewed_with_unknowns"]
    source: SourceInfo
    coordinate_system: Coordinates
    layout: LayoutInfo
    slots: list[SlotLabel] = Field(min_length=10, max_length=10)

    @model_validator(mode="after")
    def validate_labels(self):
        positions = {(s.screen_side, s.slot_index) for s in self.slots}
        expected = {(side, index) for side in ("left", "right") for index in range(1, 6)}
        if positions != expected or len({s.slot_id for s in self.slots}) != 10:
            raise ValueError("标注必须恰好覆盖左右各五个不同槽位")
        for slot in self.slots:
            if slot.slot_id != f"screen_{slot.screen_side}_{slot.slot_index}":
                raise ValueError("槽位 ID 与屏幕位置不一致")
            x0, y0, x1, y1 = slot.bbox_px
            if not (0 <= x0 < x1 <= self.source.width and 0 <= y0 < y1 <= self.source.height):
                raise ValueError(f"{slot.slot_id} 裁剪框越界或无效")
            pick = 6 - slot.slot_index if slot.screen_side == "left" else slot.slot_index
            side = None if self.layout.my_screen_side is None else ("me" if slot.screen_side == self.layout.my_screen_side else "opponent")
            if slot.pick_index != pick or slot.side != side:
                raise ValueError(f"{slot.slot_id} 选序或我方侧映射不一致")
            if slot.annotation_status == "confirmed":
                if slot.character_id is None or not slot.character_name:
                    raise ValueError("已确认身份必须同时提供名士 ID 与名称")
            elif slot.character_id is not None or slot.character_name is not None or not (slot.note or "").strip():
                raise ValueError("未知身份须留空名士并填写原因")
        if self.annotation_status == "human_labeled" and any(s.annotation_status != "confirmed" for s in self.slots):
            raise ValueError("human_labeled 状态不能包含未知身份")
        return self
