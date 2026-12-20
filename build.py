#!/usr/bin/env python3
"""S.U.N. Straight Up News - builds one edition from RSS feeds, with no AI.

Steps: fetch feeds -> drop excluded items -> group headlines about the same
event -> keep events reported by enough independent outlets (Brian's rules)
-> write the site's edition files -> email the newsletter.

Standard library only, so it runs on a plain GitHub Actions runner.
"""
import concurrent.futures as cf
import datetime as dt
import email.utils
import html
import json
import os
import re
import smtplib
import ssl
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.abspath(__file__))
DOCS = os.path.join(ROOT, "docs")
ED_DIR = os.path.join(DOCS, "editions")
DATA = os.path.join(ROOT, "data")
ET = ZoneInfo("America/New_York")
SITE_URL = os.environ.get("SITE_URL", "https://briankenimer2-gif.github.io/sun-news/")
TO_EMAIL = "briankenimer2@gmail.com"
UA = "Mozilla/5.0 (compatible; SUN-News-Reader/1.0; personal RSS reader)"
WINDOW_HOURS = 30

SECTIONS = ["local", "state", "regional", "national", "continental", "hemisphere", "global"]
SECTION_NAMES = {"local": "Local", "state": "Ohio", "regional": "Regional", "national": "National",
                 "continental": "Continental", "hemisphere": "Hemisphere", "global": "Global"}
CAPS = {"local": 50, "state": 50, "regional": 40, "national": 80, "continental": 25, "hemisphere": 25, "global": 70}
CORE = {"faith", "politics", "business", "defense", "local"}

# ---------------------------------------------------------------- word lists
def rx(words):
    return re.compile(r"\b(?:" + "|".join(words) + r")\b", re.I)

EXCLUDE_URL = re.compile(r"/(opinion|opinions|op-ed|oped|editorial|editorials|columns?|columnists?|commentary|letters|sports?|entertainment|celebrity|celebrities|lifestyle|style|horoscopes?|shopping|deals|reviews|recipes?|food|travel|podcasts?|video|videos|live-news|live-updates|puzzles?|games?)(/|$)", re.I)
EXCLUDE_TITLE = [
    rx([r"opinion", r"op-ed", r"editorial", r"column", r"commentary", r"letters? to the editor", r"my take", r"I'm a", r"podcast", r"watch live", r"livestream", r"live updates", r"quiz", r"horoscope", r"crossword", r"wordle", r"lottery", r"powerball", r"mega millions", r"best deals?", r"gift guide", r"recipe"]),
    # sports
    rx([r"NFL", r"NBA", r"MLB", r"NHL", r"MLS", r"NCAA", r"WNBA", r"PGA", r"LPGA", r"UFC", r"Super Bowl", r"World Series", r"Stanley Cup", r"playoffs?", r"quarterback", r"touchdown", r"head coach", r"coach", r"Buckeyes", r"Bengals", r"Browns", r"Steelers", r"Guardians", r"Blue Jackets", r"Cavaliers", r"Cavs", r"Columbus Crew", r"Reds", r"bowl game", r"College Football Playoff", r"Heisman", r"Olympics?", r"Olympian", r"Formula 1", r"NASCAR", r"tennis", r"golf", r"soccer", r"basketball", r"football", r"baseball", r"hockey", r"wrestling", r"boxing", r"transfer portal", r"recruit", r"draft pick", r"fantasy", r"defensive coordinator", r"offensive coordinator", r"athletic director", r"bowl", r"College Football", r"Cignetti", r"Ryan Day", r"Hoosiers", r"Cougars", r"Wolverines", r"Spartans", r"Fighting Irish", r"Jets", r"Lions", r"Packers", r"Vikings", r"Bears", r"Colts", r"Steelers", r"Eagles", r"Chiefs", r"Cardinals", r"Pirates", r"Tigers", r"Cubs", r"White Sox", r"Brewers", r"Twins", r"Royals", r"Pacers", r"Bucks", r"Pistons", r"Bulls", r"76ers", r"Timberwolves", r"Red Wings", r"Penguins", r"Flyers", r"Wild", r"Blackhawks", r"jersey", r"scored?", r"halftime", r"overtime", r"season opener", r"matchup", r"roster", r"stadium deal", r"special teams", r"coordinator", r"poach\w*"]),
    # entertainment & celebrity
    rx([r"celebrity", r"celebrities", r"Hollywood", r"actor", r"actress", r"singer", r"rapper", r"pop star", r"Grammy", r"Oscars?", r"Emmy", r"Golden Globes?", r"box office", r"red carpet", r"Netflix", r"Disney\+", r"HBO", r"streaming series", r"TV show", r"sitcom", r"album", r"concert", r"tour dates", r"Taylor Swift", r"Kardashian", r"Beyonc[eé]", r"royal family", r"Prince Harry", r"Meghan Markle", r"reality star", r"Bachelor", r"influencer", r"TikTok star", r"movie", r"film", r"trailer", r"premiere"]),
    # sexual or crude
    rx([r"sex", r"sexual", r"sexy", r"porn\w*", r"nude", r"naked", r"OnlyFans", r"strip club", r"escort", r"lingerie", r"raunchy", r"x-rated"]),
]

TOPIC_WORDS = {
    "faith": [r"church(es)?", r"pastor", r"priest", r"bishop", r"cardinal", r"Pope", r"Vatican", r"Catholic", r"Christian(s|ity)?", r"evangelical", r"Baptist", r"Methodist", r"Lutheran", r"Orthodox", r"Jewish", r"Jews", r"synagogue", r"rabbi", r"Muslim", r"mosque", r"Islam\w*", r"religio\w+", r"Bible", r"So help me God", r"worship", r"ministry", r"ministries", r"missionar\w+", r"Hanukkah", r"pro-life", r"religious liberty", r"faith-based", r"faith leaders?", r"abortion", r"persecut\w+", r"Ten Commandments", r"seminary", r"diocese", r"archdiocese", r"congregation"],
    "politics": [r"Trump", r"Vance", r"Congress", r"Senate", r"senators?", r"House Republicans", r"House Democrats", r"the House", r"lawmakers?", r"legislat\w+", r"bills?", r"governor", r"Gov\.", r"mayor", r"election", r"vote[sd]?", r"voters?", r"campaign", r"Republican\w*", r"Democrat\w*", r"GOP", r"White House", r"administration", r"Rubio", r"Hegseth", r"Speaker", r"council", r"Statehouse", r"parliament", r"prime minister", r"president", r"minister", r"veto", r"impeach\w*", r"sanctions?", r"executive order", r"DOJ", r"Justice Department", r"FBI", r"Epstein", r"DeWine", r"Acton", r"Ramaswamy", r"Carney", r"Sheinbaum"],
    "business": [r"econom\w+", r"inflation", r"Federal Reserve", r"the Fed", r"interest rates?", r"stocks?", r"stock market", r"Wall Street", r"Dow", r"Nasdaq", r"S&P", r"earnings", r"profits?", r"revenue", r"CEO", r"jobs report", r"layoffs?", r"hiring", r"unemployment", r"tariffs?", r"trade deal", r"trade war", r"banks?", r"banking", r"merger", r"acquisition", r"acquires?", r"investors?", r"investment", r"factory", r"factories", r"manufactur\w+", r"retail\w*", r"housing market", r"home sales", r"mortgage", r"tax cuts?", r"tax breaks?", r"budget", r"startup", r"IPO", r"airlines?", r"shipbuild\w+", r"business\w*", r"bankrupt\w*", r"GDP", r"recession", r"consumer", r"small business"],
    "defense": [r"Navy", r"naval", r"Pentagon", r"military", r"Army", r"Air Force", r"Marine Corps", r"Marines", r"Space Force", r"Coast Guard", r"troops", r"soldiers?", r"sailors?", r"warship", r"destroyer", r"frigate", r"submarines?", r"aircraft carrier", r"carrier", r"shipbuild\w+", r"shipyard\w*", r"defen[cs]e", r"missiles?", r"drones?", r"weapons?", r"munitions", r"NATO", r"Hegseth", r"airstrikes?", r"military strikes?", r"war", r"blockade", r"Anduril", r"Saronic", r"Lockheed", r"Raytheon", r"RTX", r"Northrop", r"General Dynamics", r"Huntington Ingalls", r"HII", r"BAE", r"Rheinmetall", r"Hanwha", r"Austal", r"Fincantieri", r"Electric Boat", r"Bath Iron Works", r"Newport News", r"veterans?", r"Hormuz"],
    "local": [r"Columbus", r"Franklin County", r"Gahanna", r"Reynoldsburg", r"Blacklick", r"Whitehall", r"Bexley", r"Westerville", r"Hilliard", r"Grove City", r"Upper Arlington", r"Worthington", r"Pickerington", r"Canal Winchester", r"Groveport", r"New Albany", r"Pataskala", r"Licking County", r"Delaware County", r"Fairfield County", r"COTA"],
    "energy": [r"energy", r"oil", r"natural gas", r"gas prices", r"gasoline", r"electric\w*", r"power plant", r"power grid", r"grid", r"utility", r"utilities", r"nuclear", r"solar", r"wind", r"pipeline", r"LNG", r"OPEC", r"coal", r"data centers?", r"AEP", r"Duke Energy", r"FirstEnergy", r"refiner\w*"],
    "tech": [r"AI", r"artificial intelligence", r"OpenAI", r"ChatGPT", r"Anthropic", r"Google", r"Apple", r"Microsoft", r"Amazon", r"Meta", r"Nvidia", r"Intel", r"chips?", r"semiconductors?", r"tech\w*", r"software", r"cyber\w*", r"hack\w*", r"data breach", r"robot\w*", r"SpaceX", r"satellites?", r"TikTok", r"app", r"internet", r"autonomous"],
    "health": [r"health", r"hospital\w*", r"doctors?", r"patients?", r"FDA", r"CDC", r"NIH", r"vaccin\w+", r"measles", r"flu", r"virus", r"outbreak", r"disease", r"cancer", r"drug", r"medic\w+", r"Medicaid", r"Medicare", r"NASA", r"scien\w+", r"study", r"researchers?", r"space"],
    "courts": [r"court", r"judge", r"jury", r"trial", r"lawsuit", r"sue[sd]?", r"ruling", r"ruled", r"charged", r"charges", r"indicted", r"indictment", r"arrest\w*", r"sentenced", r"convicted", r"guilty", r"prison", r"police", r"sheriff", r"deputies", r"shooting", r"shot", r"killed", r"murder", r"homicide", r"crime", r"fraud", r"prosecutors?", r"attorney general", r"Supreme Court"],
    "weather": [r"weather", r"storms?", r"snow\w*", r"blizzard", r"ice storm", r"icy", r"hurricane", r"tornado\w*", r"flood\w*", r"heavy rain", r"heat wave", r"cold snap", r"wind chill", r"forecast", r"wildfire", r"earthquake", r"quake", r"National Weather Service", r"temperatures?", r"winter storm"],
    "world": [],
}
TOPIC_RX = {k: rx(v) for k, v in TOPIC_WORDS.items() if v}

# Interests from Brian's topics plus his LinkedIn and YouTube follows (raise a story's rank).
INTEREST_RX = rx([r"Navy", r"naval", r"shipbuild\w+", r"shipyard\w*", r"submarines?", r"destroyer", r"frigate", r"Coast Guard", r"Huntington Ingalls", r"HII", r"Newport News", r"Bath Iron Works", r"Electric Boat", r"Austal", r"Fincantieri", r"Hanwha", r"Davie", r"Seaspan", r"Irving Shipbuilding", r"Kongsberg", r"Babcock", r"Rheinmetall", r"Anduril", r"Saronic", r"Palantir", r"Hadrian", r"Lockheed", r"BAE", r"religious liberty", r"religious freedom", r"Christians?", r"church", r"Pope", r"pro-life", r"Ohio", r"Columbus", r"DeWine", r"Acton", r"Ramaswamy", r"Hegseth", r"Pentagon", r"Congress", r"Supreme Court", r"tariffs?", r"economy", r"inflation", r"Fed", r"data centers?", r"Nvidia", r"Intel", r"robot\w*", r"manufactur\w+", r"airline\w*", r"aviation", r"FAA", r"Boeing", r"private jets?", r"coatings?", r"corrosion", r"Carney", r"Canada", r"AUKUS", r"Iran", r"Hormuz", r"Israel", r"Ukraine", r"China", r"Taiwan", r"Lutnick", r"Kennedy", r"Kiggans", r"Youngkin"])

LOCAL_RX = rx([r"Short North", r"German Village", r"Clintonville", r"Linden", r"Hilltop", r"Franklinton", r"Weinland Park", r"Easton", r"Polaris", r"Olentangy", r"Victorian Village", r"Italian Village", r"Driving Park", r"Northland", r"Dublin, Ohio", r"Delaware, Ohio", r"Newark, Ohio", r"Lancaster, Ohio", r"Heath, Ohio", r"Granville", r"Johnstown", r"Sunbury", r"Lewis Center", r"Powell", r"Circleville", r"Pickaway County", r"Madison County", r"Union County", r"Marysville", r"Franklin County", r"Gahanna", r"Reynoldsburg", r"Blacklick", r"Whitehall", r"Bexley", r"Westerville", r"Hilliard", r"Grove City", r"Upper Arlington", r"Worthington", r"Pickerington", r"Canal Winchester", r"Groveport", r"New Albany", r"Pataskala", r"Licking County", r"Delaware County, Ohio", r"Fairfield County", r"COTA", r"central Ohio", r"Columbus, Ohio", r"Columbus City", r"Columbus police", r"Columbus Division of Police", r"Ginther"])
OHIO_RX = rx([r"Ohio", r"Ohioans?", r"Cleveland", r"Cincinnati", r"Dayton", r"Toledo", r"Akron", r"Youngstown", r"Canton", r"DeWine", r"Statehouse", r"Amy Acton", r"Ramaswamy", r"Husted", r"Moreno", r"Sherrod Brown"])
OHIO_SPORTS_FALSE = rx([r"Ohio State Buckeyes", r"Ohio State football"])
CONT_RX = rx([r"Canada", r"Canadian\w*", r"Ottawa", r"Toronto", r"Montreal", r"Vancouver", r"Alberta", r"Ontario", r"Quebec", r"British Columbia", r"Carney", r"Poilievre", r"Mexico", r"Mexican\w*", r"Sheinbaum"])
HEMI_RX = rx([r"Venezuela\w*", r"Cuba\w*", r"Havana", r"Brazil\w*", r"Lula", r"Argentin\w+", r"Milei", r"Colombia\w*", r"Ecuador\w*", r"Peru\w*", r"Chile\w*", r"Bolivia\w*", r"Paraguay\w*", r"Uruguay\w*", r"Haiti\w*", r"Dominican Republic", r"Puerto Rico", r"Jamaica\w*", r"Panama\w*", r"Guatemala\w*", r"Honduras", r"Honduran", r"El Salvador", r"Salvadoran", r"Nicaragua\w*", r"Costa Rica\w*", r"Caribbean", r"Maduro", r"Bukele"])
REGION_RX = rx([r"Michigan", r"Detroit", r"Indiana", r"Indianapolis", r"Pennsylvania", r"Pittsburgh", r"Philadelphia", r"Kentucky", r"Louisville", r"West Virginia", r"Illinois", r"Chicago", r"Wisconsin", r"Milwaukee", r"Minnesota", r"Minneapolis", r"Iowa", r"Des Moines", r"Missouri", r"St\. Louis", r"Kansas City"])
GLOBAL_RX = rx([r"Iran\w*", r"Israel\w*", r"Gaza", r"Hamas", r"Hezbollah", r"Lebanon", r"Syria\w*", r"Iraq\w*", r"Yemen\w*", r"Houthis?", r"Saudi", r"Qatar", r"UAE", r"Turkey", r"Ukrain\w+", r"Russia\w*", r"Kremlin", r"Putin", r"Zelensky\w*", r"China", r"Chinese", r"Beijing", r"Taiwan\w*", r"Japan\w*", r"Korea\w*", r"Pyongyang", r"Philippine\w*", r"India\w*", r"Pakistan\w*", r"Afghan\w*", r"Europe\w*", r"EU", r"NATO", r"Britain", r"British", r"UK", r"London", r"France", r"French", r"Germany", r"German", r"Italy", r"Italian", r"Spain", r"Poland", r"Australia\w*", r"New Zealand", r"Africa\w*", r"Nigeria\w*", r"Sudan\w*", r"Ethiopia\w*", r"Congo", r"Kenya\w*", r"South Africa", r"Egypt\w*", r"Vatican", r"Pope"])
US_ANCHOR_RX = rx([r"Trump", r"Congress", r"Senate", r"U\.S\.", r"US", r"American", r"Pentagon", r"Hegseth", r"Rubio", r"White House", r"Navy", r"Washington"])

STOP = set("""a an the and or but if of to in on at by for from with without into onto over under about after before
as is are was were be been being has have had do does did will would can could should may might must not no
this that these those it its it's their them they he she his her him we our you your i me my who whom whose which
what when where why how new says said say amid after over up down out off more most than then just also all any
some first last one two three four five six seven eight nine ten report reports reported update updates news latest
live video watch here what's how's who's could week weeks day days year years today tonight morning night
mr mrs ms dr gov sen rep us via""".split())

# ---------------------------------------------------------------- helpers
def log(*a):
    print(*a, flush=True)


def fetch(url, tries=2):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/rss+xml, application/xml, text/xml, */*"})
            with urllib.request.urlopen(req, timeout=25) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001
            err = e
            time.sleep(1.5 * (i + 1))
    log(f"  ! fetch failed {url[:110]}: {err}")
    return ""


def strip_tags(s):
    s = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", s or "", flags=re.S)
    s = html.unescape(s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def tag(block, *names):
    for n in names:
        m = re.search(rf"<{n}(?:\s[^>]*)?>(.*?)</{n}>", block, re.S | re.I)
        if m:
            return m.group(1)
    return ""


def parse_date(s):
    s = strip_tags(s)
    if not s:
        return None
    try:
        d = email.utils.parsedate_to_datetime(s)
    except Exception:  # noqa: BLE001
        try:
            d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:  # noqa: BLE001
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.astimezone(dt.timezone.utc)


def parse_feed(xml):
    out = []
    blocks = re.findall(r"<item[\s>].*?</item>", xml, re.S | re.I) or re.findall(r"<entry[\s>].*?</entry>", xml, re.S | re.I)
    for b in blocks:
        title = strip_tags(tag(b, "title"))
        link = strip_tags(tag(b, "link"))
        if not link:
            m = re.search(r"<link[^>]*href=\"([^\"]+)\"", b)
            link = m.group(1) if m else ""
        raw_desc = tag(b, "description", "summary", "content:encoded", "content")
        src = tag(b, "source")
        src_url = ""
        m = re.search(r"<source[^>]*url=\"([^\"]+)\"", b)
        if m:
            src_url = m.group(1)
        out.append({
            "title": title, "link": html.unescape(link.strip()),
            "date": parse_date(tag(b, "pubDate", "published", "updated", "dc:date")),
            "raw_desc": raw_desc, "desc": strip_tags(raw_desc), "source": strip_tags(src), "source_url": src_url,
        })
    return out


class Outlets:
    def __init__(self, path):
        data = json.load(open(path))["outlets"]
        self.by_key = {}
        for o in data:
            for nm in [o["name"]] + o.get("aliases", []):
                self.by_key[self.key(nm)] = o

    @staticmethod
    def key(name):
        return re.sub(r"[^a-z0-9]", "", (name or "").lower())

    def get(self, name):
        k = self.key(name)
        if k in self.by_key:
            return self.by_key[k]
        k2 = re.sub(r"^the", "", k)
        return self.by_key.get(k2)


def tokens(title):
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'\.\-]*", title)
    out = set()
    for w in words:
        w = w.strip(".'-").lower().replace("'s", "")
        if len(w) < 3 and not w.isdigit():
            continue
        if w in STOP:
            continue
        if len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.add(w)
    return out


def proper(title):
    return {w.lower().strip(".'") for w in re.findall(r"\b[A-Z][a-zA-Z'\.]{2,}|\b\d{2,}\b", title)[1:]}


def first_sentences(text, limit=260):
    text = re.sub(r"\s+", " ", text or "").strip()
    text = re.sub(r"(The post .* appeared first on .*|Continue reading.*|Read more.*|\[…\]|\[\.\.\.\])$", "", text).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    m = re.search(r"^(.*[\.!?])\s", cut)
    return (m.group(1) if m and len(m.group(1)) > 80 else cut.rsplit(" ", 1)[0] + "…")


def slug(s, n=48):
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s[:n].rstrip("-") or "story"


def clean_headline(t, source=""):
    t = re.sub(r"\s+[-–|]\s+(" + re.escape(source) + r")\s*$", "", t) if source else t
    t = re.sub(r"\s+\|\s+[^|]{2,40}$", "", t)
    return t.strip()


# ---------------------------------------------------------------- gather
def gather(feeds, outlets):
    items = []
    now = dt.datetime.now(dt.timezone.utc)
    cutoff = now - dt.timedelta(hours=WINDOW_HOURS)
    stats = []

    def do_direct(f):
        res = []
        for it in parse_feed(fetch(f["url"])):
            it.update(outlet=f["source"], section=f["section"], via="direct")
            res.append(it)
        return f, res

    def do_google(g):
        if "topic" in g:
            url = f"https://news.google.com/rss/headlines/section/topic/{g['topic']}?hl=en-US&gl=US&ceid=US:en"
        else:
            url = "https://news.google.com/rss/search?" + urllib.parse.urlencode({"q": g["q"] + " when:1d", "hl": "en-US", "gl": "US", "ceid": "US:en"})
        res = []
        for it in parse_feed(fetch(url)):
            src = it["source"]
            it["title"] = clean_headline(it["title"], src)
            it.update(outlet=src, section=g["section"], via="google", follow=g.get("follow", False))
            res.append(it)
            # Google's top-story items list other outlets' versions of the same event
            for a, t, s in re.findall(r"<a href=\"([^\"]+)\"[^>]*>(.*?)</a>.*?<font[^>]*>(.*?)</font>", html.unescape(it["raw_desc"]), re.S):
                t, s = strip_tags(t), strip_tags(s)
                if s and s != src and t:
                    res.append({"title": t, "link": a, "date": it["date"], "desc": "", "raw_desc": "", "source": s, "outlet": s,
                                "section": g["section"], "via": "google", "follow": g.get("follow", False)})
        time.sleep(0.4)
        return g, res

    with cf.ThreadPoolExecutor(10) as ex:
        for f, res in ex.map(do_direct, feeds["direct"]):
            stats.append((len(res), f["source"], f["url"]))
            items += res
    with cf.ThreadPoolExecutor(4) as ex:
        for g, res in ex.map(do_google, feeds["google"] + feeds.get("google_topics", [])):
            stats.append((len(res), "Google News", g.get("q") or g.get("topic")))
            items += res
    for n, s, u in stats:
        log(f"  {n:4d}  {s:28s} {u[:90]}")

    kept, why = [], Counter()
    for it in items:
        if not it["title"] or not it["link"]:
            why["blank"] += 1; continue
        if it["date"] and it["date"] < cutoff:
            why["old"] += 1; continue
        if it["date"] and it["date"] > now + dt.timedelta(hours=2):
            it["date"] = now
        o = outlets.get(it["outlet"])
        if not o:
            why["unlisted outlet"] += 1; continue
        it["o"] = o
        path = urllib.parse.urlparse(it["link"]).path
        text = it["title"]
        if EXCLUDE_URL.search(path) or any(r.search(text) for r in EXCLUDE_TITLE) or text.lower().startswith(("opinion", "editorial", "analysis:", "column:")):
            why["excluded topic/opinion"] += 1; continue
        it["tok"] = tokens(text)
        if len(it["tok"]) < 3:
            why["too short"] += 1; continue
        it["prop"] = proper(text)
        it["dtok"] = it["tok"] | tokens(first_sentences(it["desc"], 250))
        it["dprop"] = it["prop"] | proper(". " + first_sentences(it["desc"], 250))
        kept.append(it)
    log(f"items fetched {len(items)}, kept {len(kept)}; dropped {dict(why)}")
    return kept


# ---------------------------------------------------------------- cluster
def similar(a, b):
    inter = a["tok"] & b["tok"]
    if len(inter) < 3:
        return 0.0
    jac = len(inter) / len(a["tok"] | b["tok"])
    ov = len(inter) / min(len(a["tok"]), len(b["tok"]))
    props = len(a["prop"] & b["prop"])
    if jac >= 0.34 or (ov >= 0.6 and props >= 2) or (ov >= 0.5 and props >= 3):
        return jac + 0.05 * props
    return 0.0


def signature(c):
    cnt = Counter(t for m in c["members"] for t in m["tok"])
    if len(c["members"]) == 1:
        return set(cnt)
    return {t for t, n in cnt.items() if n >= 2}


def merge_pass(clusters):
    sigs = [signature(c) for c in clusters]
    props = [Counter(p for m in c["members"] for p in m["prop"]) for c in clusters]
    index = defaultdict(list)
    for i, s in enumerate(sigs):
        for t in s:
            index[t].append(i)
    parent = list(range(len(clusters)))
    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]; i = parent[i]
        return i
    for i, s in enumerate(sigs):
        if len(clusters[i]["members"]) < 2 or len(s) < 3:
            continue
        for j in {j for t in s for j in index[t] if j > i}:
            if len(clusters[j]["members"]) < 2:
                continue
            inter = s & sigs[j]
            jac = len(inter) / len(s | sigs[j])
            shared_props = len(set(props[i]) & set(props[j]))
            if len(inter) >= 3 and (jac >= 0.3 or (jac >= 0.25 and shared_props >= 2)):
                parent[find(j)] = find(i)
    # second rule: clusters sharing two or more rare names/places (e.g. a street, a small town,
    # a defendant's name) in headline+summary are the same event, even when worded differently
    df = Counter(t for c in clusters for t in set().union(*(m["dtok"] for m in c["members"])))
    rare_sets = []
    for c in clusters:
        toks = set().union(*(m["dtok"] for m in c["members"]))
        prs = set().union(*(m["dprop"] for m in c["members"]))
        rare_sets.append({t for t in toks if df[t] <= 3 and t in prs and not t.isdigit()})
    rindex = defaultdict(list)
    for i, r in enumerate(rare_sets):
        for t in r:
            rindex[t].append(i)
    for i, r in enumerate(rare_sets):
        if not r:
            continue
        for j in {j for t in r for j in rindex[t] if j > i}:
            shared = r & rare_sets[j]
            ti = set().union(*(m["tok"] for m in clusters[i]["members"]))
            tj = set().union(*(m["tok"] for m in clusters[j]["members"]))
            if len(shared) >= 2 and len(ti & tj) / max(1, len(ti | tj)) >= 0.25:
                parent[find(j)] = find(i)
    merged = defaultdict(list)
    for i, c in enumerate(clusters):
        merged[find(i)] += c["members"]
    return [{"members": m} for m in merged.values()]


def cluster(items):
    # direct-feed items with summaries first, so they seed clusters with good headlines
    items.sort(key=lambda i: (i["via"] != "direct", -(i["date"].timestamp() if i["date"] else 0)))
    clusters, index = [], defaultdict(list)
    df = Counter(t for i in items for t in i["tok"])
    for it in items:
        rare = sorted(it["tok"], key=lambda t: df[t])[:6]
        cands = {ci for t in rare for ci in index[t]}
        best, score = None, 0.0
        for ci in cands:
            c = clusters[ci]
            s = max(similar(it, m) for m in c["members"][:4])
            if s > score:
                best, score = ci, s
        if best is not None:
            clusters[best]["members"].append(it)
        else:
            clusters.append({"members": [it]})
            for t in it["tok"]:
                index[t].append(len(clusters) - 1)
    return clusters


# ---------------------------------------------------------------- judge
def topics_for(text):
    return [k for k, r in TOPIC_RX.items() if r.search(text)]


def section_for(c, text, fuller):
    votes = Counter(m["section"] for m in c["members"])
    sec = max(SECTIONS, key=lambda s: (votes[s], -SECTIONS.index(s)))
    has_ohio = OHIO_RX.search(fuller) and not OHIO_SPORTS_FALSE.search(text)
    local_direct = sum(1 for m in c["members"] if m["via"] == "direct" and m["section"] == "local")
    statewide = re.search(r"Ohio (Supreme Court|House|Senate|General Assembly|governor|lawmakers|legislature)|Statehouse|DeWine|Acton", text, re.I)
    if not statewide and (LOCAL_RX.search(text) or local_direct >= 2 or (re.search(r"\bColumbus\b", text) and (has_ohio or votes["local"]))):
        return "local"
    if sec in ("local", "state") and not has_ohio and not LOCAL_RX.search(fuller):
        votes.pop("local", None); votes.pop("state", None)
        sec = max(["regional", "national", "continental", "hemisphere", "global"], key=lambda s: (votes[s], s == "national"))
        if REGION_RX.search(text):
            return "regional"
    if has_ohio and sec in ("national", "regional", "global", "local"):
        return "state" if sec != "local" else "local"
    if sec in ("national", "global") and CONT_RX.search(text) and not GLOBAL_RX.search(text):
        return "continental"
    if sec in ("national", "global") and HEMI_RX.search(text) and not GLOBAL_RX.search(text):
        return "hemisphere"
    if sec in ("national", "global") and REGION_RX.search(text) and not GLOBAL_RX.search(text) and (votes["regional"] or not US_ANCHOR_RX.search(text)):
        return "regional"
    if sec == "national" and GLOBAL_RX.search(text) and not US_ANCHOR_RX.search(text):
        return "global"
    return sec


def judge(clusters, seen):
    stories, held = [], []
    now = dt.datetime.now(dt.timezone.utc)
    for c in clusters:
        mem = c["members"]
        # one entry per outlet group; identical headlines from different stations = one wire story
        groups, title_seen = {}, {}
        for m in mem:
            o = m["o"]
            g = o.get("group") or o["name"]
            norm = " ".join(sorted(m["tok"]))
            if o["lean"] != "wire" and norm in title_seen and title_seen[norm] != g and len(m["tok"]) >= 6:
                g = title_seen[norm]
            title_seen.setdefault(norm, g)
            prev = groups.get(g)
            if not prev or (prev["via"] != "direct" and m["via"] == "direct"):
                groups[g] = m
        reps = list(groups.values())
        leans = {m["o"]["lean"] for m in reps}
        seed = mem[0]
        titles = " ".join(m["title"] for m in mem[:8])
        text = titles + " " + seed["desc"][:300]
        tops = topics_for(titles)
        sec = section_for(c, titles, text)
        if sec == "local" and "local" not in tops:
            tops.insert(0, "local")
        if sec in ("continental", "hemisphere", "global") and "world" not in tops:
            tops.append("world")
        tops = [t for t in ["faith", "politics", "business", "defense", "local", "energy", "tech", "health", "courts", "weather", "world"] if t in tops]
        core = bool(CORE & set(tops))
        has_right = "right" in leans
        free = [m for m in reps if not m["o"].get("paywall")]
        ok = len(reps) >= 2 and free and (core or (has_right and leans - {"right"}))
        if any(len(seed["tok"] & s) / max(1, len(seed["tok"] | s)) >= 0.6 for s in seen):
            continue
        newest = max((m["date"] for m in mem if m["date"]), default=now)
        interest = len(INTEREST_RX.findall(text)) + sum(1 for m in mem if m.get("follow"))
        score = 2 * min(len(reps), 6) + (3 if core else 0) + min(interest, 5) + (1 if has_right and leans - {"right"} else 0) \
            - (now - newest).total_seconds() / 3600 / 12
        if not ok:
            if len(reps) == 1 and interest >= 2 and not free == []:
                held.append({"section": sec, "headline": clean_headline(seed["title"]), "why": f"Only {reps[0]['o']['name']} so far", "url": seed["link"], "_s": score})
            continue
        # headline from a direct feed (clean link, real summary) if possible, wire/mainstream preferred
        def rank(m):
            n = len(m["title"])
            return (m["via"] != "direct", m["o"].get("paywall", False), not (35 <= n <= 130), {"wire": 0, "mainstream": 1, "right": 1}[m["o"]["lean"]], -len(m["desc"]))
        lead = sorted(free, key=rank)[0]
        headline = clean_headline(lead["title"], lead["outlet"])
        summ_src = next((m for m in sorted(free, key=rank) if len(m["desc"]) > 60 and m["desc"][:40].lower() != m["title"][:40].lower()), None)
        if summ_src:
            summary = first_sentences(summ_src["desc"]) + f" ({summ_src['o']['name']})"
        else:
            other = next((m for m in sorted(reps, key=rank) if m is not lead), None)
            summary = f"Also reported as \u201c{clean_headline(other['title'], other['outlet'])}\u201d ({other['o']['name']})." if other else ""
        sources = []
        for m in sorted(reps, key=lambda m: ({"right": 0, "wire": 1, "mainstream": 2}[m["o"]["lean"]], m["o"].get("paywall", False))):
            name = m["o"]["name"] + (" (subscription)" if m["o"].get("paywall") else "")
            sources.append({"name": name, "lean": m["o"]["lean"], "url": m["link"] if m["link"].startswith("https://") else ""})
        d_et = newest.astimezone(ET)
        stories.append({"id": "", "section": sec, "topics": tops, "date": d_et.strftime("%b %-d"), "noRight": not has_right,
                        "headline": headline, "summary": summary, "sources": sources[:8], "_s": score, "_tok": sorted(seed["tok"])})
    return stories, held


def finalize(stories, held):
    out, used = [], set()
    by_sec = defaultdict(list)
    for s in sorted(stories, key=lambda s: -s["_s"]):
        by_sec[s["section"]].append(s)
    for sec in SECTIONS:
        by_sec[sec] = by_sec[sec][:CAPS[sec]]
    pool = sorted((s for sec in SECTIONS for s in by_sec[sec]), key=lambda s: -s["_s"])
    top, per = [], Counter()
    for s in pool:
        if len(top) == 6:
            break
        if per[s["section"]] < 3:
            top.append(s); per[s["section"]] += 1
    for s in top:
        s["top"] = True
    ordered = top + [s for sec in SECTIONS for s in by_sec[sec] if not s.get("top")]
    for s in ordered:
        base = f"{s['section']}-{slug(s['headline'])}"
        sid, n = base, 2
        while sid in used:
            sid, n = f"{base}-{n}", n + 1
        used.add(sid)
        s["id"] = sid
        out.append(s)
    held = sorted(held, key=lambda h: -h["_s"])[:15]
    return out, held


# ---------------------------------------------------------------- output
def edition_slot(now_et):
    h = now_et.hour + now_et.minute / 60
    if h < 9:
        return "am", "morning", "Morning"
    if h < 16:
        return "noon", "noon", "Noon"
    return "pm", "night", "Night"


def email_html(ed, stories):
    e = html.escape
    def item(s):
        srcs = ", ".join(f'<a href="{e(x["url"])}">{e(x["name"])}</a>' if x["url"] else e(x["name"]) for x in s["sources"])
        nr = " <i>(not yet on right-leaning outlets)</i>" if s.get("noRight") else ""
        return f'<p><b>{e(s["headline"])}</b><br>{e(s["summary"])}<br><small>{srcs}{nr}</small></p>'
    parts = [f"<p><b>{len(stories)} stories in this edition</b></p>", "<h2>Top Stories</h2>"]
    parts += [item(s) for s in stories if s.get("top")]
    for sec in SECTIONS:
        l = [s for s in stories if s["section"] == sec and not s.get("top")]
        if not l:
            continue
        parts.append(f"<h2>{SECTION_NAMES[sec]}</h2>")
        parts += [item(s) for s in l[:4]]
        if len(l) > 4:
            parts.append(f"<p><i>+{len(l) - 4} more {SECTION_NAMES[sec]} stories on the site</i></p>")
    parts.append(f'<p>Read and rate everything: <a href="{SITE_URL}">{SITE_URL}</a></p>')
    return "\n".join(parts)


def send_email(subject, body):
    user, pw = os.environ.get("GMAIL_USER"), os.environ.get("GMAIL_APP_PASSWORD")
    if not user or not pw:
        log("email skipped: GMAIL_USER / GMAIL_APP_PASSWORD not set")
        return False
    msg = MIMEMultipart("alternative")
    msg["Subject"], msg["From"], msg["To"] = subject, user, TO_EMAIL
    msg.attach(MIMEText(body, "html", "utf-8"))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context()) as s:
        s.login(user, pw)
        s.sendmail(user, [TO_EMAIL], msg.as_string())
    log(f"email sent to {TO_EMAIL}")
    return True


def main():
    now_et = dt.datetime.now(ET)
    if os.environ.get("SCHEDULED") == "1":
        h = now_et.hour
        if h not in (6, 7, 11, 12, 20, 21):
            log(f"not an edition hour in Eastern time ({now_et:%H:%M}); nothing to do")
            return
    suffix, word, Word = edition_slot(now_et)
    ed_id = f"{now_et:%Y-%m-%d}-{suffix}"
    os.makedirs(ED_DIR, exist_ok=True)
    idx_path = os.path.join(ED_DIR, "index.json")
    index = json.load(open(idx_path)) if os.path.exists(idx_path) else {"site": "S.U.N. Straight Up News", "editions": []}
    if os.environ.get("SCHEDULED") == "1" and any(e["id"] == ed_id for e in index["editions"]):
        log(f"{ed_id} already published; nothing to do")
        return

    feeds = json.load(open(os.path.join(DATA, "feeds.json")))
    outlets = Outlets(os.path.join(DATA, "outlets.json"))
    seen_path = os.path.join(DATA, "seen.json")
    seen_eds = json.load(open(seen_path)) if os.path.exists(seen_path) else []
    # stories from the last 3 editions count as already run, except this same edition being rebuilt
    seen = [set(t) for e in [e for e in seen_eds if e["id"] != ed_id][-3:] for t in e["tokens"]]

    items = gather(feeds, outlets)
    if len(items) < 500:
        log(f"only {len(items)} usable feed items - the feeds look broken; not publishing")
        sys.exit(1)
    clusters = merge_pass(cluster(items))
    stories, held = judge(clusters, seen)
    stories, held = finalize(stories, held)
    counts = Counter(s["section"] for s in stories)
    log(f"clusters {len(clusters)}, confirmed stories {len(stories)}: {dict(counts)}")
    if not stories:
        log("no new confirmed stories since the last edition; nothing to publish")
        return

    toks = [s.pop("_tok") for s in stories]
    for s in stories:
        s.pop("_s", None)
    for h in held:
        h.pop("_s", None)
    label = f"{now_et:%A} {word} edition"
    ed = {"id": ed_id, "label": label, "generated": now_et.isoformat(timespec="seconds"), "stories": stories, "held": held}
    json.dump(ed, open(os.path.join(ED_DIR, f"{ed_id}.json"), "w"), ensure_ascii=False, indent=0)
    index["editions"] = [e for e in index["editions"] if e["id"] != ed_id]
    index["editions"].insert(0, {"id": ed_id, "label": label, "generated": ed["generated"], "count": len(stories)})
    for old in index["editions"][21:]:
        p = os.path.join(ED_DIR, f"{old['id']}.json")
        if os.path.exists(p):
            os.remove(p)
    index["editions"] = index["editions"][:21]
    json.dump(index, open(idx_path, "w"), ensure_ascii=False, indent=1)
    seen_eds = [e for e in seen_eds if e["id"] != ed_id] + [{"id": ed_id, "tokens": toks}]
    json.dump(seen_eds[-4:], open(seen_path, "w"))

    subject = f"S.U.N. Straight Up News \u2013 {now_et:%A} {Word} Edition, {now_et:%b} {now_et.day}"
    body = email_html(ed, stories)
    open(os.path.join(ROOT, "last_email.html"), "w").write(body)
    if os.environ.get("SEND_EMAIL") == "1":
        send_email(subject, body)
    if os.environ.get("GITHUB_OUTPUT"):
        open(os.environ["GITHUB_OUTPUT"], "a").write("published=true\n")
    log(f"{Word} edition: {len(stories)} stories ({', '.join(f'{k} {counts[k]}' for k in SECTIONS if counts[k])})")


if __name__ == "__main__":
    main()
