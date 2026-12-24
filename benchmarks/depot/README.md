# 進階測試：在既有系統上連續改需求

[記帳 App](../ledger/README.md) 兩隊都拿滿分，分不出高下，所以有了這一題。

團隊拿到一個可以運作的倉庫訂單系統（[base](base/README.md)，約 600 行）和它的[共同規則](base/docs/RULES.md)，再依序收到四次需求：

1. 多個倉庫
2. 批號與有效期限
3. 推翻前兩次的設計：出貨時才決定倉庫，並接受缺貨訂單
4. 退貨、歷史庫存、銷售報表（用得到升級前的歷史）

每輪結束後用隱藏測試評分，共 152 題：舊功能沒壞、新功能、共同規則（重送、試算、批次、權限…）、從原始版本升級、從上一輪升級。每題重播一串指令，任何一個答案不對就算失敗，所以一個小錯可能讓很多題一起失敗；報表另外列出「單一答案正確率」，方便分辨是小錯還是大錯。

需求檔沒有重述共同規則，只提醒仍然適用，這是刻意的：真實專案就是這樣。

## 執行（PowerShell，在 Harness 資料夾、已啟用 venv）

```powershell
# 先讓 Antigravity 單獨做，確認這題夠難
python benchmarks\depot\run.py solo C:\bench\depot-solo

# 沒有接近滿分，才值得跑 harness 隊
python benchmarks\depot\run.py harness C:\bench\depot-harness

# 比較
python benchmarks\depot\run.py report C:\bench\depot-solo C:\bench\depot-harness
```

資料夾不用先建立。中途停止時，再執行一次同樣的指令就會繼續。各輪的程式與分數存在旁邊的 `…-results` 資料夾，失敗的原因在裡面的 `state.json`。

第一輪做壞的地方會影響後面幾輪，這也是刻意的：兩隊條件相同，而且越早發現錯誤越有利。

請不要讓團隊看到 `grade.py`、`hidden.json.gz` 或分數。
