"""Talks to the model server's OpenAI-compatible API and hands back the answer piece by piece."""
from __future__ import annotations

import http.client
import json
from dataclasses import dataclass, field
from urllib.parse import urlparse


class ChatError(Exception):
    pass


class ToolCallError(ChatError):
    """The server refused the request because it could not read a tool call in the conversation it was sent.
    Asking again with the same conversation fails the same way, so the caller has to change it first."""


@dataclass
class Reply:
    """One finished answer from the model."""
    content: str = ""
    reasoning: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    finish_reason: str = ""
    timings: dict = field(default_factory=dict)
    usage: dict = field(default_factory=dict)

    def as_message(self) -> dict:
        msg: dict = {"role": "assistant", "content": self.content}
        if self.tool_calls:
            msg["tool_calls"] = self.tool_calls
        return msg


class Chat:
    """One streaming request at a time. cancel() from another thread ends it early."""

    def __init__(self, base_url: str, timeout: float = 600):
        u = urlparse(base_url)
        self.host, self.port = u.hostname or "127.0.0.1", u.port or 80
        self.timeout = timeout
        self._conn: http.client.HTTPConnection | None = None
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True
        conn = self._conn
        if conn is not None:
            try:
                if conn.sock is not None:
                    conn.sock.shutdown(2)
            except OSError:
                pass

    def stream(self, messages: list[dict], tools: list[dict] | None = None, on_text=None, on_reasoning=None,
               temperature: float | None = None, max_tokens: int | None = None,
               extra: dict | None = None) -> Reply:
        """Sends the conversation and calls on_text / on_reasoning with each new piece. Returns the whole reply."""
        self._cancelled = False
        body: dict = {"messages": messages, "stream": True, "stream_options": {"include_usage": True}}
        if tools:
            body["tools"] = tools
        if temperature is not None:
            body["temperature"] = temperature
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        if extra:
            body.update(extra)
        reply = Reply()
        calls: dict[int, dict] = {}
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        self._conn = conn
        try:
            conn.request("POST", "/v1/chat/completions", body=json.dumps(body),
                         headers={"Content-Type": "application/json", "Accept": "text/event-stream"})
            resp = conn.getresponse()
            if resp.status != 200:
                raise _error(resp.status, resp.read())
            for raw in resp:
                if self._cancelled:
                    break
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    event = json.loads(data)
                except ValueError:
                    continue
                if "error" in event:
                    err = event["error"]
                    msg = str(err.get("message", err) if isinstance(err, dict) else err)
                    if _about_tool_call(msg):
                        msg = ("The model wrote a tool call the server could not read, so this answer stopped. "
                               f"Send your message again. What the server said: {msg}")
                    raise ChatError(msg)
                if event.get("timings"):
                    reply.timings = event["timings"]
                if event.get("usage"):
                    reply.usage = event["usage"]
                for choice in event.get("choices") or []:
                    delta = choice.get("delta") or {}
                    piece = delta.get("reasoning_content")
                    if piece:
                        reply.reasoning += piece
                        if on_reasoning:
                            on_reasoning(piece)
                    piece = delta.get("content")
                    if piece:
                        reply.content += piece
                        if on_text:
                            on_text(piece)
                    for tc in delta.get("tool_calls") or []:
                        slot = calls.setdefault(tc.get("index", 0), {"id": "", "type": "function",
                                                                     "function": {"name": "", "arguments": ""}})
                        if tc.get("id"):
                            slot["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["function"]["name"] = fn["name"]
                        if fn.get("arguments"):
                            slot["function"]["arguments"] += fn["arguments"]
                    if choice.get("finish_reason"):
                        reply.finish_reason = choice["finish_reason"]
        except (OSError, http.client.HTTPException) as e:
            if not self._cancelled:
                raise ChatError(f"Lost the connection to the model ({e}). Is it still running?") from e
        finally:
            self._conn = None
            conn.close()
        if self._cancelled:
            reply.finish_reason = "cancelled"
        reply.tool_calls = [calls[i] for i in sorted(calls)]
        for n, call in enumerate(reply.tool_calls):
            if not call["id"]:
                call["id"] = f"call_{n}"
        return reply


def _about_tool_call(msg: str) -> bool:
    low = msg.lower()
    return "tool call" in low or "tool_call" in low


def _error(status: int, raw: bytes) -> ChatError:
    """Turns a refusal from the server into something a person can read and the caller can act on."""
    try:
        err = json.loads(raw).get("error", {})
        msg = err.get("message") if isinstance(err, dict) else str(err)
    except (ValueError, AttributeError):
        msg = raw.decode("utf-8", "replace")[:300]
    msg = msg or ""
    if status == 503:
        return ChatError("The model is still loading. Try again in a moment.")
    if "exceed" in msg and "context" in msg:
        return ChatError("This conversation no longer fits in the model's memory. Start a new chat.")
    if _about_tool_call(msg):
        # llama.cpp reads every tool call of the conversation again on each request. One it cannot read (the
        # usual case: arguments that are not complete JSON) makes it refuse the whole request with a 500.
        return ToolCallError("The model server could not read a tool call in this chat, so it did not answer. "
                             f"Start a new chat to carry on. What the server said ({status}): {msg}")
    return ChatError(f"The model server answered with an error ({status}): {msg}")
