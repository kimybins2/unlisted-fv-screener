"""판정 근거를 문서로 정리한다 (가이드라인의 문서화 항목에 맞춤)."""

from __future__ import annotations

from datetime import date

from . import guideline as g
from .screening import Assessment, Mark


def _eok(won) -> str:
    return "-" if won is None else f"{won / 1e8:,.2f}억 원"


def build_memo(
    a: Assessment,
    investor: str,
    measurement_date: date,
    situations: dict[str, bool],
    situation_notes: str = "",
    unavailable_info: str = "",
    outlook: str = "",
    calibration: dict | None = None,
    materiality_basis: str | None = None,
) -> str:
    inv = a.investment
    hits = [f"{no} {title}" for no, title, _ in g.SITUATIONS if situations.get(no)]
    lines = [
        f"# 비상장주식 공정가치 측정 판단 메모: {inv.name}",
        "",
        f"- 투자회사: {investor}",
        f"- 측정일: {measurement_date}",
        f"- 1차 판정: **{a.status.value}**",
        "",
        "## 1. 기본 정보",
        "",
        "| 항목 | 내용 |",
        "|---|---|",
        f"| 출자목적 | {inv.purpose or '-'} |",
        f"| 최초 취득일 | {inv.first_acquired or '-'} |",
        f"| 최초 취득금액 | {_eok(inv.first_amount)} |",
        f"| 기말 지분율 | {'-' if inv.stake_end is None else f'{inv.stake_end:.2f}%'} |",
        f"| 기말 장부가액 | {_eok(inv.book_value_end)} |",
        f"| 피투자회사 설립일 | {a.founded or '확인 불가'} |",
        f"| 피투자회사 자산총액(최근 사업연도) | {_eok(inv.investee_total_assets)} |",
        f"| 피투자회사 당기순손익(최근 사업연도) | {_eok(inv.investee_net_income)} |",
        f"| 중요성 기준 산정 근거 | {materiality_basis or '적용 안 함'} |",
        "",
        "## 2. 원가 사용 기준 검토",
        "",
    ]
    for r in a.reasons:
        if r.mark in (Mark.MET, Mark.NOT_MET, Mark.UNKNOWN):
            lines.append(f"- [{r.mark.value}] {r.text}")
    lines += ["", "## 3. 가치변동 징후 검토 (K-IFRS 1109 문단 B5.2.4)", ""]
    for no, title, _ in g.SITUATIONS:
        lines.append(f"- [{'해당' if situations.get(no) else '해당 없음'}] {no} {title}")
    signs = a.marks(Mark.SIGN)
    if signs:
        lines += ["", "공시 자료에서 자동으로 찾은 징후:"] + [f"- {s}" for s in signs]
    if situation_notes:
        lines += ["", f"확인 방법과 판단 근거: {situation_notes}"]
    notes = a.marks(Mark.NOTE)
    if notes:
        lines += ["", "## 4. 참고 사항", ""] + [f"- {n}" for n in notes]

    lines += ["", "## 5. 결론", ""]
    if hits or signs:
        lines.append("원가가 공정가치를 나타내지 않을 수 있는 상황이 있어 공정가치 평가가 필요합니다.")
        if hits:
            lines.append("해당 상황: " + ", ".join(hits))
    elif a.status.value == "원가 측정 가능 후보":
        lines.append("원가 사용 사례에 해당하고 가치변동 징후가 확인되지 않아, 원가를 공정가치의 적절한 추정치로 볼 수 있습니다.")
    else:
        lines.append(f"1차 판정({a.status.value})에 따라 추가 검토가 필요합니다.")

    if calibration:
        lines += [
            "",
            "## 6. 보정(Calibration) 결과",
            "",
            f"- 최초 거래가격: 주당 {calibration['price']:,.0f}원",
            f"- 보정으로 역산한 기대수익률: {calibration['implied_return']:.2%}",
            f"- 측정일 주당 공정가치: {calibration['fair_value']:,.0f}원",
            f"- 보유 주식 공정가치: {_eok(calibration['total'])}",
        ]
    lines += [
        "",
        "## 7. 문서화 항목",
        "",
        f"- 향후 전망: {outlook or '(작성 필요)'}",
        f"- 피투자회사로부터 얻을 수 없었던 정보와 이유: {unavailable_info or '(해당 시 작성)'}",
        "",
        "---",
        "이 메모는 금융위원회 「비상장주식에 대한 공정가치 평가 관련 가이드라인」(2020.1.)을 바탕으로 자동 작성한 초안이며, "
        "실제 회계처리 판단을 대체하지 않습니다.",
    ]
    return "\n".join(lines)
