"""Answers from the web: search, read the top pages, and the weather.

This is the one part of Maya that uses the internet. Only the question you asked is sent: to a search
engine (DuckDuckGo, else Yahoo, else Bing), to the pages it finds, and to wttr.in for the weather.
"""

import asyncio
import base64
import re
import time
import urllib.parse

import aiohttp

BROWSER = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                         "Chrome/131.0 Safari/537.36", "Accept-Language": "en-IN,en;q=0.9",
           "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}
# Wikipedia asks programs to say what they are, and blocks ones that pretend to be a browser.
HONEST = {"User-Agent": "MayaDesktopHelper/1.0 (personal voice assistant; python-aiohttp)"}
BLOCKED = re.compile(r"request is automated|are you a robot|captcha|access denied|enable javascript|unusual traffic",
                     re.I)


def _soup(html: str):
    from bs4 import BeautifulSoup
    return BeautifulSoup(html, "lxml")


def _text(node) -> str:
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip() if node else ""


async def _get(http, method, url, wait: float = 6, **kw) -> tuple:
    headers = HONEST if "wikipedia.org" in url else BROWSER
    async with http.request(method, url, headers=headers, timeout=aiohttp.ClientTimeout(total=wait), **kw) as r:
        return r.status, await r.text(errors="replace"), r.headers.get("content-type", "")


async def _duckduckgo(http, q):
    status, html, _ = await _get(http, "POST", "https://lite.duckduckgo.com/lite/", wait=3, data={"q": q})
    if status != 200:  # 202: it thinks we are a robot, for now
        print(f"DuckDuckGo said {status}", flush=True)
        return []
    soup = _soup(html)
    links, snippets = soup.select("a.result-link"), soup.select("td.result-snippet")
    return [{"title": _text(a), "url": a.get("href", ""), "snippet": _text(s)} for a, s in zip(links, snippets)]


_visited = set()  # sessions that have opened Yahoo's home page: it answers searches better with its cookies


async def _yahoo(http, q):
    if id(http) not in _visited:
        try:
            await _get(http, "GET", "https://search.yahoo.com/", wait=4)
            _visited.add(id(http))
        except Exception:
            pass
    status, html, _ = await _get(http, "GET", "https://search.yahoo.com/search", params={"p": q})
    if status != 200:
        print(f"Yahoo said {status}", flush=True)
        return []
    out = []
    for div in _soup(html).select("div.algo"):
        a = div.select_one(".compTitle a") or div.select_one("a")
        href = a.get("href", "") if a else ""
        if m := re.search(r"/RU=([^/]+)/", href):
            href = urllib.parse.unquote(m[1])
        title = _text(div.select_one("h3")) or _text(a)
        out.append({"title": re.sub(r"^.*?›\s*", "", title), "url": href, "snippet": _text(div.select_one(".compText"))})
    return out


async def _bing(http, q):
    status, html, _ = await _get(http, "GET", "https://www.bing.com/search", params={"q": q, "setlang": "en"})
    if status != 200:
        return []
    out = []
    for li in _soup(html).select("li.b_algo"):
        a = li.select_one("h2 a")
        if not a:
            continue
        href = a.get("href", "")
        if "bing.com/ck/a" in href:
            u = urllib.parse.parse_qs(urllib.parse.urlparse(href).query).get("u", [""])[0]
            if u.startswith("a1"):
                href = base64.urlsafe_b64decode(u[2:] + "=" * (-len(u[2:]) % 4)).decode("utf-8", "replace")
        out.append({"title": _text(a), "url": href, "snippet": _text(li.select_one(".b_caption p"))})
    return out


STOP = set("""the a an of to in on for and or is are was were what who whom which when where why how do does did
    can could should would will i me my you your it its this that these those with from by at as be about tell
    please find out look up search""".split())


def relevant(results: list, q: str) -> list:
    """The results that mention the question's words: engines sometimes answer a different question."""
    words = [w for w in re.findall(r"[a-z0-9]+", q.lower()) if w not in STOP and len(w) > 2]
    if not words:
        return results
    need = len(words) if len(words) <= 2 else -(-len(words) * 3 // 5)  # all of two words; three of four
    return [r for r in results if sum(w in (r["title"] + " " + r["snippet"]).lower() for w in words) >= need]


# ---- Feeds and Wikipedia: made for programs to read, so they don't turn Maya away -------------------

def _xml(body: str):
    import warnings
    from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
    warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
    return BeautifulSoup(body, "xml")


async def _news_feed(http, url, params):
    status, body, _ = await _get(http, "GET", url, wait=5, params=params)
    if status != 200:
        return []
    out = []
    for item in _xml(body).find_all("item")[:8]:
        title, link = _text(item.find("title")), _text(item.find("link"))
        about = re.sub(r"\s+", " ", _soup(item.find("description").get_text() if item.find("description") else "")
                       .get_text(" ")).strip()
        when = _text(item.find("pubDate"))
        try:
            from email.utils import parsedate_to_datetime
            stamp = parsedate_to_datetime(when).timestamp()
        except Exception:
            stamp = 0
        snippet = (f"({when[:16]}) " if when else "") + (about if about and about not in title else "")
        out.append({"title": title, "url": link, "snippet": snippet.strip() or title, "stamp": stamp})
    return out


async def _bing_news(http, q):
    return await _news_feed(http, "https://www.bing.com/news/search", {"q": q, "format": "rss"})


async def _google_news(http, q):
    return await _news_feed(http, "https://news.google.com/rss/search", {"q": q, "hl": "en-IN", "gl": "IN", "ceid": "IN:en"})


async def _wikipedia(http, q):
    words = " ".join(w for w in re.findall(r"[A-Za-z0-9]+", q) if w.lower() not in STOP) or q
    status, body, _ = await _get(http, "GET", "https://en.wikipedia.org/w/rest.php/v1/search/page", wait=5,
                                 params={"q": words, "limit": 3})
    if status != 200:
        return []
    import json
    out = []
    for page in json.loads(body).get("pages", [])[:2]:
        key = page.get("key", "")
        try:
            st, summary, _ = await _get(http, "GET", "https://en.wikipedia.org/api/rest_v1/page/summary/" +
                                        urllib.parse.quote(key), wait=5)
            extract = json.loads(summary).get("extract", "") if st == 200 else ""
        except Exception:
            extract = ""
        out.append({"title": page.get("title", key), "url": "https://en.wikipedia.org/wiki/" + key,
                    "snippet": extract[:500] or re.sub(r"<[^>]+>", "", page.get("excerpt", ""))})
    return out


# ---- Searching, from the first choice to the last resort --------------------------------------------

_cache = {}  # query -> (when, results): the same question twice in 20 minutes doesn't search twice
_resting = {}  # engine -> until when it is skipped, after it turned Maya away


def _rest(name: str, minutes: float = 10):
    _resting[name] = time.time() + minutes * 60
    print(f"Skipping {name} for {minutes:.0f} minutes", flush=True)


async def _try(engine, http, q) -> list:
    name = engine.__name__[1:]
    if _resting.get(name, 0) > time.time():
        return []
    try:
        found = [r for r in await engine(http, q) if r["url"].startswith("http") and (r["snippet"] or r["title"])]
    except Exception as exc:
        print(f"Search with {name} failed: {exc!r}", flush=True)
        found = None
    if not found:  # refused, broken or empty: give it a rest rather than waiting on it again
        _rest(name, 10 if found is None or engine in (_yahoo, _duckduckgo) else 2)
        return []
    return found


async def search(http, q: str) -> list:
    """[{"title", "url", "snippet"}] about the question, or [] if every source failed."""
    key = re.sub(r"\W+", " ", q.lower()).strip()
    if key in _cache and time.time() - _cache[key][0] < 1200:
        return _cache[key][1]
    found = []
    for engine in (_yahoo, _duckduckgo, _bing):
        found = relevant(await _try(engine, http, q), q)
        if len(found) >= 2:
            print(f"Searched {engine.__name__[1:]}: {len(found)} results", flush=True)
            break
    else:  # the search engines turned Maya away: ask news feeds and Wikipedia, all at once
        groups = await asyncio.gather(*(_try(e, http, q) for e in (_bing_news, _google_news, _wikipedia)))
        found, seen = [], set()
        for r in (r for g in zip(*[g + [None] * (8 - len(g)) for g in groups]) for r in g if r):  # take turns
            if r["title"] not in seen:
                seen.add(r["title"])
                found.append(r)
        found = relevant(found, q)
        if re.search(r"\b(?:latest|news|recent|recently|today|yesterday|tonight|now|current|this week|score|won)\b", q.lower()):
            found.sort(key=lambda r: -r.get("stamp", 0))  # news: newest first
        else:
            found.sort(key=lambda r: "wikipedia.org" not in r["url"])  # facts: the encyclopedia first
        print(f"Searched feeds and Wikipedia: {len(found)} results", flush=True)
    if found:
        _cache[key] = (time.time(), found[:8])
    return found[:8]


def page_text(html: str, limit: int = 2500) -> str:
    """The readable sentences of a page: paragraphs, list items, table cells. Menus and scripts are dropped."""
    soup = _soup(html)
    for tag in soup(["script", "style", "nav", "header", "footer", "aside", "form", "noscript", "svg", "button"]):
        tag.decompose()
    seen, parts = set(), []
    for node in soup.find_all(["p", "li", "h1", "h2", "h3", "td"]):
        t = _text(node)
        if len(t.split()) >= 5 and t not in seen:
            seen.add(t)
            parts.append(t)
    text = "\n".join(parts)
    return "" if BLOCKED.search(text[:600]) else text[:limit]


async def read(http, url: str) -> str:
    try:
        status, html, kind = await _get(http, "GET", url)
        return page_text(html) if status == 200 and "html" in kind else ""
    except Exception:
        return ""


async def look_up(http, q: str, pages: int = 2) -> tuple:
    """(results, page texts): search, then read the top pages at the same time, for at most 5 seconds."""
    results = await search(http, q)
    tasks = [asyncio.ensure_future(read(http, r["url"])) for r in results[:pages]]
    if tasks:
        await asyncio.wait(tasks, timeout=5)
    texts = [t.result() if t.done() and not t.cancelled() else "" for t in tasks]
    for t in tasks:
        t.cancel()
    return results, texts


def sources_text(results: list, texts: list, limit: int = 1100) -> str:
    """What the model reads: the top results' titles and snippets, and a little of the best page. Kept short:
    the local model reads about 85 words' worth a second, so every 300 characters is another second of waiting."""
    out = []
    for i, r in enumerate(results[:4], 1):
        site = urllib.parse.urlparse(r["url"]).netloc.removeprefix("www.")
        out.append(f"[{i}] {r['title'][:90]} ({site}): {r['snippet'][:220]}")
    page = next((t for t in texts if t), "")
    if page:
        out.append("From the top page: " + page[:400])
    return "\n".join(out)[:limit]


def sites(results: list, n: int = 3) -> list:
    names = []
    for r in results:
        site = urllib.parse.urlparse(r["url"]).netloc.removeprefix("www.")
        if site and site not in names:
            names.append(site)
    return names[:n]


# ---- Weather ---------------------------------------------------------------------------------

async def weather(http, place: str = "") -> dict:
    """wttr.in's forecast. With no place, it guesses where you are from your internet address."""
    url = "https://wttr.in/" + urllib.parse.quote(place or "") + "?format=j1"
    status, body, _ = await _get(http, "GET", url)
    if status != 200:
        raise RuntimeError(f"wttr.in said {status}")
    import json
    return json.loads(body)


def weather_words(data: dict, place: str, day: int = 0, asked: str = "") -> tuple:
    """(sentences to say, text to show) for today (0) or tomorrow (1)."""
    area = place.title() if place else ""
    if not area:
        try:
            area = data["nearest_area"][0]["areaName"][0]["value"]
        except (KeyError, IndexError):
            area = "your area"
    days = data.get("weather", [])
    d = days[min(day, len(days) - 1)] if days else None
    rain = max((int(h.get("chanceofrain", 0)) for h in d["hourly"]), default=0) if d else 0
    midday = d["hourly"][len(d["hourly"]) // 2]["weatherDesc"][0]["value"].strip().lower() if d else ""
    high, low = (d["maxtempC"], d["mintempC"]) if d else ("", "")
    if rain >= 60:
        wet = f"rain is likely, about {rain} percent"
    elif rain >= 30:
        wet = f"there's a {rain} percent chance of rain"
    else:
        wet = "rain is unlikely"
    umbrella = re.search(r"\bumbrella\b", asked)
    if day == 0:
        now = data["current_condition"][0]
        feel = now["weatherDesc"][0]["value"].strip().lower()
        said = [f"Right now in {area} it's {now['temp_C']} degrees, with {feel}.",
                f"Today goes up to {high} and down to {low}, and {wet}."]
        shown = f"{area}: {now['temp_C']}°C, {feel}\nToday {low}–{high}°C, rain {rain}%"
    else:
        said = [f"Tomorrow in {area}: {midday}, between {low} and {high} degrees, and {wet}."]
        shown = f"{area}, tomorrow: {midday}\n{low}–{high}°C, rain {rain}%"
    if umbrella:
        said.insert(0, "Yes, take an umbrella." if rain >= 40 else "You probably won't need an umbrella.")
    return said, shown
