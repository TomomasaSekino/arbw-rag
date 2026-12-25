from functools import lru_cache
import ipaddress

from pydantic import AnyHttpUrl, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .generation import DIGEST_PATTERN, FIXED_DIMENSIONS, FIXED_MODEL_ID
from .wordpress import DEFAULT_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS


# RFC1918 only. ipaddress marks several IANA special-purpose ranges private,
# including the documentation blocks, which are not a LAN this PoC may reach.
PRIVATE_LAN_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("fd00::/8"),
)


def _in_private_lan(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return any(address in network for network in PRIVATE_LAN_NETWORKS)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ARBW_", env_file=".env", extra="ignore")

    database_dsn: str
    embedding_url: AnyHttpUrl = "http://127.0.0.1:11434"
    embedding_timeout_seconds: float = Field(default=10.0, gt=0, le=30)
    model_id: str = FIXED_MODEL_ID
    # The pinned Ollama manifest digest. Supplied per host through
    # runtime.env so no host-specific identity is stored in the repository.
    embedding_model_digest: str = ""
    embedding_dimensions: int = FIXED_DIMENSIONS
    wordpress_base_url: AnyHttpUrl | None = None
    wordpress_timeout_seconds: float = Field(
        default=DEFAULT_TIMEOUT_SECONDS, gt=0, le=MAX_TIMEOUT_SECONDS
    )
    wordpress_username: str | None = None
    wordpress_app_password: str | None = None
    chunk_size: int = Field(default=800, ge=100, le=16_000)
    chunk_overlap: int = Field(default=0, ge=0)
    search_limit: int = Field(default=5, ge=5, le=20)

    @field_validator("model_id")
    @classmethod
    def model_id_must_match_fixed_condition(cls, value: str) -> str:
        if value != FIXED_MODEL_ID:
            raise ValueError("model_id must match the fixed PoC condition")
        return value

    @field_validator("embedding_model_digest")
    @classmethod
    def digest_must_be_a_full_ollama_digest(cls, value: str) -> str:
        if value and not DIGEST_PATTERN.fullmatch(value):
            raise ValueError(
                "embedding_model_digest must be 64 lowercase hex characters"
            )
        return value

    @field_validator("embedding_dimensions")
    @classmethod
    def dimensions_must_match_fixed_condition(cls, value: int) -> int:
        if value != FIXED_DIMENSIONS:
            raise ValueError("embedding_dimensions must match the fixed PoC condition")
        return value

    @field_validator("embedding_url")
    @classmethod
    def embedding_endpoint_must_be_private(cls, value: AnyHttpUrl) -> AnyHttpUrl:
        """Ollama runs on kuro-pc over the private LAN.

        The endpoint must be an IP literal so no name resolution can move it,
        and it must be loopback or RFC1918. A public Internet endpoint would
        send article text off the local network and is refused.
        """
        try:
            address = ipaddress.ip_address(value.host or "")
        except ValueError as exc:
            raise ValueError(
                "embedding_url must use a private LAN IP address, not a hostname"
            ) from exc
        if not (address.is_loopback or _in_private_lan(address)):
            raise ValueError("embedding_url must not point at the public Internet")
        return value

    def validate_chunking(self) -> None:
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("chunk_overlap must be smaller than chunk_size")


@lru_cache
def get_settings() -> Settings:
    settings = Settings()  # type: ignore[call-arg]
    settings.validate_chunking()
    return settings
