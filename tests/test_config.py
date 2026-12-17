"""Configuration validation and connection arguments."""

from pathlib import Path

import pytest
from pydantic import ValidationError
from trino.auth import (
    BasicAuthentication,
    GSSAPIAuthentication,
    JWTAuthentication,
    KerberosAuthentication,
)
from trino.dbapi import connect

from just_another_mcp_trino import config as config_module
from just_another_mcp_trino.config import SessionLimits, Settings
from just_another_mcp_trino.negotiate import NegotiateAuth


@pytest.fixture(autouse=True)
def clear_trino_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    for key in os.environ:
        if key.startswith("TRINO_"):
            monkeypatch.delenv(key)


def settings(**overrides: object) -> Settings:
    return Settings(**{"host": "trino.example.com", "user": "analyst", **overrides})


def test_environment_settings_and_safe_connection_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TRINO_HOST", "trino.internal")
    monkeypatch.setenv("TRINO_USER", "alice")
    monkeypatch.setenv("TRINO_PASSWORD", "secret-password")
    monkeypatch.setenv("TRINO_CATALOG", "hive")
    monkeypatch.setenv("TRINO_SCHEMA", "analytics")
    monkeypatch.setenv("TRINO_QUERY_TIMEOUT_SECONDS", "120")

    config = Settings()
    kwargs = config.connection_kwargs()

    assert kwargs["host"] == "trino.internal"
    assert kwargs["user"] == "alice"
    assert kwargs["catalog"] == "hive"
    assert kwargs["schema"] == "analytics"
    assert isinstance(kwargs["auth"], BasicAuthentication)
    assert kwargs["port"] == 443
    assert kwargs["http_scheme"] == "https"
    assert kwargs["verify"] is True
    assert kwargs["request_timeout"] == 30
    assert kwargs["session_properties"] == {"query_max_run_time": "120s"}
    assert kwargs["max_attempts"] == 1
    assert kwargs["timezone"] == "UTC"
    assert kwargs["source"] == "just-another-mcp-trino"


def test_password_never_appears_in_repr_or_formatted_validation_errors() -> None:
    secret = "unique-test-password"
    config = settings(password=secret)
    assert secret not in repr(config)
    assert secret not in str(config)

    with pytest.raises(ValidationError) as error:
        settings(password=secret, http_scheme="http")

    assert "requires HTTPS" in str(error.value)
    assert secret not in str(error.value)
    assert "input_value" not in str(error.value)


def test_no_auth_is_supported_and_tls_is_verified() -> None:
    kwargs = settings(http_scheme="http", port=8080).connection_kwargs()
    assert kwargs["auth"] is None
    assert kwargs["verify"] is True


@pytest.mark.parametrize(
    "host",
    [
        "https://trino.example.com",
        "trino.example.com:8443",
        "alice:password@trino.example.com",
        "trino.example.com/path",
        "trino.example.com?key=value",
        "trino.example.com#fragment",
        "trino.example.com\\path",
        "trino.example.com\r\nInjected: value",
        "",
    ],
)
def test_rejects_urls_credentials_paths_and_control_characters(host: str) -> None:
    with pytest.raises(ValidationError):
        settings(host=host)


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "::1", "trino.internal"])
def test_accepts_hostnames_and_ip_addresses(host: str) -> None:
    assert settings(host=host).host == host


def test_ipv6_is_bracketed_for_trino_driver() -> None:
    kwargs = settings(host="::1").connection_kwargs()
    assert kwargs["host"] == "[::1]"
    connection = connect(**kwargs)
    try:
        assert connection._create_request().statement_url == "https://[::1]:443/v1/statement"
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("port", 0),
        ("port", 65536),
        ("request_timeout_seconds", 0),
        ("request_timeout_seconds", float("nan")),
        ("request_timeout_seconds", float("inf")),
        ("request_timeout_seconds", 301),
        ("query_timeout_seconds", 0),
        ("query_timeout_seconds", 3601),
        ("max_sql_length", 0),
        ("max_sql_length", 100001),
        ("max_rows", 0),
        ("max_rows", 10001),
        ("max_result_bytes", 1023),
        ("max_result_bytes", 1000001),
        ("user", " "),
        ("user", "alice\nInjected"),
        ("catalog", "hive\tInjected"),
        ("schema", "analytics\x00Injected"),
        ("password", ""),
    ],
)
def test_rejects_invalid_limits_and_empty_values(name: str, value: object) -> None:
    with pytest.raises(ValidationError):
        settings(**{name: value})


def test_ca_bundle_is_validated_and_passed_to_driver(tmp_path: Path) -> None:
    ca_bundle = tmp_path / "company-ca.pem"
    ca_bundle.write_text("test CA bundle", encoding="utf-8")
    assert settings(ca_bundle=ca_bundle).connection_kwargs()["verify"] == str(ca_bundle)

    with pytest.raises(ValidationError, match="existing CA bundle file"):
        settings(ca_bundle=tmp_path / "missing.pem")

    with pytest.raises(ValidationError, match="existing CA bundle file"):
        settings(ca_bundle=tmp_path)


def test_dotenv_file_is_explicit_and_environment_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "TRINO_HOST=dotenv.example.com\nTRINO_USER=dotenv-user\n"
        "TRINO_SCHEMA=analytics\nUNRELATED_SETTING=ignored\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValidationError):
        Settings()

    monkeypatch.setenv("TRINO_USER", "environment-user")
    config = Settings(_env_file=dotenv)
    assert config.host == "dotenv.example.com"
    assert config.user == "environment-user"
    assert config.schema_ == "analytics"


def test_schema_constructor_alias() -> None:
    assert settings(schema="analytics").schema_ == "analytics"
    assert settings(schema_="analytics").schema_ == "analytics"


@pytest.mark.parametrize("mode", ["read-only", "full"])
def test_access_mode_is_an_explicit_startup_policy(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    baseline = settings().connection_kwargs()
    monkeypatch.setenv("TRINO_ACCESS_MODE", mode)
    config = settings()
    assert config.access_mode == mode
    # The local MCP policy is not a Trino session property or driver option.
    assert config.connection_kwargs() == baseline
    with pytest.raises(ValidationError, match="frozen"):
        config.access_mode = "full" if mode == "read-only" else "read-only"
    assert config.access_mode == mode


def test_legacy_config_defaults_to_read_only() -> None:
    assert settings().access_mode == "read-only"


@pytest.mark.parametrize(
    "mode", ["", "FULL", "read_only", " full", "full ", "write", True, 1, None]
)
def test_invalid_access_mode_is_rejected_without_coercion(mode: object) -> None:
    with pytest.raises(ValidationError, match="access_mode"):
        settings(access_mode=mode)


def test_access_mode_dotenv_is_explicit_and_environment_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "TRINO_HOST=dotenv.example.com\nTRINO_USER=analyst\nTRINO_ACCESS_MODE=full\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    assert settings().access_mode == "read-only"
    assert Settings(_env_file=dotenv).access_mode == "full"
    monkeypatch.setenv("TRINO_ACCESS_MODE", "read-only")
    assert Settings(_env_file=dotenv).access_mode == "read-only"
    monkeypatch.setenv("TRINO_ACCESS_MODE", "invalid")
    with pytest.raises(ValidationError, match="access_mode"):
        Settings(_env_file=dotenv)


def test_session_limits_read_environment_without_becoming_trino_properties(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = settings()
    assert config.session_limits() == SessionLimits(32, 8, 300, 3600)
    monkeypatch.setenv("TRINO_MAX_SESSIONS", "5")
    monkeypatch.setenv("TRINO_MAX_SESSIONS_PER_CLIENT", "3")
    monkeypatch.setenv("TRINO_SESSION_IDLE_TTL_SECONDS", "17")
    monkeypatch.setenv("TRINO_SESSION_MAX_LIFETIME_SECONDS", "29")
    explicit = settings()
    assert explicit.session_limits() == SessionLimits(5, 3, 17, 29)
    assert explicit.connection_kwargs() == config.connection_kwargs()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("max_sessions", 0),
        ("max_sessions", 1025),
        ("max_sessions_per_client", -1),
        ("max_sessions_per_client", 1025),
        ("session_idle_ttl_seconds", 0),
        ("session_idle_ttl_seconds", 86401),
        ("session_max_lifetime_seconds", 0),
        ("session_max_lifetime_seconds", 604801),
        ("max_sessions", True),
        ("session_idle_ttl_seconds", "private-invalid-limit"),
    ],
)
def test_invalid_session_limits_fail_at_startup_without_echoing_input(
    name: str, value: object
) -> None:
    with pytest.raises(ValidationError, match=name) as error:
        settings(**{name: value})
    assert "private-invalid-limit" not in str(error.value)


@pytest.mark.parametrize(
    ("name", "value", "diagnostic"),
    [
        ("source", "bad\r\nsource", "HTTP header"),
        ("source", "s" * 257, "at most 256"),
        ("timezone", "../UTC", "IANA"),
        ("roles", {"bad=catalog": "NONE"}, "role catalog"),
        ("roles", {"memory": "ROLE{typed-twice}"}, "plain role"),
        ("roles", {f"cat{i}": "é" * 256 for i in range(3)}, "4096-byte header"),
        ("client_tags", ["good", "smuggled,tag"], "without commas"),
        ("client_tags", [f"tag-{i}" for i in range(33)], "32 client tags"),
        ("session_properties", {"QUERY_MAX_RUN_TIME": "500h"}, "configured query timeout"),
        ("session_properties", {"time_zone_id": "UTC"}, "timezone"),
        ("session_properties", {"invalid,key": "value"}, "property name"),
        ("session_properties", {"large": "€" * 512}, "4096-byte budget"),
        ("extra_credentials", {"invalid,key": "fixture-value"}, "credential name"),
        ("extra_credentials", {"connector.token": 10}, "nonempty strings"),
        ("extra_credentials", {"connector.token": ""}, "nonempty strings"),
        ("extra_credentials", {"connector.token": "€" * 512}, "4096-byte header"),
        ("request_timeout_seconds", True, "boolean"),
        ("query_timeout_seconds", True, "boolean"),
    ],
)
def test_invalid_initial_configuration_fails_before_using_the_driver(
    name: str, value: object, diagnostic: str
) -> None:
    with pytest.raises(ValidationError, match=diagnostic) as error:
        settings(**{name: value})
    assert name in str(error.value)
    assert "fixture-value" not in str(error.value)


def test_https_is_required_for_extra_credentials_and_ca_bundle(tmp_path: Path) -> None:
    ca_bundle = tmp_path / "ca.pem"
    ca_bundle.touch()
    with pytest.raises(ValidationError, match="CA bundle requires HTTPS"):
        settings(http_scheme="http", ca_bundle=ca_bundle)

    secret = "local-credential-sentinel"
    with pytest.raises(ValidationError, match="extra credentials require HTTPS") as error:
        settings(http_scheme="http", extra_credentials={"connector.token": secret})
    assert secret not in str(error.value)


def test_extra_credential_repr_and_nested_validation_dont_expose_secret() -> None:
    raw = "extra credential + / sentinel"
    config = settings(extra_credentials={"connector.token": raw})
    assert raw not in repr(config)
    assert raw not in config.model_dump_json()
    assert dict(config.connection_kwargs()["extra_credential"]) == {"connector.token": raw}

    # Pydantic error locations must not quote dynamic keys even for bad inputs.
    with pytest.raises(ValidationError, match="credential name") as error:
        settings(extra_credentials={"secret,sentinel": raw})
    assert raw not in str(error.value)
    assert "secret,sentinel" not in str(error.value)


def test_merged_property_budget_applies_before_constructing_a_managed_connection() -> None:
    from just_another_mcp_trino.client import ExecutionError, TrinoClient

    config = settings(session_properties={"join_distribution_type": "BROADCAST", "a": "x" * 1024})
    assert config.connection_kwargs(session_properties={"join_distribution_type": "AUTOMATIC"})[
        "session_properties"
    ] == {
        "join_distribution_type": "AUTOMATIC",
        "a": "x" * 1024,
        "query_max_run_time": "60s",
    }
    # The separate maps are valid. Combining them exceeds the wire header budget.
    with pytest.raises(ExecutionError, match="4096-byte budget"):
        TrinoClient(config).connect(
            session_properties={f"property_{i}": "x" * 1024 for i in range(3)}
        )


def test_schema_requires_a_catalog_on_stateless_and_managed_sql() -> None:
    from just_another_mcp_trino.client import ExecutionError, TrinoClient

    client = TrinoClient(settings(schema="analytics"))
    with pytest.raises(ExecutionError, match="requires a catalog"):
        client.execute("SELECT 1")
    with pytest.raises(ExecutionError, match="requires a catalog"):
        client.connect()
    resource = client.connect(catalog="hive")
    resource.close()


def test_selected_auth_adapter_keeps_trino_user_separate_from_principal() -> None:
    config = settings(auth_mode="basic", auth_user="login-user", password="fixture-secret")
    kwargs = config.connection_kwargs()
    assert kwargs["user"] == "analyst"
    assert kwargs["auth"] == BasicAuthentication("login-user", "fixture-secret")
    assert kwargs["auth"] is not config.connection_kwargs()["auth"]
    assert kwargs["verify"] is True

    assert settings(auth_mode="none").connection_kwargs()["auth"] is None
    bearer = settings(auth_mode="jwt", jwt_token="test.bearer.token").connection_kwargs()
    assert bearer["auth"] == JWTAuthentication("test.bearer.token")
    assert bearer["verify"] is True


@pytest.mark.parametrize(
    ("overrides", "diagnostic"),
    [
        ({"auth_mode": "unsupported"}, "oauth2"),
        ({"auth_mode": "none", "password": "hidden-password"}, "only valid for Basic"),
        ({"auth_user": "set-without-password"}, "only valid for Basic"),
        ({"auth_mode": "basic"}, "requires TRINO_PASSWORD"),
        ({"auth_mode": "basic", "jwt_token": "hidden.jwt.secret"}, "requires TRINO_AUTH_MODE=jwt"),
        ({"auth_mode": "jwt"}, "requires TRINO_JWT_TOKEN"),
        ({"jwt_token": "hidden.jwt.secret"}, "requires TRINO_AUTH_MODE=jwt"),
        ({"auth_mode": "jwt", "jwt_token": ""}, "at least 1"),
        ({"auth_mode": "jwt", "jwt_token": "hidden.jwt.secret\r\n"}, "without whitespace"),
        (
            {"auth_mode": "jwt", "jwt_token": "hidden.jwt.secret", "http_scheme": "http"},
            "requires HTTPS",
        ),
        ({"auth_mode": "certificate"}, "requires TRINO_CLIENT_CERT and TRINO_CLIENT_KEY"),
        ({"auth_mode": "certificate", "client_key": "missing.pem"}, "requires TRINO_CLIENT_CERT"),
        ({"auth_mode": "certificate", "client_cert": "missing.pem"}, "requires TRINO_CLIENT_CERT"),
        ({"client_key": "missing.pem"}, "require TRINO_AUTH_MODE=certificate"),
    ],
)
def test_invalid_authentication_modes_fail_when_settings_load(
    overrides: dict[str, object], diagnostic: str
) -> None:
    with pytest.raises(ValidationError, match=diagnostic) as error:
        settings(**overrides)
    assert "hidden.jwt.secret" not in str(error.value)
    assert "hidden-password" not in str(error.value)


def test_certificate_validation_does_not_expose_files_or_contents(tmp_path: Path) -> None:
    certificate = tmp_path / "private-client-cert.pem"
    private_key = tmp_path / "private-client-key.pem"
    certificate.write_text("invalid certificate content")
    for key_exists in (False, True):
        if key_exists:
            private_key.write_text("invalid private key content")
        with pytest.raises(ValidationError, match="accessible PEM files") as error:
            settings(auth_mode="certificate", client_cert=certificate, client_key=private_key)
        assert private_key.name not in str(error.value)
        assert certificate.name not in str(error.value)
        assert "invalid private key content" not in str(error.value)


@pytest.mark.parametrize(
    ("overrides", "diagnostic"),
    [
        ({"auth_mode": "oauth2", "http_scheme": "http"}, "oauth2 authentication requires HTTPS"),
        ({"auth_mode": "oauth2", "password": "oauth-fixture-password"}, "only valid for Basic"),
        ({"auth_mode": "oauth2", "jwt_token": "oauth.fixture.jwt"}, "requires TRINO_AUTH_MODE=jwt"),
        ({"auth_mode": "oauth2", "client_cert": "cert.pem"}, "require TRINO_AUTH_MODE=certificate"),
        ({"oauth2_open_browser": True}, "requires TRINO_AUTH_MODE=oauth2"),
    ],
)
def test_oauth2_requires_https_and_exclusive_settings(
    overrides: dict[str, object], diagnostic: str
) -> None:
    with pytest.raises(ValidationError, match=diagnostic) as error:
        settings(**overrides)
    assert "oauth-fixture-password" not in str(error.value)
    assert "oauth.fixture.jwt" not in str(error.value)


def test_oauth2_browser_is_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRINO_AUTH_MODE", "oauth2")
    config = settings()
    assert config.effective_auth_mode == "oauth2"
    assert config.oauth2_open_browser is False
    assert config.connection_kwargs()["verify"] is True
    assert config.connection_kwargs()["max_attempts"] == 1
    monkeypatch.setenv("TRINO_OAUTH2_OPEN_BROWSER", "true")
    assert settings().oauth2_open_browser is True


@pytest.mark.parametrize(
    ("mode", "driver", "default_host"),
    [
        ("kerberos", KerberosAuthentication, None),
        ("gssapi", GSSAPIAuthentication, "trino.internal"),
    ],
)
def test_negotiate_configuration_selects_official_driver_with_distinct_sql_identity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mode: str,
    driver: type[KerberosAuthentication] | type[GSSAPIAuthentication],
    default_host: str | None,
) -> None:
    monkeypatch.setenv("TRINO_HOST", "trino.internal")
    monkeypatch.setenv("TRINO_USER", "fixture-sql-user")
    monkeypatch.setenv("TRINO_AUTH_MODE", mode)

    auth = Settings().connection_kwargs()["auth"]
    assert isinstance(auth, NegotiateAuth)
    assert auth.mode == mode
    assert auth.delegate == driver(
        service_name="HTTP",
        hostname_override=default_host,
        mutual_authentication=driver.MUTUAL_OPTIONAL,
    )

    ca = tmp_path / "ca.pem"
    ca.touch()
    principal = "fixture-native-principal@TEST.INVALID"
    monkeypatch.setenv("TRINO_KERBEROS_PRINCIPAL", principal)
    monkeypatch.setenv("TRINO_KERBEROS_SERVICE_NAME", "trino")
    monkeypatch.setenv("TRINO_KERBEROS_HOSTNAME_OVERRIDE", "coordinator.test.invalid")
    monkeypatch.setenv("TRINO_KERBEROS_MUTUAL_AUTHENTICATION", "required")
    monkeypatch.setenv("TRINO_KERBEROS_FORCE_PREEMPTIVE", "true")
    monkeypatch.setenv("TRINO_KERBEROS_DELEGATE", "true")
    monkeypatch.setenv("TRINO_CA_BUNDLE", str(ca))

    config = Settings()
    kwargs = config.connection_kwargs()
    assert kwargs["user"] == "fixture-sql-user"
    assert kwargs["verify"] == str(ca)
    auth = kwargs["auth"]
    assert isinstance(auth, NegotiateAuth)
    assert auth.delegate == driver(
        principal=principal,
        service_name="trino",
        hostname_override="coordinator.test.invalid",
        mutual_authentication=driver.MUTUAL_REQUIRED,
        force_preemptive=True,
        delegate=True,
        ca_bundle=str(ca),
    )
    assert principal not in repr(config)
    assert config.redact("auth rejected fixture-native-principal%40TEST.INVALID") == (
        "auth rejected [redacted]"
    )


@pytest.mark.parametrize(
    ("overrides", "problem"),
    [
        (
            {"auth_mode": "kerberos", "http_scheme": "http"},
            "kerberos authentication requires HTTPS",
        ),
        ({"auth_mode": "gssapi", "http_scheme": "http"}, "gssapi authentication requires HTTPS"),
        ({"auth_mode": "jwt", "kerberos_delegate": True}, "TRINO_KERBEROS_* settings require"),
        ({"auth_mode": "gssapi", "kerberos_service_name": "HTTP@host"}, "Kerberos service name"),
        ({"auth_mode": "kerberos", "kerberos_hostname_override": "https://host"}, "hostname"),
        ({"auth_mode": "gssapi", "kerberos_mutual_authentication": "weak"}, "required"),
        ({"auth_mode": "gssapi", "password": "unselected-mode-secret"}, "only valid for Basic"),
    ],
)
def test_negotiate_rejects_mixed_auth_and_invalid_options(
    overrides: dict[str, object], problem: str
) -> None:
    with pytest.raises(ValidationError) as error:
        settings(**overrides)
    assert problem in str(error.value)
    assert "unselected-mode-secret" not in str(error.value)


def test_spooling_selects_one_negotiated_format_and_requires_available_codec(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert settings().connection_kwargs()["encoding"] is None
    assert settings(result_encoding="json").connection_kwargs()["encoding"] == "json"

    def missing_codec(module: str) -> object:
        assert module == "lz4.block"
        raise ImportError("private-native-diagnostic")

    monkeypatch.setattr(config_module, "import_module", missing_codec)
    with pytest.raises(ValidationError, match=r"json\+lz4 is unavailable") as error:
        settings(result_encoding="json+lz4")
    assert "private-native-diagnostic" not in str(error.value)


@pytest.mark.parametrize(
    "origins",
    [
        ["http://storage.example.com"],
        ["https://storage.example.com/bucket"],
        ["https://fixture-storage-private@storage.example.com"],
        ["https://storage.example.com?key=fixture-storage-private"],
        ["https://storage.example.com", "https://STORAGE.example.com:443"],
    ],
)
def test_spooling_requires_distinct_https_origins_without_credentials(origins: list[str]) -> None:
    with pytest.raises(ValidationError, match="distinct HTTPS origins") as error:
        settings(spooling_allowed_origins=origins)
    assert "fixture-storage-private" not in str(error.value)
