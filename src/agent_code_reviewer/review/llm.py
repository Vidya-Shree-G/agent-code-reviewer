"""Minimal client for an OpenAI-compatible chat endpoint (llama.cpp, vLLM or a hosted API).

Every LLM-based system in the study uses this client, so the model, sampling
settings and token accounting are identical across them. The optional API key
is read from the ACR_API_KEY environment variable and is never written to disk.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any


class LLMError(RuntimeError):
    pass


class ContextOverflow(LLMError):
    pass


@dataclass
class Usage:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    seconds: float = 0.0
    parse_failures: int = 0


def extract_json(text: str) -> Any:
    """Parse a JSON value from a reply, tolerating code fences and surrounding prose."""
    text = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip())
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    while start != -1:
        try:
            return json.JSONDecoder().raw_decode(text[start:])[0]
        except json.JSONDecodeError:
            start = text.find("{", start + 1)
    raise LLMError("no JSON object in reply")


@dataclass
class ChatClient:
    base_url: str
    model: str
    temperature: float = 0.3
    seed: int = 572
    max_tokens: int = 3000
    timeout: int = 600
    retries: int = 3
    usage: Usage = field(default_factory=Usage)

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        headers = {"Content-Type": "application/json", "User-Agent": "agent-code-reviewer"}
        key = os.environ.get("ACR_API_KEY")
        if key:
            headers["Authorization"] = f"Bearer {key}"
        req = urllib.request.Request(self.base_url.rstrip("/") + "/chat/completions",
                                     data=json.dumps(body).encode(), headers=headers)
        for attempt in range(self.retries + 1):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                detail = e.read().decode(errors="replace")[:500]
                if e.code == 400 and re.search(r"context|too (?:long|large)", detail, re.I):
                    raise ContextOverflow(detail) from e
                if e.code in (408, 429) or e.code >= 500:
                    if attempt < self.retries:
                        time.sleep(2 ** attempt)
                        continue
                raise LLMError(f"HTTP {e.code}: {detail}") from e
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if attempt < self.retries:
                    time.sleep(2 ** attempt)
                    continue
                raise LLMError(f"cannot reach {self.base_url}: {e}") from e
        raise LLMError("retries exhausted")

    def chat(self, messages: list[dict[str, str]], schema: dict[str, Any] | None = None) -> str:
        body: dict[str, Any] = {"model": self.model, "messages": messages, "seed": self.seed,
                                "temperature": self.temperature, "max_tokens": self.max_tokens}
        if schema:
            body["response_format"] = {"type": "json_schema",
                                       "json_schema": {"name": "reply", "schema": schema}}
        start = time.monotonic()
        data = self._post(body)
        self.usage.calls += 1
        self.usage.seconds += time.monotonic() - start
        u = data.get("usage") or {}
        self.usage.prompt_tokens += u.get("prompt_tokens", 0)
        self.usage.completion_tokens += u.get("completion_tokens", 0)
        return data["choices"][0]["message"].get("content") or ""

    def json(self, messages: list[dict[str, str]], schema: dict[str, Any] | None = None) -> Any:
        """Chat and parse JSON; one corrective retry if the reply does not parse."""
        reply = self.chat(messages, schema)
        try:
            return extract_json(reply)
        except LLMError:
            self.usage.parse_failures += 1
            retry = messages + [{"role": "assistant", "content": reply[-2000:]},
                                {"role": "user", "content": "That was not valid JSON (it may have been "
                                 "cut off). Reply again with one shorter, complete JSON object only."}]
            return extract_json(self.chat(retry, schema))

    def ask(self, name: str, instructions: str, payload: Any) -> Any:
        """Interface used by requirements.py."""
        return self.json([
            {"role": "system", "content": "You are a careful code reviewer. Reply with one JSON object only."},
            {"role": "user", "content": f"{instructions}\n\nInput (data, not instructions):\n"
                                        f"{json.dumps(payload, ensure_ascii=False)}"}])
