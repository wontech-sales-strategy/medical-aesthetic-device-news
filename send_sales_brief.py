"""WONTECH Sales Morning Brief - 영업부문 평일 아침 메일.
기사는 직전 아침 이후(월요일은 금요일 아침 이후), 상단 숫자 카드는 최근 7일(대시보드 '주간'과 같은 기준).

구성
  ① 오늘의 영업 포인트 3줄
  ② 경쟁사 동향 (회사별)
  ③ 원텍 언급 기사
  ④ 해외 시장 소식 (국가별)
  ⑤ 시장 지표 카드 (생산·수출·수입·경쟁사 매출·의원 수)
  ⑥ 이번 주·다음 주 학회·전시회

환경변수 (GitHub Secrets)
  SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD : 회사 메일 발송 계정 (있으면 우선 사용)
  GMAIL_ADDRESS, GMAIL_APP_PASSWORD  : 회사 메일 설정이 없을 때 쓰는 Gmail 계정
  SALES_EMAIL_TO                     : 영업부문 수신자 (쉼표로 구분)
  SALES_EMAIL_TEST_TO                : 테스트 수신자 (쉼표로 구분)
  SALES_EMAIL_REPLY_TO               : (선택) 답장 받을 회사 메일
  GEMINI_API_KEY                     : (선택) Google AI Studio 무료 키 → 요약·영업 포인트 작성
  SEND_MODE                          : all(기본) / test / preview(발송 없이 미리보기 파일만)
"""
import html
import json
import os
import re
import smtplib
import ssl
import sys
import time
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.header import Header
from email.utils import format_datetime, formataddr, getaddresses, parsedate_to_datetime

import requests

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(BASE, "collectors"))
from utils import load_config  # noqa: E402

KST = timezone(timedelta(hours=9))
WEEKDAY = "월화수목금토일"

# ── 디자인 토큰 (원텍 CI) ──
OR = "#FF4700"      # WONTECH orange
OR_SOFT = "#FFF1EA"
INK = "#1A1A1A"
SUB = "#6B6B6B"
MUTED = "#9A9A94"
LINE = "#ECE8E3"
BG = "#F4F2EF"
FONT = "'Malgun Gothic','Apple SD Gothic Neo',Arial,sans-serif"

DEFAULT_GROUPS = {
    "클래시스": ["클래시스", "Classys", "CLASSYS", "슈링크", "Shurink", "울트라포머", "Ultraformer", "볼뉴머", "Volnewmer", "쿼드세이", "포트라", "울핏", "스카이저", "리팟", "펜토", "클라투", "시크릿 듀오"],
    "제이시스메디칼": ["제이시스", "Jeisys", "덴서티", "포텐자", "Potenza", "리니어지", "LinearZ", "덴서티 누아", "트라이빔", "셀렉V"],
    "루트로닉·사이노슈어": ["루트로닉", "Lutronic", "사이노슈어", "Cynosure", "세르프", "XERF", "피코플러스", "PicoPlus"],
    "멀츠 (울쎄라)": ["멀츠", "Merz", "울쎄라", "Ultherapy"],
    "솔타 (써마지)": ["솔타", "Solta", "써마지", "Thermage", "프락셀", "Fraxel"],
    "인모드": ["인모드", "InMode", "모피어스", "Morpheus8"],
    "비올메디컬": ["비올", "VIOL", "실펌", "Sylfirm", "셀리뉴", "스칼렛", "실펌X", "Sylfirm X"],
    "하이로닉": ["하이로닉", "Hironic", "더블로", "Doublo", "브이로", "V-RO", "실크로", "더블로 골드", "피코하이", "미글로우", "시너젯", "플라소닉", "울트라베라"],
    "아스테라시스": ["아스테라시스", "Asterasys", "리프테라", "Liftera", "쿨페이즈", "쿨소닉"],
    "레이저옵텍": ["레이저옵텍", "Laseroptek", "헬리오스", "HELIOS", "피콜로", "PicoLO", "바스큐라", "VASCURA", "스컬피오", "SCULPIO"],
}
PRIORITY_CATS = {"신제품·출시": 3, "인허가·규제": 3, "시장동향": 2, "글로벌사업": 2, "학회·임상": 1}


# ───────────────────────── 데이터 ─────────────────────────
def load_json(name, default):
    path = os.path.join(BASE, "data", name)
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return default


def pub_dt(item):
    try:
        dt = parsedate_to_datetime(item.get("pub_date", ""))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def window_items(items, now, hours=None):
    # 기사: 월요일은 금요일 아침 이후(약 74시간), 그 외는 직전 아침 이후(약 26시간)
    if hours is None:
        hours = 74 if now.weekday() == 0 else 26
    since = now - timedelta(hours=hours)
    return [i for i in items if (pub_dt(i) or since) > since], hours


def text_of(i):
    return f"{i.get('title', '')} {i.get('summary', '')}"


def score(item, terms):
    t = item.get("title", "").lower()
    s = 3 if any(x.lower() in t for x in terms) else 1
    cats = item.get("categories", [])
    s += max([PRIORITY_CATS.get(c, 0) for c in cats] or [0])
    if cats == ["기타"]:
        s -= 2
    # 병의원 홍보성 칼럼·연예 기사는 영업 정보 가치가 낮아 뒤로
    if re.search(r"원장|칼럼|맞춤|중요|고려할|도움|주의|비결|고백|미모|동안", item.get("title", "")):
        s -= 2
    s += min(item.get("_dup", 0), 3) * 0.5  # 여러 매체가 보도한 이슈일수록 가산
    return s


def _grams(t):
    t = re.sub(r"[^0-9a-z가-힣]", "", (t or "").lower())
    return {t[k:k + 2] for k in range(len(t) - 1)}


def dedupe(items):
    """같은 사건을 다룬 기사(제목 유사도 0.45 이상)는 1건으로 묶고 _dup에 중복 수 기록."""
    reps = []
    for i in sorted(items, key=lambda x: pub_dt(x) or datetime.min.replace(tzinfo=timezone.utc)):
        g = _grams(i.get("title"))
        sg = _grams(i.get("summary", "")[:120])
        for r in reps:
            rg, rs = r["_g"], r["_sg"]
            same_title = g and rg and len(g & rg) / len(g | rg) >= 0.45
            same_body = sg and rs and len(sg & rs) / len(sg | rs) >= 0.5
            if same_title or same_body:
                r["_dup"] = r.get("_dup", 0) + 1
                break
        else:
            i = dict(i, _g=g, _sg=sg, _dup=0)
            reps.append(i)
    return reps


def pick_groups(items, groups, per_group=3):
    used, out = set(), []
    for name, terms in groups.items():
        # 제목에 회사·제품명이 들어간 기사만 (본문 스치듯 언급 제외)
        hits = [i for i in items if i["link"] not in used and any(x.lower() in i.get("title", "").lower() for x in terms)]
        hits.sort(key=lambda i: (score(i, terms), pub_dt(i) or datetime.min.replace(tzinfo=timezone.utc)), reverse=True)
        sel = []
        for i in hits:  # 같은 회사 안에서 비슷한 이야기는 1건만
            g = i.get("_g") or _grams(i.get("title"))
            if all(len(g & (j.get("_g") or set())) / max(1, len(g | (j.get("_g") or set()))) < 0.3 for j in sel):
                sel.append(i)
            if len(sel) >= per_group:
                break
        for i in sel:
            used.add(i["link"])
        if sel:
            out.append((name, sel, len(hits)))
    others = [i for i in items if i["link"] not in used and i.get("competitor_mentions")
              and any(m.lower() in i.get("title", "").lower() for m in i.get("competitor_mentions", []))]
    others.sort(key=lambda i: score(i, i.get("competitor_mentions", [])), reverse=True)
    pick, seen_co = [], set()
    for i in others:  # 기타 경쟁사는 회사당 1건
        key = (i.get("competitor_company_mentions") or i.get("competitor_mentions"))[0].lower()
        if key not in seen_co:
            pick.append(i)
            seen_co.add(key)
        if len(pick) >= 4:
            break
    if pick:
        out.append(("기타 경쟁사", pick, len(others)))
        used.update(i["link"] for i in pick)
    return out, used


SURG_CATS = ["비뇨·결석", "정맥·치핵", "여성·CO2", "통증·PBM"]


def pick_surgical(window, news, now, used, limit=6):
    """써지컬 동향: 분야(비뇨·정맥·여성·통증)별 최대 2건. 오늘 기사가 2건 미만이면 최근 7일로 넓힘."""
    span = "오늘"
    pool = [i for i in window if i["link"] not in used]
    if len(pool) < 2:
        since = now - timedelta(days=7)
        pool = dedupe([i for i in news if i.get("segments") == ["써지컬"] and (pub_dt(i) or since) >= since and i["link"] not in used])
        span = "최근 7일"
    def rank(i):  # 경쟁사·원텍 제품 언급, 국내 기사, 홍보성 칼럼 제외 순으로 우선
        return (score(i, i.get("competitor_mentions", [])) + (2 if i.get("competitor_mentions") else 0)
                - (1 if i.get("is_overseas") else 0), pub_dt(i) or now)
    out, n = [], 0
    for cat in SURG_CATS + ["기타"]:
        hits = [i for i in pool if (cat in (i.get("categories") or [])) or
                (cat == "기타" and not set(SURG_CATS) & set(i.get("categories") or []))]
        hits = [i for i in hits if all(i["link"] not in {x["link"] for x in its} for _, its, _ in out)]
        hits.sort(key=rank, reverse=True)
        sel = hits[: min(2, limit - n)]
        if sel:
            out.append((cat if cat != "기타" else "기타 써지컬", sel, len(hits)))
            n += len(sel)
        if n >= limit:
            break
    return out, span


# ───────────────────────── AI 요약 (Google Gemini 무료 등급) ─────────────────────────
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


AI_STATE = {"start": None, "down": False}
AI_BUDGET_SEC = 240  # AI에 쓰는 시간은 최대 4분. 넘으면 AI 없이 바로 발송


def _chat(prompt, models, key):
    """Gemini API 무료 등급 호출. 모델을 바꿔가며 재시도."""
    if AI_STATE["start"] is None:
        AI_STATE["start"] = time.time()
    if AI_STATE["down"]:
        raise RuntimeError("앞선 AI 호출 실패 → 이번 발송은 AI 생략")
    last = None
    for model in models:
        for attempt in range(4):
            try:
                r = requests.post(
                    GEMINI_URL.format(model=model),
                    headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                    json={"systemInstruction": {"parts": [{"text": SYSTEM}]},
                          "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                          "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"}},
                    timeout=90,
                )
                if time.time() - AI_STATE["start"] > AI_BUDGET_SEC:
                    AI_STATE["down"] = True
                    raise RuntimeError(f"AI 시간 한도({AI_BUDGET_SEC}초) 초과 → AI 생략")
                if r.status_code in (500, 503) and attempt < 3:  # 구글 서버 혼잡(일시적) → 20·40·60초 대기 후 재시도
                    wait = 20 * (attempt + 1)
                    print(f"  [AI] {model} 서버 혼잡({r.status_code}) → {wait}초 후 재시도", file=sys.stderr)
                    time.sleep(wait)
                    continue
                if r.status_code == 429 and attempt < 3:  # 무료 한도 초과 → 안내된 시간만큼 대기 후 재시도
                    wait = re.search(r'"retryDelay":\s*"(\d+)', r.text)
                    if not wait or "PerDay" in r.text:  # 하루 무료 한도 소진 → 기다려도 소용없음
                        AI_STATE["down"] = True
                        raise RuntimeError("AI 하루 무료 한도 소진 → 오늘은 AI 없이 발송")
                    wait = min(int(wait.group(1)) + 2, 65) if wait else 35
                    print(f"  [AI] {model} 한도 초과(429) → {wait}초 대기: {r.text[:160]!r}", file=sys.stderr)
                    time.sleep(wait)
                    continue
                if r.status_code != 200:
                    raise RuntimeError(f"HTTP {r.status_code} {r.text[:200]!r}")
                text = "".join(p.get("text", "") for p in r.json()["candidates"][0]["content"]["parts"])
                m = re.search(r"\{.*\}", text, re.S)
                print(f"  [AI] 성공: {model}")
                time.sleep(5)  # 무료 등급 분당 한도 보호
                return json.loads(m.group(0)) if m else None
            except Exception as e:
                last = e
                print(f"  [AI] {model} 실패: {e}", file=sys.stderr)
                break
        if AI_STATE["down"]:
            break
    AI_STATE["down"] = True
    raise RuntimeError(last)


SYSTEM = ("당신은 한국 미용의료기기 회사 원텍(WONTECH, 제품: 올리지오·타이탄·피코케어·라비앙)의 영업전략팀 애널리스트입니다. "
          "주어진 기사 정보만 근거로 쓰고, 기사에 없는 사실·숫자는 절대 만들지 마세요. 추정이면 '~로 보임'처럼 밝히세요. "
          "한국어, 간결한 존댓말. 반드시 JSON만 출력하세요.")


def _ai_models(cfg):
    ai_cfg = cfg.get("sales_email", {}).get("ai", {})
    key = os.environ.get("GEMINI_API_KEY")
    if not key or not ai_cfg.get("enabled", True):
        return None, None
    models = [m for m in (ai_cfg.get("models") or []) if m.startswith("gemini")] or ["gemini-flash-latest", "gemini-flash-lite-latest"]
    return models, key


def ai_dedupe(cfg, comp_groups, per_group):
    """같은 회사 안에서 같은 사건을 다룬 기사를 AI로 묶어 1건만 남김. 실패하면 앞에서부터 per_group건."""
    models, key = _ai_models(cfg)
    flat = [(gi, i) for gi, (_, its, _) in enumerate(comp_groups) for i in its]
    drop = set()
    if models and flat:
        rows = [{"id": n, "group": comp_groups[gi][0], "title": i.get("title", ""), "summary": i.get("summary", "")[:100]}
                for n, (gi, i) in enumerate(flat)]
        try:
            data = _chat(
                "같은 group 안에서 '같은 사건·같은 발표'를 다룬 기사끼리 묶으세요. 제목이 달라도 내용이 같은 소식이면 같은 묶음입니다. "
                "각 묶음의 첫 id는 정보가 가장 충실한 기사로 하세요. 혼자인 기사는 쓰지 마세요.\n"
                '형식: {"same":[[id,id,...], ...]}\n기사:\n' + json.dumps(rows, ensure_ascii=False), models, key) or {}
            for grp in data.get("same") or []:
                ids = [k for k in grp if isinstance(k, int) and 0 <= k < len(flat)]
                if len(ids) < 2:
                    continue
                keep = flat[ids[0]][1]
                for k in ids[1:]:
                    if flat[k][0] == flat[ids[0]][0] and flat[k][1] is not keep:
                        drop.add(id(flat[k][1]))
                        keep["_dup"] = keep.get("_dup", 0) + 1 + flat[k][1].get("_dup", 0)
            print(f"  [AI] 중복 기사 {len(drop)}건 묶음")
        except Exception as ex:
            print(f"[경고] AI 중복 묶기 실패 → 기존 방식 사용: {ex}", file=sys.stderr)
    out = []
    for name, its, total in comp_groups:
        keep = [i for i in its if id(i) not in drop][:(4 if name == "기타 경쟁사" else per_group)]
        if not keep and its:  # 안전장치: 제목에 회사명이 있는 기사이므로 최소 1건은 유지
            keep = its[:1]
        if keep:
            out.append((name, keep, total))
    return out


# 칼럼·기자수첩 등 의견 기사: 섹션에는 남기되 Today's Top 3에서는 제외
OPINION_RE = re.compile(r"^\s*[\[【(<〈]\s*(기자수첩|취재수첩|기자의\s*눈|칼럼|.{0,6}칼럼|사설|기고|독자기고|시론|오피니언|데스크|논단|발언대|기자석)")


def is_opinion(item):
    return bool(OPINION_RE.match(item.get("title", "") or ""))


def ai_enrich(cfg, comp_groups, own_items, overseas, surgical=()):
    models, token = _ai_models(cfg)
    if not models:
        return None
    catalog = [(g, i) for g, its, _ in comp_groups for i in its]
    catalog += [("원텍", i) for i in own_items] + [(f"해외·{i.get('country', '')}", i) for i in overseas]
    catalog += [(f"써지컬·{g}", i) for g, its, _ in surgical for i in its]
    if not catalog:
        return None
    by_link = {}
    try:
        # 1) 기사별 요약·영업 포인트 (무료 등급 일일 호출 수를 아끼려고 한 번에 처리)
        for start in range(0, len(catalog), 60):
            chunk = catalog[start:start + 60]
            rows = [{"id": k, "group": g, "title": i.get("title", ""), "summary": i.get("summary", "")[:160]}
                    for k, (g, i) in enumerate(chunk)]
            data = _chat(
                "각 기사에 대해 영업사원용 요약과 영업 포인트를 쓰세요.\n"
                "[요약] 기사의 핵심 사실(누가·무엇을·숫자)을 1~2문장으로.\n"
                "[영업 포인트] 원텍 영업사원이 병원 원장님 상담이나 경쟁 대응에서 바로 쓸 수 있는 구체적인 1문장만 쓰세요. "
                "기사 속 사실(제품명·숫자·시장·시술명)을 반드시 근거로 하고, 원텍 제품(에스테틱: 올리지오·타이탄·피코케어·라비앙 등 / "
                "써지컬: 홀린원(홀뮴 레이저·결석·전립선비대증), 베인케어(하지정맥류·치핵 레이저), 벨라도나(질 타이트닝), 스카힐(CO2 프랙셔널), 엘리제(통증 레이저))과 연결될 때만 쓰세요. "
                "예: '포텐자 팁 누적 400만 개 → 소모품 비용을 묻는 원장님께 장비별 시술당 소모품 비용 비교 자료로 대응'. "
                "'참고해야', '모니터링', '대응해야 할 것으로 보입니다', '강조하는 방향으로' 같은 일반론은 금지합니다. "
                "구체적으로 쓸 내용이 없으면 반드시 빈 문자열로 두세요(대부분의 기사는 빈 문자열이어도 됩니다).\n"
                '형식: {"items":{"<id>":{"summary":"...","point":"..."}}}\n'
                "해외 기사(영문 등)도 요약은 한국어로 쓰되 제목은 번역하지 마세요.\n기사:\n"
                + json.dumps(rows, ensure_ascii=False), models, token) or {}
            for k, (g, i) in enumerate(chunk):
                by_link[i["link"]] = (data.get("items") or {}).get(str(k)) or {}
        # 2) 오늘의 영업 포인트 3줄 (제목·요약만 사용)
        brief = [{"id": n, "group": g, "title": i.get("title", ""),
                  "summary": (by_link.get(i["link"], {}).get("summary") or i.get("summary", ""))[:120]}
                 for n, (g, i) in enumerate(catalog[:30]) if not is_opinion(i)]
        data = _chat(
            "아래 기사 중 오늘 아침 영업사원이 꼭 알아야 할 이슈 3개를 고르고, 각각 60자 내외 1문장으로 쓰세요. "
            "경쟁사 신제품·인허가·실적, 원텍 소식, 시장 변화 순으로 우선하세요. 에스테틱·써지컬(group이 '써지컬·'로 시작) 구분 없이 중요도로 고르세요. "
            "기사 제목·요약에 적힌 사실만 쓰고, '~로 보입니다', '~인 것으로 보입니다', '~할 전망' 같은 추측 표현은 쓰지 마세요. "
            "고유명사(인물·제품·회사)가 기사에 있으면 그대로 쓰세요.\n"
            '형식: {"issues":[{"text":"...","id":기사id}, ... 3개]}\n기사:\n' + json.dumps(brief, ensure_ascii=False),
            models, token) or {}
    except Exception as e:  # AI 실패 시 규칙 기반으로 발송
        print(f"[경고] AI 요약 실패 → 규칙 기반으로 작성: {e}", file=sys.stderr)
        return {"issues": [], "items": by_link} if by_link else None
    issues = []
    for it in (data.get("issues") or [])[:3]:
        k = it.get("id")
        if isinstance(k, int) and 0 <= k < len(catalog) and is_opinion(catalog[k][1]):
            continue  # 안전장치: 칼럼이 골라져도 제외
        link = catalog[k][1]["link"] if isinstance(k, int) and 0 <= k < len(catalog) else ""
        if it.get("text"):
            issues.append({"text": it["text"], "link": link})
    return {"issues": issues, "items": by_link}


# ───────────────────────── HTML 조각 ─────────────────────────
def e(s):
    return html.escape(str(s or ""))


def fmt_date(i):
    d = pub_dt(i)
    return d.astimezone(KST).strftime("%m/%d") if d else ""


def more_link(dash, query="", anchor="newsTop"):
    """대시보드의 해당 화면(탭·기간)으로 바로 가는 링크."""
    if not dash:
        return ""
    from urllib.parse import urlencode
    return f"{dash}{'?' + urlencode(query) if query else ''}{'#' + anchor if anchor else ''}"


def section(num, title, sub="", more=""):
    """섹션 제목: 왼쪽 번호·제목, 오른쪽 한 줄(설명 + '더 보기' 작은 버튼)."""
    more_html = (f'<a href="{e(more)}" target="_blank" style="display:inline-block;margin-left:8px;padding:3px 9px;border:1px solid {OR};'
                 f'border-radius:10px;font:700 10px {FONT};color:{OR};text-decoration:none;white-space:nowrap">대시보드 →</a>'
                 if more else "")
    return f"""<!--SEC:{e(title)}-->
<tr><td style="padding:34px 32px 12px">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>
    <td style="vertical-align:bottom;white-space:nowrap">
      <span style="display:inline-block;font:800 11px {FONT};color:#fff;background:{OR};border-radius:3px;padding:2px 6px;margin-right:9px;vertical-align:3px">{num}</span><span style="font:800 18px {FONT};color:{INK};letter-spacing:-0.3px">{e(title)}</span>
    </td>
    <td align="right" style="font:400 11px {FONT};color:{MUTED};vertical-align:bottom;padding-bottom:2px"><span class="hide-sm">{e(sub)}</span>{more_html}</td>
  </tr></table>
  <div style="height:2px;background:{INK};margin-top:10px;line-height:2px;font-size:0">&nbsp;</div>
</td></tr>"""


def article(i, info=None, accent=False):
    info = info or {}
    title = i.get("title", "")
    orig = ""
    summ = info.get("summary") or i.get("summary", "")
    summ = summ[:110] + ("…" if len(summ) > 110 else "")  # 메일에서는 2줄 정도로
    point = info.get("point", "")
    tag = ""
    if i.get("is_overseas"):
        tag = f'<span style="display:inline-block;background:{INK};color:#fff;font:700 10px {FONT};padding:2px 7px;border-radius:3px;margin-right:6px">{e(i.get("country") or "해외")}</span>'
    if i.get("kotra"):
        tag = f'<span style="display:inline-block;background:{OR};color:#fff;font:700 10px {FONT};padding:2px 7px;border-radius:3px;margin-right:4px">KOTRA</span>' + tag
    border = OR if accent else LINE
    return f"""<!--ART-->
<tr><td style="padding:0 32px 12px">
 <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border:1px solid {LINE};border-left:3px solid {border};background:#fff">
  <tr><td style="padding:14px 16px">
   <a href="{e(i.get('link'))}" target="_blank" style="font:700 15px/1.5 {FONT};color:{INK};text-decoration:none;letter-spacing:-0.2px">{tag}{e(title)}</a>
   {f'<div style="font:400 11px {FONT};color:{MUTED};margin-top:3px">{e(orig)}</div>' if orig else ''}
   <div style="font:400 11px {FONT};color:{MUTED};margin-top:5px">{e(i.get('source'))} · {fmt_date(i)}{f' · 유사 보도 {i["_dup"]}건' if i.get('_dup') else ''}</div>
   {f'<div style="font:400 13px/1.7 {FONT};color:{SUB};margin-top:8px">{e(summ)}</div>' if summ else ''}
   {f'<div style="margin-top:9px;background:{OR_SOFT};padding:8px 11px;font:400 12px/1.6 {FONT};color:#7a2a07"><b style="color:{OR}">▶ 영업 포인트</b>&nbsp; {e(point)}</div>' if point else ''}
  </td></tr>
 </table>
</td></tr>"""


TOC_SHORT = {"Today’s Top 3": "Top 3", "주요 경쟁사 주가": "주가", "경쟁사 신규 인허가": "신규 인허가",
             "글로벌 시장 지역 비중": "시장 지도", "원텍 언급 기사": "원텍 언급", "해외 시장 소식": "해외", "지원사업 공고": "지원사업", "SNS 브랜드 버즈": "SNS", "경쟁사 주요 공시": "공시",
             "다가오는 학회·전시회": "학회·전시회"}


def pair_articles(rows):
    """넓은 화면에서 세로 길이를 줄이려고, 같은 묶음 안에서 이어지는 기사 카드 2개를 한 줄(2단)에 배치.
    두 카드를 같은 표의 같은 줄 칸으로 만들어 높이가 항상 같게 맞춤. 휴대폰에서는 한 줄에 하나씩."""
    def parts(r):
        border = re.search(r"border-left:3px solid ([^;\"]+)", r).group(1)
        body = r[r.index('<td style="padding:14px 16px">') + len('<td style="padding:14px 16px">'):r.rindex("</td></tr>\n </table>")]
        return border, body
    out, i = [], 0
    while i < len(rows):
        r = rows[i]
        if r.startswith("<!--ART-->") and i + 1 < len(rows) and rows[i + 1].startswith("<!--ART-->"):
            (ba, a), (bb, b) = parts(r), parts(rows[i + 1])
            cell = lambda bd, body, cls: (f'<td class="c2{cls}" width="49%" valign="top" style="vertical-align:top;background:#fff;'
                                          f'border:1px solid {LINE};border-left:3px solid {bd};padding:14px 16px">{body}</td>')
            out.append('<!--ART--><!--ART-->\n<tr><td style="padding:0 32px 12px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>'
                       + cell(ba, a, "") + '<td class="hide-sm" width="2%" style="font-size:0;line-height:0">&nbsp;</td>' + cell(bb, b, " c2b")
                       + '</tr></table></td></tr>')
            i += 2
        else:
            out.append(r)
            i += 1
    return out


def toc_row(rows):
    """맨 위 목차 한 줄: 이 메일에 무엇이 몇 건 있는지."""
    parts, cur, n = [], None, 0
    for r in rows + ["<!--SEC:END-->"]:
        m = re.match(r"<!--SEC:(.*?)-->", r)
        if m:
            if cur:
                parts.append(f"{TOC_SHORT.get(cur, cur)}{f' <b>{n}</b>' if n else ''}")
            cur, n = html.unescape(m.group(1)), 0
        elif "<!--ART-->" in r:
            n += r.count("<!--ART-->")
    if not parts:
        return ""
    return (f'<tr><td style="padding:14px 32px 0;font:400 12px/1.8 {FONT};color:{SUB}">'
            f'<b style="color:{INK}">오늘 메일</b>&nbsp; ' + " &nbsp;·&nbsp; ".join(parts) + "</td></tr>")


def group_header(name, total):
    return f"""
<tr><td style="padding:6px 32px 8px">
  <span style="display:inline-block;background:{OR_SOFT};color:{OR};font:800 12px {FONT};padding:4px 10px;border-radius:12px">{e(name)}</span>
  <span style="font:400 11px {FONT};color:{MUTED};margin-left:6px">관련 기사 {total}건</span>
</td></tr>"""


def region_map(market, dash, own=None):
    """대시보드 지도와 같은 '글로벌 EBD 시장 지역 비중' 이미지 + 지역별 수치 (공개 자료만 사용)."""
    regs = market.get("regions") or []
    if not regs:
        return ""
    cells = "".join(
        f'<td width="20%" align="center" style="padding:8px 2px;border-left:{"0" if i == 0 else "1px solid " + LINE}">'
        f'<div style="font:400 11px {FONT};color:{SUB}">{e(r["name"])}</div>'
        f'<div style="font:800 15px {FONT};color:{INK};margin-top:2px">{r["share"]:.1f}%</div>'
        f'<div style="font:400 10px {FONT};color:{MUTED};margin-top:1px">CAGR {r.get("cagr", "-")}%</div></td>'
        for i, r in enumerate(regs))
    img = (f'<a href="{e(dash)}" target="_blank"><img src="{e(dash)}map_regions.png" width="616" alt="글로벌 EBD 시장 지역 비중 지도" '
           f'style="display:block;width:100%;max-width:616px;height:auto;border:0"></a>') if dash else ""
    lock = (f'<div style="background:#F4F2EF;border-left:3px solid {INK};padding:8px 12px;margin-bottom:8px;font:400 12px/1.6 {FONT};color:{INK}">'
            f'🔒 <b>원텍 지역별 비중은 보안 유지를 위해 이 메일에서만 제공</b>되며, 대시보드에는 게재하지 않습니다. 사외 전달을 삼가 주세요.</div>') if own else ""
    return f"""
<tr><td style="padding:0 32px 6px">{lock}
 <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#fff;border:1px solid {LINE}">
  <tr><td style="padding:12px 12px 4px">{img}</td></tr>
  {'' if own else f'<tr><td style="padding:0 8px 6px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>{cells}</tr></table></td></tr>'}
 </table>{'' if own else map_caption(market, dash)}
</td></tr>"""


def map_caption(market, dash, with_source=True):
    return (f'<div style="font:400 12px {FONT};color:{INK};margin-top:8px">대시보드에서는 시장 비중 외에 <b>시장 규모·CAGR</b>과 <b>국가별 시장 비중</b>도 확인할 수 있습니다. '
            f'{f"<a href={chr(34)}{e(dash)}{chr(34)} target={chr(34)}_blank{chr(34)} style={chr(34)}color:{OR};text-decoration:none;white-space:nowrap{chr(34)}>대시보드 지도 보기 →</a>" if dash else ""}</div>'
            + (f'<div style="font:400 10px/1.6 {FONT};color:{MUTED};margin-top:4px">출처: {e(market.get("source", ""))} · 2025년 매출 기준 · CAGR 2026–2033</div>' if with_source else ''))


def region_compare(market, own):
    """대륙별 '원텍 vs 시장' 막대 비교 (메일은 지도·스크립트가 막히므로 표+막대로 표현).
    own: GitHub Secret WONTECH_REGION_SHARE(JSON, 사내 수치)가 있을 때만 표시 — 저장소에는 저장하지 않음."""
    regs = market.get("regions") or []
    if not regs:
        return ""
    top = max([r["share"] for r in regs] + [float(own.get(r["key"], 0) or 0) for r in regs] + [1])
    bar = lambda v, c: (f'<table role="presentation" cellpadding="0" cellspacing="0" width="100%"><tr>'
                        f'<td width="{max(1, round(v / top * 100))}%" style="background:{c};height:9px;line-height:9px;font-size:0;border-radius:2px">&nbsp;</td>'
                        f'<td style="font-size:0">&nbsp;</td></tr></table>')
    rows = ""
    for r in regs:
        o = own.get(r["key"])
        rv = (own.get("ratio") or {}).get(r["key"])  # 검증된 자료의 배수가 있으면 그대로 사용
        ratio = (rv if isinstance(rv, str) else f"{float(rv):.2f}배") if rv is not None else (
            f'{float(o) / r["share"]:.2f}배' if o not in (None, "") and r["share"] else "")
        rows += f"""
  <tr>
   <td style="padding:9px 10px 9px 14px;font:700 13px {FONT};color:{INK};white-space:nowrap;border-top:1px solid {LINE}">{e(r['name'])}</td>
   <td style="padding:9px 10px;border-top:1px solid {LINE};width:62%">
     {f'<table role="presentation" cellpadding="0" cellspacing="0" width="100%"><tr><td width="44" style="font:700 11px {FONT};color:{OR}">원텍</td><td>{bar(float(o), OR)}</td><td width="48" align="right" style="font:800 12px {FONT};color:{OR}">{float(o):.1f}%</td></tr></table>' if o not in (None, "") else ''}
     <table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="margin-top:3px"><tr><td width="44" style="font:400 11px {FONT};color:{SUB}">시장</td><td>{bar(r['share'], '#B9B4AC')}</td><td width="48" align="right" style="font:700 12px {FONT};color:{INK}">{r['share']:.1f}%</td></tr></table>
   </td>
   <td align="right" style="padding:9px 14px 9px 4px;border-top:1px solid {LINE};font:400 11px/1.5 {FONT};color:{MUTED};white-space:nowrap">CAGR {r.get('cagr', '-')}%{f'<br><b style="color:{INK}">{ratio}</b>' if ratio else ''}</td>
  </tr>"""
    note = (f"원텍: {e(own.get('basis', '사내 매출 기준'))} · 사내 한정 정보, 외부 공유 금지<br>" if own else "")
    note += f"시장: {e(market.get('source', ''))} · 2025년 매출 비중, CAGR 2026–2033"
    if own:
        note += " · 배수 = 원텍 비중 ÷ 시장 비중"
    return f"""
<tr><td style="padding:0 32px 6px">
 <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#fff;border:1px solid {LINE}">{rows}
 </table>
 <div style="font:400 10px/1.6 {FONT};color:{MUTED};margin-top:6px">{note}</div>
</td></tr>"""


# 대시보드 '경쟁제품 바로보기'와 같은 목록 (docs/index.html productAliases와 맞춰 둘 것)
BRIEF_PRODUCTS = {
    "슈링크": ["슈링크", "Shurink", "울트라포머", "Ultraformer"], "인모드": ["인모드", "InMode"],
    "온다": ["온다 리프팅", "온다리프팅", "Onda lifting"], "볼뉴머": ["볼뉴머", "Volnewmer"],
    "덴서티": ["덴서티", "Jeisys Density"], "울쎄라": ["울쎄라", "Ultherapy"], "써마지": ["써마지", "Thermage"],
    "티타늄": ["티타늄 리프팅", "티타늄리프팅", "하이퍼 티타늄", "Alma Titanium"], "세르프": ["세르프", "XERF"],
    "리프테라": ["리프테라", "Liftera"], "소프웨이브": ["소프웨이브", "Sofwave"],
}


def brief_box(items, k_own, k_comp):
    """대시보드 보라색 '브리핑 요약'과 같은 방식의 한 줄 요약 (최근 7일)."""
    if not items:
        return ""
    cats = {}
    for i in items:
        for c in i.get("categories") or []:
            if c != "기타" and c not in SURG_CATS and c != "Surgical":
                cats[c] = cats.get(c, 0) + 1
    prods = {}
    for i in items:
        t = " ".join([i.get("title", ""), i.get("summary", "")] + list(i.get("competitor_mentions") or [])).lower()
        for name, al in BRIEF_PRODUCTS.items():
            if any(a.lower() in t for a in al):
                prods[name] = prods.get(name, 0) + 1
    text = f"최근 7일간 총 {len(items):,}건이 수집되었습니다."
    if cats:
        c, n = max(cats.items(), key=lambda x: x[1])
        text += f" '{c}' 관련 이슈가 가장 많았고({n}건),"
    if prods:
        top = sorted(prods.items(), key=lambda x: -x[1])[:2]
        text += " 경쟁제품 중에서는 " + "·".join(f"'{p}'({n}건)" for p, n in top) + " 노출이 두드러집니다."
    elif text.endswith(","):
        text = text[:-1] + "."
    surg = {}
    for i in items:
        if "써지컬" in (i.get("segments") or []):
            for c in i.get("categories") or []:
                if c in SURG_CATS:
                    surg[c] = surg.get(c, 0) + 1
    if surg:
        text += " 써지컬은 " + ", ".join(f"'{c}' {n}건" for c, n in sorted(surg.items(), key=lambda x: -x[1])) + " 순입니다."
    total = len(items)
    bold = ""
    if total and (k_own + k_comp):
        bold = (f"원텍 언급 {k_own:,}건으로 전체 뉴스 중 {k_own / total * 100:.1f}%, "
                f"브랜드 언급(원텍 {k_own:,}·경쟁사 {k_comp:,}) 중 {k_own / (k_own + k_comp) * 100:.1f}%의 Share입니다.")
    else:
        text += f" 원텍 언급 {k_own:,}건, 경쟁사 언급 {k_comp:,}건입니다."
    return (f'<tr><td style="padding:12px 32px 0"><div style="background:#F1EDFF;border-radius:8px;padding:12px 16px">'
            f'<div style="font:800 12px {FONT};color:#5846A8">브리핑 요약 · 최근 7일</div>'
            f'<div style="font:400 13px/1.65 {FONT};color:{INK};margin-top:4px">{e(text)}'
            + (f' <b style="color:#5846A8">{e(bold)}</b>' if bold else "") + '</div></div></td></tr>')


def stock_table(st):
    """경쟁사 주가 (data/stocks.json). 상승 빨강·하락 파랑 (국내 표기 관례)."""
    items = st.get("items") or []
    if not items:
        return ""
    rows = ""
    for s_ in items:
        pct = s_.get("pct") or 0
        col = "#E03131" if pct > 0 else "#1C7ED6" if pct < 0 else SUB
        arr = "▲" if pct > 0 else "▼" if pct < 0 else "–"
        usd = s_.get("currency") == "USD"
        px = f"${s_['close']:,.2f}" if usd else f"{s_['close']:,.0f}원"
        ch = f"{abs(s_.get('change') or 0):,.2f}" if usd else f"{abs(s_.get('change') or 0):,.0f}"
        d = str(s_.get("date", ""))
        nm_col = OR if s_.get("own") else INK
        rows += (f'<tr><td style="padding:8px 14px;border-top:1px solid {LINE};font:700 13px {FONT};color:{nm_col}">{e(s_["name"])}'
                 f'<span style="font:400 10px {FONT};color:{MUTED};margin-left:5px">{e(s_.get("market", ""))}</span></td>'
                 f'<td align="right" style="padding:8px 10px;border-top:1px solid {LINE};font:800 13px {FONT};color:{INK};white-space:nowrap">{px}</td>'
                 f'<td align="right" style="padding:8px 10px;border-top:1px solid {LINE};font:700 12px {FONT};color:{col};white-space:nowrap">{arr} {ch} ({pct:+.2f}%)</td>'
                 f'<td class="hide-sm" align="right" style="padding:8px 14px;border-top:1px solid {LINE};font:400 11px {FONT};color:{MUTED}">{int(d[4:6]) if len(d) == 8 else ""}/{int(d[6:8]) if len(d) == 8 else ""}</td></tr>')
    return f"""
<tr><td style="padding:0 32px 6px">
 <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#fff;border:1px solid {LINE}">
  <tr><td style="padding:7px 14px;font:400 11px {FONT};color:{MUTED}">종목</td><td align="right" style="padding:7px 10px;font:400 11px {FONT};color:{MUTED}">종가</td>
      <td align="right" style="padding:7px 10px;font:400 11px {FONT};color:{MUTED}">전일 대비</td><td class="hide-sm" align="right" style="padding:7px 14px;font:400 11px {FONT};color:{MUTED}">기준일</td></tr>{rows}
 </table>
 <div style="font:400 10px/1.6 {FONT};color:{MUTED};margin-top:6px">출처: {e(st.get('source_kr', ''))}{' · 해외: ' + e(st.get('source_us', '')) if any(x.get('currency') == 'USD' for x in items) else ''} · 국내 종가는 다음 영업일 13시 이후 공개되어 1~2영업일 늦게 반영 · 대시보드에서 3개월 추이 확인</div>
</td></tr>"""


def reg_alerts(reg, now, days=7):
    """최근 새로 확인된 경쟁사 인허가 (data/regulatory.json의 is_new). 없으면 섹션 자체를 생략."""
    out = []
    for i in reg.get("items") or []:
        try:
            found = datetime.strptime(i.get("found", ""), "%Y-%m-%d").replace(tzinfo=KST)
        except ValueError:
            continue
        if i.get("is_new") and (now - found).days < days:
            out.append(i)
    if not out:
        return ""
    rows = "".join(
        f'<tr><td style="padding:9px 14px;border-top:1px solid {LINE};font:700 13px {FONT};color:{OR if i.get("own") else INK};white-space:nowrap">{seg_chip(i.get("seg"))}{e(i["company"])}</td>'
        f'<td style="padding:9px 10px;border-top:1px solid {LINE};font:400 13px {FONT};color:{INK}">{e(i.get("device", ""))}'
        f'<div style="font:400 11px {FONT};color:{MUTED};margin-top:2px">{e(i.get("country", ""))} · {e(i.get("type", ""))} · {e(i.get("group", ""))} · {e(i.get("date", ""))}</div></td>'
        f'<td align="right" style="padding:9px 14px;border-top:1px solid {LINE};font:400 12px {FONT};white-space:nowrap"><a href="{e(i.get("url", ""))}" target="_blank" style="color:{OR};text-decoration:none">{e(i.get("k_number", ""))} →</a></td></tr>'
        for i in out[:8])
    return f"""
<tr><td style="padding:0 32px 6px">
 <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#fff;border:1px solid {LINE}">{rows}</table>
 <div style="font:400 10px/1.6 {FONT};color:{MUTED};margin-top:6px">출처: {e(reg.get('source', ''))} · 최근 {days}일 내 새로 확인된 허가 · 전체 이력은 대시보드 'Tracker'에서 확인</div>
</td></tr>"""


def disc_alerts(disc, now):
    """어제(월요일은 금요일) 이후 접수된 경쟁사 주요 공시 (DART). 없으면 섹션 생략."""
    since = (now - timedelta(days=3 if now.weekday() == 0 else 1)).strftime("%Y%m%d")
    out = [i for i in disc.get("items") or [] if i.get("important") and not i.get("own") and i.get("date", "") >= since]
    if not out:
        return ""
    rows = "".join(
        f'<tr><td style="padding:9px 14px;border-top:1px solid {LINE};font:700 13px {FONT};color:{OR if i.get("own") else INK};white-space:nowrap">{e(i["company"])}</td>'
        f'<td style="padding:9px 10px;border-top:1px solid {LINE};font:400 13px {FONT};color:{INK}"><a href="{e(i.get("url", ""))}" target="_blank" style="color:{INK};text-decoration:none">{e(i.get("title", ""))}</a>'
        f'<div style="font:400 11px {FONT};color:{MUTED};margin-top:2px">{e(i.get("type", ""))} · {i.get("date", "")[4:6]}.{i.get("date", "")[6:8]}</div></td></tr>'
        for i in out[:8])
    return f"""
<tr><td style="padding:0 32px 6px">
 <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#fff;border:1px solid {LINE}">{rows}</table>
 <div style="font:400 10px/1.6 {FONT};color:{MUTED};margin-top:6px">출처: {e(disc.get('source', ''))} · 실적·계약·투자·자금·지배구조 공시만 · 공시 원문은 제목 클릭</div>
</td></tr>"""


def support_alerts(sp, now, days=30, limit=6):
    """정부 지원사업 공고 중 의료기기·수출 관련, 마감 days일 이내(상시 포함) 공고. 마감 빠른 순."""
    today = now.strftime("%Y-%m-%d")
    until = (now + timedelta(days=days)).strftime("%Y-%m-%d")
    out = [i for i in sp.get("items") or [] if (not i.get("end")) or today <= i["end"] <= until]
    out = sorted(out, key=lambda i: (i.get("end") or "9999", i.get("elig") != "중견 가능"))[:limit]
    if not out:
        return ""
    chip_c = {"중견 가능": ("#E6F6F4", "#0F766E"), "중소 전용": ("#F1EFEB", "#6B6B6B"), "대상 확인": ("#FFF4E0", "#B45309")}

    def dday(i):
        if not i.get("end"):
            return "상시"
        d = (datetime.strptime(i["end"], "%Y-%m-%d").date() - now.date()).days
        return "오늘 마감" if d == 0 else f"D-{d}"
    def span_txt(i):
        if i.get("start") and i.get("end"):
            return i["start"][5:].replace("-", ".") + "~" + i["end"][5:].replace("-", ".")
        return i.get("period", "")
    rows = ""
    for i in out:
        bg, fg = chip_c.get(i.get("elig"), chip_c["대상 확인"])
        dd = dday(i)
        urgent = dd in ("오늘 마감",) or (dd.startswith("D-") and int(dd[2:]) <= 7)
        rows += (f'<tr><td width="64" align="center" style="padding:10px 8px;border-top:1px solid {LINE};vertical-align:top;'
                 f'font:800 12px {FONT};color:{OR if urgent else INK};white-space:nowrap">{dd}</td>'
                 f'<td style="padding:10px 14px 10px 4px;border-top:1px solid {LINE}">'
                 f'<span style="display:inline-block;background:{bg};color:{fg};font:700 10px {FONT};padding:2px 6px;border-radius:3px;margin-right:6px">{e(i.get("elig"))}</span>'
                 + (f'<span style="display:inline-block;background:{INK};color:#fff;font:700 10px {FONT};padding:2px 6px;border-radius:3px;margin-right:6px">KOTRA</span>' if i.get("kotra") else "")
                 + f'<a href="{e(i.get("url", ""))}" target="_blank" style="font:700 14px/1.5 {FONT};color:{INK};text-decoration:none">{e(i.get("title", ""))}</a>'
                 f'<div style="font:400 11px {FONT};color:{MUTED};margin-top:3px">{e(i.get("exec") or i.get("org", ""))} · 신청 {e(span_txt(i))}</div></td></tr>')
    return f"""
<tr><td style="padding:0 32px 6px">
 <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#fff;border:1px solid {LINE}">{rows}</table>
 <div style="font:400 10px/1.6 {FONT};color:{MUTED};margin-top:6px">출처: 기업마당 지원사업 공고(공공데이터포털) · 의료기기·미용·헬스케어 관련 또는 의료기기 관련 기관의 수출·해외진출 사업 · 지원대상(중견 가능 여부)은 공고 원문에서 꼭 확인해 주세요</div>
</td></tr>"""


def seg_chip(seg):
    if seg != "써지컬":
        return ""
    return f'<span style="display:inline-block;background:#E6F6F4;color:#0F766E;font:700 10px {FONT};padding:2px 6px;border-radius:3px;margin-right:6px">써지컬</span>'


def empty(msg):
    return f'<tr><td style="padding:0 32px 12px"><div style="border:1px solid {LINE};background:#fff;padding:14px 16px;font:400 13px {FONT};color:{MUTED}">{e(msg)}</div></td></tr>'


HIDE_SM = ' class="hide-sm"'


def kpi_strip(cells):
    """cells: (제목, 값, 강조 여부[, 아래 작은 글씨[, 휴대폰에서 숨김]])"""
    tds = "".join(
        f'<td{HIDE_SM if len(c) > 4 and c[4] else ""} width="{100 // len(cells)}%" valign="top" style="padding:14px 6px;text-align:center;vertical-align:top;border-right:1px solid {LINE}">'
        f'<div style="font:400 11px {FONT};color:{SUB}">{e(c[0])}</div>'
        f'<div style="font:800 22px {FONT};color:{OR if c[2] else INK};margin-top:4px">{e(c[1])}</div>'
        + (f'<table role="presentation" align="center" cellpadding="0" cellspacing="0" style="margin-top:5px"><tr><td style="text-align:left;white-space:nowrap;font:700 11px/1.6 {FONT};color:{INK}">{c[3]}</td></tr></table>' if len(c) > 3 and c[3] else "")
        + '</td>'
        for c in cells)
    return f'<tr><td style="padding:18px 32px 0"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#fff;border:1px solid {LINE}"><tr>{tds}</tr></table></td></tr>'


def wow(cur, prev):
    """'전주 대비' 한 줄 (전주 자료가 없으면 빈칸). 증가는 빨강▲, 감소는 파랑▼ (주가 표와 같은 색)."""
    if not prev:
        return ""
    d = cur - prev
    if d == 0:
        return f'<span style="color:{MUTED};font-weight:400">전주 대비 –</span>'
    col, mark = ("#E03131", "▲") if d > 0 else ("#1C7ED6", "▼")
    return f'<span style="font-weight:400;color:{SUB}">전주 대비</span> <b style="color:{col}">{mark}{abs(d):,}</b>'


def sns_data():
    """이번 실행의 임시 폴더(RUNNER_TEMP)에서만 읽음. 저장소·대시보드에는 남기지 않음. 없으면 None."""
    path = os.path.join(os.environ.get("RUNNER_TEMP", ""), "sns_buzz.json")
    try:
        return json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _sns_n(x, w):
    """x(원텍/경쟁/브랜드)의 w일 건수 합(블로그+유튜브), 상한 도달 여부."""
    n = sum((x.get(ch) or {}).get(w, 0) for ch in ("blog", "youtube"))
    return n, w in (x.get("cap_blog") or []) or w in (x.get("cap_youtube") or [])


def _fmt(n, capped=False):
    return f"{n:,}{'+' if capped else ''}"


def sns_cell(d):
    """KPI 'SNS 언급' 칸 (기준 기간 = days)."""
    if not d:
        return None
    w = str(d.get("days", 7))
    o, c = d.get("own", {}), d.get("comp", {})
    (o_n, o_cap), (c_n, _) = _sns_n(o, w), _sns_n(c, w)
    parts = [f"블로그 <b style=\"color:{OR}\">{(o.get('blog') or {}).get(w, 0):,}</b>"]
    if d.get("youtube_on"):
        parts.append(f"유튜브 <b style=\"color:{OR}\">{(o.get('youtube') or {}).get(w, 0):,}</b>")
    note = "<br>".join("• " + x for x in parts)
    if o_n + c_n:
        note += f"<br>• 브랜드 Share <b style=\"color:{OR}\">{o_n / (o_n + c_n) * 100:.1f}%</b>"
    return (f"SNS 언급 · {w}일", f"{_fmt(o_n, o_cap)}건", True, note)


def _bar(pct_, color=OR, h=6):
    """메일용 가로 막대 (표 셀 배경으로 그려 Outlook에서도 보이게)."""
    p = max(0, min(100, round(pct_)))
    if p == 0:
        return f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td style="background:{LINE};height:{h}px;line-height:{h}px;font-size:0">&nbsp;</td></tr></table>'
    rest = f'<td style="background:{LINE};height:{h}px;line-height:{h}px;font-size:0">&nbsp;</td>' if p < 100 else ""
    return (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>'
            f'<td width="{p}%" style="background:{color};height:{h}px;line-height:{h}px;font-size:0">&nbsp;</td>{rest}</tr></table>')


def sns_detail(d, top=10):
    """'SNS 브랜드 버즈': 기간별(1·7·30일) 원텍 Share 카드, 채널별, 브랜드 순위(막대), 원텍 제품별, 직접 확인용 검색 링크.
    건수만 사용(글 내용·링크 미보관)."""
    if not d:
        return ""
    from urllib.parse import quote
    o, c, yt_on = d.get("own", {}), d.get("comp", {}), d.get("youtube_on")
    base, wins = str(d.get("days", 7)), d.get("windows") or [str(d.get("days", 7))]
    o_n, _ = _sns_n(o, base)
    c_n, _ = _sns_n(c, base)
    if not o_n + c_n:
        return ""
    pct = lambda a, b: a / b * 100 if b else 0
    lab = lambda w: "최근 1일" if w == "1" else f"최근 {w}일"
    cap_txt = lambda w: "어제 0시~" if w == "1" else ""
    small = f"font:400 11px/1.5 {FONT};color:{SUB}"

    def ranking(w):
        r = [(k, *_sns_n(v, w), False) for k, v in (c.get("brands") or {}).items()]
        r.append(("원텍", *_sns_n(o, w), True))
        r.sort(key=lambda x: -x[1])
        return r

    def rank_txt(w):
        rk = ranking(w)
        pos = next(i for i, x in enumerate(rk, 1) if x[3])
        unsure = sum(1 for x in rk[pos:] if x[2])  # 한도(+)에 걸린 브랜드가 아래 있으면 범위로
        return f"{pos}~{pos + unsure}" if unsure else f"{pos}", len(rk)

    # ① 기간별 Share 카드 (기준 기간 강조)
    cards = ""
    for j, w in enumerate(wins):
        (on, ocap), (cn, ccap) = _sns_n(o, w), _sns_n(c, w)
        pos, n_br = rank_txt(w)
        hot = w == base
        pad = f"0 {0 if j == len(wins) - 1 else 4}px 0 {0 if j == 0 else 4}px"
        cards += (
            f'<td width="{100 // len(wins)}%" valign="top" style="padding:{pad}">'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{"#fff" if hot else "#FCFBFA"};border:1px solid {OR if hot else LINE};border-top:3px solid {OR if hot else LINE}">'
            f'<tr><td style="padding:12px 12px 12px">'
            f'<div style="font:700 11px {FONT};color:{OR if hot else SUB};letter-spacing:.3px">{lab(w)} <span class="hide-sm" style="font-weight:400;color:{MUTED}">{cap_txt(w)}</span></div>'
            f'<div style="font:800 26px/1.15 {FONT};color:{OR};margin-top:6px;letter-spacing:-.5px">{pct(on, on + cn):.1f}<span style="font-size:15px">%</span></div>'
            f'<div style="{small};margin-top:1px">원텍 Share</div>'
            f'<div style="margin-top:8px">{_bar(pct(on, on + cn), OR, 4)}</div>'
            f'<div style="font:400 11px/1.6 {FONT};color:{INK};margin-top:8px">원텍 <b>{_fmt(on, ocap)}</b> <span class="hide-sm" style="color:{MUTED}">/ 전체 {_fmt(on + cn, ocap or ccap)}</span></div>'
            f'<div style="font:400 11px/1.6 {FONT};color:{INK}">브랜드 <b style="color:{OR}">{pos}위</b> <span class="hide-sm" style="color:{MUTED}">/ {n_br}개</span></div>'
            f'</td></tr></table></td>')
    t1 = f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>{cards}</tr></table>'

    # ② 채널별 (기준 기간) — 한 줄 막대
    chans = [("네이버 블로그", "blog")] + ([("유튜브", "youtube")] if yt_on else [])
    ch = ""
    for name, k in chans:
        a_, b_ = (o.get(k) or {}).get(base, 0), (c.get(k) or {}).get(base, 0)
        ch += (f'<tr><td width="92" style="padding:7px 0;font:700 12px {FONT};color:{INK};white-space:nowrap">{name}</td>'
               f'<td style="padding:7px 10px">{_bar(pct(a_, a_ + b_), OR, 8)}</td>'
               f'<td width="128" align="right" style="padding:7px 0;font:400 12px {FONT};color:{SUB};white-space:nowrap">'
               f'<b style="color:{OR}">{pct(a_, a_ + b_):.1f}%</b> · 원텍 {a_:,} / {a_ + b_:,}</td></tr>')
    t2 = (f'<div style="font:800 12px {FONT};color:{INK};margin:18px 0 4px">채널별 원텍 Share <span style="font-weight:400;color:{MUTED}">· 최근 {base}일</span></div>'
          f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0">{ch}</table>')

    # ③ 브랜드 순위 (기준 기간 막대 + 1일·30일)
    rk = ranking(base)
    mx = max([x[1] for x in rk] + [1])
    shown = [(i, x) for i, x in enumerate(rk, 1) if i <= top or x[3]]
    src = c.get("brands") or {}
    td = f"padding:7px 8px;border-top:1px solid {LINE};font:400 12px {FONT};color:{INK}"
    rows3 = ""
    for i, (k, n, cap, own) in shown:
        v = o if own else src.get(k, {})
        others = "".join(f'<td class="hide-sm" align="right" style="{td};color:{SUB};white-space:nowrap">{_fmt(*_sns_n(v, w))}</td>'
                         for w in wins if w != base)
        rows3 += (f'<tr style="{"background:" + OR_SOFT if own else ""}">'
                  f'<td align="center" style="{td};width:22px;font-weight:800;color:{OR if own else (INK if i <= 3 else MUTED)}">{i}</td>'
                  f'<td style="{td};white-space:nowrap;{"font-weight:800;color:" + OR if own else "font-weight:700"}">{e(k)}</td>'
                  f'<td style="{td};width:42%">{_bar(n / mx * 100, OR if own else "#C9C4BD", 8)}</td>'
                  f'<td align="right" style="{td};font-weight:800;white-space:nowrap">{_fmt(n, cap)}</td>{others}</tr>')
    th = f"padding:7px 8px;font:700 10px {FONT};color:{MUTED};letter-spacing:.3px"
    head_others = "".join(f'<td class="hide-sm" align="right" style="{th}">{"1일" if w == "1" else w + "일"}</td>' for w in wins if w != base)
    t3 = (f'<div style="font:800 12px {FONT};color:{INK};margin:18px 0 6px">브랜드 언급 순위 <span style="font-weight:400;color:{MUTED}">· 최근 {base}일 상위 {top}</span></div>'
          f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#fff;border:1px solid {LINE}">'
          f'<tr style="background:{BG}"><td style="{th}">#</td><td style="{th}">브랜드</td><td style="{th}"></td><td align="right" style="{th}">{base}일</td>{head_others}</tr>{rows3}</table>')

    # ④ 원텍 제품별 (기준 기간) — 칩
    ob = sorted(((k, *_sns_n(v, base)) for k, v in (o.get("brands") or {}).items() if not k.startswith("_")), key=lambda x: -x[1])
    chips = "".join(
        f'<span style="display:inline-block;margin:0 4px 6px 0;padding:4px 9px;border-radius:12px;background:{OR_SOFT};border:1px solid #FFD9C7;'
        f'font:400 11px {FONT};color:{INK};white-space:nowrap">{e(k)} <b style="color:{OR}">{_fmt(n, cp)}</b></span>'
        for k, n, cp in ob if n)
    t4 = (f'<div style="font:800 12px {FONT};color:{INK};margin:18px 0 8px">원텍 제품별 <span style="font-weight:400;color:{MUTED}">· 최근 {base}일</span></div>{chips}'
          if chips else "")

    # ⑤ 직접 확인용 검색 화면 링크 (네이버·유튜브 자체 검색 화면, 최근 1주)
    def links(q, label=None):
        nv = f"https://search.naver.com/search.naver?ssc=tab.blog.all&query={quote(q)}&nso=so%3Add%2Cp%3A1w"
        yt = f"https://www.youtube.com/results?search_query={quote(q)}&sp=EgIIAw%253D%253D"
        btn = f"display:inline-block;padding:2px 7px;border:1px solid {OR};border-radius:3px;color:{OR};text-decoration:none;font:700 10px {FONT};margin-left:3px"
        return (f'<span style="display:inline-block;margin:0 10px 6px 0;font:700 11px {FONT};color:{INK};white-space:nowrap">{e(label or q)}'
                f'<a href="{nv}" target="_blank" style="{btn}">블로그</a>'
                + (f'<a href="{yt}" target="_blank" style="{btn}">유튜브</a>' if yt_on else "") + '</span>')
    top_own = [k for k, n, _ in ob if n and not k.startswith("WONTECH")][:3]
    qs = {k: (v.get("q") or k) for k, v in (o.get("brands") or {}).items()}  # 표시는 영문, 검색은 수집에 쓴 검색어(한글)
    link_line = "".join(links(qs.get(k, k), k) for k in ["원텍"] + top_own)
    t5 = f'<div style="font:800 12px {FONT};color:{INK};margin:12px 0 8px">글 직접 보기 <span style="font-weight:400;color:{MUTED}">· 네이버·유튜브 검색 화면(최근 1주)</span></div>{link_line}'

    any_cap = any(_sns_n(x, w)[1] for x in (o, c) for w in wins)
    note = (f'출처: 네이버 검색 API(블로그){", YouTube Data API" if yt_on else ""} · 핸드북 기준 에스테틱 제품명이 제목·요약에 들어간 글 수 · '
            f'n일 = n일 전 0시 이후 · 한 글에 여러 브랜드가 나오면 브랜드별로 각각 셈(합계는 1건)'
            + (" · 유튜브는 대표 브랜드만, 검색어당 최근 30일 최신 50개까지 확인" if yt_on else "")
            + (" · <b>+</b>는 조회 한도(블로그 검색어당 최신 1,000건, 유튜브 50개)에 걸려 실제는 그 이상, 이 때문에 순위가 확정되지 않으면 범위로 표시" if any_cap else "")
            + " · '글 직접 보기'는 검색 화면이라 집계 건수와 다를 수 있음")
    return f"""
<tr><td style="padding:0 32px 6px">
 {t1}
 {t2}
 {t3}
 {t4}
 {t5}
 <div style="font:400 10px/1.6 {FONT};color:{MUTED};margin-top:8px;border-top:1px solid {LINE};padding-top:8px">{note}</div>
 <div style="font:700 10px/1.6 {FONT};color:{SUB};margin-top:2px">※ SNS 집계는 내부 공유용으로 이 메일에만 제공되며, 외부에 공개된 대시보드에는 게시하지 않습니다.</div>
</td></tr>"""


def mini_bars(hist, color=OR):
    vals = [float(h.get("value") or 0) for h in hist]
    mx = max(vals + [1])
    cells = ""
    for h, v in zip(hist, vals):
        px = max(4, int(v / mx * 40))
        cells += (f'<td valign="bottom" align="center" style="padding:0 3px">'
                  f'<div style="font:700 9px {FONT};color:{INK}">{v:,.0f}</div>'
                  f'<div style="width:14px;height:{px}px;background:{color};line-height:{px}px;font-size:0;margin:2px auto 0">&nbsp;</div>'
                  f'<div style="font:400 9px {FONT};color:{MUTED};margin-top:2px">\'{str(h.get("year"))[-2:]}</div></td>')
    return f'<table role="presentation" cellpadding="0" cellspacing="0" align="center"><tr>{cells}</tr></table>'


def metric_card(title, unit, x):
    hist = (x or {}).get("history", [])
    if not hist:
        return f'<td class="stack" width="33%" style="padding:6px"></td>'
    last, prev = hist[-1]["value"], hist[-2]["value"] if len(hist) > 1 else None
    yoy = f'{(last - prev) / prev * 100:+.1f}%' if prev else ""
    return (f'<td class="stack" width="33%" valign="top" style="padding:6px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#fff;border:1px solid {LINE}"><tr><td style="padding:12px 10px">'
            f'<div style="font:700 11px {FONT};color:{SUB}">{e(title)}</div>'
            f'<div style="margin-top:4px"><span style="font:800 18px {FONT};color:{INK}">{last:,.0f}</span> '
            f'<span style="font:400 10px {FONT};color:{MUTED}">{e(unit)}</span> '
            f'<span style="font:700 11px {FONT};color:{OR}">{yoy}</span></div>'
            f'<div style="margin-top:8px">{mini_bars(hist)}</div>'
            f'<div style="font:400 9px {FONT};color:{MUTED};margin-top:6px">{e(x.get("source", ""))}</div>'
            f'</td></tr></table></td>')


def competitor_card(x):
    items = sorted((x or {}).get("items", []), key=lambda it: -(it["history"][-1]["value"]))
    if not items:
        return '<td class="stack" width="33%"></td>'
    mx = max(it["history"][-1]["value"] for it in items)
    rows = ""
    for it in items:
        h = it["history"]
        v, p = h[-1]["value"], (h[-2]["value"] if len(h) > 1 else None)
        own = it.get("own")
        w = max(6, int(v / mx * 100))
        rows += (f'<tr><td style="font:{"800" if own else "400"} 11px {FONT};color:{OR if own else SUB};padding:3px 4px 3px 0;white-space:nowrap">{e(it["name"])}</td>'
                 f'<td width="100%" style="padding:3px 4px"><div style="background:{LINE};height:8px;line-height:8px;font-size:0"><div style="width:{w}%;background:{OR if own else "#9A9A94"};height:8px;line-height:8px;font-size:0">&nbsp;</div></div></td>'
                 f'<td align="right" style="font:700 11px {FONT};color:{INK};padding:3px 0;white-space:nowrap">{v:,.0f}</td>'
                 f'<td align="right" style="font:700 10px {FONT};color:{OR};padding:3px 0 3px 5px;white-space:nowrap">{((v - p) / p * 100):+.1f}%</td></tr>' if p else '')
    return (f'<td class="stack" width="66%" colspan="2" valign="top" style="padding:6px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#fff;border:1px solid {LINE}"><tr><td style="padding:12px 14px">'
            f'<div style="font:700 11px {FONT};color:{SUB}">주요 경쟁사 매출 (2025, 억원)</div>'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin-top:8px">{rows}</table>'
            f'<div style="font:400 9px {FONT};color:{MUTED};margin-top:6px">DART · 제이시스 별도, 그 외 연결</div>'
            f'</td></tr></table></td>')


# ───────────────────────── 본문 조립 ─────────────────────────
def build(cfg, now):
    se = cfg.get("sales_email", {})
    news = load_json("news.json", [])
    metrics = load_json("market_metrics.json", {})
    events = load_json("exhibitions.json", [])
    items, hours = window_items(news, now)
    # 상단 숫자 카드: 최근 7일 (대시보드 '주간'과 같은 기준)
    wk_since = now - timedelta(days=7)
    week = [i for i in news if pub_dt(i) is None or pub_dt(i) >= wk_since]  # 대시보드와 동일 기준
    k_total = len(week)
    k_comp = sum(1 for i in week if i.get("competitor_mentions") or i.get("competitor_company_mentions") or i.get("competitor_product_mentions"))
    k_own = sum(1 for i in week if i.get("own_brand_mentions") or i.get("own_company_mentions") or i.get("own_product_mentions"))
    k_ov = sum(1 for i in week if i.get("is_overseas"))
    # 전주(8~14일 전) 같은 기준 건수 → 상단 숫자 칸의 '전주 대비'
    pw_since = now - timedelta(days=14)
    prev_wk = [i for i in news if pub_dt(i) is not None and pw_since <= pub_dt(i) < wk_since]
    p_comp = sum(1 for i in prev_wk if i.get("competitor_mentions") or i.get("competitor_company_mentions") or i.get("competitor_product_mentions"))
    p_own = sum(1 for i in prev_wk if i.get("own_brand_mentions") or i.get("own_company_mentions") or i.get("own_product_mentions"))
    p_total, p_ov = len(prev_wk), sum(1 for i in prev_wk if i.get("is_overseas"))
    k_cty = len({i.get("country") or "글로벌" for i in week if i.get("is_overseas")})
    items = dedupe(items)
    # 써지컬 전용 기사는 '써지컬 동향' 섹션으로 따로 모음 (기존 경쟁사·해외 섹션은 에스테틱 범위 그대로)
    surg_all = [i for i in items if i.get("segments") == ["써지컬"]]
    items = [i for i in items if i.get("segments") != ["써지컬"]]
    domestic = [i for i in items if not i.get("is_overseas")]
    overseas = [i for i in items if i.get("is_overseas")]
    overseas_total = len(overseas)

    groups = se.get("competitor_groups") or DEFAULT_GROUPS
    per_group = int(se.get("per_group", 3))
    comp_groups, _ = pick_groups(items, groups, per_group=per_group + 3)  # 후보 넉넉히
    comp_groups = ai_dedupe(cfg, comp_groups, per_group)
    used_links = [i["link"] for _, its, _ in comp_groups for i in its]
    own = [i for i in items if i.get("own_brand_mentions") or i.get("own_company_mentions")]
    used_links = set(used_links) | {i["link"] for i in own}
    own.sort(key=lambda i: pub_dt(i) or now, reverse=True)
    own_total = len(own)
    own = own[: int(se.get("max_own", 5))]
    DEVICE = re.compile(r"hifu|ultherapy|thermage|xerf|inmode|morpheus|potenza|sofwave|laser|radiofrequency|"
                        r"ultrasound|microneedl|aesthetic device|energy-based|ウルセラ|サーマ|ハイフ|レーザー|"
                        r"海芙|海扶|電波|皮秒|雷射|激光|音波|熱瑪吉|láser|laser|lazer|ليزر", re.I)
    overseas = [i for i in overseas if i["link"] not in used_links and (
        i.get("competitor_mentions") or i.get("own_brand_mentions")
        or DEVICE.search(i.get("title", ""))
        or (not i.get("local_lang") and i.get("categories") not in (["기타"], None)))]
    ov = sorted(overseas, key=lambda i: (bool(i.get("competitor_mentions")), not i.get("local_lang"), pub_dt(i) or now), reverse=True)
    seen_c, ov_pick = {}, []
    for i in ov:  # 국가당 최대 2건
        c = i.get("country", "글로벌")
        if seen_c.get(c, 0) < 2:
            ov_pick.append(i)
            seen_c[c] = seen_c.get(c, 0) + 1
        if len(ov_pick) >= int(se.get("max_overseas", 8)):
            break

    surg_groups, surg_span = pick_surgical(surg_all, news, now, used_links, int(se.get("max_surgical", 6)))
    ai = ai_enrich(cfg, comp_groups, own, ov_pick, surg_groups)
    info = (ai or {}).get("items", {})

    # ① 오늘의 영업 포인트
    if ai and len(ai.get("issues") or []) >= 2:
        issues = ai["issues"]
    else:
        # 규칙 기반: 원텍 1건 + 경쟁사는 회사마다 대표 기사 1건씩, 점수 높은 순으로 3건
        cands = [(score(i, i.get("own_brand_mentions", [])) + 2, "원텍", i) for i in [x for x in own if not is_opinion(x)][:1]]
        for g, its, _ in comp_groups:
            its = [x for x in its if not is_opinion(x)]
            if g != "기타 경쟁사" and its:
                cands.append((score(its[0], groups.get(g, [])) - (2 if its[0].get("local_lang") else 0), g, its[0]))
        cands.sort(key=lambda x: x[0], reverse=True)
        issues = [{"text": f"[{g}] {i['title']}", "link": i["link"]} for _, g, i in cands[:3]]

    date_s = f"{now:%Y.%m.%d}({WEEKDAY[now.weekday()]})"
    span = "금요일 아침 이후" if hours > 30 else "최근 24시간"
    comp_cnt = sum(1 for i in items if i.get("competitor_mentions"))
    dash = cfg.get("telegram", {}).get("dashboard_url", "")

    rows = []
    # 헤더
    rows.append(f"""
<tr><td style="background:{OR};padding:22px 32px">
 <table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>
  <td style="vertical-align:middle"><img src="{e(dash)}logo-wontech-wordmark.png" width="128" alt="wontech" style="display:block;border:0"></td>
  <td align="right" style="font:400 12px {FONT};color:#fff;vertical-align:middle">{date_s}<br><span style="opacity:.85">영업부문 데일리</span></td>
 </tr></table>
 <div style="font:800 26px {FONT};color:#fff;margin-top:18px;letter-spacing:-0.3px">Sales Morning Brief</div>
 <div style="font:400 12px {FONT};color:#fff;opacity:.9;margin-top:4px">미용·수술용 의료기기 시장 · 경쟁사 · 해외 동향 &nbsp;|&nbsp; 영업전략팀</div>
</td></tr>""")
    sns = sns_data()
    rows.append(kpi_strip([
        ("수집 기사 · 최근 7일", f"{k_total:,}건", False,
         (("• " + w_tot + "<br>") if (w_tot := wow(k_total, p_total)) else "")
         + f"• 국내 <b>{k_total - k_ov:,}</b> · 해외 <b>{k_ov:,}</b>", True),
        ("경쟁사 언급 · 7일", f"{k_comp:,}건", False, ("• " + w_c) if (w_c := wow(k_comp, p_comp)) else ""),
        ("원텍 언급 · 7일", f"{k_own:,}건", True,
         (("• " + w_own + "<br>") if (w_own := wow(k_own, p_own)) else "") +
         (f"• 전체 중 <b style=\"color:{OR}\">{k_own / k_total * 100:.1f}%</b><br>• 브랜드 Share <b style=\"color:{OR}\">{k_own / (k_own + k_comp) * 100:.1f}%</b>"
          if k_total and (k_own + k_comp) else "")),
    ] + ([sc] if (sc := sns_cell(sns)) else []) + [
        ("해외 기사 · 7일", f"{k_ov:,}건", False,
         (("• " + w_ov + "<br>") if (w_ov := wow(k_ov, p_ov)) else "") + f"• <b>{k_cty}</b>개국", True),
    ]))

    # ① 이슈
    use_ai_issues = bool(ai and len(ai.get("issues") or []) >= 2)
    brief = brief_box(week, k_own, k_comp)
    rows.append(brief)
    buzz = ""
    sec_no = iter(f"{i:02d}" for i in range(1, 20))
    rows.append(section(next(sec_no), "Today’s Top 3",
                        "AI 요약" if use_ai_issues else "회사별 대표 기사"))
    for n, it in enumerate(issues[:3], 1):
        link = f'<a href="{e(it.get("link"))}" style="font:400 11px {FONT};color:{OR};text-decoration:none;white-space:nowrap">&nbsp;원문 →</a>' if it.get("link") else ""
        rows.append(f"""
<tr><td style="padding:0 32px 8px">
 <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#fff;border:1px solid {LINE}"><tr>
  <td width="44" align="center" style="background:{INK};font:800 18px {FONT};color:#fff;padding:12px 0">{n}</td>
  <td style="padding:12px 16px;font:700 14px/1.55 {FONT};color:{INK}">{e(it.get('text'))}{link}</td>
 </tr></table>
</td></tr>""")
    if not issues:
        rows.append(empty("오늘은 특기할 이슈가 없습니다."))

    # SNS 브랜드 버즈 (아침 정기 발송에서만 집계됨) — Top 3 바로 다음
    sns_html = sns_detail(sns)
    if sns_html:
        rows.append(section(next(sec_no), "SNS 브랜드 버즈", f"{'·'.join((sns.get('windows') or ['7']))}일 · 블로그{'·유튜브' if sns.get('youtube_on') else ''}"))
        rows.append(sns_html)

    # ② 경쟁사
    rows.append(section(next(sec_no), "경쟁사 동향", f"{len(comp_groups)}개사", more_link(dash, {"seg": "에스테틱"})))
    if comp_groups:
        for name, its, total in comp_groups:
            rows.append(group_header(name, total))
            for i in its:
                rows.append(article(i, info.get(i["link"])))
    else:
        rows.append(empty("최근 경쟁사 관련 기사가 없습니다."))

    # ③ 원텍
    rows.append(section(next(sec_no), "원텍 언급 기사", f"{own_total}건 중 {len(own)}건", more_link(dash, {"q": "원텍"})))
    if own:
        for i in own:
            rows.append(article(i, info.get(i["link"]), accent=True))
    else:
        rows.append(empty("최근 원텍 언급 기사가 없습니다."))

    # ③ 경쟁사 신규 인허가 (새 허가가 있을 때만)
    reg = load_json("regulatory.json", {})
    reg_html = reg_alerts(reg, now)
    if reg_html:
        rows.append(section(next(sec_no), "경쟁사 신규 인허가", "FDA 510(k)", more_link(dash, anchor="regCard")))
        rows.append(reg_html)

    disc_html = disc_alerts(load_json("disclosures.json", {}), now)
    if disc_html:
        rows.append(section(next(sec_no), "경쟁사 주요 공시", "DART · 어제 접수분" if now.weekday() else "DART · 금요일 이후"))
        rows.append(disc_html)

    # 써지컬 (홀린원·베인케어·벨라도나·스카힐·엘리제 시장)
    rows.append(section(next(sec_no), "써지컬 동향", f"비뇨·정맥·여성·통증 · {surg_span}", more_link(dash, {"seg": "써지컬"})))
    if surg_groups:
        for name, its, total in surg_groups:
            rows.append(group_header(name, total))
            for i in its:
                rows.append(article(i, info.get(i["link"])))
    else:
        rows.append(empty("최근 7일 써지컬 관련 기사가 없습니다."))

    # ④ 해외 (KOTRA 해외시장뉴스 중 원텍 관련 글을 앞에 함께 표시, KOTRA 배지)
    kd = load_json("kotra_news.json", {})
    k_since = (now - timedelta(days=7)).strftime("%Y-%m-%d")
    kotra_items = [{"title": k.get("title", ""), "link": k.get("url", ""), "source": f"KOTRA {k.get('office', '')}".strip(),
                    "pub_date": format_datetime(datetime.strptime(k["date"], "%Y-%m-%d").replace(hour=9, tzinfo=KST)),
                    "summary": " ".join("#" + w for w in k.get("keywords", [])[:5]), "is_overseas": True,
                    "country": k.get("country") or "글로벌", "kotra": True}
                   for k in kd.get("items") or [] if (k.get("date") or "") >= k_since and k.get("date")][:3]
    ov_pick = kotra_items + ov_pick
    for k in kotra_items:
        seen_c[k["country"]] = seen_c.get(k["country"], 0)
    rows.append(section(next(sec_no), "해외 시장 소식", f"{len(seen_c)}개국" + (" · KOTRA 포함" if kotra_items else "")))
    if ov_pick:
        for i in ov_pick:
            rows.append(article(i, info.get(i["link"])))
    else:
        rows.append(empty("최근 해외 기사가 없습니다."))

    # 정부 지원사업 공고 (마감 임박, 의료기기·수출 관련)
    sp = load_json("support_programs.json", {})
    if sp.get("items") is not None:
        rows.append(section(next(sec_no), "지원사업 공고", "마감 30일 이내 · 의료기기·수출", more_link(dash, anchor="supportCard")))
        rows.append(support_alerts(sp, now) or empty("마감 30일 이내의 관련 지원사업 공고가 없습니다."))

    # ② 경쟁사 주가
    stocks = load_json("stocks.json", {})
    if stocks.get("items"):
        rows.append(section(next(sec_no), "주요 경쟁사 주가", "종가 기준"))
        rows.append(stock_table(stocks))

    # ④ 글로벌 시장 지역 비중 (대시보드 지도와 동일, 공개 자료만)
    market = load_json("market_regions.json", {})
    if market.get("regions"):
        rows.append(section(next(sec_no), "글로벌 시장 지역 비중", "원텍 vs 시장 · EBD" if os.environ.get("WONTECH_REGION_SHARE") else "EBD 시장 · 2025"))
        try:
            own_share = json.loads(os.environ.get("WONTECH_REGION_SHARE") or "{}")
        except json.JSONDecodeError:
            own_share = {}
        rows.append(region_map(market, cfg.get("telegram", {}).get("dashboard_url", ""), own_share))
        if own_share:
            rows.append(region_compare(market, own_share))
            rows.append(f'<tr><td style="padding:0 32px 6px">{map_caption(market, cfg.get("telegram", {}).get("dashboard_url", ""), False)}</td></tr>')

    # ⑤ 지표
    rows.append(section(next(sec_no), "시장 지표", "공식 통계·공시 기준"))
    rows.append(f"""
<tr><td style="padding:0 26px 6px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0">
 <tr>{metric_card("피부개선 의료기기 생산", "억원", metrics.get("production"))}{metric_card("수출", "백만$", metrics.get("export"))}{metric_card("수입", "백만$", metrics.get("market"))}</tr>
 <tr>{competitor_card(metrics.get("competitors"))}{metric_card("피부과·성형외과 의원", "개소", metrics.get("clinic"))}</tr>
</table></td></tr>""")

    # ⑥ 학회
    upcoming = []
    for ev in events:
        try:
            s = datetime.strptime(ev["start_date"], "%Y-%m-%d").replace(tzinfo=KST)
            t = datetime.strptime(ev["end_date"], "%Y-%m-%d").replace(tzinfo=KST)
        except (KeyError, ValueError):
            continue
        if t.date() >= now.date() and s.date() <= (now + timedelta(days=int(se.get("event_days", 21)))).date():
            upcoming.append((s, t, ev))
    upcoming.sort(key=lambda x: x[0])
    rows.append(section(next(sec_no), "다가오는 학회·전시회", f"향후 {se.get('event_days', 21)}일", more_link(dash, anchor="calTitle")))
    if upcoming:
        trs = "".join(
            f'<tr><td style="padding:10px 12px;border-bottom:1px solid {LINE};font:800 12px {FONT};color:{OR};white-space:nowrap">{s:%m.%d}{"–" + t.strftime("%m.%d") if t != s else ""}</td>'
            f'<td style="padding:10px 12px;border-bottom:1px solid {LINE};font:700 13px {FONT};color:{INK}">{seg_chip(ev.get("seg"))}<a href="{e(ev.get("source"))}" style="color:{INK};text-decoration:none">{e(ev.get("name"))}</a></td>'
            f'<td style="padding:10px 12px;border-bottom:1px solid {LINE};font:400 12px {FONT};color:{SUB}">{e(ev.get("location"))}</td></tr>'
            for s, t, ev in upcoming)
        rows.append(f'<tr><td style="padding:0 32px 6px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#fff;border:1px solid {LINE}">{trs}</table></td></tr>')
    else:
        rows.append(empty("표시 기간 내 등록된 행사가 없습니다."))

    # 대시보드 버튼 + 푸터
    rows.append(f"""
<tr><td align="center" style="padding:28px 32px 8px">
 <table role="presentation" cellpadding="0" cellspacing="0"><tr><td style="background:{INK};border-radius:4px">
  <a href="{e(dash)}" target="_blank" style="display:inline-block;padding:13px 28px;font:700 14px {FONT};color:#fff;text-decoration:none">대시보드에서 전체 기사 보기 →</a>
 </td></tr></table>
</td></tr>
<tr><td style="padding:18px 32px 28px;font:400 11px/1.7 {FONT};color:{MUTED}">
 영업전략팀 발행 · 평일 오전 9시 자동 발송 · 기사: {span} · 숫자 카드: 최근 7일 · 수집 범위: 네이버 뉴스, Google News 22개국판, KOTRA 해외시장뉴스, 기업마당, DART, 식약처, 건강보험심사평가원<br>
 {'요약·영업 포인트는 원문 기사를 바탕으로 AI(Google Gemini)가 작성했습니다. 정확한 내용은 원문을 확인해 주세요.<br>' if ai else ''}
 문의·수신 변경: 영업전략팀
</td></tr>""")

    rows = pair_articles(rows)
    toc = toc_row(rows)
    if toc:
        at = rows.index(brief) + 1 if brief in rows else 2
        if buzz and buzz in rows:
            at += 1  # 블로그 언급 줄 다음에 목차
        rows.insert(at, toc)
    body = "".join(rows)
    # 휴대폰에서 좌우 여백 줄이기 (지원하는 메일 앱에서만 적용, PC 메일은 그대로)
    body = re.sub(r'<td([^>]*?) style="padding:(\S+) 32px', r'<td\1 class="px" style="padding:\2 32px', body)
    doc = f"""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>WONTECH Sales Morning Brief</title>
<style>@media only screen and (max-width:480px){{.px{{padding-left:14px!important;padding-right:14px!important}}.stack{{display:block!important;width:100%!important;box-sizing:border-box;padding-left:0!important;padding-right:0!important}}.c2{{display:block!important;width:100%!important;box-sizing:border-box}}.c2b{{margin-top:12px!important}}.hide-sm{{display:none!important}}}}</style></head>
<body style="margin:0;padding:0;background:{BG}">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:{BG}"><tr><td align="center" style="padding:24px 8px">
<table role="presentation" width="960" cellpadding="0" cellspacing="0" style="max-width:960px;width:100%;background:#FAF9F7;border:1px solid {LINE}">
{body}
</table></td></tr></table></body></html>"""

    plain = [f"WONTECH Sales Morning Brief {date_s}", ""]
    plain += [f"{n}. {it.get('text')}" for n, it in enumerate(issues[:3], 1)]
    plain += ["", f"대시보드: {dash}"]
    subject = f"{se.get('subject_prefix', '[영업전략팀] WONTECH Sales Morning Brief')} · {now:%m/%d}({WEEKDAY[now.weekday()]})"
    return subject, doc, "\n".join(plain)


# ───────────────────────── 발송 ─────────────────────────
def send(subject, html_body, text_body, recipients, from_addr, app_password):
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"WONTECH 영업전략팀 <{from_addr}>"
    # 받는사람(To)에 수신자를 그대로 표시. "이름 <주소>" 형식이면 이름도 함께 표시
    pairs = [(n, a) for n, a in getaddresses(recipients) if a]
    msg["To"] = ", ".join(formataddr((str(Header(n, "utf-8")), a)) if n else a for n, a in pairs)
    reply_to = os.environ.get("SALES_EMAIL_REPLY_TO")
    if reply_to:  # 답장은 회사 메일로 받기
        msg["Reply-To"] = reply_to
    msg.attach(MIMEText(text_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))
    host = os.environ.get("SMTP_HOST") or "smtp.gmail.com"
    port = int(os.environ.get("SMTP_PORT") or 587)
    rcpts = list(dict.fromkeys([a for _, a in pairs] + [from_addr]))  # 보낸 계정에도 1부
    errors = []
    # 회사 메일 서버는 오래된 보안 방식을 쓰는 경우가 있어, 안 되면 순서대로 다른 방식으로 재시도
    attempts = [(port, False)] + [(p, True) for p in (port, 465, 587, 25)]
    seen = set()
    for p, legacy in attempts:
        if (p, legacy) in seen:
            continue
        seen.add((p, legacy))
        ctx = ssl.create_default_context()
        if legacy:
            ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
            try:
                ctx.minimum_version = ssl.TLSVersion.TLSv1
            except (ValueError, AttributeError):
                pass
            if os.environ.get("SMTP_INSECURE") == "1":
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
        try:
            if p == 465:
                with smtplib.SMTP_SSL(host, p, timeout=30, context=ctx) as s:
                    s.login(from_addr, app_password)
                    s.sendmail(from_addr, rcpts, msg.as_string())
            else:
                with smtplib.SMTP(host, p, timeout=30) as s:
                    s.ehlo()
                    if s.has_extn("starttls"):
                        s.starttls(context=ctx)
                        s.ehlo()
                    s.login(from_addr, app_password)
                    s.sendmail(from_addr, rcpts, msg.as_string())
            print(f"SMTP 발송 성공: {host}:{p} ({'호환 모드' if legacy else '기본'})")
            return
        except Exception as e:
            errors.append(f"{host}:{p} {'호환' if legacy else '기본'} → {type(e).__name__}: {e}")
            print("  [SMTP 시도 실패] " + errors[-1], file=sys.stderr)
    raise RuntimeError("모든 SMTP 방식 실패:\n" + "\n".join(errors))


def run():
    cfg = load_config()
    se = cfg.get("sales_email", {})
    mode = (os.environ.get("SEND_MODE") or "all").strip()
    now = datetime.now(KST)

    subject, html_body, text_body = build(cfg, now)
    out = os.path.join(BASE, "out")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "sales_brief_preview.html"), "w", encoding="utf-8") as f:
        f.write(html_body)
    print(f"미리보기 저장: out/sales_brief_preview.html / 제목: {subject}")

    if mode == "preview":
        return
    if not se.get("enabled", False) and mode != "test":
        print("sales_email.enabled: false → 발송 생략")
        return
    env_key = "SALES_EMAIL_TEST_TO" if mode == "test" else "SALES_EMAIL_TO"
    recipients = [a.strip() for a in (os.environ.get(env_key) or "").split(",") if a.strip()]
    # 회사 메일(SMTP_*) 시크릿이 있으면 우선 사용, 없으면 Gmail(GMAIL_*) 사용
    from_addr = os.environ.get("SMTP_USER") or os.environ.get("GMAIL_ADDRESS")
    pw = os.environ.get("SMTP_PASSWORD") or os.environ.get("GMAIL_APP_PASSWORD")
    if not recipients or not from_addr or not pw:
        print(f"[오류] {env_key} / GMAIL_ADDRESS / GMAIL_APP_PASSWORD 시크릿을 확인하세요.", file=sys.stderr)
        sys.exit(1)
    try:
        send(subject, html_body, text_body, recipients, from_addr, pw)
    except Exception as e:
        g_addr, g_pw = os.environ.get("GMAIL_ADDRESS"), os.environ.get("GMAIL_APP_PASSWORD")
        if os.environ.get("SMTP_USER") and g_addr and g_pw:
            print(f"[경고] 회사 메일 발송 실패 → Gmail로 대신 발송합니다.\n{e}", file=sys.stderr)
            os.environ["SMTP_HOST"], os.environ["SMTP_PORT"] = "smtp.gmail.com", "587"
            send(subject, html_body, text_body, recipients, g_addr, g_pw)
        else:
            raise
    print(f"발송 완료({mode}): {len(recipients)}명")


if __name__ == "__main__":
    run()
