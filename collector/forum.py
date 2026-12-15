"""Forum Portalu Analiz (portalanaliz.pl/forum, phpBB) – nowe wpisy w wątkach spółek z portfela i obserwowanych.

Zasady (uzgodnione z Szymonem 30.11.2026):
- Odczyt na prywatny, niekomercyjny użytek abonenta – jego sesją (sekret PA_COOKIE, nigdy w plikach ani logach).
  Regulamin PA pozwala na korzystanie niekomercyjne po zalogowaniu; robots.txt: Allow: / (blokuje tylko RSS i boty
  trenujące AI – tu nic nie trenujemy).
- TREŚCI WPISÓW TRAFIAJĄ WYŁĄCZNIE DO PRYWATNEGO repozytorium lonelywerewolf/dziennik-forum (katalog FORUM_DIR).
  W publicznym repozytorium zbieracza zapisujemy tylko liczniki (status), bez treści.
- Łagodne tempo: najwyżej raz na godzinę (7–23), listy działów (spółki GPW i zagraniczne, portfele/transakcje, edukacja)
  + tylko wątki śledzonych spółek (portfel, obserwowane, kandydaci) i maks. 6 wątków ogólnych z nową aktywnością,
  pauza między żądaniami. Odmowa 403/429 albo strona zabezpieczająca → zatrzymanie i zgłoszenie, bez obchodzenia.
- Wygasła sesja → jedno powiadomienie Telegram „sesja PA wygasła” i przerwa do czasu nowego PA_COOKIE.
"""
import datetime as dt, hashlib, html, json, os, re, time, urllib.request, urllib.error
from collect import jload, jsave, NOW, WAW, match_ticker, text, COMP, EXTRA_COMP

KNOWN = {c["ticker"].upper() for c in COMP + EXTRA_COMP}


def topic_ticker(title):
    """Wątki spółek mają tytuł „(TICKER) NAZWA” (GPW) albo „[TICKER.US] NAZWA” (zagranica). Ticker z nawiasu decyduje:
    znany → ta spółka, nieznany → wątek innej spółki (bez zgadywania po nazwie, np. „[IGG.UK] … brytyjski XTB”)."""
    m = re.match(r"\s*[\(\[]([A-Z0-9]{1,6})(?:\.[A-Z]{2,3})?[\)\]]", title or "")
    if m:
        return m.group(1).upper() if m.group(1).upper() in KNOWN else None
    return match_ticker(title)

BASE = "https://portalanaliz.pl/forum/"
SECTIONS = [3, 26]             # 3 = SPÓŁKI NOTOWANE NA GPW, 26 = SPÓŁKI Z GIEŁD ZAGRANICZNYCH (wątki spółek)
GENERAL = {7: "_PORTFELE", 2: "_EDUKACJA"}   # działy ogólne z analizami: 7 = O NAS, NASZE PORTFELE I TRANSAKCJE; 2 = EDUKACJA
# wątki ogólne w działach spółek śledzone na stałe (pomysły, makro): id wątku → znacznik
PINNED = {"3": "_POMYSLY", "216": "_KACIK", "208": "_MAKRO", "791": "_MAKRO"}
GENERAL_MAX_TOPICS = 6         # na przebieg: tylko wątki z nową aktywnością, łagodnie
LIST_PAGES = 2                 # co godzinę: 2 pierwsze strony działu (wątki z nową aktywnością są na górze)
FULL_LIST_EVERY_H = 24         # pełna lista działu raz na dobę (mapa wątek → spółka)
MIN_GAP_MIN = 55
PAUSE = 2.0

COOKIE = os.environ.get("PA_COOKIE", "").strip()
FDIR = os.environ.get("FORUM_DIR", "").strip()
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


class Stop(Exception):
    pass


def P(*a):
    return os.path.join(FDIR, *a)


# Słoik ciasteczek: phpBB przy logowaniu „zapamiętaj mnie” wymienia klucz (…_k) i sesję (…_sid) przy użyciu,
# więc trzeba wysyłać ZAWSZE najnowsze wartości z nagłówków Set-Cookie i pamiętać je między przebiegami
# (plik .session.json w PRYWATNYM repozytorium; zmiana sekretu PA_COOKIE = nowy start słoika).
JAR = {}


def _seed():
    out = {}
    for part in COOKIE.split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            out[k.strip()] = v.strip()
    return out


def jar_load():
    global JAR
    seed_hash = hashlib.sha256(COOKIE.encode()).hexdigest()[:16]
    saved = jload(P(".session.json"), {})
    JAR = saved.get("cookies") if saved.get("seed") == seed_hash and saved.get("cookies") else _seed()
    return seed_hash


def jar_save(seed_hash):
    jsave(P(".session.json"), {"seed": seed_hash, "cookies": JAR, "saved": NOW.isoformat(timespec="minutes"),
                               "uwaga": "dane sesji – nie kopiować, nie publikować"})


def _absorb(headers):
    for sc in headers.get_all("Set-Cookie") or []:
        nv = sc.split(";", 1)[0]
        if "=" in nv:
            k, v = nv.split("=", 1)
            k, v = k.strip(), v.strip()
            if v in ("", "deleted"):
                continue          # nie kasujemy sesji na podstawie pojedynczej odpowiedzi
            JAR[k] = v


def fetch(url):
    cookie = "; ".join(f"{k}={v}" for k, v in JAR.items())
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Cookie": cookie, "Accept-Language": "pl,en;q=0.8",
                                               "Accept": "text/html,application/xhtml+xml"})
    try:
        r = urllib.request.urlopen(req, timeout=40)
        _absorb(r.headers)
        b = r.read()
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 429, 503):
            raise Stop(f"HTTP {e.code} – wstrzymuję odczyt forum")
        raise
    time.sleep(PAUSE)
    s = b.decode("utf-8", "replace")
    if re.search(r"cf-challenge|challenge-platform|Just a moment\.\.\.|captcha", s[:20000], re.I):
        raise Stop("strona zabezpieczająca (challenge) – wstrzymuję, bez obchodzenia")
    return s


def fetch_bytes(url, limit=6_000_000):
    hdr = {"User-Agent": UA, "Accept": "image/*,application/pdf,*/*"}
    if url.startswith(BASE):
        hdr["Cookie"] = "; ".join(f"{k}={v}" for k, v in JAR.items())
    r = urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=60)
    if url.startswith(BASE):
        _absorb(r.headers)
    ctype = r.headers.get("Content-Type", "")
    b = r.read(limit + 1)
    time.sleep(PAUSE)
    if len(b) > limit:
        raise ValueError("plik za duży")
    return b, ctype


EXT = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp", "application/pdf": "pdf"}


def save_media(p, ticker, max_items=8):
    """Obrazki (wykresy, tabele, wyliczenia) i załączniki z wpisu → img/{TICKER}/{id}_{n}.{ext} w prywatnym repozytorium.
    PDF – dodatkowo tekst (pypdf) w pliku .txt obok."""
    saved = []
    for n, m in enumerate((p.get("images") or []) + (p.get("files") or [])):
        if n >= max_items:
            break
        try:
            b, ctype = fetch_bytes(m["src"])
            ext = EXT.get(ctype.split(";")[0].strip()) or (re.search(r"\.(png|jpe?g|gif|webp|pdf|xlsx?|csv|docx?)$", (m.get("alt") or m.get("name") or ""), re.I) or [None, "bin"])[1].lower()
            path = P("img", ticker, f"{p['id']}_{n}.{ext}")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "wb").write(b)
            rec = {"file": os.path.relpath(path, FDIR), "alt": m.get("alt") or m.get("name") or "", "bytes": len(b)}
            if ext == "pdf":
                try:
                    import io
                    from pypdf import PdfReader
                    t = "\n".join((pg.extract_text() or "") for pg in PdfReader(io.BytesIO(b)).pages[:15])
                    open(path[:-4] + ".txt", "w", encoding="utf-8").write(t)
                    rec["text"] = os.path.relpath(path[:-4] + ".txt", FDIR)
                except Exception:
                    pass
            saved.append(rec)
        except Stop:
            raise
        except Exception as e:
            saved.append({"error": repr(e)[:120], "src": m["src"][-60:]})
    return saved


def logged_in(s):
    return bool(re.search(r"mode=logout", s))


def parse_topics(s):
    """Wątki z listy działu: id, tytuł, liczba odpowiedzi, czas ostatniego wpisu (jeśli jest)."""
    out = []
    rows = re.split(r'<li class="row', s)
    for r in rows[1:]:
        m = re.search(r'href="\./viewtopic\.php\?(?:[^"]*?&amp;)?t=(\d+)[^"]*"[^>]*class="topictitle"[^>]*>(.*?)</a>', r, re.S) \
            or re.search(r'class="topictitle"[^>]*href="\./viewtopic\.php\?(?:[^"]*?&amp;)?t=(\d+)[^"]*"[^>]*>(.*?)</a>', r, re.S)
        if not m:
            continue
        tid, title = m.group(1), html.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
        rep = re.search(r'class="posts"[^>]*>\s*([\d\s]+)', r)
        last = re.findall(r'<time datetime="([^"]+)"', r)
        out.append({"t": tid, "title": title, "replies": int(re.sub(r"\D", "", rep.group(1)) or 0) if rep else None,
                    "last": last[-1] if last else None})
    return out


def parse_posts(s):
    posts = []
    for m in re.finditer(r'<div id="p(\d+)" class="post[^"]*">(.*?)(?=<div id="p\d+" class="post|<div class="action-bar bar-bottom|$)', s, re.S):
        pid, blk = m.group(1), m.group(2)
        au = re.search(r'class="username(?:-coloured)?"[^>]*>(.*?)</a>', blk, re.S) or re.search(r'<strong>(?:<a[^>]*>)?([^<]+)', blk)
        tm = re.search(r'<time datetime="([^"]+)"', blk)
        ct = re.search(r'<div class="content">(.*?)</div>\s*(?:<div id="sig|<div class="signature|<div class="notice|<dl class="attachbox|$|<div class="back2top)', blk, re.S) \
            or re.search(r'<div class="content">(.*)', blk, re.S)
        body = ct.group(1) if ct else ""
        body = re.sub(r"<blockquote.*?</blockquote>", " [cytat] ", body, flags=re.S)
        body = re.sub(r"<br\s*/?>", "\n", body)
        txt = html.unescape(re.sub(r"<[^>]+>", " ", body))
        txt = re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n", txt)).strip()
        imgs, files = [], []
        for im in re.finditer(r'<img[^>]*class="postimage"[^>]*>', blk):
            tag = im.group(0)
            src = re.search(r'src="([^"]+)"', tag)
            alt = re.search(r'alt="([^"]*)"', tag)
            if src and "smilies" not in src.group(1):
                u = html.unescape(src.group(1))
                imgs.append({"src": BASE + u[2:] if u.startswith("./") else u, "alt": html.unescape(alt.group(1)) if alt else ""})
        for a in re.finditer(r'<a[^>]+href="(\./download/file\.php\?id=\d+[^"]*)"[^>]*>([^<]+)</a>', blk):
            name = html.unescape(a.group(2)).strip()
            if re.search(r"\.(pdf|xlsx?|csv|docx?)$", name, re.I):
                files.append({"src": BASE + html.unescape(a.group(1))[2:], "name": name})
        posts.append({"images": imgs, "files": files, "id": int(pid), "author": html.unescape(re.sub(r"<[^>]+>", "", au.group(1))).strip() if au else None,
                      "time": tm.group(1) if tm else None, "text": txt[:20000]})
    return posts


def forum():
    st = {"ok": False}
    if not COOKIE or not FDIR or not os.path.isdir(FDIR):
        st.update(ok=True, skipped="brak PA_COOKIE lub prywatnego repozytorium (FORUM_DIR)")
        return st
    state = jload(P("state.json"), {"topics": {}, "lastRun": None, "lastFull": None, "expired": False})
    force = os.environ.get("FORUM_FORCE") == "1"     # ręczny test – bez limitu godzin i odstępu
    h = NOW.astimezone(WAW).hour
    if not force and (h < 7 or h >= 23):
        st.update(ok=True, skipped="poza godzinami 7–23")
        return st
    if state.get("lastRun") and not force:
        if (NOW - dt.datetime.fromisoformat(state["lastRun"])).total_seconds() < MIN_GAP_MIN * 60:
            st.update(ok=True, skipped="ostatni odczyt < 1 h temu")
            return st
    state["lastRun"] = NOW.isoformat(timespec="minutes")
    seed_hash = jar_load()
    if state.get("expired") and state.get("expiredSeed") == seed_hash:
        jsave(P("state.json"), state)
        st.update(ok=True, skipped="sesja wygasła – czekam na nowy PA_COOKIE")
        return st
    lf = state.setdefault("lastFullSec", {})
    if state.get("lastFull") and "3" not in lf:
        lf["3"] = state["lastFull"]
    # wątki zapamiętane bez spółki – ponowne dopasowanie (np. po dodaniu obserwowanych/kandydatów), bez dodatkowych żądań
    for rec in state["topics"].values():
        if rec.get("ticker") and re.match(r"\s*[\(\[]", rec.get("title") or "") and topic_ticker(rec.get("title")) != rec["ticker"]:
            rec["ticker"] = topic_ticker(rec.get("title"))     # poprawka błędnego dopasowania
        if not rec.get("ticker"):
            tk = topic_ticker(rec.get("title"))
            if tk:
                rec.update(ticker=tk, dirty=True)
    for tid, tag in PINNED.items():
        if tid in state["topics"] and state["topics"][tid].get("ticker") != tag:
            state["topics"][tid].update(ticker=tag, dirty=True)
    new_posts, seen_topics, pages = [], 0, 0
    try:
        for f in SECTIONS:
            full = not lf.get(str(f)) or (NOW - dt.datetime.fromisoformat(lf[str(f)])).total_seconds() > FULL_LIST_EVERY_H * 3600
            start, last_first = 0, None
            while True:
                s = fetch(f"{BASE}viewforum.php?f={f}" + (f"&start={start}" if start else ""))
                pages += 1
                if not logged_in(s):
                    if not state.get("expired"):
                        st["notify_expired"] = True
                    state["expired"], state["expiredSeed"] = True, seed_hash
                    raise Stop("sesja PA wygasła (brak zalogowania) – potrzebny nowy PA_COOKIE")
                state["expired"] = False
                if pages == 1 and not os.path.exists(P("_debug", "viewforum.html")):
                    os.makedirs(P("_debug"), exist_ok=True)
                    open(P("_debug", "viewforum.html"), "w", encoding="utf-8").write(s)
                tops = parse_topics(s)
                if not tops or (last_first and tops[0]["t"] == last_first):
                    break
                last_first = tops[0]["t"]
                for tp in tops:
                    seen_topics += 1
                    old = state["topics"].get(tp["t"], {})
                    tk = PINNED.get(str(tp["t"])) or old.get("ticker") or topic_ticker(tp["title"])
                    rec = {**old, "title": tp["title"], "ticker": tk, "replies": tp["replies"], "last": tp["last"]}
                    changed = (tp["last"] and tp["last"] != old.get("last")) or (tp["replies"] is not None and tp["replies"] != old.get("replies"))
                    rec["dirty"] = bool(tk) and (changed or not old.get("lastPost") or old.get("dirty", False))
                    state["topics"][tp["t"]] = rec
                start += len(tops)
                if not full and start >= LIST_PAGES * len(tops):
                    break
                if start > 3000:
                    break
            if full:
                lf[str(f)] = NOW.isoformat(timespec="minutes")
                state["lastFull"] = lf[str(f)]
        # wątki śledzonych spółek z nową aktywnością: najnowsze wpisy (sd=d → od najnowszego)
        for tid, rec in state["topics"].items():
            if not rec.get("dirty"):
                continue
            s = fetch(f"{BASE}viewtopic.php?t={tid}&sd=d")
            if not os.path.exists(P("_debug", "viewtopic.html")):
                open(P("_debug", "viewtopic.html"), "w", encoding="utf-8").write(s)
            posts = parse_posts(s)
            first_time = not rec.get("lastPost")
            fresh = [p for p in posts if p["id"] > (rec.get("lastPost") or 0)]
            if fresh:
                rec["lastPost"] = max(p["id"] for p in fresh)
                for p in fresh:
                    recent_enough = (p.get("time") or "") >= (NOW - dt.timedelta(days=7)).isoformat()[:10]
                    if (p.get("images") or p.get("files")) and (not first_time or recent_enough):
                        p["media"] = save_media(p, rec["ticker"])
                    p.pop("images", None); p.pop("files", None)
                    pinned = rec["ticker"].startswith("_")
                    if pinned:
                        p["mentions"] = sorted({t for t in (match_ticker(seg) for seg in re.split(r"[.\n]", p["text"])) if t})
                    fresh_2d = (p.get("time") or "") >= (NOW - dt.timedelta(days=2)).isoformat()[:10]
                    p.update(ticker=rec["ticker"], topic=tid, topicTitle=rec["title"],
                             url=f"{BASE}viewtopic.php?p={p['id']}#p{p['id']}", baseline=first_time and not (pinned and fresh_2d),
                             fetchedAt=NOW.isoformat(timespec="minutes"))
                    new_posts.append(p)
            rec["dirty"] = False
        # działy ogólne (portfele i transakcje autorów, edukacja): 1. strona, wątki z nową aktywnością, najnowsze wpisy
        gen = state.setdefault("general", {})
        done = 0
        for f, tag in GENERAL.items():
            s = fetch(f"{BASE}viewforum.php?f={f}")
            pages += 1
            for tp in parse_topics(s):
                old = gen.get(tp["t"], {})
                rec = {**old, "title": tp["title"], "section": f, "replies": tp["replies"], "last": tp["last"]}
                gen[tp["t"]] = rec
                changed = (tp["last"] and tp["last"] != old.get("last")) or (tp["replies"] is not None and tp["replies"] != old.get("replies"))
                if not changed or done >= GENERAL_MAX_TOPICS:
                    continue
                done += 1
                posts = parse_posts(fetch(f"{BASE}viewtopic.php?t={tp['t']}&sd=d"))
                first_time = not old.get("lastPost")
                fresh = [p for p in posts if p["id"] > (old.get("lastPost") or 0)]
                if fresh:
                    rec["lastPost"] = max(p["id"] for p in fresh)
                for p in fresh:
                    recent_enough = (p.get("time") or "") >= (NOW - dt.timedelta(days=7)).isoformat()[:10]
                    if first_time and not recent_enough:
                        continue
                    if p.get("images") or p.get("files"):
                        p["media"] = save_media(p, tag)
                    p.pop("images", None); p.pop("files", None)
                    ments = sorted({t for t in (match_ticker(seg) for seg in re.split(r"[.\n]", p["text"])) if t})
                    p.update(ticker=tag, mentions=ments, topic=tp["t"], topicTitle=tp["title"], section=f,
                             url=f"{BASE}viewtopic.php?p={p['id']}#p{p['id']}", baseline=first_time and not recent_enough,
                             fetchedAt=NOW.isoformat(timespec="minutes"))
                    new_posts.append(p)
        # jednorazowo: obrazki z zastanych wpisów z ostatnich 7 dni (pierwszy odczyt był bez obrazków)
        if not state.get("mediaV"):
            midx = jload(P("media.json"), {})
            for tid, rec in state["topics"].items():
                if not rec.get("ticker"):
                    continue
                for p in parse_posts(fetch(f"{BASE}viewtopic.php?t={tid}&sd=d")):
                    if (p.get("images") or p.get("files")) and (p.get("time") or "") >= (NOW - dt.timedelta(days=7)).isoformat()[:10] and str(p["id"]) not in midx:
                        midx[str(p["id"])] = {"ticker": rec["ticker"], "author": p["author"], "time": p["time"],
                                              "url": f"{BASE}viewtopic.php?p={p['id']}#p{p['id']}", "media": save_media(p, rec["ticker"])}
            jsave(P("media.json"), midx)
            state["mediaV"] = 1
        st["ok"] = True
    except Stop as e:
        st["stopped"] = str(e)
    except Exception as e:
        st["error"] = repr(e)[:200]
    # zapis (prywatne repozytorium)
    for p in new_posts:
        day = (p["time"] or NOW.isoformat())[:10]
        path = P("posts", p["ticker"], f"{day}.jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(p, ensure_ascii=False) + "\n")
    recent = [p for p in new_posts if not p["baseline"]]
    if any(p.get("media") for p in new_posts):
        midx = jload(P("media.json"), {})
        for p in new_posts:
            if p.get("media"):
                midx[str(p["id"])] = {"ticker": p["ticker"], "author": p["author"], "time": p["time"], "url": p["url"], "media": p["media"]}
        jsave(P("media.json"), midx)
    inbox = jload(P("inbox.json"), {"items": []})
    inbox["items"] = (inbox["items"] + [{k: p[k] for k in ("id", "ticker", "author", "time", "url", "topicTitle")} | {"chars": len(p["text"]), "media": len(p.get("media") or []), "mentions": p.get("mentions") or []}
                                         for p in recent])[-500:]
    inbox["updated"] = NOW.isoformat(timespec="minutes")
    jsave(P("inbox.json"), inbox)
    jsave(P("state.json"), state)
    try:
        _radar(state)
    except Exception as e:
        st["radarError"] = repr(e)[:120]
    jar_save(seed_hash)
    # do publicznego statusu tylko liczniki; do Telegrama krótki skrót (prywatny kanał Szymona)
    st.update(pages=pages, topics=seen_topics, tracked=sum(1 for r in state["topics"].values() if r.get("ticker")),
              new=len(recent), baseline=len(new_posts) - len(recent))
    st["_telegram"] = _tg_digest(recent, st)
    return st


def _radar(state):
    """Radar PA (prywatne repo): dzienne migawki liczby odpowiedzi we wszystkich wątkach spółek → gdzie dyskusja rośnie najszybciej (7 dni). Bez dodatkowych zapytań."""
    r = jload(P("radar.json"), {"snap": {}})
    today = NOW.date().isoformat()
    r["snap"][today] = {tid: rec.get("replies") or 0 for tid, rec in state["topics"].items()}
    r["snap"] = {d: r["snap"][d] for d in sorted(r["snap"])[-15:]}
    week_ago = (NOW.date() - dt.timedelta(days=7)).isoformat()
    olds = [d for d in sorted(r["snap"]) if d <= week_ago] or sorted(r["snap"])
    base_date = olds[-1] if olds[-1] <= week_ago else olds[0]
    base = r["snap"][base_date]
    rows = []
    for tid, rec in state["topics"].items():
        if (rec.get("ticker") or "").startswith("_"):
            continue
        delta = (rec.get("replies") or 0) - base.get(tid, 0 if base_date != today else rec.get("replies") or 0)
        if delta > 0:
            rows.append({"t": tid, "title": rec.get("title"), "ticker": rec.get("ticker") or topic_ticker(rec.get("title") or ""),
                         "tracked": bool(rec.get("ticker")), "delta": delta, "replies": rec.get("replies"), "last": rec.get("last"),
                         "url": f"{BASE}viewtopic.php?t={tid}&sd=d"})
    rows.sort(key=lambda x: -x["delta"])
    r.update(top=rows[:20], baseDate=base_date, updated=NOW.isoformat(timespec="minutes"))
    jsave(P("radar.json"), r)


def _tg_digest(posts, st):
    msgs = []
    if st.get("notify_expired"):
        msgs.append("⚠️ <b>Portal Analiz: sesja wygasła</b>\nZaloguj się na portalanaliz.pl (z „Zapamiętaj mnie”), skopiuj ciasteczko (F12 → Network → Request Headers → cookie) i zaktualizuj sekret PA_COOKIE w repozytorium dziennik-dane.")
    by = {}
    for p in posts:
        if p["ticker"].startswith("_") and len(p["text"]) < 600 and not p.get("media"):
            continue          # działy ogólne: na Telegram tylko dłuższe wpisy lub z grafikami
        by.setdefault(p["ticker"], []).append(p)
    for tk, ps in by.items():
        best = max(ps, key=lambda p: len(p["text"]))
        ex = html.escape(best["text"][:280])
        msgs.append(f"💬 <b>{tk}</b> · forum PA: {len(ps)} nowe wpisy ({html.escape(', '.join(sorted({p['author'] or '?' for p in ps})))})\n"
                    f"Najdłuższy ({html.escape(best['author'] or '?')}): {ex}…\n{best['url']}")
    return msgs
