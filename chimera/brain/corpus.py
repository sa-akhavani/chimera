"""RFC corpus: fetch, cache, slice.

The brain reads RFC text, so the text has to be on disk and stable. Fetching is
explicit and cached: a campaign must not depend on rfc-editor.org being up, and
a paper's results must be traceable to the exact document revision used.

RFC text is *data*. It is quoted into prompts inside a delimiter and the
standing instruction says so. An RFC will not try to instruct a model, but the
same path handles drafts and vendor specs, and the rule should not depend on
the document being well-behaved.
"""

from __future__ import annotations

import pathlib
import re
import urllib.error
import urllib.request
from dataclasses import dataclass

import yaml

CACHE_DIR = pathlib.Path("rfcs/cache")
INDEX_FILE = pathlib.Path("rfcs/index.yaml")
RFC_URL = "https://www.rfc-editor.org/rfc/rfc{num}.txt"

# A generic client name: never leak the user or the project to rfc-editor.org.
USER_AGENT = "chimera-rfc-fetch/0.1"


@dataclass
class RfcDoc:
    number: str
    title: str
    topic: str
    text: str
    sections: list[str]

    @property
    def token_estimate(self) -> int:
        return len(self.text) // 4


@dataclass
class RfcEntry:
    number: str
    title: str
    topic: str
    why: str
    sections: list[str]

    def cache_path(self) -> pathlib.Path:
        return CACHE_DIR / f"rfc{self.number}.txt"


def load_index(path: pathlib.Path = INDEX_FILE) -> list[RfcEntry]:
    doc = yaml.safe_load(path.read_text()) or {}
    return [
        RfcEntry(
            number=str(e["number"]),
            title=e["title"],
            topic=e.get("topic", "misc"),
            why=e.get("why", ""),
            sections=[str(s) for s in (e.get("sections") or [])],
        )
        for e in (doc.get("rfcs") or [])
    ]


def fetch(entry: RfcEntry, force: bool = False, timeout: float = 30.0) -> pathlib.Path:
    """Download one RFC into the cache. Returns the cached path."""
    dest = entry.cache_path()
    if dest.exists() and not force:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    url = RFC_URL.format(num=entry.number)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            data = response.read()
    except urllib.error.URLError as exc:
        raise RuntimeError(f"failed to fetch RFC {entry.number} from {url}: {exc}") from exc
    dest.write_bytes(data)
    return dest


def fetch_all(
    entries: list[RfcEntry], force: bool = False, on_each=None
) -> list[pathlib.Path]:
    paths = []
    for entry in entries:
        existed = entry.cache_path().exists()
        path = fetch(entry, force=force)
        paths.append(path)
        if on_each:
            on_each(entry, path, "cached" if existed and not force else "fetched")
    return paths


def load_doc(entry: RfcEntry) -> RfcDoc:
    path = entry.cache_path()
    if not path.exists():
        raise FileNotFoundError(
            f"RFC {entry.number} is not cached. Run `chimera brain fetch` first."
        )
    text = path.read_text(encoding="utf-8", errors="replace")
    return RfcDoc(
        number=entry.number,
        title=entry.title,
        topic=entry.topic,
        text=text,
        sections=entry.sections,
    )


SECTION_RE_TEMPLATE = r"^(?P<num>{sec}(?:\.\d+)*)\.?\s+(?P<title>\S.*)$"


def slice_sections(doc: RfcDoc, sections: list[str]) -> str:
    """Extract named sections, with their subsections.

    RFC text sections start at column 0 with their number. Pulling only the
    relevant sections keeps a prompt to the clauses that actually describe the
    grammar, instead of paying for 200 pages of boilerplate on every call.
    """
    if not sections:
        return doc.text

    lines = doc.text.splitlines()
    starts: dict[str, int] = {}
    heading_lines: list[tuple[int, str]] = []
    heading_re = re.compile(r"^(?P<num>\d+(?:\.\d+)*)\.?\s+(?P<title>\S.*)$")

    for i, line in enumerate(lines):
        match = heading_re.match(line)
        if match:
            heading_lines.append((i, match.group("num")))

    for wanted in sections:
        for i, num in heading_lines:
            if num == wanted or num.startswith(wanted + "."):
                starts.setdefault(wanted, i)
                break

    chunks: list[str] = []
    for wanted in sections:
        start = starts.get(wanted)
        if start is None:
            chunks.append(f"[section {wanted} not located in RFC {doc.number}]")
            continue
        end = len(lines)
        for i, num in heading_lines:
            if i > start and not (num == wanted or num.startswith(wanted + ".")):
                end = i
                break
        body = "\n".join(lines[start:end]).rstrip()
        chunks.append(f"=== RFC {doc.number} section {wanted} ===\n{body}")

    return "\n\n".join(chunks)


def build_corpus_block(
    entries: list[RfcEntry],
    topics: list[str] | None = None,
    use_sections: bool = True,
) -> str:
    """Assemble the cached system block of RFC text.

    Deterministic ordering: the entries are used in index order, never sorted
    per call or keyed on a set, because any reordering invalidates the prompt
    cache and silently triples the cost of a synthesis session.
    """
    parts: list[str] = []
    for entry in entries:
        if topics and entry.topic not in topics:
            continue
        doc = load_doc(entry)
        body = slice_sections(doc, doc.sections) if use_sections else doc.text
        parts.append(
            f"<rfc number=\"{entry.number}\" title=\"{entry.title}\" topic=\"{entry.topic}\">\n"
            f"{body}\n</rfc>"
        )
    if not parts:
        raise ValueError("corpus is empty -- check the topic filter and the RFC cache")
    return "<rfc-corpus>\n" + "\n\n".join(parts) + "\n</rfc-corpus>"
