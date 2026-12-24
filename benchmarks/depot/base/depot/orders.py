from . import fields as f
from .engine import command
from .fields import CommandError
from .products import get_product
from .stock import move


def get_order(ctx, order):
    row = ctx.one("SELECT * FROM orders WHERE id = ?", order)
    if not row:
        raise CommandError("not_found", f"no order {order}")
    return row


def get_lines(ctx, order):
    return ctx.all("SELECT * FROM order_lines WHERE order_id = ? ORDER BY pos", order)


def show(ctx, order):
    row, lines = get_order(ctx, order), get_lines(ctx, order)
    return {
        "order": row["id"], "customer": row["customer"], "status": row["status"], "created_at": row["created_at"],
        "lines": [{"sku": x["sku"], "qty": x["qty"], "price": f.show_money(x["price"]),
                   "total": f.show_money(x["qty"] * x["price"])} for x in lines],
        "total": f.show_money(sum(x["qty"] * x["price"] for x in lines)),
    }


def reserve(ctx, sku, qty):
    ctx.run("UPDATE products SET reserved = reserved + ? WHERE sku = ?", qty, sku)


def need_open(row):
    if row["status"] != "open":
        raise CommandError("bad_state", f"order {row['id']} is {row['status']}")


@command("order.create", order=f.ident, customer=f.text, lines=f.lines)
def create(ctx, order, customer, lines):
    if ctx.one("SELECT 1 FROM orders WHERE id = ?", order):
        raise CommandError("duplicate", f"order {order} exists")
    products = [get_product(ctx, sku) for sku, _ in lines]
    for p, (sku, qty) in zip(products, lines):
        if p["on_hand"] - p["reserved"] < qty:
            raise CommandError("insufficient_stock", f"not enough {sku}")
    ctx.run("INSERT INTO orders (id, customer, status, created_at) VALUES (?, ?, 'open', ?)", order, customer, ctx.at)
    for pos, (p, (sku, qty)) in enumerate(zip(products, lines)):
        ctx.run("INSERT INTO order_lines VALUES (?, ?, ?, ?, ?)", order, pos, sku, qty, p["price"])
        reserve(ctx, sku, qty)
    return show(ctx, order), order


@command("order.ship", order=f.ident)
def ship(ctx, order):
    need_open(get_order(ctx, order))
    for line in get_lines(ctx, order):
        reserve(ctx, line["sku"], -line["qty"])
        move(ctx, line["sku"], "ship", -line["qty"], order)
    ctx.run("UPDATE orders SET status = 'shipped' WHERE id = ?", order)
    return show(ctx, order), order


@command("order.cancel", order=f.ident)
def cancel(ctx, order):
    need_open(get_order(ctx, order))
    for line in get_lines(ctx, order):
        reserve(ctx, line["sku"], -line["qty"])
    ctx.run("UPDATE orders SET status = 'cancelled' WHERE id = ?", order)
    return show(ctx, order), order


@command("order.get", changes=False, order=f.ident)
def get(ctx, order):
    return show(ctx, order)
