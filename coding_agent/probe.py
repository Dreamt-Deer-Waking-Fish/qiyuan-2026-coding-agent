"""Verify an InfiniLM HTTP endpoint before running repository tasks."""

import argparse
import json
import secrets
import sys

from .model import InfiniLMClient, ModelError, _decode


def probe(client, native=False):
    client.check_identity()
    task = ('First output exactly {"tool":"read_probe_value"}. After receiving its result, '
            'reply with {"tool":"finish","value":"THE_RETURNED_VALUE"}. Output only JSON.')
    text_history = [{"role": "user", "content": task}]
    action, usage = client.next_action(text_history)
    if action != {"tool": "read_probe_value"}:
        raise ModelError("Text protocol did not request the probe tool", usage)
    marker = "probe-" + secrets.token_hex(8)
    text_history += [
        {"role": "assistant", "content": json.dumps(action)},
        {"role": "user", "content": json.dumps({"tool": "read_probe_value", "result": marker})},
    ]
    action, text_result = client.next_action(text_history)
    if action != {"tool": "finish", "value": marker}:
        raise ModelError("Text second turn did not consume the tool result", text_result)
    calls = [usage, text_result]
    if native:
        tool = {
            "type": "function",
            "function": {
                "name": "read_probe_value", "description": "Read the ephemeral test value.",
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
            },
        }
        history = [{"role": "user", "content": "Call read_probe_value once, then reply with just its returned value."}]
        message, first = client.completion(
            history, tools=[tool], tool_choice="required", parallel_tool_calls=False,
        )
        native_calls = message.get("tool_calls")
        if first["finish_reason"] != "tool_calls" or not isinstance(native_calls, list) or len(native_calls) != 1:
            raise ModelError("Native protocol did not produce one complete call", first)
        call = native_calls[0]
        if not isinstance(call, dict) or call.get("type") != "function":
            raise ModelError("Invalid native function call", first)
        fn = call.get("function")
        call_id = call.get("id")
        if not isinstance(call_id, str) or not call_id or not isinstance(fn, dict) or fn.get("name") != "read_probe_value":
            raise ModelError("Native tool name or call ID is invalid", first)
        try:
            args = _decode(fn["arguments"])
        except (TypeError, ValueError, KeyError) as exc:
            raise ModelError("Invalid native function arguments", first) from exc
        if args != {}:
            raise ModelError("Unexpected native function arguments", first)
        answer = "value-" + secrets.token_hex(8)
        history += [
            {"role": "assistant", "content": message.get("content"), "tool_calls": native_calls},
            {"role": "tool", "tool_call_id": call_id, "content": answer},
        ]
        reply, second = client.completion(history, tools=[tool], tool_choice="none", parallel_tool_calls=False)
        if (second["finish_reason"] != "stop" or reply.get("tool_calls") or
                not isinstance(reply.get("content"), str) or reply["content"].strip() != answer):
            raise ModelError("Native second turn did not consume the tool result", second)
        calls.extend([first, second])
    return {"transport": "http", "model_id": client.model_id, "text_action": "passed", "text_round_trip": "passed",
            "native_round_trip": "passed" if native else "not_run", "requests": calls}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", action="store_true", help="Also check a two-turn native tool call")
    args = parser.parse_args()
    try:
        result = probe(InfiniLMClient.from_environment(), args.native)
    except (ModelError, ValueError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc),
                          "usage": getattr(exc, "usage", None)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
