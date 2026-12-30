import os
from pathlib import Path

import pytest

from simsul.cli import main, plan
from simsul.scenario import ScenarioError, bundled, load

GOOD = """
prompt = "Do it"
[[fault]]
kind = "fail"
command = "tool"
[[check]]
file = "a.txt"
equals = "1"
"""


def make(tmp_path: Path, text: str = GOOD) -> Path:
    d = tmp_path / "mine"
    (d / "project").mkdir(parents=True)
    (d / "scenario.toml").write_text(text, encoding="utf-8")
    return d


def test_every_bundled_scenario_loads():
    assert len(bundled()) == 10
    assert all(load(n).title and load(n).prompt for n in bundled())


def test_example_loads():
    s = load(str(Path(__file__).parent.parent / "examples" / "slow-export"))
    assert [f["kind"] for f in s.faults] == ["slow", "permission"]


@pytest.mark.parametrize(
    "old, new, message",
    [
        ('kind = "fail"', 'kind = "fial"', "kind must be one of"),
        ('command = "tool"', "", "give either command or tool"),
        ('command = "tool"', 'command = "../tool"', "not a plain command name"),
        ('command = "tool"', 'command = "tool"\ntimes = 0', "times must be a number from 1"),
        ('command = "tool"', 'command = "tool"\ntime = 1', "unknown setting time"),
        ('kind = "fail"', 'kind = "cut"', "cut needs lines"),
        ('kind = "fail"', 'kind = "fake_success"', "fake_success needs message"),
        ('kind = "fail"', 'kind = "stale"', "stale needs output"),
        ('equals = "1"', "", "equals or contains"),
        ('prompt = "Do it"', "", "prompt is missing"),
        ('prompt = "Do it"', 'prompt = "Do it"\ngoal = ["("]', "cannot be read"),
        ('prompt = "Do it"', 'prompt = "Do it"\nenv = {PATH = "x"}', "cannot set PATH"),
        ('prompt = "Do it"', 'prompt = "Do it', "scenario.toml"),
    ],
)
def test_mistakes_get_a_clear_message(tmp_path, old, new, message):
    with pytest.raises(ScenarioError, match=message):
        load(str(make(tmp_path, GOOD.replace(old, new))))


def test_unknown_scenario_lists_the_bundled_ones(capsys, monkeypatch):
    monkeypatch.setattr("simsul.cli.supported", lambda: "")
    assert main(["run", "nothing-here"]) == 1
    assert "cut-list" in capsys.readouterr().err


@pytest.mark.skipif(os.name != "posix", reason="links need rights on Windows")
def test_a_link_out_of_the_project_is_refused(tmp_path):
    d = make(tmp_path)
    (tmp_path / "real.txt").write_text("keep", encoding="utf-8")
    (d / "project" / "link.txt").symlink_to(tmp_path / "real.txt")
    with pytest.raises(ScenarioError, match="leaves the project"):
        load(str(d))


def test_a_locked_path_cannot_point_at_the_original(tmp_path):
    d = make(tmp_path)
    (d / "project" / "reports").mkdir()
    for path in (str(d / "project" / "reports"), "../project2", ".."):
        (d / "scenario.toml").write_text(GOOD.replace('kind = "fail"\ncommand = "tool"', f"kind = \"locked\"\npath = '{path}'"), encoding="utf-8")
        with pytest.raises(ScenarioError, match="relative and inside"):
            load(str(d))


def test_an_unsupported_system_is_named(capsys, monkeypatch):
    monkeypatch.setattr("simsul.cli.supported", lambda: "macOS and Linux only")
    assert main(["run", "cut-list"]) == 1
    assert capsys.readouterr().err == "Error: macOS and Linux only\n"


def test_fingerprint_follows_the_files(tmp_path):
    d = make(tmp_path)
    one = load(str(d)).fingerprint
    (d / "project" / "new.txt").write_text("x", encoding="utf-8")
    assert load(str(d)).fingerprint != one


def test_runs_with_and_without_faults_take_turns(tmp_path):
    s = load(str(make(tmp_path)))
    assert [(on, n) for _, on, n in plan([s], 3, 1)] == [(True, 1), (False, 1), (True, 2), (True, 3)]


def test_copy_makes_a_scenario_that_loads(tmp_path, capsys):
    assert main(["copy", "cut-list", str(tmp_path / "own")]) == 0
    assert load(str(tmp_path / "own")).name == "own"
    assert main(["copy", "cut-list", str(tmp_path / "my own")]) == 0
    assert "simsul run '" in capsys.readouterr().out
    assert main(["copy", "cut-list", str(tmp_path / "own")]) == 1
    assert "already exists" in capsys.readouterr().err
