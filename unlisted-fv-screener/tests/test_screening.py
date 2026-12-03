import io
import json
import zipfile
from datetime import date
from pathlib import Path

import pytest

from fvscreen.dart import DartError, check_status, normalize_name, parse_corp_codes, search_corps
from fvscreen.report import build_memo
from fvscreen.screening import (
    Context, Investment, Mark, Status, add_years, assess, assess_all, from_dart_row, parse_date, parse_number,
)

DEMO = Path(__file__).resolve().parent.parent / "data" / "demo.json"
M_DATE = date(2025, 12, 31)


def inv(**kw):
    base = dict(name="테스트(주)", purpose="단순투자", shares_end=100, stake_end=5.0, book_value_end=1e8)
    base.update(kw)
    return Investment(**base)


def ctx(**kw):
    return Context(measurement_date=M_DATE, **kw)


# ---- 값 해석 ----

@pytest.mark.parametrize("raw,expected", [
    ("1,234", 1234), ("-1,234", -1234), ("(1,234)", -1234), ("△500", -500), ("-", None), ("", None), (None, None), ("12.5", 12.5),
])
def test_parse_number(raw, expected):
    assert parse_number(raw) == expected


@pytest.mark.parametrize("raw,expected", [
    ("2024.06.10", date(2024, 6, 10)), ("2024-06-10", date(2024, 6, 10)), ("20240610", date(2024, 6, 10)),
    ("2024년 6월 10일", date(2024, 6, 10)), ("-", None), ("", None),
])
def test_parse_date(raw, expected):
    assert parse_date(raw) == expected


def test_add_years_leap_day():
    assert add_years(date(2024, 2, 29), 2) == date(2026, 2, 28)


def test_from_dart_row_applies_unit():
    row = {"inv_prm": "가(주)", "trmend_blce_acntbk_amount": "3,000", "recent_bsns_year_fnnr_sttus_tot_assets": "6,500",
           "frst_acqs_de": "2024.06.10", "trmend_blce_qota_rt": "8.50", "stlm_dt": "2025-12-31"}
    i = from_dart_row(row, unit=1_000_000)
    assert i.book_value_end == 3_000_000_000
    assert i.investee_total_assets == 6_500_000_000
    assert i.stake_end == 8.5
    assert i.measurement_date == M_DATE


# ---- 평가 대상 거르기 ----

def test_disposed_excluded():
    assert assess(inv(shares_end=None, book_value_end=None), ctx()).status is Status.EXCLUDED_DISPOSED


def test_listed_excluded():
    a = assess(inv(name="(주)상장사"), ctx(listed_names={"상장사"}), normalize_name)
    assert a.status is Status.EXCLUDED_LISTED


@pytest.mark.parametrize("stake,excluded", [(19.99, False), (20.0, True), (51.0, True)])
def test_significant_influence_threshold(stake, excluded):
    a = assess(inv(stake_end=stake, investee_total_assets=50e8), ctx())
    assert (a.status is Status.EXCLUDED_INFLUENCE) is excluded


def test_management_purpose_flagged_below_20pct():
    a = assess(inv(purpose="경영참여", stake_end=15, investee_total_assets=50e8), ctx())
    assert any("유의적 영향력" in t for t in a.marks(Mark.NOTE))


# ---- 원가 사용 기준 ----

def test_asset_threshold_boundary():
    below = assess(inv(investee_total_assets=119.99e8), ctx())
    at = assess(inv(investee_total_assets=120e8, first_acquired=date(2015, 1, 1)), ctx(founded_dates={"테스트(주)": date(2000, 1, 1)}))
    assert below.status is Status.COST_CANDIDATE
    assert at.status is Status.FV_REVIEW


def test_two_years_since_acquisition_boundary():
    c = ctx(founded_dates={"테스트(주)": date(2000, 1, 1)})
    within = assess(inv(investee_total_assets=500e8, first_acquired=date(2024, 1, 1)), c)
    exact = assess(inv(investee_total_assets=500e8, first_acquired=date(2023, 12, 31)), c)
    assert within.status is Status.COST_CANDIDATE
    assert exact.status is Status.FV_REVIEW  # 정확히 2년 경과 → 미충족


def test_founded_within_five_years():
    a = assess(inv(investee_total_assets=500e8, first_acquired=date(2015, 1, 1)), ctx(founded_dates={"테스트(주)": date(2021, 6, 1)}))
    assert a.status is Status.COST_CANDIDATE


def test_materiality():
    base = dict(investee_total_assets=500e8, first_acquired=date(2015, 1, 1), book_value_end=5e8)
    c = dict(founded_dates={"테스트(주)": date(2000, 1, 1)})
    assert assess(inv(**base), ctx(**c)).status is Status.FV_REVIEW
    assert assess(inv(**base), ctx(materiality=10e8, **c)).status is Status.COST_CANDIDATE


def test_unknowns_give_insufficient():
    a = assess(inv(first_acquired=date(2015, 1, 1)), ctx())
    assert a.status is Status.INSUFFICIENT
    assert len(a.marks(Mark.UNKNOWN)) == 2


def test_large_loss_overrides_cost_criteria():
    a = assess(inv(investee_total_assets=40e8, investee_net_income=-25e8, first_acquired=date(2025, 1, 1)), ctx())
    assert a.status is Status.FV_REVIEW
    assert a.marks(Mark.SIGN)


def test_small_loss_is_only_note():
    a = assess(inv(investee_total_assets=40e8, investee_net_income=-5e8), ctx())
    assert a.status is Status.COST_CANDIDATE
    assert not a.marks(Mark.SIGN)


def test_total_rows_skipped():
    rows = [inv(name="합 계"), inv(name="합계"), inv(name="가(주)", investee_total_assets=1e8)]
    assert [a.investment.name for a in assess_all(rows, ctx())] == ["가(주)"]


# ---- 데모 데이터 전체 ----

def test_demo_end_to_end():
    d = json.loads(DEMO.read_text(encoding="utf-8"))
    c = Context(
        measurement_date=parse_date(d["measurement_date"]),
        listed_names={normalize_name(n) for n in d["listed"]},
        founded_dates={normalize_name(k): parse_date(v) for k, v in d["founded"].items()},
    )
    got = {a.investment.name: a.status for a in assess_all([from_dart_row(r, d["unit"]) for r in d["list"]], c, normalize_name)}
    assert got == {
        "(주)에이아이랩": Status.COST_CANDIDATE,
        "그린배터리(주)": Status.FV_REVIEW,
        "바이오넥스트(주)": Status.FV_REVIEW,
        "가상반도체(주)": Status.EXCLUDED_LISTED,
        "스마트물류(주)": Status.EXCLUDED_INFLUENCE,
        "핀테크원(주)": Status.INSUFFICIENT,
        "로보틱스랩(주)": Status.COST_CANDIDATE,
        "퓨처모빌리티(주)": Status.EXCLUDED_DISPOSED,
    }


# ---- DART 응답 해석 ----

def _corp_zip(xml: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("CORPCODE.xml", xml)
    return buf.getvalue()


def test_parse_corp_codes_and_search():
    xml = """<result>
    <list><corp_code>00000001</corp_code><corp_name>가나다전자</corp_name><stock_code>123456</stock_code></list>
    <list><corp_code>00000002</corp_code><corp_name>가나다랩</corp_name><stock_code> </stock_code></list>
    <list><corp_code>00000003</corp_code><corp_name>가나다전자서비스</corp_name><stock_code>654321</stock_code></list>
    </result>"""
    corps = parse_corp_codes(_corp_zip(xml))
    assert [c.is_listed for c in corps] == [True, False, True]
    assert [c.corp_code for c in search_corps(corps, "가나다전자")] == ["00000001", "00000003"]
    assert [c.corp_code for c in search_corps(corps, "가나다")] == ["00000001", "00000003"]  # 상장사만


def test_normalize_name():
    assert normalize_name("(주)가나다") == normalize_name("주식회사 가나다") == normalize_name("가나다㈜") == "가나다"


def test_check_status_raises_with_message():
    assert check_status({"status": "000", "list": []})["list"] == []
    with pytest.raises(DartError, match="조회된 데이터가 없습니다"):
        check_status({"status": "013"})


# ---- 메모 ----

def test_memo_contains_required_sections():
    a = assess(inv(investee_total_assets=50e8, first_acquired=date(2025, 1, 1)), ctx())
    memo = build_memo(a, "투자사", M_DATE, {"⑦": True}, calibration={"price": 10000, "implied_return": 0.2, "fair_value": 15000, "total": 1.5e6})
    for part in ["원가 사용 기준 검토", "B5.2.4", "[해당] ⑦", "공정가치 평가가 필요합니다", "보정(Calibration) 결과", "20.00%"]:
        assert part in memo
