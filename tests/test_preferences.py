"""Settings changed on the dashboard, and its folder chooser."""

import os
import tomllib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from harness import folders, preferences
from harness.config import Settings
from harness.server import create_app
from harness.store import Store

EXAMPLE = Path(__file__).parents[1] / "harness.toml.example"


@pytest.fixture
def client(tmp_path, monkeypatch):
    for v in ("HARNESS_MODEL", "HARNESS_EFFORT", "AGY_MODEL", "HARNESS_LEARN"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("HARNESS_CONFIG", str(tmp_path / "harness.toml"))
    monkeypatch.setenv("HARNESS_DB", str(tmp_path / "h.db"))
    s = Settings.from_env()
    with TestClient(create_app(s, Store(s.db_path))) as c:
        c.file, c.settings = tmp_path / "harness.toml", s
        yield c


def test_saved_settings_are_used_and_survive_a_restart(client):
    r = client.post("/api/settings", json={"model": "sonnet", "effort": "medium", "agy_model": "Gemini 3 Pro (High)", "learn": False})
    assert r.status_code == 200 and r.json()["model"] == "sonnet"
    assert client.get("/api/config").json()["effort"] == "medium"
    again = Settings.from_env()
    assert (again.model, again.effort, again.agy_model, again.learn) == ("sonnet", "medium", "Gemini 3 Pro (High)", False)
    client.post("/api/settings", json={"agy_model": ""})  # back to Antigravity's own choice
    assert client.settings.agy_model is None and Settings.from_env().agy_model is None


def test_the_rest_of_the_file_stays(client):
    before = EXAMPLE.read_text(encoding="utf-8") + "\nagy_bridge_command = [\n  \"node\",\n  'C:\\agy\\index.js',\n]\n"
    client.file.write_text(before, encoding="utf-8-sig")
    client.post("/api/settings", json={"model": "haiku", "learn": False, "agy_model": "模型 \"X\""})
    after = client.file.read_text(encoding="utf-8")
    old, new = before.splitlines(), after.splitlines()
    assert [x for x in old if x not in new] == [next(x for x in old if x.startswith("model = "))]
    assert [x for x in new if x not in old] == [next(x for x in new if x.startswith("model = ")), 'agy_model = "模型 \\"X\\""', "learn = false"]
    data = tomllib.loads(after)
    assert data["model"] == "haiku" and data["agy_bridge_command"] == ["node", "C:\\agy\\index.js"]


def test_comments_and_tables_are_respected():
    assert preferences.with_setting('effort = "high"   # note\n', "effort", "low") == 'effort = "low"   # note\n'
    text = preferences.with_setting('[other]\nmodel = "x"\n', "model", "opus")
    assert tomllib.loads(text) == {"model": "opus", "other": {"model": "x"}}


def test_a_file_that_cant_be_changed_safely_is_left_alone(client):
    for text in ('model = """a\nb"""\n', "model = \n"):
        client.file.write_text(text, encoding="utf-8")
        r = client.post("/api/settings", json={"model": "opus"})
        assert r.status_code == 400 and "by hand" in r.json()["detail"]
        assert client.file.read_text(encoding="utf-8") == text


def test_environment_variables_win_and_are_shown_as_fixed(client, monkeypatch):
    monkeypatch.setenv("HARNESS_MODEL", "opus")
    assert client.get("/api/settings").json()["locked"] == {"model": "HARNESS_MODEL"}
    assert client.post("/api/settings", json={"model": "haiku"}).status_code == 400
    assert not client.file.exists()


@pytest.mark.parametrize("body", [{"model": "--dangerously-skip-permissions"}, {"model": "a & calc"}, {"model": ""}, {"model": None},
                                  {"effort": "huge"}, {"agy_model": "-x"}, {"agy_model": "a\nb"}, {"learn": None}])
def test_bad_values_are_refused(client, body):
    assert client.post("/api/settings", json=body).status_code == 400
    assert not client.file.exists()


def test_a_page_cant_choose_programs_and_other_sites_cant_change_settings(client):
    assert client.post("/api/settings", json={"agy_command": ["evil"]}).status_code == 422
    assert client.post("/api/settings", json={"claude_command": ["evil"]}).status_code == 422
    assert client.post("/api/settings", json={"model": "opus"}, headers={"Origin": "https://evil.example"}).status_code == 403
    for path in ("/api/folders", "/api/agy-models"):
        assert client.get(path, headers={"Host": "evil.example"}).status_code == 403


def test_model_list_is_read_like_agy_bridge_reads_it():
    assert preferences.parse_models("Gemini 3 Pro (High) (current)\nGemini 3 Flash\n\n") == ["Gemini 3 Pro (High)", "Gemini 3 Flash"]
    assert preferences.parse_models("Models\ngem-pro\tGemini 3 Pro\n") == ["Gemini 3 Pro"]


def test_a_missing_antigravity_gives_no_models(client, monkeypatch):
    monkeypatch.setenv("AGY_PATH", "no-such-program")
    assert client.get("/api/agy-models").json() == []


def test_folders_are_listed_without_files_or_hidden_ones(client, tmp_path):
    root = tmp_path / "文件"
    for n in ("b", "A", ".git"):
        (root / n).mkdir(parents=True)
    (root / "secret.txt").write_text("x")
    d = client.get("/api/folders", params={"path": str(root)}).json()
    assert [f["name"] for f in d["folders"]] == ["A", "b"]
    assert d["path"] == str(root) and d["parent"] == str(tmp_path)
    assert os.path.isdir(d["folders"][0]["path"]) and d["drives"]
    assert client.get("/api/folders").json()["path"] == str(Path.home())
    assert client.get("/api/folders", params={"path": str(root / "nope")}).status_code == 400


def test_a_new_folder(client, tmp_path):
    r = client.post("/api/folders", json={"parent": str(tmp_path), "name": " 新專案 "})
    assert r.status_code == 201 and os.path.isdir(r.json()["path"]) and Path(r.json()["path"]).name == "新專案"
    for name in ("新專案", "", "..", "a/b", "a\\b", "a:b", "x."):
        assert client.post("/api/folders", json={"parent": str(tmp_path), "name": name}).status_code == 400, name


def test_the_root_has_no_parent():
    assert folders.listing(os.path.abspath(os.sep))["parent"] is None
