"use strict";
// Traditional Chinese for the dashboard, keyed by the English text in app.js and index.html.
// tests/test_dashboard_text.py fails if an English text has no entry here.
const ZH = {
  // frame
  "New task": "新任務", "Lessons": "經驗", "Scorecard": "成績單", "Navigation": "導覽", "Task overview": "任務概覽",
  "Close sidebar": "收起側邊欄", "Close sidebar (Ctrl+B)": "收起側邊欄（Ctrl+B）", "Open sidebar": "展開側邊欄", "Open sidebar (Ctrl+B)": "展開側邊欄（Ctrl+B）",
  "Tasks you start show up here.": "你開始的任務會出現在這裡。", "Today": "今天", "Yesterday": "昨天", "Earlier": "更早",
  "{model}, {effort} effort": "{model}，思考強度 {effort}", "set up": "已設定", "not connected": "未連接", "Log: {path}": "紀錄檔：{path}", "Learning is off": "學習功能已關閉",
  "Can't reach the harness. This page reconnects by itself once you start it again with:": "連不上 harness。重新啟動後，這個頁面會自動恢復連線，啟動指令：",
  "Can't reach the harness. Is 'harness serve' still running?": "連不上 harness。請確認 harness serve 還在執行。",
  "Practice: {id}": "練習：{id}", "Harness": "Harness", "Claude": "Claude", "Antigravity": "Antigravity",
  "{s}s": "{s} 秒", "{m}m {s}s": "{m} 分 {s} 秒", "{h}h {m}m": "{h} 小時 {m} 分",
  "Succeeded": "成功", "Failed": "失敗", "Running": "執行中", "Paused": "已暫停", "Needs your answer": "等你回答", "Passed": "通過",

  // new task
  "What should the team work on?": "想讓團隊做什麼？", "Task": "任務", "Describe the result you want": "描述你想要的成果",
  "Folder": "資料夾", "Verify": "驗證", "Verify with": "驗證指令", "The folder the team works in": "團隊工作的資料夾",
  "A command that must exit 0 for the task to pass": "這個指令必須成功（結束代碼 0），任務才算通過",
  "Ask me first": "先問我", "If something important is unclear, Claude asks up to 3 questions before it starts. When off, it goes with its own suggestions.": "有重要的地方不清楚時，Claude 會先問最多 3 個問題再開始。關掉的話，就直接照 Claude 的建議做。",
  "Mock executor": "模擬執行", "Use a stand-in for Antigravity that changes nothing": "用替身代替 Antigravity，不會改動任何東西",
  "Start task": "開始任務", "Start task (Enter)": "開始任務（Enter）",
  "Antigravity isn't connected, so tasks run with a stand-in that changes nothing. To connect it, set this in harness.toml and restart:": "Antigravity 還沒連接，所以任務會用替身執行，不會改動任何東西。要連接的話，請在 harness.toml 設定下面這項，然後重新啟動：",
  "The verify command needs a folder to run in. Choose one first.": "驗證指令需要在資料夾裡執行，請先選擇資料夾。",

  // what happened in a task
  "You answered": "你的回答", "Went with the suggested answers": "照建議的答案進行",
  "Resumed": "繼續執行", "Planned {n} step": "規劃了 {n} 個步驟", "Planned {n} steps": "規劃了 {n} 個步驟", "Planned the work": "規劃好做法",
  "Steps:": "步驟：", "Instructions for Antigravity:": "給 Antigravity 的指示：", "Done when:": "完成條件：",
  "Sent to Antigravity": "交給 Antigravity", "Sent to Antigravity again": "再次交給 Antigravity", "Sent back to Antigravity": "退回給 Antigravity 修正",
  "Antigravity replied": "Antigravity 回覆", "Antigravity hit an error": "Antigravity 發生錯誤",
  "{n} file changed": "改了 {n} 個檔案", "{n} files changed": "改了 {n} 個檔案", "No files changed": "沒有改動檔案",
  "Automatic checks passed": "自動檢查通過", "Automatic checks found a problem": "自動檢查發現問題",
  "{n} check": "{n} 項檢查", "{n} checks": "{n} 項檢查", "{n} changed file": "{n} 個改過的檔案", "{n} changed files": "{n} 個改過的檔案", "Changed files:": "改過的檔案：",
  "Verify command passed": "驗證指令通過", "Verify command failed": "驗證指令失敗", "Verify command timed out": "驗證指令逾時",
  "Accepted": "驗收通過", "Not there yet": "還沒達標", "So far:": "目前成果：",
  "Put the results together": "整合結果", "Put the results together, with gaps": "整合結果，但仍有缺口",
  "Carried on after a problem": "遇到問題後繼續", "Changed the plan": "調整計畫", "Gave up on this part": "放棄這個部分",
  "New steps:": "新的步驟：", "Because:": "原因：", "Final checks found problems, repairing": "最後檢查發現問題，正在修復",
  "Claude didn't answer, trying again": "Claude 沒有回應，重試中", "Error": "錯誤", "Recalled {n} lesson": "想起 {n} 條經驗", "Recalled {n} lessons": "想起 {n} 條經驗",
  "Graded: pass": "評分：通過", "Graded: fail": "評分：未通過", "Agrees with the team's own check.": "和團隊自己的判斷一致。",
  "The team thought it failed, but it passed.": "團隊以為失敗，其實通過了。", "The team thought it passed, but it failed.": "團隊以為通過，其實失敗了。",
  "Looked back on the task": "回顧這次任務", "Went well:": "做得好的地方：", "Went wrong:": "出錯的地方：",
  "Updated the lessons": "更新了經驗", "No lessons changed": "經驗沒有變動", "Not applied:": "沒有套用：", "Retired lessons that weren't helping": "停用沒有幫助的經驗",
  "{n} added": "新增 {n} 條", "{n} reinforced": "強化 {n} 條", "{n} revised": "修改 {n} 條", "{n} retired": "已停用 {n} 條",
  "{n} turned into a check": "{n} 條變成自動檢查", "{n} no longer a check": "{n} 條取消自動檢查",

  // who has the work now
  "Claude is planning": "Claude 正在規劃", "Claude is planning the first step": "Claude 正在規劃第一步", "Handing over to Antigravity": "正在交給 Antigravity",
  "Antigravity is working": "Antigravity 正在執行", "Antigravity is fixing it": "Antigravity 正在修正", "Trying Antigravity again": "正在重試 Antigravity",
  "Claude is checking the work": "Claude 正在驗收", "Sending the problem back": "正在把問題退回", "Sending the feedback back": "正在把意見退回",
  "Claude is moving to the next part": "Claude 正在準備下一部分", "Claude didn't answer, trying again shortly": "Claude 沒有回應，稍後重試",
  "Finishing up": "正在收尾", "Repairing what the final checks found": "正在修復最後檢查發現的問題", "Claude is noting what the team learned": "Claude 正在記下這次學到的事",
  "Nothing new for over half an hour. If the window running this task was closed, take it over with:": "超過半小時沒有新進展。如果執行這個任務的視窗已經關掉，可以用這個指令接手：",
  "Stop": "停止", "Stop now. Finished steps are kept, and you can resume later.": "立刻停止。做完的步驟會保留，之後可以繼續。",

  // the task page
  "Show all": "顯示全部", "Show less": "收起", "Doing it in one step": "一個步驟完成", "{n} runs": "執行 {n} 次",
  "Finished steps are kept.": "做完的步驟都保留著。", "Resume": "繼續",
  "One question before the work starts": "開始前想先確認一件事", "{n} questions before the work starts": "開始前想先確認 {n} 件事",
  "Something else": "其他答案", "Suggested": "建議", "Start with these answers": "照這些答案開始", "Go with the suggestions": "照建議做", "Work starts after you answer.": "你回答後就會開始。",
  "The goal was not met": "目標沒有達成", "Done.": "完成。", "No result was recorded.": "沒有留下結果。",
  "Copy": "複製", "Copied": "已複製", "Couldn't copy": "無法複製", "New task in this folder": "在這個資料夾開新任務", "Took {time}": "花了 {time}",
  "Plan": "計畫", "Claude is still planning.": "Claude 還在規劃。", "Files changed": "改過的檔案", "None so far.": "目前沒有。",
  "new": "新增", "edited": "修改", "deleted": "刪除", "and {n} more": "還有 {n} 個",
  "Details": "詳細資料", "Status": "狀態", "Started": "開始", "Time": "時間", "Executor": "執行者", "Mock": "模擬", "Task id": "任務編號",
  "This task isn't in the log of the harness you are running. Pick another one from the sidebar.": "目前執行的 harness 紀錄裡沒有這個任務，請從側邊欄選別的。",

  // lessons
  "After each task Claude looks back at what happened and keeps what is worth remembering. Lessons that fit are used when planning the next task.": "每次任務結束後，Claude 會回顧過程，留下值得記住的事。規劃下一個任務時，會用上相關的經驗。",
  "No lessons yet. The first ones appear after a task finishes.": "還沒有經驗。完成第一個任務後就會出現。",
  "When: {what}": "適用：{what}", "Not used yet": "還沒用過",
  "Used in {n} task, {wins} succeeded": "用在 {n} 個任務，{wins} 個成功", "Used in {n} tasks, {wins} succeeded": "用在 {n} 個任務，{wins} 個成功",
  "confirmed {n} time": "確認過 {n} 次", "confirmed {n} times": "確認過 {n} 次",
  "enforced by a check that caught {n} problem": "由自動檢查把關，抓到 {n} 個問題", "enforced by a check that caught {n} problems": "由自動檢查把關，抓到 {n} 個問題",
  "Retire": "停用", "Restore": "恢復", "History": "歷史紀錄", "open task": "查看任務",
  "Added": "新增", "Reinforced": "強化", "Revised": "修改", "Retired": "停用", "Restored": "恢復", "Used": "使用",
  "Automatic checks": "自動檢查",
  "Lessons turned into rules the harness checks by itself after every Antigravity run. Claude creates one when a written lesson wasn't enough to stop a mistake.": "從經驗變成的規則，每次 Antigravity 執行後 harness 會自動檢查。文字經驗擋不住同樣的錯誤時，Claude 就會建立一條。",
  "No checks yet. You can add one with:": "還沒有自動檢查。可以用這個指令新增：",
  "Forbids": "禁止", "in": "出現在", "Requires": "必須有", "mentioning {words}": "內容提到 {words}", "matching": "內容符合",
  "when: {what}": "適用：{what}", "only in {folder}": "只在 {folder}",
  "Ran {n} time": "執行 {n} 次", "Ran {n} times": "執行 {n} 次", "caught {n} problem": "抓到 {n} 個問題", "caught {n} problems": "抓到 {n} 個問題",
  "created by Claude": "由 Claude 建立", "added by hand": "手動新增",

  // scorecard
  "A practice round gives the team the same tasks in fresh folders and grades them on the outcome. Run one now and then to see whether the lessons help.": "每回合練習會讓團隊在全新的資料夾裡做同一組題目，並依結果評分。偶爾跑一次，就能看出經驗有沒有幫助。",
  "Run practice round": "開始練習", "Round running": "練習進行中", "{done} of {n} tasks graded": "已評分 {done} / {n} 題",
  "{n} task per round": "每回合 {n} 題", "{n} tasks per round": "每回合 {n} 題", "Stop this round. Tasks already graded are kept.": "停止這個回合。已經評分的題目會保留。",
  "Results appear here as each task is graded.": "每題評分後，結果會出現在這裡。", "No practice rounds yet.": "還沒有練習紀錄。",
  "passed in the latest round": "最近一回合的通過率", "Antigravity runs per task": "每題 Antigravity 執行次數", "wrongly thought they had passed": "題誤以為自己通過",
  "lessons known at the start": "條經驗（開始時）", "up {n}": "上升 {n}", "down {n}": "下降 {n}", " points": " 個百分點",
  "Pass rate by round": "各回合通過率", "Round {n}": "第 {n} 回合", "Results by task": "各題結果",
  "The number is how many Antigravity runs it took. Click a result to open that task.": "數字是 Antigravity 執行的次數。點結果可以打開那個任務。",
};

// Messages written by the harness: [what to find, what to show]. {1} is the first captured group.
const ZH_SERVER = [
  [/^AGY_BRIDGE_COMMAND is not set.*$/, "Antigravity 還沒連接。請勾選「模擬執行」，或在 harness.toml 設定 agy_bridge_command 後重新啟動。"],
  [/^Working directory does not exist: (.*)$/, "找不到這個資料夾：{1}"],
  [/^A verify command needs a working folder to run in$/, "驗證指令需要在資料夾裡執行，請先選擇資料夾。"],
  [/^A practice round is already running$/, "已經有一回合練習正在進行"],
  [/^The task's working folder is gone: (.*)$/, "任務的資料夾已經不在了：{1}"],
  [/^This task isn't waiting for answers.*$/, "這個任務沒有在等你回答，可能已經開始了。"],
  [/^Only a paused task can be resumed; this one is .*$/, "只有暫停的任務可以繼續。"],
  [/^This task is not running$/, "這個任務沒有在執行。"],
  [/^This task belongs to a practice round.*$/, "這個任務屬於練習回合，請到成績單停止整個回合。"],
  [/^This task runs in another window.*$/, "這個任務在另一個視窗執行，請在那個視窗按 Ctrl+C 停止。"],
  [/^No practice round is running$/, "目前沒有進行中的練習。"],
  [/^stopped by hand or by the dashboard closing$/, "由你手動停止，或是 harness 被關閉。"],
  [/^the window or computer running it was closed$/, "執行它的視窗或電腦被關閉了。"],
  [/^by hand on the dashboard$|^by hand$|^added by hand$/, "手動操作"],
];
