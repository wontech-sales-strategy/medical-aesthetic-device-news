"""원텍 Medical Aesthetic Device News - 네이버 뉴스 수집기."""
import os
import sys
import time

import requests

import json
from datetime import datetime, timedelta, timezone

from utils import _own_hits, classify_categories, classify_segments, find_mentions, load_config, save_news, strip_html

API_URL = "https://openapi.naver.com/v1/search/news.json"


def fetch_keyword(keyword, client_id, client_secret, display, max_pages):
    headers = {"X-Naver-Client-Id": client_id, "X-Naver-Client-Secret": client_secret}
    results = []
    for page in range(max_pages):
        start = 1 + page * display
        if start > 1000:
            break
        params = {"query": keyword, "display": display, "start": start, "sort": "date"}
        resp = requests.get(API_URL, headers=headers, params=params, timeout=15)
        if resp.status_code != 200:
            print(f"[경고] '{keyword}' 요청 실패: {resp.status_code} {resp.text[:200]}", file=sys.stderr)
            break
        items = resp.json().get("items", [])
        if not items:
            break
        results.extend(items)
        time.sleep(0.1)
    return results


def run():
    cfg = load_config()
    src_cfg = cfg["sources"]["naver_news"]
    if not src_cfg.get("enabled", False):
        print("naver_news 비활성화")
        return

    client_id = os.environ.get("NAVER_CLIENT_ID")
    client_secret = os.environ.get("NAVER_CLIENT_SECRET")
    if not client_id or not client_secret:
        print("[오류] NAVER_CLIENT_ID / NAVER_CLIENT_SECRET 환경변수가 없습니다.", file=sys.stderr)
        sys.exit(1)

    keywords = list(dict.fromkeys(cfg.get("search_keywords", [])))
    display = src_cfg.get("display", 100)
    max_pages = src_cfg.get("max_pages", 2)

    collected = {}
    for kw in keywords:
        print(f"수집 중: {kw}")
        for raw in fetch_keyword(kw, client_id, client_secret, display, max_pages):
            title = strip_html(raw.get("title", ""))
            description = strip_html(raw.get("description", ""))
            link = raw.get("originallink") or raw.get("link")
            if not link or link in collected:  # 먼저 찾은 검색어 기준 유지 (기존 검색어로도 잡힌 기사는 추가 검수 대상 아님)
                continue
            combined = f"{title} {description}"
            if kw.lower() not in combined.lower():
                continue

            mentions = find_mentions(combined, cfg)
            item = {
                "title": title,
                "summary": description,
                "link": link,
                "source": "네이버 뉴스",
                "pub_date": raw.get("pubDate", ""),
                "matched_keyword": kw,
                "categories": classify_categories(combined, cfg),
                "segments": classify_segments(combined, cfg),
                "is_overseas": False,
                **mentions,
            }
            # 기존 대시보드/후속 코드 호환용 필드
            item["own_brand_mentions"] = mentions["own_company_mentions"] + mentions["own_product_mentions"]
            item["competitor_mentions"] = mentions["competitor_company_mentions"] + mentions["competitor_product_mentions"]
            collected[link] = item

    merged = save_news(list(collected.values()))
    print(f"완료: 이번 실행 {len(collected)}건 / 누적 {len(merged)}건")

    try:
        sns_buzz(cfg, client_id, client_secret)
    except Exception as e:  # noqa: BLE001  건수 집계 실패는 뉴스 수집에 영향 주지 않음
        print(f"[SNS] 집계 실패: {e}", file=sys.stderr)


BLOG_URL = "https://openapi.naver.com/v1/search/blog.json"
YT_URL = "https://www.googleapis.com/youtube/v3/search"


def _hit(term, text, own_company, excl=(), need=()):
    """검색어가 글에 있는지. excl에 있는 말이 같이 있으면 제외 (예: '코스젯' 중 ATR·SR 모델명이 적힌 글은 모델별로 따로 셈)."""
    low = text.lower()
    if any(x.lower() in low for x in excl):
        return False
    if need and not any(x.lower() in low for x in need):  # 예: 옛 제품명 '브이레이저'는 원텍 언급이 같이 있을 때만
        return False
    return bool(_own_hits(text, [term])) if term in own_company else (term.lower() in low)


def _blog_count(term, headers, cuts, own_company, excl=(), need=()):
    """기간별 블로그 글(링크 집합). cuts = {기간: 'YYYYMMDD'}. 가장 긴 기간까지 최신순으로 확인.
    API 한도상 키워드당 최신 1,000건까지만 볼 수 있어, 그 안에 기간 시작일까지 못 닿으면 해당 기간은 '이상(+)'으로 표시."""
    out, oldest_cut = {w: set() for w in cuts}, min(cuts.values())
    reached = False
    for start in range(1, 1000, 100):
        r = requests.get(BLOG_URL, headers=headers, timeout=15,
                         params={"query": term, "display": 100, "start": start, "sort": "date"})
        if r.status_code != 200:
            reached = True  # 오류 시 상한 표시는 하지 않음
            break
        items = r.json().get("items", [])
        for it in items:
            d = it.get("postdate") or ""
            if d < oldest_cut:
                reached = True
                continue
            if _hit(term, f"{strip_html(it.get('title', ''))} {strip_html(it.get('description', ''))}", own_company, excl, need):
                for w, c in cuts.items():
                    if d >= c:
                        out[w].add(it.get("link"))
        if reached or len(items) < 100:
            reached = True
            break
        time.sleep(0.1)
    last = items[-1].get("postdate", "") if not reached and items else ""
    capped = {w for w, c in cuts.items() if not reached and last >= c}
    return out, capped


def _youtube_count(term, key, cuts_iso, own_company, excl=(), need=()):
    """기간별 유튜브 영상(id 집합). 가장 긴 기간 안의 최신 영상 50개를 1회 검색(100포인트)으로 확인.
    50개가 꽉 차면 50번째 영상 날짜 이전 기간은 '이상(+)'으로 표시."""
    out = {w: set() for w in cuts_iso}
    params = {"part": "snippet", "q": term, "type": "video", "order": "date", "publishedAfter": min(cuts_iso.values()),
              "maxResults": 50, "regionCode": "KR", "relevanceLanguage": "ko", "key": key}
    r = requests.get(YT_URL, params=params, timeout=15)
    if r.status_code != 200:
        print(f"[SNS] 유튜브 '{term}' 실패: {r.status_code} {r.text[:150]}", file=sys.stderr)
        return out, set()
    items = r.json().get("items", [])
    for it in items:
        sn = it.get("snippet", {})
        if _hit(term, f"{sn.get('title', '')} {sn.get('description', '')}", own_company, excl, need):
            for w, c in cuts_iso.items():
                if (sn.get("publishedAt") or "") >= c:
                    out[w].add(it.get("id", {}).get("videoId"))
    last = (items[-1].get("snippet", {}).get("publishedAt") or "") if len(items) >= 50 else ""
    return out, {w for w, c in cuts_iso.items() if last and last >= c}


def sns_buzz(cfg, client_id, client_secret):
    """메일 'SNS 브랜드 버즈'용: 최근 1·7·30일 네이버 블로그·유튜브의 원텍/경쟁 브랜드 언급 수.
    네이버 검색 API 약관 고려 — 글 제목·내용·링크는 저장하지 않고 AI에도 넣지 않음.
    건수만 이번 실행의 임시 폴더(RUNNER_TEMP)에 남겨 메일 단계가 읽음. 저장소·대시보드에는 올리지 않음.
    아침 메일 작업에서만 실행 (수집 작업에서는 건너뜀)."""
    out_dir = os.environ.get("RUNNER_TEMP")
    if not out_dir or os.environ.get("GITHUB_WORKFLOW") != "영업부문 아침 메일":
        return
    sb = cfg.get("sns_buzz", {})
    own, comps = sb.get("own", []), sb.get("competitors", [])
    days, windows = int(sb.get("days", 7)), [int(w) for w in sb.get("windows", [1, 7, 30])]
    own_company = set(cfg.get("brand", {}).get("own_company", []))
    kst = timezone(timedelta(hours=9))
    today0 = datetime.now(kst).replace(hour=0, minute=0, second=0, microsecond=0)
    # n일 = (오늘-n)일 0시 이후. 1일 = 어제 0시부터 지금까지
    cuts = {str(w): (today0 - timedelta(days=w)).strftime("%Y%m%d") for w in windows}
    cuts_iso = {str(w): (today0 - timedelta(days=w)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") for w in windows}
    headers = {"X-Naver-Client-Id": client_id, "X-Naver-Client-Secret": client_secret}
    yt_key = os.environ.get("YOUTUBE_API_KEY")
    aliases = sb.get("aliases", {})
    excl, need = sb.get("exclude_if", {}), sb.get("require_with", {})

    def side(terms, yt_terms):
        """전체(한 글은 1건) + 브랜드별(한글·영문 표기를 한 브랜드로 묶음) 기간별 건수. 글 내용·링크는 건수 계산 후 버림."""
        tot = {"blog": {w: set() for w in cuts}, "youtube": {w: set() for w in cuts}}
        cap = {"blog": set(), "youtube": set()}
        brands = {}

        def add(ch, t, found, capped):
            br = brands.setdefault(aliases.get(t, t), {"blog": {w: set() for w in cuts}, "youtube": {w: set() for w in cuts},
                                                       "cap_blog": set(), "cap_youtube": set(), "q": t})
            for w in cuts:
                tot[ch][w] |= found[w]
                br[ch][w] |= found[w]
            cap[ch] |= capped
            br["cap_" + ch] |= capped

        for t in terms:
            add("blog", t, *_blog_count(t, headers, cuts, own_company, excl.get(t, ()), need.get(t, ())))
        if yt_key:
            for t in yt_terms:
                add("youtube", t, *_youtube_count(t, yt_key, cuts_iso, own_company, excl.get(t, ()), need.get(t, ())))
        n = lambda d: {w: len(v) for w, v in d.items()}
        return {"blog": n(tot["blog"]), "youtube": n(tot["youtube"]) if yt_key else None,
                "cap_blog": sorted(cap["blog"]), "cap_youtube": sorted(cap["youtube"]),
                "brands": {k: {"blog": n(v["blog"]), "youtube": n(v["youtube"]) if yt_key else None,
                               "cap_blog": sorted(v["cap_blog"]), "cap_youtube": sorted(v["cap_youtube"]), "q": v["q"]}
                           for k, v in brands.items() if any(v["blog"][w] or v["youtube"][w] for w in cuts)}}

    data = {"days": days, "windows": [str(w) for w in windows], "youtube_on": bool(yt_key),
            "own": side(own, sb.get("youtube_own", own)), "comp": side(comps, sb.get("youtube_competitors", comps))}
    with open(os.path.join(out_dir, "sns_buzz.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    print(f"[SNS] 원텍 블로그 {data['own']['blog']} 유튜브 {data['own']['youtube']} / "
          f"경쟁 블로그 {data['comp']['blog']} 유튜브 {data['comp']['youtube']} / "
          f"상한 도달 기간: 원텍 {data['own']['cap_blog']}{data['own']['cap_youtube']} 경쟁 {data['comp']['cap_blog']}{data['comp']['cap_youtube']}")

if __name__ == "__main__":
    run()
