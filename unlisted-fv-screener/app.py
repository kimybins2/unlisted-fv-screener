"""비상장주식 공정가치 스크리너 - Streamlit 앱.

실행: streamlit run app.py

데이터를 가져오는 방법은 세 가지다.
- 데모: 가상 회사 예시 데이터
- 붙여넣기: 앱이 만든 OpenDART 주소를 내 브라우저로 열고, 결과를 복사해 붙여 넣는다.
  해외 서버(Streamlit Community Cloud 등)에서는 OpenDART 접속이 막히기 때문에 쓰는 방식이다.
- 자동 조회: 국내에서 실행할 때 서버가 직접 OpenDART를 호출한다.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import importlib

import pandas as pd
import streamlit as st

import fvscreen.calibration
import fvscreen.dart
import fvscreen.guideline
import fvscreen.report
import fvscreen.screening

# Streamlit Cloud는 GitHub에서 fvscreen 파일이 바뀌어도 메모리에 있는 예전 모듈을 계속 쓸 때가 있다.
# 그러면 새 app.py가 새 함수를 못 찾아 ImportError가 나므로, 실행할 때마다 다시 읽는다(의존 순서대로).
for _m in (fvscreen.guideline, fvscreen.calibration, fvscreen.screening, fvscreen.dart, fvscreen.report):
    importlib.reload(_m)

from fvscreen import guideline as g
from fvscreen.calibration import Scenario, calibrate_return, fair_value, shares_at_exit
from fvscreen.dart import (
    REPORT_CODES, DartClient, DartError, build_name_index, build_url, normalize_name, parse_corp_codes,
    guess_unit, parse_company_pastes, parse_pasted, search_corps,
)
from fvscreen.report import build_memo
from fvscreen.screening import EXCLUDED, Context, Mark, Status, assess_all, from_dart_row, parse_date

DATA_DIR = Path(__file__).parent / "data"
DEMO = DATA_DIR / "demo.json"
UNITS = {"자동 판단": None, "백만원": 1_000_000, "천원": 1_000, "원": 1}
# 실무에서 흔히 쓰는 벤치마크와 비율의 출발점(회사 상황에 맞게 조정)
MATERIALITY_BENCHMARKS = {"법인세비용차감전순이익": 5.0, "매출액": 0.5, "자산총계": 0.5}
MODE_DEMO, MODE_PASTE, MODE_AUTO = "데모 데이터", "DART 결과 붙여넣기", "자동 조회 (국내에서 실행할 때)"
STATUS_ICON = {
    Status.COST_CANDIDATE: "🟢",
    Status.FV_REVIEW: "🟠",
    Status.INSUFFICIENT: "⚪",
    Status.EXCLUDED_LISTED: "➖",
    Status.EXCLUDED_INFLUENCE: "➖",
    Status.EXCLUDED_DISPOSED: "➖",
}
MARK_ICON = {Mark.MET: "✅", Mark.NOT_MET: "❌", Mark.UNKNOWN: "❔", Mark.SIGN: "⚠️", Mark.NOTE: "ℹ️"}

st.set_page_config(page_title="비상장주식 공정가치 스크리너", page_icon="🔎", layout="wide")


def eok(won) -> str:
    return "-" if won is None else f"{won / 1e8:,.1f}억"


def get_api_key() -> str:
    try:
        return st.secrets.get("DART_API_KEY", "")
    except Exception:  # secrets 파일이 없을 때
        return ""


@st.cache_data(show_spinner="회사 목록 파일을 읽는 중...")
def load_local_corps():
    """data/ 폴더에 올려 둔 OpenDART 고유번호 파일(corpCode.zip 또는 CORPCODE.xml)을 읽는다."""
    for f in sorted(DATA_DIR.iterdir()):
        if f.name.lower().startswith("corpcode") and f.suffix.lower() in {".zip", ".xml"}:
            return parse_corp_codes(f.read_bytes())
    return None


@st.cache_data(ttl=60 * 60 * 24, show_spinner="DART 회사 목록을 불러오는 중...")
def load_corps(api_key: str):
    return DartClient(api_key).corp_codes()


@st.cache_data(ttl=60 * 60 * 6, show_spinner="타법인 출자 현황을 불러오는 중...")
def load_investments(api_key: str, corp_code: str, year: int, report_code: str):
    return DartClient(api_key).other_corp_investments(corp_code, year, report_code)


@st.cache_data(ttl=60 * 60 * 24 * 7, show_spinner=False)
def load_founded(api_key: str, corp_code: str) -> str:
    try:
        return DartClient(api_key).company(corp_code).get("est_dt", "")
    except DartError:
        return ""


def resolve_unit(rows) -> int:
    if UNITS[unit_name] is not None:
        return UNITS[unit_name]
    guessed = guess_unit(rows)
    if guessed:
        st.caption(f"💡 금액 단위를 **{guessed}**로 판단했습니다(금액이 백만 원 단위로 반올림된 원 단위 숫자). 틀리면 왼쪽에서 바꾸세요.")
        return UNITS[guessed]
    st.caption("💡 금액 단위를 자동으로 판단하지 못해 **백만원**으로 봤습니다. 사업보고서 원문의 단위와 다르면 왼쪽에서 바꾸세요.")
    return UNITS["백만원"]


def pick_company(corps):
    """상장사 검색 → 선택. 회사 목록이 없으면 고유번호를 직접 받는다."""
    if corps is None:
        st.warning(
            "회사 목록 파일이 없어 이름으로 검색할 수 없습니다. README의 '회사 목록 파일 올리기'를 따라 "
            "`data/corpCode.zip`을 올려 두면 이름 검색과 상장 여부 확인이 됩니다."
        )
        code = st.text_input("고유번호(8자리)", max_chars=8)
        if len(code.strip()) != 8:
            st.stop()
        return code.strip(), ""
    query = st.text_input("상장사 이름", placeholder="예: 삼성전자, 카카오, NAVER(네이버)")
    matches = search_corps(corps, query) if query else []
    if not matches:
        if query:
            st.warning("일치하는 상장사가 없습니다.")
        st.stop()
    corp = st.selectbox("회사 선택", matches, format_func=lambda c: f"{c.corp_name} ({c.stock_code})")
    return corp.corp_code, corp.corp_name


# ---- 사이드바 ------------------------------------------------------------------
secret_key = get_api_key()
modes = [MODE_DEMO, MODE_PASTE] + ([MODE_AUTO] if secret_key else [])
with st.sidebar:
    st.header("설정")
    has_corp_file = any(f.name.lower().startswith("corpcode") for f in DATA_DIR.iterdir())
    mode = st.radio("데이터", modes, index=1 if has_corp_file else 0)
    year = st.number_input("사업연도", 2015, date.today().year, date.today().year - 1, disabled=mode == MODE_DEMO)
    report_name = st.selectbox("보고서", list(REPORT_CODES), disabled=mode == MODE_DEMO)
    unit_name = st.selectbox(
        "공시 금액 단위", list(UNITS), index=0, disabled=mode == MODE_DEMO,
        help="타법인 출자현황 표의 금액 단위는 회사마다 다릅니다. '자동 판단'은 금액이 원 단위인지 추정하고, 판단이 어려우면 백만원으로 봅니다. 틀리면 사업보고서 원문을 보고 직접 고르세요.",
    )
    materiality = materiality_basis = None
    if st.checkbox("중요성 기준 적용", help="가이드라인: 투자금액이 재무제표 작성의 중요성 기준에 미달하면 원가를 공정가치로 볼 수 있음. "
                   "투자회사(상장사)가 재무제표 작성에 쓰는 중요성 금액을 넣으세요."):
        how = st.radio("정하는 방법", ["벤치마크 × 비율", "금액 직접 입력"], horizontal=True)
        if how == "벤치마크 × 비율":
            bench = st.selectbox("벤치마크", list(MATERIALITY_BENCHMARKS))
            base = st.number_input(f"투자회사 {bench}(억 원)", 0.0, 10_000_000.0, 0.0, step=100.0,
                                   help="사업보고서 재무제표의 금액. 손실이면 다른 벤치마크를 쓰세요.")
            rate = st.number_input("비율(%)", 0.1, 10.0, MATERIALITY_BENCHMARKS[bench], step=0.1)
            if base > 0:
                materiality = base * 1e8 * rate / 100
                materiality_basis = f"{bench} {base:,.0f}억 원 × {rate}%"
        else:
            amount = st.number_input("중요성 금액(억 원)", 0.0, 1_000_000.0, 0.0, step=10.0)
            if amount > 0:
                materiality, materiality_basis = amount * 1e8, "직접 입력"
        if materiality:
            st.caption(f"→ 중요성 기준 **{materiality / 1e8:,.1f}억 원** ({materiality_basis})")
    viewer_key = ""
    if mode == MODE_PASTE:
        viewer_key = st.text_input(
            "내 OpenDART API 키 (선택)", type="password",
            help="입력하면 아래 링크에 키가 들어가 바로 열 수 있습니다. 저장되지 않고 링크를 만드는 데만 씁니다.",
        )
    st.divider()
    st.caption(
        "판정 기준: 금융위원회 「비상장주식에 대한 공정가치 평가 관련 가이드라인」(2020.1.). "
        "이 도구는 학습·시연용이며 실제 회계처리 판단을 대체하지 않습니다."
    )

st.title("🔎 비상장주식 공정가치 스크리너")
st.caption("상장사가 보유한 비상장주식을 금융위 가이드라인 기준으로 1차 판정하고, 판단 근거를 문서로 정리합니다.")

# ---- 데이터 불러오기 ------------------------------------------------------------
listed_names: set[str] = set()
founded: dict[str, date] = {}
report_code = REPORT_CODES[report_name]

if mode == MODE_DEMO:
    demo = json.loads(DEMO.read_text(encoding="utf-8"))
    investor = demo["investor"]
    rows = demo["list"]
    unit = demo["unit"]
    measurement_date = parse_date(demo["measurement_date"])
    listed_names = {normalize_name(n) for n in demo["listed"]}
    founded = {normalize_name(k): parse_date(v) for k, v in demo["founded"].items()}
    st.info(f"**{investor}**의 예시 데이터입니다. 왼쪽에서 'DART 결과 붙여넣기'를 고르면 실제 상장사로 해 볼 수 있습니다.")

elif mode == MODE_PASTE:
    corps = load_local_corps()
    corp_code, investor = pick_company(corps)

    url = build_url("otrCprInvstmntSttus.json", viewer_key, corp_code=corp_code, bsns_year=int(year), reprt_code=report_code)
    st.markdown("**① 아래 링크를 열어 주세요.** 내 브라우저(국내)에서 OpenDART에 직접 접속합니다.")
    st.link_button("OpenDART에서 타법인 출자현황 열기 ↗", url)
    if not viewer_key:
        st.caption("왼쪽에 API 키를 넣지 않았다면, 열린 주소의 `YOUR_API_KEY` 부분을 내 키로 바꿔서 다시 여세요.")
    st.markdown("**② 열린 화면 전체를 복사(Ctrl+A → Ctrl+C)해서 붙여 넣거나, 저장한 파일을 올려 주세요.**")
    paste_key = (corp_code, int(year), report_code)
    with st.form("paste_form"):
        c_paste, c_file = st.columns(2)
        pasted = c_paste.text_area("붙여넣기", height=120, placeholder='{"status":"000","message":"정상","list":[...]}')
        uploaded = c_file.file_uploader("또는 파일 올리기 (.json)", type=["json", "txt"])
        submitted = st.form_submit_button("판정하기", type="primary")
    if submitted:
        raw = uploaded.getvalue().decode("utf-8-sig") if uploaded else pasted
        try:
            parsed = parse_pasted(raw)
        except DartError as e:
            st.warning(str(e))
            st.stop()
        if not parsed:
            st.warning("붙여 넣은 내용이 없습니다.")
            st.stop()
        st.session_state["paste"] = {"key": paste_key, "rows": parsed}
        st.session_state["founded"] = {}
    saved = st.session_state.get("paste")
    if not saved or saved["key"] != paste_key:
        st.info("결과를 붙여 넣고 **판정하기**를 누르세요.")
        st.stop()
    rows = saved["rows"]

    investor = investor or str(rows[0].get("corp_name") or corp_code) if rows else investor
    unit = resolve_unit(rows)
    measurement_date = (parse_date(rows[0].get("stlm_dt")) if rows else None) or date(int(year), 12, 31)

    if corps is not None:
        index = build_name_index(corps)
        listed_names = {k for k, cs in index.items() if any(c.is_listed for c in cs)}
    else:
        index = {}

    # 설립일: 타법인출자현황에 없으므로, 기업개황 링크 결과를 붙여 넣거나 직접 입력받는다.
    names = [str(r.get("inv_prm") or "").strip() for r in rows]
    names = list(dict.fromkeys(n for n in names if n and n not in {"합계", "합 계", "계"} and normalize_name(n) not in listed_names))
    codes = {n: index[normalize_name(n)][0].corp_code for n in names if len(index.get(normalize_name(n), [])) == 1}
    store = st.session_state.setdefault("founded", {})  # {정규화 이름: date}

    with st.expander(f"③ (선택) 피투자회사 설립일 넣기 — 지금 {sum(1 for n in names if normalize_name(n) in store)}/{len(names)}개 입력됨"):
        st.markdown(
            "**빠른 방법**: 아래 링크를 차례로 열고, 열린 화면을 복사(Ctrl+A → Ctrl+C)해서 아래 칸에 **계속 이어 붙인** 뒤 "
            "**설립일 가져오기**를 누르세요. 여러 개를 한 번에 붙여도 됩니다."
        )
        if codes:
            st.markdown(" · ".join(f"[{n}]({build_url('company.json', viewer_key, corp_code=c)})" for n, c in codes.items()))
        else:
            st.caption("DART에 등록된 피투자회사를 찾지 못했습니다(해외 법인이거나 회사 목록 파일이 없는 경우). 아래 표에 직접 입력하세요.")
        with st.form("company_paste_form", clear_on_submit=True):
            company_text = st.text_area("기업개황 결과 붙여넣기", height=100, placeholder='{"status":"000",...,"corp_code":"...","est_dt":"20150302",...}')
            if st.form_submit_button("설립일 가져오기"):
                got = parse_company_pastes(company_text)
                by_code = {c: n for n, c in codes.items()}
                matched = 0
                for code, est in got.items():
                    if code in by_code and parse_date(est):
                        store[normalize_name(by_code[code])] = parse_date(est)
                        matched += 1
                st.session_state["founded_msg"] = f"설립일 {matched}개를 가져왔습니다." if matched else "가져온 설립일이 없습니다. 링크 결과 전체를 복사했는지 확인하세요."
        if st.session_state.get("founded_msg"):
            st.caption(st.session_state.pop("founded_msg"))

        st.markdown("**직접 입력**: 링크가 없는 회사는 홈페이지 등에서 확인해 넣으세요. 입력하면 바로 반영됩니다.")
        table = pd.DataFrame({
            "피투자회사": names,
            "설립일": pd.to_datetime([store.get(normalize_name(n)) for n in names], errors="coerce"),
        })
        edited = st.data_editor(
            table, hide_index=True, use_container_width=True, disabled=["피투자회사"],
            key=f"founded_editor_{paste_key}_{len(store)}",
            column_config={"설립일": st.column_config.DateColumn(format="YYYY-MM-DD")},
        )
        for _, r in edited.iterrows():
            key = normalize_name(r["피투자회사"])
            d = parse_date(str(r["설립일"])) if pd.notna(r["설립일"]) else None
            if d:
                store[key] = d
            else:
                store.pop(key, None)
    founded.update(store)

else:  # MODE_AUTO
    try:
        corps = load_corps(secret_key)
    except DartError as e:
        st.error(f"DART 회사 목록을 불러오지 못했습니다: {e} 해외 서버라면 'DART 결과 붙여넣기'를 쓰세요.")
        st.stop()
    except Exception as e:  # noqa: BLE001  메시지에 키가 섞일 수 있어 종류만 보여 준다
        st.error(f"DART 회사 목록을 불러오지 못했습니다({type(e).__name__}).")
        st.stop()
    corp_code, investor = pick_company(corps)
    try:
        rows = load_investments(secret_key, corp_code, int(year), report_code)
    except DartError as e:
        st.warning(f"{investor} {year}년 {report_name}: {e}")
        st.stop()
    unit = resolve_unit(rows)
    measurement_date = (parse_date(rows[0].get("stlm_dt")) if rows else None) or date(int(year), 12, 31)
    index = build_name_index(corps)
    listed_names = {k for k, cs in index.items() if any(c.is_listed for c in cs)}
    with st.spinner("피투자회사 설립일을 찾는 중..."):
        for r in rows:
            key = normalize_name(str(r.get("inv_prm") or ""))
            cands = index.get(key, [])
            if len(cands) == 1 and key not in listed_names:  # 동명 회사가 여럿이면 찾지 않음
                d = parse_date(load_founded(secret_key, cands[0].corp_code))
                if d:
                    founded[key] = d

ctx = Context(
    measurement_date=measurement_date,
    listed_names=listed_names,
    founded_dates=founded,
    materiality=materiality,
)
results = assess_all([from_dart_row(r, unit) for r in rows], ctx, normalize_name)

if not results:
    st.warning("판정할 출자 내역이 없습니다.")
    st.stop()

# ---- 요약 ----------------------------------------------------------------------
st.subheader(f"1. {investor} · 측정일 {measurement_date}")
counts = {s: sum(1 for a in results if a.status is s) for s in Status}
c1, c2, c3, c4 = st.columns(4)
c1.metric("🟢 원가 측정 가능 후보", counts[Status.COST_CANDIDATE])
c2.metric("🟠 공정가치 평가 검토 필요", counts[Status.FV_REVIEW])
c3.metric("⚪ 판단 정보 부족", counts[Status.INSUFFICIENT])
c4.metric("➖ 평가 대상 아님", sum(counts[s] for s in EXCLUDED))

# ---- 목록 ----------------------------------------------------------------------
st.subheader("2. 출자 내역별 판정")
show_excluded = st.checkbox("평가 대상 아닌 항목도 보기", value=False)
visible = [a for a in results if show_excluded or a.status not in EXCLUDED]
table = pd.DataFrame(
    [
        {
            "판정": f"{STATUS_ICON[a.status]} {a.status.value}",
            "피투자회사": a.investment.name,
            "출자목적": a.investment.purpose,
            "최초 취득일": a.investment.first_acquired,
            "지분율(%)": a.investment.stake_end,
            "장부가액": eok(a.investment.book_value_end),
            "자산총액": eok(a.investment.investee_total_assets),
            "당기순손익": eok(a.investment.investee_net_income),
            "설립일": a.founded,
            "충족 기준": len(a.marks(Mark.MET)),
            "징후": "⚠️" if a.marks(Mark.SIGN) else "",
        }
        for a in visible
    ]
)
st.dataframe(table, use_container_width=True, hide_index=True)

# ---- 상세 ----------------------------------------------------------------------
st.subheader("3. 판정 근거와 문서화")
targets = [a for a in results if a.status not in EXCLUDED] or results
a = st.selectbox("피투자회사 선택", targets, format_func=lambda x: f"{STATUS_ICON[x.status]} {x.investment.name}")
inv = a.investment

left, right = st.columns([3, 2])
with left:
    st.markdown(f"**1차 판정: {STATUS_ICON[a.status]} {a.status.value}**")
    for r in a.reasons:
        st.markdown(f"{MARK_ICON[r.mark]} {r.text}")

with right:
    st.markdown("**가치변동 징후 확인 (K-IFRS 1109 문단 B5.2.4)**")
    st.caption("공시만으로는 알 수 없는 항목입니다. 피투자회사 자료를 보고 해당하는 상황을 체크하세요.")
    situations = {}
    for no, title, examples in g.SITUATIONS:
        default = no in ("①", "⑧") and bool(a.marks(Mark.SIGN))
        situations[no] = st.checkbox(f"{no} {title}", value=default, key=f"sit-{inv.name}-{no}", help=" / ".join(examples))

# ---- 보정 계산기 ----------------------------------------------------------------
calibration = None
with st.expander("보정(Calibration)으로 공정가치 계산하기", expanded=a.status is Status.FV_REVIEW):
    st.caption(
        "최초 투자 때 거래가격이 공정가치라고 보고, 단순 시나리오 모델이 그 가격을 설명하도록 기대수익률을 역산합니다. "
        "측정일에는 바뀐 가정을 넣어 공정가치를 다시 계산합니다. (가이드라인 문단 9~20, 41~50)"
    )
    est_price = (inv.first_amount / inv.shares_end) if inv.first_amount and inv.shares_end else 10_000.0
    est_total = (inv.shares_end / (inv.stake_end / 100)) if inv.shares_end and inv.stake_end else 1_000_000.0

    k1, k2 = st.columns(2)
    with k1:
        st.markdown("**최초 인식시점**")
        price = st.number_input("주당 거래가격(원)", 1.0, value=float(round(est_price)), help="기본값: 최초 취득금액 ÷ 기말 보유 수량 (추가 취득이 있었다면 고치세요)")
        cur_shares = st.number_input("피투자회사 총발행주식수", 1.0, value=float(round(est_total)), help="기본값: 기말 보유 수량 ÷ 지분율")
        # 기본값: 성공확률 25%·희석률 50%·5년일 때 기대수익률이 약 20%가 되는 회수가치 (예시값)
        default_exit = max(1.0, round(price * cur_shares * 2 * 1.2**5 / 0.25 / 1e8))
        exit0 = st.number_input("회수시점 예상 기업가치(억 원)", 1.0, value=float(default_exit), key="exit0",
                                help="기본값은 기대수익률이 20% 안팎이 되도록 잡은 예시입니다. 업종의 공모 시가총액 등을 근거로 고치세요(가이드라인 문단 42 각주).")
        prob0 = st.slider("성공 확률(%)", 1, 100, 25, key="prob0")
        years0 = st.number_input("회수까지 기간(년)", 0.5, 20.0, 5.0, step=0.5, key="years0")
        dil0 = st.slider("회수시점까지 희석률(%)", 0, 95, 50, key="dil0")
    s0 = Scenario("성공", exit0 * 1e8, prob0 / 100, years0, shares_at_exit(cur_shares, dil0 / 100))
    r0 = calibrate_return(price, [s0])
    with k2:
        st.markdown("**측정일**")
        exit1 = st.number_input("회수시점 예상 기업가치(억 원)", 1.0, value=exit0, key="exit1")
        prob1 = st.slider("성공 확률(%)", 1, 100, prob0, key="prob1")
        years1 = st.number_input("회수까지 기간(년)", 0.5, 20.0, years0, step=0.5, key="years1",
                                 help="시간이 지났다고 자동으로 줄지 않습니다. 시장참여자의 예상이 바뀐 경우에만 고치세요(가이드라인 각주 7).")
        dil1 = st.slider("회수시점까지 희석률(%)", 0, 95, dil0, key="dil1")
        r1 = st.number_input("기대수익률(%)", -50.0, 500.0, round(r0 * 100, 2), help="기본값은 보정으로 역산한 값입니다.") / 100
    s1 = Scenario("성공", exit1 * 1e8, prob1 / 100, years1, shares_at_exit(cur_shares, dil1 / 100))
    fv = fair_value([s1], r1)
    total = fv * (inv.shares_end or 0)

    m1, m2, m3 = st.columns(3)
    m1.metric("역산한 기대수익률", f"{r0:.2%}")
    m2.metric("측정일 주당 공정가치", f"{fv:,.0f}원", f"{fv / price - 1:+.1%} vs 거래가격")
    m3.metric("보유 주식 공정가치", eok(total), None if inv.book_value_end is None else f"장부가액 {eok(inv.book_value_end)}")
    if r0 < 0 or r0 > 1:
        st.warning(f"역산한 기대수익률이 {r0:.1%}입니다. 회수가치·확률·희석률 가정이 거래가격과 맞지 않는지 확인하세요.")
    if st.checkbox("이 계산을 판단 메모에 포함", value=a.status is Status.FV_REVIEW, key=f"cal-{inv.name}"):
        calibration = {"price": price, "implied_return": r0, "fair_value": fv, "total": total}

# ---- 메모 ----------------------------------------------------------------------
notes = st.text_area("가치변동 여부를 확인한 방법과 판단 근거", placeholder="예: 경영진 면담, 월별 결산자료와 사업계획 비교, 후속 투자 협상 현황 확인")
outlook = st.text_input("향후 1년 전망", placeholder="예: 2026년 상반기 시리즈B 유치 예정, 마일스톤 일정 정상")
unavailable = st.text_input("피투자회사로부터 얻지 못한 정보와 이유", placeholder="예: 소수지분이라 분기 재무제표를 받지 못함")

memo = build_memo(a, investor, measurement_date, situations, notes, unavailable, outlook, calibration, materiality_basis)
st.download_button("📄 판단 메모 다운로드 (.md)", memo.encode("utf-8"), file_name=f"FV메모_{inv.name}.md", mime="text/markdown")
with st.expander("메모 미리보기"):
    st.markdown(memo)
