"""KOTRA 해외시장뉴스 수집 (공공데이터포털 '대한무역투자진흥공사_해외시장뉴스' 오픈API)
→ data/kotra_news.json, docs/data/kotra_news.json

- Secret DATA_GO_KR_KEY 필요 (공공데이터포털 일반 인증키, 주가 수집과 같은 키)
- 의료바이오·생활소비재 분야 최근 글 중, 미용의료기기·피부·에스테틱·수술용 레이저 등 원텍과 관련된 글만 남김
- 저작권: KOTRA 해외시장뉴스는 공공누리 유형 표시(대부분 4유형: 출처표시·상업적 이용금지·변경금지).
  그래서 본문은 저장·가공하지 않고, 제목·국가·무역관·게시일·KOTRA가 단 키워드·원문 링크만 출처와 함께 게시함
"""
import html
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
OUTS = [BASE / "data" / "kotra_news.json", BASE / "docs" / "data" / "kotra_news.json"]
# 참고문서(인터페이스 명세)의 서비스 URL. 앞부분만 있는 주소도 예비로 시도
URLS = ["https://apis.data.go.kr/B410001/kotra_overseasMarketNews/ovseaMrktNews/ovseaMrktNews",
        "https://apis.data.go.kr/B410001/kotra_overseasMarketNews/ovseaMrktNews"]
INDUSTRIES = "I001206,I001198"  # 의료바이오, 생활소비재(뷰티)
LOOKBACK_DAYS = 21              # 매번 최근 3주치를 다시 확인 (늦게 올라오는 글 대비)
KEEP_DAYS = 120                 # 보관 기간

# 관련 판정: 제목·키워드·요약에 아래 말이 하나라도 있으면 관련
STRONG = ["미용의료", "미용 의료", "미용기기", "미용 기기", "피부미용", "에스테틱", "aesthetic", "의료미용", "의료 미용",
          "레이저", "laser", "고주파", "hifu", "하이푸", "초음파 리프팅", "리프팅", "피부과", "성형", "보톡스", "필러",
          "안티에이징", "뷰티 디바이스", "뷰티디바이스", "뷰티기기", "뷰티 기기", "홈뷰티", "의료관광", "시술",
          "전립선", "요로결석", "하지정맥", "정맥류", "치핵", "비뇨"]
# '의료기기'는 범위가 넓어 의료바이오 분야 글에서만 인정
MEDICAL = ["의료기기", "의료 기기", "의료장비", "의료 장비", "medical device"]
EXCLUDE = ["반려동물", "펫", "식품", "농산물", "수산", "제약 원료", "백신", "의약품 원료",
           # 화장품만 다루는 글은 제외 (위 STRONG 단어가 같이 있으면 유지)
           "화장품", "스킨케어", "색조", "선케어", "선크림", "향수", "그루밍", "k-뷰티", "k뷰티"]


def fetch(key, params):
    last = None
    for url in URLS:
        for attempt in range(3):
            try:
                r = requests.get(url, params={"serviceKey": key, "type": "json", **params}, timeout=30)
                if r.status_code == 404:
                    break  # 다음 주소로
                r.raise_for_status()
                j = r.json().get("response", {})
                code = str(j.get("header", {}).get("resultCode", ""))
                if code not in ("00", "0"):
                    raise RuntimeError(f"resultCode={code} {j.get('header', {}).get('resultMsg', '')}")
                items = (j.get("body") or {}).get("itemList") or {}
                items = items.get("item", items) if isinstance(items, dict) else items
                if isinstance(items, dict):
                    items = [items]
                return items or [], int((j.get("body") or {}).get("totalCnt") or 0)
            except Exception as e:  # noqa: BLE001
                last = e
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"KOTRA API 호출 실패: {last}")


def clean(v):
    return re.sub(r"\s+", " ", html.unescape(str(v or "")).replace('"', "")).strip()


def relevant(it):
    text = " ".join(clean(it.get(k)) for k in ("newsTitl", "kwrd", "cntntSumar", "cmdltNmKorn")).lower()
    if any(x.lower() in text for x in EXCLUDE) and not any(x.lower() in text for x in STRONG):
        return False
    if any(x.lower() in text for x in STRONG):
        return True
    return "I001206" in clean(it.get("indstCdList")) and any(x.lower() in text for x in MEDICAL)


def load_old():
    try:
        return json.loads(OUTS[0].read_text(encoding="utf-8")).get("items", [])
    except (OSError, ValueError):
        return []


def run():
    key = os.environ.get("DATA_GO_KR_KEY")
    if not key:
        print("[KOTRA] DATA_GO_KR_KEY 시크릿이 없어 건너뜀", file=sys.stderr)
        return
    now = datetime.now(KST)
    start = (now - timedelta(days=LOOKBACK_DAYS)).strftime("%Y%m%d")
    raw, total = [], 0
    try:
        for page in range(1, 6):  # 최대 500건
            items, total = fetch(key, {"numOfRows": 100, "pageNo": page, "search4": start,
                                       "search7": now.strftime("%Y%m%d"), "search5": INDUSTRIES, "search8": "Y"})
            raw += items
            if len(items) < 100:
                break
            time.sleep(0.5)
        if not raw:  # 날짜 조건 형식이 다를 수 있어 조건 없이 최신 글로 한 번 더
            print("[KOTRA] 날짜 조건 결과 0건 → 분야 조건만으로 최신 글 확인", file=sys.stderr)
            items, total = fetch(key, {"numOfRows": 100, "pageNo": 1, "search5": INDUSTRIES, "search8": "Y"})
            raw = items
    except RuntimeError as e:
        print(f"[KOTRA] {e} → 기존 자료 유지", file=sys.stderr)
        return

    # 기준이 바뀌어도 맞게: 예전에 저장한 글도 제목·키워드로 다시 걸러냄
    old = {i["id"]: i for i in load_old()
           if relevant({"newsTitl": i.get("title"), "kwrd": ",".join(i.get("keywords", [])), "indstCdList": i.get("industry_cd", "")})}
    found = now.strftime("%Y-%m-%d")
    for it in raw:
        sn = clean(it.get("bbstxSn"))
        if not sn or not relevant(it):
            continue
        rec = {
            "id": sn,
            "title": clean(it.get("newsTitl")),
            "country": clean(it.get("natn")),
            "region": clean(it.get("regn")),
            "office": clean(it.get("ovrofInfo")),
            "date": clean(it.get("othbcDt"))[:10],
            "type": clean(it.get("infoCl")),
            "industry": clean(it.get("indstCl")),
            "industry_cd": clean(it.get("indstCdList")),
            "keywords": [k.strip() for k in clean(it.get("kwrd")).split(",") if k.strip()][:6],
            "url": clean(it.get("kotraNewsUrl")),
            "license": clean(it.get("dataType")),
            "found": old.get(sn, {}).get("found", found),
        }
        old[sn] = rec
    cut = (now - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    items = sorted((i for i in old.values() if (i.get("date") or i["found"]) >= cut),
                   key=lambda i: (i.get("date") or "", i["id"]), reverse=True)
    out = {"updated_at": now.strftime("%Y-%m-%d %H:%M"),
           "source": "KOTRA 해외시장뉴스 (공공데이터포털 오픈API)",
           "note": "의료바이오·생활소비재 분야 중 미용의료기기·피부·에스테틱·수술용 레이저 관련 글 · 본문은 KOTRA 원문 링크에서 확인",
           "items": items}
    for p in OUTS:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[KOTRA] 조회 {len(raw)}건(전체 {total}) 중 관련 {sum(1 for i in raw if relevant(i))}건 → 보관 {len(items)}건")


if __name__ == "__main__":
    run()

    # 같은 공공데이터포털 키를 쓰는 '정부 지원사업 공고' 수집도 이 단계에서 함께 실행 (워크플로 수정 없이)
    try:
        import support_programs
        support_programs.run()
    except Exception as e:  # noqa: BLE001
        print(f"[지원사업] 실행 실패: {e}", file=sys.stderr)
