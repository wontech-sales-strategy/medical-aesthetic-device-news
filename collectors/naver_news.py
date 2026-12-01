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


def _hit(term, text, own_company):
    return bool(_own_hits(text, [term])) if term in own_company else (term.lower() in text.lower())


def _blog_count(term, headers, since, own_company):
    """최근 N일 블로그 글 수 (API 한도상 키워드당 최신 1,000건까지만 확인)."""
    links, capped = set(), False
    for start in range(1, 1000, 100):
        r = requests.get(BLOG_URL, headers=headers, timeout=15,
                         params={"query": term, "display": 100, "start": start, "sort": "date"})
        if r.status_code != 200:
            break
        items = r.json().get("items", [])
        old = False
        for it in items:
            if (it.get("postdate") or "") < since:
                old = True
                continue
            if _hit(term, f"{strip_html(it.get('title', ''))} {strip_html(it.get('description', ''))}", own_company):
                links.add(it.get("link"))
        if old or len(items) < 100:
            break
        if start == 901:
            capped = True
        time.sleep(0.1)
    return links, capped


def _youtube_count(term, key, since_iso, own_company):
    """최근 N일 유튜브 영상 수 (키워드당 최근 50개 확인, 검색 1회 100포인트)."""
    ids, token = set(), None
    for _ in range(1):  # 키워드가 많아 1페이지(최근 50개)만 확인: 하루 할당량 10,000포인트 안에서 운영
        params = {"part": "snippet", "q": term, "type": "video", "publishedAfter": since_iso, "maxResults": 50,
                  "regionCode": "KR", "relevanceLanguage": "ko", "key": key}
        if token:
            params["pageToken"] = token
        r = requests.get(YT_URL, params=params, timeout=15)
        if r.status_code != 200:
            print(f"[SNS] 유튜브 '{term}' 실패: {r.status_code} {r.text[:150]}", file=sys.stderr)
            break
        j = r.json()
        for it in j.get("items", []):
            sn = it.get("snippet", {})
            if _hit(term, f"{sn.get('title', '')} {sn.get('description', '')}", own_company):
                ids.add(it.get("id", {}).get("videoId"))
        token = j.get("nextPageToken")
        if not token:
            break
    return ids


def sns_buzz(cfg, client_id, client_secret):
    """메일 'SNS 언급' 칸용: 최근 7일 네이버 블로그·유튜브의 원텍/경쟁 브랜드 언급 수.
    네이버 검색 API 약관 고려 — 글 제목·내용·링크는 저장하지 않고 AI에도 넣지 않음.
    건수만 이번 실행의 임시 폴더(RUNNER_TEMP)에 남겨 메일 단계가 읽음. 저장소·대시보드에는 올리지 않음.
    아침 메일 작업에서만 실행 (수집 작업에서는 건너뜀)."""
    out_dir = os.environ.get("RUNNER_TEMP")
    if not out_dir or os.environ.get("GITHUB_WORKFLOW") != "영업부문 아침 메일":
        return
    sb = cfg.get("sns_buzz", {})
    own, comps, days = sb.get("own", []), sb.get("competitors", []), int(sb.get("days", 7))
    own_company = set(cfg.get("brand", {}).get("own_company", []))
    now = datetime.now(timezone(timedelta(hours=9)))
    since = (now - timedelta(days=days)).strftime("%Y%m%d")
    since_iso = (now - timedelta(days=days)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    headers = {"X-Naver-Client-Id": client_id, "X-Naver-Client-Secret": client_secret}
    yt_key = os.environ.get("YOUTUBE_API_KEY")

    aliases = sb.get("aliases", {})

    def side(terms, yt_terms):
        """전체(중복 글 1건으로) + 브랜드별(한글·영문 표기를 한 브랜드로 묶음) 건수. 글 내용·링크는 건수 계산 후 버림."""
        blog, yt, capped, brands = set(), set(), [], {}
        for t in terms:
            b, c = _blog_count(t, headers, since, own_company)
            blog |= b
            brands.setdefault(aliases.get(t, t), [set(), set()])[0].update(b)
            if c:
                capped.append(t)
        if yt_key:
            for t in yt_terms:
                v = _youtube_count(t, yt_key, since_iso, own_company)
                yt |= v
                brands.setdefault(aliases.get(t, t), [set(), set()])[1].update(v)
        return {"blog": len(blog), "youtube": len(yt) if yt_key else None, "capped": capped,
                "brands": {k: {"blog": len(b), "youtube": len(y) if yt_key else None}
                           for k, (b, y) in brands.items() if b or y}}

    data = {"days": days, "own": side(own, sb.get("youtube_own", own)),
            "comp": side(comps, sb.get("youtube_competitors", comps)), "youtube_on": bool(yt_key),
            "own_terms": own, "comp_terms": comps}
    with open(os.path.join(out_dir, "sns_buzz.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    print(f"[SNS] 최근 {days}일 원텍 블로그 {data['own']['blog']}·유튜브 {data['own']['youtube']} / "
          f"경쟁 블로그 {data['comp']['blog']}·유튜브 {data['comp']['youtube']} / 1,000건 상한 도달: {data['own']['capped'] + data['comp']['capped']}")


if __name__ == "__main__":
    run()
