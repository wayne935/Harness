# 指令

「經理」表示只有角色是 `manager` 的使用者可以用。其他指令所有已登記的使用者都能用。
新資料庫已經有一個使用者 `admin`，角色是 `manager`。

## 使用者與商品

| 指令 | 欄位 | 說明 | 稽核 `ref` |
|---|---|---|---|
| `user.add`（經理） | `user`（編號格式）、`role`（`clerk` 或 `manager`） | 結果 `{"user", "role"}` | user |
| `product.add` | `sku`、`name`、`price` | 結果 `{"sku", "name", "price"}` | sku |
| `product.price`（經理） | `sku`、`price` | 改售價。已建立的訂單不受影響。結果同上 | sku |

## 庫存

| 指令 | 欄位 | 說明 | 稽核 `ref` |
|---|---|---|---|
| `stock.receive` | `sku`、`qty` | 進貨。結果同 `stock.get` | sku |
| `stock.adjust`（經理） | `sku`、`delta`（不是 0 的整數，絕對值不超過 1000000）、`reason` | 盤點調整。在手數量不可低於已保留數量，否則 `insufficient_stock`。結果同 `stock.get` | sku |
| `stock.get`（查詢） | `sku` | `{"sku", "on_hand", "reserved", "available"}` | |
| `movement.list`（查詢） | `sku` | 該商品的異動，依 `seq`：`[{"seq", "at", "kind", "qty", "ref"}]` | |

`on_hand` 是在手數量，`reserved` 是已被訂單保留的數量，`available` 是兩者的差。
異動的 `kind` 有 `receive`、`adjust`、`ship`；增加是正數，減少是負數。`ref` 在出貨時是訂單編號，其他是空字串。

## 訂單

| 指令 | 欄位 | 說明 | 稽核 `ref` |
|---|---|---|---|
| `order.create` | `order`、`customer`、`lines`（至少一行，每行 `{"sku", "qty"}`，`sku` 不可重複） | 建立訂單並保留庫存，任何一行不夠就 `insufficient_stock` | order |
| `order.ship` | `order` | 全部出貨。狀態必須是 `open`，否則 `bad_state`。依訂單明細順序留下異動 | order |
| `order.cancel` | `order` | 取消並釋放保留。狀態必須是 `open`，否則 `bad_state` | order |
| `order.get`（查詢） | `order` | | |

結果都是整張訂單：

```json
{"order": "A1", "customer": "王小明", "status": "open", "created_at": "2026-01-01T09:00:00",
 "lines": [{"sku": "TEA", "qty": 2, "price": "50.00", "total": "100.00"}], "total": "100.00"}
```

`status` 是 `open`、`shipped` 或 `cancelled`。`lines` 維持建立時的順序，`price` 是建立當時的售價。

## 報表

| 指令 | 欄位 | 說明 |
|---|---|---|
| `report.stock`（查詢） | | `{"rows": [...], "value": "金額"}`。每個商品一列（包含數量是 0 的），內容是 `sku`、`on_hand`、`reserved`、`available`，依 `sku` 排序。`value` 是在手數量乘以目前售價的總和 |
| `audit.list`（查詢） | | `[{"seq", "at", "by", "op", "ref"}]`，依 `seq` |

`sku` 排序一律依字元編碼（Python 的預設字串排序）。
