"""Pełne treści komunikatów ESPI/EBI dla spółek z portfela i obserwowanych.

bossa.pl podaje na liście tylko tytuł komunikatu (treść ładuje się dopiero w przeglądarce), więc pozycje w feedzie
miały sam nagłówek, np. „Powiadomienie o transakcjach w trybie art. 19 MAR” – bez informacji, kto, co i za ile.
Ten moduł bierze ostatnie komunikaty z publicznej listy gpw.pl/komunikaty, dla śledzonych spółek otwiera stronę
komunikatu (pełna treść + załączniki PDF, np. formularz powiadomienia MAR), zapisuje tekst w data/espi/{dzień}/{id}.txt
i dopina go do pozycji w feedzie (pole espi). Raporty, panel i Telegram dostają dzięki temu treść, nie tylko tytuł.

Zwykłe pobieranie stron publicznych przez collect.get (z wstrzymaniem hosta po odmowie 403/429) – bez obchodzenia zabezpieczeń.
"""
import datetime as dt, io, os, re, time, urllib.parse
from collect import get, opener, jload, jsave, text, NOW, D, ROOT, WAW, match_ticker, feed_day

BASE = "https://www.gpw.pl"
SEEN = D("espi", "_seen.json")
MAX_DETAILS = 25          # limit otwieranych komunikatów na przebieg


def _dt(s):
    m = re.search(r"(\d\d)-(\d\d)-(\d{4})\s+(\d\d):(\d\d)(?::(\d\d))?", s or "")
    if not m:
        return None
    d, mo, y, h, mi, se = m.groups()
    return dt.datetime(int(y), int(mo), int(d), int(h), int(mi), int(se or 0), tzinfo=WAW)


def _section(t, start, ends):
    i = t.find(start)
    if i < 0:
        return ""
    t = t[i + len(start):]
    cut = min([j for j in (t.find(e) for e in ends) if j > 0] or [len(t)])
    return t[:cut].strip()


def _pdf_text(url):
    try:
        from pypdf import PdfReader
    except ImportError:
        return ""
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/pdf,*/*"})
    b = opener.open(req, timeout=60).read()
    pdf = PdfReader(io.BytesIO(b))
    return "\n".join((p.extract_text() or "") for p in pdf.pages[:4])


MAR_FIELDS = [("rodzaj", r"Rodzaj transakcji\s*[:\-]?\s*(.{3,120}?)(?:\s{2,}|\n|Cena|d\))"),
              ("cena", r"Cena\(?-?y?\)?\s*(?:i\s*wolumen\(?-?y?\)?)?\s*[:\-]?\s*(.{3,160}?)(?:\n|Informacje zbiorcze|d\))"),
              ("data", r"Data transakcji\s*[:\-]?\s*(.{6,60}?)(?:\n|f\)|Miejsce)"),
              ("kto", r"(?:Imię i nazwisko|Nazwa/nazwisko|Nazwisko)\s*[:\-]?\s*(.{3,80}?)(?:\n|2\.|Powód)"),
              ("stanowisko", r"Stanowisko\s*/?\s*status\s*[:\-]?\s*(.{3,100}?)(?:\n|b\))")]


def mar_summary(t):
    """Najważniejsze pola formularza art. 19 MAR (kto, stanowisko, rodzaj, cena i wolumen, data) – jeśli są w tekście."""
    out = {}
    flat = re.sub(r"[ \t]+", " ", t)
    for k, rx in MAR_FIELDS:
        m = re.search(rx, flat, re.I | re.S)
        if m:
            out[k] = re.sub(r"\s+", " ", m.group(1)).strip(" .;:")[:160]
    side = None
    blob = (out.get("rodzaj") or "") + " " + flat[:4000]
    if re.search(r"\bnabyci|\bkupn|\bzakup", out.get("rodzaj", ""), re.I):
        side = "kupno"
    elif re.search(r"\bzbyci|\bsprzeda", out.get("rodzaj", ""), re.I):
        side = "sprzedaż"
    elif re.search(r"\bnabyci|\bkupn", blob, re.I) and not re.search(r"\bzbyci|\bsprzeda", blob, re.I):
        side = "kupno"
    elif re.search(r"\bzbyci|\bsprzeda", blob, re.I) and not re.search(r"\bnabyci|\bkupn", blob, re.I):
        side = "sprzedaż"
    if side:
        out["strona"] = side
    return out


def espi_text():
    st = {"list": 0, "tracked": 0, "fetched": 0, "linked": 0, "errors": []}
    seen = jload(SEEN, {"ids": {}})
    s = get(f"{BASE}/komunikaty?_={int(time.time())}")
    # wpisy listy: odcinek HTML wokół linku do komunikatu
    entries = []
    ms = list(re.finditer(r'href=["\'](?:https?://www\.gpw\.pl)?/?(komunikat\?geru_id=(\d+)[^"\']*)["\']', s))
    if not ms:   # diagnostyka: zapisz fragment strony, żeby dopasować parser
        i = s.find("geru_id")
        jsave(D("espi", "_list_sample.json"), {"at": NOW.isoformat(), "len": len(s), "geru": s.count("geru_id"),
                                                "sample": s[max(0, i - 1500): i + 2500] if i >= 0 else s[:4000]})
    for k, m in enumerate(ms):
        gid = m.group(2)
        if any(e["gid"] == gid for e in entries):
            continue
        # odcinek tylko tego wpisu: od poprzedniego linku do następnego (inny geru_id)
        prev_end = next((ms[j].end() for j in range(k - 1, -1, -1) if ms[j].group(2) != gid), max(0, m.start() - 600))
        nxt = next((ms[j].start() for j in range(k + 1, len(ms)) if ms[j].group(2) != gid), m.end() + 600)
        # najlepiej: element listy (<li>/<tr>/<div class=...item>) otaczający link
        a = max(s.rfind("<li", 0, m.start()), s.rfind("<tr", 0, m.start()))
        b_li, b_tr = s.find("</li>", m.end()), s.find("</tr>", m.end())
        b = min([x for x in (b_li, b_tr) if x > 0] or [-1])
        if a > prev_end - 200 and 0 < b <= max(nxt, m.end()) + 800 and b - a < 4000:
            chunk = text(s[a:b])
        else:
            chunk = text(s[max(prev_end, m.start() - 800): min(nxt, m.end() + 800)])
        entries.append({"gid": gid, "href": "/" + html_unescape(m.group(1)), "chunk": chunk})
    st["list"] = len(entries)
    n = 0
    for e in entries:
        if e["gid"] in seen["ids"]:
            continue
        t = match_ticker(e["chunk"])
        if not t:
            seen["ids"][e["gid"]] = {"skip": e["chunk"][:140]}   # nie dotyczy śledzonych spółek (fragment do kontroli dopasowania)
            continue
        st["tracked"] += 1
        if n >= MAX_DETAILS:
            break
        n += 1
        url = BASE + e["href"]
        try:
            page = get(url)
            body = text(page)
            when = _dt(body) or NOW
            subject = _section(body, "Temat", ["Podstawa prawna", "Treść raportu"])[:300]
            content = _section(body, "Treść raportu", ["MESSAGE", "Załączniki", "PODPISY", "Podpisy"])[:8000]
            atts = []
            atts = _attachments(page)
            att_text = _att_text(atts, st)
            full = f"{subject}\n{url}\n\n{content}{att_text}"
            day = when.date().isoformat()
            path = D("espi", day, f"{e['gid']}.txt")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "w", encoding="utf-8").write(full)
            ticker = match_ticker(subject, content[:500], e["chunk"]) or t
            info = {"url": url, "file": os.path.relpath(path, ROOT), "subject": subject,
                    "excerpt": re.sub(r"\s+", " ", content)[:700]}
            if re.search(r"art\.? ?19|MAR|obowiązki zarządcze|transakcj", subject + " " + content[:600], re.I):
                mar = mar_summary(content + "\n" + att_text)
                if mar:
                    info["mar"] = mar
            seen["ids"][e["gid"]] = {"ticker": ticker, "ts": when.isoformat(), "info": info}
            st["fetched"] += 1
            # dopięcie do pozycji z bossa (ta sama spółka, czas ±3 min; ESPI w bossa ma godzinę bez sekund)
            f = feed_day(day)
            best = None
            for it in f["items"]:
                if it.get("ticker") != ticker or it.get("kind") != "espi" or it.get("espi"):
                    continue
                try:
                    diff = abs((dt.datetime.fromisoformat(it["ts"]) - when).total_seconds())
                except Exception:
                    continue
                if diff <= 180 and (best is None or diff < best[0]):
                    best = (diff, it)
            if best:
                best[1]["espi"] = info
                st["linked"] += 1
            else:   # brak w bossa (jeszcze) – dodaj własną pozycję, żeby treść nie przepadła
                f_id = f"gpw-espi-{e['gid']}"
                seen["ids"][e["gid"]]["own"] = f_id
                if f_id not in f["_ids"]:
                    f["_ids"].add(f_id)
                    f["items"].append({"id": f_id, "date": day, "time": when.strftime("%H:%M"), "ts": when.isoformat(), "src": "gpw", "kind": "espi",
                                       "company": None, "title": subject or "Komunikat ESPI", "ticker": ticker, "url": url, "espi": info})
            time.sleep(1)
        except Exception as ex:
            st["errors"].append(f"{e['gid']}: {ex!r}"[:140])
    # pozycje z bossa, które pojawiły się PO pobraniu treści z gpw.pl – dopnij treść i usuń zastępczą pozycję gpw-espi
    for gid, rec in list(seen["ids"].items()):
        if not rec or rec.get("done") or rec.get("skip"):
            continue
        try:
            when = dt.datetime.fromisoformat(rec["ts"])
        except Exception:
            continue
        f = feed_day(when.date().isoformat())
        for it in f["items"]:
            if it.get("src") == "bossa" and it.get("kind") == "espi" and it.get("ticker") == rec["ticker"] and not it.get("espi"):
                try:
                    if abs((dt.datetime.fromisoformat(it["ts"]) - when).total_seconds()) <= 180:
                        it["espi"] = rec["info"]
                        rec["done"] = True
                        st["linked"] += 1
                        if rec.get("own"):
                            f["items"] = [x for x in f["items"] if x["id"] != rec["own"]]
                        break
                except Exception:
                    pass
        if not rec.get("own"):
            rec["done"] = True      # od razu dopięte do pozycji z bossa
    _retry_attachments(seen, st)
    # porządek: pamiętaj ostatnie 3000 identyfikatorów
    if len(seen["ids"]) > 3000:
        seen["ids"] = dict(list(seen["ids"].items())[-3000:])
    jsave(SEEN, seen)
    st["ok"] = st["list"] > 0
    return st


def _attachments(page):
    """Linki do załączników PDF. GPW podaje je jako /attachment/<plik>.pdf,<znacznik>,<data> – adres NIE kończy się na .pdf."""
    atts = []
    for a in re.finditer(r'href="([^"]*?/attachment/[^"]*?\.pdf[^"]*)"', page, re.I):
        href = urllib.parse.urljoin(BASE, html_unescape(a.group(1)))
        if href not in atts:
            atts.append(href)
    return atts


def _att_text(atts, st):
    out = ""
    for href in atts[:2]:
        try:
            out += "\n\n[Załącznik] " + href + "\n" + _pdf_text(href)[:12000]
        except Exception as ex:
            st["errors"].append(f"PDF {href[-60:]}: {ex!r}"[:160])
    return out


RETRY_DAYS = 5


def _retry_attachments(seen, st):
    """Komunikaty śledzonych spółek z ostatnich dni, w których nie odczytano załącznika (np. formularz MAR) –
    ponowne pobranie strony, odczyt PDF, podsumowanie MAR i podmiana treści w pliku i w feedzie. Maks. 4 na przebieg."""
    n = 0
    st.setdefault("retried", 0)
    for gid, rec in list(seen["ids"].items()):
        if n >= 4:
            break
        if not rec or rec.get("skip") or not rec.get("info") or rec.get("attOk") or rec.get("attTries", 0) >= 3:
            continue
        info = rec["info"]
        try:
            when = dt.datetime.fromisoformat(rec["ts"])
        except Exception:
            continue
        if (NOW - when).days > RETRY_DAYS:
            continue
        path = os.path.join(ROOT, info.get("file", ""))
        old = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
        if "[Załącznik]" in old and len(old.split("[Załącznik]", 1)[1].strip()) > 200:
            rec["attOk"] = True
            continue
        n += 1
        rec["attTries"] = rec.get("attTries", 0) + 1
        try:
            page = get(info["url"])
            atts = _attachments(page)
            if not atts:
                rec["attOk"] = True          # komunikat bez załączników
                continue
            att_text = _att_text(atts, st)
            if len(att_text) < 200:
                continue
            open(path, "w", encoding="utf-8").write(old.split("\n\n[Załącznik]", 1)[0] + att_text)
            if re.search(r"art\.? ?19|MAR|transakcj", info.get("subject", ""), re.I):
                mar = mar_summary(old + "\n" + att_text)
                if mar:
                    info["mar"] = mar
            rec["attOk"] = True
            st["retried"] += 1
            f = feed_day(when.date().isoformat())
            for it in f["items"]:
                e = it.get("espi")
                if e and e.get("url") == info["url"]:
                    it["espi"] = info
            time.sleep(1)
        except Exception as ex:
            st["errors"].append(f"retry {gid}: {ex!r}"[:140])


def html_unescape(s):
    import html
    return html.unescape(s)
