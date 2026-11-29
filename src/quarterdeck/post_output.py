"""Keep post readings small enough for a tool result, in UTF-8 bytes and lines."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Budget:
    bytes: int
    lines: int

    def fits(self, text: bytes) -> bool:
        lines = text.count(b'\n') + int(bool(text) and not text.endswith(b'\n'))
        return len(text) <= self.bytes and lines <= self.lines

    def split(self, text: bytes) -> list[bytes]:
        """Partition a UTF-8 document, preferring LF boundaries and preserving every byte."""
        parts = []
        start = 0
        while start < len(text):
            end = min(start + self.bytes, len(text))
            line = start
            for _ in range(self.lines):
                newline = text.find(b'\n', line, end)
                if newline == -1:
                    break
                line = newline + 1
            else:
                end = line
            if end < len(text):
                newline = text.rfind(b'\n', start, end)
                if newline != -1:
                    end = newline + 1
                else:
                    while end > start and text[end] & 0xC0 == 0x80:
                        end -= 1
            if end == start:
                raise ValueError('post output budget cannot hold one UTF-8 character')
            parts.append(text[start:end])
            start = end
        return parts


# Leave room for tool framing. These common bounds also apply to unmeasured programs.
TOOL_OUTPUT = Budget(bytes=16384, lines=400)
