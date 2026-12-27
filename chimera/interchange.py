"""The matrix shared by every interchange mode.

An interchange mode holds a request's bytes fixed and varies exactly one axis
of it -- the method token, the declared media type -- then asks which witnesses
still parse a body. The comparison is the point: not "does this request parse"
but "does the set of requests that carry a body differ across implementations".

The matrix is one axis x witnesses -> verdict, plus the rows worth reading. A
row where every witness agrees tells you nothing; a row that splits is the
result.
"""

from __future__ import annotations

from dataclasses import dataclass, field

ACCEPT_PREFIX = "accept"
REFUSE_VERDICTS = ("reject_app", "reject_server", "no_response")


@dataclass
class InterchangeMatrix:
    """``axis value`` x ``witness`` -> verdict.

    ``axis`` names what is being varied, so a rendered table says `method` or
    `content-type` rather than leaving the reader to guess.
    """

    base_input_id: str
    axis: str = "variant"
    verdicts: dict[str, dict[str, str]] = field(default_factory=dict)

    def record(self, axis_label: str, witness: str, verdict: str) -> None:
        self.verdicts.setdefault(axis_label, {})[witness] = verdict

    def labels(self) -> list[str]:
        return sorted(self.verdicts)

    # Retained because callers and tests speak in methods.
    def methods(self) -> list[str]:
        return self.labels()

    def witnesses(self) -> list[str]:
        seen: set[str] = set()
        for row in self.verdicts.values():
            seen.update(row)
        return sorted(seen)

    def body_carrying(self) -> dict[str, list[str]]:
        """Which witnesses parsed a body, per axis value."""
        return {
            label: sorted(t for t, v in row.items() if v.startswith(ACCEPT_PREFIX))
            for label, row in self.verdicts.items()
        }

    def recovered_canary(self) -> dict[str, list[str]]:
        """Which witnesses recovered the canary intact, per axis value.

        Stronger than ``body_carrying``: a witness can accept a body and report
        nothing useful. For content-type interchange this is the interesting
        set, because recovering the canary from a body whose declared type is
        wrong means the witness ignored the declaration.
        """
        return {
            label: sorted(t for t, v in row.items() if v == "accept_canary")
            for label, row in self.verdicts.items()
        }

    def disagreements(self) -> list[tuple[str, list[str], list[str]]]:
        """Axis values where the fleet splits on whether a body is carried.

        Each entry is (label, parsed, refused).
        """
        out = []
        for label, row in sorted(self.verdicts.items()):
            accept = sorted(t for t, v in row.items() if v.startswith(ACCEPT_PREFIX))
            refuse = sorted(t for t, v in row.items() if v in REFUSE_VERDICTS)
            if accept and refuse:
                out.append((label, accept, refuse))
        return out

    def unanimous(self) -> list[str]:
        """Axis values every witness treated identically. Useful as a control."""
        out = []
        for label, row in sorted(self.verdicts.items()):
            if len(set(row.values())) == 1:
                out.append(label)
        return out

    def render_table(self, max_width: int = 26) -> str:
        witnesses = self.witnesses()
        if not witnesses:
            return "(no results)"
        head = self.axis.ljust(max_width) + " | " + " ".join(
            t[:6].ljust(6) for t in witnesses
        )
        lines = [head, "-" * len(head)]
        for label in self.labels():
            row = self.verdicts[label]
            cells = " ".join(abbrev(row.get(t, "")).ljust(6) for t in witnesses)
            lines.append(label[:max_width].ljust(max_width) + " | " + cells)
        return "\n".join(lines)


def abbrev(verdict: str) -> str:
    return {
        "accept_canary": "OK",
        "accept_renamed": "RENAM",
        "accept_mangled": "MANGL",
        "accept_reordered": "REORD",
        "accept_empty": "EMPTY",
        "reject_app": "rej-a",
        "reject_server": "rej-s",
        "no_response": "none",
        "hang": "HANG",
        "down": "-",
    }.get(verdict, verdict[:6] or "?")
