"""Run with: python3 -m unittest -v   (uses a temporary data folder, never calls Gemini)"""
import http.client
import io
import json
import os
import tempfile
import unittest
import zipfile
from datetime import date
from types import SimpleNamespace
from unittest import mock

os.environ["VOXLAYER_DATA_DIR"] = tempfile.mkdtemp()
os.environ["GEMINI_API_KEY"] = ""

from fastapi import HTTPException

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


if __name__ == "__main__":
    unittest.main()
