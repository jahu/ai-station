"""Bounded OpenAI request fields shared by the gateway and the private Runner."""

from __future__ import annotations

import base64
import binascii
import io
import json
import re
from typing import Annotated, Literal
from uuid import UUID

from PIL import Image
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator

# GGML_CUDA_MAX_DEVICES in the pinned llama.cpp CUDA image (aa39d7a3).
PINNED_LLAMA_CUDA_DEVICE_LIMIT = 16
MAX_BODY_BYTES = 8 * 1024**2
REASONING_TOKEN_BUDGETS = {"minimal": 64, "low": 128, "medium": 256, "high": 512}
MIN_FINAL_TOKENS = 32
MAX_IMAGE_BYTES = 2 * 1024**2
MAX_IMAGE_PIXELS = 4_000_000
MAX_IMAGES = 4
MAX_TEXT_CHARS = 1_048_576
MAX_SCHEMA_BYTES = 128 * 1024

FunctionName = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]
CallId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,128}$")]
Text = Annotated[str, Field(max_length=MAX_TEXT_CHARS)]
Stop = Annotated[str, Field(min_length=1, max_length=256)]
IMAGE_TYPE = re.compile(r"data:image/(png|jpeg|webp);base64,")


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class TextPart(Contract):
    type: Literal["text"]
    text: Text


class ImageData(Contract):
    url: str = Field(max_length=4 * ((MAX_IMAGE_BYTES + 2) // 3) + 32)
    detail: Literal["auto"] = "auto"

    @field_validator("url")
    @classmethod
    def validate_image(cls, url):
        match = IMAGE_TYPE.match(url)
        if match is None:
            raise ValueError("Provide inline PNG, JPEG or WebP data. Image URLs and paths are disabled.")
        try:
            data = base64.b64decode(url[match.end() :], validate=True)
            if len(data) > MAX_IMAGE_BYTES:
                raise ValueError
            expected_format = match[1].upper()
            with Image.open(io.BytesIO(data), formats=[expected_format]) as image:
                if image.width * image.height > MAX_IMAGE_PIXELS or getattr(image, "is_animated", False):
                    raise ValueError
                image.verify()
            with Image.open(io.BytesIO(data), formats=[expected_format]) as image:
                image.load()
        except (binascii.Error, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            raise ValueError("Image data is invalid or exceeds 2 MiB or 4 megapixels") from None
        return url


class ImagePart(Contract):
    type: Literal["image_url"]
    image_url: ImageData


class TextMessage(Contract):
    role: Literal["system", "user"]
    content: Text | list[Annotated[TextPart | ImagePart, Field(discriminator="type")]] = Field()
    name: FunctionName | None = None

    @model_validator(mode="after")
    def check_parts(self):
        if isinstance(self.content, list) and (
            not 1 <= len(self.content) <= 16
            or self.role != "user"
            and any(isinstance(part, ImagePart) for part in self.content)
        ):
            raise ValueError("Use 1–16 content parts. Only user messages may include images.")
        return self


class FunctionCall(Contract):
    name: FunctionName
    arguments: Annotated[str, Field(max_length=65536)]

    @field_validator("arguments")
    @classmethod
    def check_arguments(cls, value):
        try:
            if isinstance(json.loads(value, parse_constant=_invalid_constant), dict):
                return value
        except (ValueError, RecursionError):
            pass
        raise ValueError("Tool call arguments must be a JSON object encoded as a string")


class ToolCall(Contract):
    id: CallId
    type: Literal["function"]
    function: FunctionCall


class AssistantMessage(Contract):
    role: Literal["assistant"]
    content: Text | None = None
    name: FunctionName | None = None
    tool_calls: list[ToolCall] | None = Field(default=None, max_length=32)
    reasoning_content: Text | None = None

    @model_validator(mode="before")
    @classmethod
    def normalize_reasoning(cls, value):
        # Hermes replays identical data under both OpenAI-compatible spellings.
        if not isinstance(value, dict) or "reasoning" not in value:
            return value
        message = value.copy()
        reasoning = message.pop("reasoning")
        canonical = message.get("reasoning_content")
        if reasoning is not None and canonical is not None and reasoning != canonical:
            raise ValueError("Assistant reasoning fields disagree")
        message["reasoning_content"] = reasoning if canonical is None else canonical
        return message

    @model_validator(mode="after")
    def check_content(self):
        if self.content is None and not self.tool_calls and not self.reasoning_content:
            raise ValueError("An assistant message requires text or a tool call")
        return self


class ToolMessage(Contract):
    role: Literal["tool"]
    content: Text
    tool_call_id: CallId
    name: FunctionName | None = None


Message = Annotated[TextMessage | AssistantMessage | ToolMessage, Field(discriminator="role")]


def _invalid_constant(_):
    raise ValueError("Non-finite JSON number")


def _schema_target(root, reference):
    if not isinstance(reference, str) or not reference.startswith("#/") or len(reference) > 1024:
        raise ValueError("JSON schema references must stay inside the submitted schema")
    node = root
    for component in reference[2:].split("/"):
        key = component.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and key in node:
            node = node[key]
        elif isinstance(node, list) and key.isdecimal() and len(key) <= 5 and int(key) < len(node):
            node = node[int(key)]
        else:
            raise ValueError("JSON schema reference does not identify a submitted definition")
    if not isinstance(node, dict):
        raise ValueError("JSON schema reference must identify a schema object")
    return node


def _schema_size(value):
    stack = [(value, 1, frozenset())]
    count = 0
    while stack:
        item, depth, chain = stack.pop()
        count += 1
        if depth > 24 or count > 10000:
            raise ValueError("JSON schema nesting or complexity exceeds the limit")
        if isinstance(item, dict):
            if "$dynamicRef" in item or "$recursiveRef" in item:
                raise ValueError("Recursive JSON schema references are unsupported")
            if "$ref" in item:
                reference = item["$ref"]
                target = _schema_target(value, reference)
                if reference in chain:
                    raise ValueError("Recursive JSON schema references are unsupported")
                stack.append((target, depth + 1, chain | {reference}))
            stack.extend((child, depth + 1, chain) for child in item.values())
        elif isinstance(item, list):
            stack.extend((child, depth + 1, chain) for child in item)
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode())


class ToolFunction(Contract):
    name: FunctionName
    description: str | None = Field(default=None, max_length=8000)
    parameters: dict[str, JsonValue] | None = None
    strict: bool | None = None


class Tool(Contract):
    type: Literal["function"]
    function: ToolFunction


class NamedFunction(Contract):
    name: FunctionName


class NamedTool(Contract):
    type: Literal["function"]
    function: NamedFunction


class FormatSchema(Contract):
    name: FunctionName
    description: str | None = Field(default=None, max_length=2000)
    json_schema: dict[str, JsonValue] = Field(alias="schema")
    strict: bool | None = None


class ResponseFormat(Contract):
    type: Literal["text", "json_object", "json_schema"]
    json_schema: FormatSchema | None = None

    @model_validator(mode="after")
    def match_format(self):
        if (self.type == "json_schema") != (self.json_schema is not None):
            raise ValueError("Include a schema only with response format json_schema")
        return self


class StreamOptions(Contract):
    include_usage: bool = False


class ChatCompletion(Contract):
    model: str = Field(min_length=1, max_length=100)
    messages: list[Message] = Field(min_length=1, max_length=512)
    stream: bool = False
    stream_options: StreamOptions | None = None
    temperature: float | None = Field(default=None, ge=0, le=2, allow_inf_nan=False)
    top_p: float | None = Field(default=None, gt=0, le=1, allow_inf_nan=False)
    max_tokens: int | None = Field(default=None, ge=1, le=262144)
    max_completion_tokens: int | None = Field(default=None, ge=1, le=262144)
    stop: Stop | list[Stop] | None = None
    seed: int | None = Field(default=None, ge=-(2**31), le=2**31 - 1)
    n: Literal[1] = 1
    tools: list[Tool] | None = Field(default=None, max_length=64)
    tool_choice: Literal["none", "auto", "required"] | NamedTool | None = None
    parallel_tool_calls: bool | None = None
    response_format: ResponseFormat | None = None
    reasoning_effort: Literal["none", "minimal", "low", "medium", "high"] | None = None
    store: Literal[False] = False

    @property
    def reasoning_budget(self):
        return REASONING_TOKEN_BUDGETS.get(self.reasoning_effort, 0)

    @property
    def output_limit(self):
        return self.max_completion_tokens or self.max_tokens

    @property
    def has_images(self):
        return any(
            isinstance(part, ImagePart)
            for message in self.messages
            if isinstance(message.content, list)
            for part in message.content
        )

    @model_validator(mode="after")
    def request_semantics(self):
        if self.stream_options is not None and not self.stream:
            raise ValueError("Stream options require streaming")
        if self.max_completion_tokens is not None and self.max_tokens is not None:
            raise ValueError("Use one output token limit")
        if isinstance(self.stop, list) and not 1 <= len(self.stop) <= 4:
            raise ValueError("Provide at most four stop sequences")
        tools = self.tools or []
        names = {tool.function.name for tool in tools}
        if len(names) != len(tools):
            raise ValueError("Tool names must be distinct")
        if isinstance(self.tool_choice, NamedTool) and self.tool_choice.function.name not in names:
            raise ValueError("The chosen tool must be declared")
        if not tools and (self.tool_choice == "required" or self.parallel_tool_calls):
            raise ValueError("Tools are required for the selected tool call settings")
        if tools and self.response_format and self.response_format.type != "text":
            raise ValueError("Choose either tools or structured output for this request")
        schemas = [tool.function.parameters for tool in tools if tool.function.parameters is not None]
        if self.response_format and self.response_format.json_schema:
            schemas.append(self.response_format.json_schema.json_schema)
        if sum(_schema_size(schema) for schema in schemas) > MAX_SCHEMA_BYTES:
            raise ValueError("Tool and response schemas exceed 128 KiB")
        self.check_history()
        return self

    def check_history(self):
        text_size = images = 0
        pending = set()
        for message in self.messages:
            if isinstance(message, ToolMessage):
                if message.tool_call_id not in pending:
                    raise ValueError("Tool results must match an outstanding assistant tool call")
                pending.remove(message.tool_call_id)
            elif pending:
                raise ValueError("Supply all tool results before the next assistant or user message")
            if isinstance(message.content, list):
                for part in message.content:
                    if isinstance(part, ImagePart):
                        images += 1
                    else:
                        text_size += len(part.text)
            else:
                text_size += len(message.content or "")
            if isinstance(message, AssistantMessage):
                text_size += len(message.reasoning_content or "")
                for tool_call in message.tool_calls or ():
                    if tool_call.id in pending:
                        raise ValueError("Tool call IDs in one assistant message must be distinct")
                    pending.add(tool_call.id)
                    text_size += len(tool_call.function.arguments)
        if pending:
            raise ValueError("Supply all outstanding tool results before requesting a completion")
        if images > MAX_IMAGES or text_size > MAX_TEXT_CHARS:
            raise ValueError("Message history exceeds the input limit")


class OwnedCompletion(Contract):
    """The control plane supplies the exact admitted runtime context and token limit."""

    request_id: UUID = Field(strict=False)
    deadline: AwareDatetime = Field(strict=False)
    request: ChatCompletion
    context_size: int = Field(ge=512, le=262144)
    output_limit: int = Field(ge=1, le=262144)

    @model_validator(mode="after")
    def enforce_output_limit(self):
        if self.output_limit >= self.context_size or (
            self.request.output_limit is not None and self.request.output_limit != self.output_limit
        ):
            raise ValueError("Output exceeds the admitted context limit")
        if (
            self.request.reasoning_budget
            and self.output_limit < self.request.reasoning_budget + MIN_FINAL_TOKENS
        ):
            raise ValueError("The output limit does not leave room for the selected reasoning effort")
        return self
