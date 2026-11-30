"""Change individual cells in a stored spreadsheet, leaving everything else in the file as it was."""
from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass
from datetime import date
from typing import Any
from xml.dom import minidom

import formulas as fx
from parsing import (
    MAX_UNZIPPED_BYTES, SUPPORTED, csv_dialect, decode_text, layout, read_xlsx_detailed, xlsx_info,
)
from query_engine import parse_date, parse_number

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
MAX_EDIT_XML = 40 * 1024 * 1024
MAX_FORMULAS = 20_000


class EditError(ValueError):
    """The edit cannot be made. The message is shown to the user."""


@dataclass
class Edit:
    """updates: {(record_id, header): text}; delete: record_ids; add: {header: text} for one new row."""
    updates: dict[tuple[int, str], str]
    delete: list[int]
    add: dict[str, str] | None = None


def apply_edit(filename: str, content: bytes, sheet_name: str, edit: Edit) -> tuple[bytes, list[str]]:
    """Returns (new file bytes, warnings)."""
    suffix = "." + filename.rsplit(".", 1)[-1].lower()
    if suffix not in SUPPORTED:
        raise EditError("This file type cannot be edited.")
    if suffix in {".csv", ".tsv"}:
        return _edit_csv(filename, content, edit), []
    return _Workbook(content, sheet_name).apply(edit)


# --------------------------------------------------------------------------- CSV

def _edit_csv(filename: str, content: bytes, edit: Edit) -> bytes:
    text, encoding = decode_text(content)
    if "�" in text:
        raise EditError("This file contains unreadable characters, so editing it could damage it.")
    dialect = csv_dialect(text, filename)
    rows = list(csv.reader(io.StringIO(text, newline=""), dialect))
    plan = layout(rows)
    position = dict(zip(plan.headers, plan.columns))

    def put(row: list[str], header: str, value: str) -> None:
        row.extend([""] * (position[header] + 1 - len(row)))
        old = row[position[header]].strip()
        if old.endswith("%") and value and not value.endswith("%") and parse_number(value) is not None:
            value += "%"
        row[position[header]] = value

    for (record_id, header), value in edit.updates.items():
        put(rows[plan.row_index[record_id - 1]], header, value)
    if edit.add:
        row = [""] * max(len(rows[plan.header_index]), max(plan.columns) + 1)
        for header, value in edit.add.items():
            put(row, header, value)
        rows.insert(plan.row_index[-1] + 1, row)
    for record_id in sorted(edit.delete, reverse=True):
        del rows[plan.row_index[record_id - 1]]
    out = io.StringIO(newline="")
    csv.writer(out, dialect, lineterminator="\r\n" if "\r\n" in text else "\n").writerows(rows)
    result = out.getvalue()
    if not text.endswith(("\n", "\r")):
        result = result.rstrip("\r\n")
    try:
        return result.encode(encoding)
    except UnicodeEncodeError:
        return result.encode("utf-8-sig")


# --------------------------------------------------------------------------- Excel

class _Workbook:
    def __init__(self, content: bytes, sheet_name: str):
        self.content = content
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            if sum(i.file_size for i in archive.infolist()) > MAX_UNZIPPED_BYTES:
                raise EditError("This workbook is too large to edit here.")
            if any(n.startswith("_xmlsignatures") for n in archive.namelist()):
                raise EditError("This workbook is digitally signed, so editing it would break the signature.")
            self.info = xlsx_info(archive)
            sheet = next((s for s in read_xlsx_detailed(content) if s.name == sheet_name), None)
            if sheet is None:
                raise EditError(f"Sheet {sheet_name} was not found in the workbook.")
            self.path = sheet.path
            xml = archive.read(sheet.path)
            if len(xml) > MAX_EDIT_XML:
                raise EditError("This sheet is too large to edit here.")
            self.other_sheets = {p: archive.read(p) for _, p in self.info.sheets if p != sheet.path}
        self.sheet_name = sheet_name
        self.plan = layout(sheet.rows)
        self.row_numbers = [sheet.row_numbers[i] for i in self.plan.row_index]
        self.last_row = max(sheet.row_numbers)
        self.doc = minidom.parseString(xml)
        self.root = self.doc.documentElement
        self.prefix = self.root.tagName.split(":")[0] + ":" if ":" in self.root.tagName else ""
        protection = self._find("sheetProtection")
        if protection is not None and protection.getAttribute("sheet") in {"1", "true"}:
            raise EditError("This sheet is protected in Excel. Remove the protection first.")
        self.rows: dict[int, Any] = {}
        self.cells: dict[fx.Cell, Any] = {}
        data = self._find("sheetData")
        self.data = data
        for row in self._children(data, "row"):
            if not row.hasAttribute("r"):
                raise EditError("This workbook uses an unusual layout that cannot be edited safely.")
            number = int(row.getAttribute("r"))
            self.rows[number] = row
            for cell in self._children(row, "c"):
                if not cell.hasAttribute("r"):
                    raise EditError("This workbook uses an unusual layout that cannot be edited safely.")
                self.cells[self._address(cell.getAttribute("r"))] = cell
        self.columns = {h: c + 1 for h, c in zip(self.plan.headers, self.plan.columns)}
        self.merged = []
        merges = self._find("mergeCells")
        for m in self._children(merges, "mergeCell") if merges is not None else []:
            a, _, b = m.getAttribute("ref").partition(":")
            self.merged.append((*self._address(a), *self._address(b or a)))
        self._load_formulas()

    # ---- XML helpers
    def _children(self, node: Any, name: str) -> list[Any]:
        return [c for c in node.childNodes if c.nodeType == c.ELEMENT_NODE and c.localName == name and c.namespaceURI == MAIN]

    def _find(self, name: str) -> Any:
        return next(iter(self._children(self.root, name)), None)

    def _new(self, name: str) -> Any:
        return self.doc.createElementNS(MAIN, self.prefix + name)

    @staticmethod
    def _address(ref: str) -> fx.Cell:
        m = re.fullmatch(r"([A-Z]+)(\d+)", ref)
        if not m:
            raise EditError("This workbook uses an unusual layout that cannot be edited safely.")
        return int(m[2]), fx.column_number(m[1])

    @staticmethod
    def _text(node: Any) -> str:
        return "".join(c.data for c in node.childNodes if c.nodeType in (c.TEXT_NODE, c.CDATA_SECTION_NODE))

    def _style(self, cell: Any) -> int:
        s = cell.getAttribute("s") if cell is not None else ""
        return int(s) if s.isdigit() else 0

    # ---- reading
    def _load_formulas(self) -> None:
        self.trees: dict[fx.Cell, tuple | None] = {}  # None: not understood
        self.formula_text: dict[fx.Cell, str] = {}
        self.shared_master: set[fx.Cell] = set()
        shared: dict[str, tuple[str, fx.Cell]] = {}
        for address, cell in self.cells.items():
            f = next(iter(self._children(cell, "f")), None)
            if f is None:
                continue
            text, kind = self._text(f), f.getAttribute("t")
            offset = (0, 0)
            if kind == "shared":
                si = f.getAttribute("si")
                if text:
                    shared[si] = (text, address)
                    self.shared_master.add(address)
                elif si in shared:
                    text, origin = shared[si]
                    offset = (address[0] - origin[0], address[1] - origin[1])
            self.formula_text[address] = text
            try:
                if kind in {"array", "dataTable"} or not text:
                    raise fx.Unsupported(kind)
                self.trees[address] = fx.parse(text, offset)
            except (fx.Unsupported, RecursionError):
                self.trees[address] = None

    def _stored(self, address: fx.Cell) -> Any:
        cell = self.cells.get(address)
        if cell is None:
            return None
        kind = cell.getAttribute("t") or "n"
        if kind == "inlineStr":
            return "".join(self._text(t) for t in cell.getElementsByTagNameNS(MAIN, "t"))
        v = next(iter(self._children(cell, "v")), None)
        raw = self._text(v) if v is not None else ""
        if raw == "":
            return "" if kind == "str" else None
        if kind == "s":
            return self.info.shared[int(raw)] if raw.isdigit() and int(raw) < len(self.info.shared) else ""
        if kind == "b":
            return raw == "1"
        if kind == "e":
            raise fx.ExcelError(raw)
        if kind in {"str", "d"}:
            return raw
        return float(raw)

    # ---- writing
    def _cell(self, address: fx.Cell) -> Any:
        if address in self.cells:
            return self.cells[address]
        row_number, column = address
        row = self.rows.get(row_number)
        if row is None:
            row = self._new("row")
            row.setAttribute("r", str(row_number))
            later = next((self.rows[n] for n in sorted(self.rows) if n > row_number), None)
            self.data.insertBefore(row, later)
            self.rows[row_number] = row
        cell = self._new("c")
        cell.setAttribute("r", f"{fx.column_letters(column)}{row_number}")
        later = next((c for c in self._children(row, "c") if self._address(c.getAttribute("r"))[1] > column), None)
        row.insertBefore(cell, later)
        self.cells[address] = cell
        return cell

    def _write(self, address: fx.Cell, value: Any, keep_formula: bool = False) -> None:
        cell = self._cell(address)
        for child in list(cell.childNodes):
            if not (keep_formula and child.nodeType == child.ELEMENT_NODE and child.localName == "f"):
                cell.removeChild(child)
        if cell.hasAttribute("t"):
            cell.removeAttribute("t")
        if value is None or (value == "" and not keep_formula):
            return
        if isinstance(value, str) and not keep_formula:
            cell.setAttribute("t", "inlineStr")
            holder, t = self._new("is"), self._new("t")
            t.setAttribute("xml:space", "preserve")
            t.appendChild(self.doc.createTextNode(value))
            holder.appendChild(t)
            cell.appendChild(holder)
            return
        v = self._new("v")
        if isinstance(value, fx.ExcelError):
            cell.setAttribute("t", "e")
            text = value.code
        elif isinstance(value, bool):
            cell.setAttribute("t", "b")
            text = "1" if value else "0"
        elif isinstance(value, str):
            cell.setAttribute("t", "str")
            text = value
        else:
            text = str(int(value)) if float(value).is_integer() and abs(value) < 1e15 else f"{value:.15g}"
        v.appendChild(self.doc.createTextNode(text))
        cell.appendChild(v)

    def _typed(self, address: fx.Cell, text: str, like: fx.Cell | None = None) -> Any:
        """Turn the new text into the kind of value the cell already holds."""
        if text == "":
            return None
        model = self.cells.get(like or address)
        style = self._style(model)
        was_text = model is not None and model.getAttribute("t") in {"s", "inlineStr", "str"}
        if style in self.info.date_styles:
            day = parse_date(text)
            if day:
                epoch = date(1904, 1, 1) if self.info.date1904 else date(1899, 12, 30)
                return float((day - epoch).days)
        if was_text:
            return text
        if re.fullmatch(r"-?(0|[1-9]\d*)(\.\d+)?%?", text):
            if text.endswith("%"):
                return float(text[:-1]) / 100
            return float(text)
        return text

    def _guard(self, address: fx.Cell, header: str) -> None:
        if address in self.formula_text:
            tree = self.trees[address]
            hint = ""
            if tree:
                names = {c: h for h, c in self.columns.items()}
                inputs = list(dict.fromkeys(names[b[1]] for b in fx.boxes(tree) if b[0] == b[2] == address[0] and b[1] == b[3] and b[1] in names))
                # Follow calculated inputs back to the ones a person can type into.
                typed = [h for h in inputs if (address[0], self.columns[h]) not in self.formula_text]
                for h in inputs:
                    inner = self.trees.get((address[0], self.columns[h]))
                    if inner:
                        typed += [names[b[1]] for b in fx.boxes(inner) if b[0] == address[0] and b[1] in names and (address[0], b[1]) not in self.formula_text]
                if typed:
                    hint = f" Change {' or '.join(h.replace('_', ' ') for h in dict.fromkeys(typed))} instead."
            raise EditError(f"{header.replace('_', ' ').capitalize()} is calculated by a formula (={self.formula_text[address][:60]}), so I won't overwrite it.{hint}")
        for r1, c1, r2, c2 in self.merged:
            if r1 <= address[0] <= r2 and c1 <= address[1] <= c2 and address != (r1, c1):
                raise EditError("That cell is part of a merged block and cannot be edited on its own.")

    # ---- the edit itself
    def apply(self, edit: Edit) -> tuple[bytes, list[str]]:
        changed: set[fx.Cell] = set()
        formulas_removed = False
        for (record_id, header), text in edit.updates.items():
            address = (self.row_numbers[record_id - 1], self.columns[header])
            self._guard(address, header)
            self._write(address, self._typed(address, text))
            changed.add(address)
        for record_id in edit.delete:
            row = self.row_numbers[record_id - 1]
            for address in [a for a in self.cells if a[0] == row]:
                if address in self.shared_master:
                    raise EditError("This row holds the master copy of a shared formula, so deleting it here would break other rows.")
                if any(r1 <= row <= r2 and (r1, c1) != (r2, c2) for r1, c1, r2, c2 in self.merged):
                    raise EditError("This row contains merged cells and cannot be deleted here.")
                formulas_removed |= address in self.formula_text
                self.trees.pop(address, None)
                self.formula_text.pop(address, None)
                self._write(address, None)
                changed.add(address)
        if edit.add:
            last = self.row_numbers[-1]
            if any(r > last for r in self.rows if any(self._has_content(a) for a in self.cells if a[0] == r)):
                raise EditError("This sheet has totals or notes below the data, so I can't add a row safely. Editing existing rows works.")
            if any(a[0] == last for a in self.formula_text) or self._find("tableParts") is not None:
                raise EditError("This sheet uses formulas or an Excel table for its rows, so I can't add a row safely. Editing existing rows works.")
            for header, column in self.columns.items():
                like = self.cells.get((last, column))
                address = (last + 1, column)
                if like is not None and like.hasAttribute("s"):
                    self._cell(address).setAttribute("s", like.getAttribute("s"))
                if edit.add.get(header):
                    self._write(address, self._typed(address, edit.add[header], (last, column)))
                    changed.add(address)
        warnings = self._recalculate(changed)
        return self._save(formulas_removed), warnings

    def _has_content(self, address: fx.Cell) -> bool:
        return bool(self._children(self.cells[address], "v") or self._children(self.cells[address], "is") or self._children(self.cells[address], "f"))

    def _recalculate(self, changed: set[fx.Cell]) -> list[str]:
        unknown = sum(tree is None for tree in self.trees.values())
        quoted = self.sheet_name.replace("'", "''")
        elsewhere = sum(
            1 for xml in self.other_sheets.values()
            if b"<f" in xml or b":f>" in xml
            for m in re.findall(r"<(?:\w+:)?f[ >][^<]*", xml.decode("utf-8", "replace"))
            if f"{quoted}'!" in m.replace("&apos;", "'") or f"{quoted}!" in m
        )
        warnings = []
        if unknown or elsewhere:
            n = unknown + elsewhere
            warnings.append(f"{n} formula{'' if n == 1 else 's'} elsewhere in this workbook can't be recalculated here and may look out of date until the file is opened in Excel.")
        known = {a: t for a, t in self.trees.items() if t is not None}
        if len(known) > MAX_FORMULAS:
            return ["This workbook has too many formulas to recalculate here. Open it in Excel to refresh them."]
        reads = {a: fx.boxes(t) for a, t in known.items()}
        affected: set[fx.Cell] = set()
        frontier = set(changed)
        while frontier:
            hit = {
                a for a, areas in reads.items() if a not in affected
                and any(r1 <= r <= r2 and c1 <= c <= c2 for r1, c1, r2, c2 in areas for r, c in frontier)
            }
            affected |= hit
            frontier = hit
        done: dict[fx.Cell, Any] = {}
        active: set[fx.Cell] = set()

        def get(address: fx.Cell) -> Any:
            if address not in affected:
                return self._stored(address)
            if address not in done:
                if address in active:
                    raise fx.Unsupported("circular reference")
                active.add(address)
                try:
                    value = fx.scalar(fx.evaluate(known[address], get))
                    done[address] = 0.0 if value is None else value
                except fx.ExcelError as exc:
                    done[address] = exc
                active.discard(address)
            if isinstance(done[address], fx.ExcelError):
                raise done[address]
            return done[address]

        failed = 0
        for address in affected:
            try:
                get(address)
            except fx.ExcelError:
                pass
            except (fx.Unsupported, RecursionError, ValueError):
                failed += 1
                active.clear()
        if failed:
            raise EditError("This change affects formulas I can't recalculate reliably, so I haven't made it.")
        for address, value in done.items():
            self._write(address, value, keep_formula=True)
        return warnings

    def _save(self, drop_calc_chain: bool) -> bytes:
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(self.content)) as source, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
            for item in source.infolist():
                data = source.read(item.filename)
                if item.filename == self.path:
                    data = self.doc.toxml(encoding="UTF-8")
                elif item.filename == "xl/workbook.xml":
                    data = _recalculate_on_open(data)
                elif drop_calc_chain and item.filename == "xl/calcChain.xml":
                    continue
                elif drop_calc_chain and item.filename in {"[Content_Types].xml", "xl/_rels/workbook.xml.rels"}:
                    doc = minidom.parseString(data)
                    for node in list(doc.documentElement.childNodes):
                        if node.nodeType == node.ELEMENT_NODE and "calcChain" in node.getAttribute("PartName") + node.getAttribute("Target"):
                            doc.documentElement.removeChild(node)
                    data = doc.toxml(encoding="UTF-8")
                target.writestr(item, data, zipfile.ZIP_DEFLATED)
        return out.getvalue()


def _recalculate_on_open(data: bytes) -> bytes:
    doc = minidom.parseString(data)
    root = doc.documentElement
    children = [c for c in root.childNodes if c.nodeType == c.ELEMENT_NODE]
    calc = next((c for c in children if c.localName == "calcPr"), None)
    if calc is None:
        prefix = root.tagName.split(":")[0] + ":" if ":" in root.tagName else ""
        calc = doc.createElementNS(MAIN, prefix + "calcPr")
        before = {"sheets", "functionGroups", "externalReferences", "definedNames"}
        anchor = [c for c in children if c.localName in before][-1]
        root.insertBefore(calc, anchor.nextSibling)
    calc.setAttribute("fullCalcOnLoad", "1")
    return doc.toxml(encoding="UTF-8")
