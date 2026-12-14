"""Ingestion pipeline: persist adapter batches as canonical, provenance-linked rows (APEX-015)."""

from apex_core.ingestion.pipeline import IngestionPipeline
from apex_core.ingestion.report import IngestionReport

__all__ = ["IngestionPipeline", "IngestionReport"]
