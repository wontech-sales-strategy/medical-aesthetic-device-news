"""해외 기사 국가 표시 보정.

Google News는 '국가판(edition)'으로 검색하므로, 영국판에서 나온 미국 보도자료나
호주판에서 나온 요르단 기사처럼 '검색한 판'과 '기사 내용의 국가'가 다를 수 있음.
그래서 기사마다 아래 순서로 국가를 다시 판단함 (검색한 판은 edition_country로 따로 보관).
  1) 매체가 특정 국가 현지 매체이면 그 국가
  2) 제목·요약에 나라·도시 이름이 있으면 그 국가
  3) 보도자료 배포처(PR Newswire 등)·금융 매체이면 '글로벌'
  4) 제목 글자(베트남어·태국어·일본어·아랍어 등)로 알 수 있으면 그 국가
  5) 현지어 국가판(일본·대만·베트남 등)에서 나온 기사는 그 국가판
  6) 그 밖의 영문 기사는 국가를 단정하지 않고 '글로벌'
"""
import re

# 1) 현지 매체 (소문자, 매체명에 포함되면)
PUBLISHERS = {
    "베트남": ["vietnam.vn", "vnexpress", "tin tức 24h", "tin tuc 24h", "vtv", "tuổi trẻ", "tuoi tre", "thanh niên",
             "thanh nien", "dân trí", "dan tri", "znews", "vietnamnet", "người lao động", "lao động", "báo ", "vov", "kenh14",
             "cafef", "soha", "zing"],
    "필리핀": ["insiderph", "philstar", "inquirer", "gma news", "abs-cbn", "manila", "rappler", "philippine", "pep.ph", "sunstar"],
    "인도": ["medical dialogues", "outlook", "ani news", "india", "hindustan", "ndtv", "news18", "moneycontrol", "indian express", "the hindu", "mint", "deccan",
            "zee news", "firstpost", "the print", "theprint"],
    "중동": ["middle east", "gulf news", "khaleej", "the national", "arabian business", "zawya", "emirates", "dubai",
            "arab news", "saudi", "al arabiya", "qatar", "jordan", "kuwait", "bahrain", "oman"],
    "싱가포르": ["must share news", "straits times", "cna", "channel newsasia", "mothership", "todayonline", "8days", "singapore"],
    "말레이시아": ["the star", "malay mail", "new straits", "free malaysia", "malaysia", "says.com", "the edge"],
    "호주": ["news.com.au", "sydney morning herald", "smh", "the age", "abc news (au)", "9news", "7news", "australian",
            "herald sun", "perth now", "perthnow", "brisbane times", "australia"],
    "영국": ["business cheshire", "indy100", "independent", "bbc", "guardian", "telegraph", "daily mail", "mail online", "the sun", "mirror",
            "evening standard", "metro.co.uk", "metro", "sky news", "the times", "uk"],
    "미국": ["people.com", "people", "boston magazine", "american spa", "new york post", "nbc", "cbs", "fox news", "today.com", "allure",
            "new york times", "nytimes", "washington post", "los angeles times", "us weekly"],
    "스페인": ["antena 3", "diario de sevilla", "cope", "el país", "el pais", "el mundo", "abc.es", "la vanguardia",
             "redacción médica", "redaccion medica", "consalud", "europa press", "20minutos", "el confidencial",
             "la razón", "la razon", "telecinco", "cadena ser", "el español", "hola", "infosalus", "ruvid", "diario as", "okdiario", "mujerhoy", "the objective",
             "20 minutos", "marca", "revista clara", "comunicae", "el economista", "telva", "elle españa", "vanitatis",
             "el periódico", "el periodico", "lecturas", "diez minutos", "cuídate plus", "cuidateplus",
             "españa", "woman madame figaro", "pmfarma", "campo de gibraltar"],
    "중남미": ["cadena 3", "radio mitre", "minutouno", "clarín", "clarin", "infobae", "la nación",
             "el tiempo", "milenio", "el universal", "excélsior", "la patria", "canal doce"],
    "일본": ["pr times", "メディカルドック", "ニコニコ", "yahoo!ニュース", "日経", "朝日", "読売", "毎日"],
    "대만": ["ettoday", "udn", "聯合", "自由時報", "中時", "tvbs", "三立"],
    "홍콩": ["明報", "東方", "香港01", "hk01", "on.cc", "scmp", "south china morning post"],
    "태국": ["thairath", "ไทยรัฐ", "matichon", "มติชน", "sanook", "bangkok post", "khaosod", "ข่าวสด"],
}
# 3) 보도자료 배포·금융 매체 (특정 국가 기사로 보지 않음)
WIRES = ["pr newswire", "business wire", "globenewswire", "globe newswire", "accesswire", "ein presswire", "einpresswire",
         "openpr", "newsfile", "streetinsider", "yahoo finance", "tradingview", "marketbeat", "benzinga", "seeking alpha",
         "morningstar", "marketscreener", "investing.com", "prweb", "newswire", "barchart", "finanzen", "zazoom", "inkl",
         "msn"]
# 2) 제목·요약 속 나라·도시 (단어 단위)
PLACES = {
    "미국": [r"(?-i:\bUS\b)", r"united states", r"u\.s\.", r"\busa\b", r"america(n)?\b", r"new york", r"california", r"texas", r"florida",
            r"los angeles", r"chicago", r"miami", r"maryland", r"annapolis", r"virginia", r"new jersey", r"atlanta",
            r"boston", r"seattle", r"houston", r"dallas", r"arizona", r"colorado", r"ohio", r"georgia,"],
    "영국": [r"cheshire", r"\buk\b", r"united kingdom", r"britain", r"british", r"england", r"london", r"manchester", r"scotland", r"£"],
    "호주": [r"australia(n)?", r"sydney", r"melbourne", r"brisbane", r"\bperth\b", r"adelaide", r"a\$"],
    "인도": [r"uttarakhand", r"\bindia(n)?\b", r"mumbai", r"delhi", r"bengaluru", r"bangalore", r"hyderabad", r"chennai", r"kolkata", r"₹"],
    "싱가포르": [r"singapore", r"s[’']pore"],
    "인도네시아": [r"indonesia", r"jakarta", r"\bbali\b"],
    "아일랜드": [r"ireland", r"\birish\b", r"dublin"],
    "말레이시아": [r"malaysia", r"kuala lumpur"],
    "필리핀": [r"\bcebu\b", r"philippine", r"manila", r"filipin", r"₱"],
    "중동": [r"dubai", r"\buae\b", r"abu dhabi", r"emirat", r"saudi", r"riyadh", r"qatar", r"doha", r"kuwait", r"jordan",
            r"amman", r"bahrain", r"\boman\b", r"\bjfda\b"],
    "베트남": [r"vietnam", r"viet nam", r"hanoi", r"ho chi minh", r"việt nam", r"hà nội"],
    "태국": [r"thailand", r"bangkok"],
    "일본": [r"\bjapan(ese)?\b", r"tokyo", r"osaka"],
    "캐나다": [r"canada", r"canadian", r"toronto", r"vancouver", r"montreal"],
    "중국": [r"\bchina\b", r"chinese", r"shanghai", r"beijing", r"shenzhen"],
    "대만": [r"taiwan", r"taipei"],
    "홍콩": [r"hong kong"],
    "스페인": [r"españa", r"\bspain\b", r"madrid", r"barcelona", r"sevilla", r"valencia", r"málaga", r"bilbao"],
    "브라질": [r"brazil", r"brasil", r"são paulo", r"sao paulo", r"rio de janeiro"],
    "멕시코": [r"mexico", r"méxico"],
    "튀르키예": [r"turkey", r"türkiye", r"istanbul", r"i̇stanbul"],
}
PLACE_RE = {c: re.compile("|".join(p), re.I) for c, p in PLACES.items()}
# 4) 글자 종류
SCRIPTS = [
    ("태국", re.compile(r"[\u0e00-\u0e7f]")),
    ("일본", re.compile(r"[\u3040-\u30ff]")),
    ("중동", re.compile(r"[\u0600-\u06ff]")),
    ("베트남", re.compile(r"[đơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹĐƠƯ]")),
    ("튀르키예", re.compile(r"[ğıİĞ]")),
]


def _pub_country(pub):
    p = pub.lower()
    for c, names in PUBLISHERS.items():
        for n in names:
            # 짧은 이름(uk, cna, mint 등)은 단어 단위로만
            if (len(n) <= 4 and re.search(rf"(^|[^a-z]){re.escape(n)}([^a-z]|$)", p)) or (len(n) > 4 and n in p):
                return c
    return None


def infer_country(item):
    if item.get("kotra"):
        return item.get("country") or "글로벌"
    ed = item.get("edition_country") or item.get("country") or "글로벌"
    title, summary, pub = item.get("title", ""), item.get("summary", ""), item.get("source", "")
    c = _pub_country(pub)
    if c:
        return c
    hits = [c for c, rx in PLACE_RE.items() if rx.search(title)] or \
           [c for c, rx in PLACE_RE.items() if rx.search(summary)]
    if len(hits) == 1:
        return hits[0]
    if not item.get("local_lang") and any(w in pub.lower() for w in WIRES):
        return "글로벌"
    for c, rx in SCRIPTS:
        if rx.search(title):
            return c
    if item.get("local_lang"):
        return ed
    return "글로벌"


def fix_country(item):
    """item['country']를 보정. 처음 검색한 국가판은 edition_country에 보관 (여러 번 돌려도 같은 결과)."""
    if not item.get("is_overseas") or item.get("kotra"):
        return item
    item.setdefault("edition_country", item.get("country") or "글로벌")
    item["country"] = infer_country(item)
    return item
