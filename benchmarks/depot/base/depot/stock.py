from . import fields as f
from .engine import command
from .fields import CommandError
from .products import get_product


def level(row):
    return {"sku": row["sku"], "on_hand": row["on_hand"], "reserved": row["reserved"],
            "available": row["on_hand"] - row["reserved"]}


def move(ctx, sku, kind, qty, ref=""):
    """The only place that changes on_hand, so it always matches the movements."""
    ctx.run("INSERT INTO movements VALUES (?, ?, ?, ?, ?, ?)", ctx.next_seq("movements"), ctx.at, sku, kind, qty, ref)
    ctx.run("UPDATE products SET on_hand = on_hand + ? WHERE sku = ?", qty, sku)


@command("stock.receive", sku=f.ident, qty=f.qty)
def receive(ctx, sku, qty):
    get_product(ctx, sku)
    move(ctx, sku, "receive", qty)
    return level(get_product(ctx, sku)), sku


@command("stock.adjust", manager=True, sku=f.ident, delta=f.delta, reason=f.text)
def adjust(ctx, sku, delta, reason):
    p = get_product(ctx, sku)
    if p["on_hand"] + delta < p["reserved"]:
        raise CommandError("insufficient_stock", f"{sku} would fall below what is reserved")
    move(ctx, sku, "adjust", delta)
    return level(get_product(ctx, sku)), sku


@command("stock.get", changes=False, sku=f.ident)
def get(ctx, sku):
    return level(get_product(ctx, sku))


@command("movement.list", changes=False, sku=f.ident)
def movements(ctx, sku):
    get_product(ctx, sku)
    return [dict(r) for r in ctx.all("SELECT seq, at, kind, qty, ref FROM movements WHERE sku = ? ORDER BY seq", sku)]
