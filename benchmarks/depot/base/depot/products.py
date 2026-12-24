from . import fields as f
from .engine import command
from .fields import CommandError


def get_product(ctx, sku):
    row = ctx.one("SELECT * FROM products WHERE sku = ?", sku)
    if not row:
        raise CommandError("not_found", f"no product {sku}")
    return row


def show(row):
    return {"sku": row["sku"], "name": row["name"], "price": f.show_money(row["price"])}


@command("user.add", manager=True, user=f.ident, role=f.role)
def user_add(ctx, user, role):
    if ctx.one("SELECT 1 FROM users WHERE name = ?", user):
        raise CommandError("duplicate", f"user {user} exists")
    ctx.run("INSERT INTO users VALUES (?, ?)", user, role)
    return {"user": user, "role": role}, user


@command("product.add", sku=f.ident, name=f.text, price=f.money)
def product_add(ctx, sku, name, price):
    if ctx.one("SELECT 1 FROM products WHERE sku = ?", sku):
        raise CommandError("duplicate", f"product {sku} exists")
    ctx.run("INSERT INTO products (sku, name, price) VALUES (?, ?, ?)", sku, name, price)
    return show(get_product(ctx, sku)), sku


@command("product.price", manager=True, sku=f.ident, price=f.money)
def product_price(ctx, sku, price):
    get_product(ctx, sku)
    ctx.run("UPDATE products SET price = ? WHERE sku = ?", price, sku)
    return show(get_product(ctx, sku)), sku
