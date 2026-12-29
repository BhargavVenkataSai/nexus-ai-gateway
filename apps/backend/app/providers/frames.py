"""Bounded decoding of the simulator's private SSE protocol."""

import json
from collections.abc import AsyncIterator
from typing import Literal

from pydantic import Field, ValidationError

from app.auth.security import Input
from app.providers.adapters import ProtocolError

FRAME_LIMIT = 16384


class Finish(Input):
    finish: Literal["length", "stop"]
    prompt: int = Field(strict=True, ge=0, le=8192)
    output: int = Field(strict=True, ge=0, le=2048)


class Complete(Input):
    content: str = Field(max_length=8192)
    finish: Literal["length", "stop"]
    input_tokens: int = Field(strict=True, ge=0, le=8192)
    output_tokens: int = Field(strict=True, ge=0, le=2048)


def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ProtocolError
    return obj


async def frames(source: AsyncIterator[bytes]) -> AsyncIterator[str]:
    # The internal simulator uses one data line per event. Only comments may be ignored.
    pending = bytearray()
    data = None
    size = 0
    async for block in source:
        for line in block.splitlines(keepends=True):
            size += len(line)
            if size > FRAME_LIMIT:
                raise ProtocolError
            pending.extend(line)
            if not line.endswith(b"\n"):
                continue
            try:
                field = pending.decode().removesuffix("\n").removesuffix("\r")
            except UnicodeError:
                raise ProtocolError from None
            pending.clear()
            if field.startswith(":"):
                continue
            if not field:
                size = 0
                if data is not None:
                    yield data
                    data = None
            elif field.startswith("data:") and data is None:
                data = field[5:].strip()
            else:
                raise ProtocolError
    if pending or data is not None:
        raise ProtocolError


async def deltas(source: AsyncIterator[bytes], cap: int) -> AsyncIterator[str | Finish]:
    role = False
    count = 0
    length = 0
    terminal = None
    async for data in frames(source):
        if data == "[DONE]":
            if terminal is None:
                raise ProtocolError
            yield terminal
            return
        if terminal is not None:
            raise ProtocolError
        try:
            value = json.loads(data, object_pairs_hook=unique)
            if value == {"role": "assistant"} and not role and not count:
                role = True
                continue
            if not isinstance(value, dict):
                raise ProtocolError
            if set(value) == {"text"}:
                text = value["text"]
                if not isinstance(text, str) or not text:
                    raise ProtocolError
                count += 1
                length += len(text.encode())
                if count > cap or length > 65536:
                    raise ProtocolError
                yield text
            else:
                terminal = Finish.model_validate(value)
                if terminal.output != count:
                    raise ProtocolError
        except (ValueError, ValidationError, RecursionError):
            raise ProtocolError from None
    raise ProtocolError
