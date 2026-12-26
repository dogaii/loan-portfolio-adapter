"""Narrow, opt-in second pass for unresolved status fields. No database or network here."""

import json
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, replace

from adapter.normalizers.rust_processor import RustProcessorError

FIELDS = {"LOAN": "loan_status_code", "PAYMENT": "installment_status"}
CODES = {
    "loan_status_code": ("ACTIVE", "CLOSED"),
    "installment_status": ("OPEN", "PAID"),
}
UNKNOWN = "UNKNOWN"
# A reviewed vocabulary is an input privacy boundary. It assigns no output codes.
# Do not replace it with "all short words" since names can also be short words.
LABELS = frozenset(
    [
        "kapandı",
        "kapandi",
        "kapatıldı",
        "kapatildi",
        "ödendi",
        "odendi",
        "ödenmiş",
        "odenmis",
        "ödenmedi",
        "odenmedi",
        "ongoing",
        "running",
        "outstanding",
        "unpaid",
        "settled",
        "repaid",
        "pending",
        "closed",
        "sürüyor",
        "suruyor",
        "vadesinde",
        "bekliyor",
        "tamamlandı",
        "tamamlandi",
        "resolved",
        "overdue",
    ]
)
# Closure alone does not prove payment. A payment alone does not establish loan closure.
UNCLEAR = {
    "installment_status": {"closed", "kapandı", "kapandi", "kapatıldı", "kapatildi"},
    "loan_status_code": {"ödendi", "odendi", "ödenmiş", "odenmis", "ödenmedi", "odenmedi"},
}


@dataclass(frozen=True, slots=True)
class Decision:
    field: str
    source: str | None
    code: str
    outcome: str
    origin: str = "policy"

    @property
    def cached(self):
        return self.origin in ("memory", "database")


def safe_label(value):
    if type(value) is not str or not 1 <= len(value) <= 40 or not value.isprintable():
        return None
    label = unicodedata.normalize("NFC", value.strip(" "))
    return label if label.casefold() in LABELS else None


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key.")
        result[key] = value
    return result


def parse_answer(field, text):
    if type(text) is not str or len(text) > 256:
        return UNKNOWN, "invalid"
    try:
        data = json.loads(text, object_pairs_hook=unique_keys)
    except (ValueError, RecursionError):
        return UNKNOWN, "invalid"
    if (
        type(data) is not dict
        or set(data) != {"code", "certain"}
        or type(data["certain"]) is not bool
        or type(data["code"]) is not str
        or data["code"] not in (*CODES[field], UNKNOWN)
    ):
        return UNKNOWN, "invalid"
    if not data["certain"] or data["code"] == UNKNOWN:
        return UNKNOWN, "uncertain"
    return data["code"], "mapped"


class StatusSession:
    """Create one instance per portfolio sync. Never share an instance between runs."""

    def __init__(
        self,
        classify: Callable[[str, str], str] | None = None,
        *,
        budget=16,
        lookup: Callable[[str, str], str | None] | None = None,
    ):
        self.classify = classify
        self.budget = budget
        self.lookup = lookup
        self._cache = {}
        self._unavailable = False

    def decide(self, field, value):
        if field not in CODES:
            raise ValueError("Unsupported status field.")
        label = safe_label(value)
        if label is None:
            return Decision(field, None, UNKNOWN, "blocked")
        key = (field, label.casefold())
        if key[1] in UNCLEAR[field]:
            return Decision(field, label, UNKNOWN, "uncertain")
        if self.classify is None:
            return Decision(field, label, UNKNOWN, "disabled")
        if key in self._cache:
            return replace(self._cache[key], source=label, origin="memory")
        if self.lookup is not None:
            code = self.lookup(*key)
            if code in CODES[field]:
                return Decision(field, label, code, "mapped", origin="database")
        if self._unavailable:
            return Decision(field, label, UNKNOWN, "unavailable")
        if len(self._cache) >= self.budget:
            return Decision(field, label, UNKNOWN, "budget")
        try:
            code, outcome = parse_answer(field, self.classify(field, label))
        except (TimeoutError, OSError):
            self._unavailable = True
            code, outcome = UNKNOWN, "unavailable"
        except (ValueError, RecursionError):
            code, outcome = UNKNOWN, "invalid"
        answer = Decision(field, label, code, outcome, origin="model")
        self._cache[key] = answer
        return answer


def review_batch(processor, inputs, results, session, *, decisions=None):
    """Use existing Rust results. Return reviewed rows and decisions for this batch only."""
    output = list(results)
    if decisions is None:
        decisions = {}
    if len(output) != len(inputs):
        raise RustProcessorError("Mismatched Rust row count.")
    retries = []
    for index, (source, row) in enumerate(zip(inputs, output, strict=True)):
        field = FIELDS.get(source["kind"])
        if (
            not isinstance(row, dict)
            or type(row.get("row_number")) is not int
            or row["row_number"] != source["row_number"]
        ):
            raise RustProcessorError("Mismatched Rust row number.")
        errors = row.get("errors")
        if (
            row.get("status") != "INVALID"
            or not field
            or not isinstance(errors, list)
            or len(errors) != 1
            or not isinstance(errors[0], dict)
            or errors[0].get("code") != "UNKNOWN_CATEGORY"
            or errors[0].get("field") != field
        ):
            continue
        result = session.decide(field, source["data"].get(field))
        decisions[index] = result
        if result.outcome == "mapped":
            corrected = {**source, "data": {**source["data"], field: result.code}}
            retries.append((index, corrected))

    if retries:
        checked = list(processor.process_batch([record for _, record in retries]))
        if len(checked) != len(retries):
            raise RustProcessorError("Incomplete Rust recheck.")
        for (index, record), row in zip(retries, checked, strict=True):
            decision = decisions[index]
            if (
                not isinstance(row, dict)
                or type(row.get("row_number")) is not int
                or row["row_number"] != record["row_number"]
            ):
                raise RustProcessorError("Rust recheck order changed.")
            if (
                row.get("status") == "VALID"
                and not row.get("errors")
                and isinstance(row.get("data"), dict)
                and row["data"].get(decision.field) == decision.code
                and row["data"].get("loan_account_number")
                == record["data"].get("loan_account_number")
            ):
                output[index] = row
            else:
                decisions[index] = replace(decision, code=UNKNOWN, outcome="rejected")
    return output, decisions
