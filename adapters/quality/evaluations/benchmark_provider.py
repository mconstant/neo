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
    metrics = {}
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
        keys = (
            ("input_tokens", "output_tokens")
            if adapter == "anthropic-messages"
            else ("prompt_tokens", "completion_tokens")
        )
        details = usage.get("completion_tokens_details", {})
        counts = {
            "input_tokens": usage.get(keys[0]),
            "output_tokens": usage.get(keys[1]),
            "reasoning_tokens": details.get("reasoning_tokens") if isinstance(details, dict) else None,
        }
        valid = lambda v: type(v) is int and 0 <= v <= 2**40
        metrics.update({k: v for k, v in counts.items() if valid(v)})
        if any(v is not None and not valid(v) for v in counts.values()):
            raise ValueError("invalid usage")
        metrics.update(latency_ms=round((time.monotonic() - start) * 1000, 3), retries=0)
        for identity in ("model", "system_fingerprint"):
            value = reply.get(identity)
            if value is not None and (not isinstance(value, str) or not 1 <= len(value) <= 256):
                raise ValueError("invalid provider identity")
        if adapter == "anthropic-messages":
            output = "".join(block["text"] for block in reply["content"] if block["type"] == "text")
        else:
            output = reply["choices"][0]["message"]["content"]
        if not isinstance(output, str):
            raise ValueError("invalid response text")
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
            "measurements": {**metrics, "latency_ms": round((time.monotonic() - start) * 1000, 3)},
        }
    finally:
        connection.close()


if __name__ == "__main__":
    print(json.dumps(request(**json.load(sys.stdin)), allow_nan=False))
