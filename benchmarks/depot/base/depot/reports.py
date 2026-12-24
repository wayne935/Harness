from .engine import command
from .fields import show_money
from .stock import level


@command("report.stock", changes=False)
def stock(ctx):
    rows = ctx.all("SELECT * FROM products")
    rows.sort(key=lambda r: r["sku"])
    return {"rows": [level(r) for r in rows], "value": show_money(sum(r["on_hand"] * r["price"] for r in rows))}


@command("audit.list", changes=False)
def audit(ctx):
    return [dict(r) for r in ctx.all("SELECT seq, at, by, op, ref FROM audit ORDER BY seq")]
