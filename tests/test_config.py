import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
import config  # noqa: E402
import models  # noqa: E402


def applied(tmp_path, text, **env):
    path = tmp_path / "config.ini"
    path.write_text("[debate]\n" + text, encoding="utf-8")
    config.apply(path, env)
    return env


def test_the_example_works_as_it_comes_and_holds_no_key(tmp_path):
    shutil.copy(ROOT / "config.example.ini", tmp_path / "config.ini")
    assert config.read(tmp_path / "config.ini") == {"provider": "claude"}
    env = {"ANTHROPIC_API_KEY": "mine", "SEC_CONTACT": "me"}
    config.apply(tmp_path / "config.ini", env)
    assert env == {"ANTHROPIC_API_KEY": "mine", "SEC_CONTACT": "me"}


def test_git_ignores_the_real_one():
    assert "config.ini" in (ROOT / ".gitignore").read_text().splitlines()


def test_no_file_changes_nothing(tmp_path):
    env = {"DEBATE_MODEL": "x"}
    config.apply(tmp_path / "config.ini", env)
    assert env == {"DEBATE_MODEL": "x"}


def test_claude(tmp_path, capsys):
    env = applied(tmp_path, "provider = Claude\nkey = sk-%secret\nsec_contact = me@example.com\n", ANTHROPIC_API_KEY="old")
    assert env == {"ANTHROPIC_API_KEY": "sk-%secret", "SEC_CONTACT": "me@example.com"}
    out = capsys.readouterr().out
    assert "claude-opus-5-6" in out and "secret" not in out


def test_another_provider_replaces_every_terminal_setting(tmp_path):
    env = applied(tmp_path, "provider = openai\nmodel = “some-model”\nkey = 'k'\nprice_input = 1\nprice_output = 2",
                  DEBATE_BASE_URL="https://old", DEBATE_MODEL="old", DEBATE_API_KEY="old", ANTHROPIC_API_KEY="a")
    assert env == {"DEBATE_BASE_URL": "https://api.openai.com/v1", "DEBATE_MODEL": "some-model", "DEBATE_API_KEY": "k",
                   "DEBATE_PRICE_INPUT": "1", "DEBATE_PRICE_OUTPUT": "2", "ANTHROPIC_API_KEY": "a"}
    llm = models.connect(env)
    assert isinstance(llm, models.OpenAICompatible) and llm.model == "some-model" and llm.prices["output"] == 2


def test_going_back_to_claude_ignores_an_old_provider_in_the_terminal(tmp_path):
    env = applied(tmp_path, "provider = claude", DEBATE_BASE_URL="https://old", DEBATE_MODEL="old", DEBATE_API_KEY="old")
    assert env == {}


def test_ollama_and_web_addresses(tmp_path):
    assert applied(tmp_path, "provider = ollama\nmodel = m")["DEBATE_API_KEY"] == "ollama"
    assert applied(tmp_path, "provider = https://api.example.com/v1\nmodel = m\nkey = k")["DEBATE_BASE_URL"] == "https://api.example.com/v1"


@pytest.mark.parametrize("text, message", [
    ("provider = opnai", "Use one of claude"), ("provider = openai\nmodel = m", "fill in key"), ("provider = gemini\nkey = secret", "fill in model"),
    ("api_key = secret", "doesn't know: api_key"), ("provider = claude\nsecret", "line 3"), ("key = secret\nkey = secret", "line 3")])
def test_mistakes_are_explained_without_showing_the_key(tmp_path, text, message):
    with pytest.raises(RuntimeError, match=message) as e:
        applied(tmp_path, text, DEBATE_API_KEY="terminal-key")
    assert "secret" not in str(e.value) and "terminal-key" not in str(e.value)


def test_a_key_pasted_above_the_heading(tmp_path):
    (tmp_path / "config.ini").write_text("key = secret\n[debate]\n")
    with pytest.raises(RuntimeError, match="line 1") as e:
        config.apply(tmp_path / "config.ini", {})
    assert "secret" not in str(e.value)
