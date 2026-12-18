"""Canonical protocol registry loader (crux-vault/registry.yaml)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .schemas.identity import CanonicalAsset, build_tradoor_deep_link, to_checksum_address


class ProxyContractSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    label: str
    chain_id: str
    address: str


class ProtocolDependencySpec(BaseModel):
    """Typed cross-protocol contagion dependency declared in registry.yaml."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    source_node: str
    dependency_type: str
    exposure_weight: float = Field(..., gt=0.0, le=1.0)
    evidence_note: str


class ProtocolEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    slug: str = Field(..., pattern=r"^[a-z0-9-]+$")
    name: str
    category: str
    tier: str
    chain_id: str
    token_address: str
    proxy_contracts: list[ProxyContractSpec] = Field(default_factory=list)
    solana_program_id: str | None = None
    defillama_slug: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9._-]*$")
    coingecko_id: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9._-]*$")
    github_repo: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    snapshot_space: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._-]+$")
    discourse_url: str | None = None
    tally_slug: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._-]+$")
    tradoor_market: str | None = None
    cex_symbol: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
    hyperliquid_coin: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,24}$")
    expected_decimals: int | None = None
    is_lst_lrt: bool = False
    dependencies: list[ProtocolDependencySpec] = Field(default_factory=list)

    @field_validator(
        "defillama_slug",
        "coingecko_id",
        "github_repo",
        "snapshot_space",
        "tally_slug",
        "cex_symbol",
    )
    @classmethod
    def _reject_path_traversal(cls, value: str | None) -> str | None:
        if value is not None and ".." in value:
            raise ValueError("Path traversal sequence '..' is not allowed")
        return value

    def to_canonical_asset(self, decimals_override: int | None = None) -> CanonicalAsset:
        return CanonicalAsset(
            protocol_slug=self.slug,
            chain_id=self.chain_id,
            token_address=self.token_address,
            decimals=decimals_override if decimals_override is not None else self.expected_decimals,
            tradoor_deep_link=build_tradoor_deep_link(self.tradoor_market),
        )


def load_registry(vault_dir: Path | str = Path("crux-vault")) -> dict[str, ProtocolEntry]:
    reg_path = Path(vault_dir) / "registry.yaml"
    raw: dict[str, Any] = yaml.safe_load(reg_path.read_text(encoding="utf-8"))
    entries = [ProtocolEntry.model_validate(item) for item in raw.get("protocols", [])]
    return {e.slug: e for e in entries}


def append_protocol_to_registry(
    entry: ProtocolEntry,
    vault_dir: Path | str = Path("crux-vault"),
) -> ProtocolEntry:
    """Validate canonical uniqueness (V1.2) and persist a new protocol entry into registry.yaml."""
    norm_addr = entry.token_address.strip()
    if entry.chain_id.startswith("eip155:") and norm_addr.startswith("0x"):
        norm_addr = to_checksum_address(norm_addr)
    normalized = entry.model_copy(update={"token_address": norm_addr})
    normalized.to_canonical_asset()

    reg_path = Path(vault_dir) / "registry.yaml"
    raw: dict[str, Any] = yaml.safe_load(reg_path.read_text(encoding="utf-8")) or {}
    existing_items: list[dict[str, Any]] = list(raw.get("protocols", []))
    existing_entries = [ProtocolEntry.model_validate(item) for item in existing_items]

    for ex in existing_entries:
        if ex.slug == normalized.slug:
            raise ValueError(f"Protocol slug '{normalized.slug}' already exists in registry.")
        if ex.chain_id == normalized.chain_id and ex.token_address.lower() == normalized.token_address.lower():
            raise ValueError(
                f"Canonical asset ({normalized.chain_id}, {normalized.token_address}) already registered under '{ex.slug}'."
            )

    dumped = normalized.model_dump(exclude_none=True)
    if not dumped.get("proxy_contracts"):
        dumped.pop("proxy_contracts", None)
    if not dumped.get("dependencies"):
        dumped.pop("dependencies", None)
    if not dumped.get("is_lst_lrt"):
        dumped.pop("is_lst_lrt", None)

    existing_items.append(dumped)
    raw["protocols"] = existing_items
    rendered = yaml.safe_dump(raw, sort_keys=False, allow_unicode=True)
    tmp_path = reg_path.with_suffix(".yaml.tmp")
    tmp_path.write_text(rendered, encoding="utf-8")
    tmp_path.replace(reg_path)
    return normalized
