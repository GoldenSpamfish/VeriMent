"""Fast, iterative S-expression parser, block extractor, and serializer for KiCad 10 files.

Zero external dependencies. Avoids Python recursion depth limits on large `.kicad_pcb`
and `.kicad_sym` files containing tens of thousands of tokens.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Iterator, List, Optional, Sequence, Tuple, Union


@dataclass(frozen=True)
class Sym:
    """Unquoted S-expression atom / keyword."""

    name: str

    def __str__(self) -> str:
        return self.name


SExpr = Union[Sym, str, int, float, List[Any]]

_TOKEN_RE = re.compile(
    r'[\x00- ]*(?:(\()|(\))|"((?:\\.|[^"\\])*\\?)(?:"|$)|([^\x00- ()"]+))',
    re.DOTALL,
)
_UNESCAPE_RE = re.compile(r"\\(.)", re.DOTALL)
_ESC_MAP = {"n": "\n", "r": "\r", "t": "\t"}


def _unescape_cb(m: re.Match[str]) -> str:
    ch = m.group(1)
    return _ESC_MAP.get(ch, ch)


def tokenize_sexpr(text: str) -> Iterator[Tuple[str, str]]:
    """Yield `(kind, value)` tokens where `kind` is `(`, `)`, `str`, or `atom`."""
    for m in _TOKEN_RE.finditer(text):
        li = m.lastindex
        if li == 1:
            yield ("(", "(")
        elif li == 2:
            yield (")", ")")
        elif li == 3:
            raw = m.group(3)
            yield ("str", raw if "\\" not in raw else _UNESCAPE_RE.sub(_unescape_cb, raw))
        else:
            yield ("atom", m.group(4))


def parse_sexpr(text: str, *, coerce_numbers: bool = False) -> SExpr:
    """Parse a single root KiCad S-expression iteratively into nested Python lists.

    Quoted strings become `str`, unquoted tokens become `Sym` (or `int`/`float`
    when `coerce_numbers=True`).
    """
    stack: List[List[Any]] = [[]]
    for kind, val in tokenize_sexpr(text):
        if kind == "(":
            node: List[Any] = []
            stack[-1].append(node)
            stack.append(node)
        elif kind == ")":
            if len(stack) == 1:
                raise ValueError("Unexpected closing ')' in S-expression")
            stack.pop()
        elif kind == "str":
            stack[-1].append(val)
        else:
            if coerce_numbers:
                try:
                    if "." in val or "e" in val or "E" in val:
                        stack[-1].append(float(val))
                    else:
                        stack[-1].append(int(val))
                    continue
                except ValueError:
                    pass
            stack[-1].append(Sym(val))
    if len(stack) != 1:
        raise ValueError(f"Unclosed '(' in S-expression (depth={len(stack) - 1})")
    if not stack[0]:
        return []
    return stack[0][0]


def find_matching_paren(text: str, start_idx: int) -> int:
    """Return index of matching ')' for the '(' at `start_idx`, respecting quoted strings."""
    if start_idx < 0 or start_idx >= len(text) or text[start_idx] != "(":
        raise ValueError(f"Expected '(' at index {start_idx}")
    depth = 0
    in_str = False
    esc = False
    n = len(text)
    for i in range(start_idx, n):
        ch = text[i]
        if esc:
            esc = False
            continue
        if in_str:
            if ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
    raise ValueError(f"Unbalanced '(' starting at index {start_idx}")


def extract_balanced_block(text: str, prefix: str, start_pos: int = 0) -> Optional[str]:
    """Find `prefix` at parenthesis level and return balanced `(...)` slice, or None."""
    idx = text.find(prefix, start_pos)
    while idx >= 0:
        # Ensure prefix starts an S-expression block
        if text[idx] == "(":
            end = find_matching_paren(text, idx)
            return text[idx : end + 1]
        idx = text.find(prefix, idx + 1)
    return None


def find_blocks(text: str, tag: str, start_pos: int = 0) -> List[str]:
    """Extract all balanced blocks beginning with `(<tag> ` or `(<tag>)` after `start_pos`."""
    blocks: List[str] = []
    pat1 = f"({tag} "
    pat2 = f"({tag}\n"
    pat3 = f"({tag}\t"
    n = len(text)
    i = start_pos
    in_str = False
    esc = False
    tlen = len(tag)
    while i < n:
        ch = text[i]
        if esc:
            esc = False
            i += 1
            continue
        if in_str:
            if ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            i += 1
            continue
        if ch == "(" and text.startswith(tag, i + 1):
            nxt = text[i + 1 + tlen : i + 2 + tlen]
            if nxt in (" ", "\t", "\r", "\n", ")"):
                end = find_matching_paren(text, i)
                blocks.append(text[i : end + 1])
                i = end + 1
                continue
        i += 1
    return blocks


def find_direct_child_blocks(block_text: str, tag: str) -> List[str]:
    """Extract direct child balanced blocks `(tag ...)` inside an outer `(...)` block."""
    if not block_text.startswith("("):
        return []
    blocks: List[str] = []
    n = len(block_text)
    depth = 0
    in_str = False
    esc = False
    i = 0
    tlen = len(tag)
    while i < n:
        ch = block_text[i]
        if esc:
            esc = False
            i += 1
            continue
        if in_str:
            if ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            i += 1
            continue
        if ch == "(":
            if depth == 1 and block_text.startswith(tag, i + 1):
                nxt = block_text[i + 1 + tlen : i + 2 + tlen]
                if nxt in (" ", "\t", "\r", "\n", ")"):
                    end = find_matching_paren(block_text, i)
                    blocks.append(block_text[i : end + 1])
                    i = end + 1
                    continue
            depth += 1
        elif ch == ")":
            depth -= 1
        i += 1
    return blocks


def tag_name(node: Any) -> Optional[str]:
    if isinstance(node, list) and node:
        head = node[0]
        return head.name if isinstance(head, Sym) else str(head)
    return None


def iter_children(node: Any, tag: str) -> Iterator[List[Any]]:
    if not isinstance(node, list):
        return
    for item in node[1:]:
        if isinstance(item, list) and tag_name(item) == tag:
            yield item


def first_child(node: Any, tag: str) -> Optional[List[Any]]:
    for item in iter_children(node, tag):
        return item
    return None


def child_val(node: Any, tag: str, default: Any = None) -> Any:
    ch = first_child(node, tag)
    if ch and len(ch) >= 2:
        v = ch[1]
        return v.name if isinstance(v, Sym) else v
    return default


def child_float(node: Any, tag: str, default: float = 0.0) -> float:
    val = child_val(node, tag)
    if val is None:
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def escape_str(s: str) -> str:
    return (
        str(s)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "")
    )


def dump_sexpr(node: Any, indent: int = 0) -> str:
    """Serialize a nested Python S-expression back to KiCad text."""
    if isinstance(node, Sym):
        return node.name
    if isinstance(node, bool):
        return "yes" if node else "no"
    if isinstance(node, int):
        return str(node)
    if isinstance(node, float):
        return f"{node:.6g}"
    if isinstance(node, str):
        return f'"{escape_str(node)}"'
    if isinstance(node, (list, tuple)):
        has_sublists = any(isinstance(x, (list, tuple)) for x in node)
        if not has_sublists:
            return "(" + " ".join(dump_sexpr(x) for x in node) + ")"
        pad = "\t" * indent
        cpad = "\t" * (indent + 1)
        parts = [dump_sexpr(node[0])]
        inline_head: List[str] = []
        idx = 1
        while idx < len(node) and not isinstance(node[idx], (list, tuple)):
            inline_head.append(dump_sexpr(node[idx]))
            idx += 1
        head_str = "(" + " ".join([parts[0], *inline_head])
        if idx >= len(node):
            return head_str + ")"
        lines = [head_str]
        for sub in node[idx:]:
            if isinstance(sub, (list, tuple)):
                lines.append(cpad + dump_sexpr(sub, indent + 1))
            else:
                lines.append(cpad + dump_sexpr(sub, indent + 1))
        lines.append(pad + ")")
        return "\n".join(lines)
    return str(node)
