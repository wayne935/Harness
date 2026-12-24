import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import depot.__main__  # noqa: E402,F401  (registers the commands)
from depot.db import connect  # noqa: E402
from depot.engine import execute  # noqa: E402

T = "2026-01-01T09:00:00"


class DepotTest(unittest.TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)

    def do(self, op, by="admin", at=T, **args):
        return execute(self.db, {"op": op, "at": at, "by": by, **args})

    def ok(self, op, **args):
        r = self.do(op, **args)
        self.assertTrue(r["ok"], r)
        return r["result"]

    def fails(self, code, op, **args):
        r = self.do(op, **args)
        self.assertEqual(r.get("error", {}).get("code"), code, r)

    def tea(self, qty=10):
        self.ok("product.add", sku="TEA", name="茶", price="50")
        self.ok("stock.receive", sku="TEA", qty=qty)

    def test_order_life(self):
        self.tea()
        o = self.ok("order.create", order="A1", customer=" 王小明 ", lines=[{"sku": "TEA", "qty": 4}])
        self.assertEqual((o["customer"], o["status"], o["total"]), ("王小明", "open", "200.00"))
        self.assertEqual(self.ok("stock.get", sku="TEA"), {"sku": "TEA", "on_hand": 10, "reserved": 4, "available": 6})
        self.assertEqual(self.ok("order.ship", order="A1")["status"], "shipped")
        self.assertEqual(self.ok("stock.get", sku="TEA"), {"sku": "TEA", "on_hand": 6, "reserved": 0, "available": 6})
        self.assertEqual([m["qty"] for m in self.ok("movement.list", sku="TEA")], [10, -4])
        self.fails("bad_state", "order.cancel", order="A1")

    def test_not_enough_stock(self):
        self.tea(3)
        self.fails("insufficient_stock", "order.create", order="A1", customer="x", lines=[{"sku": "TEA", "qty": 4}])
        self.fails("not_found", "order.get", order="A1")

    def test_price_change_keeps_old_orders(self):
        self.tea()
        self.ok("order.create", order="A1", customer="x", lines=[{"sku": "TEA", "qty": 1}])
        self.ok("product.price", sku="TEA", price="60")
        self.assertEqual(self.ok("order.get", order="A1")["total"], "50.00")
        self.assertEqual(self.ok("report.stock")["value"], "600.00")

    def test_key_and_dry_run(self):
        self.tea()
        self.assertEqual(self.ok("stock.receive", sku="TEA", qty=5, dry_run=True)["on_hand"], 15)
        first = self.ok("stock.receive", sku="TEA", qty=5, key="k")
        self.assertEqual(self.ok("stock.receive", sku="TEA", qty=5, key="k"), first)
        self.fails("key_conflict", "stock.receive", sku="TEA", qty=6, key="k")
        self.assertEqual(self.ok("stock.get", sku="TEA")["on_hand"], 15)
        self.assertEqual([a["seq"] for a in self.ok("audit.list")], [1, 2, 3])

    def test_roles_and_time(self):
        self.tea()
        self.ok("user.add", user="amy", role="clerk")
        self.fails("forbidden", "stock.adjust", by="amy", sku="TEA", delta=1, reason="x")
        self.fails("forbidden", "stock.get", by="nobody", sku="TEA")
        self.fails("time_conflict", "stock.receive", at="2025-12-31T00:00:00", sku="TEA", qty=1)

    def test_batch_is_all_or_nothing(self):
        self.tea()
        r = self.do("batch", commands=[{"op": "stock.receive", "sku": "TEA", "qty": 1}, {"op": "order.get", "order": "Z"}])
        self.assertEqual((r["error"]["code"], r["error"]["index"]), ("not_found", 1))
        self.assertEqual(self.ok("stock.get", sku="TEA")["on_hand"], 10)
        r = self.ok("batch", commands=[{"op": "stock.receive", "sku": "TEA", "qty": 1}, {"op": "stock.get", "sku": "TEA"}])
        self.assertEqual(r["results"][1]["on_hand"], 11)

    def test_invalid_input(self):
        self.tea()
        for bad in (True, 0, -1, "1", 1.0, None):
            self.fails("invalid", "stock.receive", sku="TEA", qty=bad)
        self.fails("invalid", "stock.receive", sku="TEA", qty=1, extra=1)
        self.fails("unknown_op", "stock.burn")
        self.assertEqual(execute(self.db, None)["error"]["code"], "invalid")


if __name__ == "__main__":
    unittest.main()
