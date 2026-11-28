from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True, slots=True)
class ChargeSample:
    coach: str
    duty: str
    bay: str
    start: int
    ending: int
    delivered_kwh: Decimal
    soc_before: float
    soc_after: float
    verified: bool
    booked: int

    @property
    def rise_pct(self) -> float:
        return self.soc_after - self.soc_before

    def implied_capacity(self) -> Decimal:
        return self.delivered_kwh * 100 / Decimal(str(self.rise_pct))


@dataclass(frozen=True, slots=True)
class PackSwap:
    coach: str
    at: int


@dataclass(frozen=True, slots=True)
class CapacityDecision:
    coach: str
    nameplate_kwh: Decimal
    capacity_kwh: Decimal
    source: str
    qualified: int
    confirmations: int
    spread_kwh: Decimal
    estimates: tuple[Decimal, ...]

    @property
    def manual(self) -> bool:
        return self.source == "人工点验"

    def as_evidence(self) -> dict:
        return {"coach": self.coach, "nameplate_kwh": float(self.nameplate_kwh),
                "capacity_kwh": float(self.capacity_kwh), "source": self.source,
                "qualified": self.qualified, "confirmations": self.confirmations,
                "spread_kwh": float(self.spread_kwh),
                "estimates_kwh": [float(item) for item in self.estimates]}
