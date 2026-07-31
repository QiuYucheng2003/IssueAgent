import json
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Tuple


@dataclass
class Chunk:
    text: str
    source: str
    source_type: str
    chunk_id: str
    metadata: Dict[str, Any]


class DocumentChunker:
    def __init__(self, chunk_size: int = 512, chunk_overlap: int = 50):
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self._chunk_counter = 0

    def _next_chunk_id(self) -> str:
        self._chunk_counter += 1
        return f"chunk_{self._chunk_counter:06d}"

    def chunk_issue_cases(self, file_path: str) -> List[Chunk]:
        chunks = []
        if not os.path.exists(file_path):
            return chunks

        with open(file_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    case = json.loads(line)
                    text = f"Repository: {case.get('repository', '')}\nTitle: {case.get('title', '')}\nDescription: {case.get('body', '')}"
                    chunks.append(Chunk(
                        text=text,
                        source=file_path,
                        source_type="issue_case",
                        chunk_id=self._next_chunk_id(),
                        metadata={
                            "repository": case.get("repository", ""),
                            "title": case.get("title", ""),
                            "url": case.get("url", ""),
                        }
                    ))
                except json.JSONDecodeError:
                    continue
        return chunks

    def chunk_rules(self, file_path: str) -> List[Chunk]:
        chunks = []
        if not os.path.exists(file_path):
            return chunks

        with open(file_path, "r", encoding="utf-8") as f:
            rules = json.load(f)

        if isinstance(rules, list):
            patterns = rules
        else:
            patterns = [rules]

        for pattern in patterns:
            text = (
                f"Pattern Name: {pattern.get('misuse_pattern_name', '')}\n"
                f"Description: {pattern.get('description', '')}\n"
                f"Target Frameworks/Classes: {', '.join(pattern.get('target_frameworks_or_classes', []))}\n"
                f"Vulnerable Methods: {', '.join(pattern.get('vulnerable_methods', []))}\n"
                f"Sink Functions: {', '.join(pattern.get('sink_functions', []))}\n"
                f"Detection Strategy: {pattern.get('detection_strategy', '')}"
            )
            chunks.append(Chunk(
                text=text,
                source=file_path,
                source_type="rule",
                chunk_id=self._next_chunk_id(),
                metadata={
                    "misuse_pattern_name": pattern.get("misuse_pattern_name", ""),
                    "target_frameworks_or_classes": pattern.get("target_frameworks_or_classes", []),
                    "vulnerable_methods": pattern.get("vulnerable_methods", []),
                    "sink_functions": pattern.get("sink_functions", []),
                }
            ))
        return chunks

    def chunk_text(self, text: str, source: str = "text", source_type: str = "text") -> List[Chunk]:
        chunks = []
        if not text.strip():
            return chunks

        paragraphs = re.split(r"\n\n+", text.strip())
        current_chunk = []
        current_length = 0

        for paragraph in paragraphs:
            para_length = len(paragraph.split())
            if current_length + para_length > self.chunk_size and current_chunk:
                chunks.append(Chunk(
                    text="\n\n".join(current_chunk),
                    source=source,
                    source_type=source_type,
                    chunk_id=self._next_chunk_id(),
                    metadata={}
                ))
                current_chunk = current_chunk[-self.chunk_overlap:] if self.chunk_overlap > 0 else []
                current_length = sum(len(p.split()) for p in current_chunk)

            current_chunk.append(paragraph)
            current_length += para_length

        if current_chunk:
            chunks.append(Chunk(
                text="\n\n".join(current_chunk),
                source=source,
                source_type=source_type,
                chunk_id=self._next_chunk_id(),
                metadata={}
            ))

        return chunks

    def chunk_all(self, issue_cases_path: str, rules_path: str) -> List[Chunk]:
        all_chunks = []
        all_chunks.extend(self.chunk_issue_cases(issue_cases_path))
        all_chunks.extend(self.chunk_rules(rules_path))
        return all_chunks