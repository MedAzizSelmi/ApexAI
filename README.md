# ADR-0005: Provider-independent data layer with provenance and license metadata

- **Status:** Accepted (implementation planned for Epic 1)
- **Date:** 2026-12-14

## Context

Apex AI aims for full F1 coverage on a near-zero budget, relying on public sources such as OpenF1, Jolpica and FastF1. These sources differ in coverage (detailed timing and telemetry is mostly available for recent seasons only), in rate limits, in response formats and in **terms of use**, and some are restricted to non-commercial use. Sources can disagree, change or disappear. If the application depended directly on any one provider's format, it would be fragile and would hide licensing risk.

## Decision

- Each provider gets its own **adapter** in `apex_core.infrastructure.providers`.
- All adapters output the same **canonical Apex data model**. No other part of the application reads provider-specific formats.
- The ingestion pipeline runs in fixed steps: **fetch → validate → normalize → deduplicate → persist → publish events → analyze**.
- Every imported record stores **provenance metadata**: provider, external ID, retrieval time, original event time (when known), schema version, **license / usage classification** and data-quality status.
- Data quality is explicit: records are marked as confirmed, estimated, missing, conflicting or stale. When two providers disagree, the discrepancy is recorded rather than silently resolved.
- Adapters respect provider rate limits, using Redis-backed caching and throttling.
- The project is developed for non-commercial use under each provider's terms. **Before any commercial use, appropriate data licenses must be obtained**, or providers must be replaced through new adapters.

## Consequences

- Providers can be added or swapped without touching the domain, analytics or AI layers.
- Every answer can show where its data came from and how reliable it is.
- Licensing exposure stays visible and can be audited per record.
- Canonical models and mapping code add upfront work for each provider.
- Storing raw responses must respect each provider's retention and redistribution terms.

## Alternatives considered

- **Calling provider APIs directly from services:** fastest to start, but it couples the whole system to unstable external formats and hides license constraints.
- **Picking a single provider:** no single free source covers results, timing, telemetry and documents across all eras.
