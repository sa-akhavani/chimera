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


# A synthesis prompt that assembles the whole catalogue would not fit in any
# context window, and a near-miss would be billed before it failed. Refuse above
# this, and say which topic filter to narrow with.
DEFAULT_TOKEN_BUDGET = 180_000


@dataclass
class RfcDoc:
    number: str
    title: str
    topic: str
    status: str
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
    status: str
    why: str
    sections: list[str]

    @property
    def is_superseded(self) -> bool:
        """Obsoleted or historic.

        Not a reason to exclude it -- a parser implements whatever was current
        when it was written, and keeps that behaviour for compatibility long
        after. RFC 2616 predicts deployed HTTP/1.1 behaviour better than RFC
        9112 does. It is a reason to *label* the text, so the brain can treat a
        current-versus-superseded disagreement as the prediction it is.
        """
        return self.status in ("obsoleted", "historic")

    def cache_path(self) -> pathlib.Path:
        return CACHE_DIR / f"rfc{self.number}.txt"


def load_index(path: pathlib.Path = INDEX_FILE) -> list[RfcEntry]:
    doc = yaml.safe_load(path.read_text()) or {}
    return [
        RfcEntry(
            number=str(e["number"]),
            title=e["title"],
            topic=e.get("topic", "misc"),
            status=e.get("status", "current"),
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
    entries: list[RfcEntry],
    force: bool = False,
    on_each=None,
    delay: float = 0.4,
) -> list[pathlib.Path]:
    """Fetch the catalogue into the cache.

    ``delay`` spaces out requests. rfc-editor.org is a volunteer-run archive and
    this walks ~70 documents; a cached entry costs nothing and is not delayed.
    """
    import time

    paths = []
    for entry in entries:
        existed = entry.cache_path().exists()
        path = fetch(entry, force=force)
        paths.append(path)
        if on_each:
            on_each(entry, path, "cached" if existed and not force else "fetched")
        if delay and not (existed and not force):
            time.sleep(delay)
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
        status=entry.status,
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

    # Numbered sections ("5.1.  Multipart Media Type") and lettered appendices,
    # which RFCs write either as "Appendix A.  Title" at the top level or as
    # "A.1.  Title" below it. The appendices matter more than their obscurity
    # suggests: RFC 7230 Appendix A and RFC 7578 Appendix A are clause-by-clause
    # lists of what changed from the specification they replaced, which is a
    # ready-made map of where old and new implementations diverge.
    heading_res = (
        re.compile(r"^(?P<num>\d+(?:\.\d+)*)\.?\s+(?P<title>\S.*)$"),
        re.compile(r"^Appendix\s+(?P<num>[A-Z](?:\.\d+)*)\.?\s+(?P<title>\S.*)$"),
        re.compile(r"^(?P<num>[A-Z](?:\.\d+)+)\.?\s+(?P<title>\S.*)$"),
    )

    for i, line in enumerate(lines):
        for heading_re in heading_res:
            match = heading_re.match(line)
            if match:
                heading_lines.append((i, match.group("num")))
                break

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


def select(
    entries: list[RfcEntry],
    topics: list[str] | None = None,
    statuses: list[str] | None = None,
) -> list[RfcEntry]:
    """Filter the catalogue, preserving index order.

    Order is preserved deliberately: the assembled block is a cached prompt
    prefix, and any reordering invalidates the cache and silently multiplies
    the cost of a synthesis session.
    """
    out = entries
    if topics:
        out = [e for e in out if e.topic in topics]
    if statuses:
        out = [e for e in out if e.status in statuses]
    return out


def build_corpus_block(
    entries: list[RfcEntry],
    topics: list[str] | None = None,
    use_sections: bool = True,
    statuses: list[str] | None = None,
    token_budget: int = DEFAULT_TOKEN_BUDGET,
) -> str:
    """Assemble the cached system block of RFC text.

    Raises if the assembly exceeds ``token_budget``. The catalogue is larger
    than any single prompt on purpose, so this is the normal way to discover
    that a topic filter is needed -- better than a request that is billed and
    then rejected for length.
    """
    selected = select(entries, topics, statuses)
    if not selected:
        raise ValueError(
            "corpus is empty -- check the topic filter and that `chimera brain "
            "fetch` has run. Known topics: "
            + ", ".join(sorted({e.topic for e in entries}))
        )

    parts: list[str] = []
    estimate = 0
    for entry in selected:
        doc = load_doc(entry)
        body = slice_sections(doc, doc.sections) if use_sections else doc.text
        estimate += len(body) // 4
        parts.append(
            f'<rfc number="{entry.number}" title="{entry.title}" '
            f'topic="{entry.topic}" status="{entry.status}">\n'
            f"{body}\n</rfc>"
        )

    if estimate > token_budget:
        topics_present = sorted({e.topic for e in selected})
        raise ValueError(
            f"corpus is ~{estimate:,} tokens, over the {token_budget:,} budget "
            f"({len(selected)} RFCs). Narrow it: --topic "
            + " --topic ".join(topics_present[:3])
            + ", or pass statuses=['current'] to drop the superseded text "
            "(at the cost of the current-versus-superseded comparison)."
        )

    return "<rfc-corpus>\n" + "\n\n".join(parts) + "\n</rfc-corpus>"


def check_sections(entries: list[RfcEntry]) -> list[str]:
    """Report sections named in the index that cannot be located in the text.

    A mis-numbered section does not fail loudly -- `slice_sections` emits a
    placeholder and carries on -- so without this check the one clause that
    mattered can be silently absent from every prompt.
    """
    problems: list[str] = []
    for entry in entries:
        if not entry.sections or not entry.cache_path().exists():
            continue
        sliced = slice_sections(load_doc(entry), entry.sections)
        for section in entry.sections:
            if f"[section {section} not located in RFC {entry.number}]" in sliced:
                problems.append(f"RFC{entry.number}: section {section} not found")
    return problems
