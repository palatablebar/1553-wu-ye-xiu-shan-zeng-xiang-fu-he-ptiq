from dataclasses import dataclass
from ..change_scorecard.contracts import Prediction

RISK_MODE = True


@dataclass(frozen=True, slots=True)
class Verification:
    method: str
    parameters: tuple
    size: int
    positives: int | None

    def __post_init__(self):
        if self.size < 0 or self.positives is not None and not 0 <= self.positives <= self.size:
            raise ValueError('校准回查计数失衡')


@dataclass(frozen=True, slots=True)
class Assessment:
    raw: Prediction
    estimate: float
    lower: float | None
    upper: float | None
    uncertain: bool


@dataclass(frozen=True, slots=True)
class CalibrationRow:
    index: int
    predicted: float | None
    observed: float | None
    count: int


@dataclass(frozen=True, slots=True)
class ModelReport:
    status: str
    count: int
    mae: float | None
    error: float | None
    buckets: tuple[CalibrationRow, ...]
    auxiliary: int | float | None


ORIGINAL_SCORECARD = '全场校准评分'
ZONED_SCORECARD = '作业区校准评分'


@dataclass(frozen=True, slots=True)
class ZoneCalibration:
    zone: str
    size: int
    positives: int
    negatives: int
    verification: Verification
    supported: bool
    reason: str


@dataclass(frozen=True, slots=True)
class ZoneMissRow:
    zone: str
    mature: int
    confirmed_positive: int
    original_miss: int
    zoned_miss: int
    delta: int


@dataclass(frozen=True, slots=True)
class ScorecardDecision:
    selected: str
    qualified: bool
    total_original_miss: int
    total_zoned_miss: int
    site_drop: int
    blocking_zones: tuple[str, ...]
    fallback_zones: tuple[str, ...]
    zone_rows: tuple[ZoneMissRow, ...]
    zones: tuple[ZoneCalibration, ...]
    reason: str

    def version_token(self):
        return ZONED_SCORECARD if self.selected == ZONED_SCORECARD else ORIGINAL_SCORECARD
