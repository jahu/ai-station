import base64
import io
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from ai_station_runner.inference_contract import ChatCompletion, OwnedCompletion
from PIL import Image
from pydantic import ValidationError


def completion(**fields):
    return ChatCompletion.model_validate(
        {"model": "fixture-local", "messages": [{"role": "user", "content": "Hello"}], **fields}
    )


def tool(name="time"):
    return {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}


def test_stream_options_and_native_tool_history_round_trip():
    arguments = '{"zone":"Europe/Warsaw"}'
    history = [
        {"role": "system", "content": "Use the clock if needed"},
        {"role": "user", "content": [{"type": "text", "text": "What time is it?"}]},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "clock_1", "type": "function", "function": {"name": "time", "arguments": arguments}}
            ],
        },
        {"role": "tool", "content": "14:00", "tool_call_id": "clock_1"},
    ]
    request = completion(
        messages=history, tools=[tool()], stream=True, stream_options={"include_usage": True}, max_tokens=50
    )
    owned = OwnedCompletion(
        request_id=uuid4(),
        deadline=datetime.now(UTC) + timedelta(seconds=60),
        request=request,
        context_size=4096,
        output_limit=50,
    )
    wire = owned.model_dump(mode="json", exclude_none=True, by_alias=True)
    assistant, result = wire["request"]["messages"][2:]
    assert assistant["tool_calls"][0]["function"]["arguments"] == arguments
    assert result["tool_call_id"] == assistant["tool_calls"][0]["id"]
    assert request.stream_options.include_usage


def test_hermes_replayed_reasoning_aliases_normalize_before_tool_results():
    request = completion(
        messages=[
            {"role": "user", "content": "Check the clock."},
            {
                "role": "assistant",
                "content": "",
                "reasoning": "A tool can answer this.",
                "reasoning_content": "A tool can answer this.",
                "tool_calls": [
                    {"id": "clock_1", "type": "function", "function": {"name": "time", "arguments": "{}"}}
                ],
            },
            {"role": "tool", "content": "14:00", "tool_call_id": "clock_1"},
        ],
        tools=[tool()],
    )
    assistant = request.model_dump(mode="json")["messages"][1]
    assert assistant["reasoning_content"] == "A tool can answer this."
    assert "reasoning" not in assistant
    alternate = {"role": "assistant", "content": "Hello", "reasoning": "A single spelling also works."}
    assert completion(messages=[alternate]).messages[0].reasoning_content == alternate["reasoning"]
    with pytest.raises(ValidationError, match="Assistant reasoning fields disagree"):
        completion(messages=[{**alternate, "reasoning_content": "Different value"}])


@pytest.mark.parametrize(
    "change",
    [
        {"extra_body": {"gpu": "auto"}},
        {"store": True},
        {"n": 2},
        {"temperature": float("nan")},
        {"stream_options": {"include_usage": True}},
        {"tools": [tool(), tool()]},
        {"tools": [tool()], "tool_choice": {"type": "function", "function": {"name": "another"}}},
        {"tools": [tool()], "response_format": {"type": "json_object"}},
        {"max_tokens": 1, "max_completion_tokens": 1},
        {"messages": [{"role": "tool", "content": "orphan", "tool_call_id": "not_requested"}]},
    ],
)
def test_invalid_or_unimplemented_fields_fail_closed(change):
    with pytest.raises(ValidationError):
        completion(**change)


def test_schema_does_not_allow_remote_resolution_and_owned_output_cannot_be_increased():
    with pytest.raises(ValidationError, match="inside the submitted schema"):
        completion(
            response_format={
                "type": "json_schema",
                "json_schema": {"name": "test", "schema": {"$ref": "https://example.test/schema"}},
            }
        )
    with pytest.raises(ValidationError, match="admitted context"):
        OwnedCompletion(
            request_id=uuid4(),
            deadline=datetime.now(UTC) + timedelta(seconds=60),
            request=completion(max_tokens=32),
            context_size=4096,
            output_limit=64,
        )


def inline_image(fmt="PNG", size=(10, 10)):
    buffer = io.BytesIO()
    Image.new("RGB", size=size).save(buffer, format=fmt)
    return base64.b64encode(buffer.getvalue()).decode()


def image_request(url):
    return completion(
        messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}]
    )


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
def test_accepts_verified_inline_supported_images(fmt):
    assert image_request(f"data:image/{fmt.lower()};base64,{inline_image(fmt)}").has_images


@pytest.mark.parametrize(
    "url",
    [
        "https://example.test/picture.png",
        "file:///etc/hostname",
        "data:image/svg+xml;base64,YQ==",
        "data:image/jpeg;base64,YQ==",
        "data:image/jpeg;base64,bad encoding",
    ],
)
def test_rejects_external_paths_and_unverified_inline_images(url):
    with pytest.raises(ValidationError):
        image_request(url)


def test_rejects_actual_image_with_misleading_media_type_or_dimensions():
    with pytest.raises(ValidationError):
        image_request(f"data:image/jpeg;base64,{inline_image()}")
    with pytest.raises(ValidationError):
        image_request(f"data:image/png;base64,{inline_image(size=(2001, 2000))}")


def test_mcp_tool_can_preserve_bounded_local_schema_definitions():
    schema = {
        "type": "object",
        "$defs": {"Preferences": {"type": "object", "properties": {"model": {"type": "string"}}}},
        "properties": {"preferences": {"$ref": "#/$defs/Preferences"}},
    }
    request = completion(tools=[{"type": "function", "function": {"name": "chat", "parameters": schema}}])
    assert request.tools[0].function.parameters == schema
    schema["$defs"]["Preferences"] = {"$ref": "#/$defs/Preferences"}
    with pytest.raises(ValidationError, match="Recursive"):
        completion(tools=[{"type": "function", "function": {"name": "chat", "parameters": schema}}])
