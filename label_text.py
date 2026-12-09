"""
허가 문서(사용상 주의사항 NB / 용법용량 UD) XML에서 문단을 뽑고 키워드로 찾는다.
- 모델이 읽지 않고 코드가 문자열로 찾기 때문에 '없는 문구를 만들어 내지' 않는다.
- '없음'은 '안전함'이 아니다: 허가 문서에 적힌 것만 잡힌다.

사용법 (PowerShell)
  $env:DATA_GO_KR_KEY = "Decoding 키"
  python label_text.py 201905731 200901181          # 품목코드들: 영양제 키워드가 문서에 있는지
  python label_text.py 201905731 --kw 칼슘 철 마그네슘   # 키워드 직접 지정
"""
import html, re, sys

DEFAULT_KW = ["칼슘", "철분", "마그네슘", "아연", "제산제", "비타민", "오메가", "홍삼", "은행잎", "프로바이오", "칼륨", "알코올", "자몽", "세인트존스워트"]


def paragraphs(xml: str) -> list:
    """[(ARTICLE 제목, 문단 텍스트)]"""
    out = []
    for m in re.finditer(r'<ARTICLE title="([^"]*)">(.*?)</ARTICLE>', xml or "", flags=re.S):
        title, body = html.unescape(m.group(1)), m.group(2)
        for c in re.findall(r"<!\[CDATA\[(.*?)\]\]>", body, flags=re.S):
            t = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", c))).strip()
            if t:
                out.append((title, t))
    return out


def find(xml: str, keywords: list, max_len: int = 220) -> dict:
    """키워드 -> [{article, text}]  (같은 문단은 키워드별로 한 번씩, 길면 잘라서)"""
    res = {}
    for title, t in paragraphs(xml):
        for kw in keywords:
            if kw in t:
                i = t.index(kw)
                s = max(0, i - max_len // 2)
                res.setdefault(kw, []).append({"article": title, "text": ("…" if s else "") + t[s:s + max_len] + ("…" if s + max_len < len(t) else "")})
    return res


def find_interactions(xml: str, keywords: list, max_len: int = 420) -> list:
    """'상호작용' 항목의 문단만 대상으로, 문단마다 걸린 키워드를 묶어서 돌려준다.
    (이상반응/과량투여 처치 같은 항목에서 우연히 걸리는 오탐을 줄이기 위해 항목을 제한한다.)"""
    out = []
    for title, t in paragraphs(xml):
        if "상호작용" not in title:
            continue
        hit = [kw for kw in keywords if kw in t]
        if not hit:
            continue
        text = t if len(t) <= max_len else t[:max_len] + "…"     # 간격 안내(투여 전후 시간)가 보이도록 앞에서부터 자른다
        out.append({"article": title, "keywords": hit, "text": text})
    return out


TOPICS = {
    "신장": ["신장애", "신기능", "신부전", "신장 기능", "신질환", "신장질환", "크레아티닌"],
    "간": ["간장애", "간기능", "간 기능", "간부전", "간질환", "간염"],
    "수유": ["수유"],
    "임신": ["임부", "임신"],
    "소아": ["소아", "어린이", "영아", "유아"],
    "고령자": ["고령자", "노인"],
}
_SKIP_ARTICLE = ("이상반응", "과량", "약리", "약동", "임상", "저장", "포장")
_PRIORITY = ("다음 환자", "금기", "신중", "일반적 주의", "임부", "수유", "소아", "고령", "특수", "적용상")


def label_topics(xml: str, per_topic: int = 2, max_len: int = 260, topics=None) -> dict:
    """주제(신장/간/수유/임신/소아/고령자)별로 사용상 주의사항 문단을 최대 per_topic개 뽑는다.
    topics: 돌려줄 주제 목록(None이면 전부). 어떤 주제가 필요한지는 호출한 쪽(report.py)이 정한다."""
    paras = [(ti, t) for ti, t in paragraphs(xml) if not any(k in ti for k in _SKIP_ARTICLE)]
    out = {}
    for topic, kws in TOPICS.items():
        if topics is not None and topic not in topics:
            continue
        hit = [(ti, t) for ti, t in paras if any(k in t for k in kws)]
        hit.sort(key=lambda x: 0 if any(p in x[0] for p in _PRIORITY) else 1)     # 우선 항목 먼저(안정 정렬)
        if hit:
            out[topic] = [{"article": ti, "text": t if len(t) <= max_len else t[:max_len] + "…"} for ti, t in hit[:per_topic]]
    return out


def condition_notes(xml: str, keywords: list, per_term: int = 2, max_len: int = 260) -> list:
    """사용자가 입력한 질환 단어(keywords)가 허가문서 문단에 적혀 있는지 문자열로 찾아 그대로 인용한다.
    '투여하지 말 것(금기)' → '신중히 투여할 것' → 그 밖의 주의 순으로 앞에 둔다. 판정은 하지 않는다."""
    hit = [(ti, t) for ti, t in paragraphs(xml) if not any(k in ti for k in _SKIP_ARTICLE) and any(k in t for k in keywords)]
    rank = lambda ti: 0 if ("투여하지" in ti or "금기" in ti) else (1 if ("신중" in ti or "다음 환자" in ti) else 2)
    hit.sort(key=lambda x: rank(x[0]))
    return [{"article": ti, "text": t if len(t) <= max_len else t[:max_len] + "…"} for ti, t in hit[:per_term]]


if __name__ == "__main__":
    from pill_identify import KEY, _get
    from med_profile import PERMIT_DETAIL
    if not KEY:
        sys.exit("환경변수 DATA_GO_KR_KEY가 없습니다.")
    args = sys.argv[1:]
    kws = DEFAULT_KW
    if "--kw" in args:
        i = args.index("--kw"); kws, args = args[i + 1:], args[:i]
    for seq in args:
        rows = _get(PERMIT_DETAIL, {"item_seq": seq, "numOfRows": 1})
        if not rows:
            print(f"== {seq}: 허가 상세 없음"); continue
        r = rows[0]
        paras = paragraphs(r.get("NB_DOC_DATA"))
        print(f"== {seq} {r.get('ITEM_NAME')}  (주의사항 문단 {len(paras)}개)")
        hits = find_interactions(r.get("NB_DOC_DATA"), kws)
        for h in hits[:6]:
            print(f"  [{', '.join(h['keywords'])}] ({h['article']}) {h['text']}")
        if not hits:
            print("  (상호작용 항목에 키워드 없음)")
