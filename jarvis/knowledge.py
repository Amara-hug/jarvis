"""Local knowledge agent. Only direct, regular UTF-8 files in knowledge/ are eligible."""

import os
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
from typing import Literal

from jarvis.config import config
from jarvis.memory.long_term import semantic_terms

MAX_FILES = 128
MAX_BYTES = 512 * 1024
MAX_TOTAL = 8 * 1024 * 1024
CHUNK_SIZE = 480
TOP_K = 3
STOP_WORDS = set(
    "怎么 什么 如何 哪些 多少 么时 时候 是否 可以 请问 一下 告诉 诉我 我的 我们 这个 那个 的是 "
    "the what how is to do in of".split()
)


@dataclass(frozen=True)
class KnowledgeTask:
    mode: Literal["list", "search", "ask"]
    query: str = ""


@dataclass(frozen=True)
class Passage:
    filename: str
    line: int
    text: str

    @property
    def source(self):
        return f"{self.filename} · 第 {self.line} 行起"


@dataclass
class KnowledgeResult:
    files: list[str] = field(default_factory=list)
    passages: list[Passage] = field(default_factory=list)
    skipped: int = 0
    warning: str = ""


def _chunks(text):
    """Keep headings with their paragraphs. Overlap long blocks at hard breaks."""
    start, line = 0, 1
    while start < len(text):
        end = min(len(text), start + CHUNK_SIZE)
        boundary = text.find("\n\n", start, end)
        if boundary >= 0:
            end = boundary + 2
        raw = text[start:end]
        if raw.strip():
            leading = raw[:len(raw) - len(raw.lstrip())]
            yield line + leading.count("\n"), raw.strip()
        next_start = end - 48 if boundary < 0 and end < len(text) else end
        line += text.count("\n", start, next_start)
        start = next_start


def _is_link(info):
    # Also reject Windows junctions and other reparse points.
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _read(path: Path, remaining: int):
    info = path.lstat()
    limit = min(remaining, MAX_BYTES)
    if (_is_link(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink > 1
            or info.st_size > limit):
        return None
    with path.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            return None
        raw = stream.read(limit + 1)
    if len(raw) > limit or b"\0" in raw:
        return None
    text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    return (text, len(raw)) if text.strip() else None


def retrieve(task: KnowledgeTask, cancel: Event) -> KnowledgeResult:
    """Re-read on each explicit request so edits and deletions take effect immediately."""
    result = KnowledgeResult()
    deadline = time.monotonic() + config.AGENT_TIMEOUT_SECONDS
    root = Path(config.KNOWLEDGE_DIR)
    paths = []
    try:
        if _is_link(root.lstat()):
            return KnowledgeResult(warning="知识库目录不能是链接。")
        for entry in root.iterdir():
            if cancel.is_set() or time.monotonic() >= deadline:
                return KnowledgeResult(warning="知识库扫描超时。")
            if not entry.name.startswith(".") and entry.suffix.lower() in {".md", ".txt"}:
                paths.append(entry)
    except FileNotFoundError:
        return result
    except OSError:
        return KnowledgeResult(warning="无法读取 knowledge 目录，请检查访问权限。")

    query = task.query.lower().strip("？?。！! ")
    terms = semantic_terms(query) - STOP_WORDS
    ranked = []
    remaining = MAX_TOTAL
    paths.sort(key=lambda p: p.name.casefold())
    result.skipped = max(0, len(paths) - MAX_FILES)
    for path in paths[:MAX_FILES]:
        if cancel.is_set() or time.monotonic() >= deadline:
            result.warning = "知识库检索超时，仅显示已完成的结果。"
            break
        try:
            document = _read(path, remaining)
        except (OSError, UnicodeError):
            document = None
        if not document:
            result.skipped += 1
            continue
        text, size = document
        remaining -= size
        result.files.append(path.name)
        if task.mode == "list" or not query:
            continue
        for line, excerpt in _chunks(text):
            if cancel.is_set() or time.monotonic() >= deadline:
                result.warning = "知识库检索超时，仅显示已完成的结果。"
                break
            words = semantic_terms(excerpt)
            overlap = len(terms & words)
            exact = query in excerpt.lower()
            if not exact and not overlap:
                continue
            score = 2 * exact + overlap / max(1, len(terms)) + overlap / (len(words) + 10)
            ranked.append((score, Passage(path.name, line, excerpt)))
            ranked.sort(key=lambda pair: pair[0], reverse=True)
            del ranked[TOP_K:]
    # Discard incidental matches when there is stronger evidence. For example,
    # “语音唤醒” should not also send an unrelated note mentioning only “语音”.
    if ranked:
        cutoff = ranked[0][0] * 0.55
        result.passages = [passage for score, passage in ranked if score >= cutoff]
    return result
