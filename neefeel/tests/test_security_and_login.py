import asyncio, os
import pytest
from neefeel import llm
from neefeel.dashboard import security
from neefeel.redact import redact
from neefeel.state.store import CompanyStateStore, founder_id_for_name, safe_founder_id

KEY = "fw_ABCDEFGH12345678SECRET"


def test_redact_hides_configured_and_key_shaped_values(monkeypatch):
    monkeypatch.setenv("FIREWORKS_API_KEY", "plain-looking-secret-value-9")
    msg = "401 Incorrect API key provided: plain-looking-secret-value-9; also fw_ZZZZZZZZ99999999 and Bearer abcdef123456789"
    out = redact(msg)
    assert "plain-looking-secret-value-9" not in out and "fw_ZZZZZZZZ99999999" not in out and "abcdef123456789" not in out
    assert out.count("[redacted]") == 3
    assert redact("ordinary error: connection reset by peer") == "ordinary error: connection reset by peer"
    monkeypatch.setenv("SHORT_API_KEY", "abc")                      # too short to be treated as a secret value
    assert redact("abc is fine") == "abc is fine"


def test_model_errors_are_scrubbed_at_the_source(monkeypatch):
    monkeypatch.setenv("FIREWORKS_API_KEY", KEY)
    async def fake_on_messages(self, messages, cancellation_token):
        raise RuntimeError(f"401 Unauthorized: invalid key {KEY}")
    from autogen_agentchat.agents import AssistantAgent
    monkeypatch.setattr(AssistantAgent, "on_messages", fake_on_messages)
    with pytest.raises(RuntimeError) as ei:
        asyncio.run(llm.ask(object(), name="t", system_message="s", prompt="p", attempts=1))
    assert KEY not in str(ei.value) and "[redacted]" in str(ei.value)


def test_load_server_config_from_secrets_does_not_override_env(monkeypatch):
    for n in security.CONFIG_NAMES:
        monkeypatch.delenv(n, raising=False)
    monkeypatch.setenv("NEEFEEL_MODEL_FINANCE", "from-env")
    security.load_server_config({"FIREWORKS_API_KEY": " " + KEY + " ", "NEEFEEL_MODEL_FINANCE": "from-secrets", "UNRELATED": "x"})
    assert os.environ["FIREWORKS_API_KEY"] == KEY and os.environ["NEEFEEL_MODEL_FINANCE"] == "from-env" and "UNRELATED" not in os.environ
    assert security.model_configured()
    monkeypatch.delenv("FIREWORKS_API_KEY")
    assert not security.model_configured()
    monkeypatch.setenv("LOCAL_BASE_URL", "http://localhost:1234/v1")
    assert security.model_configured()


@pytest.mark.parametrize("name,expected", [
    ("Ada Lovelace", "ada-lovelace"), ("  ada   LOVELACE ", "ada-lovelace"), ("Chidí Okafor", "chidi-okafor"),
    ("Zoë", "zoe"), ("default", "default")])
def test_ascii_and_accented_names_map_to_stable_ids(name, expected):
    assert founder_id_for_name(name) == expected


def test_non_latin_names_get_distinct_ids():
    a, b = founder_id_for_name("阿达"), founder_id_for_name("王芳")
    assert a != b and a != "default" and b != "default" and a == founder_id_for_name(" 阿达 ")
    assert founder_id_for_name("Иван") != founder_id_for_name("Пётр")
    assert safe_founder_id(a) == a                                           # the id is safe as a namespace / folder name


def test_name_is_saved_to_the_user_and_survives_reopening(tmp_path):
    db = tmp_path / "n.db"
    s = CompanyStateStore(db); fid = founder_id_for_name("Ada Lovelace")
    assert s.get_profile(fid).get("founder_name") is None
    s.set_profile(fid, "founder_name", "Ada Lovelace"); s.close()
    again = CompanyStateStore(db)
    assert again.get_profile(fid)["founder_name"] == "Ada Lovelace"
    assert again.get_profile(founder_id_for_name("Bola")) == {}
