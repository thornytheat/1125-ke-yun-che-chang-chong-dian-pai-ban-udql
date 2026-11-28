from .estimation import assess, parse_samples, parse_swaps


def review_capacity(fleet, raw_sessions, raw_swaps, now):
    return assess(fleet, parse_samples(raw_sessions), parse_swaps(raw_swaps), now)


def capacity_evidence(decisions) -> list[dict]:
    return [decision.as_evidence() for _, decision in sorted(decisions.items())]
