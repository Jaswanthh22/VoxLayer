"""Deterministic question answering over parsed tables. No I/O, no AI."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import cached_property
from typing import Any

# --------------------------------------------------------------------------- values

MULTIPLIERS = {
    "k": 1e3, "thousand": 1e3, "l": 1e5, "lac": 1e5, "lakh": 1e5, "lakhs": 1e5,
    "m": 1e6, "mn": 1e6, "million": 1e6, "cr": 1e7, "crore": 1e7, "crores": 1e7,
    "b": 1e9, "bn": 1e9, "billion": 1e9,
}
CURRENCY = re.compile(r"[₹$€£]|\b(?:rs\.?|inr|usd|eur|gbp)(?![a-z])", re.I)
NUMBER = re.compile(r"([-+]?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?)\s*([a-z]{0,10}|%)\.?", re.I)


def parse_number(value: Any) -> float | None:
    if value is None:
        return None
    text = CURRENCY.sub("", str(value)).replace(",", "").strip()
    text = re.sub(r"/-$", "", text).strip()
    negative = text.startswith("(") and text.endswith(")")
    if negative:
        text = text[1:-1].strip()
    match = NUMBER.fullmatch(text)
    if not match:
        return None
    number = float(match.group(1)) * MULTIPLIERS.get(match.group(2).lower(), 1)
    return -number if negative else number


DATE_FORMATS = (
    "%Y-%m-%d", "%Y/%m/%d", "%d-%m-%Y", "%d/%m/%Y", "%m/%d/%Y", "%d.%m.%Y", "%d-%b-%Y", "%d %b %Y",
    "%d %B %Y", "%b %d, %Y", "%B %d, %Y", "%b %d %Y", "%d-%b-%y", "%d/%m/%y", "%d-%m-%y", "%m/%d/%y",
)


def parse_date(value: Any) -> date | None:
    text = str(value or "").strip()
    if len(text) < 6 or not any(char.isdigit() for char in text):
        return None
    text = re.sub(r"[T ]\d{1,2}:\d{2}.*$", "", text).strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def fmt_number(value: float) -> str:
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}"


# --------------------------------------------------------------------------- words

CONCEPTS = {  # question word -> column words that mean the same thing
    "revenue": {"revenue", "sale", "amount", "turnover", "total", "value"},
    "profit": {"profit", "margin", "earning"},
    "cost": {"cost", "expense", "spend", "spending"},
    "price": {"price", "rate", "mrp"},
    "stock": {"stock", "inventory", "quantity", "qty", "unit"},
    "credit": {"credit", "due", "outstanding", "owed", "owe", "balance", "debt", "receivable", "unpaid"},
    "paid": {"paid", "received", "collected"},
    "age": {"age"},
    "salary": {"salary", "wage", "pay"},
}
DIMENSIONS = {
    "customer": {"customer", "client", "buyer"},
    "product": {"product", "item", "sku", "good"},
    "employee": {"employee", "staff", "worker"},
    "supplier": {"supplier", "vendor"},
}
# Weak words describe a metric only when nothing more specific is in the question.
WEAK_METRIC_WORDS = {"total", "value", "unit", "pay", "amount"}
DEFAULT_METRICS = ("revenue", "credit", "profit")
OWNER_WORDS = {"manage", "manager", "handle", "owner", "own", "responsible"}
STOP = set(
    """a an the this that these those which what who whom whose where when why how is are was were be been do does did
    have has had i me my we us our you your their they it its of to on in at by for from with and or as than then please
    show give tell list find get see can could would should will much many number count all any each per every wise
    total sum overall combined average avg mean top best highest most largest biggest maximum max bottom lowest least
    worst smallest minimum min low running below under above over more less reorder restock need level out
    record records row rows entry entries order orders transaction transactions data file files sheet sheets
    compare compared comparison versus vs between growth drove drive driven made make generate generated so far
    today yesterday month months year years week weeks day days last previous current now recent first
    about there detail details info information name names business company store shop sold bought
    rupee rupees dollar dollars currently until date dates report indexed uploaded workspace also go went up down""".split()
)
MONTHS = {name: i for i, names in enumerate(
    ("january jan", "february feb", "march mar", "april apr", "may", "june jun", "july jul", "august aug",
     "september sep sept", "october oct", "november nov", "december dec"), start=1) for name in names.split()}


def singular(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("sses", "xes", "ches", "shes")):
        return word[:-2]
    if word.endswith("s") and not word.endswith(("ss", "us", "is")) and len(word) > 3:
        return word[:-1]
    return word


def words(text: str) -> list[str]:
    return [singular(w) for w in re.findall(r"[^\W_]+", re.sub(r"['’]s\b", "", text.lower()))]


STOP_FORMS = STOP | {singular(w) for w in STOP}
ALL_METRIC_WORDS = set().union(*CONCEPTS.values())


def pretty(column: str) -> str:
    return column.replace("_", " ")


def plural(count: int, noun: str) -> str:
    if count == 1:
        return noun
    if noun.endswith("y") and noun[-2:-1] not in "aeiou":
        return noun[:-1] + "ies"
    return noun + ("es" if noun.endswith(("s", "x", "ch", "sh")) else "s")


# --------------------------------------------------------------------------- tables

@dataclass
class Table:
    """One indexed sheet. Each record is a dict that also carries `record_id`."""
    sheet_id: int
    filename: str
    sheet_name: str
    headers: list[str]
    records: list[dict[str, Any]]
    source_id: int = 0
    joined: list["Table"] = field(default_factory=list)  # lookup sheets merged into this one

    @property
    def label(self) -> str:
        return f"{self.filename} → {self.sheet_name}"

    def values(self, column: str) -> list[str]:
        return [v for r in self.records if (v := str(r.get(column) or "").strip())]

    def _is(self, column: str, parser, share: float = 0.7) -> bool:
        values = self.values(column)[:300]
        return bool(values) and sum(parser(v) is not None for v in values) >= share * len(values)

    @cached_property
    def date_columns(self) -> list[str]:
        return [h for h in self.headers if self._is(h, parse_date)]

    @cached_property
    def numeric_columns(self) -> list[str]:
        ids = {"id", "phone", "mobile", "zip", "pincode", "pin", "code", "number", "no", "year", "sno"}
        return [h for h in self.headers
                if h not in self.date_columns and not ids & set(words(h)) and self._is(h, parse_number)]

    @cached_property
    def text_columns(self) -> list[str]:
        skip = set(self.date_columns) | set(self.numeric_columns)
        return [h for h in self.headers if h not in skip and not {"phone", "mobile", "email"} & set(words(h))]

    @cached_property
    def column_words(self) -> set[str]:
        return {w for h in self.headers for w in words(h)}

    @cached_property
    def value_index(self) -> dict[str, list[tuple[str, str, frozenset[str]]]]:
        """word -> [(column, value, all words of value)] for text columns."""
        index: dict[str, list[tuple[str, str, frozenset[str]]]] = {}
        for column in self.text_columns:
            for value in dict.fromkeys(self.values(column)):
                tokens = frozenset(words(value))
                if 0 < len(tokens) <= 8:
                    for token in tokens:
                        index.setdefault(token, []).append((column, value, tokens))
        return index


def with_joins(tables: list[Table]) -> list[Table]:
    """Add merged views: a sheet plus a lookup sheet that has exactly one row per shared key."""
    out = list(tables)
    for fact in tables:
        for lookup in tables:
            if lookup is fact or len(lookup.records) < 2 or len(lookup.records) > 20000:
                continue
            for key in fact.text_columns:
                if key not in lookup.text_columns:
                    continue
                keys = [str(r.get(key) or "").strip() for r in lookup.records]
                mine = set(fact.values(key))
                if "" in keys or len(set(keys)) != len(keys) or len(mine & set(keys)) < max(2, 0.8 * len(mine)):
                    continue
                extra = [h for h in lookup.headers if h not in fact.headers]
                if not extra or lookup.numeric_columns and len(mine) < len(fact.records):
                    continue  # repeating the lookup's numbers on many rows would inflate totals
                rows = dict(zip(keys, lookup.records))
                records = [{**r, **{h: rows.get(str(r.get(key) or "").strip(), {}).get(h, "") for h in extra}} for r in fact.records]
                out.append(Table(fact.sheet_id, fact.filename, fact.sheet_name, fact.headers + extra, records, fact.source_id, [lookup]))
                break
    return out


# --------------------------------------------------------------------------- dates in questions

@dataclass
class Period:
    start: date
    end: date
    label: str


def _month(year: int, month: int) -> Period:
    end = date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
    return Period(date(year, month, 1), end, date(year, month, 1).strftime("%B %Y"))


def _prev_month(day: date) -> Period:
    last = day.replace(day=1) - timedelta(days=1)
    return _month(last.year, last.month)


def find_periods(question: str, today: date, years_in_data: set[int]) -> list[Period]:
    """Periods mentioned in the question, in the order they appear."""
    q = question.lower()
    found: list[tuple[int, Period]] = []

    def add(pattern: str, make) -> None:
        for m in re.finditer(pattern, q):
            found.append((m.start(), make(m)))

    month_names = "|".join(sorted(MONTHS, key=len, reverse=True))

    def add_day(pattern: str, year: str, month: str, day: str) -> None:
        nonlocal q
        for m in re.finditer(pattern, q):
            parts = m.groupdict()
            try:
                month_number = MONTHS.get(parts[month]) or int(parts[month])
                value = date(int(parts[year] or (max(years_in_data) if years_in_data else today.year)), month_number, int(parts[day]))
            except ValueError:
                continue
            found.append((m.start(), Period(value, value, value.strftime("%d %B %Y").lstrip("0"))))
            q = q[:m.start()] + " " * (m.end() - m.start()) + q[m.end():]  # don't also read it as a month

    add_day(r"\b(?P<y>20\d\d)[-/](?P<m>\d{1,2})[-/](?P<d>\d{1,2})\b", "y", "m", "d")
    add_day(rf"\b(?P<d>\d{{1,2}})(?:st|nd|rd|th)?(?: of)? (?P<m>{month_names})\b(?:,? (?P<y>20\d\d))?", "y", "m", "d")
    add_day(rf"\b(?P<m>{month_names}) (?P<d>\d{{1,2}})(?:st|nd|rd|th)?\b(?:,? (?P<y>20\d\d))?", "y", "m", "d")

    monday = today - timedelta(days=today.weekday())
    add(r"\b(?:this|current) month\b|\bthis month(?=['’]s)", lambda m: _month(today.year, today.month))
    add(r"\b(?:last|previous) month\b", lambda m: _prev_month(today))
    add(r"\b(?:this|current) year\b", lambda m: Period(date(today.year, 1, 1), date(today.year, 12, 31), str(today.year)))
    add(r"\b(?:last|previous) year\b", lambda m: Period(date(today.year - 1, 1, 1), date(today.year - 1, 12, 31), str(today.year - 1)))
    add(r"\b(?:this|current) week\b", lambda m: Period(monday, monday + timedelta(days=6), "this week"))
    add(r"\b(?:last|previous) week\b", lambda m: Period(monday - timedelta(days=7), monday - timedelta(days=1), "last week"))
    add(r"\btoday\b", lambda m: Period(today, today, "today"))
    add(r"\byesterday\b", lambda m: Period(today - timedelta(days=1), today - timedelta(days=1), "yesterday"))
    add(r"\b(?:last|past) (\d{1,3}) days\b", lambda m: Period(today - timedelta(days=int(m[1]) - 1), today, f"the last {m[1]} days"))

    names = "|".join(sorted((n for n in MONTHS if n not in {"may", "mar", "march"}), key=len, reverse=True))
    ambiguous = r"(?<=in )(?:may|march|mar)|(?<=for )(?:may|march|mar)|(?<=vs )(?:may|march|mar)|(?<=with )(?:may|march|mar)|(?:may|march|mar)(?= \d{4})"
    default_year = max(years_in_data) if years_in_data else today.year
    add(rf"\b({names}|{ambiguous})\b(?:,?\s+(20\d\d))?", lambda m: _month(int(m[2] or default_year), MONTHS[m[1]]))
    month_years = {p.start.year for _, p in found}
    for m in re.finditer(r"\b(?:in|during|for|year) (20\d\d)\b", q):
        if int(m[1]) not in month_years:
            found.append((m.start(), Period(date(int(m[1]), 1, 1), date(int(m[1]), 12, 31), m[1])))
    ordered: list[Period] = []
    for _, period in sorted(found, key=lambda item: item[0]):
        if period not in ordered:
            ordered.append(period)
    return ordered


# --------------------------------------------------------------------------- understanding

@dataclass
class Intent:
    compare: bool = False
    low_stock: bool = False
    top: bool = False
    bottom: bool = False
    average: bool = False
    count: bool = False
    total: bool = False
    count_rows: bool = False
    overview: bool = False
    listing: bool = False
    by: list[str] = field(default_factory=list)

    @classmethod
    def of(cls, question: str) -> "Intent":
        q = question.lower()

        def has(pattern: str) -> bool:
            return bool(re.search(rf"\b(?:{pattern})\b", q))

        counting = has(r"how many|(?<!phone )(?<!mobile )(?<!account )(?<!invoice )(?<!order )(?<!contact )number of|count|counts")
        return cls(
            compare=has(r"compare|compared|comparison|versus|vs|month over month|growth"),
            low_stock=has(r"running low|run low|low on|low stock|low in stock|low inventory|out of stock|below (?:the )?reorder|reorder(?! level| point| quantity)|re-order|restock|running out"),
            top=has(r"top|highest|most|best|largest|biggest|maximum|max|greatest"),
            bottom=has(r"lowest|least|bottom|worst|smallest|minimum|min|fewest"),
            average=has(r"average|avg|mean"),
            count=counting,
            total=has(r"total|totals|sum|overall|how much|combined|altogether"),
            count_rows=counting and has(r"records?|rows?|entries|entry|orders?|transactions?"),
            overview=has(r"summari[sz]e|summary|overview|describe|explain") or bool(re.search(
                r"\bwhat(?:'s|’s| is| are| does)?\s(?:in |inside )?.*\b(?:about|contain|contains|inside|columns?|fields?)\b|\bwhat(?:'s|’s| is) (?:in|inside)\b|\b(?:what|which) (?:data|files?|sheets?|columns?|fields?)\b", q)),
            listing=has(r"show|list|display|give me|preview"),
            by=[singular(w) for m in re.finditer(r"\b(?:by|per|each|every)\s+(\w+)(?:\s+(\w+))?", q) for w in m.groups() if w]
               + [singular(w) for w in re.findall(r"\b(\w+)[- ]wise\b", q)],
        )


@dataclass
class Reading:
    """How one question maps onto one table."""
    table: Table
    metric: str | None
    metric_explicit: bool
    dimension: str | None
    dimension_explicit: bool
    filters: dict[str, list[str]]
    requested: list[str]
    unknown: set[str]
    score: float
    missing_metric: bool
    missing_dimension: str | None
    named: bool

    def requested_numeric(self) -> bool:
        return any(c in self.table.numeric_columns for c in self.requested)

    def requested_other(self, metric: str | None) -> bool:
        """Is a non-numeric column (not the date) being asked about?"""
        ignore = {metric, *self.table.numeric_columns, *self.table.date_columns}
        return any(c not in ignore for c in self.requested)


def read_question(question: str, intent: Intent, table: Table, skip_words: set[str]) -> Reading:
    tokens = words(question)
    token_set = set(tokens)
    consumed: set[str] = set(skip_words)
    score = 0.0

    # --- metric
    asked_metric = token_set & ALL_METRIC_WORDS
    if intent.count:  # "how many customers are paid": a status, not an amount
        states = {t for t in asked_metric if any(h[2] == {t} for h in table.value_index.get(t, []))}
        if states and not any(states < set(words(c)) <= token_set for c in table.numeric_columns):
            asked_metric -= states
    strong = asked_metric - WEAK_METRIC_WORDS
    best: tuple[float, str | None] = (0, None)
    for column in table.numeric_columns:
        cw = set(words(column))
        s = 3.0 * len(cw & strong) + 1.5 * len(cw & (token_set - STOP_FORMS - strong - (ALL_METRIC_WORDS - asked_metric)))
        if cw <= token_set:
            s += 3
        for members in CONCEPTS.values():
            if members & (strong or asked_metric - {"total"}) and members & cw:
                s += 2
        if {"reorder", "minimum", "threshold"} & cw and not cw & {"price", "cost"} and "level" not in token_set:
            s -= 2
        if s > best[0]:
            best = (s, column)
    metric, metric_explicit = best[1], best[1] is not None
    if metric:
        metric_words = set(words(metric)) & token_set
        consumed |= metric_words | asked_metric
        score += 4 + best[0]
    # A metric was named that this table does not have: never substitute another one.
    column_hit = token_set & table.column_words
    missing_metric = bool(strong) and not metric and not strong & column_hit and not any(t in table.value_index for t in strong)
    if not metric and not missing_metric:
        for concept in DEFAULT_METRICS:
            metric = next((c for c in table.numeric_columns if set(words(c)) & CONCEPTS[concept]), None)
            if metric:
                break

    # --- dimension
    def best_text(candidates: list[str]) -> str | None:
        return min(candidates, key=lambda c: ("id" in words(c) or "code" in words(c), "name" not in words(c)), default=None)

    dimension = None
    ordered = intent.by + tokens
    for token in ordered:
        group = next((m for m in DIMENSIONS.values() if token in m), None)
        if group:
            found = best_text([c for c in table.text_columns if set(words(c)) & group])
        elif token not in STOP_FORMS or token in intent.by:
            found = best_text([c for c in table.text_columns if token in words(c)])
        else:
            found = None
        if found:
            dimension = found
            consumed |= {token} | (group or set())
            break
    dimension_explicit = dimension is not None
    if dimension_explicit:
        score += 4
    # A dimension asked for but not present here.
    asked_dims = [m for m in DIMENSIONS.values() if m & token_set]
    if asked_dims and not any(m & table.column_words for m in asked_dims):
        score -= 3
    absent = [name for name, m in DIMENSIONS.items() if m & token_set]
    missing_dimension = absent[0] if asked_dims and not any(m & table.column_words for m in asked_dims) else None

    # --- filters on cell values
    filters: dict[str, list[str]] = {}
    candidates: dict[str, set[tuple[str, str]]] = {}
    matched_words: set[str] = set()
    for token in token_set - STOP_FORMS - consumed:
        holders = [h for h in table.value_index.get(token, []) if len(token) >= 3 or len(h[2]) == 1]
        if token in table.column_words or any(token in m for m in DIMENSIONS.values()):
            holders = [h for h in holders if h[2] <= token_set]  # needs the whole value
        if not holders:
            continue
        top_hits = max(len(h[2] & token_set) for h in holders)
        for column, value, value_tokens in holders:
            if len(value_tokens & token_set) == top_hits:
                candidates.setdefault(column, set()).add((value, token))
    # If one word matches several columns, keep the column with the fullest match.
    for column, hits in sorted(
        candidates.items(),
        key=lambda item: -max(len(set(words(v)) & token_set) / len(set(words(v))) for v, _ in item[1]),
    ):
        fresh = [(v, t) for v, t in hits if t not in matched_words]
        if not fresh:
            continue
        filters[column] = sorted({v for v, _ in fresh})
        matched_words |= {t for _, t in fresh} | {w for v, _ in fresh for w in words(v) if w in token_set}
    consumed |= matched_words
    score += 3 * len(filters)

    if token_set & OWNER_WORDS:
        owner = next((c for c in table.text_columns if set(words(c)) & {"owner", "manager"}), None)
        if owner:
            token_set |= set(words(owner))
            consumed |= OWNER_WORDS
    # --- columns asked about ("account owner for X")
    requested = [c for c in table.headers if c not in filters and (cw := set(words(c)) - {"name"}) and cw <= token_set]
    consumed |= {w for c in requested for w in words(c)}
    score += 2 * len(requested)
    score += 0.5 * len((token_set - STOP_FORMS) & table.column_words)

    # --- explicit mention of the file or sheet
    phrase = f" {' '.join(tokens)} "
    named = False
    for name in {table.sheet_name, re.sub(r"\.[a-z]+$", "", table.filename, flags=re.I)}:
        name_words = words(name)
        if name_words and f" {' '.join(name_words)} " in phrase and (len(name_words) > 1 or "sheet" in token_set or "file" in token_set):
            score += 20
            named = True
            consumed |= set(name_words)
        else:
            overlap = set(name_words) & token_set
            score += 0.4 * len(overlap)
            if (intent.overview or intent.listing) and overlap and overlap <= STOP_FORMS | set(name_words):
                score += 2 * len(overlap)
                named = named or bool(overlap - STOP_FORMS)
                consumed |= overlap

    known = consumed | STOP_FORMS | table.column_words | asked_metric | set().union(*DIMENSIONS.values()) | set(MONTHS)
    unknown = {t for t in token_set if t not in known and not t.isdigit() and len(t) > 1}
    score -= 1.0 * len(unknown)
    if table.joined:
        score -= 0.5  # use the plain sheet unless the lookup columns are needed
    return Reading(table, metric, metric_explicit, dimension, dimension_explicit, filters, requested, unknown, score,
                   missing_metric, missing_dimension, named)


# --------------------------------------------------------------------------- answering

@dataclass
class Result:
    answer: str
    rows: list[dict[str, Any]]
    table: Table
    record_ids: list[int]


NUMBER_WORDS = {w: i for i, w in enumerate("one two three four five six seven eight nine ten".split(), start=1)}


def _limit(question: str, default: int) -> int:
    m = re.search(r"\b(?:top|bottom|first|best|highest|lowest|worst)\s+(\d+|" + "|".join(NUMBER_WORDS) + r")\b", question.lower())
    if not m:
        return default
    return min(50, max(1, NUMBER_WORDS.get(m[1]) or int(m[1])))


def _date_column(table: Table, tokens: set[str]) -> str | None:
    columns = table.date_columns
    if not columns:
        return None

    def rank(column: str) -> tuple:
        cw = set(words(column))
        return (-len(cw & (tokens - STOP_FORMS)), bool(cw & {"due", "updated", "update", "modified", "expiry", "birth"}), columns.index(column))

    return min(columns, key=rank)


def _where(filters: dict[str, list[str]], period: Period | None) -> str:
    parts = [" or ".join(v for v in values[:4]) for values in filters.values()]
    text = f" for {', '.join(parts)}" if parts else ""
    if period and period.start == period.end and period.label[0].isdigit():
        return text + f" on {period.label}"
    return text + (f" in {period.label}" if period and period.label[0] not in "tly" else f" ({period.label})" if period else "")


def _ids(records: list[dict[str, Any]]) -> list[int]:
    return [r["record_id"] for r in records][:50]


OVERVIEW_WORDS = {singular(w) for w in "summarize summarise summary overview describe explain about contain column field data file sheet inside indexed what".split()}


def describe(table: Table) -> str:
    parts = [f"{table.filename} has {len(table.records):,} {plural(len(table.records), 'row')} with {', '.join(map(pretty, table.headers[:12]))}"]
    for c in table.numeric_columns[:3]:
        numbers = [v for r in table.records if (v := parse_number(r.get(c))) is not None]
        parts.append(f"total {pretty(c)} is {fmt_number(round(sum(numbers), 2))}")
    column = _date_column(table, set())
    dates = sorted(d for r in table.records if column and (d := parse_date(r.get(column))))
    if dates:
        parts.append(f"{pretty(column)} runs from {dates[0]} to {dates[-1]}")
    return "; ".join(parts) + "."


def overview(question: str, reading: "Reading | None", tables: list[Table]) -> Result:
    if reading or len(tables) == 1:
        table = next(t for t in tables if t.sheet_id == reading.table.sheet_id) if reading else tables[0]
        return Result(describe(table), [dict(r) for r in table.records[:10]], table, _ids(table.records[:10]))
    rows = [{"file": t.filename, "sheet": t.sheet_name, "records": len(t.records), "columns": ", ".join(map(pretty, t.headers[:8]))} for t in tables]
    names = ", ".join(f"{t.filename} ({len(t.records):,} rows)" for t in tables[:6])
    return Result(f"{len(tables)} {plural(len(tables), 'sheet')}: {names}.", rows, tables[0], [])


def suggest(tables: list[Table], today: date | None = None, limit: int = 4) -> list[str]:
    """Example questions for these sheets. Only ones that produce a calculated answer are offered."""
    ideas: list[str] = []
    for t in tables:
        stock = next((c for c in t.numeric_columns if set(words(c)) & CONCEPTS["stock"]), None)
        if stock and any({"reorder", "minimum", "threshold"} & set(words(c)) for c in t.numeric_columns):
            ideas.append("Which products are running low on stock?")
        metrics = [c for c in t.numeric_columns if not {"reorder", "minimum", "threshold"} & set(words(c))]
        metric = next((c for c in metrics if set(words(c)) & CONCEPTS["credit"]), None) or (metrics[0] if metrics else None)
        name = next((c for c in t.text_columns if "name" in words(c)), None) or next((c for c in t.text_columns if "id" not in words(c)), None)
        noun = pretty(name).removesuffix(" name") if name else ""
        if metric and name:
            ideas.append(f"Which {noun} has the highest {pretty(metric)}?")
        if metric:
            ideas.append(f"What is the total {pretty(metric)}?")
            if t.date_columns:
                ideas.append(f"What is the average {pretty(metric)}?")
        for c in t.text_columns:
            distinct = set(t.values(c))
            if c != name and 2 <= len(distinct) < len(t.records) and (not metric or len(distinct) <= max(2, len(t.records) // 2)):
                if metric:
                    ideas.append(f"Total {pretty(metric)} by {pretty(c)}")
                elif name:
                    ideas.append(f"How many {plural(2, noun)} are in {sorted(distinct)[0]}?")
                break
        if not metric and name:
            ideas.append(f"List all {plural(2, noun)}")
    good = []
    for idea in dict.fromkeys(ideas):
        result = answer(idea, tables, today)
        if result and result.rows:
            good.append(idea)
    return good[:limit]


def answer(question: str, tables: list[Table], today: date | None = None) -> Result | None:
    """Best deterministic answer, or None when the question should go to retrieval."""
    if not tables:
        return None
    today = today or date.today()
    base = tables
    tables = with_joins(base)
    intent = Intent.of(question)
    tokens = words(question)
    skip_words = set(MONTHS) if find_periods(question, today, set()) else set()
    readings = [read_question(question, intent, t, skip_words) for t in tables]
    wants_date = bool(find_periods(question, today, set()))
    for reading in readings:
        if wants_date and reading.table.date_columns:
            reading.score += 2
        if reading.table.date_columns and reading.table.numeric_columns and {"order", "sale", "transaction", "purchase"} & set(tokens):
            reading.score += 1.5  # looks like a transactions sheet
    reading = max(readings, key=lambda r: (r.score, len(r.table.records)))
    table, filters, metric = reading.table, dict(reading.filters), reading.metric

    if intent.count_rows and not filters and not wants_date and reading.score < 15 and re.search(r"\b(records?|rows?|entries)\b", question.lower()):
        total = sum(len(t.records) for t in base)
        rows = [{"file": t.filename, "sheet": t.sheet_name, "records": len(t.records)} for t in base]
        where = f"across {len(base)} {plural(len(base), 'sheet')}" if len(base) > 1 else f"in {table.sheet_name}"
        return Result(f"There are {total:,} records {where}.", rows, table, [])

    calculating = intent.top or intent.bottom or intent.average or intent.count or intent.total or intent.compare or intent.low_stock or intent.by
    if intent.overview and not calculating and not filters and not (reading.unknown - OVERVIEW_WORDS) and (reading.named or not (set(tokens) - STOP_FORMS - OVERVIEW_WORDS - table.column_words - ALL_METRIC_WORDS)):
        return overview(question, reading if reading.named else None, base)
    # "show inventory", "list customers"
    if intent.listing and not calculating and not filters and not wants_date and not reading.unknown:
        if reading.dimension_explicit and not reading.requested_numeric():
            values = list(dict.fromkeys(table.values(reading.dimension)))
            noun = plural(len(values), pretty(reading.dimension).removesuffix(" name"))
            text = f"{len(values):,} {noun} in {table.filename}: {', '.join(values[:8])}{'…' if len(values) > 8 else ''}."
            return Result(text, [{reading.dimension: v} for v in values[:50]], table, _ids(table.records))
        if reading.named or reading.metric_explicit:
            return Result(f"Showing {min(25, len(table.records))} of {len(table.records):,} rows from {table.filename}.", [dict(r) for r in table.records[:25]], table, _ids(table.records[:25]))

    aggregate = intent.top or intent.bottom or intent.average or intent.count or intent.total or intent.compare
    simple_metric = reading.metric_explicit and (filters or wants_date) and not reading.requested_other(metric)
    if not (aggregate or intent.low_stock or filters or simple_metric or (reading.metric_explicit and intent.by)):
        return None
    if reading.missing_metric and not intent.count:
        if (intent.top or intent.bottom or intent.by) and reading.dimension_explicit:
            asked = sorted((set(tokens) & ALL_METRIC_WORDS) - WEAK_METRIC_WORDS)[0]
            return Result(f"No sheet here has both {pretty(reading.dimension)} and {asked}, so I cannot rank or group one by the other.", [], table, [])
        return None
    if reading.missing_dimension and (intent.top or intent.bottom or intent.by) and not intent.low_stock:
        what = f"break {pretty(metric)} down" if metric else "rank anything"
        return Result(f"{table.filename} has no {reading.missing_dimension} column, so I cannot {what} by {reading.missing_dimension}.", [], table, [])

    # "total revenue for Zephyr" where Zephyr is not in the data: say so, don't answer for everyone.
    if reading.unknown:
        after = {singular(w) for w in re.findall(r"\b(?:for|from|in|at|by|of)\s+(?:the\s+)?([^\W_]+)", question.lower())}
        blocked = sorted(reading.unknown & after)
        if blocked and not intent.low_stock:
            return Result(f"I could not find “{blocked[0]}” in {table.filename}, so I have not calculated this.", [], table, [])
        if not aggregate and not filters:
            return None

    # --- date filter
    records = table.records
    period: Period | None = None
    periods: list[Period] = []
    date_column = _date_column(table, set(tokens))
    if wants_date:
        if not date_column:
            return Result(f"{table.sheet_name} has no date column, so I cannot filter it by date.", [], table, [])
        days = {r["record_id"]: d for r in records if (d := parse_date(r.get(date_column)))}
        periods = find_periods(question, today, {d.year for d in days.values()})
        if not intent.compare:
            period = periods[0]

    def in_period(rows: list[dict[str, Any]], p: Period) -> list[dict[str, Any]]:
        return [r for r in rows if (d := days.get(r["record_id"])) and p.start <= d <= p.end]

    def apply(rows: list[dict[str, Any]], f: dict[str, list[str]]) -> list[dict[str, Any]]:
        return [r for r in rows if all(str(r.get(c) or "").strip() in v for c, v in f.items())]

    def total_of(rows: list[dict[str, Any]], column: str) -> float:
        return round(sum(v for r in rows if (v := parse_number(r.get(column))) is not None), 2)

    # --- comparison
    if intent.compare and metric:
        name = pretty(metric)
        if len(periods) >= 1:
            if len(periods) == 1:
                periods.append(_prev_month(periods[0].start))
            scope = apply(records, filters)
            a, b = periods[0], periods[1]
            sides = [(p, in_period(scope, p)) for p in (a, b)]
            rows = [{"period": p.label, name.replace(" ", "_"): total_of(r, metric), "records": len(r)} for p, r in sides]
            va, vb = total_of(sides[0][1], metric), total_of(sides[1][1], metric)
            if not sides[0][1] and not sides[1][1]:
                text = f"There are no records in {a.label} or {b.label}."
            else:
                text = f"{name.capitalize()}{_where(filters, None)} was {fmt_number(va)} in {a.label} versus {fmt_number(vb)} in {b.label}"
                empty = [p.label for p, r in sides if not r]
                if empty:
                    text += f" (no records in {empty[0]}, so a change cannot be calculated)."
                elif (old := va if a.start < b.start else vb):
                    new = vb if a.start < b.start else va
                    text += f", {'up' if new >= old else 'down'} {abs(new - old) / abs(old) * 100:.1f}%."
                else:
                    text += "."
            return Result(text, rows, table, _ids([r for _, rs in sides for r in rs]))
        multi = next((c for c, v in filters.items() if len(v) >= 2), None)
        if multi:
            others = {c: v for c, v in filters.items() if c != multi}
            groups = {v: total_of(apply(records, {**others, multi: [v]}), metric) for v in filters[multi]}
            ranked = sorted(groups.items(), key=lambda kv: -kv[1])
            text = "; ".join(f"{k}: {fmt_number(v)}" for k, v in ranked)
            return Result(f"{name.capitalize()} compared — {text}.", [{multi: k, metric: v} for k, v in ranked], table, _ids(apply(records, filters)))
        if not reading.dimension_explicit:
            return None

    scoped = apply(records, filters)
    if period:
        dated = in_period(scoped, period)
        if not dated and days:
            return Result(
                f"There are no records{_where(filters, period)}. The data in {table.sheet_name} covers {min(days.values())} to {max(days.values())}.",
                [], table, [])
        scoped = dated
    where = _where(filters, period)
    if not scoped:
        return Result(f"No records in {table.sheet_name} match{where}.", [], table, [])

    stock = next((c for c in table.numeric_columns if set(words(c)) & CONCEPTS["stock"] and not {"reorder", "minimum", "min", "threshold"} & set(words(c))), None)

    # --- low stock
    if intent.low_stock and stock and "revenue" not in tokens:
        limit_col = next((c for c in table.numeric_columns if {"reorder", "minimum", "min", "threshold"} & set(words(c))), None)
        pairs = [(v, parse_number(r.get(limit_col)) if limit_col else None, r) for r in scoped if (v := parse_number(r.get(stock))) is not None]
        pairs.sort(key=lambda p: p[0])
        if "out of stock" in question.lower():
            pairs = [p for p in pairs if p[0] <= 0]
            text = f"{len(pairs)} {plural(len(pairs), 'item')} out of stock{where}."
        elif limit_col:
            pairs = [p for p in pairs if p[1] is not None and p[0] < p[1]]
            text = f"{len(pairs)} {plural(len(pairs), 'item')}{where} below the reorder level." if pairs else f"Nothing is below its reorder level{where}."
        else:
            text = f"These have the lowest {pretty(stock)}{where}; the file has no reorder level to compare against."
        item = reading.dimension or next(iter(table.text_columns), None)
        if pairs and item and limit_col:
            text = text[:-1] + ": " + ", ".join(f"{r.get(item)} ({fmt_number(v)})" for v, _, r in pairs[:5]) + "."
        picked = [r for _, _, r in pairs[:25]]
        return Result(text, [{"rank": i, **r} for i, r in enumerate(picked, 1)], table, _ids(picked))

    # --- ranking / grouping
    group_by = reading.dimension
    by_request = any(b in words(group_by) or any(b in m for m in DIMENSIONS.values()) for b in intent.by) if group_by else False
    ranking = intent.top or intent.bottom
    if ranking and reading.dimension_explicit and not metric and not re.search(r"\bmost (?:orders|records|entries|transactions)\b", question.lower()):
        return Result(f"I need a number to rank by. {table.filename} has no sales figures to rank {plural(2, pretty(group_by))}."
                      + (f" You can ask by {' or '.join(map(pretty, table.numeric_columns))}." if table.numeric_columns else ""), [], table, [])
    # "highest order": rank individual rows
    if ranking and not reading.dimension_explicit and metric and re.search(r"\b(?:order|sale|transaction|purchase|record|entry|invoice)\b", question.lower()):
        pairs = sorted(((v, r) for r in scoped if (v := parse_number(r.get(metric))) is not None), key=lambda p: p[0], reverse=not intent.bottom)
        picked = [r for _, r in pairs[:_limit(question, 5)]]
        if picked:
            detail = ", ".join(f"{pretty(c)} {picked[0].get(c)}" for c in table.headers if c != metric and picked[0].get(c))
            word = "lowest" if intent.bottom else "highest"
            return Result(f"The {word} {pretty(metric)}{where} on one record is {fmt_number(pairs[0][0])} ({detail}).", [{"rank": i, **r} for i, r in enumerate(picked, 1)], table, _ids(picked))
    if ranking and not group_by:
        group_by = next((c for c in table.text_columns if "name" in words(c)), None) or next((c for c in table.text_columns if "id" not in words(c)), None)
    if (ranking or (by_request and (reading.metric_explicit or intent.total or intent.average or intent.count))) and group_by and (metric or intent.count or re.search(r"\bmost\b", question.lower())):
        counting = intent.count_rows or (intent.count and by_request and not reading.metric_explicit) or (
            not reading.metric_explicit and re.search(r"\b(?:most|fewest|least) (?:orders|records|entries|transactions|purchases)\b", question.lower()))
        groups: dict[str, list[dict[str, Any]]] = {}
        for r in scoped:
            groups.setdefault(str(r.get(group_by) or "").strip() or "Unknown", []).append(r)
        if counting or not metric:
            scores = {k: float(len(v)) for k, v in groups.items()}
            name = "records"
        else:
            scores = {}
            for k, v in groups.items():
                numbers = [n for r in v if (n := parse_number(r.get(metric))) is not None]
                if numbers:
                    scores[k] = round(sum(numbers) / (len(numbers) if intent.average else 1), 2)
            name = ("average_" if intent.average else "") + metric
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=not intent.bottom)[:_limit(question, 10)]
        if ranked:
            rows = [{"rank": i, group_by: k, name: v} for i, (k, v) in enumerate(ranked, 1)]
            word = "lowest" if intent.bottom else "highest"
            leader = ranked[0]
            tied = [k for k, v in ranked if v == leader[1]]
            if len(tied) > 1:
                shown = ", ".join(tied[:3]) + (f" and {len(tied) - 3} more" if len(tied) > 3 else "")
                text = f"{shown} are tied for the {word} {pretty(name)}{where}: {fmt_number(leader[1])} each."
            else:
                text = f"{leader[0]} has the {word} {pretty(name)}{where}: {fmt_number(leader[1])}."
            rest = ranked[len(tied):len(tied) + 3]
            if rest:
                text += " Next: " + ", ".join(f"{k} ({fmt_number(v)})" for k, v in rest) + "."
            used = [r for k, _ in ranked for r in groups[k]]
            return Result(text, rows, table, _ids(used))

    # --- average
    if intent.average and metric:
        numbers = [v for r in scoped if (v := parse_number(r.get(metric))) is not None]
        if numbers:
            value = round(sum(numbers) / len(numbers), 2)
            return Result(f"The average {pretty(metric)}{where} is {fmt_number(value)} across {len(numbers):,} {plural(len(numbers), 'record')}.", [{"metric": f"average {pretty(metric)}", "value": value}], table, _ids(scoped))

    # --- count
    if intent.count:
        unit_metric = reading.metric_explicit and not reading.dimension_explicit and stock == metric and not intent.count_rows
        if not unit_metric:
            if reading.dimension_explicit and not intent.count_rows:
                from_name = reading.named and set(words(metric or "")) & set(tokens) <= set(words(f"{table.filename} {table.sheet_name}"))
                if reading.metric_explicit and metric and not by_request and not from_name:  # "how many customers have credit due"
                    scoped = [r for r in scoped if (parse_number(r.get(metric)) or 0) > 0]
                    where += f" with {pretty(metric)} above 0"
                unique = {str(r.get(reading.dimension) or "").strip() for r in scoped} - {""}
                noun = pretty(reading.dimension).removesuffix(" name")
                count = len(unique)
                text = f"There {'is' if count == 1 else 'are'} {count:,} distinct {plural(count, noun)}{where} in {table.filename}."
            else:
                count = len(scoped)
                noun = "record"
                if not (intent.count_rows or filters or period):
                    return None
                text = f"There {'is' if count == 1 else 'are'} {count:,} {plural(count, 'record')}{where} in {table.filename}."
            rows = [{"metric": plural(2, noun), "value": count}]
            return Result(text, rows, table, _ids(scoped))

    # --- lookup of a specific field
    wanted = [c for c in reading.requested if c not in table.numeric_columns]
    if filters and re.match(r"\s*when\b", question.lower()) and table.date_columns and not wanted:
        wanted = [max(table.date_columns, key=lambda c: len(set(words(c)) & set(tokens)))]
    if wanted == [reading.dimension] and len(scoped) > 1:
        wanted = []  # "customers in West": list the names below
    if filters and wanted and not (intent.total or intent.average):
        shown = scoped[:25]
        columns = list(dict.fromkeys([*filters, *wanted]))
        if len(shown) == 1:
            r = shown[0]
            who = " ".join(str(r.get(c)) for c in filters)
            text = f"{who} — " + "; ".join(f"{pretty(c)}: {r.get(c) or 'blank'}" for c in wanted) + "."
        else:
            text = f"Found {len(scoped):,} matching records{where}."
        return Result(text, [{"record_id": r["record_id"], **{c: r.get(c) for c in columns}} for r in shown], table, _ids(shown))

    # --- sum
    listing = re.search(r"\b(show|list|which|who|display)\b", question.lower()) and not intent.total
    if metric and (intent.total or intent.count or (reading.metric_explicit and not listing)) and (reading.metric_explicit or intent.total):
        value = total_of(scoped, metric)
        if len(scoped) == 1 and not intent.total:
            return Result(f"The {pretty(metric)}{where} is {fmt_number(value)}.", [dict(scoped[0])], table, _ids(scoped))
        return Result(f"The total {pretty(metric)}{where} is {fmt_number(value)} ({len(scoped):,} {plural(len(scoped), 'record')} in {table.filename}).",
                      [{"metric": f"total {pretty(metric)}", "value": value}], table, _ids(scoped))

    # --- list matching rows
    if filters and not reading.unknown:
        shown = scoped[:25]
        if reading.dimension_explicit and reading.dimension not in filters:
            names = list(dict.fromkeys(str(r.get(reading.dimension) or "") for r in scoped))
            noun = plural(len(names), pretty(reading.dimension).removesuffix(" name"))
            return Result(f"{len(names):,} {noun}{where}: {', '.join(names[:8])}{'…' if len(names) > 8 else ''}.", [dict(r) for r in shown], table, _ids(shown))
        return Result(f"Found {len(scoped):,} {plural(len(scoped), 'record')}{where} in {table.filename}.", [dict(r) for r in shown], table, _ids(shown))
    return None
