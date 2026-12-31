"""Before a task counts as done, somebody who didn't do the work uses the result."""

import asyncio
import json
import struct
import zlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from harness import tryout
from harness.executor import ExecResult
from harness.learning import build_trace
from harness.loop import ExecutorUnavailable
from harness.mcp_server import summarize_task
from harness.orchestrator import ClaudeCodeOrchestrator, UseCheck
from harness.server import create_app
from test_direct import World
from test_windows_and_subscription import fake_settings


def png(w=40, h=30) -> bytes:
    part = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))  # noqa: E731
    return (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + part(b"IDAT", zlib.compress(b"".join(b"\0" + b"\x20\x80\xc0" * w for _ in range(h)))) + part(b"IEND", b""))


GOOD = {"worked": True, "steps": [{"did": "opened it", "saw": "a list", "evidence": ["a.png", "out.txt"]}], "problems": [], "not_tried": ["printing"]}
BAD = {"worked": False, "steps": [{"did": "clicked Save", "saw": "nothing", "evidence": ["a.png"]}],
       "problems": [{"what": "Save does nothing", "repeat": "click Save"}], "not_tried": []}
EMPTY = {"worked": True, "steps": [{"did": "looked at the code", "saw": "fine", "evidence": ["nope.png"]}]}


class Tried(World):
    """Runs meant for the tester take the next of `reports`; the others do the work."""

    def __init__(self, tmp_path, runs, reports, verdicts=(), **kw):
        super().__init__(tmp_path, runs, **kw)
        self.reports, self.verdicts, self.judged, self.sent = list(reports), list(verdicts), [], []
        work = self.agy._go

        async def go(kind, prompt):
            if not ("acceptance tester" in prompt or "enough to go by" in prompt):
                return await work(kind, prompt)
            self.sent.append((kind, prompt))
            r = self.reports.pop(0)
            if isinstance(r, ExecResult):
                return r
            if callable(r):
                r = r(self.ws)
            folder = self.ws / tryout.FOLDER
            (folder / "a.png").write_bytes(png())
            (folder / "out.txt").write_text("3 rows ✓", encoding="utf-8")
            (folder / tryout.REPORT).write_text(json.dumps(r), encoding="utf-8")
            return ExecResult("tried", session_id="t1")

        async def judge_use(goal, report, images, altered):
            self.judged.append((report, [p.name for p in images], altered))
            v = self.verdicts.pop(0) if self.verdicts else "works"
            if isinstance(v, Exception):
                raise v
            return UseCheck(outcome=v, summary="seen", problems="" if v == "works" else "the button is dead")

        self.agy._go, self.claude.judge_use = go, judge_use

    def kept(self):
        t = self.last("tryout")
        return sorted(p.name for p in (tryout.place(self.store, self.id) / t["folder"]).iterdir())


def test_a_small_task_is_tried_out_without_claude(tmp_path):
    w = Tried(tmp_path, [{"app.py": "right"}], [GOOD])
    assert w.run().passed
    t = w.last("tryout")
    assert (t["outcome"], t["by"], t["not_tried"]) == ("works", "tester", ["printing"])
    assert t["steps"][0]["evidence"] == ["01.png", "02.txt"] == w.kept()
    assert w.sent[0][0] == "run" and "fix app.py" in w.sent[0][1] and "- app.py" in w.sent[0][1]  # a new session
    assert not (w.ws / ".harness").exists()
    assert "claude" not in w.usage and w.usage["antigravity"]["by"] == {"work": 1, "tryout": 1}


def test_problems_go_back_and_the_fix_is_tried_again(tmp_path):
    w = Tried(tmp_path, [{"app.py": "right"}, {"extra.py": "x"}], [BAD, GOOD])
    assert w.run().passed
    fix = w.agy.calls[1][1]
    assert "Save does nothing" in fix and "click Save" in fix
    outcomes = [(e["payload"]["outcome"], e["payload"]["by"]) for e in w.store.events(w.id) if e["phase"] == "tryout"]
    assert outcomes == [("problems", "tester"), ("works", "claude")]  # Claude has a part in it by now
    assert "USED THE RESULT LIKE ITS USER WOULD: problems" in build_trace(w.store, w.id)


def test_problems_that_stay_fail_the_task(tmp_path):
    w = Tried(tmp_path, [{"app.py": "right"}, {"b.py": "1"}, {"b.py": "2"}], [BAD, BAD, BAD], verdicts=["problems"] * 2)
    res = w.run()
    assert not res.passed and "the button is dead" in res.result and w.phases().count("repair") == 2


def test_claude_looks_at_the_pictures_whatever_the_tester_says(tmp_path):
    w = Tried(tmp_path, [{"app.py": "right"}, {"b.py": "1"}], [GOOD, GOOD], verdicts=["problems", "works"])
    assert w.run(who="team").passed
    report, images, altered = w.judged[0]
    assert images == ["01.png"] and "3 rows ✓" in report and "NOT TRIED: printing" in report and altered == []
    assert "the button is dead" in w.last("repair")["problem"]
    assert w.usage["claude"]["by"]["judge_use"] == 2


def test_split_tasks_are_tried_once_at_the_end(tmp_path):
    w = Tried(tmp_path, [{"a.py": "1"}, {"app.py": "right"}], [GOOD])
    assert w.run("SPLIT it", who="team").passed
    assert len(w.sent) == 1 and "- a.py\n- app.py" in w.sent[0][1]


@pytest.mark.parametrize("reports, verdicts, who", [([EMPTY, EMPTY], [], "auto"), ([GOOD, GOOD], ["not_shown"] * 2, "team")])
def test_without_proof_it_is_asked_once_more_and_then_said_openly(tmp_path, reports, verdicts, who):
    w = Tried(tmp_path, [{"app.py": "right"}], reports, verdicts)
    assert w.run(who=who).passed  # nothing was found wrong, so the work isn't thrown away
    assert w.last("tryout")["outcome"] == "not_tried" and w.last("tryout")["why"]
    assert [k for k, _ in w.sent] == ["run", "follow_up"]
    d = {"task": w.store.task(w.id), "nodes": w.store.nodes(w.id), "events": w.store.events(w.id)}
    assert summarize_task(d, "")["tried_out"]["outcome"] == "not_tried"


def test_the_tester_cannot_change_the_project(tmp_path):
    def meddle(ws):
        (ws / "app.py").write_text("patched")
        (ws / "test_app.py").unlink()
        (ws / "new.py").write_text("x")
        (ws / "data.db").write_text("more")
        return GOOD

    w = Tried(tmp_path, [{"app.py": "right"}], [meddle])
    (w.ws / ".gitignore").write_text("data.db\n")
    (w.ws / "data.db").write_text("mine")
    old = (w.ws / "app.py").stat()
    assert w.run().passed
    assert (w.ws / "app.py").read_text() == "right" and (w.ws / "test_app.py").exists() and not (w.ws / "new.py").exists()
    r = w.last("tryout_result")
    assert r["restored"] == ["app.py", "new.py", "test_app.py"] and r["altered"] == ["data.db"]  # not covered, so it is said
    assert w.last("tryout")["altered"] == ["data.db"] and old.st_size


def test_resuming_does_not_try_it_out_again(tmp_path):
    w = Tried(tmp_path, [{"app.py": "right"}], [GOOD], verdicts=[RuntimeError("You've hit your session limit")])
    with pytest.raises(RuntimeError):
        w.run(who="team")
    assert w.store.task(w.id)["status"] == "paused"
    assert asyncio.run(w.h.resume_task(w.id))[1].passed
    assert len(w.sent) == 1 and len(w.judged) == 2 and w.last("tryout")["outcome"] == "works"


def test_errors_and_timeouts(tmp_path):
    down, slow = ExecResult("quota", is_error=True), ExecResult("agy timed out", is_error=True)
    w = Tried(tmp_path, [{"app.py": "right"}] * 2, [down, down])
    with pytest.raises(ExecutorUnavailable):
        w.run()
    assert w.store.task(w.id)["status"] == "paused" and not (w.ws / ".harness").exists()
    w.reports = [slow]
    assert asyncio.run(w.h.resume_task(w.id))[1].passed  # a timeout says nothing about the work
    assert w.last("tryout")["outcome"] == "not_tried"


def test_when_nobody_tries_it_out(tmp_path):
    w = Tried(tmp_path, [{"notes.md": "x"}, {"app.py": "right"}, {"app.py": "wrong"}], [])
    assert w.run(who="team", verify="").passed
    assert w.last("tryout") == {"outcome": "skipped", "why": "documents", "feedback": ""}
    w.settings.tryout = False
    w.run()
    assert "tryout" not in w.phases()
    w.settings.tryout = True
    w.run("[practice: x] do", verify="")
    assert "tryout" not in w.phases() and not w.sent


def test_antigravity_alone_still_uses_no_claude(tmp_path):
    w = Tried(tmp_path, [{"app.py": "right"}, {"b.py": "1"}], [BAD, GOOD])
    assert w.run(who="antigravity", verify="").passed
    assert "claude" not in w.usage and not w.judged and len(w.sent) == 2


def test_only_real_evidence_from_the_testers_folder_counts(tmp_path):
    folder, dest = tmp_path / "ws" / ".harness" / "tryout", tmp_path / "kept"
    folder.mkdir(parents=True)
    (tmp_path / "ws" / "outside.txt").write_text("project file")
    (folder / "fake.png").write_bytes(b"\x89PNG\r\n\x1a\nnot really\0")
    (folder / "client_secret.txt").write_text("k")
    (folder / "real.png").write_bytes(png(9, 7))
    (folder / "photo.jpg").write_bytes(b"\xff\xd8\xff\xe0\0\x04ab\xff\xc0\0\x11\x08\0\x05\0\x06" + b"\0" * 20)
    names = ["fake.png", "client_secret.txt", "../../outside.txt", str(tmp_path / "ws" / "outside.txt"), "report.json",
             ".harness/tryout/real.png", str(folder / "photo.jpg"), "real.png", "a\0b"]
    (folder / "report.json").write_text(json.dumps({"worked": True, "steps": [{"did": "x", "evidence": names}, "junk"]}), encoding="utf-8-sig")
    r = tryout.collect(folder, dest)
    assert r["worked"] and r["steps"] == [{"did": "x", "saw": "", "evidence": ["01.png", "02.jpg", "01.png"]}]
    assert (r["files"]["01.png"]["width"], r["files"]["02.jpg"]["width"]) == (9, 6)
    (folder / "report.json").write_text('{"worked": false}')
    assert tryout.collect(folder, dest)["why"]
    (folder / "report.json").write_text("[]")
    assert "JSON" in tryout.collect(folder, dest)["why"]


def test_claude_code_gets_the_pictures(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(tmp_path / "log.json"))
    shot = tmp_path / "01.png"
    shot.write_bytes(png())
    orch = ClaudeCodeOrchestrator(fake_settings(tmp_path))
    ask = lambda: asyncio.run(orch.judge_use("目標", "report", [shot], []))  # noqa: E731
    read = lambda: json.loads((tmp_path / "log.json").read_text(encoding="utf-8"))  # noqa: E731
    assert ask().outcome == "works"
    call = read()
    assert "<image/png " in call["prompt"] and "目標" in call["prompt"] and call["args"][call["args"].index("--tools") + 1] == ""
    monkeypatch.setenv("FAKE_CLAUDE_BLIND", "1")  # a picture it can't take must not stop the task
    assert ask().outcome == "works" and "couldn't be attached" in read()["prompt"]


def test_the_dashboard_serves_evidence_and_nothing_else(tmp_path):
    w = Tried(tmp_path, [{"app.py": "right"}], [GOOD])
    w.run()
    (w.ws / "CLAUDE.md").write_text("r" * 20_001)
    with TestClient(create_app(w.settings, w.store, orchestrator_factory=lambda: w.claude)) as c:
        at = f"/api/tasks/{w.id}/evidence/1-1/"
        assert c.get(at + "01.png").content == png() and c.get(at + "01.png").headers["content-type"] == "image/png"
        assert c.get(at + "02.txt").text == "3 rows ✓"
        for bad in ("03.png", "report.json", "..%2f..%2f..%2f..%2fh.db", "01.html"):
            assert c.get(at + bad).status_code == 404
        assert c.get(f"/api/tasks/{w.id}/evidence/..%2f1-1/01.png").status_code == 404
        assert c.get(at + "01.png", headers={"host": "evil.example"}).status_code == 403
        assert c.get("/api/rules", params={"path": str(w.ws)}).json()["cut"][0]["path"] == "CLAUDE.md"
        assert c.get("/api/rules", params={"path": str(tmp_path / "no")}).status_code == 400
