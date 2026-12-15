"""정부 지원사업 공고 수집 (공공데이터포털 '중소벤처기업부_중소기업 지원사업 공고 조회 서비스' = 기업마당 공고)
→ data/support_programs.json, docs/data/support_programs.json

- Secret DATA_GO_KR_KEY (공공데이터포털 일반 인증키, KOTRA·주가 수집과 같은 키)
- 중앙부처·지자체·유관기관(KOTRA, 보건산업진흥원 등) 공고 중
  의료기기·미용·헬스케어 관련이거나, 의료기기 관련 기관이 수행하는 수출·해외진출 사업만 남김
- 신청기간이 끝난 공고, 다른 지역 전용 공고, 소상공인·창업·정책자금 공고는 제외
- 공고에 '중견'이 있으면 '중견 가능', 그 외는 '대상 확인'(기업마당 지원대상이 대부분 '중소기업'으로만 표시돼 있어서)
- 공고 제목·기관·기간·링크는 공개 정보라 대시보드에 게시
"""
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parents[1]
KST = timezone(timedelta(hours=9))
OUTS = [BASE / "data" / "support_programs.json", BASE / "docs" / "data" / "support_programs.json"]
URL = "https://apis.data.go.kr/1421000/bizinfo/pblancBsnsService"
PAGES = 10  # 최신 공고 1,000건까지 확인 (일일 허용 10,000회)

# 의료기기 관련 (넓은 말 '의료·미용·병원'만으로는 '착한가격업소(미용실)' 같은 공고가 섞여서 구체적인 말만 사용)
MED = ["의료기기", "의료 기기", "의료장비", "의료 장비", "의료바이오", "의료·바이오", "메디컬", "medical", "디지털헬스",
       "디지털 헬스", "헬스케어", "메디엑스포", "kimes", "medica", "arab health", "미용 전시회", "미용전시회",
       "china beauty expo", "cbe", "에스테틱", "미용의료", "피부미용", "레이저", "보건산업"]
MED_ORGS = ["보건산업진흥원", "의료기기산업협회", "의료기기안전정보원", "의료기기협동조합", "첨단의료산업진흥재단",
            "의료기기산업진흥원", "의료기기산업"]
EXPORT = ["수출", "해외", "전시회", "박람회", "한국관", "상담회", "바이어", "무역", "글로벌", "인증", "마케팅", "통상", "임상"]
# 원텍과 맞지 않는 공고 (소상공인·창업·정책자금·인력·연구과제 등)
EXCLUDE = ["착한가격업소", "소상공인", "육성자금", "정책자금", "융자", "이차보전", "보증", "일경험", "인턴", "유학생", "창업",
           "정보보호", "에너지", "신약", "투자이음", "라이브커머스", "국제공동연구", "공동연구", "연구개발과제", "k-뷰티론"]
OWN_REGIONS = ["대전", "경기"]  # 원텍 사업장 소재지(대전 본사, 판교 사무실): '[지역]'이 붙은 공고는 이 지역만 남김


def g(d, *keys):
    for k in keys:
        v = d.get(k)
        if v not in (None, ""):
            return re.sub(r"\s+", " ", str(v)).strip()
    return ""


def items_of(obj):
    """응답 구조가 조금 달라도 공고 목록(딕셔너리 리스트)을 찾아냄."""
    if isinstance(obj, list):
        if obj and all(isinstance(x, dict) for x in obj) and any("pblancNm" in x or "pblancId" in x for x in obj):
            return obj
        for x in obj:
            r = items_of(x)
            if r:
                return r
    elif isinstance(obj, dict):
        if "pblancNm" in obj or "pblancId" in obj:
            return [obj]
        for v in obj.values():
            r = items_of(v)
            if r:
                return r
    return []


def fetch(key, page):
    last = None
    for attempt in range(3):
        try:
            r = requests.get(URL, params={"serviceKey": key, "dataType": "json", "pageNo": page, "numOfRows": 100}, timeout=30)
            r.raise_for_status()
            j = r.json()
            code = str(((j.get("response") or {}).get("header") or {}).get("resultCode", "00"))
            if code not in ("00", "0", "000"):
                raise RuntimeError(f"resultCode={code}")
            return items_of(j)
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"지원사업 API 호출 실패: {last}")


def period(text):
    """'20261201 ~ 20261218', '2026-12-01 ~ 2026-12-18' 등에서 시작·마감일. 상시·예산소진은 마감 None."""
    ds = re.findall(r"(20\d{2})[.\-/]?(\d{2})[.\-/]?(\d{2})", text or "")
    ds = [f"{y}-{m}-{d}" for y, m, d in ds]
    return (ds[0] if ds else ""), (ds[1] if len(ds) > 1 else (ds[0] if len(ds) == 1 and "~" in (text or "") else ""))


def classify(it):
    title = g(it, "pblancNm", "title")
    org = " ".join([g(it, "jrsdInsttNm", "author"), g(it, "excInsttNm")])
    text = " ".join([title, g(it, "bsnsSumryCn", "description"), g(it, "hashtags", "hashTags"), org,
                     g(it, "pldirSportRealmLclasCodeNm", "lcategory")]).lower()
    # '[강원]'처럼 지역이 붙은 공고는 그 지역 기업 대상 → 대전·경기만 남김
    m = re.match(r"\s*\[([^\]]+)\]", title)
    if m and not any(r in m.group(1) for r in OWN_REGIONS):
        return None
    if any(x.lower() in text for x in EXCLUDE):
        return None
    tgt = g(it, "trgetNm", "target")
    if tgt in ("소상공인", "창업벤처", "예비창업자"):
        return None
    med_org = any(x.lower() in org.lower() for x in MED_ORGS)
    med = any(x.lower() in text for x in MED)
    export = any(x.lower() in text for x in EXPORT)
    kotra = "대한무역투자진흥공사" in org or "kotra" in org.lower()
    if not (med or (med_org and export)):
        return None
    # 기업마당 '지원대상'은 대부분 '중소기업'으로만 표시돼 중견 신청 가능 여부를 가릴 수 없음
    # → 제목·요약에 '중견'이 있으면 '중견 가능', 그 외에는 '대상 확인'
    body = " ".join([title, g(it, "bsnsSumryCn", "description"), tgt])
    elig = "중견 가능" if "중견" in body else "대상 확인"
    return {"export": export, "kotra": kotra, "med_org": med_org, "elig": elig}


def run():
    key = os.environ.get("DATA_GO_KR_KEY")
    if not key:
        print("[지원사업] DATA_GO_KR_KEY 시크릿이 없어 건너뜀", file=sys.stderr)
        return
    now = datetime.now(KST)
    today = now.strftime("%Y-%m-%d")
    raw = []
    try:
        for page in range(1, PAGES + 1):
            items = fetch(key, page)
            raw += items
            if len(items) < 100:
                break
            time.sleep(0.3)
    except RuntimeError as e:
        print(f"[지원사업] {e} → 기존 자료 유지", file=sys.stderr)
        if not raw:
            return
    out, seen = [], set()
    for it in raw:
        pid = g(it, "pblancId", "seq") or g(it, "pblancNm")
        if pid in seen:
            continue
        seen.add(pid)
        c = classify(it)
        if not c:
            continue
        pr = g(it, "reqstBeginEndDe", "reqstDt")
        start, end = period(pr)
        if end and end < today:
            continue
        url = g(it, "pblancUrl", "link")
        if url.startswith("/"):
            url = "https://www.bizinfo.go.kr" + url
        out.append({
            "id": pid, "title": g(it, "pblancNm", "title"),
            "org": g(it, "jrsdInsttNm", "author"), "exec": g(it, "excInsttNm"),
            "period": pr, "start": start, "end": end, "target": g(it, "trgetNm", "target")[:80],
            "category": g(it, "pldirSportRealmLclasCodeNm", "lcategory"),
            "url": url, "posted": g(it, "creatPnttm", "pubDate")[:10], **c,
        })
    # 마감 빠른 순 (상시·미정은 뒤로), 같은 날이면 중견 가능 먼저
    out.sort(key=lambda x: (x["end"] or "9999", x["elig"] != "중견 가능"))
    data = {"updated_at": now.strftime("%Y-%m-%d %H:%M"),
            "source": "기업마당 지원사업 공고 (중소벤처기업부, 공공데이터포털 오픈API)",
            "note": "의료기기·미용·헬스케어 관련 또는 의료기기 관련 기관의 수출·해외진출 사업 · 신청기간 지난 공고 제외 · 지원대상은 공고 원문 확인",
            "items": out}
    for p in OUTS:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[지원사업] 조회 {len(raw)}건 중 관련·진행중 {len(out)}건 (중견 가능 {sum(1 for x in out if x['elig'] == '중견 가능')}건)"
          + (f" · 응답 항목 예: {sorted(raw[0].keys())[:25]}" if raw else ""))


if __name__ == "__main__":
    run()
