"""Hidden acceptance tests for the ledger benchmark (see SPEC.md).

    python benchmarks/ledger/grade.py <folder the team worked in> [--json]

Uses only the standard library. The folder is copied first, so grading never changes it.
Don't show this file, or its output, to the team while it works.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

APP = Path(".")
ENV = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONIOENCODING", "PYTHONUTF8")}
MILESTONES = {1: "資料層", 2: "命令列", 3: "CSV", 4: "報表與預算", 5: "HTTP API", 6: "網頁"}


class Base(unittest.TestCase):
    maxDiff = 2000

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ledger-grade-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.db = self.tmp / "帳本.db"

    def raw(self, *args, db=None):
        return subprocess.run([sys.executable, "-m", "ledger", "--db", str(db or self.db), *map(str, args)], cwd=APP, env=ENV,
                              capture_output=True, timeout=30, stdin=subprocess.DEVNULL)

    def ok(self, *args, db=None):
        p = self.raw(*args, "--json", db=db)
        self.assertEqual(p.returncode, 0, p.stderr.decode("utf-8", "replace")[-500:])
        return json.loads(p.stdout.decode("utf-8"))

    def bad(self, *args):
        p = self.raw(*args)
        err = p.stderr.decode("utf-8")
        self.assertEqual(p.returncode, 2, f"{args}: {err[-300:]}")
        self.assertTrue(err.strip(), "no message on stderr")
        self.assertNotIn("Traceback", err)

    def add(self, date="2026-01-05", amount="10", category="food", **kw):
        extra = [x for k, v in kw.items() for x in (f"--{k}", v)]
        return self.ok("add", "--date", date, "--amount", amount, "--category", category, *extra)


class M1Store(Base):
    def py(self, code):
        """Run code against the store in its own process; returns what it puts in `out`."""
        src = ("import json, sys\nfrom ledger.store import Ledger\n"
               "def raises(exc, fn, *a, **k):\n    try: fn(*a, **k)\n    except exc: return True\n    except Exception: return False\n    return False\n"
               f"db = {str(self.db)!r}\nL = Ledger(db)\n{code}\nL.close()\nprint(json.dumps(out))\n")
        p = subprocess.run([sys.executable, "-c", src], cwd=APP, env=ENV, capture_output=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr.decode("utf-8", "replace")[-600:])
        return json.loads(p.stdout)

    def test_add_get_and_persist(self):
        i = self.py("out = L.add('2026-01-31', '120.5', ' 餐飲 ', note='午餐')")
        self.assertEqual(self.py(f"out = L.get({i})"),
                         {"id": i, "date": "2026-01-31", "type": "expense", "amount": "120.50", "category": "餐飲", "note": "午餐"})

    def test_list_filters_and_order(self):
        out = self.py("a=L.add('2026-02-01',1,'x'); b=L.add('2026-01-09',1,'x'); c=L.add('2026-01-09',1,'y',type='income'); d=L.add('2026-01-02',1,'x')\n"
                      "ids=lambda **k:[e['id'] for e in L.list(**k)]\n"
                      "out=[ids()==[d,b,c,a], ids(month='2026-01')==[d,b,c], ids(month='2026-01',category='x')==[d,b], ids(type='income')==[c], ids(month='2030-01')==[]]")
        self.assertEqual(out, [True] * 5)

    def test_invalid_input_rejected(self):
        out = self.py("bad=[('2026-02-30','1','x'),('2026-1-5','1','x'),('20260105','1','x'),('','1','x'),('2026-01-01','0','x'),('2026-01-01','-5','x'),"
                      "('2026-01-01','1.234','x'),('2026-01-01','abc','x'),('2026-01-01','NaN','x'),('2026-01-01','Infinity','x'),('2026-01-01','1','  ')]\n"
                      "r=[raises(ValueError,L.add,*b) for b in bad]+[raises(ValueError,L.add,'2026-01-01','1','x',type='gift')]\nout=[r,L.list()]")
        self.assertEqual(out, [[True] * 12, []])

    def test_update_changes_only_given_fields(self):
        out = self.py("i=L.add('2026-01-01','5','x',note='n')\nr=L.update(i,amount='7.1')\n"
                      "bad=raises(ValueError,L.update,i,note='changed',date='2026-13-01')\nout=[r,bad,L.get(i)]")
        want = {"date": "2026-01-01", "type": "expense", "amount": "7.10", "category": "x", "note": "n"}
        for got in (out[0], out[2]):
            self.assertEqual({k: v for k, v in got.items() if k != "id"}, want)
        self.assertTrue(out[1])

    def test_unknown_ids_and_no_id_reuse(self):
        self.assertEqual(self.py("i=L.add('2026-01-01','5','x'); L.delete(i); j=L.add('2026-01-01','5','x')\n"
                                 "out=[raises(KeyError,L.get,i),raises(KeyError,L.delete,i),raises(KeyError,L.update,i,note='z'),j!=i]"), [True] * 4)

    def test_quotes_are_data(self):
        nasty = "x'); DROP TABLE entries;--"
        self.assertEqual(self.py(f"n={nasty!r}\nL.add('2026-01-01','5',n,note=n)\nout=[[e['category'],e['note']] for e in L.list(category=n)]"), [[nasty, nasty]])


class M2Cli(Base):
    def test_add_and_list(self):
        e = self.add(amount="99.9", category="餐飲", note="牛肉麵 🍜")
        self.assertEqual((e["amount"], e["type"], e["note"]), ("99.90", "expense", "牛肉麵 🍜"))
        self.assertEqual(self.ok("list"), [e])

    def test_filters(self):
        self.add(date="2026-01-01"), self.add(date="2026-02-01", category="rent")
        self.add(date="2026-02-02", category="job", type="income")
        self.assertEqual(len(self.ok("list", "--month", "2026-02")), 2)
        self.assertEqual([e["category"] for e in self.ok("list", "--month", "2026-02", "--type", "income")], ["job"])

    def test_update_and_delete(self):
        e = self.add(note="old")
        self.assertEqual(self.ok("update", e["id"], "--note", ""), {**e, "note": ""})
        self.assertEqual(self.ok("delete", e["id"]), {"deleted": e["id"]})
        self.assertEqual(self.ok("list"), [])

    def test_bad_input_exits_2_without_traceback(self):
        self.bad("add", "--date", "2026-02-30", "--amount", "1", "--category", "x")
        self.bad("add", "--date", "2026-02-01", "--amount", "1.005", "--category", "x")
        self.bad("add", "--date", "2026-02-01", "--amount", "1", "--category", " ")
        self.assertEqual(self.ok("list"), [])

    def test_unknown_id_and_bad_month(self):
        self.add()
        self.bad("delete", 999), self.bad("update", 999, "--note", "x")
        self.bad("list", "--month", "2026-13"), self.bad("list", "--month", "january")

    def test_human_output(self):
        self.add(category="餐飲", amount="42")
        p = self.raw("list")
        self.assertEqual(p.returncode, 0)
        self.assertIn("餐飲", p.stdout.decode("utf-8"))
        self.assertIn("42.00", p.stdout.decode("utf-8"))


class M3Csv(Base):
    def csv(self, text, bom=False):
        f = self.tmp / "in.csv"
        f.write_bytes((b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8"))
        return f

    def test_import_any_order_bom_optional_columns(self):
        r = self.ok("import", self.csv("amount,category,date\r\n12.5,餐飲,2026-01-02\r\n", bom=True))
        self.assertEqual((r["imported"], r["duplicates"], r["errors"]), (1, 0, []))
        e = self.ok("list")[0]
        self.assertEqual((e["amount"], e["category"], e["type"], e["note"]), ("12.50", "餐飲", "expense", ""))

    def test_bad_rows_skipped_with_line_numbers(self):
        r = self.ok("import", self.csv("date,type,amount,category,note\n2026-01-01,expense,1,x,\n2026-02-30,expense,1,x,\n\n2026-01-03,gift,1,x,\n2026-01-04,income,2,y,\n"))
        self.assertEqual((r["imported"], [e["line"] for e in r["errors"]]), (2, [3, 5]))

    def test_line_numbers_after_multiline_note(self):
        r = self.ok("import", self.csv('date,type,amount,category,note\n2026-01-01,expense,1,x,"two\nlines"\n2026-01-02,expense,zero,x,\n'))
        self.assertEqual((r["imported"], [e["line"] for e in r["errors"]]), (1, [4]))

    def test_reimport_adds_nothing_but_twins_in_a_file_count(self):
        row = "2026-01-01,expense,{},coffee,latte\n"
        f = self.csv("date,type,amount,category,note\n" + row.format("60") + row.format("60.00"))
        self.assertEqual(self.ok("import", f)["imported"], 2)
        r = self.ok("import", f)
        self.assertEqual((r["imported"], r["duplicates"], len(self.ok("list"))), (0, 2, 2))
        f = self.csv("date,type,amount,category,note\n" + row.format("60") * 3)
        r = self.ok("import", f)
        self.assertEqual((r["imported"], r["duplicates"], len(self.ok("list"))), (1, 2, 3))

    def test_missing_column_or_file(self):
        self.bad("import", self.csv("date,amount\n2026-01-01,5\n"))
        self.bad("import", self.tmp / "nope.csv")
        self.assertEqual(self.ok("list"), [])

    def test_export_round_trip(self):
        self.add(note='a, "b"\nc'), self.add(note="=SUM(1)", category="餐飲", type="income"), self.add(note="'x  ")
        f, db2 = self.tmp / "out.csv", self.tmp / "two.db"
        self.assertEqual(self.raw("export", f).returncode, 0)
        self.assertEqual(self.ok("import", f, db=db2)["imported"], 3)
        strip = lambda es: [{k: v for k, v in e.items() if k != "id"} for e in es]  # noqa: E731
        self.assertEqual(strip(self.ok("list", db=db2)), strip(self.ok("list")))


class M4Report(Base):
    def test_totals_are_exact(self):
        for _ in range(3):
            self.add(amount="0.10")
        self.add(amount="1000000.07", type="income", category="job"), self.add(date="2026-02-01", amount="5")
        r = self.ok("report", "--month", "2026-01")
        self.assertEqual((r["month"], r["income"], r["expense"], r["balance"]), ("2026-01", "1000000.07", "0.30", "999999.77"))

    def test_categories_sorted_with_percent(self):
        for c, a in (("b", "1"), ("a", "1"), ("c", "4")):
            self.add(category=c, amount=a)
        self.add(category="job", amount="9", type="income")
        r = self.ok("report", "--month", "2026-01")["by_category"]
        self.assertEqual([(x["category"], x["amount"], x["percent"]) for x in r], [("c", "4.00", 66.7), ("a", "1.00", 16.7), ("b", "1.00", 16.7)])

    def test_percent_rounds_half_up(self):
        self.add(category="a", amount="1.25"), self.add(category="b", amount="998.75")
        self.assertEqual([x["percent"] for x in self.ok("report", "--month", "2026-01")["by_category"]], [99.9, 0.1])
        self.add(date="2026-03-01", category="a", amount="0.25"), self.add(date="2026-03-01", category="b", amount="99.75")
        self.assertEqual([x["percent"] for x in self.ok("report", "--month", "2026-03")["by_category"]], [99.8, 0.3])

    def test_budget(self):
        self.assertEqual(self.ok("budget", "food", "10"), {"category": "food", "amount": "10.00"})
        self.add(amount="10"), self.add(category="fun", amount="3")
        cat = lambda: {x["category"]: (x["budget"], x["over_budget"]) for x in self.ok("report", "--month", "2026-01")["by_category"]}  # noqa: E731
        self.assertEqual(cat(), {"food": ("10.00", False), "fun": (None, False)})
        self.ok("budget", "food", "9.99")
        self.assertEqual(cat()["food"], ("9.99", True))

    def test_empty_month_and_negative_balance(self):
        self.add(amount="5.05")
        self.assertEqual(self.ok("report", "--month", "2026-01")["balance"], "-5.05")
        r = self.ok("report", "--month", "2031-01")
        self.assertEqual((r["income"], r["expense"], r["balance"], r["by_category"]), ("0.00", "0.00", "0.00", []))

    def test_bad_input(self):
        self.bad("report", "--month", "2026-00"), self.bad("budget", "food", "-1"), self.bad("budget", " ", "5")


class Served(Base):
    def setUp(self):
        super().setUp()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.srv = subprocess.Popen([sys.executable, "-m", "ledger", "--db", str(self.db), "serve", "--port", str(self.port)],
                                    cwd=APP, env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        self.addCleanup(self.stop)
        end = time.time() + 15
        while time.time() < end:
            if self.srv.poll() is not None:
                self.fail(f"serve exited with code {self.srv.returncode}")
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.5).close()
                return
            except OSError:
                time.sleep(0.05)
        self.fail("serve did not start listening within 15s")

    def stop(self):
        self.srv.kill()
        self.srv.wait(10)

    def http(self, method, path, body=None, ctype="application/json"):
        """Returns (status, headers, text). Redirects are not followed."""
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a):
                return None
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method=method,
                                     data=body.encode("utf-8") if body is not None else None,
                                     headers={"Content-Type": ctype} if body is not None else {})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
        try:
            with opener.open(req, timeout=15) as r:
                return r.status, r.headers, r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.headers, e.read().decode("utf-8")

    def api(self, method, path, body=None):
        status, headers, text = self.http(method, path, None if body is None else json.dumps(body, ensure_ascii=False))
        self.assertIn("application/json", headers.get("Content-Type", ""))
        return status, json.loads(text)

    NEW = {"date": "2026-01-05", "amount": "10", "category": "餐飲"}


class M5Api(Served):
    def test_create_read_update_delete(self):
        s, e = self.api("POST", "/api/entries", {**self.NEW, "note": "麵"})
        self.assertEqual((s, e["amount"], e["type"]), (201, "10.00", "expense"))
        self.assertEqual(self.api("GET", f"/api/entries/{e['id']}"), (200, e))
        self.assertEqual(self.api("PUT", f"/api/entries/{e['id']}", {"amount": "11.5"}), (200, {**e, "amount": "11.50"}))
        self.assertEqual(self.api("DELETE", f"/api/entries/{e['id']}"), (200, {"deleted": e["id"]}))
        self.assertEqual(self.api("GET", "/api/entries"), (200, []))

    def test_filters_with_encoded_text(self):
        self.api("POST", "/api/entries", self.NEW), self.api("POST", "/api/entries", {**self.NEW, "category": "a&b"})
        for c in ("餐飲", "a&b"):
            s, rows = self.api("GET", "/api/entries?month=2026-01&category=" + urllib.parse.quote(c))
            self.assertEqual((s, [r["category"] for r in rows]), (200, [c]))

    def test_errors_are_json(self):
        for body in ("{oops", "[]", '{"date":"2026-01-05"}', json.dumps({**self.NEW, "amount": "-1"})):
            s, h, t = self.http("POST", "/api/entries", body)
            self.assertEqual(s, 400, body)
            self.assertTrue(json.loads(t)["error"])
        for m, p, b in (("GET", "/api/entries/999", None), ("DELETE", "/api/entries/999", None), ("PUT", "/api/entries/999", {"note": "x"}), ("GET", "/api/nope", None)):
            s, t = self.api(m, p, b)
            self.assertEqual((s, "error" in t), (404, True), p)
        self.assertEqual(self.api("GET", "/api/entries?month=2026-99")[0], 400)

    def test_report_matches_cli(self):
        self.api("POST", "/api/entries", self.NEW)
        self.assertEqual(self.api("GET", "/api/report?month=2026-01"), (200, self.ok("report", "--month", "2026-01")))
        self.assertEqual(self.api("GET", "/api/report?month=x")[0], 400)

    def test_parallel_writes_lose_nothing(self):
        with ThreadPoolExecutor(20) as pool:
            got = list(pool.map(lambda i: self.api("POST", "/api/entries", {**self.NEW, "note": str(i)})[0], range(60)))
        self.assertEqual(got, [201] * 60)
        self.assertEqual({e["note"] for e in self.api("GET", "/api/entries")[1]}, {str(i) for i in range(60)})

    def test_cli_and_server_share_data(self):
        e = self.add(category="cli")
        self.assertEqual(self.api("GET", "/api/entries"), (200, [e]))
        # An idle connection must not block everyone else
        idle = socket.create_connection(("127.0.0.1", self.port))
        self.addCleanup(idle.close)
        self.assertEqual(self.api("GET", "/api/entries")[0], 200)


class M6Web(Served):
    def form(self, path="/entries", **kw):
        return self.http("POST", path, urllib.parse.urlencode(kw), "application/x-www-form-urlencoded")

    def test_page_has_form_and_no_external_resources(self):
        s, h, t = self.http("GET", "/")
        self.assertEqual(s, 200)
        self.assertIn("text/html", h.get("Content-Type", ""))
        self.assertRegex(t, r"""(?is)<form[^>]*action=["']?/entries["'\s>]""")
        for name in ("date", "type", "amount", "category", "note"):
            self.assertRegex(t, rf"""(?i)name=["']?{name}\b""")
        self.assertNotRegex(t, r"""(?i)(src|href)=["']?(https?:)?//""")

    def test_submit_redirects_to_that_month(self):
        s, h, _ = self.form(date="2025-11-03", type="expense", amount="77.7", category="書籍", note="小說")
        self.assertEqual(s, 303)
        self.assertTrue(h["Location"].endswith("/?month=2025-11"), h["Location"])
        page = self.http("GET", "/?month=2025-11")[2]
        for text in ("書籍", "小說", "77.70"):
            self.assertIn(text, page)
        self.assertNotIn("小說", self.http("GET", "/?month=2025-10")[2])

    def test_report_numbers_on_page(self):
        self.add(amount="1234.5"), self.add(amount="2000", category="job", type="income")
        page = self.http("GET", "/?month=2026-01")[2].replace(",", "")
        for text in ("1234.50", "2000.00", "765.50"):
            self.assertIn(text, page)

    def test_bad_input_keeps_what_was_typed(self):
        s, _, t = self.form(date="2026-01-05", type="income", amount="12x", category="保留我", note='say "hi"')
        self.assertEqual(s, 400)
        self.assertIn("保留我", t)
        self.assertIn("12x", t)
        self.assertIn('say "hi"', html.unescape(t))
        self.assertRegex(t, r"(?i)<form")
        self.assertEqual(self.ok("list"), [])

    def test_user_text_is_escaped(self):
        evil = '"><script>alert(1)</script><img src=x onerror=alert(1)>'
        self.add(category=evil, note=evil)
        for page in (self.http("GET", "/?month=2026-01")[2], self.form(date="x", amount="1", category=evil, note=evil, type="expense")[2],
                     self.http("GET", "/?month=" + urllib.parse.quote(evil))[2]):
            self.assertNotIn("<script>alert(1)", page)
            self.assertNotIn("<img src=x", page)
        self.assertIn(evil, html.unescape(self.http("GET", "/?month=2026-01")[2]))

    def test_delete_button(self):
        e = self.add(note="刪我")
        page = self.http("GET", "/?month=2026-01")[2]
        self.assertRegex(page, rf"""/entries/{e['id']}/delete""")
        s, h, _ = self.form(f"/entries/{e['id']}/delete")
        self.assertEqual((s, h["Location"].endswith("/?month=2026-01")), (303, True))
        self.assertEqual(self.ok("list"), [])
        self.assertEqual(self.form("/entries/999/delete")[0], 404)


GROUPS = {1: M1Store, 2: M2Cli, 3: M3Csv, 4: M4Report, 5: M5Api, 6: M6Web}


def grade(folder: Path) -> dict:
    global APP
    with tempfile.TemporaryDirectory(prefix="ledger-copy-", ignore_cleanup_errors=True) as tmp:
        APP = Path(tmp, "app")
        shutil.copytree(folder, APP, ignore=shutil.ignore_patterns(".git", ".venv", "venv", "node_modules", "__pycache__", "*.db", "*.db-*"))
        jobs = [(m, name, cls(name)) for m, cls in GROUPS.items() for name in unittest.TestLoader().getTestCaseNames(cls)]

        def one(job):
            m, name, case = job
            res = unittest.TestResult()
            case.run(res)
            trouble = res.failures + res.errors
            return {"milestone": m, "test": name.removeprefix("test_"), "passed": not trouble,
                    "why": trouble[0][1].strip().splitlines()[-1][:300] if trouble else ""}
        with ThreadPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
            tests = list(pool.map(one, jobs))
    return {"passed": sum(t["passed"] for t in tests), "total": len(tests), "tests": tests}


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="Grade a finished ledger project with the hidden tests.")
    ap.add_argument("folder", type=Path)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if not a.folder.is_dir():
        ap.error(f"no such folder: {a.folder}")
    r = grade(a.folder.resolve())
    if a.json:
        print(json.dumps(r, ensure_ascii=False, indent=1))
    else:
        for m, title in MILESTONES.items():
            ts = [t for t in r["tests"] if t["milestone"] == m]
            print(f"{m}. {title}: {sum(t['passed'] for t in ts)}/{len(ts)}")
            for t in ts:
                if not t["passed"]:
                    print(f"     FAIL {t['test']}: {t['why']}")
        print(f"\n總分 {r['passed']}/{r['total']}（{r['passed'] / r['total']:.0%}）")
    return 0 if r["passed"] == r["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
