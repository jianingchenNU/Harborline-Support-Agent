"""Model enrichment of a normalized message: image description and English working text.

Constitution IV: the image goes to the model as a content block next to a fixed instruction
(no email text); text to translate travels only inside one `<untrusted_email>` block in the
human message. System prompts come from the prompt files. Failures propagate: the caller
decides (constitution VIII), nothing is made up here.
"""

from __future__ import annotations

import base64
from typing import Any, Literal

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, field_validator

from agent.prompt_files import load_prompt
from agent.untrusted import wrap_untrusted

MAX_DESCRIPTION_CHARS = 300
VISION_INSTRUCTION = "Describe the attached image."


class VisionSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: Literal["damage", "document", "other"]
    description: str

    @field_validator("description", mode="before")
    @classmethod
    def _truncate(cls, value: Any) -> Any:
        return value[:MAX_DESCRIPTION_CHARS] if isinstance(value, str) else value


class Translation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text_en: str


async def describe_image(model: BaseChatModel, *, data: bytes, mime: str) -> VisionSummary:
    """One model call; raises when the model fails or answers outside the schema."""
    messages = [
        SystemMessage(content=load_prompt("vision_summary").text),
        HumanMessage(
            content=[
                {"type": "text", "text": VISION_INSTRUCTION},
                {
                    "type": "image",
                    "base64": base64.b64encode(data).decode("ascii"),
                    "mime_type": mime,
                },
            ]
        ),
    ]
    result: Any = await model.with_structured_output(VisionSummary).ainvoke(messages)
    return VisionSummary.model_validate(result)


async def translate_to_english(model: BaseChatModel, text: str) -> str:
    """One model call; raises when the model fails or answers outside the schema."""
    messages = [
        SystemMessage(content=load_prompt("translate").text),
        HumanMessage(content=wrap_untrusted(text)),
    ]
    result: Any = await model.with_structured_output(Translation).ainvoke(messages)
    return Translation.model_validate(result).text_en


__all__ = [
    "MAX_DESCRIPTION_CHARS",
    "Translation",
    "VisionSummary",
    "describe_image",
    "translate_to_english",
]
