"""복약 안전 점검 MCP 서버 (①~③ 통합 도구)

도구
  check_medications(agent_json, as_of="")  에이전트 A의 출력(JSON 문자열)을 받아 식별·허가정보·점검 결과를 돌려준다
  (도구 정의는 릴리스 때 고정되므로 이름·설명·입력 스키마를 바꾸면 새 릴리스가 필요하다)

환경변수
  DATA_GO_KR_KEY  공공데이터포털 Decoding 인증키 (Secret으로 등록)
  MCP_PORT        기본 8000 (Builder에서 8080은 사용 불가, PORT 이름은 예약어라 쓰지 않는다)
"""
import copy, json, os, traceback
from functools import lru_cache

from mcp.server.fastmcp import FastMCP

import report as _report
from med_profile import fetch_one
from pill_identify import CALLS, KEY, identify_one

mcp = FastMCP("med-safety", host="0.0.0.0", port=int(os.environ.get("MCP_PORT", "8000")))

build_report = _report.build_report
compact_report = _report.compact_report


@lru_cache(maxsize=256)
def _fetch_cached(item_seq: str):
    """같은 품목의 허가 상세는 서버가 켜져 있는 동안 다시 부르지 않는다(공공데이터 호출 수·시간 절약)."""
    return fetch_one(item_seq)


_ident_cache = {}


def _identify_cached(drug: dict):
    """식별에 성공한 약은 같은 입력이면 다시 검색하지 않는다. 실패(미식별)는 일시 오류일 수 있어 저장하지 않는다."""
    key = json.dumps(drug, sort_keys=True, ensure_ascii=False)
    if key in _ident_cache:
        return copy.deepcopy(_ident_cache[key])
    res = identify_one(drug)
    if res.get("status") == "confirmed":
        if len(_ident_cache) > 512:
            _ident_cache.clear()
        _ident_cache[key] = copy.deepcopy(res)
    return res


@mcp.tool()
def check_medications(agent_json: str, as_of: str = "") -> dict:
    """복약 안전 점검. 약 이름 식별 → 식약처 허가정보 조회 → 성분 중복·기간 겹침·다약제·알레르기 문자열 일치·허가문서 주의사항 인용을 한 번에 수행한다.

    agent_json: 에이전트 A(추출 에이전트)가 낸 JSON을 문자열 그대로 넣는다.
                키: drugs[], patient_age, patient_birth_year, patient_sex, identity_conflict, notes[],
                    patient_health{pregnant, breastfeeding, conditions[], allergies[]}
                    (patient_health가 없으면 예전 형식의 최상위 pregnant/breastfeeding/conditions/allergies도 읽는다)
    as_of: 'YYYY-MM-DD' 형식의 기준일(생략하면 오늘). 복용 중/종료 판단과 다약제 계산에 쓴다.
    반환: person, conditions_reported, allergies_reported, medications, unresolved, duplicates, polypharmacy,
          allergy_matches, supplements, supplement_label_notes, label_topics_shown,
          conditions_not_found_in_labels, conditions_unchecked, warnings, scope_note, summary_text, api_calls
          (값이 빈 키는 생략된다. 오류가 나면 {"error": ...}만 돌려준다)
    소아 용량·체중 기반 용량·수치 기반 용량 판정은 하지 않는다(scope_note 참고).
    기저 질환은 신장·간 외에도 입력한 병명이 허가문서 금기·주의 문단에 있는지 문자열로 찾아 인용한다. 찾지 못했다고 안전하다는 뜻은 아니다.
    """
    try:
        if not KEY:
            return {"error": "서버에 DATA_GO_KR_KEY가 설정되지 않았습니다."}
        try:
            agent = json.loads(agent_json) if isinstance(agent_json, str) else dict(agent_json)
        except (ValueError, TypeError) as e:
            return {"error": f"agent_json을 JSON으로 읽지 못했습니다: {e}"}
        if not isinstance(agent, dict) or not isinstance(agent.get("drugs"), list):
            return {"error": "agent_json에 drugs 목록이 없습니다."}
        d = None
        if as_of:
            try:
                d = _report._date(as_of)
            except Exception:
                d = None
            if d is None:
                return {"error": "as_of는 YYYY-MM-DD 형식이어야 합니다."}
        n0 = CALLS["n"]
        rep = build_report(agent, as_of=d, fetch=_fetch_cached, identify=_identify_cached)
        out = compact_report(rep)
        out["api_calls"] = CALLS["n"] - n0          # 동시에 여러 요청이 오면 근사값
        return out
    except Exception as e:                        # 도구가 죽지 않고 이유를 돌려주게 한다
        traceback.print_exc()
        return {"error": f"점검 중 오류: {type(e).__name__}: {e}"}


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
