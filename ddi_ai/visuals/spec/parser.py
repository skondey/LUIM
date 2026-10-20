"""Diagram_Spec parser (task 17.4; Req 31.1-31.3).

Parses the line-based DSL from the design's "Diagram_Spec grammar (EBNF)" into
a :class:`~ddi_ai.visuals.spec.model.DiagramModel`::

    visual <vtype> <id> ["title"]
    category <id> "label"
    node <id> : <category> "label" [icon=<id>] [slot=<int>[,<int>]]
    edge <id> (-> | <- | <-> | --) <id> ["label"]
    code <id> lines=<int>-<int>
    step (show | highlight | zoom | pan) <id> at <beat_id>:<word_index>
    # comment

The parser checks syntax only: each line against its grammar rule, the Visual
type against Req 31.1, string escapes, and duplicate ids. Reference checks
(undefined element, category or icon, Build_Step anchors) live in
``spec/validate.py``.

Every problem becomes a :class:`~ddi_ai.visuals.spec.model.SpecIssue` naming
the 1-based line and the broken rule. All issues are collected and raised
together as one :class:`~ddi_ai.visuals.spec.model.DiagramSpecError`, so the
Visual_Planner can feed the full list back for its single regeneration.

Leniencies (the printer never relies on them): blank lines and comment lines
are allowed anywhere, leading/trailing spaces or tabs on a line are ignored,
CRLF line endings are accepted, and the ``:`` in a ``node`` line may omit its
surrounding spaces.
"""

from __future__ import annotations

import re

from ddi_ai.visuals.spec.model import (
    IDENT_PATTERN,
    VISUAL_TYPES,
    BuildStep,
    Category,
    CodeBlock,
    Connection,
    DiagramModel,
    DiagramSpecError,
    Element,
    SpecIssue,
)

_WS = r"[ \t]+"
_OWS = r"[ \t]*"
_STR = r'"(?:[^"\\]|\\.)*"'
_ID = IDENT_PATTERN
_INT = r"[0-9]+"

_HEADER_RE = re.compile(rf"visual{_WS}(?P<vtype>{_ID}){_WS}(?P<id>{_ID})(?:{_WS}(?P<title>{_STR}))?")
_CATEGORY_RE = re.compile(rf"category{_WS}(?P<id>{_ID}){_WS}(?P<label>{_STR})")
_NODE_RE = re.compile(
    rf"node{_WS}(?P<id>{_ID}){_OWS}:{_OWS}(?P<cat>{_ID}){_WS}(?P<label>{_STR})"
    rf"(?:{_WS}icon=(?P<icon>{_ID}))?"
    rf"(?:{_WS}slot=(?P<slot1>{_INT})(?:,(?P<slot2>{_INT}))?)?"
)
_EDGE_RE = re.compile(
    rf"edge{_WS}(?P<src>{_ID}){_WS}(?P<arrow><->|->|<-|--){_WS}(?P<dst>{_ID})(?:{_WS}(?P<label>{_STR}))?"
)
_CODE_RE = re.compile(rf"code{_WS}(?P<id>{_ID}){_WS}lines=(?P<start>{_INT})-(?P<end>{_INT})")
_STEP_RE = re.compile(
    rf"step{_WS}(?P<action>show|highlight|zoom|pan){_WS}(?P<target>{_ID})"
    rf"{_WS}at{_WS}(?P<beat>{_ID}):(?P<word>{_INT})"
)
_KEYWORD_RE = re.compile(r"[A-Za-z_]+")

#: Rule name -> expected syntax, used in error messages.
SYNTAX: dict[str, str] = {
    "header": 'visual <type> <id> ["title"]',
    "category": 'category <id> "label"',
    "element": 'node <id> : <category> "label" [icon=<id>] [slot=<int>[,<int>]]',
    "connection": 'edge <id> (->|<-|<->|--) <id> ["label"]',
    "code": "code <id> lines=<start>-<end>",
    "step": "step (show|highlight|zoom|pan) <id> at <beat_id>:<word_index>",
}
_RULE_BY_KEYWORD = {
    "visual": "header",
    "category": "category",
    "node": "element",
    "edge": "connection",
    "code": "code",
    "step": "step",
}
_ESCAPES = {"\\": "\\", '"': '"', "n": "\n", "r": "\r", "t": "\t"}
_EXCERPT_CHARS = 60


class _StringError(ValueError):
    pass


def unescape(quoted: str) -> str:
    """Decode a grammar ``string`` token (with its quotes); raises ``_StringError`` on an unknown escape."""
    body = quoted[1:-1]
    out: list[str] = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\":
            nxt = body[i + 1]  # the regex guarantees a character follows a backslash
            if nxt not in _ESCAPES:
                raise _StringError(f"unknown escape \\{nxt} in string (allowed: \\\\ \\\" \\n \\r \\t)")
            out.append(_ESCAPES[nxt])
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _excerpt(text: str) -> str:
    return text if len(text) <= _EXCERPT_CHARS else text[: _EXCERPT_CHARS - 1] + "…"


class _Parser:
    def __init__(self) -> None:
        self.issues: list[SpecIssue] = []
        self.header: tuple[str, str, str | None] | None = None
        self.categories: list[Category] = []
        self.elements: list[Element] = []
        self.connections: list[Connection] = []
        self.code_blocks: list[CodeBlock] = []
        self.steps: list[BuildStep] = []
        self._category_ids: dict[str, int] = {}
        self._element_ids: dict[str, int] = {}  # nodes and code blocks share one namespace (step targets)

    # ------------------------------------------------------------ issues

    def issue(self, line: int, rule: str, message: str, element: str | None = None) -> None:
        self.issues.append(SpecIssue(rule=rule, message=message, line=line, element=element))

    def syntax(self, line: int, rule: str, text: str) -> None:
        self.issue(line, rule, f"expected `{SYNTAX[rule]}`, got {_excerpt(text)!r}")

    def string(self, line: int, quoted: str | None) -> str | None:
        if quoted is None:
            return None
        try:
            return unescape(quoted)
        except _StringError as exc:
            self.issue(line, "string", str(exc))
            return None

    def _claim(self, ids: dict[str, int], ident: str, line: int, what: str) -> bool:
        first = ids.get(ident)
        if first is not None:
            self.issue(line, "duplicate_id", f"{what} id {ident!r} already defined on line {first}", element=ident)
            return False
        ids[ident] = line
        return True

    # ------------------------------------------------------------ lines

    def parse_line(self, n: int, text: str) -> None:
        kw_match = _KEYWORD_RE.match(text)
        rule = _RULE_BY_KEYWORD.get(kw_match.group(0)) if kw_match else None
        if rule is None:
            self.issue(
                n,
                "line",
                f"unknown line {_excerpt(text)!r}; expected a header, category, node, edge, code, step or # comment",
            )
            return
        getattr(self, f"_{rule}")(n, text)

    def _header(self, n: int, text: str) -> None:
        m = _HEADER_RE.fullmatch(text)
        if m is None:
            self.syntax(n, "header", text)
            return
        if self.header is not None:
            self.issue(n, "header", "a Diagram_Spec has exactly one `visual` header")
            return
        vtype = m["vtype"]
        if vtype not in VISUAL_TYPES:
            self.issue(n, "vtype", f"unknown Visual type {vtype!r}; allowed: {', '.join(VISUAL_TYPES)}")
        title = self.string(n, m["title"])
        self.header = (vtype, m["id"], title)

    def _category(self, n: int, text: str) -> None:
        m = _CATEGORY_RE.fullmatch(text)
        if m is None:
            self.syntax(n, "category", text)
            return
        label = self.string(n, m["label"])
        if self._claim(self._category_ids, m["id"], n, "category") and label is not None:
            self.categories.append(Category(id=m["id"], label=label, line=n))

    def _element(self, n: int, text: str) -> None:
        m = _NODE_RE.fullmatch(text)
        if m is None:
            self.syntax(n, "element", text)
            return
        label = self.string(n, m["label"])
        slot: tuple[int, ...] | None = None
        if m["slot1"] is not None:
            slot = (int(m["slot1"]),) if m["slot2"] is None else (int(m["slot1"]), int(m["slot2"]))
        if self._claim(self._element_ids, m["id"], n, "element") and label is not None:
            self.elements.append(
                Element(id=m["id"], category=m["cat"], label=label, icon=m["icon"], slot=slot, line=n)
            )

    def _connection(self, n: int, text: str) -> None:
        m = _EDGE_RE.fullmatch(text)
        if m is None:
            self.syntax(n, "connection", text)
            return
        label = self.string(n, m["label"])
        if m["label"] is not None and label is None:
            return  # bad escape already reported
        self.connections.append(Connection(src=m["src"], arrow=m["arrow"], dst=m["dst"], label=label, line=n))

    def _code(self, n: int, text: str) -> None:
        m = _CODE_RE.fullmatch(text)
        if m is None:
            self.syntax(n, "code", text)
            return
        start, end = int(m["start"]), int(m["end"])
        if start < 1 or end < start:
            self.issue(n, "code", f"line range {start}-{end} must satisfy 1 <= start <= end", element=m["id"])
            return
        if self._claim(self._element_ids, m["id"], n, "code block"):
            self.code_blocks.append(CodeBlock(id=m["id"], start_line=start, end_line=end, line=n))

    def _step(self, n: int, text: str) -> None:
        m = _STEP_RE.fullmatch(text)
        if m is None:
            self.syntax(n, "step", text)
            return
        self.steps.append(
            BuildStep(action=m["action"], target=m["target"], beat_id=m["beat"], word_index=int(m["word"]), line=n)
        )

    # ------------------------------------------------------------ result

    def model(self) -> DiagramModel:
        assert self.header is not None
        vtype, visual_id, title = self.header
        return DiagramModel(
            visual_type=vtype,  # type: ignore[arg-type]  # checked against VISUAL_TYPES above
            visual_id=visual_id,
            title=title,
            categories=tuple(self.categories),
            elements=tuple(self.elements),
            connections=tuple(self.connections),
            code_blocks=tuple(self.code_blocks),
            steps=tuple(self.steps),
        )


def parse(text: str) -> DiagramModel:
    """Parse Diagram_Spec ``text``; raises :class:`DiagramSpecError` listing every syntax issue."""
    if not isinstance(text, str):
        raise TypeError("Diagram_Spec text must be a str")
    p = _Parser()
    first_content_line: int | None = None
    lines = text.split("\n")
    for n, raw in enumerate(lines, start=1):
        line = raw.rstrip("\r").strip(" \t")
        if not line or line.startswith("#"):
            continue
        if first_content_line is None:
            first_content_line = n
            kw = _KEYWORD_RE.match(line)
            if kw is None or kw.group(0) != "visual":
                p.issue(n, "header", f"a Diagram_Spec must start with `{SYNTAX['header']}`")
        p.parse_line(n, line)
    if first_content_line is None:
        p.issue(1, "header", f"empty Diagram_Spec; expected `{SYNTAX['header']}`")
    if p.issues:
        raise DiagramSpecError(p.issues)
    return p.model()
