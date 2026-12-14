"""Identity resolution: provider identifiers -> internal entity IDs (data-model.md, §6).

Today a provider ID either maps to a known entity (via `external_ids`) or creates a new
one. Cross-provider matching rules (e.g. linking an OpenF1 driver number to a Jolpica
driver) plug in here with the OpenF1 adapter (APEX-012).
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from apex_core.domain.f1.enums import EntityType
from apex_core.domain.f1.schemas import SourceRef
from apex_core.infrastructure.database.models import ExternalId, Provider


class IdentityResolver:
    def __init__(self, db: Session) -> None:
        self._db = db
        self._providers: dict[str, int] = {}
        self._maps: dict[tuple[int, EntityType], dict[tuple[str, str], int]] = {}

    def provider_id(self, slug: str) -> int:
        if slug not in self._providers:
            provider_id = self._db.scalar(select(Provider.id).where(Provider.slug == slug))
            if provider_id is None:
                raise LookupError(f"unknown provider {slug!r}; is the providers table seeded?")
            self._providers[slug] = provider_id
        return self._providers[slug]

    def _map(self, provider_id: int, entity_type: EntityType) -> dict[tuple[str, str], int]:
        key = (provider_id, entity_type)
        if key not in self._maps:
            rows = self._db.execute(
                select(ExternalId.external_id, ExternalId.scope, ExternalId.entity_id).where(
                    ExternalId.provider_id == provider_id, ExternalId.entity_type == entity_type
                )
            )
            self._maps[key] = {(ext, scope): entity_id for ext, scope, entity_id in rows}
        return self._maps[key]

    def resolve(self, entity_type: EntityType, ref: SourceRef) -> int | None:
        mapping = self._map(self.provider_id(ref.provider), entity_type)
        return mapping.get((ref.external_id, ref.scope))

    def link(self, entity_type: EntityType, ref: SourceRef, entity_id: int) -> None:
        """Record that `ref` identifies `entity_id` (idempotent)."""
        provider_id = self.provider_id(ref.provider)
        mapping = self._map(provider_id, entity_type)
        existing = mapping.get((ref.external_id, ref.scope))
        if existing == entity_id:
            return
        if existing is not None:
            raise ValueError(
                f"{ref.provider} {entity_type} {ref.external_id!r} already maps to "
                f"{existing}, not {entity_id}"
            )
        self._db.add(
            ExternalId(
                provider_id=provider_id,
                entity_type=entity_type,
                external_id=ref.external_id,
                scope=ref.scope,
                entity_id=entity_id,
            )
        )
        mapping[(ref.external_id, ref.scope)] = entity_id
