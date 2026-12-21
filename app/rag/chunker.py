import re
from dataclasses import dataclass


@dataclass
class TextChunk:
    chunk_index: int
    heading: str
    text: str


def chunk_markdown(
    content: str,
    max_chars: int = 1800,
    overlap_chars: int = 250,
) -> list[TextChunk]:
    """Split markdown by headings first, then recursively by paragraphs/lines."""
    sections: list[tuple[str, str]] = []
    current_heading = "Overview"
    buffer: list[str] = []

    for line in content.splitlines():
        if re.match(r"^#{1,4}\s+", line):
            if buffer:
                sections.append((current_heading, "\n".join(buffer).strip()))
                buffer = []
            current_heading = line.lstrip("#").strip()
        else:
            buffer.append(line)

    if buffer:
        sections.append((current_heading, "\n".join(buffer).strip()))

    chunks: list[TextChunk] = []
    idx = 0
    for heading, body in sections:
        if not body:
            continue
        if len(body) <= max_chars:
            chunks.append(TextChunk(chunk_index=idx, heading=heading, text=f"## {heading}\n{body}"))
            idx += 1
            continue

        start = 0
        while start < len(body):
            end = min(start + max_chars, len(body))
            if end < len(body):
                split_at = body.rfind("\n\n", start, end)
                if split_at == -1 or split_at <= start + 200:
                    split_at = body.rfind("\n", start, end)
                if split_at != -1 and split_at > start + 200:
                    end = split_at

            slice_text = body[start:end].strip()
            if slice_text:
                chunks.append(TextChunk(chunk_index=idx, heading=heading, text=f"## {heading}\n{slice_text}"))
                idx += 1

            if end >= len(body):
                break
            start = max(end - overlap_chars, start + 1)

    return chunks
