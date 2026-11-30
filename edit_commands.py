"""Turn a spoken or typed command into a proposed spreadsheet edit. Never changes anything itself."""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from file_editor import Edit, EditError
from query_engine import CONCEPTS, DIMENSIONS, Table, find_periods, fmt_number, parse_date, parse_number, pretty, words

MAX_ROWS = 500
POLITE = re.compile(
    r"^(?:(?:please|kindly|hey|okay|ok|now|and|then|voxlayer|vox layer|can you|could you|would you|will you|i want to|i want you to|i would like to|i'd like to|i need to|let's|lets|go ahead and)\b[, ]*)+", re.I)
VERBS = r"change|set|update|edit|modify|correct|fix|make|put|mark|flag|rename|replace|increase|raise|bump|reduce|decrease|lower|cut|subtract|deduct|add|insert|create|delete|remove|clear|erase|undo"
NOT_COMMANDS = re.compile(
    r"^(?:add(?:ing)? (?:up|all|together)|update me|update on|changes?\s+(?:in|over|since|between)\s+(?!row)|set of|make (?:a )?(?:summary|chart|graph|report|list)|"
    r"create (?:a )?(?:summary|chart|graph|report|list)|raise (?:a )?question|put together|cut off)\b", re.I)
IGNORE = set(
    """the a an of for in on at from with is to are where whose who which that has have row record entry value cell column
    field named called my this those these by and all every each file sheet data number his her their it please should be level
    increase decrease new old current one ones only both everything everyone""".split()
)
ALL = re.compile(r"\b(?:all|every|each|everyone|everything|both)\b", re.I)
SMALL = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split())}
TENS = {w: (i + 2) * 10 for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split())}
SCALES = {"hundred": 100, "thousand": 1000, "lakh": 100_000, "lac": 100_000, "million": 1_000_000, "crore": 10_000_000}


def is_command(question: str) -> bool:
    text = POLITE.sub("", question.strip())
    return bool(re.match(rf"(?:{VERBS})\b", text, re.I)) and not NOT_COMMANDS.match(text)


@dataclass
class Proposal:
    table: Table
    edit: Edit
    title: str
    changes: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class _Stop(Exception):
    """Why one table cannot satisfy the command. Higher rank means it got further."""
    rank: int
    message: str


# --------------------------------------------------------------------------- values

def spoken_number(text: str) -> float | None:
    """'2,500', '1.5 lakh', 'twenty five thousand' -> number."""
    value = parse_number(text)
    if value is not None:
        return value
    total, current, seen = 0.0, 0.0, False
    for word in re.findall(r"[a-z]+|\d[\d,.]*", text.lower()):
        if word in SMALL:
            current += SMALL[word]
        elif word in TENS:
            current += TENS[word]
        elif word == "hundred":
            current = (current or 1) * 100
        elif word in SCALES:
            total += (current or 1) * SCALES[word]
            current = 0
        elif word in {"and", "rupee", "rupees", "dollar", "dollars", "units", "unit", "pieces", "minus", "negative", "point"}:
            if word == "point":
                return None
            continue
        else:
            return None
        seen = True
    if not seen:
        return None
    value = total + current
    return -value if re.match(r"\s*(?:minus|negative)\b", text, re.I) else value


def plain_number(value: float) -> str:
    value = round(value, 6)
    return str(int(value)) if float(value).is_integer() else f"{value:.10g}"


def coerce(table: Table, header: str, text: str, today: date) -> str:
    """Make the spoken value fit the column, or explain why it does not."""
    text = text.strip().strip("\"'“”‘’").strip()
    if re.fullmatch(r"(?:blank|empty|nothing|none)", text, re.I):
        return ""
    if text.startswith(("=", "@", "\t")):
        raise _Stop(5, "For safety I can only write plain values, not formulas.")
    if header in table.numeric_columns:
        number = spoken_number(text)
        if number is None:
            raise _Stop(5, f"{pretty(header).capitalize()} holds numbers, and I couldn't read “{text}” as one.")
        return plain_number(number) + ("%" if re.search(r"%|\bpercent\b", text) else "")
    if header in table.date_columns:
        day = parse_date(text) or {"today": today, "tomorrow": today + timedelta(days=1), "yesterday": today - timedelta(days=1)}.get(text.lower())
        if not day:
            spans = [p for p in find_periods(text, today, {today.year}) if p.start == p.end]
            day = spans[0].start if spans else None
        if not day:
            raise _Stop(5, f"{pretty(header).capitalize()} holds dates, and I couldn't read “{text}” as one. Try “5 December 2026”.")
        return day.isoformat()
    existing = list(dict.fromkeys(table.values(header)))
    for value in existing:
        if value.lower() == text.lower():
            return value
    if text.islower() and existing and sum(v[:1].isupper() for v in existing) > len(existing) / 2:
        text = " ".join(w[:1].upper() + w[1:] for w in text.split(" "))
    if len(text) > 500:
        raise _Stop(5, "That value is too long.")
    return text


# --------------------------------------------------------------------------- finding the cell

def _header_candidates(table: Table, tokens: list[str]) -> list[tuple[str, set[str]]]:
    """Headers the words could mean, best kind only, each with the words it used."""
    token_set = set(tokens)
    full = [(h, set(words(h))) for h in table.headers if words(h) and set(words(h)) <= token_set]
    full = [(h, w) for h, w in full if not any(w < other for _, other in full)]
    if full:
        return full
    partial = [(h, set(words(h)) & token_set - IGNORE) for h in table.headers]
    partial = [(h, w) for h, w in partial if w]
    if partial:
        best = max(len(w) for _, w in partial)
        return [(h, w) for h, w in partial if len(w) == best]
    out = []
    for members in CONCEPTS.values():
        hit = token_set & members
        if hit:
            out += [(h, hit) for h in table.numeric_columns if set(words(h)) & members]
    return list(dict(out).items())


def _row_words(table: Table, record: dict[str, Any]) -> dict[str, set[str]]:
    return {h: set(words(str(record.get(h) or ""))) for h in table.headers}


def _find_rows(table: Table, tokens: list[str], text: str, today: date) -> list[dict[str, Any]]:
    """Rows described by the remaining words. Every word must be accounted for."""
    m = re.search(r"\b(?:row|record|line)\s*(?:number|no\.?|#)?\s*(\d+)\b", text, re.I)
    if m:
        number = int(m[1])
        found = [r for r in table.records if r["record_id"] == number]
        if not found:
            raise _Stop(3, f"There is no row {number} in {table.filename}; it has {len(table.records)} rows.")
        return found
    records = table.records
    years = {d.year for c in table.date_columns for v in table.values(c)[:50] if (d := parse_date(v))}
    days = [p for p in find_periods(text, today, years) if p.start == p.end]
    if days and table.date_columns:
        records = [r for r in records if any(parse_date(r.get(c)) == days[0].start for c in table.date_columns)]
        day = days[0].start
        spoken = {str(day.day), f"{day.day:02d}", str(day.year), str(day.month), f"{day.month:02d}", day.strftime("%B").lower(), day.strftime("%b").lower()}
        tokens = [t for t in tokens if t not in spoken and not re.fullmatch(r"\d{1,2}(?:st|nd|rd|th)", t)]
    nouns = set().union(*DIMENSIONS.values()) | table.column_words
    needed = [t for t in dict.fromkeys(tokens) if t not in IGNORE]
    matched = records
    for token in needed:
        hits = [r for r in matched if any(token in ws for ws in _row_words(table, r).values())]
        if not hits:
            if token in nouns:
                continue
            vocabulary = {v: v for c in table.text_columns for v in table.values(c)}
            said = " ".join(t for t in needed if t not in nouns)
            close = difflib.get_close_matches(said, [v.lower() for v in vocabulary], n=1, cutoff=0.6)
            original = next((v for v in vocabulary if close and v.lower() == close[0]), None)
            hint = f" Did you mean {original}?" if original else ""
            raise _Stop(2, f"I couldn't find “{said or token}” in {table.filename}.{hint}")
        matched = hits
    specific = [t for t in needed if t not in nouns] or ([t for t in needed if len(matched) < len(records)]) or days
    if not specific and not ALL.search(text) and len(table.records) > 1:
        raise _Stop(1, "Tell me which row to change, for example a customer name or “row 3”.")
    # "Rajesh Kumar" should prefer that exact name over "Rajesh Kumar Singh".
    token_set = set(needed)
    exact = [r for r in matched if any(ws and ws <= token_set for ws in _row_words(table, r).values())]
    return exact or matched


def _one_or_all(table: Table, rows: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    if not rows:
        raise _Stop(2, f"No row in {table.filename} matches that.")
    if len(rows) > 1 and not ALL.search(text):
        listed = ", ".join(str(r["record_id"]) for r in rows[:6])
        raise _Stop(4, f"{len(rows)} rows match in {table.filename} (rows {listed}{'…' if len(rows) > 6 else ''}). Say the row number, or say “all”.")
    if len(rows) > MAX_ROWS:
        raise _Stop(4, f"That would change {len(rows):,} rows. I limit one command to {MAX_ROWS}.")
    return rows


def _target(table: Table, text: str, today: date) -> tuple[str, list[dict[str, Any]]]:
    """'stock of Desk Hub' -> (header, rows)."""
    tokens = words(text)
    candidates = _header_candidates(table, tokens)
    if not candidates:
        raise _Stop(0, f"I couldn't tell which column to change in {table.filename}. Its columns are {', '.join(map(pretty, table.headers[:10]))}.")
    good: list[tuple[str, list[dict[str, Any]], int]] = []
    problem: _Stop | None = None
    for header, used in candidates:
        rest = list(tokens)
        for w in used:
            rest.remove(w)
        try:
            rows = _find_rows(table, rest, text, today)
        except _Stop as stop:
            problem = stop if problem is None or stop.rank > problem.rank else problem
            continue
        # A column that merely identifies the row ("customer Acme") is not the one being changed.
        identifies = any(_row_words(table, r)[header] & (set(rest) - IGNORE) for r in rows[:1])
        good.append((header, rows, int(identifies)))
    if not good:
        raise problem or _Stop(0, "I couldn't understand which cell to change.")
    best = min(g[2] for g in good)
    good = [g for g in good if g[2] == best]
    nouns = set().union(*DIMENSIONS.values())
    if len(good) > 1:  # "stock of all products": "products" says which rows, not which column
        good = [g for g in good if not set(words(g[0])) <= nouns] or good
    if len(good) > 1:
        raise _Stop(4, f"Which column do you mean: {' or '.join(pretty(g[0]) for g in good)}?")
    return good[0][0], good[0][1]


# --------------------------------------------------------------------------- commands

def _change(row: dict[str, Any], header: str, new: str) -> dict[str, Any]:
    return {"row": row["record_id"], "column": header, "old": str(row.get(header) or ""), "new": new}


def _updates(table: Table, changes: list[dict[str, Any]], title: str, notes: list[str] | None = None) -> Proposal:
    changes = [c for c in changes if c["old"] != c["new"]]
    if not changes:
        raise _Stop(6, "That value is already set, so there is nothing to change.")
    edit = Edit({(c["row"], c["column"]): c["new"] for c in changes}, [])
    return Proposal(table, edit, title, changes, notes or [])


def _who(table: Table, row: dict[str, Any], skip: str = "") -> str:
    columns = [c for c in table.text_columns if c != skip]
    name = next((c for c in columns if "name" in words(c)), None) or next((c for c in columns if "id" not in words(c)), None)
    label = str(row.get(name) or "").strip() if name else ""
    return label or f"row {row['record_id']}"


def _describe(table: Table, rows: list[dict[str, Any]], header: str) -> str:
    return _who(table, rows[0], header) if len(rows) == 1 else f"{len(rows)} rows"


def _set(table: Table, target: str, value: str, today: date) -> Proposal:
    old = None
    m = re.fullmatch(r"(.+?)\s+from\s+(.+)", target, re.I)
    if m:  # "change revenue of Acme from 62000 to 5000"
        target, old = m[1], m[2]
    trailing = re.fullmatch(r"(.+?)\s+(?:for|of|in|on|where)\s+(.+)", value, re.I)
    try:
        header, rows = _target(table, target, today)
        rows = _pick_old(table, header, rows, old, today)
    except _Stop as stop:
        if not trailing or stop.rank > 1:
            raise
        # "set stock to 50 for Desk Hub"
        value, target = trailing[1], f"{target} for {trailing[2]}"
        header, rows = _target(table, target, today)
        rows = _pick_old(table, header, rows, old, today)
    rows = _one_or_all(table, rows, target)
    new = coerce(table, header, value, today)
    notes = []
    existing = list(dict.fromkeys(table.values(header)))
    if new and header in table.text_columns and len(existing) <= 10 and len(existing) < len(table.records) * 0.7 and new not in existing:
        notes.append(f"“{new}” is a new value for {pretty(header)} (existing: {', '.join(existing[:6])}).")
    title = f"Set {pretty(header)} of {_describe(table, rows, header)} to {new or 'blank'}"
    return _updates(table, [_change(r, header, new) for r in rows], title, notes)


def _pick_old(table: Table, header: str, rows: list[dict[str, Any]], old: str | None, today: date) -> list[dict[str, Any]]:
    if old is None:
        return rows
    wanted = coerce(table, header, old, today)

    def same(value: str) -> bool:
        a, b = parse_number(value), parse_number(wanted)
        return a == b if a is not None and b is not None else value.strip().lower().startswith(wanted.lower())

    kept = [r for r in rows if same(str(r.get(header) or ""))]
    if not kept:
        raise _Stop(5, f"No matching row currently has {pretty(header)} {old}.")
    return kept


def _adjust(table: Table, target: str, amount: str, sign: int, today: date) -> Proposal:
    header, rows = _target(table, target, today)
    if header not in table.numeric_columns:
        raise _Stop(5, f"{pretty(header).capitalize()} is not a number column.")
    rows = _one_or_all(table, rows, target)
    percent = bool(re.search(r"%|\bper ?cent\b", amount, re.I))
    number = spoken_number(re.sub(r"%|\bper ?cent\b", "", amount, flags=re.I).strip())
    if number is None:
        raise _Stop(5, f"I couldn't read “{amount}” as a number.")
    changes, notes = [], []
    for r in rows:
        current = parse_number(r.get(header))
        if current is None:
            raise _Stop(5, f"Row {r['record_id']} has no number in {pretty(header)}.")
        new = current + sign * (current * number / 100 if percent else number)
        if new < 0 <= current:
            notes = ["This makes the value negative."]
        changes.append(_change(r, header, plain_number(round(new, 2))))
    word = "Increase" if sign > 0 else "Reduce"
    return _updates(table, changes, f"{word} {pretty(header)} of {_describe(table, rows, header)} by {fmt_number(number)}{'%' if percent else ''}", notes)


def _mark(table: Table, target: str, value: str, today: date) -> Proposal:
    existing = [h for h in table.text_columns if value.strip().lower() in {v.lower() for v in table.values(h)}]
    header = existing[0] if len(existing) == 1 else next((h for h in table.headers if set(words(h)) & {"status", "state"}), None)
    if not header:
        raise _Stop(0, f"{table.filename} has no status column for “{value}”.")
    rows = _one_or_all(table, _find_rows(table, words(target), target, today), target)
    new = coerce(table, header, value, today)
    return _updates(table, [_change(r, header, new) for r in rows], f"Mark {_describe(table, rows, header)} as {new}")


def _rename(table: Table, old: str, new: str, today: date) -> Proposal:
    target = old.strip().lower()
    hits = [(h, r) for h in table.text_columns for r in table.records if str(r.get(h) or "").strip().lower() == target]
    if not hits:
        wanted = set(words(old)) - IGNORE
        hits = [(h, r) for h in table.text_columns for r in table.records if wanted and wanted <= set(words(str(r.get(h) or "")))]
    if not hits:
        raise _Stop(1, f"I couldn't find “{old.strip()}” in {table.filename}.")
    headers = list(dict.fromkeys(h for h, _ in hits))
    values = list(dict.fromkeys(str(r.get(h)) for h, r in hits))
    if len(headers) > 1 or len(values) > 1:
        raise _Stop(4, f"“{old.strip()}” matches several things in {table.filename}: {', '.join(values[:5])}. Say the full name.")
    value = coerce(table, headers[0], new, today)
    changes = [_change(r, headers[0], value) for _, r in hits]
    if len(changes) > MAX_ROWS:
        raise _Stop(4, f"That would change {len(changes):,} rows. I limit one command to {MAX_ROWS}.")
    return _updates(table, changes, f"Rename {values[0]} to {value} in {len(changes)} {'row' if len(changes) == 1 else 'rows'}")


def _delete(table: Table, target: str, today: date) -> Proposal:
    rows = _find_rows(table, words(target), target, today)
    if len(rows) == len(table.records):
        raise _Stop(4, "I won't delete every row in a file by voice. Remove the file from the sidebar instead.")
    rows = _one_or_all(table, rows, target)
    changes = [{"row": r["record_id"], "column": "(whole row)", "old": " | ".join(str(r.get(h) or "") for h in table.headers[:6]), "new": "deleted"} for r in rows]
    return Proposal(table, Edit({}, [r["record_id"] for r in rows]), f"Delete {_describe(table, rows, '')} from {table.filename}", changes)


def _add_row(table: Table, text: str, today: date) -> Proposal:
    spans: list[tuple[int, int, str]] = []
    for header in sorted(table.headers, key=len, reverse=True):
        pattern = r"[\s_-]+".join(map(re.escape, header.split("_")))
        for m in re.finditer(rf"\b{pattern}\b", text, re.I):
            if not any(m.start() < e and s < m.end() for s, e, _ in spans) and header not in {h for *_, h in spans}:
                spans.append((m.start(), m.end(), header))
                break
    if not spans:
        raise _Stop(0, f"Say the columns and values, for example “add row {pretty(table.headers[0])} …, {pretty(table.headers[-1])} …”.")
    spans.sort()
    values: dict[str, str] = {}
    for i, (_, end, header) in enumerate(spans):
        raw = text[end:spans[i + 1][0] if i + 1 < len(spans) else len(text)]
        raw = re.sub(r"^\s*(?:is|as|to|=|:|of|named|called)\s+", " ", raw.strip() + " ", flags=re.I)
        raw = re.sub(r"(?:\s*,|\s+and|\s+with|\s+for|\s)+$", "", raw.strip(" ,;"), flags=re.I).strip(" ,;:=")
        if not raw:
            raise _Stop(5, f"I didn't catch a value for {pretty(header)}.")
        values[header] = coerce(table, header, raw, today)
    changes = [{"row": "new", "column": h, "old": "", "new": v} for h, v in values.items()]
    missing = [h for h in table.headers if h not in values]
    notes = [f"Left blank: {', '.join(map(pretty, missing))}."] if missing else []
    return Proposal(table, Edit({}, [], values), f"Add a row to {table.filename}", changes, notes)


def _try(table: Table, text: str, today: date) -> Proposal:
    def match(pattern: str) -> re.Match | None:
        return re.fullmatch(pattern, text, re.I | re.S)

    if m := match(r"(?:add|insert|create)\s+(?:(?:a|an|the)\s+)?(?:new\s+)?(row|record|entry|line|customer|client|product|item|order|sale|employee|supplier|vendor)\b\s*(?:with|where|:|,)?\s*(.+)"):
        noun = m[1].lower()
        names = [h for h in table.headers if noun in words(h)]
        body = m[2]
        if noun not in {"row", "record", "entry", "line"} and names and not re.match(rf"{pretty(names[0])}\b", body, re.I):
            # "add customer Zeta, region West": the noun is itself the first column.
            first = next((h for h in names if h == noun or "name" in words(h)), names[0])
            if not re.search(rf"\b{pretty(first)}\b", body, re.I):
                body = pretty(first) + " " + re.sub(r"^(?:named|called)\s+", "", body, flags=re.I)
        if not re.match(r"(?:add)\s+(?:[\d.,]+|" + "|".join([*SMALL, *TENS]) + r")\b", text, re.I):
            return _add_row(table, body, today)
    if m := match(r"(increase|raise|bump|reduce|decrease|lower|cut)\s+(?:up\s+|down\s+)?(.+?)\s+by\s+(.+)"):
        return _adjust(table, m[2], m[3], 1 if m[1].lower() in {"increase", "raise", "bump"} else -1, today)
    if m := match(r"(add|subtract|deduct|remove)\s+((?:[₹$€£]|rs\.?\s*)?\d[\d,.]*\s*(?:k|lakh|lac|crore|thousand|million|%|percent)?|(?:(?:" + "|".join([*SMALL, *TENS, *SCALES]) + r")\s+)+)\s*(?:more\s+)?(?:units?\s+|rupees\s+|pieces\s+)?(?:to|from|in|of)\s+(.+)"):
        return _adjust(table, m[3], m[2], 1 if m[1].lower() == "add" else -1, today)
    if m := match(r"(?:increase|raise|bump|reduce|decrease|lower|cut)\s+(.+?)\s+to\s+(.+)"):
        return _set(table, m[1], m[2], today)
    if m := match(r"(?:mark|flag|set|change|update)\s+(.+?)\s+as\s+(.+)"):
        try:
            return _mark(table, m[1], m[2], today)
        except _Stop:
            if re.match(r"mark|flag", text, re.I):
                raise
            return _set(table, m[1], m[2], today)
    if m := match(r"rename\s+(.+?)\s+(?:to|as)\s+(.+)"):
        return _rename(table, m[1], m[2], today)
    if m := match(r"replace\s+(.+?)\s+(?:with|by)\s+(.+)"):
        return _rename(table, m[1], m[2], today)
    if m := match(r"(?:clear|erase)\s+(?:the\s+)?(.+)"):
        header, rows = _target(table, m[1], today)
        rows = _one_or_all(table, rows, m[1])
        return _updates(table, [_change(r, header, "") for r in rows], f"Clear {pretty(header)} of {_describe(table, rows, header)}")
    if m := match(r"(?:delete|remove)\s+(.+)"):
        return _delete(table, m[1], today)
    if m := match(r"(?:set|change|update|edit|modify|correct|fix|make|put|add)\s+(.+)"):
        body = m[1]
        stop: _Stop | None = None
        for split in re.finditer(r"\s+(?:to be|to|as|equals?|equal to|with|=)\s+", body, re.I):
            try:
                return _set(table, body[:split.start()], body[split.end():], today)
            except _Stop as exc:
                stop = exc if stop is None or exc.rank >= stop.rank else stop
        if stop:
            raise stop
        tail = re.fullmatch(r"(.+?)\s+((?:[₹$€£]\s*)?-?\d[\d,.]*(?:\s*(?:%|k|lakh|crore|thousand))?)", body, re.I)
        if tail:  # "make Desk Hub stock 50"
            return _set(table, tail[1], tail[2], today)
    raise _Stop(0, "I understood that as an edit but not what to change. Try “change stock of Desk Hub to 50”.")


def propose(question: str, tables: list[Table], today: date | None = None) -> Proposal:
    """Raises EditError with a message for the user when the command is unclear."""
    today = today or date.today()
    text = POLITE.sub("", question.strip()).strip().rstrip("?!.").strip()
    tables = [t for t in tables if not t.joined]
    # "... in demo inventory": a named file or sheet limits the command to it.
    for table in sorted(tables, key=lambda t: -len(t.filename)):
        names = [n for n in {re.sub(r"\.[a-z]+$", "", table.filename, flags=re.I), table.sheet_name} if len(words(n)) > 1]
        for name in names:
            phrase = r"[\s_-]+".join(map(re.escape, re.findall(r"[^\W_]+", name)))
            found = re.search(rf"\s*\b(?:(?:in|of|from|to|on)\s+)?(?:the\s+)?{phrase}\b(?:\s+(?:file|sheet))?", text, re.I)
            if found and found.start() > 0:
                text = (text[:found.start()] + text[found.end():]).strip()
                tables = [table]
                break
        if len(tables) == 1:
            break
    proposals: list[Proposal] = []
    stop: _Stop | None = None
    for table in tables:
        try:
            proposals.append(_try(table, text, today))
        except _Stop as exc:
            stop = exc if stop is None or exc.rank > stop.rank else stop
    if len(proposals) > 1:
        names = list(dict.fromkeys(p.table.label for p in proposals))
        # Adding a row: prefer the sheet that has the most of the columns mentioned.
        if all(p.edit.add for p in proposals):
            top = max(len(p.edit.add) for p in proposals)
            best = [p for p in proposals if len(p.edit.add) == top]
            if len(best) == 1:
                return best[0]
        raise EditError(f"That could mean {' or '.join(names[:4])}. Click the file you want to edit, then say it again.")
    if proposals:
        return proposals[0]
    if stop and stop.rank == 0 and len(tables) > 1:
        raise EditError("I couldn't tell which column to change. Click the file you want to edit, then name one of its columns.")
    raise EditError(stop.message if stop else "Upload a file first.")
