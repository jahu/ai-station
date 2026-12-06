import asyncio
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from ai_station_runner.inference_contract import ChatCompletion, OwnedCompletion
from ai_station_runner.llama_inference import check_context, completion_events, completion_json, payload_for
from fastapi import HTTPException


def request(**changes):
    return OwnedCompletion(
        request_id=uuid4(),
        deadline=datetime.now(UTC) + timedelta(seconds=60),
        request=ChatCompletion.model_validate(
            {"model": "station-local", "messages": [{"role": "user", "content": "Hello"}], **changes}
        ),
        context_size=4096,
        output_limit=120,
    )


def test_native_template_preflight_uses_the_exact_payload_and_output_budget():
    async def verify():
        payload = payload_for("runtime", request(stream=True, temperature=0.25))
        observed = []

        def upstream(call):
            if call.url.path == "/slots":
                return httpx.Response(200, json=[{"n_ctx": 4096, "is_processing": False}])
            assert call.url.path == "/v1/chat/completions/input_tokens"
            observed.append(json.loads(call.content))
            return httpx.Response(200, json={"input_tokens": 4000})

        async with httpx.AsyncClient(
            base_url="http://llama", transport=httpx.MockTransport(upstream)
        ) as client:
            with pytest.raises(HTTPException, match="exceed this model's context") as error:
                await check_context(client, payload, 4096)
        assert error.value.status_code == 400
        assert observed == [payload] and observed[0]["cache_prompt"] is False
        assert observed[0]["max_tokens"] == 120

    asyncio.run(verify())


def test_named_tool_is_the_only_required_native_tool():
    def tool(name):
        return {"type": "function", "function": {"name": name}}

    payload = payload_for(
        "runtime",
        request(
            tools=[tool("one"), tool("two")], tool_choice={"type": "function", "function": {"name": "two"}}
        ),
    )
    assert payload["model"] == "runtime"
    assert payload["tool_choice"] == "required"
    assert payload["tools"] == [tool("two")]


def event(choice, **extra):
    return {
        "object": "chat.completion.chunk",
        "model": "internal-runtime",
        "created": 123,
        "id": "chatcmpl-fixture",
        "choices": [choice] if choice is not None else [],
        **extra,
    }


def sse(data):
    return b"data: " + json.dumps(data).encode() + b"\n\n"


class NativeStream(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = iter(chunks)
        self.reads = 0

    async def __aiter__(self):
        for chunk in self.chunks:
            self.reads += 1
            yield chunk


def test_native_tool_argument_and_reasoning_chunks_arrive_before_the_stream_finishes():
    async def verify():
        first = event(
            {
                "index": 0,
                "delta": {
                    "reasoning_content": "read the clock",
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "clock",
                            "type": "function",
                            "function": {"name": "time", "arguments": "{"},
                        }
                    ],
                },
                "finish_reason": None,
            }
        )
        final = event(
            {
                "index": 0,
                "delta": {"tool_calls": [{"index": 0, "function": {"arguments": "}"}}]},
                "finish_reason": "tool_calls",
            }
        )
        usage = event(None, usage={"prompt_tokens": 15, "completion_tokens": 8, "total_tokens": 23})
        first_bytes = sse(first)
        upstream = NativeStream(
            [first_bytes[:20], first_bytes[20:], sse(final), sse(usage), b"data: [DONE]\n\n"]
        )
        response = httpx.Response(200, stream=upstream)
        stream = completion_events(response, "station-local")
        assert json.loads((await anext(stream))[6:]) == {**first, "model": "station-local"}
        assert upstream.reads == 2  # The underlying socket has not read the final chunk.
        remaining = [chunk async for chunk in stream]
        assert [json.loads(chunk[6:]) for chunk in remaining[:-1]] == [
            {**final, "model": "station-local"},
            {**usage, "model": "station-local"},
        ]
        assert remaining[-1] == b"data: [DONE]\n\n"

    asyncio.run(verify())


@pytest.mark.parametrize("terminal", [b"", b"data: [DONE]\n\n"])
def test_partial_stream_is_never_treated_as_complete(terminal):
    async def verify():
        first = event({"index": 0, "delta": {"content": "part"}, "finish_reason": None})
        result = completion_events(
            httpx.Response(200, stream=NativeStream([sse(first), terminal])), "station-local"
        )
        assert b"part" in await anext(result)
        with pytest.raises(ValueError, match="ended"):
            await anext(result)

    asyncio.run(verify())


def test_non_streaming_preserves_the_native_tool_call_and_reports_alias():
    async def verify():
        native = {
            "id": "chatcmpl-fixture",
            "model": "internal-runtime",
            "object": "chat.completion",
            "created": 123,
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "tool_calls": [
                            {
                                "id": "clock",
                                "type": "function",
                                "function": {"name": "time", "arguments": "{}"},
                            }
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            ],
            "internal_path": "/model",
        }
        result = await completion_json(httpx.Response(200, json=native), "station-local")
        assert result["model"] == "station-local"
        assert result["choices"] == native["choices"]
        assert "internal_path" not in result

    asyncio.run(verify())


def test_native_reasoning_effort_has_an_explicit_bounded_token_budget():
    disabled = payload_for("runtime", request(reasoning_effort="none"))
    minimal = payload_for("runtime", request(reasoning_effort="minimal"))
    assert disabled["chat_template_kwargs"] == {"enable_thinking": False}
    assert disabled["reasoning_budget_tokens"] == 0
    assert minimal["chat_template_kwargs"] == {"enable_thinking": True}
    assert minimal["reasoning_budget_tokens"] == 64
    with pytest.raises(ValueError, match="output limit does not leave room"):
        request(reasoning_effort="high")
