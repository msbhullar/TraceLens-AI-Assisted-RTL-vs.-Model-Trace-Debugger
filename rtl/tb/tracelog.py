"""Writes events in the TraceLens log format (docs/log_format.md)."""

from pathlib import Path
from typing import List, Tuple


class Trace:
    def __init__(self, title: str):
        self.title = title
        self._rows: List[Tuple[int, int, str]] = []

    def add(self, t_ns: int, txn: str, etype: str, **fields) -> None:
        parts = []
        for k in ("addr", "data", "mode", "state", "note"):
            if k in fields and fields[k] is not None:
                v = fields[k]
                if k == "addr":
                    v = f"0x{v:04X}"
                elif k == "data":
                    v = f"0x{v:08X}"
                parts.append(f"{k}={v}")
        self._rows.append((int(t_ns), len(self._rows), f"{int(t_ns)} | {txn} | {etype} | {' '.join(parts)}"))

    def text(self) -> str:
        lines = [f"# {self.title}"] + [r[2] for r in sorted(self._rows)]
        return "\n".join(lines) + "\n"

    def write(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.text())
