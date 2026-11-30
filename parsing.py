"""Spreadsheet parsing: bytes in, (sheet name, headers, data rows) out."""
from __future__ import annotations

import csv
import io
import math
import posixpath
import re
import unicodedata
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_UNZIPPED_BYTES = 250 * 1024 * 1024
MAX_COLUMNS = 500
SUPPORTED = (".xlsx", ".xlsm", ".csv", ".tsv")
RESERVED_COLUMNS = {"record_id", "rank"}

TOTAL_LABEL = re.compile(r"^(grand |sub[ -]?|overall )?totals?\s*:?$", re.I)


def safe_identifier(value: str, fallback: str = "column") -> str:
    value = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode()
    value = re.sub(r"[^a-zA-Z0-9_]+", "_", value.strip().lower()).strip("_")
    return value or fallback


def unique_headers(values: list[Any]) -> list[str]:
    headers: list[str] = []
    used = set(RESERVED_COLUMNS)
    for index, value in enumerate(values):
        base = safe_identifier(str(value or ""), f"column_{index + 1}")
        name, suffix = base, 2
        while name in used:
            name = f"{base}_{suffix}"
            suffix += 1
        used.add(name)
        headers.append(name)
    return headers


def column_index(cell_ref: str) -> int:
    letters = re.match(r"([A-Z]+)", cell_ref.upper())
    if not letters:
        return 0
    result = 0
    for character in letters.group(1):
        result = result * 26 + ord(character) - 64
    return result - 1


def is_date_format(code: str) -> bool:
    # Drop colours/locales in brackets, quoted text and escapes before looking for date tokens.
    code = re.sub(r'\[[^\]]*\]|"[^"]*"|\\.|_.|\*.', "", code).lower()
    return bool(re.search(r"[dyh]|m{3,}|mm?[/\-: ]|[:/\-]mm?", code)) and "general" not in code


def excel_date(serial: float, date1904: bool) -> str:
    moment = datetime(1904, 1, 1) if date1904 else datetime(1899, 12, 30)
    moment += timedelta(seconds=round(serial * 86400))
    if 0 <= serial < 1:
        return moment.strftime("%H:%M")
    if moment.hour or moment.minute:
        return moment.strftime("%Y-%m-%d %H:%M")
    return moment.strftime("%Y-%m-%d")


@dataclass
class XlsxInfo:
    shared: list[str]
    date_styles: set[int]
    date1904: bool
    sheets: list[tuple[str, str]]  # (name, path inside the archive)


@dataclass
class XlsxSheet:
    name: str
    path: str
    rows: list[list[str]]
    row_numbers: list[int]  # Excel row number of each entry in rows


def xlsx_info(archive: zipfile.ZipFile) -> XlsxInfo:
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    package_rel_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
    ns = {"m": main}
    names = set(archive.namelist())
    if not {"xl/workbook.xml", "xl/_rels/workbook.xml.rels"} <= names:
        raise ValueError("This is not a valid Excel workbook.")
    shared: list[str] = []
    if "xl/sharedStrings.xml" in names:
        for item in ET.fromstring(archive.read("xl/sharedStrings.xml")).findall("m:si", ns):
            shared.append("".join(text.text or "" for text in item.findall("m:t", ns) + item.findall("m:r/m:t", ns)))
    date_styles: set[int] = set()
    if "xl/styles.xml" in names:
        styles = ET.fromstring(archive.read("xl/styles.xml"))
        custom = {f.attrib.get("numFmtId"): f.attrib.get("formatCode", "") for f in styles.findall("m:numFmts/m:numFmt", ns)}
        for index, xf in enumerate(styles.findall("m:cellXfs/m:xf", ns)):
            fmt_id = xf.attrib.get("numFmtId", "0")
            if fmt_id in custom:
                is_date = is_date_format(custom[fmt_id])
            else:
                is_date = fmt_id.isdigit() and (14 <= int(fmt_id) <= 22 or 45 <= int(fmt_id) <= 47)
            if is_date:
                date_styles.add(index)
    workbook = ET.fromstring(archive.read("xl/workbook.xml"))
    properties = workbook.find("m:workbookPr", ns)
    date1904 = properties is not None and properties.attrib.get("date1904") in {"1", "true"}
    rel_paths: dict[str, str] = {}
    for relation in ET.fromstring(archive.read("xl/_rels/workbook.xml.rels")).findall(f"{{{package_rel_ns}}}Relationship"):
        target = relation.attrib.get("Target", "")
        if target.startswith("/"):
            sheet_path = target.lstrip("/")
        elif target.startswith("xl/"):
            sheet_path = target
        else:
            sheet_path = posixpath.normpath(posixpath.join("xl", target))
        rel_paths[relation.attrib.get("Id", "")] = sheet_path
    sheets = []
    for sheet in workbook.findall("m:sheets/m:sheet", ns):
        path = rel_paths.get(sheet.attrib.get(f"{{{rel_ns}}}id", ""), "")
        if path in names:
            sheets.append((sheet.attrib.get("name", "Sheet"), path))
    return XlsxInfo(shared, date_styles, date1904, sheets)


def read_xlsx_detailed(content: bytes) -> list[XlsxSheet]:
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        if sum(info.file_size for info in archive.infolist()) > MAX_UNZIPPED_BYTES:
            raise ValueError("This workbook is too large when unpacked.")
        info = xlsx_info(archive)
        result: list[XlsxSheet] = []
        for name, path in info.sheets:
            rows: list[list[str]] = []
            numbers: list[int] = []
            for row in ET.fromstring(archive.read(path)).findall(".//m:sheetData/m:row", ns):
                cells: dict[int, str] = {}
                for position, cell in enumerate(row.findall("m:c", ns)):
                    index = column_index(cell.attrib["r"]) if "r" in cell.attrib else position
                    if index >= MAX_COLUMNS:
                        continue
                    cell_type = cell.attrib.get("t", "n")
                    if cell_type == "inlineStr":
                        value = "".join(text.text or "" for text in cell.findall(".//m:t", ns))
                    else:
                        raw = cell.find("m:v", ns)
                        value = raw.text if raw is not None and raw.text is not None else ""
                        if cell_type == "s":
                            value = info.shared[int(value)] if value.isdigit() and int(value) < len(info.shared) else ""
                        elif cell_type == "b":
                            value = "TRUE" if value == "1" else "FALSE"
                        elif cell_type == "n" and value:
                            try:
                                number = float(value)
                                style = cell.attrib.get("s", "0")
                                if style.isdigit() and int(style) in info.date_styles:
                                    value = excel_date(number, info.date1904)
                                else:
                                    value = f"{number:.12g}" if "e" not in f"{number:.12g}" else value
                            except (ValueError, OverflowError):
                                pass
                    cells[index] = value
                if cells:
                    rows.append([cells.get(index, "") for index in range(max(cells) + 1)])
                    numbers.append(int(row.attrib.get("r", len(numbers) + 1)))
            if rows:
                result.append(XlsxSheet(name, path, rows, numbers))
        return result


def decode_text(content: bytes) -> tuple[str, str]:
    """Returns (text, encoding to write it back with)."""
    if content[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return content.decode("utf-16", errors="replace"), "utf-16"
    try:
        return content.decode("utf-8-sig"), "utf-8-sig" if content.startswith(b"\xef\xbb\xbf") else "utf-8"
    except UnicodeDecodeError:
        return content.decode("cp1252", errors="replace"), "cp1252"


def csv_dialect(text: str, filename: str) -> Any:
    if filename.lower().endswith(".tsv"):
        return csv.excel_tab
    # Look at the first line only: free text further down can mislead detection.
    first = next((line for line in text.splitlines() if line.strip()), "")
    delimiter = max(",;\t|", key=first.count)
    return type("Detected", (csv.excel,), {"delimiter": delimiter}) if first.count(delimiter) else csv.excel


def read_tabular(content: bytes, filename: str) -> list[tuple[str, list[list[str]]]]:
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED:
        raise ValueError("Upload .xlsx, .xlsm, .csv, or .tsv files.")
    if len(content) > MAX_FILE_BYTES:
        raise ValueError(f"File is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB.")
    if suffix in {".xlsx", ".xlsm"}:
        return [(sheet.name, sheet.rows) for sheet in read_xlsx_detailed(content)]
    text, _ = decode_text(content)
    return [(Path(filename).stem, [list(row) for row in csv.reader(io.StringIO(text, newline=""), csv_dialect(text, filename))])]


@dataclass
class Layout:
    """Where the table sits inside the raw rows. All positions index into the raw rows."""
    headers: list[str]
    columns: list[int]
    header_index: int
    row_index: list[int]
    data: list[list[str]]


def layout(raw: list[list[str]]) -> Layout:
    """Find the real header row (skipping titles) and leave out trailing totals blocks."""
    cleaned = [[str(cell).strip() for cell in row[:MAX_COLUMNS]] for row in raw]
    kept = [i for i, row in enumerate(cleaned) if any(row)]
    rows = [cleaned[i] for i in kept]
    if not rows:
        return Layout([], [], 0, [], [])
    filled = [sum(1 for cell in row if cell) for row in rows]
    width = max(len(row) for row in rows)
    typical = max(filled[:50])
    header_at = next(i for i, count in enumerate(filled) if count >= max(1, math.ceil(typical * 0.6)))
    header = rows[header_at]
    headers = unique_headers(header + [""] * (width - len(header)))

    data: list[list[str]] = []
    index: list[int] = []
    in_footer = False
    for position, row in enumerate(rows[header_at + 1:], start=header_at + 1):
        count = filled[position]
        if count < typical and any(TOTAL_LABEL.match(cell) for cell in row):
            in_footer = True
            continue
        if in_footer and typical > 2 and count <= typical / 2:
            continue
        in_footer = False
        data.append(row + [""] * (width - len(row)))
        index.append(kept[position])
    # Columns with neither a header nor any data are just formatting noise.
    keep = [i for i in range(width) if (i < len(header) and header[i]) or any(row[i] for row in data)]
    return Layout([headers[i] for i in keep], keep, kept[header_at], index, [[row[i] for i in keep] for row in data])


def prepare_rows(rows: list[list[str]]) -> tuple[list[str], list[list[str]]]:
    found = layout(rows)
    return found.headers, found.data


def parse_file(filename: str, content: bytes) -> list[tuple[str, list[str], list[list[str]]]]:
    """Parse a whole file. Raises ValueError with a readable message on any bad input."""
    try:
        sheets = read_tabular(content, filename)
    except zipfile.BadZipFile as exc:
        raise ValueError("This is not a valid Excel workbook.") from exc
    except (ET.ParseError, KeyError, RuntimeError, NotImplementedError, EOFError) as exc:
        raise ValueError("The workbook is damaged or password protected.") from exc
    except csv.Error as exc:
        raise ValueError(f"Could not read this file: {exc}") from exc
    parsed = []
    for name, rows in sheets:
        headers, data = prepare_rows(rows)
        if headers and data:
            parsed.append((name, headers, data))
    if not parsed:
        raise ValueError("No data rows found in this file.")
    return parsed
