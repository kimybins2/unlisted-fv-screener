"""타법인 출자 내역을 가이드라인 기준으로 판정한다.

판정 순서
1. K-IFRS 1109 공정가치 평가 대상인지 거른다 (기말 보유 없음 / 상장주식 / 지분율 20% 이상)
2. 가치변동의 명확한 증거가 있는지 본다 (DART에서 확인 가능한 재무 징후)
3. 원가 사용 사례(자산총액 120억 미만 / 설립 5년 이내 / 취득 2년 이내 / 중요성 미달)에 해당하는지 본다

DART 데이터만으로는 8가지 상황(B5.2.4)을 모두 확인할 수 없으므로,
'원가 측정 가능 후보'는 최종 결론이 아니라 추가 확인이 필요한 1차 판정이다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from enum import Enum

from . import guideline as g


class Status(str, Enum):
    COST_CANDIDATE = "원가 측정 가능 후보"
    FV_REVIEW = "공정가치 평가 검토 필요"
    INSUFFICIENT = "판단 정보 부족"
    EXCLUDED_LISTED = "대상 아님: 상장주식"
    EXCLUDED_INFLUENCE = "대상 아님 추정: 관계·종속기업"
    EXCLUDED_DISPOSED = "대상 아님: 기말 보유 없음"


EXCLUDED = {Status.EXCLUDED_LISTED, Status.EXCLUDED_INFLUENCE, Status.EXCLUDED_DISPOSED}


class Mark(str, Enum):
    MET = "충족"
    NOT_MET = "미충족"
    UNKNOWN = "확인 불가"
    SIGN = "징후"
    NOTE = "참고"


@dataclass
class Reason:
    mark: Mark
    text: str


@dataclass
class Investment:
    """타법인 출자현황 한 줄. 금액은 모두 원 단위로 바꿔 둔다."""

    name: str
    purpose: str = ""
    first_acquired: date | None = None
    first_amount: float | None = None
    shares_end: float | None = None
    stake_end: float | None = None          # %
    book_value_end: float | None = None
    valuation_change: float | None = None   # 당기 평가손익
    investee_total_assets: float | None = None
    investee_net_income: float | None = None
    measurement_date: date | None = None    # 결산기준일


@dataclass
class Context:
    measurement_date: date
    listed_names: set[str] = field(default_factory=set)         # normalize_name 기준
    founded_dates: dict[str, date] = field(default_factory=dict)  # normalize_name 기준
    materiality: float | None = None                             # 원, 없으면 판단 안 함


@dataclass
class Assessment:
    investment: Investment
    status: Status
    reasons: list[Reason]
    founded: date | None = None

    def marks(self, mark: Mark) -> list[str]:
        return [r.text for r in self.reasons if r.mark is mark]


# ---- 값 해석 -------------------------------------------------------------------

def parse_number(value) -> float | None:
    """'1,234', '-1,234', '(1,234)', '△1,234', '-' 같은 DART 표기를 숫자로 바꾼다."""
    if value is None:
        return None
    s = str(value).strip().replace(",", "").replace(" ", "")
    if s in {"", "-", "－", "—", "nan", "None"}:
        return None
    negative = s.startswith(("(", "△", "▲")) or s.startswith("-")
    s = s.strip("()△▲-")
    try:
        n = float(s)
    except ValueError:
        return None
    return -n if negative else n


_DATE = re.compile(r"(\d{4})\D{0,3}(\d{1,2})\D{0,3}(\d{1,2})")


def parse_date(value) -> date | None:
    if not value:
        return None
    m = _DATE.search(str(value))
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def from_dart_row(row: dict, unit: float = 1.0) -> Investment:
    """OpenDART 타법인 출자현황 응답 한 줄 → Investment. unit은 공시 금액 단위(원)."""

    def money(key):
        n = parse_number(row.get(key))
        return None if n is None else n * unit

    return Investment(
        name=str(row.get("inv_prm") or "").strip(),
        purpose=str(row.get("invstmnt_purps") or "").strip(),
        first_acquired=parse_date(row.get("frst_acqs_de")),
        first_amount=money("frst_acqs_amount"),
        shares_end=parse_number(row.get("trmend_blce_qy")),
        stake_end=parse_number(row.get("trmend_blce_qota_rt")),
        book_value_end=money("trmend_blce_acntbk_amount"),
        valuation_change=money("incrs_dcrs_evl_lstmn"),
        investee_total_assets=money("recent_bsns_year_fnnr_sttus_tot_assets"),
        investee_net_income=money("recent_bsns_year_fnnr_sttus_thstrm_ntpf"),
        measurement_date=parse_date(row.get("stlm_dt")),
    )


def add_years(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:  # 2월 29일
        return d.replace(year=d.year + years, day=28)


def _eok(won: float) -> str:
    return f"{won / 1e8:,.1f}억 원"


# ---- 판정 ----------------------------------------------------------------------

def assess(inv: Investment, ctx: Context, normalize=lambda s: s) -> Assessment:
    reasons: list[Reason] = []
    key = normalize(inv.name)
    mdate = inv.measurement_date or ctx.measurement_date
    founded = ctx.founded_dates.get(key)

    # 1. 평가 대상 여부
    if (inv.shares_end in (None, 0)) and (inv.book_value_end in (None, 0)):
        reasons.append(Reason(Mark.NOTE, "기말 보유 수량과 장부가액이 없어 당기 중 처분한 것으로 보입니다."))
        return Assessment(inv, Status.EXCLUDED_DISPOSED, reasons, founded)

    if key in ctx.listed_names:
        reasons.append(Reason(Mark.NOTE, "DART에 종목코드가 있는 상장회사와 이름이 같습니다. 시장가격이 있어 이 가이드라인 대상이 아닙니다. 동명 회사인지 확인하세요."))
        return Assessment(inv, Status.EXCLUDED_LISTED, reasons, founded)

    if inv.stake_end is not None and inv.stake_end >= g.SIGNIFICANT_INFLUENCE_STAKE:
        reasons.append(Reason(
            Mark.NOTE,
            f"기말 지분율 {inv.stake_end:.2f}%로 20% 이상이라 유의적 영향력이 있는 것으로 추정됩니다(K-IFRS 1028). "
            "관계·종속기업이면 지분법이나 연결 대상이고 K-IFRS 1109 공정가치 평가 대상이 아닙니다.",
        ))
        return Assessment(inv, Status.EXCLUDED_INFLUENCE, reasons, founded)

    if "경영" in inv.purpose:
        reasons.append(Reason(Mark.NOTE, f"출자목적이 '{inv.purpose}'입니다. 지분율이 20% 미만이어도 이사 선임권 등으로 유의적 영향력이 있는지 확인하세요."))

    if inv.book_value_end == 0 and (inv.shares_end or 0) > 0:
        reasons.append(Reason(Mark.NOTE, "기말 장부가액이 0입니다. 이미 전액 손상(공정가치 0)으로 처리한 것으로 보입니다."))
    elif inv.shares_end == 0 and (inv.book_value_end or 0) > 0:
        reasons.append(Reason(Mark.NOTE, "기말 수량은 0인데 장부가액이 있습니다. 주식이 아닌 출자금(조합·유한회사 지분 등)일 수 있습니다."))

    # 2. 가치변동 징후
    strong_sign = False
    ta, ni = inv.investee_total_assets, inv.investee_net_income
    if ni is not None and ni < 0:
        if ta and abs(ni) >= ta * 0.5:
            strong_sign = True
            reasons.append(Reason(Mark.SIGN, f"당기순손실({_eok(-ni)})이 자산총액({_eok(ta)})의 절반 이상입니다. 자본잠식 등 재무적 어려움의 징후일 수 있습니다(상황 ①·⑧)."))
        else:
            reasons.append(Reason(Mark.NOTE, f"당기순손실({_eok(-ni)})이 있습니다. 초기기업에는 흔하지만, 계획 대비 손실 규모를 확인하세요."))

    if inv.valuation_change not in (None, 0):
        reasons.append(Reason(Mark.NOTE, f"당기에 평가손익 {_eok(inv.valuation_change)}을 인식했습니다. 회사가 이미 공정가치로 측정한 것으로 보입니다."))

    # 3. 원가 사용 사례
    met = unknown = 0

    if ta is None:
        unknown += 1
        reasons.append(Reason(Mark.UNKNOWN, "피투자회사 자산총액이 공시되지 않았습니다."))
    elif ta < g.ASSET_THRESHOLD:
        met += 1
        reasons.append(Reason(Mark.MET, f"자산총액 {_eok(ta)} < 120억 원"))
    else:
        reasons.append(Reason(Mark.NOT_MET, f"자산총액 {_eok(ta)} ≥ 120억 원"))

    if founded is None:
        unknown += 1
        reasons.append(Reason(Mark.UNKNOWN, "설립일을 찾지 못했습니다. DART에 등록되지 않은 회사일 수 있습니다."))
    elif mdate < add_years(founded, g.YEARS_SINCE_FOUNDED):
        met += 1
        reasons.append(Reason(Mark.MET, f"설립일 {founded} → 측정일 기준 5년 미경과"))
    else:
        reasons.append(Reason(Mark.NOT_MET, f"설립일 {founded} → 측정일 기준 5년 경과"))

    if inv.first_acquired is None:
        unknown += 1
        reasons.append(Reason(Mark.UNKNOWN, "최초 취득일이 공시되지 않았습니다."))
    elif mdate < add_years(inv.first_acquired, g.YEARS_SINCE_ACQUIRED):
        met += 1
        reasons.append(Reason(Mark.MET, f"최초 취득일 {inv.first_acquired} → 측정일 기준 2년 미경과"))
    else:
        reasons.append(Reason(Mark.NOT_MET, f"최초 취득일 {inv.first_acquired} → 측정일 기준 2년 경과"))

    if ctx.materiality is not None and inv.book_value_end is not None:
        if inv.book_value_end < ctx.materiality:
            met += 1
            reasons.append(Reason(Mark.MET, f"장부가액 {_eok(inv.book_value_end)} < 중요성 기준 {_eok(ctx.materiality)}"))
        else:
            reasons.append(Reason(Mark.NOT_MET, f"장부가액 {_eok(inv.book_value_end)} ≥ 중요성 기준 {_eok(ctx.materiality)}"))

    if strong_sign:
        status = Status.FV_REVIEW
    elif met:
        status = Status.COST_CANDIDATE
    elif unknown:
        status = Status.INSUFFICIENT
    else:
        status = Status.FV_REVIEW

    if status is Status.COST_CANDIDATE:
        reasons.append(Reason(Mark.NOTE, "원가 사용 사례에 해당하지만, 8가지 상황(B5.2.4)이 없고 가치변동의 명확한 증거도 없어야 원가를 쓸 수 있습니다. 상세 화면에서 확인하세요."))

    return Assessment(inv, status, reasons, founded)


def assess_all(rows: list[Investment], ctx: Context, normalize=lambda s: s) -> list[Assessment]:
    return [assess(r, ctx, normalize) for r in rows if r.name and r.name not in {"합계", "합 계", "계"}]
