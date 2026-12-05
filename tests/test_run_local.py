from run_local import SERVICES, UI, build_environment, process_environments, read_env_file


def test_env_file_beats_a_stale_terminal_value():
    environment, replaced = build_environment(
        {"GEMINI_API_KEY": "stale", "GOOGLE_API_KEY": "other", "PATH": "p"},
        {"GEMINI_API_KEY": "fresh"},
    )
    assert environment == {"GEMINI_API_KEY": "fresh", "PATH": "p"}
    assert replaced == ["GEMINI_API_KEY", "GOOGLE_API_KEY"]


def test_terminal_values_remain_when_the_file_is_silent():
    inherited = {"GOOGLE_API_KEY": "k", "LEDGERGUARD_AGENT_RESOURCE": "r"}
    assert build_environment(inherited, {}) == (inherited, [])


def test_env_file_values(tmp_path):
    path = tmp_path / ".env"
    path.write_text(
        '# comment\n\nGEMINI_API_KEY="abc=def"\nEMPTY=\n#OFF=1\n SPACED = x \nnot a setting\n',
        encoding="utf-8-sig",
    )
    assert read_env_file(path) == {"GEMINI_API_KEY": "abc=def", "SPACED": "x"}


def test_missing_env_file(tmp_path):
    assert read_env_file(tmp_path / ".env") == {}


def test_each_process_gets_only_the_secrets_it_uses(tmp_path):
    base = {"PATH": "p", "GEMINI_API_KEY": "k", "GRANT_PRIVATE_KEY_FILE": "inherited"}
    env = process_environments(base, [*SERVICES, UI], tmp_path)

    def holders(name):
        return {t.split(".")[-2] if t != UI else "ui" for t, values in env.items() if name in values}

    assert holders("GRANT_PRIVATE_KEY_FILE") == {"approval_service"}
    assert holders("USER_TOKEN_PRIVATE_KEY_FILE") == {"ui"}
    assert holders("GEMINI_API_KEY") == {"ui"}
    assert holders("REGISTRY_TOKEN") == {"approval_service", "payments_tool"}
    assert holders("LEDGERGUARD_ALLOW_ENFORCEMENT_SWITCH") == {"payments_tool"}
    assert all(values["PATH"] == "p" for values in env.values())
