"""보정(Calibration)을 이용한 단순 시나리오 분석.

금융위원회 「투자대상이 비상장주식인 경우의 공정가치 평가 가이드라인」(2020.1.)
문단 9~20(보정), 23~33(기대현재가치기법·시나리오 접근법), 41~50(측정 사례)을 구현한다.

흐름
1. 최초 인식시점: 거래가격 = 공정가치라고 보고, 모델 결과가 거래가격과 같아지도록
   관측할 수 없는 투입변수(여기서는 기대수익률)를 역산한다. → calibrate_return
2. 후속 측정일: 역산한 투입변수를 출발점으로, 바뀐 상황(회수가치·확률·기간 등)을
   반영해 공정가치를 다시 계산한다. → fair_value
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Scenario:
    """회수(Exit) 시나리오 하나. 실패 시나리오(회수액 0)는 넣지 않아도 된다."""

    name: str
    exit_value: float        # 회수시점의 예상 기업가치(원)
    probability: float       # 발생 확률 (0~1)
    years: float             # 측정일부터 회수까지 예상 기간(년)
    shares_at_exit: float    # 회수시점의 예상 총발행주식수(완전 희석 기준)

    @property
    def value_per_share(self) -> float:
        return self.exit_value / self.shares_at_exit

    @property
    def weighted_value(self) -> float:
        return self.value_per_share * self.probability


def shares_at_exit(current_shares: float, dilution: float) -> float:
    """희석률 = 추가 발행 예상 주식수 ÷ 회수시점 총발행주식수 (가이드라인 문단 42).

    따라서 회수시점 주식수 = 현재 주식수 ÷ (1 - 희석률).
    """
    if not 0 <= dilution < 1:
        raise ValueError("희석률은 0 이상 1 미만이어야 합니다.")
    return current_shares / (1 - dilution)


@dataclass(frozen=True)
class ScenarioResult:
    scenario: Scenario
    present_value: float


def present_values(scenarios: list[Scenario], required_return: float) -> list[ScenarioResult]:
    return [
        ScenarioResult(s, s.weighted_value / (1 + required_return) ** s.years)
        for s in scenarios
    ]


def fair_value(scenarios: list[Scenario], required_return: float) -> float:
    """주당 공정가치 = Σ (주당 회수가치 × 확률) ÷ (1 + 기대수익률)^기간."""
    _validate(scenarios)
    return sum(r.present_value for r in present_values(scenarios, required_return))


def calibrate_return(price: float, scenarios: list[Scenario], lo: float = -0.99, hi: float = 10.0) -> float:
    """모델 결과가 거래가격(price)과 같아지는 기대수익률을 구한다 (가이드라인 문단 9, 43).

    시나리오가 하나면 닫힌 식으로, 여러 개면 이분법으로 푼다.
    """
    _validate(scenarios)
    if price <= 0:
        raise ValueError("거래가격은 0보다 커야 합니다.")

    if len(scenarios) == 1:
        s = scenarios[0]
        return (s.weighted_value / price) ** (1 / s.years) - 1

    f = lambda r: fair_value(scenarios, r) - price  # noqa: E731  r이 커질수록 감소
    if f(lo) < 0 or f(hi) > 0:
        raise ValueError("주어진 시나리오로는 거래가격을 설명하는 기대수익률을 찾을 수 없습니다.")
    for _ in range(200):
        mid = (lo + hi) / 2
        if f(mid) > 0:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def _validate(scenarios: list[Scenario]) -> None:
    if not scenarios:
        raise ValueError("시나리오가 하나 이상 필요합니다.")
    total = sum(s.probability for s in scenarios)
    if total > 1 + 1e-9:
        raise ValueError(f"성공 시나리오 확률의 합({total:.0%})이 100%를 넘습니다.")
    for s in scenarios:
        if s.exit_value < 0 or s.shares_at_exit <= 0 or s.years <= 0:
            raise ValueError(f"'{s.name}' 시나리오의 입력값을 확인하세요.")
