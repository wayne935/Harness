# 記帳 App 規格（ledger）

做一個在本機執行的記帳程式。只能用 Python 3.11 以上的標準函式庫，不可安裝任何套件。
程式放在工作資料夾裡名為 `ledger` 的 Python 套件，並且要在 Windows、macOS、Linux 都能執行。

請自己寫測試，放在 `tests/`，用 `python -m unittest discover -s tests` 執行時必須全部通過。

## 共同規則

一筆紀錄（entry）對外一律是這個格式：

```json
{"id": 1, "date": "2026-01-31", "type": "expense", "amount": "120.50", "category": "餐飲", "note": "午餐"}
```

- `date`：真實存在的日期，格式固定為 `YYYY-MM-DD`（月、日要補零）。
- `type`：`expense` 或 `income`，預設 `expense`。
- `amount`：大於 0，最多兩位小數。輸入可以是字串或整數；輸出一律是剛好兩位小數的字串。加總必須完全精確，不能有浮點誤差。
- `category`：必填，去掉前後空白後不可為空。
- `note`：可省略，預設為空字串。
- 任何不合規定的輸入都要被拒絕，而且不能改到已存的資料。
- 月份參數一律是 `YYYY-MM`。

## 里程碑 1：資料層

`ledger/store.py` 提供 `Ledger(path)`，資料存在該路徑的 SQLite 檔案，關閉程式後仍在。

- `add(date, amount, category, note="", type="expense")` 回傳新的 id（整數）
- `get(id)` 回傳一筆紀錄（dict，格式如上）
- `list(month=None, category=None, type=None)` 回傳紀錄清單；條件可以同時使用；依日期、再依 id 由小到大排序
- `update(id, **fields)` 只改有給的欄位，回傳改完的紀錄
- `delete(id)`
- `close()`

輸入不合規定時丟出 `ValueError`；id 不存在時丟出 `KeyError`。已刪除的 id 不可重複使用。

## 里程碑 2：命令列

`python -m ledger --db 檔案路徑 <指令>`

- `add --date D --amount A --category C [--note N] [--type T]`
- `list [--month M] [--category C] [--type T]`
- `update ID [--date D] [--amount A] [--category C] [--note N] [--type T]`
- `delete ID`

每個指令都可以加 `--json`（放在指令後面），這時標準輸出只有一份 JSON：`add` 和 `update` 輸出該筆紀錄，`list` 輸出陣列，`delete` 輸出 `{"deleted": ID}`。
不加 `--json` 時輸出給人看的文字，格式自訂。

成功時結束代碼是 0。輸入錯誤或 id 不存在時結束代碼是 2，錯誤訊息寫到標準錯誤，不可出現 traceback。
標準輸出與標準錯誤一律用 UTF-8，中文不可變成亂碼。

## 里程碑 3：CSV 匯入與匯出

- `import 檔案 [--json]`：第一列是欄位名稱 `date,type,amount,category,note`，順序不固定，`type` 和 `note` 欄可以省略。檔案是 UTF-8，可能有 BOM。
- 不合規定的列要跳過並回報，其他列照常匯入。完全空白的列直接忽略。
- 重複匯入：同一個檔案匯入兩次，第二次不可新增任何紀錄。但同一個檔案裡有兩列完全相同時，兩列都是真的（同一天買了兩杯一樣的咖啡），第一次匯入時都要新增。也就是說，以五個欄位都相同來比對，匯入後該內容的筆數是「原有筆數」和「檔案中筆數」的較大者。
- JSON 輸出：`{"imported": 3, "duplicates": 1, "errors": [{"line": 5, "error": "說明"}]}`。`line` 是該列在檔案中的行號，標題列是第 1 行。
- 缺少必要欄位或檔案不存在時，結束代碼 2，不匯入任何東西。
- `export 檔案`：把全部紀錄寫成同樣格式的 CSV（UTF-8）。匯出後再匯入到空的資料庫，內容必須完全相同，包含備註裡的逗號、引號與換行。

## 里程碑 4：月報表與預算

- `budget CATEGORY AMOUNT [--json]`：設定某分類每個月的支出預算，再設一次就覆蓋。JSON 輸出 `{"category": "餐飲", "amount": "3000.00"}`。
- `report --month M [--json]`，JSON 輸出：

```json
{
  "month": "2026-01",
  "income": "50000.00",
  "expense": "4000.00",
  "balance": "46000.00",
  "by_category": [
    {"category": "餐飲", "amount": "3200.00", "percent": 80.0, "budget": "3000.00", "over_budget": true},
    {"category": "交通", "amount": "800.00", "percent": 20.0, "budget": null, "over_budget": false}
  ]
}
```

`by_category` 只算支出，依金額由大到小排序，金額相同時依分類名稱排序。`percent` 是占當月總支出的百分比，四捨五入到小數一位。
支出剛好等於預算不算超支。沒有資料的月份，金額都是 `"0.00"`，`by_category` 是空陣列。`balance` 可以是負數。

## 里程碑 5：HTTP API

`serve [--port P]` 啟動伺服器，只聽 `127.0.0.1`，預設 port 8000，使用同一個資料庫檔案。

- `GET /api/entries?month=&category=&type=`：200，陣列
- `POST /api/entries`（JSON）：201，新的紀錄
- `GET /api/entries/ID`：200
- `PUT /api/entries/ID`（JSON，只改有給的欄位）：200，改完的紀錄
- `DELETE /api/entries/ID`：200，`{"deleted": ID}`
- `GET /api/report?month=M`：200，和命令列的報表相同

輸入不合規定（包含壞掉的 JSON）回 400，找不到回 404，錯誤內容是 `{"error": "說明"}`。回應的 `Content-Type` 是 `application/json`。
要能同時處理多個請求，不可遺失資料。伺服器執行中時，命令列新增的紀錄也要立刻看得到。

## 里程碑 6：網頁

由同一個伺服器提供。頁面內容由伺服器直接產生，關掉 JavaScript 也能用，不可載入外部網站的資源。

- `GET /?month=M`：顯示該月的紀錄與月報表（收入、支出、結餘、各分類，超支要標示）。沒給月份時顯示目前月份。
- 頁面有一個 `method="post" action="/entries"` 的表單，欄位名稱是 `date`、`type`、`amount`、`category`、`note`。
- `POST /entries`（一般表單格式）：新增後用 303 轉到 `/?month=該筆的月份`。輸入錯誤時回 400，仍顯示有表單的頁面，並保留使用者填過的內容和錯誤說明。
- 每筆紀錄有刪除按鈕，送出到 `POST /entries/ID/delete`，完成後用 303 轉回該月份；找不到該筆時回 404。
- 使用者輸入的任何文字都要安全顯示，不能變成 HTML 或程式執行。
