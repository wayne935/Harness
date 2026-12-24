# 大型測試：記帳 App

用同一份規格（[SPEC.md](SPEC.md)，6 個里程碑）比較兩隊，再用 36 個隱藏測試（`grade.py`，每個里程碑 6 個）評分：

- **harness 隊：** Claude 規劃與驗收，Antigravity 執行
- **對照組：** Antigravity 單獨做，只給一次指示

工作資料夾要放在 `Harness` 資料夾**外面**，而且不要讓團隊看到 `grade.py` 或評分結果，否則隱藏測試就失去意義。

## 執行（PowerShell，在 Harness 資料夾、已啟用 venv）

```powershell
# 1. harness 隊
mkdir C:\bench\harness-1
Copy-Item benchmarks\ledger\SPEC.md C:\bench\harness-1
$env:HARNESS_MAX_SUBTASKS = "6"
harness run --goal-file benchmarks\ledger\SPEC.md --cwd C:\bench\harness-1 --verify "{python} -m unittest discover -s tests"

# 如果中途碰到用量上限，等恢復後續跑
harness resume <task_id>

# 2. 對照組
python benchmarks\ledger\solo.py C:\bench\solo-1

# 3. 評分
python benchmarks\ledger\grade.py C:\bench\harness-1
python benchmarks\ledger\grade.py C:\bench\solo-1
```

## 怎麼看結果

| 指標 | 從哪裡看 |
|---|---|
| 隱藏測試通過率（主要分數） | `grade.py` |
| 團隊自認通過，但隱藏測試沒過 | `harness show <task_id>` 對照 `grade.py` |
| Antigravity 執行次數、花費時間 | 儀表板；對照組由 `solo.py` 印出時間 |
| 你介入的次數 | 自己記錄（續跑不算） |

單次結果的運氣成分很大，兩隊最好各跑 2 次以上，每次都用新的空資料夾。
harness 會從任務中累積經驗，所以第 2 次可能受第 1 次影響；想排除這點，就在第 2 次之前換一個 `HARNESS_DB`。
