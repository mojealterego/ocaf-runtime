"""Stable human-facing labels for canonical OCAF roadmap states."""


def readme_status_label(status: str, kind: str) -> str | None:
    """Map only accepted simulation milestones to the visible README label."""
    if kind == "main" and status == "PRODUCTION_ACCEPTED_SIMULATION":
        return "ZROBIONE — ODBIÓR SYMULACYJNY"
    return None
