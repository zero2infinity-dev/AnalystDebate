import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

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
    assert config.read(tmp_path / "config.ini") == {"provider": "claude", "budget": "1"}
    env = {"ANTHROPIC_API_KEY": "mine", "SEC_CONTACT": "me"}
    config.apply(tmp_path / "config.ini", env)
    assert env == {"ANTHROPIC_API_KEY": "mine", "SEC_CONTACT": "me", "DEBATE_BUDGET": "1"}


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
    ("provider = claude\nbase_url = https://x", "Leave it empty for claude"), ("provider = nvidia\nbase_url = x\nmodel = m\nkey = k", "must start with"),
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


def test_nvidia_with_or_without_its_address(tmp_path):
    rest = "\nmodel = maker/model\nkey = nvapi-k"
    # Written with colons and quotes, as in a YAML file.
    for text in ("provider = nvidia", "provider: nvidia\nbase_url: 'https://integrate.api.nvidia.com/v1'", "provider = https://integrate.api.nvidia.com/v1/"):
        env = applied(tmp_path, text + rest)
        assert env["DEBATE_BASE_URL"].rstrip("/") == models.NVIDIA_URL and env["DEBATE_API_KEY"] == "nvapi-k"
        assert models.connect(env).sends_limit


def test_any_provider_with_a_base_url(tmp_path):
    env = applied(tmp_path, "provider = someone\nbase_url = https://api.example.com/v1\nmodel = m\nkey = k")
    assert env["DEBATE_BASE_URL"] == "https://api.example.com/v1" and not models.connect(env).sends_limit


def reply(reason, used):
    message = SimpleNamespace(content="Hi")
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=reason)],
                           usage=SimpleNamespace(prompt_tokens=100, completion_tokens=used))


def test_nvidia_is_told_how_long_an_answer_may_be():
    sent, answers = [], [reply("stop", 5), reply("length", 5000)]
    llm = models.OpenAICompatible(models.NVIDIA_URL, "m", "k", {"input": 1, "cache_write": 1, "cache_read": 1, "output": 10})
    llm.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **a: sent.append(a) or answers.pop(0))))
    assert llm.ask("s", "t", "medium") == "Hi" and sent[0]["max_tokens"] == models.MAX_TOKENS
    llm.limit = llm.spent + 0.07
    with pytest.raises(models.BudgetReached):
        llm.ask("s", "t", "medium", allowance=llm.share())
    assert sent[1]["max_tokens"] < 7000 and llm.spent < llm.limit


def test_a_budget_alone_leaves_the_provider_as_it_is(tmp_path):
    assert applied(tmp_path, "budget = 2", DEBATE_MODEL="x") == {"DEBATE_MODEL": "x", "DEBATE_BUDGET": "2"}
