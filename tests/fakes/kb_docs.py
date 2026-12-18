# ruff: noqa: RUF001
"""Loading and scanning helpers for the knowledge-base documents (M4.1, reused by M4.2+).

Pure functions over files or strings: front matter, the statements register, the policy files,
the engine-consistency extractor and the number scanner. Nothing here imports production code.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
KB_DIR = Path(os.environ.get("HARBORLINE_KB_DIR", str(REPO_ROOT / "kb")))  # override: self-checks
POLICY_DIR = REPO_ROOT / "packages" / "policy" / "src" / "policy" / "policies"

FRONT_MATTER_KEYS = frozenset(
    {
        "doc_id",
        "title",
        "version",
        "status",
        "effective_from",
        "effective_to",
        "lang",
        "tags",
    }
)
STATUSES = frozenset({"draft", "published", "superseded"})


class KbFormatError(ValueError):
    """A KB file does not follow the front-matter format."""


class UnknownRuleError(KeyError):
    """An engine statement names a policy or a rule id that does not exist."""


@dataclass(frozen=True)
class KbDoc:
    path: Path
    meta: dict[str, Any]
    body: str
    body_line_offset: int  # lines before the body (front matter incl. both fences)

    @property
    def doc_id(self) -> str:
        return str(self.meta.get("doc_id"))

    @property
    def version(self) -> str:
        return str(self.meta.get("version"))

    @property
    def status(self) -> str:
        return str(self.meta.get("status"))

    @property
    def key(self) -> tuple[str, str]:
        return (self.doc_id, self.version)


# --------------------------------------------------------------------------------------
# Loading
# --------------------------------------------------------------------------------------


def split_front_matter(text: str, name: str = "<text>") -> tuple[dict[str, Any], str, int]:
    """Return (meta, body, number of lines before the body)."""
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        raise KbFormatError(f"{name}: the file must start with a '---' front-matter fence")
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            raw = "\n".join(lines[1:i])
            try:
                meta = yaml.safe_load(raw)
            except yaml.YAMLError as exc:
                raise KbFormatError(f"{name}: front matter is not valid YAML: {exc}") from exc
            if not isinstance(meta, dict):
                raise KbFormatError(f"{name}: front matter must be a mapping")
            return cast("dict[str, Any]", meta), "\n".join(lines[i + 1 :]), i + 1
    raise KbFormatError(f"{name}: front matter has no closing '---' fence")


def parse_doc(path: Path) -> KbDoc:
    meta, body, offset = split_front_matter(path.read_text(encoding="utf-8"), path.name)
    return KbDoc(path=path, meta=meta, body=body, body_line_offset=offset)


def kb_files(kb_dir: Path = KB_DIR) -> list[Path]:
    return sorted(kb_dir.glob("*.md")) if kb_dir.is_dir() else []


def load_documents(kb_dir: Path = KB_DIR) -> list[KbDoc]:
    """All documents under kb/. A missing or empty kb/ is an error, never an empty list."""
    files = kb_files(kb_dir)
    if not files:
        raise AssertionError(f"kb/ has no documents: no *.md files under {kb_dir}")
    return [parse_doc(p) for p in files]


def published(docs: list[KbDoc]) -> list[KbDoc]:
    return [d for d in docs if d.status == "published"]


def superseded(docs: list[KbDoc]) -> list[KbDoc]:
    return [d for d in docs if d.status == "superseded"]


def load_yaml_file(path: Path, what: str) -> dict[str, Any]:
    if not path.is_file():
        raise AssertionError(f"{what} is missing: {path} does not exist")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise AssertionError(f"{what} must be a YAML mapping: {path}")
    return cast("dict[str, Any]", data)


def load_statements(kb_dir: Path = KB_DIR) -> list[dict[str, Any]]:
    data = load_yaml_file(kb_dir / "statements.yaml", "the statements register")
    entries = data.get("statements")
    if not isinstance(entries, list) or not entries:
        raise AssertionError("kb/statements.yaml needs a non-empty 'statements' list")
    items = cast("list[Any]", entries)
    bad = [e for e in items if not isinstance(e, dict)]
    if bad:
        raise AssertionError(f"kb/statements.yaml: entries must be mappings, got {bad[0]!r}")
    return cast("list[dict[str, Any]]", items)


def load_glossary(kb_dir: Path = KB_DIR) -> list[str]:
    data = load_yaml_file(kb_dir / "glossary.yaml", "the glossary")
    terms = data.get("never_translate")
    if not isinstance(terms, list):
        raise AssertionError("kb/glossary.yaml needs a 'never_translate' list")
    return [str(t) for t in cast("list[Any]", terms)]


def load_policies(policy_dir: Path = POLICY_DIR) -> dict[str, dict[str, Any]]:
    """policy_id -> parsed policy file (files without rules, e.g. sanctions.yaml, are skipped)."""
    out: dict[str, dict[str, Any]] = {}
    for p in sorted(policy_dir.glob("*.yaml")):
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
        if isinstance(data, dict) and "rules" in data and "policy_id" in data:
            out[str(cast("dict[str, Any]", data)["policy_id"])] = cast("dict[str, Any]", data)
    return out


# --------------------------------------------------------------------------------------
# Text helpers
# --------------------------------------------------------------------------------------


def collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def collapse_with_map(text: str) -> tuple[str, list[int]]:
    """Whitespace-collapse `text` (runs -> one space, no strip) and map each index back."""
    out: list[str] = []
    idx: list[int] = []
    prev_space = False
    for i, ch in enumerate(text):
        if ch.isspace():
            if prev_space:
                continue
            out.append(" ")
            idx.append(i)
            prev_space = True
        else:
            out.append(ch)
            idx.append(i)
            prev_space = False
    return "".join(out), idx


# --------------------------------------------------------------------------------------
# Engine consistency
# --------------------------------------------------------------------------------------

_DAYS_RE = re.compile(r"days_between\s*\([^()]*\)\s*(?:>=|<=|>|<|==)\s*(\d+)")
_PCT_RE = re.compile(r"\bpct\s*\([^(),]*,\s*(\d+)\s*\)")
_USD_RE = re.compile(r"\busd\s*\([^()]*\)\s*(?:>=|<=|>|<|==)\s*(\d+)")


def expression_values(expr: str) -> set[tuple[int, str]]:
    """(value, unit) pairs an expression gives: days_between > N, pct(x, N), usd(x) <= N."""
    found: set[tuple[int, str]] = set()
    found.update((int(m), "days") for m in _DAYS_RE.findall(expr))
    found.update((int(m), "percent") for m in _PCT_RE.findall(expr))
    found.update((int(m), "USD") for m in _USD_RE.findall(expr))
    return found


def _find_rule(policies: dict[str, dict[str, Any]], policy_id: str, rule_id: str) -> dict[str, Any]:
    policy = policies.get(policy_id)
    if policy is None:
        raise UnknownRuleError(f"unknown policy {policy_id!r}")
    for rule in cast("list[dict[str, Any]]", policy.get("rules", [])):
        if rule.get("id") == rule_id:
            return rule
    raise UnknownRuleError(f"policy {policy_id!r} has no rule {rule_id!r}")


def rule_values(
    policies: dict[str, dict[str, Any]], policy_id: str, rule_id: str
) -> set[tuple[int, str]]:
    """(value, unit) pairs of a rule's `when` and `compute` expressions."""
    rule = _find_rule(policies, policy_id, rule_id)
    exprs: list[str] = []
    when = rule.get("when")
    if isinstance(when, str):
        exprs.append(when)
    compute = rule.get("compute")
    if isinstance(compute, dict):
        exprs.extend(str(v) for v in cast("dict[str, Any]", compute).values())
    found: set[tuple[int, str]] = set()
    for e in exprs:
        found |= expression_values(e)
    return found


def check_engine_entry(entry: dict[str, Any], policies: dict[str, dict[str, Any]]) -> list[str]:
    """Problems of one engine entry against the policy files; [] when consistent.

    Raises UnknownRuleError for an unknown policy or rule id.
    """
    source = entry.get("source")
    if not isinstance(source, dict):
        return [f"{entry.get('id')}: engine source must be {{policy, rule}}"]
    src = cast("dict[str, Any]", source)
    available = rule_values(policies, str(src.get("policy")), str(src.get("rule")))
    problems: list[str] = []
    for v in cast("list[Any]", entry.get("values") or []):
        if not isinstance(v, dict):
            problems.append(f"{entry.get('id')}: value entry {v!r} is not a mapping")
            continue
        vd = cast("dict[str, Any]", v)
        value, unit = vd.get("value"), vd.get("unit")
        if isinstance(value, bool) or not isinstance(value, int):
            problems.append(f"{entry.get('id')}: engine value {value!r} must be an integer")
        elif (value, str(unit)) not in available:
            problems.append(
                f"{entry.get('id')}: ({value} {unit}) is not in rule {src.get('rule')}; "
                f"the policy has {sorted(available)}"
            )
    return problems


# --------------------------------------------------------------------------------------
# Number scanner (amounts, percentages, durations)
# --------------------------------------------------------------------------------------

_NUM_WORDS = "one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve"
_NUM = rf"(?:\d+(?:\.\d+)?|{_NUM_WORDS})"
_CCY = r"(?:USD|EUR|GBP|CNY|RMB|CHF|US\$|[$€£¥])"

SCAN_PATTERNS: dict[str, re.Pattern[str]] = {
    "amount": re.compile(
        rf"(?<![\w$€£¥])(?:{_CCY}\s?\d+(?:,\d{{3}})*(?:\.\d+)?(?:\s?(?:k|m|million)\b)?"
        r"|\d+(?:,\d{3})*(?:\.\d+)?\s?(?:USD|EUR|GBP|CNY|RMB|CHF)\b)",
        re.IGNORECASE,
    ),
    "percent": re.compile(
        r"(?<![\w.])\d+(?:[.,]\d+)?\s?(?:%|per\s?cent\b|percent\b)", re.IGNORECASE
    ),
    "duration": re.compile(
        rf"(?<![\w.,-])(?:{_NUM}(?:\s?(?:-|–|—|to)\s?{_NUM})?\s+"
        r"(?:(?:business|working|calendar)\s+)?(?:days?|weeks?|months?|years?|hours?)\b"
        r"|\d+-(?:day|week|month|year|hour)s?\b)",
        re.IGNORECASE,
    ),
}


@dataclass(frozen=True)
class NumberHit:
    kind: str
    text: str
    start: int  # index in the whitespace-collapsed body
    end: int
    line: int  # 1-based line in the file (front matter counted)


def scan_numbers(body: str, body_line_offset: int = 0) -> list[NumberHit]:
    """Amounts, percentages, durations in a Markdown body; spans index the collapsed body."""
    collapsed, idx = collapse_with_map(body)
    hits: list[NumberHit] = []
    for kind, pat in SCAN_PATTERNS.items():
        for m in pat.finditer(collapsed):
            line = body_line_offset + body.count("\n", 0, idx[m.start()]) + 1
            hits.append(NumberHit(kind, m.group(0), m.start(), m.end(), line))
    return sorted(hits, key=lambda h: (h.start, h.kind))


def wording_spans(body: str, wordings: list[str]) -> list[tuple[int, int]]:
    """Every occurrence of each wording in the collapsed body, as (start, end) spans."""
    collapsed, _ = collapse_with_map(body)
    spans: list[tuple[int, int]] = []
    for w in wordings:
        needle = collapse_ws(w)
        if not needle:
            continue
        pos = collapsed.find(needle)
        while pos != -1:
            spans.append((pos, pos + len(needle)))
            pos = collapsed.find(needle, pos + 1)
    return spans


def uncovered_hits(body: str, wordings: list[str], body_line_offset: int = 0) -> list[NumberHit]:
    """Number hits that lie inside no wording span."""
    spans = wording_spans(body, wordings)
    return [
        h
        for h in scan_numbers(body, body_line_offset)
        if not any(s <= h.start and h.end <= e for s, e in spans)
    ]


# --------------------------------------------------------------------------------------
# Internal figures (approval bands, allowlist)
# --------------------------------------------------------------------------------------

_NOT_DIGIT_BEFORE = r"(?<![\d,.])"
INTERNAL_PATTERNS: list[re.Pattern[str]] = [
    re.compile(
        rf"(?:USD|US\$|EUR|[$€])\s?{_NOT_DIGIT_BEFORE}(?:200|2,?000)(?!\d|,\d)", re.IGNORECASE
    ),
    re.compile(
        rf"{_NOT_DIGIT_BEFORE}(?:200|2,?000)(?!\d|,\d)\s?(?:USD|EUR|dollars)\b", re.IGNORECASE
    ),
    re.compile(r"allowlist|allow-list", re.IGNORECASE),
    re.compile(r"auto[- ]?approv", re.IGNORECASE),
    re.compile(r"approval[- ]bands?", re.IGNORECASE),
    re.compile(r"auto[- ]?execut", re.IGNORECASE),
]


def internal_figures(text: str) -> list[str]:
    """Matches of internal approval figures or phrases in `text`."""
    return [m.group(0) for p in INTERNAL_PATTERNS for m in p.finditer(text)]


# --------------------------------------------------------------------------------------
# Policy rule facts used by the owner-review checks (2026-12-17)
# --------------------------------------------------------------------------------------

_STATUS_EQ_RE = re.compile(r"\border_status\s*==\s*'([A-Z_]+)'")
_STATUS_IN_RE = re.compile(r"\border_status\s+in\s*\[([^\]]*)\]")

# Buyer language for each order status a fee/escalation wording may have to name.
STATUS_PHRASES: dict[str, str] = {
    "IN_PRODUCTION": "in production",
    "READY_TO_SHIP": "ready to ship",
    "ON_HOLD": "on hold",
}


def statuses_in_expression(expr: str) -> set[str]:
    """Order statuses named by `order_status == 'X'` and `order_status in ['X', 'Y']`."""
    found = set(_STATUS_EQ_RE.findall(expr))
    for group in _STATUS_IN_RE.findall(expr):
        found.update(re.findall(r"'([A-Z_]+)'", group))
    return found


def statuses_with_resolution(
    policies: dict[str, dict[str, Any]], policy_id: str, resolution: str
) -> set[str]:
    """Order statuses of the terminal rules whose `then.resolution` equals `resolution`."""
    policy = policies.get(policy_id)
    if policy is None:
        raise UnknownRuleError(f"unknown policy {policy_id!r}")
    found: set[str] = set()
    for rule in cast("list[dict[str, Any]]", policy.get("rules", [])):
        then = rule.get("then")
        if not isinstance(then, dict):
            continue
        if cast("dict[str, Any]", then).get("resolution") != resolution:
            continue
        when = rule.get("when")
        if isinstance(when, str):
            found |= statuses_in_expression(when)
    return found


def rule_decision(policies: dict[str, dict[str, Any]], policy_id: str, rule_id: str) -> str | None:
    """The `then.decision` of a rule (None for compute rules and modifiers)."""
    then = _find_rule(policies, policy_id, rule_id).get("then")
    if not isinstance(then, dict):
        return None
    decision = cast("dict[str, Any]", then).get("decision")
    return None if decision is None else str(decision)


def missing_status_phrases(
    wording: str, statuses: set[str], phrases: dict[str, str] | None = None
) -> list[str]:
    """Statuses whose buyer-language phrase is absent from `wording` (or has no phrase at all)."""
    mapping = STATUS_PHRASES if phrases is None else phrases
    low = collapse_ws(wording).lower()
    problems: list[str] = []
    for status in sorted(statuses):
        phrase = mapping.get(status)
        if phrase is None:
            problems.append(f"{status}: no buyer-language phrase is defined in STATUS_PHRASES")
        elif phrase not in low:
            problems.append(f"{status}: wording does not say {phrase!r}")
    return problems


REFUSAL_RE = re.compile(
    r"\bcan only\b|\bcannot\b|\bcan't\b|\bwill not\b|\bnot accepted\b|\brefus\w*|\breject\w*"
    r"|\bonly act\b",
    re.IGNORECASE,
)
STAFF_CHECK_RE = re.compile(r"(?:checked|reviewed) by our (?:staff|team)", re.IGNORECASE)


def escalate_wording_problems(wording: str) -> list[str]:
    """An engine rule that escalates is worded as a check by staff, never as a refusal."""
    text = collapse_ws(wording)
    problems = [f"refusal wording {m.group(0)!r}" for m in REFUSAL_RE.finditer(text)]
    if not STAFF_CHECK_RE.search(text):
        problems.append("does not say the message is checked/reviewed by our staff")
    return problems


def parse_md_table(text: str) -> dict[str, dict[str, str]]:
    """First Markdown table in text as {first cell: {column header: cell}}."""
    rows = [
        [c.strip() for c in ln.strip().strip("|").split("|")]
        for ln in text.splitlines()
        if ln.strip().startswith("|")
    ]
    if len(rows) < 2:
        return {}
    header, body = rows[0], rows[2:]  # rows[1] is the separator
    return {r[0]: dict(zip(header[1:], r[1:], strict=False)) for r in body if r}


def section_body(body: str, heading_prefix: str) -> str:
    """Body of the '## <heading_prefix>...' section, up to the next '## ' heading."""
    out: list[str] = []
    inside = False
    for ln in body.splitlines():
        if ln.startswith("## "):
            if inside:
                break
            inside = ln[3:].startswith(heading_prefix)
            continue
        if inside:
            out.append(ln)
    return "\n".join(out)
