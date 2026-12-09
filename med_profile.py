"""
③ med-profile: ②에서 확정된 약 -> 허가 상세 + 주성분 조회 -> 복용 프로필(JSON)로 병합

입력 : person {birth_year, age, sex, pregnant}, drugs(에이전트가 뽑은 목록), identify 결과
출력 : {person, medications[], unresolved[], duplicates[], warnings[]}
  - medications : confirmed 약만 (④ dur-check가 쓰는 목록)
  - unresolved  : ambiguous / not_found (후보를 같이 보여 주고 점검에서는 제외)
  - duplicates  : 같은 주성분(M코드)이 둘 이상의 약에 들어 있는 경우 (예: 메트포르민)

사용법 (PowerShell)
  $env:DATA_GO_KR_KEY = "Decoding 키"
  python med_profile.py          # 샘플 12개 -> profile_result.json
"""
import datetime, json, re, sys
from concurrent.futures import ThreadPoolExecutor

from pill_identify import KEY, _get, identify, SAMPLE, CALLS

BASE = "https://apis.data.go.kr/1471000/DrugPrdtPrmsnInfoService08"
PERMIT_DETAIL = f"{BASE}/getDrugPrdtPrmsnDtlInq08"
PERMIT_MCPN = f"{BASE}/getDrugPrdtMcpnDtlInq08"
VIEWER = "https://nedrug.mfds.go.kr/pbp/cmn/pdfViewer/{seq}/{kind}"   # 사용자가 열어볼 링크(DUR 응답과 같은 형식)


def _num(x):
    """용법 숫자 읽기. '불명'·빈 값은 None. 0 이하는 에이전트 A가 '모름'을 0으로 적은 것이라 None으로 본다(용법에 0은 없다)."""
    try:
        v = float(str(x).replace(",", "")) if str(x).strip() not in ("", "불명") else None
    except ValueError:
        return None
    return v if v is not None and v > 0 else None


def parse_main_ingr(text: str) -> list:
    """'[M097492]에제티미브/[M089710]심바스타틴' -> [{m_code, name}] (주성분 API 실패 시 대체)"""
    return [{"m_code": c, "name": n.strip()} for c, n in re.findall(r"\[(M\d+)\]([^/|\[]+)", text or "")]


def parse_detail(row: dict) -> dict:
    seq = row.get("ITEM_SEQ")
    return {
        "item_seq": seq, "item_name": row.get("ITEM_NAME"), "entp_name": row.get("ENTP_NAME"),
        "kind": row.get("ETC_OTC_CODE"), "atc_code": row.get("ATC_CODE"),
        "rare_drug_yn": row.get("RARE_DRUG_YN"), "edi_code": row.get("EDI_CODE"),
        "narcotic_kind": row.get("NARCOTIC_KIND_CODE"), "appearance": row.get("CHART"),
        "cancel_status": row.get("CANCEL_NAME") or "정상", "cancel_date": row.get("CANCEL_DATE"),
        "source_changed_date": row.get("CHANGE_DATE"),
        "main_ingredients_raw": row.get("MAIN_ITEM_INGR"),
        "additives": parse_main_ingr(row.get("INGR_NAME")),
        "doc_links": {k: VIEWER.format(seq=seq, kind=v) for k, v in (("ee", "EE"), ("ud", "UD"), ("nb", "NB"))},
    }


def parse_mcpn(rows: list) -> list:
    out, idx = [], {}
    for r in sorted(rows, key=lambda x: int(x.get("MTRAL_SN") or 0)):
        ing = {"m_code": r.get("MTRAL_CODE"), "name": r.get("MTRAL_NM"),
               "qty": r.get("QNT"), "unit": r.get("INGD_UNIT_CD")}
        k = ing["m_code"]
        if k in idx:                       # 같은 성분이 두 행으로 오는 경우: 함량 있는 쪽을 남긴다
            if not out[idx[k]]["qty"] and ing["qty"]:
                out[idx[k]] = ing
            continue
        idx[k] = len(out)
        out.append(ing)
    return out


def fetch_one(item_seq: str) -> dict:
    """한 품목의 상세 + 주성분. 한쪽이 실패해도 가능한 만큼 채운다."""
    warn, med, nb = [], {}, None
    try:
        d = _get(PERMIT_DETAIL, {"item_seq": item_seq, "numOfRows": 1})
        med = parse_detail(d[0]) if d else {}
        nb = d[0].get("NB_DOC_DATA") if d else None
        if not d:
            warn.append(f"{item_seq}: 허가 상세 없음")
    except Exception as e:
        warn.append(f"{item_seq}: 허가 상세 조회 실패 ({e})")
    ingredients = []
    try:
        ingredients = parse_mcpn(_get(PERMIT_MCPN, {"Item_seq": item_seq, "numOfRows": 30}))
    except Exception as e:
        warn.append(f"{item_seq}: 주성분 조회 실패 ({e})")
    if not ingredients and med.get("main_ingredients_raw"):
        ingredients = parse_main_ingr(med["main_ingredients_raw"])
        warn.append(f"{item_seq}: 주성분 API 결과 없음 → 허가 상세의 주성분 문자열로 대체(함량 없음)")
    med["item_seq"] = med.get("item_seq") or item_seq
    med["ingredients"] = ingredients
    return {"med": med, "warnings": warn, "nb_xml": nb}


def build_person(p: dict, today=None) -> dict:
    today = today or datetime.date.today()
    age, src = None, "불명"
    if p.get("age"):
        age, src = int(p["age"]), "표기"
    elif p.get("birth_year"):
        age, src = today.year - int(p["birth_year"]), "출생연도로 계산(±1세)"
    out = {"age": age, "age_source": src, "sex": p.get("sex") or "불명", "pregnant": p.get("pregnant")}
    need = []
    if age is None:
        need.append("나이 확인 필요 (노인·소아 관련 DUR 판정에 필요)")
    if out["sex"] in ("여", "불명") and out["pregnant"] is None and (age is None or 12 <= age <= 55):
        need.append("임신 여부 확인 필요 (임부금기 점검에 필요)")
    out["needs"] = need
    return out


_SALTS = ["삼수화물", "이수화물", "일수화물", "수화물", "염산염", "황산염", "브롬화물", "타르타르산염", "말레산염",
          "푸마르산염", "질산염", "인산염", "주석산염", "초산염", "나트륨", "칼슘", "칼륨", "마그네슘", "염"]


def core_name(name: str) -> str:
    """'메트포르민염산염' -> '메트포르민', '아토르바스타틴칼슘삼수화물' -> '아토르바스타틴' (염/수화물 이름 제거)"""
    s = re.sub(r"\s+", "", name or "")
    changed = True
    while changed:
        changed = False
        for suf in _SALTS:
            if s.endswith(suf) and len(s) > len(suf) + 1:
                s, changed = s[: -len(suf)], True
    return s


def find_duplicates(meds: list) -> list:
    """같은 성분이 둘 이상의 약에 들어 있는지. M코드는 제품/규격마다 달라서 성분명(염 제거)으로 비교한다."""
    by = {}
    for m in meds:
        seen = set()
        for ing in m["ingredients"]:
            key = core_name(ing.get("name"))
            if not key or key in seen:
                continue
            seen.add(key)
            e = by.setdefault(key, {"name": key, "names": [], "m_codes": [], "items": []})
            for lst, v in ((e["names"], ing.get("name")), (e["m_codes"], ing.get("m_code"))):
                if v and v not in lst:
                    lst.append(v)
            e["items"].append(m["input_name"])
    return [e for e in by.values() if len(e["items"]) > 1]


def build_profile(person_in: dict, drugs: list, identified: list, fetch=fetch_one, today=None) -> dict:
    """drugs와 identified는 같은 순서(identify()가 순서를 유지)."""
    conf = [(d, r) for d, r in zip(drugs, identified) if r["status"] == "confirmed"]
    unresolved = [{"input": r["input"], "status": r["status"], "reason": r["reason"],
                   "candidates": [{k: c[k] for k in ("item_seq", "item_name", "entp_name", "cancel_status")} for c in r["candidates"][:5]]}
                  for d, r in zip(drugs, identified) if r["status"] != "confirmed"]
    with ThreadPoolExecutor(max_workers=4) as ex:
        fetched = list(ex.map(lambda dr: fetch(dr[1]["chosen"]["item_seq"]), conf))
    meds, warnings = [], []
    for (d, r), f in zip(conf, fetched):
        m = f["med"]
        m["input_name"] = r["input"]
        m["dose"] = {"per_time": _num(d.get("per_time")), "times_per_day": _num(d.get("times_per_day")),
                     "days": _num(d.get("days"))}
        m["match"] = {"score": r["chosen"]["score"], "reason": r["reason"], "name_status": r["input_status"]}
        m["confirmed"] = True
        meds.append(m)
        warnings += f["warnings"]
        if r["input_status"] != "확실" or r["reason"].startswith("근사"):
            how = {"잘림": "잘린 이름과 앞부분이 일치", "불확실": "불확실한 글자를 허가정보와 대조"}.get(r["input_status"], "근사 일치")
            warnings.append(f"사진의 '{r['input']}' → '{m.get('item_name')}'로 판단({how}). 약봉투와 이름을 대조해 보세요.")
        if m.get("cancel_status", "정상") != "정상":
            warnings.append(f"{m['item_name']}: 허가 상태 '{m['cancel_status']}' → DUR 정보가 없을 수 있음")
    return {"person": build_person(person_in, today), "medications": meds, "unresolved": unresolved,
            "duplicates": find_duplicates(meds), "warnings": warnings,
            "generated_at": datetime.datetime.now().isoformat(timespec="seconds")}


if __name__ == "__main__":
    if not KEY:
        sys.exit("환경변수 DATA_GO_KR_KEY가 없습니다.")
    drugs = [{"name": n, "name_status": s, "ingredient": i, "per_time": "1", "times_per_day": "6", "days": "3"}
             for n, s, i in SAMPLE]
    ident = identify(drugs)
    prof = build_profile({"birth_year": 1970, "sex": "남"}, drugs, ident)
    json.dump(prof, open("profile_result.json", "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"복용 확정 {len(prof['medications'])}개 / 확인 필요 {len(prof['unresolved'])}개")
    for m in prof["medications"]:
        ing = ", ".join(f"{i['name']} {i.get('qty') or ''}{i.get('unit') or ''}".strip() for i in m["ingredients"])
        print(f"  - {m['item_name']} [{m['cancel_status']}] ({m['item_seq']}): {ing}")
    for u in prof["unresolved"]:
        print(f"  ? {u['input']} -> " + " / ".join(c["item_name"] for c in u["candidates"]))
    for d in prof["duplicates"]:
        print(f"  ※ 성분 중복: {d['name']} {d['m_codes']} ← {', '.join(d['items'])}")
    print("나이/성별:", prof["person"])
    for w in prof["warnings"]:
        print("  [경고]", w)
    print(f"API 호출 {CALLS['n']}회")
