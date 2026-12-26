"""Optional per-portfolio status review. No model call while holding a DB transaction."""

import os
from dataclasses import replace
from datetime import timedelta
from functools import cached_property

from django.utils import timezone

from ..normalizers.ai_status import (
    LABELS,
    UNKNOWN,
    StatusSession,
    review_batch,
    safe_label,
)
from ..normalizers.ollama_status import MODEL, LocalOllama
from ..normalizers.rust_processor import RustProcessorError
from .models import StatusReview, SyncRun

# Rotate when the prompt, model weights, vocabulary or semantics change.
POLICY = f"{MODEL}:status-v1"
CACHE_LIFETIME = timedelta(hours=24)


class ReviewedProcessor:
    """One instance per locked sync. Retain at most one page and a small vocabulary."""

    def __init__(self, run, processor, classify):
        self.run = run
        self.processor = processor
        self.session = StatusSession(classify, lookup=self._lookup)

    @cached_property
    def _published(self):
        # PostgreSQL returns at most one decision for each eligible field and label.
        # Cache hits never extend the lifetime of the original model response.
        now = timezone.now()
        fresh = (
            StatusReview.objects.filter(
                run__portfolio_id=self.run.portfolio_id,
                run__status=SyncRun.Status.SUCCEEDED,
                policy=POLICY,
                origin="model",
                outcome="mapped",
                cache_key__in=LABELS,
                created_at__gt=now - CACHE_LIFETIME,
                created_at__lte=now,
            )
            .order_by("field", "cache_key", "-created_at", "-pk")
            .distinct("field", "cache_key")
            .values_list("field", "cache_key", "source", "code")
        )
        return {
            (field, key): code
            for field, key, source, code in fresh
            if safe_label(source) and source.casefold() == key
        }

    def _lookup(self, field, key):
        return self._published.get((field, key))

    def _record(self, rows, decisions):
        events = []
        for index, decision in decisions.items():
            reusable = decision.origin == "model" and decision.outcome == "mapped"
            events.append(
                StatusReview(
                    run_id=self.run.pk,
                    row_number=rows[index]["row_number"],
                    field=decision.field,
                    source=decision.source,
                    code=decision.code,
                    outcome=decision.outcome,
                    origin=decision.origin,
                    policy=POLICY,
                    cache_key=decision.source.casefold() if reusable else None,
                )
            )
        if events:
            StatusReview.objects.bulk_create(events, batch_size=500)

    def process_batch(self, inputs):
        rows = list(inputs)
        first = list(self.processor.process_batch(rows))
        # Leave ordinary pages to the existing pipeline, including its protocol checks.
        if not any(isinstance(r, dict) and r.get("status") == "INVALID" for r in first):
            return first
        decisions = {}
        try:
            output, _ = review_batch(self.processor, rows, first, self.session, decisions=decisions)
        except (RustProcessorError, OSError):
            # A failed process or a truncated recheck is not a verified proposal.
            for index, decision in decisions.items():
                if decision.outcome == "mapped":
                    decisions[index] = replace(decision, code=UNKNOWN, outcome="recheck_failed")
            self._record(rows, decisions)
            raise
        self._record(rows, decisions)
        return output


def processor_for_sync(run, processor):
    """Opt in per adapter process. Never read flags, hostnames or ports from an API request."""
    if os.environ.get("TEAMSEC_AI_ENABLED") != "1":
        return processor
    raw = os.environ.get("TEAMSEC_OLLAMA_PORT", "11434")
    if not (raw.isascii() and raw.isdigit() and len(raw) <= 5 and 1 <= int(raw) <= 65535):
        # Treat bad configuration as disabled. Do not silently contact another port.
        return processor
    return ReviewedProcessor(run, processor, LocalOllama(port=int(raw)))
