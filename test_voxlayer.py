"""Run with: python3 -m unittest -v   (uses a temporary data folder, never calls Gemini)"""
import base64
import http.client
import io
import json
import os
import tempfile
import unittest
import zipfile
import zlib
from datetime import date
from types import SimpleNamespace
from unittest import mock

os.environ["VOXLAYER_DATA_DIR"] = tempfile.mkdtemp()
os.environ["GEMINI_API_KEY"] = ""

from fastapi import HTTPException

import edit_commands
import file_editor
import formulas
import parsing
import query_engine as engine
import server

TODAY = date(2026, 11, 30)


def tables(**files):
    out = []
    for name, text in files.items():
        for sheet, headers, data in parsing.parse_file(name + ".csv", text if isinstance(text, bytes) else text.encode()):
            records = [{**dict(zip(headers, r)), "record_id": i} for i, r in enumerate(data, 1)]
            out.append(engine.Table(len(out), name + ".csv", sheet, headers, records))
    return out


DEMO = tables(**{k.removesuffix(".csv"): v for k, v in server.DEMO_FILES.items()})


def ask(question, data=None):
    result = engine.answer(question, data or DEMO, TODAY)
    return result.answer if result else None


def upload(*files):
    return server.upload([SimpleNamespace(filename=n, file=io.BytesIO(c)) for n, c in files])


class Questions(unittest.TestCase):
    CASES = {
        "Which customers drove the most revenue?": "Acme Co. has the highest revenue: 246,000",
        "Top 2 customers by revenue": "Next: Northstar (184,000).",
        "Which products are running low on stock?": "3 items below the reorder level: Desk Hub (7)",
        "How many records are in my data?": "15 records across 3",
        "How many customers do we have?": "4 distinct customers",
        "What is the total revenue?": "555,000",
        "total revenue for Acme": "is 246,000",
        "Acme revenue": "is 246,000",
        "total revenue for Acme Co.": "is 246,000",
        "total revenue for Zephyr": "could not find “zephyr”",
        "what is the total number of customers": "4 distinct customers",
        "how many customers are in the West region": "2 distinct customers",
        "Who is the account owner for Northstar?": "account owner: Ravi",
        "Who is Northstar's account owner?": "account owner: Ravi",
        "Show lowest revenue customers": "Bluebird has the lowest revenue: 28,000",
        "how many orders in November": "6 records in November 2026",
        "revenue in November": "in November 2026 is 555,000",
        "revenue in October": "covers 2026-11-04 to 2026-11-18",
        "revenue this month": "is 555,000",
        "What is the average revenue?": "92,500 across 6",
        "Compare this month's sales with last month": "555,000 in November 2026 versus 0 in October 2026 (no records in October",
        "compare Acme and Northstar revenue": "Acme Co.: 246,000; Northstar: 184,000",
        "how much stock do we have": "total stock is 174",
        "how many units in Bengaluru": "is 31",
        "total stock by warehouse": "Mumbai has the highest stock: 84",
        "which products have the most stock": "Voice Mic has the highest stock: 84",
        "how many customers by segment": "Enterprise has the highest records: 2",
    }

    def test_demo_questions(self):
        for question, expected in self.CASES.items():
            with self.subTest(question):
                self.assertIn(expected, ask(question) or "NO ANSWER")

    def test_absent_metric_is_not_substituted(self):
        self.assertIsNone(ask("total balance"))
        self.assertIsNone(ask("total profit"))

    def test_count_is_a_whole_word(self):
        self.assertIsNone(ask("discount"))

    def test_low_is_a_whole_word(self):
        self.assertNotIn("inventory", ask("Follow up slow orders revenue") or "")

    def test_ties_lookups_and_dates(self):
        data = tables(l="Customer Name,Phone,Credit Due,Payment Due By\nAna Rao,+91 98,50,2026-12-01\nBo Sen,+91 97,50,2026-12-05\n")
        self.assertIn("Ana Rao, Bo Sen are tied", ask("who has the highest credit balance", data))
        self.assertIn("phone: +91 98", ask("What is the phone number of Ana Rao", data))
        self.assertIn("payment due by: 2026-12-01", ask("when is payment due for Ana Rao", data))

    def test_compare_with_data_in_both_months(self):
        data = tables(s="Customer,Revenue,Order Date\nA,100,2026-10-05\nA,150,2026-11-05\n")
        self.assertIn("150 in November 2026 versus 100 in October 2026, up 50.0%", ask("Compare this month's sales with last month", data))
        self.assertIn("100 in October 2026 versus 150 in November 2026, up 50.0%", ask("compare October and November revenue", data))


    def test_demo_joins_listing_and_overview(self):
        for question, expected in {
            "revenue by region": "West has the highest revenue: 274,000",
            "total revenue from enterprise customers": "is 343,000",
            "total revenue in the west region": "is 274,000",
            "customers in West": "2 customers for West: Acme Co., Bluebird",
            "who manages Acme": "account owner: Aditi",
            "list customers": "4 customers in demo_customers.csv",
            "show inventory": "5 of 5 rows from demo_inventory",
            "show demo_sales": "6 of 6 rows from demo_sales",
            "what is in demo_inventory": "5 rows with product, stock",
            "summarize my sales data": "total revenue is 555,000",
            "what is this data about": "3 sheets",
            "sales on 2026-11-04": "on 4 November 2026 is 184,000",
            "sales on 4 November": "on 4 November 2026 is 184,000",
            "highest order": "one record is 184,000",
            "most orders by customer": "Acme Co., Northstar are tied",
            "reorder level of Flow Pad": "reorder level for Flow Pad is 20",
            "what is the stock of Voice Mic": "stock for Voice Mic is 84",
            "most popular product": "no sales figures",
            "top product by sales": "No sheet here has both product and",
        }.items():
            with self.subTest(question):
                self.assertIn(expected, ask(question) or "NO ANSWER")

    def test_count_by_status_or_amount(self):
        data = tables(l="Customer Name,Amount Paid,Credit Due,Status\nAna,10,0,Paid\nBo,5,5,Pending\nCy,0,9,Pending\n")
        for question, expected in {"how many customers are paid": "1 distinct customer for Paid", "how many customers are pending": "2 distinct",
                                   "how many customers have credit due": "2 distinct customers with credit due above 0",
                                   "total amount paid": "is 15", "how many customers do we have": "3 distinct"}.items():
            self.assertIn(expected, ask(question, data) or "NO ANSWER", question)
        named = tables(customer_credit_ledger="Customer,Credit Due\nAna,0\nBo,5\n")
        self.assertIn("2 distinct customers in", ask("how many customers in customer_credit_ledger", named))
        self.assertIn("2 distinct customers with amount paid above 0", ask("how many customers have paid", tables(l="Customer,Amount Paid\nAna,10\nBo,5\nCy,0\n")))

    def test_joins_never_inflate_totals(self):
        data = tables(orders="Customer,Revenue\nA,10\nA,20\nB,5\n", targets="Customer,Credit\nA,100\nB,50\n")
        self.assertIn("is 150", ask("total credit", data))
        self.assertIn("3 records", "%s" % ask("how many records in orders", tables(orders="Customer,Revenue\nA,10\nA,20\nB,5\n")))

    def test_suggestions_all_answer(self):
        for table in DEMO:
            ideas = engine.suggest([table], TODAY)
            self.assertTrue(ideas, table.filename)
            for idea in ideas:
                self.assertTrue(ask(idea, [table]), idea)


class Numbers(unittest.TestCase):
    def test_numbers(self):
        for text, want in {"(500)": -500, "Rs.500": 500, "1.5 lakh": 150000, "1.5k": 1500, "5 Cr": 5e7, "₹ 1,200": 1200,
                           "-₹500": -500, "500/-": 500, "INR 2.": 2, "12%": 12, "1-2": None, "2026-11-04": None, "n/a": None, "": None}.items():
            self.assertEqual(engine.parse_number(text), want, text)

    def test_date_formats(self):
        self.assertTrue(parsing.is_date_format("dd-mmm-yyyy hh:mm AM/PM"))
        for code in ("#,##0;(#,##0);-", "General", '0.00" units"', "[Red]#,##0"):
            self.assertFalse(parsing.is_date_format(code), code)
        self.assertEqual(parsing.excel_date(46334.64930555555, False), "2026-11-08 15:35")


class Parsing(unittest.TestCase):
    def test_title_row_and_totals_footer(self):
        _, headers, data = parsing.parse_file("l.csv", b"My ledger,,\n,,\nName,Amount,Due\nA,10,1\nB,20,2\n,TOTAL,\nNotes: x,,\n")[0]
        self.assertEqual(headers, ["name", "amount", "due"])
        self.assertEqual(len(data), 2)

    def test_header_collisions(self):
        self.assertEqual(parsing.unique_headers(["foo", "foo_2", "foo", "record_id"]), ["foo", "foo_2", "foo_3", "record_id_2"])

    def test_text_with_commas(self):
        _, _, data = parsing.parse_file("a.csv", b'a,b\n"x, y; z",2\n')[0]
        self.assertEqual(data, [["x, y; z", "2"]])


class Server(unittest.TestCase):
    def setUp(self):
        for source in server.list_sources():
            server.delete_source(source["id"])

    def test_awkward_uploads(self):
        upload(("r.csv", b"record_id,amount\n1,5\n"), ("h.csv", b"name,foo,foo_2,foo\na,1,2,3\n"))
        self.assertEqual(server.status()["files"], 2)

    def test_bad_uploads_are_clean_errors(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as z:
            z.writestr("h.txt", "hi")
        for name, content in (("z.xlsx", buffer.getvalue()), ("b.xlsx", b"no"), ("x.pdf", b"x"), ("e.csv", b""), ("n.csv", b"\n\n"), ("h.csv", b"a,b\n")):
            with self.subTest(name), self.assertRaises(HTTPException) as caught:
                upload((name, content))
            self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(server.status()["files"], 0)
        self.assertEqual(os.listdir(server.UPLOAD_DIR), [])

    def test_partial_upload_reports_both(self):
        result = upload(("ok.csv", b"a,b\n1,2\n"), ("bad.xlsx", b"no"))
        self.assertEqual((len(result["uploaded"]), len(result["errors"])), (1, 1))

    def test_duplicates_and_delete(self):
        server.load_demo_data()
        self.assertEqual(server.load_demo_data(), [])
        self.assertEqual(server.status()["rows"], 15)
        server.delete_source(server.list_sources()[0]["id"])
        self.assertEqual(server.status()["files"], 2)
        self.assertEqual(len(os.listdir(server.UPLOAD_DIR)), 2)

    def test_questions_can_be_limited_to_a_file(self):
        ledger = upload(("ledger.csv", b"Customer Name,Credit Due\nAna,5\nBo,6\nCy,7\nDi,8\nEd,9\n"))["uploaded"][0]["id"]
        demo = server.load_demo()["source_ids"]
        question = "How many customers do we have?"
        self.assertIn("5 distinct", server.answer_query(question, [ledger])["answer"])
        self.assertIn("4 distinct", server.answer_query(question, demo)["answer"])
        self.assertIn("no longer indexed", server.answer_query(question, [9999])["answer"])
        self.assertEqual(server.load_demo()["source_ids"], demo)  # already loaded: still selectable
        self.assertEqual(server.search_rows("aditi", source_ids=[max(demo) + 99]), [])

    def test_preview(self):
        source = upload(("s.csv", b"Name,Amount\n" + b"".join(b"n%d,%d\n" % (i, i) for i in range(80))))["uploaded"][0]
        preview = server.preview_source(source["id"])
        self.assertEqual((preview["sheets"][0]["row_count"], len(preview["sheets"][0]["rows"])), (80, 50))
        self.assertTrue(preview["suggestions"])
        self.assertIsNone(server.preview_source(9999))

    def test_private_files_are_not_served(self):
        for name in (".env", "server.py", "requirements.txt", "data"):
            with self.assertRaises(HTTPException):
                server.public_file(name)

    def gemini(self, behaviour, question="total revenue"):
        server.load_demo_data()
        with mock.patch.dict(os.environ, GEMINI_API_KEY="fake"), mock.patch.object(server.urlrequest, "urlopen", behaviour):
            return server.answer_query(question)

    def test_gemini_failures_fall_back(self):
        def body(value):
            return lambda *a, **k: io.BytesIO(json.dumps(value).encode())

        def boom(exc):
            def call(*a, **k):
                raise exc
            return call

        cases = [body({}), body([]), body({"candidates": [{"content": None, "finishReason": "SAFETY"}]}), body({"candidates": [{"content": {}}]}),
                 boom(http.client.RemoteDisconnected("x")), boom(http.client.IncompleteRead(b"")), boom(TimeoutError()),
                 boom(server.urlerror.HTTPError("u", 400, "x", {}, io.BytesIO(b'[{"error":{"message":"m"}}]'))),
                 boom(server.urlerror.HTTPError("u", 500, "x", {}, io.BytesIO(b"<html>")))]
        for case in cases:
            result = self.gemini(case)
            self.assertIn("555,000", result["answer"])
            self.assertTrue(result["ai_error"])
            self.assertFalse(result["ai_used"])
        # an earlier failure must not leak into an unrelated answer
        self.assertIsNone(self.gemini(cases[0], "zzzqqq")["ai_error"])
        self.assertEqual(self.gemini(boom(TimeoutError()), "describe aditi zzz")["mode"], "keyword retrieval")

    def test_gemini_success(self):
        result = self.gemini(lambda *a, **k: io.BytesIO(json.dumps({"candidates": [{"content": {"parts": [{"text": "hello"}]}}]}).encode()))
        self.assertEqual((result["summary"], result["ai_used"]), ("hello", True))


def make_xlsx():
    """Title row, formulas (plain, shared and volatile), a totals footer, a date column and a calc chain."""
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

    def s(ref, text):
        return f'<c r="{ref}" t="inlineStr"><is><t>{text}</t></is></c>'

    rows = ['<row r="1">' + s("A1", "My ledger") + "</row>",
            '<row r="3">' + "".join(s(c + "3", t) for c, t in zip("ABCDEF", ("Name", "Amount", "Paid", "Due", "Status", "Due Date"))) + "</row>"]
    for r, (name, amount, paid) in enumerate((("Ana Rao", 100, 0), ("Bo Sen", 200, 50), ("Cy Das", 300, 300)), start=4):
        due = amount - paid
        shared = '<f t="shared" ref="D4:D6" si="0">B4-C4</f>' if r == 4 else '<f t="shared" si="0"/>'
        status = "Paid" if due == 0 else "Pending"
        rows.append(f'<row r="{r}">{s(f"A{r}", name)}<c r="B{r}" s="1"><v>{amount}</v></c><c r="C{r}"><v>{paid}</v></c><c r="D{r}">{shared}<v>{due}</v></c>'
                    f'<c r="E{r}" t="str"><f>IF(D{r}&lt;=0,"Paid","Pending")</f><v>{status}</v></c><c r="F{r}" s="2"><v>46356</v></c></row>')
    rows.append('<row r="7">' + s("A7", "TOTAL") + '<c r="B7"><f>SUM(B4:B6)</f><v>600</v></c><c r="D7"><f>SUM(D4:D6)</f><v>250</v></c></row>')
    rows.append('<row r="8"><c r="B8"><f>COUNTIF(E4:E6,"Paid")</f><v>1</v></c></row>')
    parts = {
        "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="xml" ContentType="application/xml"/>'
                               '<Override PartName="/xl/calcChain.xml" ContentType="x"/></Types>',
        "xl/workbook.xml": f'<workbook {ns} xmlns:r="{rel}"><sheets><sheet name="Book" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Target="worksheets/sheet1.xml" Type="x"/>'
                                      '<Relationship Id="rId2" Target="calcChain.xml" Type="y"/></Relationships>',
        "xl/styles.xml": f'<styleSheet {ns}><cellXfs><xf numFmtId="0"/><xf numFmtId="4"/><xf numFmtId="14"/></cellXfs></styleSheet>',
        "xl/calcChain.xml": "<calcChain/>",
        "xl/media/logo.png": "pretend image bytes",
        "xl/worksheets/sheet1.xml": f'<worksheet {ns} xmlns:mc="http://x/mc" xmlns:x14="http://x/x14" mc:Ignorable="x14"><cols><col min="1" max="1" width="30"/></cols><sheetData>{"".join(rows)}</sheetData></worksheet>',
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, text in parts.items():
            z.writestr(name, text)
    return out.getvalue()


class Formulas(unittest.TestCase):
    def run_formula(self, text, cells=None, offset=(0, 0)):
        return formulas.evaluate(formulas.parse(text, offset), lambda a: (cells or {}).get(a))

    def test_evaluation(self):
        cells = {(1, 1): 2.0, (2, 1): 3.0, (3, 1): "x", (1, 2): "Paid", (2, 2): "due"}
        for text, want in {"1+2*3": 7, "(1+2)*3": 9, "-2^2": 4, "2^3^2": 64, "10%": 0.1, '"a"&1': "a1", "SUM(A1:A3)": 5, "AVERAGE(A1:A3)": 2.5,
                           'COUNTIF(B1:B2,"paid")': 1, 'COUNTIF(A1:A3,">2")': 1, 'SUMIF(B1:B2,"Paid",A1:A2)': 2, 'IF(A1>1,"y",1/0)': "y",
                           "IFERROR(1/0,9)": 9, "ROUND(2.345,2)": 2.35, "ROUND(-2.5,0)": -3, "MAX(A1:A3)": 3, "A9+1": 1, "$A$1*2": 4, 'A3="X"': True}.items():
            self.assertEqual(self.run_formula(text, cells), want, text)
        self.assertEqual(self.run_formula("A1-B$2", {(5, 1): 9.0, (2, 2): 4.0}, (4, 0)), 5)

    def test_unknown_is_never_guessed(self):
        for text in ("VLOOKUP(A1,B1:C2,2)", "Sheet2!A1", "A:A", "{1,2}", "MyName+1", "1+", "Table1[x]"):
            with self.subTest(text), self.assertRaises(formulas.Unsupported):
                formulas.parse(text)
        with self.assertRaises(formulas.ExcelError):
            self.run_formula("1/0")


class Editing(unittest.TestCase):
    def setUp(self):
        for source in server.list_sources():
            server.delete_source(source["id"])

    def edit(self, command, scope):
        result = server.answer_query(command, scope)
        self.assertIn("edit", result, f"{command}: {result['answer']}")
        return result["edit"]

    def refused(self, command, scope, text):
        result = server.answer_query(command, scope)
        self.assertNotIn("edit", result, command)
        self.assertIn(text, result["answer"])

    def rows(self, source):
        sheet = server.preview_source(source)["sheets"][0]
        return [dict(zip(sheet["columns"], r)) for r in sheet["rows"]]

    def test_commands(self):
        for command, (header, value) in {
            "change stock of Desk Hub to 50": ("stock", "50"), "please set Desk Hub's stock to fifty": ("stock", "50"),
            "make Desk Hub stock 50": ("stock", "50"), "set stock to 50 for Desk Hub": ("stock", "50"),
            "increase stock of Desk Hub by 20": ("stock", "27"), "add 20 units to the stock of desk hub": ("stock", "27"),
            "reduce stock of Desk Hub by 2": ("stock", "5"), "change the region of customer Acme to North": ("region", "North"),
            "change revenue of Acme from 62000 to 65000": ("revenue", "65000"), "change revenue of Acme on 13 November to 65000": ("revenue", "65000"),
            "set revenue in row 2 to 1.5 lakh": ("revenue", "150000"), "change order date of Bluebird to 20 November 2026": ("order_date", "2026-11-20"),
            "mark Acme as smb": ("segment", "SMB"), "replace Mumbai with Navi Mumbai": ("warehouse", "Navi Mumbai"), "clear warehouse of Voice Mic": ("warehouse", ""),
        }.items():
            with self.subTest(command):
                proposal = edit_commands.propose(command, DEMO, TODAY)
                self.assertEqual([(h, v) for (_, h), v in proposal.edit.updates.items()], [(header, value)])
        self.assertEqual(len(edit_commands.propose("set stock of all products in Bengaluru to 40", DEMO, TODAY).edit.updates), 2)
        self.assertEqual(edit_commands.propose("delete row 2 of demo inventory", DEMO, TODAY).edit.delete, [2])
        self.assertEqual(edit_commands.propose("add a new customer Zeta, segment SMB, region West", DEMO, TODAY).edit.add, {"customer": "Zeta", "segment": "SMB", "region": "West"})

    def test_unclear_commands_are_refused(self):
        for command, text in {
            "change revenue of Acme to 5": "2 rows match", "change stock of Desk Hubb to 5": "Did you mean Desk Hub", "change stock to 5": "which row",
            "change stock of Desk Hub to lots": "holds numbers", "set warehouse of Desk Hub to =1+1": "plain values", "rename Bluebird to Blue": "could mean",
            "delete all products in demo inventory": "every row",
        }.items():
            with self.subTest(command), self.assertRaises(edit_commands.EditError) as caught:
                edit_commands.propose(command, DEMO, TODAY)
            self.assertIn(text, str(caught.exception))

    def test_questions_are_not_commands(self):
        for question in [*Questions.CASES, "add up the revenue", "update me on sales", "change in revenue this month", "what changed", "compare changes"]:
            self.assertFalse(edit_commands.is_command(question), question)

    def test_preview_saves_nothing_then_apply_undo(self):
        demo = server.load_demo()["source_ids"]
        edit = self.edit("change stock of Desk Hub to 50", demo)
        self.assertEqual(self.rows(edit["source_id"])[2]["stock"], "7")
        server.apply_pending(edit["token"])
        self.assertEqual(self.rows(edit["source_id"])[2]["stock"], "50")
        self.assertIn("is 50", server.answer_query("stock of Desk Hub", demo)["answer"])
        self.assertTrue(server.download_info(edit["source_id"])[1].endswith("_edited.csv"))
        with self.assertRaises(file_editor.EditError):
            server.apply_pending(edit["token"])  # a token works once
        self.assertEqual(server.load_demo(), {"loaded": [], "source_ids": demo, "message": "Demo data is ready."})  # edited demo isn't re-added
        self.assertEqual(server.status()["rows"], 15)
        server.apply_pending(self.edit("undo", demo)["token"])
        path, name = server.download_info(edit["source_id"])
        self.assertEqual((path.read_bytes(), name), (server.DEMO_FILES["demo_inventory.csv"], "demo_inventory.csv"))
        self.refused("undo", demo, "no edits")
        server.apply_pending(self.edit("change stock of Desk Hub to 60", demo)["token"])
        server.delete_source(edit["source_id"])
        self.assertEqual(len(os.listdir(server.UPLOAD_DIR)), 2)  # every version is removed

    def test_stale_preview_is_rejected(self):
        demo = server.load_demo()["source_ids"]
        first, second = self.edit("change stock of Desk Hub to 50", demo), self.edit("change stock of Desk Hub to 60", demo)
        server.apply_pending(first["token"])
        with self.assertRaises(file_editor.EditError):
            server.apply_pending(second["token"])
        self.assertEqual(self.rows(first["source_id"])[2]["stock"], "50")

    def test_csv_keeps_its_format(self):
        content = "\ufeffTitle;;\r\nName;Note;Amount\r\nA;\"x; y\";10\r\nB;é;20\r\n;TOTAL;30\r\n".encode()
        source = upload(("f.csv", content))["uploaded"][0]["id"]
        server.apply_pending(self.edit("change amount of B to 25", [source])["token"])
        self.assertEqual(server.download_info(source)[0].read_bytes(), content.replace(b";20", b";25"))
        server.apply_pending(self.edit("add row name C, amount 5", [source])["token"])
        server.apply_pending(self.edit("delete B", [source])["token"])
        self.assertEqual([r["name"] for r in self.rows(source)], ["A", "C"])

    def test_excel_formulas_follow_the_edit(self):
        source = upload(("book.xlsx", make_xlsx()))["uploaded"][0]["id"]
        edit = self.edit("set paid of Bo Sen to 200", [source])
        self.assertEqual([(e["row"], e["column"], e["new"]) for e in edit["effects"]], [(2, "due", "0"), (2, "status", "Paid")])
        server.apply_pending(edit["token"])
        saved = server.download_info(source)[0].read_bytes()
        with zipfile.ZipFile(io.BytesIO(saved)) as z, zipfile.ZipFile(io.BytesIO(make_xlsx())) as before:
            xml = z.read("xl/worksheets/sheet1.xml").decode()
            self.assertIn('<f>SUM(D4:D6)</f><v>100</v>', xml)
            self.assertIn('<f>COUNTIF(E4:E6,"Paid")</f><v>2</v>', xml.replace("&quot;", '"'))
            self.assertIn('si="0"/><v>0</v>', xml)  # shared formula kept, value refreshed
            for kept in ('width="30"', 'mc:Ignorable="x14"', 'xmlns:x14="http://x/x14"'):
                self.assertIn(kept, xml)
            self.assertIn('fullCalcOnLoad="1"', z.read("xl/workbook.xml").decode())
            for name in before.namelist():
                if name not in {"xl/worksheets/sheet1.xml", "xl/workbook.xml"}:
                    self.assertEqual(z.read(name), before.read(name), name)
        self.assertIn("is 100", server.answer_query("total due", [source])["answer"])
        server.apply_pending(self.edit("set due date of Ana Rao to 5 December 2026", [source])["token"])
        self.assertEqual(self.rows(source)[0]["due_date"], "2026-12-05")
        self.refused("set due of Ana Rao to 5", [source], "Change amount or paid instead")
        self.refused("add row name Zed, amount 5", [source], "totals or notes below")
        self.refused("delete Ana Rao", [source], "shared formula")
        server.apply_pending(self.edit("delete Cy Das", [source])["token"])
        with zipfile.ZipFile(server.download_info(source)[0]) as z:
            self.assertNotIn("xl/calcChain.xml", z.namelist())
            self.assertNotIn("calcChain", z.read("[Content_Types].xml").decode() + z.read("xl/_rels/workbook.xml.rels").decode())
            self.assertIn('<f>SUM(B4:B6)</f><v>300</v>', z.read("xl/worksheets/sheet1.xml").decode())
        self.assertEqual(len(self.rows(source)), 2)
        for _ in range(3):
            server.apply_pending(self.edit("undo", [source])["token"])
        self.assertEqual(server.download_info(source)[0].read_bytes(), make_xlsx())


class BrowserWorkspace(unittest.TestCase):
    """Vercel mode: the browser holds the files and any instance can answer."""

    def setUp(self):
        patcher = mock.patch.object(server, "ON_VERCEL", True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.new_instance)
        self.rev, self.bundle, self.asked = "", None, 0

    def new_instance(self):
        for item in server._workspaces.values():
            server._discard(item)
        server._workspaces.clear()

    def call(self, op, **args):
        body = {"op": op, "rev": self.rev, **args}
        reply = server.workspace_request(server.WorkspaceRequest(**body))
        if reply.get("need_bundle"):
            self.asked += 1
            reply = server.workspace_request(server.WorkspaceRequest(**body, bundle=json.loads(json.dumps(self.bundle))))
        if "bundle" in reply:
            self.rev, self.bundle = reply["rev"], reply["bundle"]
        return reply["result"]

    def upload(self, name, content):
        return self.call("upload", filename=name, content=base64.b64encode(content).decode())

    def edit(self, question, ids=None):
        edit = self.call("ask", question=question, source_ids=ids)["edit"]
        self.new_instance()
        return self.call("apply", question=question, source_ids=ids, fingerprint=edit["fingerprint"])

    def stock(self, ids):
        tables = self.call("preview", source_id=ids[1])["sheets"]
        return next(r for r in tables[0]["rows"] if r[0] == "Desk Hub")[1]

    def test_every_request_on_a_new_instance(self):
        ids = self.call("demo")["source_ids"]
        self.new_instance()
        self.assertIn("555,000", self.call("ask", question="What is the total revenue?", source_ids=ids)["answer"])
        self.new_instance()
        ids = sorted(ids)
        self.edit("change stock of Desk Hub to 50")
        self.new_instance()
        self.edit("increase stock of Desk Hub by 10")
        self.new_instance()
        self.assertEqual(self.stock(ids), "60")
        self.edit("undo", [ids[1]])
        self.new_instance()
        self.assertEqual(self.stock(ids), "50")
        self.edit("undo", [ids[1]])
        self.new_instance()
        self.assertEqual(self.stock(ids), "7")
        self.assertEqual(sorted(s["id"] for s in self.call("state")["sources"]), ids)
        self.edit("change stock of Desk Hub to 5")
        self.new_instance()
        self.call("remove", source_id=ids[1])
        self.new_instance()
        self.assertEqual(len(self.call("state")["sources"]), 2)
        self.assertGreater(self.asked, 5)

    def test_warm_instance_needs_no_bundle(self):
        self.call("demo")
        self.call("state")
        self.call("ask", question="What is the total revenue?")
        self.assertEqual(self.asked, 0)

    def test_workspaces_are_separate(self):
        self.upload("a.csv", b"Item,Stock\nA,1\n")
        self.rev, self.bundle = "", None
        self.assertEqual(self.call("state")["sources"], [])
        before = len(server.list_sources())
        self.call("demo")
        self.assertEqual(len(server.list_sources()), before)  # the shared folder is not touched

    def test_changed_preview_is_refused(self):
        self.upload("a.csv", b"Item,Stock\nLamp,1\nDesk,2\n")
        edit = self.call("ask", question="increase stock of Lamp by 1")["edit"]
        self.edit("change stock of Lamp to 5")
        with self.assertRaises(HTTPException) as caught:
            self.call("apply", question="increase stock of Lamp by 1", fingerprint=edit["fingerprint"])
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(self.call("ask", question="total stock")["rows"][0]["value"], 7)

    def test_full_workspace_keeps_the_old_one(self):
        self.upload("a.csv", b"Item,Stock\nA,1\n")
        noise = base64.b64encode(os.urandom(3_100_000))
        with self.assertRaises(HTTPException):
            self.upload("b.csv", b"Item,Note\n" + b"\n".join(b"x," + noise[i:i + 80] for i in range(0, len(noise), 80)))
        self.assertEqual([s["filename"] for s in self.call("state")["sources"]], ["a.csv"])

    def test_untrusted_bundles(self):
        self.upload("a.csv", b"Item,Stock\nA,1\n")
        good = self.bundle
        for change in (
            {"files": {}},
            {"files": {k: base64.b64encode(zlib.compress(b"other")).decode() for k in good["files"]}},
            {"files": {k: "!" for k in good["files"]}},
            {"edits": [{"source_id": 1, "summary": "x", "before_hash": "../../etc/passwd", "after_hash": "", "created_at": ""}]},
        ):
            self.new_instance()
            self.bundle = {**good, **change}
            with self.assertRaises(HTTPException) as caught:
                self.call("state")
            self.assertEqual(caught.exception.status_code, 422)
        self.new_instance()
        self.bundle = {**good, "sources": [{**good["sources"][0], "filename": "../../../x/a.csv"}]}
        self.assertEqual(self.call("state")["sources"][0]["filename"], "a.csv")
        left = [f for f in os.listdir(server.DATA_DIR) if f.startswith("workspace_")]
        self.assertEqual(len(left), len(server._workspaces))


if __name__ == "__main__":
    unittest.main()
