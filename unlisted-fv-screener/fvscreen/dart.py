"""OpenDART API 클라이언트.

사용하는 API
- 고유번호(corpCode.xml): 회사명 → 8자리 고유번호, 상장 여부(종목코드)
- 기업개황(company.json): 설립일
- 타법인 출자현황(otrCprInvstmntSttus.json): 정기보고서의 출자 내역

네트워크 호출과 응답 해석을 분리해, 해석 함수는 저장해 둔 응답으로 테스트할 수 있다.
"""

from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass

import requests

BASE = "https://opendart.fss.or.kr/api"

REPORT_CODES = {"사업보고서": "11011", "반기보고서": "11012", "1분기보고서": "11013", "3분기보고서": "11014"}

STATUS_MESSAGES = {
    "010": "등록되지 않은 API 키입니다.",
    "011": "사용할 수 없는 API 키입니다.",
    "012": "접근할 수 없는 IP입니다.",
    "013": "조회된 데이터가 없습니다.",
    "020": "API 요청 한도를 넘었습니다. 잠시 후 다시 시도하세요.",
    "100": "요청 값이 올바르지 않습니다.",
    "800": "OpenDART 시스템 점검 중입니다.",
    "900": "OpenDART에서 알 수 없는 오류가 발생했습니다.",
}


class DartError(RuntimeError):
    def __init__(self, status: str, message: str | None = None):
        self.status = status
        super().__init__(message or STATUS_MESSAGES.get(status, f"OpenDART 오류 (status {status})"))


@dataclass(frozen=True)
class Corp:
    corp_code: str
    corp_name: str
    stock_code: str  # 비어 있으면 비상장
    corp_eng_name: str = ""

    @property
    def is_listed(self) -> bool:
        return bool(self.stock_code.strip())


# ---- 응답 해석 (순수 함수) -------------------------------------------------------

def parse_corp_codes(data: bytes) -> list[Corp]:
    """고유번호 파일을 읽는다. 브라우저로 받은 zip이든 압축을 푼 XML이든 모두 받는다."""
    if data.startswith(b"PK"):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            data = z.read(z.namelist()[0])
    root = ET.fromstring(data)
    return [
        Corp(
            corp_code=(el.findtext("corp_code") or "").strip(),
            corp_name=(el.findtext("corp_name") or "").strip(),
            stock_code=(el.findtext("stock_code") or "").strip(),
            corp_eng_name=(el.findtext("corp_eng_name") or "").strip(),
        )
        for el in root.iter("list")
    ]


def check_status(payload: dict) -> dict:
    status = str(payload.get("status", ""))
    if status != "000":
        raise DartError(status, None if status in STATUS_MESSAGES else payload.get("message"))
    return payload


_CORP_SUFFIX = re.compile(r"\(주\)|㈜|주식회사|\(유\)|유한회사|\s|[.,·]")


def normalize_name(name: str) -> str:
    """'주식회사 가나다', '(주)가나다', '가나다㈜'를 같은 이름으로 본다."""
    return _CORP_SUFFIX.sub("", name or "").lower()


def build_url(path: str, api_key: str, **params) -> str:
    """브라우저로 열 OpenDART 주소. 키가 없으면 자리 표시만 넣는다."""
    from urllib.parse import urlencode

    query = urlencode({"crtfc_key": api_key or "YOUR_API_KEY", **params})
    return f"{BASE}/{path}?{query}"


def parse_pasted(text: str) -> list[dict]:
    """브라우저에서 복사해 붙여 넣은 OpenDART JSON 응답을 읽는다."""
    import json

    text = (text or "").strip()
    if not text:
        return []
    start, end = text.find("{"), text.rfind("}")
    if start < 0:
        raise DartError("parse", "붙여 넣은 내용에서 JSON을 찾지 못했습니다. 브라우저 화면 전체를 복사했는지 확인하세요.")
    try:
        if end < start:
            raise json.JSONDecodeError("unterminated", text, start)
        payload = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        raise DartError("parse", "JSON 형식이 올바르지 않습니다. 일부만 복사됐을 수 있습니다.") from None
    return check_status(payload).get("list", [])


# DART에 영문으로 등록된 회사를 한글 이름으로도 찾을 수 있게 한다. (예: DART 회사명은 'NAVER')
ALIASES = {
    "네이버": "naver", "엘지": "lg", "에스케이": "sk", "케이티": "kt", "씨제이": "cj", "지에스": "gs",
    "에이치디": "hd", "엘에스": "ls", "케이씨씨": "kcc", "디비": "db", "비지에프": "bgf", "에이치엘": "hl",
    "에스케이씨": "skc", "케이티앤지": "kt&g", "엔에이치": "nh", "케이비": "kb", "디엘": "dl",
}


def _query_variants(query: str) -> set[str]:
    q = normalize_name(query)
    variants = {q} if q else set()
    for ko, en in sorted(ALIASES.items(), key=lambda kv: -len(kv[0])):  # 긴 별칭부터 바꿈
        if ko in q:
            variants.add(q.replace(ko, en))
    return variants


def search_corps(corps: list[Corp], query: str, listed_only: bool = True, limit: int = 20) -> list[Corp]:
    variants = _query_variants(query)
    if not variants:
        return []
    pool = [c for c in corps if c.is_listed] if listed_only else corps

    def names(c: Corp) -> list[str]:
        return [n for n in (normalize_name(c.corp_name), normalize_name(c.corp_eng_name)) if n]

    exact = [c for c in pool if any(v == n for v in variants for n in names(c))]
    partial = [c for c in pool if c not in exact and any(v in n for v in variants for n in names(c))]
    return (exact + sorted(partial, key=lambda c: len(c.corp_name)))[:limit]


def build_name_index(corps: list[Corp]) -> dict[str, list[Corp]]:
    index: dict[str, list[Corp]] = {}
    for c in corps:
        index.setdefault(normalize_name(c.corp_name), []).append(c)
    return index


# ---- 네트워크 호출 -------------------------------------------------------------

class DartClient:
    def __init__(self, api_key: str, session: requests.Session | None = None, timeout: tuple = (10, 30)):
        if not api_key:
            raise ValueError("OpenDART API 키가 없습니다.")
        self.api_key = api_key
        self.session = session or requests.Session()
        self.timeout = timeout

    def _get(self, path: str, **params) -> requests.Response:
        # requests의 오류 메시지에는 API 키가 든 URL이 그대로 들어가므로, 화면에 보일 메시지를 새로 만든다.
        try:
            resp = self.session.get(f"{BASE}/{path}", params={"crtfc_key": self.api_key, **params}, timeout=self.timeout)
            resp.raise_for_status()
        except requests.Timeout:
            raise DartError("timeout", "OpenDART 서버에 연결하지 못했습니다(시간 초과). 해외 서버에서는 접속이 막힐 수 있습니다.") from None
        except requests.HTTPError as e:
            raise DartError("http", f"OpenDART가 HTTP {e.response.status_code} 오류를 돌려줬습니다.") from None
        except requests.RequestException as e:
            raise DartError("network", f"OpenDART 연결 오류({type(e).__name__})가 발생했습니다.") from None
        return resp

    def corp_codes(self) -> list[Corp]:
        resp = self._get("corpCode.xml")
        if not resp.content.startswith(b"PK"):  # 오류면 zip 대신 XML/JSON 메시지가 온다
            m = re.search(rb"<status>(\d+)</status>", resp.content)
            raise DartError(m.group(1).decode() if m else "900")
        return parse_corp_codes(resp.content)

    def company(self, corp_code: str) -> dict:
        return check_status(self._get("company.json", corp_code=corp_code).json())

    def other_corp_investments(self, corp_code: str, year: int, report_code: str = "11011") -> list[dict]:
        payload = self._get("otrCprInvstmntSttus.json", corp_code=corp_code, bsns_year=str(year), reprt_code=report_code).json()
        return check_status(payload).get("list", [])


_AMOUNT_KEYS = ("frst_acqs_amount", "bsis_blce_acntbk_amount", "trmend_blce_acntbk_amount",
                "recent_bsns_year_fnnr_sttus_tot_assets", "recent_bsns_year_fnnr_sttus_thstrm_ntpf")


def guess_unit(rows: list[dict]) -> str | None:
    """금액이 원 단위로 공시됐는지 추정한다.

    원 단위 공시는 보통 백만 원 단위로 반올림돼 '1,766,000,000'처럼 끝자리가 000,000이다.
    금액이 모두 그렇게 끝나고 크기도 억 원대 이상이면 '원'으로 본다. 그 밖에는 판단하지 않는다.
    """
    values = []
    for r in rows:
        for k in _AMOUNT_KEYS:
            s = str(r.get(k) or "").replace(",", "").strip().lstrip("-(△").rstrip(")")
            if s.isdigit() and int(s) != 0:
                values.append(int(s))
    if len(values) < 3:
        return None
    values.sort()
    if all(v % 1_000_000 == 0 for v in values) and values[len(values) // 2] >= 100_000_000:
        return "원"
    return None


def parse_company_pastes(text: str) -> dict[str, str]:
    """기업개황(company.json) 응답을 여러 개 이어 붙인 글에서 {고유번호: 설립일(YYYYMMDD)}을 뽑는다.

    브라우저에서 링크를 하나씩 열고 복사한 내용을 한 칸에 계속 붙여 넣어도 되게, 글 속의 JSON 덩어리를 모두 찾는다.
    """
    import json

    decoder = json.JSONDecoder()
    found: dict[str, str] = {}
    i = 0
    text = text or ""
    while (i := text.find("{", i)) >= 0:
        try:
            obj, end = decoder.raw_decode(text, i)
        except json.JSONDecodeError:
            i += 1
            continue
        if isinstance(obj, dict) and obj.get("status") == "000" and obj.get("corp_code") and obj.get("est_dt"):
            found[str(obj["corp_code"])] = str(obj["est_dt"])
        i = end
    return found
