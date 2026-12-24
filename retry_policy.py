"""Deterministic safety policy for AI-proposed Jenkins remediation."""
from __future__ import annotations

import math
from typing import Any


RETRYABLE_RESULTS = {"FAILURE", "UNSTABLE"}
RETRY_ACTION = "RETRY_BUILD"
MANUAL_ACTION = "MANUAL_REVIEW"


def choose_remediation(
    analysis: dict[str, Any],
    *,
    build_result: str,
    job_name: str,
    job_is_parameterized: bool,
    allowed_jobs: set[str],
    minimum_confidence: float = 0.85,
) -> tuple[str, str]:
    """Return an allowlisted action; model output alone never authorizes a retry."""
    result = (build_result or "").upper()
    if result not in RETRYABLE_RESULTS:
        return MANUAL_ACTION, f"Build result {result or 'UNKNOWN'} is not eligible for retry."

    if job_name not in allowed_jobs:
        return MANUAL_ACTION, "This Jenkins job is not in the explicit retry allowlist."

    if job_is_parameterized:
        return MANUAL_ACTION, "Parameterized jobs are excluded from the first retry implementation."

    category = str(analysis.get("failure_category", "UNKNOWN")).upper()
    if category != "INFRASTRUCTURE":
        return MANUAL_ACTION, "The analysis does not classify this as an infrastructure failure."

    try:
        confidence = float(analysis.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0

    if not math.isfinite(confidence) or confidence < minimum_confidence:
        return MANUAL_ACTION, (
            f"Analysis confidence {confidence:.2f} is below the "
            f"{minimum_confidence:.2f} retry threshold."
        )

    if analysis.get("retry_safe") is not True:
        return MANUAL_ACTION, "The analyzer did not identify a retry as safe."

    evidence = analysis.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        return MANUAL_ACTION, "No concrete log evidence was supplied for the retry proposal."

    return (
        RETRY_ACTION,
        "One human-approved retry is permitted for this allowlisted, non-parameterized "
        "job because the analysis indicates a transient infrastructure failure.",
    )
