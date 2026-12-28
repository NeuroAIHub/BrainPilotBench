"""Messages and Responses conversion shared by isolated Bench clients.

Callers specify their own allowed tools for every request and keep reasoning
state for a single session. This module has no access to workspaces or API keys.
"""

from __future__ import annotations

import copy
import json
import re
import time
import uuid

MODEL = "deepseek-v4.1-flash"
SUPPORTED_MODELS = frozenset((MODEL, "glm-5.3", "kimi-k3.1-pro"))
MAX_OUTPUT = 32768
NAME = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
CALL_NAME = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")


class ProtocolError(ValueError):
    pass


def strict_json(data):
    def pairs(items):
        out = {}
        for k, v in items:
            if k in out:
                raise ProtocolError("duplicate JSON key")
            out[k] = v
        return out

    return json.loads(
        data,
        object_pairs_hook=pairs,
        parse_constant=lambda x: (_ for _ in ()).throw(ProtocolError("non-finite JSON")),
    )


def text_content(content):
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if not isinstance(content, list):
        raise ProtocolError("text content must be list/string")
    blocks = []
    for item in content:
        if not isinstance(item, dict):
            raise ProtocolError("invalid content block")
        kind = item.get("type")
        if kind in ("input_text", "output_text", "text") and isinstance(item.get("text"), str):
            blocks.append({"type": "text", "text": item["text"]})
        elif kind == "input_image":
            # Local rendered images only; never resolve arbitrary external image URLs.
            value = item.get("image_url")
            value = value.get("url") if isinstance(value, dict) else value
            if (
                not isinstance(value, str)
                or not value.startswith("data:image/")
                or ";base64," not in value
            ):
                raise ProtocolError("external image refused")
            header, data = value.split(";base64,", 1)
            mime = header[5:]
            if mime not in ("image/png", "image/jpeg", "image/webp", "image/gif"):
                raise ProtocolError("image format")
            blocks.append(
                {"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}}
            )
        elif kind in ("refusal",) and isinstance(item.get("refusal"), str):
            blocks.append({"type": "text", "text": item["refusal"]})
        else:
            raise ProtocolError("unsupported input block " + str(kind))
    return blocks


def translate_request(request, reasoning_cache=None, *, allowed_tools, model=MODEL):
    if model not in SUPPORTED_MODELS or not isinstance(request, dict) or request.get("model") != model:
        raise ProtocolError("unapproved model")
    if request.get("previous_response_id") or request.get("conversation") or request.get("background"):
        raise ProtocolError("stateful/background requests disabled")
    if request.get("store") not in (None, False):
        raise ProtocolError("provider storage disabled")
    tools = request.get("tools", [])
    if not isinstance(tools, list):
        raise ProtocolError("invalid tools")
    native_tools = []
    tool_kinds = {}
    for tool in tools:
        if not isinstance(tool, dict) or tool.get("type") not in ("function", "custom"):
            raise ProtocolError("server-side tools/namespaces disabled")
        name = tool.get("name")
        if (
            not isinstance(name, str)
            or not NAME.fullmatch(name)
            or name not in allowed_tools
            or name in tool_kinds
        ):
            raise ProtocolError("tool not allowlisted")
        kind = tool["type"]
        tool_kinds[name] = kind
        schema = (
            tool.get("parameters")
            if kind == "function"
            else {
                "type": "object",
                "properties": {"input": {"type": "string"}},
                "required": ["input"],
                "additionalProperties": False,
            }
        )
        if not isinstance(schema, dict):
            raise ProtocolError("missing function schema")
        desc = tool.get("description", "")
        if not isinstance(desc, str):
            raise ProtocolError("invalid tool description")
        if kind == "custom":
            desc += "\nReturn the entire raw tool input in the JSON string property input."
        native_tools.append({"name": name, "description": desc, "input_schema": schema})
    instructions = request.get("instructions", "")
    if not isinstance(instructions, str):
        raise ProtocolError("instructions must be text")
    system = [{"type": "text", "text": instructions}] if instructions else []
    inputs = request.get("input", [])
    if isinstance(inputs, str):
        inputs = [{"role": "user", "content": inputs}]
    if not isinstance(inputs, list):
        raise ProtocolError("input must be array")
    messages = []
    known_calls = {}
    thinking = reasoning_cache or {}

    def append(role, blocks):
        if not blocks:
            return
        if messages and messages[-1]["role"] == role:
            messages[-1]["content"].extend(blocks)
        else:
            messages.append({"role": role, "content": blocks})

    for item in inputs:
        if not isinstance(item, dict):
            raise ProtocolError("invalid input item")
        kind = item.get("type", "message")
        if kind == "message":
            role = item.get("role")
            blocks = text_content(item.get("content", []))
            if role in ("developer", "system"):
                system.extend(blocks)
            elif role in ("user", "assistant"):
                append(role, blocks)
            else:
                raise ProtocolError("unknown role")
        elif kind in ("function_call", "custom_tool_call"):
            name = item.get("name")
            cid = item.get("call_id")
            args = item.get("arguments") if kind == "function_call" else {"input": item.get("input")}
            if (
                not isinstance(name, str)
                or not CALL_NAME.fullmatch(name)
                or not isinstance(cid, str)
                or not cid
            ):
                raise ProtocolError("invalid call identity")
            if isinstance(args, str):
                try:
                    args = strict_json(args)
                except (ValueError, ProtocolError):
                    args = {"invalid_json_arguments": args}
            if not isinstance(args, dict):
                args = {"invalid_tool_arguments": args}
            known_calls[cid] = name
            append("assistant", [{"type": "tool_use", "id": cid, "name": name, "input": args}])
        elif kind in ("function_call_output", "custom_tool_call_output"):
            cid = item.get("call_id")
            if not isinstance(cid, str) or cid not in known_calls:
                raise ProtocolError("orphan tool output")
            content = item.get("output", "")
            blocks = text_content(content) if isinstance(content, (str, list)) else None
            if blocks is None:
                raise ProtocolError("invalid tool result")
            append("user", [{"type": "tool_result", "tool_use_id": cid, "content": blocks}])
        elif kind == "reasoning":
            cached = thinking.get(item.get("id"))
            if cached:
                append("assistant", [copy.deepcopy(cached)])
            elif item.get("encrypted_content"):
                raise ProtocolError("unknown opaque reasoning history")
            # Codex may drop optional reasoning summaries while retaining ordinary tool history.
        else:
            raise ProtocolError("unsupported Responses item " + str(kind))
    if not messages or messages[0]["role"] != "user":
        raise ProtocolError("history must begin with user")
    max_tokens = request.get("max_output_tokens", MAX_OUTPUT)
    if type(max_tokens) is not int or not 1 <= max_tokens <= MAX_OUTPUT:
        raise ProtocolError("invalid output bound")
    native = {
        "model": model,
        "system": system,
        "messages": messages,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if native_tools:
        native["tools"] = native_tools
    choice = request.get("tool_choice", "auto")
    if choice in ("auto", "required"):
        native["tool_choice"] = (
            {
                "type": "auto" if choice == "auto" else "any",
                "disable_parallel_tool_use": request.get("parallel_tool_calls") is not True,
            }
            if native_tools
            else {"type": "auto"}
        )
    elif choice == "none":
        native.pop("tools", None)
    elif (
        isinstance(choice, dict)
        and choice.get("type") in ("function", "custom")
        and choice.get("name") in tool_kinds
    ):
        native["tool_choice"] = {"type": "tool", "name": choice["name"]}
    else:
        raise ProtocolError("unknown tool choice")
    if not native_tools:
        native.pop("tool_choice", None)
    for key in ("temperature", "top_p"):
        if key in request:
            native[key] = request[key]
    # Responses effort is recorded, not silently interpreted as Anthropic/DeepSeek effort.
    return native, tool_kinds


def response_from_message(message, tool_kinds, reasoning_cache=None, *, model=MODEL):
    if (
        not isinstance(message, dict)
        or message.get("type") != "message"
        or model not in SUPPORTED_MODELS
        or message.get("model") != model
    ):
        raise ProtocolError("unexpected native response identity")
    output = []
    cache = reasoning_cache if reasoning_cache is not None else {}
    for block in message.get("content", []):
        kind = block.get("type")
        if kind == "text":
            output.append(
                {
                    "type": "message",
                    "id": "msg_" + uuid.uuid4().hex,
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": block["text"], "annotations": []}],
                }
            )
        elif kind == "tool_use":
            name = block.get("name")
            cid = block.get("id")
            args = block.get("input")
            if not isinstance(name, str) or not CALL_NAME.fullmatch(name) or not isinstance(cid, str):
                raise ProtocolError("invalid native tool identity")
            # The gateway is a translator, not a tool executor. Preserve unknown provider
            # function names and malformed arguments so Codex's tool registry/schema emits
            # its ordinary error result; do not turn recoverable tool mistakes into 502.
            if tool_kinds.get(name) == "custom":
                if set(args) != {"input"} or not isinstance(args["input"], str):
                    raise ProtocolError("invalid custom tool input")
                output.append(
                    {
                        "type": "custom_tool_call",
                        "id": "ctc_" + uuid.uuid4().hex,
                        "call_id": cid,
                        "name": name,
                        "input": args["input"],
                        "status": "completed",
                    }
                )
            else:
                output.append(
                    {
                        "type": "function_call",
                        "id": "fc_" + uuid.uuid4().hex,
                        "call_id": cid,
                        "name": name,
                        "arguments": args
                        if isinstance(args, str)
                        else json.dumps(args, ensure_ascii=False),
                        "status": "completed",
                    }
                )
        elif kind in ("thinking", "redacted_thinking"):
            if len(cache) >= 4096:
                raise ProtocolError("reasoning history capacity exceeded; refusing silent truncation")
            rid = "rs_" + uuid.uuid4().hex
            cache[rid] = copy.deepcopy(block)
            output.append({"type": "reasoning", "id": rid, "summary": []})
        else:
            raise ProtocolError("unsupported native response block")
    usage = message.get("usage", {})
    counts = {
        k: usage.get(k, 0)
        for k in (
            "input_tokens",
            "output_tokens",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
        )
    }
    if any(type(v) is not int or v < 0 for v in counts.values()):
        raise ProtocolError("invalid provider usage")
    inputs = (
        counts["input_tokens"]
        + counts["cache_read_input_tokens"]
        + counts["cache_creation_input_tokens"]
    )
    outputs = counts["output_tokens"]
    stop = message.get("stop_reason")
    if stop not in ("end_turn", "tool_use", "max_tokens", "stop_sequence"):
        raise ProtocolError("unknown native stop reason")
    status = "incomplete" if stop == "max_tokens" else "completed"
    return {
        "id": "resp_" + uuid.uuid4().hex,
        "object": "response",
        "created_at": int(time.time()),
        "model": model,
        "status": status,
        "output": output,
        "parallel_tool_calls": False,
        "usage": {
            "input_tokens": inputs,
            "output_tokens": outputs,
            "total_tokens": inputs + outputs,
            "input_tokens_details": {"cached_tokens": counts["cache_read_input_tokens"]},
            "output_tokens_details": {"reasoning_tokens": 0},
        },
        "incomplete_details": {"reason": "max_output_tokens"} if status == "incomplete" else None,
    }


def stream_events(response):
    seq = 0

    def emit(kind, **values):
        nonlocal seq
        e = {"type": kind, "sequence_number": seq, **values}
        seq += 1
        return ("event: " + kind + "\ndata: " + json.dumps(e, ensure_ascii=False) + "\n\n").encode()

    yield emit("response.created", response=dict(response, status="in_progress", output=[]))
    for index, item in enumerate(response["output"]):
        kind = item["type"]
        empty = dict(item, status="in_progress")
        if kind == "message":
            empty["content"] = []
        elif kind == "function_call":
            empty["arguments"] = ""
        elif kind == "custom_tool_call":
            empty["input"] = ""
        yield emit("response.output_item.added", output_index=index, item=empty)
        if kind == "message":
            part = item["content"][0]
            yield emit(
                "response.content_part.added",
                item_id=item["id"],
                output_index=index,
                content_index=0,
                part=dict(part, text=""),
            )
            yield emit(
                "response.output_text.delta",
                item_id=item["id"],
                output_index=index,
                content_index=0,
                delta=part["text"],
            )
            yield emit(
                "response.output_text.done",
                item_id=item["id"],
                output_index=index,
                content_index=0,
                text=part["text"],
            )
            yield emit(
                "response.content_part.done",
                item_id=item["id"],
                output_index=index,
                content_index=0,
                part=part,
            )
        elif kind == "function_call":
            yield emit(
                "response.function_call_arguments.delta",
                item_id=item["id"],
                output_index=index,
                delta=item["arguments"],
            )
            yield emit(
                "response.function_call_arguments.done",
                item_id=item["id"],
                output_index=index,
                arguments=item["arguments"],
            )
        elif kind == "custom_tool_call":
            yield emit(
                "response.custom_tool_call_input.delta",
                item_id=item["id"],
                output_index=index,
                delta=item["input"],
            )
            yield emit(
                "response.custom_tool_call_input.done",
                item_id=item["id"],
                output_index=index,
                input=item["input"],
            )
        yield emit("response.output_item.done", output_index=index, item=item)
    # Codex consumes the response.completed envelope; status still records truncation.
    yield emit("response.completed", response=response)


def sse(message):
    """Convert a non-streamed Messages response into an equivalent local SSE stream."""

    def emit(kind, **fields):
        payload = json.dumps(dict(type=kind, **fields), ensure_ascii=False)
        return f"event: {kind}\ndata: {payload}\n\n".encode()

    yield emit(
        "message_start",
        message=dict(
            message, content=[], stop_reason=None, usage=dict(message["usage"], output_tokens=0)
        ),
    )
    for i, block in enumerate(message["content"]):
        kind = block["type"]
        if kind == "tool_use":
            start = dict(block, input={})
            parts = [dict(type="input_json_delta", partial_json=json.dumps(block["input"]))]
        elif kind in ("text", "thinking"):
            start = {"type": kind, kind: ""}
            parts = [{"type": kind + "_delta", kind: block[kind]}]
            if "signature" in block:
                parts.append(dict(type="signature_delta", signature=block["signature"]))
        elif kind == "redacted_thinking":
            start, parts = block, []
        else:
            raise ValueError("Unsupported Messages content block")
        yield emit("content_block_start", index=i, content_block=start)
        for delta in parts:
            yield emit("content_block_delta", index=i, delta=delta)
        yield emit("content_block_stop", index=i)
    yield emit(
        "message_delta",
        delta=dict(stop_reason=message["stop_reason"], stop_sequence=None),
        usage=message["usage"],
    )
    yield emit("message_stop")
