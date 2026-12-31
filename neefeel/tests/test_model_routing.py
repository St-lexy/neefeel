import asyncio

import pytest

from neefeel import llm, model_registry as reg
from neefeel.cofounder import AICofounder
from neefeel.models import Department

EXPECTED = {
    "COFOUNDER": "gpt-6-astra", "CEO": "claude-fable-5-1", "PRODUCT": "claude-sonnet-5-5",
    "ENGINEERING": "claude-opus-5-5", "DESIGN": "kimi-k3.1-pro", "MARKETING": "minimax-m3",
    "SALES": "gpt-6.1-terra", "FINANCE": "deepseek-v4-pro", "OPERATIONS": "glm-5.3",
    "CUSTOMER_SUCCESS": "gpt-6-luna", "LEGAL": "qwen3.8-max", "HR": "claude-haiku-5-5",
}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    import os
    for k in list(os.environ):
        if k.startswith("NEEFEEL_MODEL_") or k in ("NEEFEEL_FALLBACK_MODEL", "NEEFEEL_BASE_URL", "NEEFEEL_API_KEY", "FIREWORKS_API_KEY", "LOCAL_BASE_URL"):
            monkeypatch.delenv(k, raising=False)


def test_default_roster_is_the_chosen_table():
    assert reg.roster() == EXPECTED


def test_env_override_and_force_all(monkeypatch):
    monkeypatch.setenv("NEEFEEL_MODEL_FINANCE", "other-model")
    assert reg.model_for("FINANCE") == "other-model" and reg.model_for("LEGAL") == "qwen3.8-max"
    monkeypatch.setenv("NEEFEEL_MODEL_ALL", "one")
    assert set(reg.roster().values()) == {"one"}


def test_endpoint_defaults_to_harogo_and_accepts_old_key_name(monkeypatch):
    monkeypatch.setenv("FIREWORKS_API_KEY", "legacy-key-12345678")
    monkeypatch.setenv("FIREWORKS_BASE_URL", "https://api.fireworks.ai/inference/v1")  # old setting is ignored
    assert reg.resolve_endpoint() == ("legacy-key-12345678", "https://api.harogo.ai/v1")
    monkeypatch.setenv("NEEFEEL_API_KEY", "new-key-12345678")
    monkeypatch.setenv("NEEFEEL_BASE_URL", "https://gw.example/v1")
    assert reg.resolve_endpoint() == ("new-key-12345678", "https://gw.example/v1")


def test_each_office_gets_its_own_model(tmp_path):
    co = AICofounder(api_key="k", data_dir=str(tmp_path))
    try:
        assert co._model_client.neefeel_model_id == "gpt-6-astra"
        for dept, seat in reg.DEPARTMENT_SEAT.items():
            ex = co._executives[Department(dept)]
            assert ex.model_client.neefeel_model_id == EXPECTED[seat], dept
        # Claude builds the whole website, with the larger output budget.
        assert co._builder_client.neefeel_model_id == "claude-opus-5-5"
        assert co._executives[Department.ENGINEERING].builder._model_client.neefeel_model_id == "claude-opus-5-5"
        assert co._executives[Department.PRODUCT].model_client.neefeel_fallback_id == "claude-sonnet-5-5"
    finally:
        asyncio.run(co.close())


def test_forcing_one_model_has_no_fallback(tmp_path):
    co = AICofounder(api_key="k", model="solo", data_dir=str(tmp_path))
    try:
        assert co._executives[Department.FINANCE].model_client.neefeel_model_id == "solo"
        assert co._executives[Department.FINANCE].model_client.neefeel_fallback is None
    finally:
        asyncio.run(co.close())


class _Fb:
    pass


class _Client:
    neefeel_label = "Finance Office"
    neefeel_model_id = "deepseek-v4-pro"
    neefeel_fallback_id = "claude-sonnet-5-5"

    def __init__(self, fallback):
        self.neefeel_fallback = fallback


def _patch(monkeypatch, behaviour):
    calls = []

    async def fake(model_client, **kw):
        calls.append(model_client)
        r = behaviour(model_client)
        if isinstance(r, Exception):
            raise r
        return r
    monkeypatch.setattr(llm, "_ask_with", fake)
    return calls


def test_failure_falls_back_and_notifies_terminal(monkeypatch, capsys):
    fb = _Fb()
    c = _Client(fb)
    calls = _patch(monkeypatch, lambda m: RuntimeError("timeout key=fw_SECRETSECRET12345") if m is c else "from fallback")
    out = asyncio.run(llm.ask(c, name="finance", system_message="s", prompt="p"))
    err = capsys.readouterr().err
    assert out == "from fallback" and calls == [c, fb]
    assert "[neefeel]" in err and "Finance Office" in err and "claude-sonnet-5-5" in err
    assert "fw_SECRETSECRET12345" not in err


def test_no_fallback_when_primary_works_or_none_configured(monkeypatch, capsys):
    c = _Client(_Fb())
    calls = _patch(monkeypatch, lambda m: "fine")
    assert asyncio.run(llm.ask(c, name="n", system_message="s", prompt="p")) == "fine" and calls == [c]
    assert capsys.readouterr().err == ""
    solo = _Client(None)
    _patch(monkeypatch, lambda m: RuntimeError("down"))
    with pytest.raises(RuntimeError):
        asyncio.run(llm.ask(solo, name="n", system_message="s", prompt="p"))


def test_both_failing_raises_and_says_so(monkeypatch, capsys):
    _patch(monkeypatch, lambda m: RuntimeError("down"))
    with pytest.raises(RuntimeError):
        asyncio.run(llm.ask(_Client(_Fb()), name="n", system_message="s", prompt="p"))
    assert "FAILED" in capsys.readouterr().err


def test_unusable_json_tries_fallback_once(monkeypatch, capsys):
    fb = _Fb()
    c = _Client(fb)
    calls = _patch(monkeypatch, lambda m: "not json at all" if m is c else '{"a": 1}')
    assert asyncio.run(llm.ask_json(c, name="j", system_message="s", prompt="p")) == {"a": 1}
    assert calls == [c, c, fb]  # own model + its repair round, then one fallback call
    assert "unusable JSON" in capsys.readouterr().err


# ---- failing fast: permanent errors, timeouts, unavailable-model memory -------------------------

class _HTTPError(Exception):
    def __init__(self, status):
        super().__init__(f"Error code: {status} - restricted")
        self.status_code = status


def _fake_agent(monkeypatch, behaviour):
    """Replaces the AutoGen agent: behaviour(client) returns text or raises."""
    calls = []

    class Agent:
        def __init__(self, name, model_client, system_message):
            self.c = model_client

        async def on_messages(self, *a, **k):
            calls.append(self.c)
            r = behaviour(self.c)
            if isinstance(r, BaseException):
                raise r

            class R:
                chat_message = type("M", (), {"content": r})()
            return R()
    monkeypatch.setattr(llm, "AssistantAgent", Agent)
    real_sleep = asyncio.sleep
    monkeypatch.setattr(llm.asyncio, "sleep", lambda *_: real_sleep(0))
    return calls


@pytest.fixture(autouse=True)
def _reset_unavailable():
    llm.reset_unavailable()
    yield
    llm.reset_unavailable()


def test_403_is_not_retried_and_model_is_skipped_afterwards(monkeypatch, capsys):
    fb = _Fb()
    c = _Client(fb)
    calls = _fake_agent(monkeypatch, lambda m: _HTTPError(403) if m is c else "from fallback")
    assert asyncio.run(llm.ask(c, name="a", system_message="s", prompt="p")) == "from fallback"
    assert calls == [c, fb]                        # one wasted call on the blocked model, not two
    assert "not usable on this gateway" in capsys.readouterr().err
    assert asyncio.run(llm.ask(c, name="b", system_message="s", prompt="p")) == "from fallback"
    assert calls == [c, fb, fb]                    # later calls skip the blocked model entirely


def test_timeout_goes_straight_to_fallback_and_has_a_readable_message(monkeypatch, capsys):
    fb = _Fb()
    c = _Client(fb)
    calls = _fake_agent(monkeypatch, lambda m: asyncio.TimeoutError() if m is c else "ok")
    assert asyncio.run(llm.ask(c, name="a", system_message="s", prompt="p", timeout=7)) == "ok"
    assert calls == [c, fb]                        # no second attempt on the slow model
    assert "timed out after 7s" in capsys.readouterr().err
    assert not llm._is_unavailable(c)              # slow is not the same as blocked


def test_transient_errors_are_still_retried(monkeypatch):
    c = _Client(None)
    seq = iter([_HTTPError(503), "fine"])
    calls = _fake_agent(monkeypatch, lambda m: next(seq))
    assert asyncio.run(llm.ask(c, name="a", system_message="s", prompt="p")) == "fine" and len(calls) == 2
