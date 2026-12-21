"""Single stateless JSON inference request. Entry point is supervised by the trusted controller."""

import http.client
import json
import os
import sys
import time


def request(adapter, model, reasoning, sampling, messages, limit, seconds, port=None):
    if (
        not isinstance(sampling, dict)
        or not sampling.keys() <= {"temperature", "top_p"}
        or not all(
            type(v) in (int, float) and 0 <= v <= (2 if k == "temperature" else 1)
            for k, v in sampling.items()
        )
    ):
        return {"execution": "unsupported", "reason": "invalid sampling settings"}
    if adapter == "anthropic-messages":
        key = os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            return {"execution": "unavailable", "reason": "API credential unavailable"}
        connection = http.client.HTTPSConnection("api.anthropic.com", timeout=seconds)
        path = "/v1/messages"
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
        body = {
            "model": model,
            "messages": messages[1:],
            "system": messages[0]["content"],
            "max_tokens": limit,
            **sampling,
        }
        if reasoning is not None:
            body.update(thinking={"type": "adaptive"}, output_config={"effort": reasoning})
    else:
        headers = {}
        if adapter == "openai-chat":
            key = os.environ.get("OPENAI_API_KEY")
            if not key:
                return {"execution": "unavailable", "reason": "API credential unavailable"}
            connection = http.client.HTTPSConnection("api.openai.com", timeout=seconds)
            headers["Authorization"] = "Bearer " + key
        elif adapter == "loopback-chat" and type(port) is int and 1 <= port <= 65535:
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=seconds)
        else:
            return {"execution": "unsupported", "reason": "adapter unavailable"}
        path = "/v1/chat/completions"
        body = {"model": model, "messages": messages, "max_completion_tokens": limit, **sampling}
        if reasoning is not None:
            body["reasoning_effort"] = reasoning
    start = time.monotonic()
    try:
        headers["Content-Type"] = "application/json"
        connection.request("POST", path, json.dumps(body).encode(), headers)
        response = connection.getresponse()
        if response.status != 200:
            status = {
                400: "unsupported",
                401: "blocked",
                403: "blocked",
                404: "unavailable",
                429: "unavailable",
            }
            return {
                "execution": status.get(response.status, "failed"),
                "reason": f"provider HTTP {response.status}",
            }
        data = response.read(262145)
        if len(data) > 262144:
            return {"execution": "failed", "reason": "oversized provider response"}
        reply = json.loads(data)
        if not isinstance(reply, dict) or not isinstance(reply.get("usage", {}), dict):
            raise ValueError("invalid provider envelope")
        usage = reply.get("usage", {})
        for identity in ("model", "system_fingerprint"):
            value = reply.get(identity)
            if value is not None and (not isinstance(value, str) or not 1 <= len(value) <= 256):
                raise ValueError("invalid provider identity")
        if adapter == "anthropic-messages":
            output = "".join(block["text"] for block in reply["content"] if block["type"] == "text")
            input_count, output_count = usage.get("input_tokens"), usage.get("output_tokens")
        else:
            output = reply["choices"][0]["message"]["content"]
            input_count, output_count = usage.get("prompt_tokens"), usage.get("completion_tokens")
        metrics = {
            "input_tokens": input_count,
            "output_tokens": output_count,
            "reasoning_tokens": usage.get("completion_tokens_details", {}).get("reasoning_tokens"),
            "latency_ms": round((time.monotonic() - start) * 1000, 3),
            "retries": 0,
        }
        if not isinstance(output, str) or any(
            v is not None and (type(v) is not int or v < 0 or v > 2**40)
            for k, v in metrics.items()
            if k.endswith("_tokens")
        ):
            raise ValueError("invalid usage or response")
        return {
            "execution": "observed",
            "text": output,
            "measurements": metrics,
            "resolved_model": reply.get("model") or "unknown",
            "model_version": "unknown",
            "provider_fingerprint": reply.get("system_fingerprint") or "unknown",
        }
    except (
        OSError,
        http.client.HTTPException,
        ValueError,
        KeyError,
        AttributeError,
        TypeError,
        IndexError,
    ):
        return {
            "execution": "failed",
            "reason": "provider transport or response invalid",
            "measurements": {"latency_ms": round((time.monotonic() - start) * 1000, 3)},
        }
    finally:
        connection.close()


if __name__ == "__main__":
    print(json.dumps(request(**json.load(sys.stdin)), allow_nan=False))
