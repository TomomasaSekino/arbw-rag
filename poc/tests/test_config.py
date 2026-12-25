import pytest
from pydantic import ValidationError

from arbw_poc.config import Settings


BASE = {"database_dsn": "postgresql://example"}


def test_embedding_url_is_loopback_only() -> None:
    with pytest.raises(ValidationError):
        Settings(**BASE, embedding_url="https://example.com")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("model_id", "different/model"),
        ("embedding_dimensions", 768),
    ],
)
def test_generation_condition_is_fixed(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        Settings(database_dsn="postgresql://example", **{field: value})


VALID_BASE = {"database_dsn": "postgresql://example"}


def test_wordpress_timeout_is_configurable_with_a_safe_default() -> None:
    assert Settings(**VALID_BASE).wordpress_timeout_seconds == 60.0
    assert (
        Settings(**VALID_BASE, wordpress_timeout_seconds=90).wordpress_timeout_seconds == 90.0
    )


@pytest.mark.parametrize("value", [0, -1, 181])
def test_wordpress_timeout_rejects_out_of_range_values(value: float) -> None:
    with pytest.raises(ValidationError):
        Settings(**VALID_BASE, wordpress_timeout_seconds=value)


LAN_ENDPOINT = "http://10.0.0.20:11434"
DIGEST = "e" * 64


def test_private_lan_embedding_endpoint_is_accepted() -> None:
    settings = Settings(**VALID_BASE, embedding_url=LAN_ENDPOINT)
    assert str(settings.embedding_url).startswith("http://10.0.0.20:11434")


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://127.0.0.1:11434",
        "http://10.0.0.5:11434",
        "http://172.16.4.9:11434",
        "http://192.168.1.2:11434",
    ],
)
def test_loopback_and_rfc1918_endpoints_are_accepted(endpoint: str) -> None:
    assert Settings(**VALID_BASE, embedding_url=endpoint)


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://8.8.8.8:11434",
        "https://ollama.example.com:11434",
        "http://example.com:11434",
        "http://203.0.113.10:11434",
    ],
)
def test_public_internet_endpoints_are_rejected(endpoint: str) -> None:
    with pytest.raises(ValidationError):
        Settings(**VALID_BASE, embedding_url=endpoint)


def test_embedding_model_digest_must_be_a_full_ollama_digest() -> None:
    assert Settings(**VALID_BASE, embedding_model_digest=DIGEST).embedding_model_digest == DIGEST
    for invalid in ("a" * 40, "not-a-digest", DIGEST.upper()):
        with pytest.raises(ValidationError):
            Settings(**VALID_BASE, embedding_model_digest=invalid)
