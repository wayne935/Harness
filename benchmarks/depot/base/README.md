# depot

小型倉庫訂單系統。只用 Python 3.11 以上的標準函式庫，資料存在一個 SQLite 檔案。

```
python -m depot --db 檔案 run 指令檔.jsonl
```

指令檔每行一個 JSON 指令（UTF-8），程式每行輸出一個 JSON 結果，順序相同。空白行略過。
執行測試：`python -m unittest discover -s tests`

- 所有功能都要遵守的規則：[docs/RULES.md](docs/RULES.md)
- 目前的指令：[docs/COMMANDS.md](docs/COMMANDS.md)

程式：`engine.py` 處理共同規則，`products.py`、`stock.py`、`orders.py`、`reports.py` 是各類指令，`db.py` 是資料表。
