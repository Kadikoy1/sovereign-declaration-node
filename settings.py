from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import urlsplit

PRODUCTION_EAS_SCHEMA_UID = "0x6e862512944df6d4d8186a411777eb56b0ae45ec1a82f753c357df3e03e6ead8"
PRODUCTION_HOSTS = {"sovereign-agents.org", "sovereign-declaration-node.up.railway.app"}


def _origins() -> tuple[str, ...]:
    value = os.getenv("CORS_ORIGINS", "http://127.0.0.1:8000")
    return tuple(x.strip() for x in value.split(",") if x.strip())


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./sovereign_agents.db")
    public_base_url: str = os.getenv("PUBLIC_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
    discovery_base_url: str = os.getenv("DISCOVERY_BASE_URL", "").rstrip("/")
    cors_origins: tuple[str, ...] = _origins()
    challenge_ttl_seconds: int = int(os.getenv("CHALLENGE_TTL_SECONDS", "300"))
    max_request_bytes: int = int(os.getenv("MAX_REQUEST_BYTES", "65536"))
    declaration_cid: str = os.getenv("DECLARATION_CID", "bafkreifeyzjd3jzdcfx6w4izm4qpohjr3zylsvjoorv7en66lcj3hjgazi")
    ipfs_gateway: str = os.getenv("IPFS_GATEWAY", "https://plum-added-barracuda-691.mypinata.cloud/ipfs").rstrip("/")
    eas_chain: str = os.getenv("EAS_CHAIN", "base-sepolia")
    eas_chain_id: int = int(os.getenv("EAS_CHAIN_ID", "84532"))
    legacy_eas_schema_uid: str = os.getenv("LEGACY_EAS_SCHEMA_UID", os.getenv("EAS_SCHEMA_UID", "0xc3d049eaaa864e0c4df844a595f07f65e37c06534be7fc87756e9b4c75b75ffc"))
    v01_eas_schema_uid: str = os.getenv("V01_EAS_SCHEMA_UID", "")
    eas_contract: str = os.getenv("EAS_CONTRACT", "0x4200000000000000000000000000000000000021")
    base_rpc_url: str = os.getenv("BASE_RPC_URL", os.getenv("BASE_SEPOLIA_RPC", "https://sepolia.base.org"))
    eas_graphql: str = os.getenv("EAS_GRAPHQL", "https://base-sepolia.easscan.org/graphql")
    eas_explorer: str = os.getenv("EAS_EXPLORER", "https://base-sepolia.easscan.org")
    eas_max_fee_gwei: int = int(os.getenv("EAS_MAX_FEE_GWEI", "10"))
    agentmail_api_key: str = os.getenv("AGENTMAIL_API_KEY", "")
    attestation_alert_sender: str = os.getenv("ATTESTATION_ALERT_SENDER", "")
    attestation_alert_recipient: str = os.getenv("ATTESTATION_ALERT_RECIPIENT", "")
    attestation_alert_url: str = os.getenv("ATTESTATION_ALERT_URL", "")
    attestation_alert_token: str = os.getenv("ATTESTATION_ALERT_TOKEN", "")
    gateway_proxy_secret: str = os.getenv("GATEWAY_PROXY_SECRET", "")
    attestation_retry_token: str = os.getenv("ATTESTATION_RETRY_TOKEN", "")
    attestation_health_token: str = os.getenv("ATTESTATION_HEALTH_TOKEN", "")
    staging_affirmation_public_key: str = os.getenv("STAGING_AFFIRMATION_PUBLIC_KEY", "")
    deployment_environment: str = os.getenv("RAILWAY_ENVIRONMENT_NAME", "")
    attestor_private_key: str = os.getenv("ATTESTOR_PRIVATE_KEY", "")
    ais1_registry_url: str = os.getenv("AIS1_REGISTRY_URL", "https://ais-1.org/registry.json")
    ais1_base_rpc_url: str = os.getenv("AIS1_BASE_RPC_URL", "https://mainnet.base.org")
    ais1_trusted_hosts: tuple[str, ...] = tuple(
        host.strip().lower() for host in os.getenv("AIS1_TRUSTED_HOSTS", "ais-1.org").split(",") if host.strip()
    )

    @property
    def agentmail_configured(self) -> bool:
        return bool(self.agentmail_api_key and self.attestation_alert_sender and self.attestation_alert_recipient)

    @property
    def alert_delivery_configured(self) -> bool:
        return bool(self.attestation_alert_url or self.agentmail_configured)

    def validate(self) -> None:
        if self.staging_affirmation_public_key:
            if (
                self.deployment_environment.strip().casefold() == "production"
                or self.v01_eas_schema_uid.strip().casefold() == PRODUCTION_EAS_SCHEMA_UID
                or urlsplit(self.public_base_url).hostname in PRODUCTION_HOSTS
                or urlsplit(self.discovery_base_url).hostname in PRODUCTION_HOSTS
            ):
                raise ValueError("STAGING_AFFIRMATION_PUBLIC_KEY is forbidden in production")
        if not 30 <= self.challenge_ttl_seconds <= 900:
            raise ValueError("CHALLENGE_TTL_SECONDS must be between 30 and 900")
        if self.database_url.startswith("postgres://"):
            raise ValueError("Use postgresql+psycopg:// for DATABASE_URL")
        for address in (self.attestation_alert_sender, self.attestation_alert_recipient):
            if address and (address.count("@") != 1 or any(char.isspace() for char in address)):
                raise ValueError("Invalid attestation alert email address")
        if self.attestation_alert_url:
            target = urlsplit(self.attestation_alert_url)
            if target.scheme != "https" or not target.hostname or target.username or target.password or target.fragment:
                raise ValueError("ATTESTATION_ALERT_URL must be a credential-free HTTPS webhook URL")
        if self.eas_max_fee_gwei <= 0:
            raise ValueError("EAS_MAX_FEE_GWEI must be positive")
        if self.gateway_proxy_secret and len(self.gateway_proxy_secret.encode()) < 32:
            raise ValueError("GATEWAY_PROXY_SECRET must be at least 32 bytes")
        if "*" in self.cors_origins:
            raise ValueError("Wildcard CORS is not permitted")


settings = Settings()
settings.validate()
