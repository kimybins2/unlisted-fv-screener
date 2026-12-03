"""금융위 가이드라인 별첨의 계산 예시를 그대로 재현한다.

가이드라인 표의 숫자는 반올림돼 있어 상대오차 0.2% 안에서 맞으면 일치로 본다.
"""

import pytest

from fvscreen.calibration import Scenario, calibrate_return, fair_value, present_values, shares_at_exit

APPROX = dict(rel=0.002)


# 문단 41~43: ㈜스타트업 최초 인식 (주당 1만 원, 성공확률 24%, 3년, 회수가치 3,000억)
def test_para42_dilution_and_value_per_share():
    shares = shares_at_exit(2_000_000, 0.52)
    assert shares == pytest.approx(4_166_667, abs=1)
    s = Scenario("IPO", 3000e8, 0.24, 3, shares)
    assert s.value_per_share == pytest.approx(72_000, **APPROX)
    assert s.weighted_value == pytest.approx(17_280, **APPROX)


def test_para43_calibrated_return_is_20pct():
    s = Scenario("IPO", 3000e8, 0.24, 3, 4_166_667)
    assert calibrate_return(10_000, [s]) == pytest.approx(0.20, abs=1e-4)


# 문단 44: 중요한 변동이 없으면 같은 투입변수 → 같은 공정가치
def test_para44_no_change_keeps_value():
    s = Scenario("IPO", 3000e8, 0.24, 3, 4_166_667)
    assert fair_value([s], 0.20) == pytest.approx(10_000, **APPROX)


# 문단 45~48: 후속 정상거래로 재보정 → 주당 1만 5천 원
def test_para46_recalibrated_to_15000():
    s = Scenario("IPO", 3750e8, 0.24, 2, 4_166_667)
    assert fair_value([s], 0.20) == pytest.approx(15_000, **APPROX)


# 문단 49~50: 투자자 A가 덜 낙관적일 때 → 2,500 + 10,000 = 12,500원
def test_para49_two_scenarios_12500():
    scenarios = [
        Scenario("최상의 성공", 3750e8, 0.04, 2, 4_166_667),
        Scenario("성공", 3000e8, 0.20, 2, 4_166_667),
    ]
    pvs = [r.present_value for r in present_values(scenarios, 0.20)]
    assert pvs == [pytest.approx(2_500, **APPROX), pytest.approx(10_000, **APPROX)]
    assert fair_value(scenarios, 0.20) == pytest.approx(12_500, **APPROX)


# 사례 A11: ㈜바이오 시리즈A (주당 2만 원, 25%, 5년, 3,000억, 희석률 58.33%) → 기대수익률 20.1%
def test_case_a11_series_a_return():
    shares = shares_at_exit(625_000, 0.5833333)
    assert shares == pytest.approx(1_500_000, rel=1e-4)
    s = Scenario("기술특례상장", 3000e8, 0.25, 5, 1_500_000)
    assert s.weighted_value == pytest.approx(50_000, **APPROX)
    assert calibrate_return(20_000, [s]) == pytest.approx(0.201, abs=5e-4)


# 사례 A21~A22: 시리즈B (주당 5만 원) = 23,076 + 26,924
def test_case_a22_series_b_two_scenarios():
    scenarios = [
        Scenario("성공 1", 3000e8, 0.20, 3, 1_500_000),
        Scenario("성공 2", 3500e8, 0.20, 3, 1_500_000),
    ]
    pvs = [r.present_value for r in present_values(scenarios, 0.201)]
    assert pvs == [pytest.approx(23_076, **APPROX), pytest.approx(26_924, **APPROX)]
    assert calibrate_return(50_000, scenarios) == pytest.approx(0.201, abs=5e-4)


def test_multi_scenario_calibration_round_trip():
    scenarios = [Scenario("a", 500e8, 0.1, 4, 1e6), Scenario("b", 2000e8, 0.05, 6, 1.2e6)]
    r = calibrate_return(7_000, scenarios)
    assert fair_value(scenarios, r) == pytest.approx(7_000, rel=1e-9)


@pytest.mark.parametrize("bad", [
    [Scenario("a", 1e10, 0.7, 3, 1e6), Scenario("b", 1e10, 0.5, 3, 1e6)],  # 확률 합 > 100%
    [Scenario("a", 1e10, 0.5, 0, 1e6)],                                     # 기간 0
])
def test_invalid_inputs(bad):
    with pytest.raises(ValueError):
        fair_value(bad, 0.2)


def test_invalid_dilution():
    with pytest.raises(ValueError):
        shares_at_exit(100, 1.0)
