#!/usr/bin/env python3
"""PaleocapaBot - prima versione di prova.

Risponde solo con dati pubblici pubblicati su https://www.itispaleocapa.edu.it
(circolari pubbliche, PDF orario classi, uscite/gite citate nelle circolari).
Niente mail, niente contenuti riservati, niente login.

Il token Telegram si legge SOLO dalla variabile d'ambiente TELEGRAM_BOT_TOKEN.
Mai scrivere il token in questo file.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import html
import io
import json
import os
import re
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from urllib.parse import unquote, urljoin, urlparse
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

BASE = "https://www.itispaleocapa.edu.it"
SITE_DOWN = "Il sito della scuola non risponde, riprova più tardi."
USER_AGENT = "PaleocapaBot/0.1 (bot Telegram di prova; dati pubblici Paleocapa)"
TIMEOUT = 20

# Pagine pubbliche note / probabili del sito WordPress della scuola.
# Il bot le prova in ordine e usa la prima che risponde con link utili.
CIRCOLARI_URLS = [
    f"{BASE}/circolare/",
    f"{BASE}/circolari/",
    f"{BASE}/novita/circolari/",
    f"{BASE}/categoria/circolari/",
    f"{BASE}/feed/",
    f"{BASE}/",
]
ORARIO_URLS = [
    f"{BASE}/orario-classi/",
    f"{BASE}/servizi/orario-classi/",
    f"{BASE}/orario-aule/",
]

GITA_KEYWORDS = (
    "uscita didattica", "visita didattica", "viaggio di istruzione",
    "viaggio d'istruzione", "gita", "uscita", "visita", "cinema", "teatro",
    "progetto", "viaggio", "stage", "pcto", "film", "spettacolo",
    "laboratorio esterno", "orientamento",
)
CLASS_RE = re.compile(r"\b([1-5])\s*[-^]?\s*([A-Z]{2,3}[a-z]?)\b")
DATE_RE = re.compile(r"\b(\d{1,2})[/.\-](\d{1,2})[/.\-](20\d{2})\b")


@dataclass
class Circolare:
    titolo: str
    url: str
    data: str = ""
    testo: str = ""


_cache: dict[str, tuple[float, object]] = {}


def _is_empty_value(value) -> bool:
    if not value:
        return True
    # get_schedule ritorna (schedule, pdf_url): vuoto se schedule è {}
    return isinstance(value, tuple) and not value[0]


def cached(key: str, ttl: int, fn):
    """Cache con fallback: se al refresh il sito è irraggiungibile o la
    nuova lettura è vuota (es. pagina orari cambiata a inizio anno),
    si continua a usare l'ultimo valore valido invece di restare senza
    dati. Il timestamp viene aggiornato per non martellare il sito."""
    now = time.time()
    if key in _cache and now - _cache[key][0] < ttl:
        return _cache[key][1]
    old = _cache.get(key, (0, None))[1]
    try:
        value = fn()
    except Exception:
        if not _is_empty_value(old):
            _cache[key] = (now, old)
            return old
        raise
    if _is_empty_value(value) and not _is_empty_value(old):
        _cache[key] = (now, old)
        return old
    _cache[key] = (now, value)
    return value


def fetch(url: str) -> requests.Response:
    r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
    r.raise_for_status()
    return r


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(text or "")).strip()


# Formattazione Telegram HTML approvata da Francesca: risposte corte,
# classi e docenti in grassetto+corsivo, aule in corsivo+sottolineato.
# Ogni dato dinamico va escapato; il markup lo mettono solo questi helper.
def esc(value) -> str:
    return html.escape(str(value), quote=False)


def b_class(value) -> str:
    return f"<b><i>{esc(value)}</i></b>"


def i_teacher(value) -> str:
    return f"<b><i>{esc(value)}</i></b>"


def u_room(value) -> str:
    return f"<i><u>{esc(value)}</u></i>"


def a_link(url: str, label) -> str:
    return f'<a href="{html.escape(str(url), quote=True)}">{esc(label)}</a>'


def short_title(title: str, limit: int = 95) -> str:
    title = clean(title)
    return title if len(title) <= limit else title[:limit - 1].rstrip() + "…"


_MESI_IT = {"gen": 1, "feb": 2, "mar": 3, "apr": 4, "mag": 5, "giu": 6,
            "lug": 7, "ago": 8, "set": 9, "ott": 10, "nov": 11, "dic": 12}


def _clean_circolare_title(title: str) -> str:
    """Ripulisce i titoli delle card elenco: via data ripetuta, 'circ.
    n.413' ripetuto e tipologia in coda. Resta 'Circ. n. 413 - oggetto'."""
    title = clean(title)
    # Card elenco: "2026 21 Dic circ. n.413 circ. n.413 Circ. n. 413 <oggetto>"
    m = re.search(r"Circ\. n\. (\d+)\s+(.+)$", title)
    if m and title.lower().count("circ") > 1:
        title = f"Circ. n. {m.group(1)} - {m.group(2)}"
    title = re.sub(r"\s+Circolari( per alunni e famiglie)?\s*$", "", title)
    return title.strip(" -")


def parse_circolari_html(page_html: str, page_url: str = BASE) -> list[Circolare]:
    """Estrae link a circolari pubbliche da una pagina HTML o da un feed RSS."""
    soup = BeautifulSoup(page_html, "html.parser")
    found: dict[str, Circolare] = {}

    # RSS / Atom: <item><title>..</title><link>..</link>
    for item in soup.find_all("item"):
        title = clean(item.title.get_text() if item.title else "")
        link_tag = item.find("link")
        link = clean(link_tag.get_text() if link_tag else "")
        if title and "/circolare/" in link:
            found[link] = Circolare(titolo=title, url=link)

    for a in soup.find_all("a", href=True):
        href = urljoin(page_url, a["href"]).split("#")[0].split("?")[0]
        path = urlparse(href).path
        # Solo pagine di singole circolari: niente archivio /circolare/,
        # niente paginazione /circolare/page/N/, niente ancore di menu.
        if not re.match(r"^/circolare/[^/]+/?$", path):
            continue
        # Card elenco reale: <h2>Circ. n. 413</h2><p>oggetto</p> e data
        # in span .date (anno/giorno/mese). Preferisci questa struttura.
        heading = a.find(["h1", "h2", "h3", "h4"])
        subtitle = a.find("p")
        if heading and subtitle:
            title = (f"{clean(heading.get_text(' '))} - "
                     f"{clean(subtitle.get_text(' '))}")
        else:
            title = _clean_circolare_title(a.get_text(" "))
        if not title or len(title) < 4:
            parent = a.find_parent(["article", "li", "div"])
            if parent:
                h = parent.find(["h1", "h2", "h3", "h4"])
                title = clean(h.get_text(" ")) if h else ""
        if not title:
            slug = path.rstrip("/").split("/")[-1]
            title = slug.replace("-", " ").title()
        title = _clean_circolare_title(title)
        data = ""
        date_box = a.find(class_="date")
        if date_box:
            parts = [clean(x.get_text(" ")) for x in date_box.find_all("span")]
            if len(parts) >= 3 and parts[2][:3].lower() in _MESI_IT:
                data = (f"{int(parts[1]):02d}/"
                        f"{_MESI_IT[parts[2][:3].lower()]:02d}/{parts[0]}")
        if not data:
            parent = a.find_parent(["article", "li"])
            if parent:
                m = DATE_RE.search(parent.get_text(" "))
                if m:
                    data = f"{m.group(1)}/{m.group(2)}/{m.group(3)}"
        old = found.get(href)
        if old is None or len(title) > len(old.titolo):
            found[href] = Circolare(titolo=title[:180], url=href, data=data)
    return list(found.values())


def fetch_circolari(limit: int = 30) -> list[Circolare]:
    def _load():
        all_items: dict[str, Circolare] = {}
        last_error = None
        for url in CIRCOLARI_URLS:
            # L'archivio /circolare/ ha 10 circolari per pagina:
            # segui la paginazione finché servono elementi.
            page_urls = [url]
            if url.rstrip("/").endswith("/circolare"):
                pages = max(1, min(6, (limit + 9) // 10))
                page_urls += [f"{BASE}/circolare/page/{n}/"
                              for n in range(2, pages + 1)]
            for page_url in page_urls:
                try:
                    items = parse_circolari_html(fetch(page_url).text,
                                                 page_url)
                except requests.RequestException as exc:
                    last_error = exc
                    break
                except Exception:
                    break
                for it in items:
                    all_items.setdefault(it.url, it)
                if len(all_items) >= limit:
                    break
            if len(all_items) >= 10:
                break
        if not all_items and last_error is not None:
            # Sito irraggiungibile e nessun dato: l'errore sale fino a
            # answer_text/answer_reply, che rispondono SITE_DOWN
            # (cached() tiene l'ultimo elenco valido, se esiste).
            raise last_error
        # Mantieni l'ordine della pagina (più recenti prima): NON ordinare
        # per numero, perché a nuovo anno scolastico la numerazione
        # riparte da 1 e le circolari nuove finirebbero in fondo.
        return list(all_items.values())[:limit]
    return cached("circolari", 900, _load)


def fetch_circolare_text(c: Circolare) -> str:
    """Legge il testo pubblico della pagina circolare (senza login)."""
    if c.testo:
        return c.testo
    try:
        soup = BeautifulSoup(fetch(c.url).text, "html.parser")
        for tag in soup(["script", "style", "nav", "header", "footer"]):
            tag.decompose()
        main = soup.find("main") or soup.find("article") or soup.body or soup
        c.testo = clean(main.get_text(" "))[:6000]
    except requests.RequestException:
        raise  # sito giù: chi chiama decide (SITE_DOWN o avviso)
    except Exception:
        c.testo = ""
    return c.testo


def format_circolari(items: list[Circolare], limit: int = 10) -> str:
    if not items:
        return f"Nessuna circolare trovata. {a_link(BASE + '/circolare/', 'Sito scuola')}"
    lines = ["📰 <b>Ultime circolari</b>"]
    for c in items[:limit]:
        data = f" · {esc(c.data)}" if c.data else ""
        lines.append(f"• {a_link(c.url, short_title(c.titolo))}{data}")
    return "\n".join(lines)


# ---------- Singola circolare per numero, con PDF ----------
# Struttura reale verificata dal vivo il 25/12/2026 (circ. 345/370/413):
# la pagina pubblica /circolare/circ-n-345-2/ contiene il PDF vero della
# circolare incorporato in un iframe "pdfemb": l'URL del file
# (wp-content/uploads/.../Circ.-n.-345-....pdf) sta in base64 nel
# parametro pdfemb-data dell'iframe, scaricabile senza login.
# Il link "Genera PDF" (?pdf=true) invece genera solo una copertina con
# numero/data/link, NON il contenuto: non va mandato come circolare.
# Le circolari riservate (es. circ-n-414-2) mostrano solo
# "Il contenuto della circolare n.414 è riservato." senza iframe/PDF.
# Slug: la numerazione riparte ogni anno e WordPress aggiunge un
# suffisso (2025/26: circ-n-370, 2026/27: circ-n-370-2, poi -3...).
# Si prova dal suffisso più recente stimato in giù e ci si ferma alla
# prima pagina esistente: se la più recente è riservata, NON si manda
# quella dell'anno prima con lo stesso numero.
TELEGRAM_DOC_LIMIT = 49 * 1024 * 1024  # limite bot Telegram: 50 MB
MAX_CIRCOLARE_DOCS = 5

_CIRCOLARE_NUM_RE = re.compile(
    r"\bcirc(?:olare|olari)?\.?\s*(?:n\.?|numero|num\.?)?\s*(\d{1,4})\b")


def parse_circolare_number(text: str) -> int | None:
    """Numero da 'circolare 345', 'circ. 345', 'circolare n. 345',
    '/circolare 345', 'mandami il pdf della circolare 345'."""
    low = strip_accents(text or "").lower()
    m = _CIRCOLARE_NUM_RE.search(low)
    return int(m.group(1)) if m else None


def circolare_number_from_url(url: str) -> tuple[int, int] | None:
    """(numero, suffisso slug) da .../circolare/circ-n-345-2/ -> (345, 2);
    suffisso 1 se assente. None se l'URL non è una circolare numerata."""
    m = re.search(r"/circolare/circ-n-(\d+)(?:-(\d+))?/?$", urlparse(url).path)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2) or 1)


def candidate_circolare_urls(numero: int,
                             now: datetime | None = None) -> list[str]:
    """URL da provare, dal più recente: suffisso stimato dall'anno
    scolastico (2026/27 -> -2, 2027/28 -> -3) più uno di margine,
    poi a scendere fino allo slug senza suffisso."""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    school_year_start = now.year if now.month >= 9 else now.year - 1
    est = max(2, school_year_start - 2024)
    urls = [f"{BASE}/circolare/circ-n-{numero}-{n}/"
            for n in range(est + 1, 1, -1)]
    urls.append(f"{BASE}/circolare/circ-n-{numero}/")
    return urls


def extract_circolare_page(page_html: str, page_url: str) -> dict:
    """Da una pagina circolare pubblica: titolo, oggetto, data,
    riservata sì/no, PDF incorporati/allegati (titolo, URL)."""
    soup = BeautifulSoup(page_html, "html.parser")
    main = soup.find("main") or soup
    text = clean(main.get_text(" "))
    reserved = "è riservato" in text or "contenuto riservato" in text.lower()
    h1 = main.find("h1")
    titolo = clean(h1.get_text(" ")) if h1 else ""
    oggetto = ""
    if h1:
        # L'oggetto sta nel <p> subito dopo l'<h1> nella testata.
        p_tag = h1.find_next("p")
        if p_tag:
            oggetto = clean(p_tag.get_text(" "))
    data = ""
    m = re.search(r"Pubblicato:\s*(\d{1,2})\.(\d{1,2})\.(\d{4})", text)
    if m:
        data = f"{int(m.group(1)):02d}/{int(m.group(2)):02d}/{m.group(3)}"
    pdfs: list[tuple[str, str]] = []
    seen: set[str] = set()

    def _add_pdf(title: str, url: str):
        url = urljoin(page_url, url or "")
        if not url or url in seen:
            return
        if "pdf=true" in url:  # "Genera PDF": solo copertina, non il testo
            return
        if not urlparse(url).path.lower().endswith(".pdf"):
            return
        seen.add(url)
        pdfs.append((clean(title), url))

    # PDF incorporati (iframe pdfemb con URL in base64 nel parametro)
    for iframe in main.find_all("iframe"):
        src = iframe.get("src") or ""
        title = iframe.get("title") or ""
        if "pdfemb-data=" in src:
            raw = src.split("pdfemb-data=", 1)[1].split("&")[0]
            raw += "=" * (-len(raw) % 4)
            try:
                obj = json.loads(base64.b64decode(raw))
            except Exception:
                obj = {}
            if isinstance(obj, dict) and obj.get("url"):
                _add_pdf(obj.get("title") or title, obj["url"])
        elif src:
            _add_pdf(title, src)
    # Allegati PDF linkati direttamente nel corpo della circolare
    article = main.find("article") or main
    for a in article.find_all("a", href=True):
        _add_pdf(a.get_text(" "), a["href"])
    for tag in article.find_all(["embed", "object"]):
        _add_pdf(tag.get("title") or "", tag.get("src") or tag.get("data") or "")
    return {"titolo": titolo, "oggetto": oggetto, "data": data,
            "reserved": reserved, "pdfs": pdfs, "url": page_url}


def _fetch_page_allow_404(url: str):
    return requests.get(url, headers={"User-Agent": USER_AGENT},
                        timeout=TIMEOUT)


def resolve_circolare(numero: int, circolari=None, fetcher=None,
                      now: datetime | None = None) -> dict:
    """Trova la circolare pubblica più recente con quel numero.

    Ritorna dict con status: 'public' | 'reserved' | 'not_found' |
    'error', più i campi di extract_circolare_page e l'URL pagina.
    Solo pagine pubbliche, nessun login. fetcher iniettabile per i test:
    fetcher(url) -> oggetto con .status_code e .text."""
    fetcher = fetcher or _fetch_page_allow_404
    urls: list[str] = []
    if circolari:
        matches = []
        for c in circolari:
            found = circolare_number_from_url(c.url)
            if found and found[0] == numero:
                matches.append((found[1], c.url))
        urls = [u for _, u in sorted(matches, reverse=True)]
    if not urls:
        urls = candidate_circolare_urls(numero, now=now)
    last_error = False
    for url in urls:
        try:
            resp = fetcher(url)
        except Exception:
            last_error = True
            continue
        if getattr(resp, "status_code", 0) == 404:
            continue
        if getattr(resp, "status_code", 0) != 200:
            last_error = True
            continue
        info = extract_circolare_page(resp.text, url)
        info["numero"] = numero
        info["status"] = "reserved" if info["reserved"] else "public"
        return info
    return {"numero": numero, "url": "",
            "status": "error" if last_error else "not_found",
            "titolo": "", "oggetto": "", "data": "", "pdfs": []}


def download_public_pdf(url: str, downloader=None) -> bytes | None:
    """Scarica un PDF pubblico con tetto Telegram (49 MB) e controllo
    firma %PDF. None se troppo grande, non PDF o irraggiungibile."""
    if downloader is not None:
        data = downloader(url)
        if data and len(data) <= TELEGRAM_DOC_LIMIT \
                and data[:5] == b"%PDF-":
            return data
        return None
    try:
        with requests.get(url, headers={"User-Agent": USER_AGENT},
                          timeout=TIMEOUT, stream=True) as resp:
            if resp.status_code != 200:
                return None
            chunks, total = [], 0
            for chunk in resp.iter_content(65536):
                total += len(chunk)
                if total > TELEGRAM_DOC_LIMIT:
                    return None
                chunks.append(chunk)
    except Exception:
        return None
    data = b"".join(chunks)
    return data if data[:5] == b"%PDF-" else None


def _circolare_caption(info: dict, extra: str = "") -> str:
    numero = info.get("numero")
    oggetto = info.get("oggetto") or ""
    # Classi nell'oggetto in grassetto+corsivo, come il resto del bot.
    oggetto_html = esc(short_title(oggetto, 160)) if oggetto else ""
    for classe in extract_classes(oggetto):
        oggetto_html = re.sub(rf"\b{re.escape(classe)}\b",
                              b_class(classe), oggetto_html)
    head = f"📰 <b>Circ. n. {numero}</b>"
    if oggetto_html:
        head += f" — {oggetto_html}"
    if extra:
        head += f" {esc(extra)}"
    lines = [head]
    if info.get("data"):
        lines.append(f"Pubblicata il {esc(info['data'])}")
    if info.get("url"):
        lines.append(a_link(info["url"], "Pagina circolare"))
    return "\n".join(lines)


def format_circolare_number_text(info: dict) -> str:
    """Versione solo testo (dry-run / niente documento): link ai PDF."""
    numero = info.get("numero")
    if info.get("status") == "reserved":
        # Richiesta di Francesca: link diretto + invito ad accedere sul
        # sito con la propria mail scolastica. Nessuna credenziale nel
        # bot, nessun login nel bot.
        return (f"🔒 <b>Circ. n. {numero}</b> riservata al personale.\n"
                "Aprila sul sito e accedi con la tua mail scolastica: "
                + a_link(info["url"], "vai alla circolare"))
    if info.get("status") == "not_found":
        return (f"📰 <b>Circ. n. {numero}</b> non trovata tra le "
                "circolari pubbliche.\n"
                + a_link(BASE + "/circolare/", "Elenco circolari"))
    if info.get("status") == "error":
        return SITE_DOWN
    lines = [_circolare_caption(info)]
    if info.get("pdfs"):
        for title, url in info["pdfs"]:
            label = short_title(title, 80) or f"Circ. n. {numero} (PDF)"
            lines.append(f"• {a_link(url, label)}")
    else:
        lines.append("Nessun PDF allegato pubblico in pagina.")
    return "\n".join(lines)


def normalise_class(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", raw or "").upper()


def _edit_distance(a: str, b: str) -> int:
    """Distanza di Damerau-Levenshtein (trasposizione = 1 errore)."""
    la, lb = len(a), len(b)
    if abs(la - lb) > 2:
        return 3
    prev2 = None
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1,
                         prev[j - 1] + cost)
            if (prev2 is not None and i > 1 and j > 1
                    and a[i - 1] == b[j - 2]
                    and a[i - 2] == b[j - 1]):
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        prev2, prev = prev, cur
    return prev[lb]


def _close_unique(token: str, candidates) -> str:
    """Unico candidato molto vicino (typo evidente), else ''.
    Solo correzioni molto probabili: stessa iniziale, distanza 1
    (2 solo per parole lunghe), nessun pareggio."""
    token = strip_accents(token or "").lower()
    if len(token) < 3:
        return ""
    max_dist = 2 if len(token) >= 10 else 1
    scored = []
    for cand in candidates:
        cand_norm = strip_accents(cand or "").lower()
        if not cand_norm or cand_norm == token \
                or cand_norm[0] != token[0] \
                or abs(len(cand_norm) - len(token)) > max_dist:
            continue
        dist = _edit_distance(token, cand_norm)
        if dist <= max_dist:
            scored.append((dist, cand))
    if not scored:
        return ""
    scored.sort(key=lambda x: x[0])
    if len(scored) > 1 and scored[1][0] == scored[0][0]:
        return ""
    return scored[0][1]


def class_not_found_text(classe: str, schedule=None) -> str:
    """Classe inesistente: detto breve, mai risposta inventata.
    Se c'è un'unica classe esistente molto vicina (typo), la
    suggerisce senza rispondere come se fosse quella."""
    code = normalise_class(classe)
    lines = [f"Classe {b_class(code)} non trovata, controlla la "
             f"sigla. Es. {b_class('4MB')}"]
    if schedule:
        displays = [entry.get("display", key)
                    for key, entry in schedule.items()]
        close = _close_unique(code.lower(),
                              [d.lower() for d in displays])
        if close:
            lines.append(f"Forse intendevi {b_class(close.upper())}?")
    lines.append("Scrivi comandi o aiuto per leggere i comandi.")
    return "\n".join(lines)


_CLASS_LIKE_RE = re.compile(
    r"\b([0-9])([A-Za-z]{2,3})\b|\b([0-9])\s+([A-Za-z]{2})\b")


def find_class_like_token(text: str) -> str:
    """Sigla tipo classe anche se inesistente (9ZZ, 4ZZ, 4BM),
    normalizzata; '' se nessuna. Non matcha ore/piani/date."""
    m = _CLASS_LIKE_RE.search(text or "")
    if not m:
        return ""
    digit = m.group(1) or m.group(3)
    letters = m.group(2) or m.group(4)
    return f"{digit}{letters.upper()}"


def _class_validation_error(text: str, schedule=None,
                            pdf_url: str = "") -> str:
    """Se la frase chiede una classe inesistente (classe da sola,
    orario, CdC/recupero con classe, quando fa materia, tra un'ora,
    a che ora esce, gite/progetti per classe...), risposta breve
    'Classe non trovata...'. '' se classe esistente o non chiesta."""
    token = find_class_like_token(text)
    if not token:
        return ""
    low = strip_accents(text or "").lower()
    parts = (text or "").split()
    intended = (
        len(parts) <= 5
        or topic_event_key(text) in ("cdc", "recupero")
        or "orario" in low or "dove" in low or "classe" in low
        or "esce" in low or "uscita" in low or "gita" in low
        or "progett" in low or "lezione" in low
        or "quando fa" in low or "tra un" in low
        or bool(re.search(r"\b(oggi|domani|dopodomani|lunedi|"
                          r"martedi|mercoledi|giovedi|venerdi|"
                          r"sabato)\b", low))
        or bool(re.search(r"\b[1-6]\s*a?\s+ora\b", low)))
    if not intended:
        return ""
    schedule, _pdf = _resolve(schedule, pdf_url)
    if not schedule:
        return SITE_DOWN
    entry, matches = find_class_entry(schedule, token)
    if entry is not None:
        return ""
    if matches:
        opts = " ".join(b_class(schedule[m]["display"])
                        for m in matches)
        return f"Quale classe? {opts}"
    return class_not_found_text(token, schedule)


def extract_classes(text: str) -> list[str]:
    out = []
    for n, letters in CLASS_RE.findall(text or ""):
        code = f"{n}{letters.upper()}"
        if code not in out:
            out.append(code)
    return out


def is_gita(c: Circolare) -> bool:
    hay = (c.titolo + " " + c.testo).lower()
    return any(k in hay for k in GITA_KEYWORDS)


def format_gite(items: list[Circolare], classe: str = "") -> str:
    classe = normalise_class(classe)
    gite = []
    for c in items:
        title_low = strip_accents(c.titolo).lower()
        if not c.testo and (any(k in title_low for k in GITA_KEYWORDS)
                            or (classe and classe in extract_classes(c.titolo))):
            fetch_circolare_text(c)
        if not is_gita(c):
            continue
        if classe and classe not in extract_classes(c.titolo + " " + c.testo):
            continue
        gite.append(c)
    if not gite:
        dove = f" per {b_class(classe)}" if classe else ""
        return f"Nessuna uscita trovata nelle circolari pubbliche{dove}."
    lines = ["🚌 <b>Uscite / gite</b>"]
    for c in gite[:10]:
        classi = " ".join(b_class(x) for x in extract_classes(c.titolo + " " + c.testo)[:8])
        dates = sorted(extract_dates(c.titolo + " " + c.testo))
        quando = ", ".join(d.strftime("%d/%m/%Y") for d in dates[:4])
        meta = " · ".join(x for x in (classi, esc(quando)) if x)
        lines.append(f"• {a_link(c.url, short_title(c.titolo))}" + (f"\n  {meta}" if meta else ""))
    return "\n".join(lines)


def find_pdf_candidates(page_html: str, page_url: str,
                        prefer: tuple = (), avoid: tuple = ()) -> list[str]:
    """Link PDF/download in una pagina pubblica, dal più probabile.

    Serve a riscoprire da soli i file quando la scuola pubblica gli
    orari del nuovo anno con nuovi ID di download: nessun ID è scritto
    nel codice. Il punteggio usa testo del link e contesto vicino,
    premia le parole cercate (es. orario+classi) e l'anno più recente
    citato, penalizza quelle da evitare (es. docenti/riservato)."""
    soup = BeautifulSoup(page_html, "html.parser")
    scored: dict[str, tuple] = {}
    for a in soup.find_all("a", href=True):
        href = urljoin(page_url, a["href"])
        if "download=" not in href and not href.lower().split("?")[0].endswith(".pdf"):
            continue
        label = clean(a.get_text(" ")).lower()
        parent = a.find_parent(["li", "div", "p", "td", "article"])
        context = clean(parent.get_text(" ")).lower()[:300] if parent else ""
        hay_label = strip_accents(label)
        hay_all = strip_accents(label + " " + context + " " + href.lower())
        score = 1 if "download=" in href else 0
        for word in prefer:
            if word in hay_label:
                score += 3
            elif word in hay_all:
                score += 1
        for word in avoid:
            if word in hay_all:
                score -= 6
        years = [int(y) for y in re.findall(r"20\d{2}", hay_all)]
        year = max(years) if years else 0
        key = (score, year, href)
        if href not in scored or key > scored[href]:
            scored[href] = key
    return [href for href, _ in sorted(
        scored.items(), key=lambda kv: kv[1], reverse=True)]


def find_orario_pdf_url(page_html: str, page_url: str) -> str:
    candidates = find_pdf_candidates(
        page_html, page_url, prefer=("orario", "class"),
        avoid=("riservat", "docenti"))
    return candidates[0] if candidates else ""


def find_page_links(page_html: str, page_url: str,
                    keywords: tuple) -> list[str]:
    """Link a pagine del sito che contengono una parola chiave
    (es. riscoprire la pagina del corso serale se cambia slug)."""
    soup = BeautifulSoup(page_html, "html.parser")
    out: list[str] = []
    for a in soup.find_all("a", href=True):
        href = urljoin(page_url, a["href"])
        hay = strip_accents(clean(a.get_text(" ")).lower()
                            + " " + href.lower())
        if any(k in hay for k in keywords) and "download=" not in href \
                and href.startswith(BASE) and href not in out:
            out.append(href)
    return out


DAYS_IT = ["Lunedì", "Martedì", "Mercoledì", "Giovedì", "Venerdì", "Sabato"]
DAY_ALIASES = {
    "lunedi": 0, "lun": 0, "martedi": 1, "mar": 1, "mercoledi": 2, "mer": 2,
    "giovedi": 3, "gio": 3, "venerdi": 4, "ven": 4, "sabato": 5, "sab": 5,
    "domenica": 6, "dom": 6,
}
# Corrispondenze cognome -> codice docente CONFERMATE (es. da Francesca).
# Nel PDF pubblico ci sono solo codici di 4 lettere e sul sito non c'è una
# legenda pubblica cognome/codice: non inventare corrispondenze qui.
TEACHER_SURNAMES: dict[str, str] = {}

# ---------- Calendario scolastico: sospensioni e festività ----------
# Date verificate il 25/12/2026 sulla pagina ufficiale USR Lombardia
# (MIM) "Calendario scolastico regionale" 2026/2027:
# https://www.mim.gov.it/web/usr-lombardia/calendario-scolastico-regionale
# Inizio lezioni 14/9/2026, termine 8/6/2027; vacanze natalizie
# 23-31/12 e 2-5/1 (+ 1/1 e 6/1 festività = 23/12/2026-6/1/2027);
# carnevale 2 giorni prima della Quaresima (8-9/2/2027, Ceneri
# 10/2/2027); vacanze pasquali 3 giorni prima di Pasqua (28/3/2027)
# + martedì dopo il Lunedì dell'Angelo = 25-30/3/2027; festività
# nazionali elencate sotto. Sul sito pubblico dell'istituto non è
# stata trovata una pagina calendario 2026/27 leggibile senza login
# e la Circ. n. 145 (chiusure prefestive) risulta riservata: ponti/
# prefestivi deliberati dall'istituto NON sono inclusi (limite noto).
# A settembre la tabella va aggiornata per il nuovo anno scolastico.
SCHOOL_YEAR_START = date(2026, 9, 14)
SCHOOL_YEAR_END = date(2027, 6, 8)
# (inizio, fine, emoji, etichetta) - periodi senza lezioni, inclusi
NO_LESSON_PERIODS = [
    (date(2026, 10, 4), date(2026, 10, 4), "🎉",
     "Festività (San Francesco)"),
    (date(2026, 11, 1), date(2026, 11, 1), "🎉",
     "Festività (Ognissanti)"),
    (date(2026, 12, 7), date(2026, 12, 7), "🏫",
     "Chiusura istituto"),
    (date(2026, 12, 8), date(2026, 12, 8), "🎉",
     "Festività (Immacolata)"),
    (date(2026, 12, 23), date(2027, 1, 6), "🎄", "Vacanze natalizie"),
    (date(2027, 2, 8), date(2027, 2, 9), "🎭", "Vacanze di Carnevale"),
    (date(2027, 3, 25), date(2027, 3, 30), "🐣", "Vacanze pasquali"),
    (date(2027, 4, 25), date(2027, 4, 25), "🎉",
     "Festività (Liberazione)"),
    (date(2027, 5, 1), date(2027, 5, 1), "🎉",
     "Festività (Festa del Lavoro)"),
    (date(2027, 6, 2), date(2027, 6, 2), "🎉",
     "Festività (Festa della Repubblica)"),
]
DAYS_IT_FULL = DAYS_IT + ["Domenica"]


def no_lesson_period(d: date):
    """Periodo senza lezioni che contiene la data, o None.

    Ritorna dict {start, end, emoji, label}. Include prima dell'inizio
    e dopo la fine delle lezioni (vacanze estive). Le domeniche normali
    ritornano None: le gestiscono già le risposte (niente lezioni)."""
    if d < SCHOOL_YEAR_START:
        return {"start": d, "end": SCHOOL_YEAR_START - timedelta(days=1),
                "emoji": "☀️", "label": "Lezioni non ancora iniziate"}
    if d > SCHOOL_YEAR_END:
        return {"start": SCHOOL_YEAR_END + timedelta(days=1), "end": d,
                "emoji": "☀️", "label": "Lezioni finite (vacanze estive)"}
    for start, end, emoji, label in NO_LESSON_PERIODS:
        if start <= d <= end:
            return {"start": start, "end": end,
                    "emoji": emoji, "label": label}
    return None


def is_lesson_date(d: date, serale: bool = False) -> bool:
    """True se quel giorno ci sono lezioni (diurne lun-sab, serali
    lun-ven), secondo il calendario verificato."""
    if d.weekday() == 6 or (serale and d.weekday() == 5):
        return False
    return no_lesson_period(d) is None


def next_lesson_date(d: date, serale: bool = False,
                     inclusive: bool = False):
    """Prima data con lezioni dopo d (o da d se inclusive), entro la
    fine dell'anno scolastico; None se l'anno è finito."""
    cand = d if inclusive else d + timedelta(days=1)
    if cand < SCHOOL_YEAR_START:
        cand = SCHOOL_YEAR_START
    while cand <= SCHOOL_YEAR_END:
        if is_lesson_date(cand, serale):
            return cand
        cand += timedelta(days=1)
    return None


def _date_label(d: date) -> str:
    return f"{DAYS_IT_FULL[d.weekday()].lower()} {d.day}/{d.month}/{d.year}"


def suspension_banner(d: date, when: str = "oggi",
                      serale: bool = False) -> str:
    """Riga breve di sospensione, es. '🎄 Vacanze natalizie: oggi non
    ci sono lezioni. Riprendono giovedì 7/1/2027.' Vuota se c'è lezione."""
    period = no_lesson_period(d)
    if period is None:
        return ""
    line = (f"{period['emoji']} {esc(period['label'])}: {esc(when)} "
            f"non ci sono lezioni.")
    nxt = next_lesson_date(d, serale=serale)
    if nxt:
        line += f" Riprendono {_date_label(nxt)}."
    return line


def _next_lesson_on_or_after(days, start: date, serale: bool = False):
    """(data, Lesson) della prima lezione in calendario da start in
    poi, saltando sospensioni/domeniche; None se non ce ne sono."""
    cand = next_lesson_date(start, serale=serale, inclusive=True)
    while cand is not None:
        lessons = days[cand.weekday()] if cand.weekday() <= 5 else []
        if lessons:
            return cand, sorted(lessons, key=lambda l: l.start_min)[0]
        cand = next_lesson_date(cand, serale=serale)
    return None


def _date_for_day_token(token: str, now: datetime):
    """Data reale per 'oggi/domani/dopodomani/lunedì...': per il nome
    del giorno, la prossima occorrenza (oggi se è quel giorno)."""
    t = strip_accents((token or "").strip().lower())
    today = now.date()
    if t == "oggi":
        return today
    if t == "domani":
        return today + timedelta(days=1)
    if t == "dopodomani":
        return today + timedelta(days=2)
    idx = DAY_ALIASES.get(t)
    if idx is None:
        return None
    return today + timedelta(days=(idx - today.weekday()) % 7)


def is_school_day_question(text: str) -> bool:
    low = strip_accents(text or "").lower()
    if any(k in low for k in (
            "quando riprendono", "quando si torna", "quando torniamo",
            "quando rientr", "quando finiscono le vacanze",
            "quando finisce la sospensione", "fine delle vacanze",
            "quando ricomincia la scuola", "quando ricominciano")):
        return True
    if re.search(r"\bc'?e\s+(scuola|lezione)\b", low):
        return True
    if "ci sono lezioni" in low or "c'e' lezione" in low:
        return True
    if "sospensione" in low and any(
            k in low for k in ("oggi", "domani", "quando", "c'e")):
        return True
    if "vacanze" in low and any(
            k in low for k in ("quando", "fino a", "oggi", "domani")):
        return True
    return False


def format_school_day_question(text: str,
                               now: datetime | None = None) -> str:
    """'c'è scuola oggi?', 'domani c'è lezione?', 'quando riprendono
    le lezioni?', 'quando finiscono le vacanze?'"""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    low = strip_accents(text or "").lower()
    today = now.date()
    target, when = today, "oggi"
    m = re.search(r"\b(\d{1,2})[/.\-](\d{1,2})(?:[/.\-](20\d{2}))?\b", low)
    if "dopodomani" in low:
        target, when = today + timedelta(days=2), "dopodomani"
    elif "domani" in low:
        target, when = today + timedelta(days=1), "domani"
    elif m:
        try:
            target = date(int(m.group(3) or today.year),
                          int(m.group(2)), int(m.group(1)))
            when = f"il {target.day}/{target.month}"
        except ValueError:
            pass
    else:
        for name in DAY_ALIASES:
            if re.search(rf"\b{name}\b", low):
                target = _date_for_day_token(name, now)
                when = _date_label(target)
                break
    period = no_lesson_period(target)
    if period is not None:
        lines = [suspension_banner(target, when)]
        if period["end"] > period["start"]:
            lines.append(
                f"Periodo: {period['start'].day}/{period['start'].month}"
                f"–{period['end'].day}/{period['end'].month}/"
                f"{period['end'].year}.")
        return "\n".join(lines)
    if target.weekday() == 6:
        nxt = next_lesson_date(target)
        return (f"📅 Domenica: {esc(when)} non ci sono lezioni."
                + (f" Riprendono {_date_label(nxt)}." if nxt else ""))
    lines = [f"✅ Sì, {esc(when)} c'è lezione "
             f"({_date_label(target)})."]
    # Utile anche per "quando finiscono le vacanze" fuori periodo:
    # prossima sospensione in arrivo.
    upcoming = [(s, e, em, lab) for s, e, em, lab in NO_LESSON_PERIODS
                if e >= target]
    if upcoming:
        s, e, em, lab = upcoming[0]
        back = next_lesson_date(e)
        span = (f"{s.day}/{s.month}" if s == e else
                f"{s.day}/{s.month}–{e.day}/{e.month}/{e.year}")
        lines.append(f"Prossima sospensione: {em} {esc(lab)} {span}"
                     + (f", si torna {_date_label(back)}." if back
                        else "."))
    return "\n".join(lines)


@dataclass
class Lesson:
    start: str
    end: str
    subject: str
    teachers: list[str] = field(default_factory=list)
    rooms: list[str] = field(default_factory=list)
    classe: str = ""

    @property
    def start_min(self) -> int:
        h, m = self.start.split(":")
        return int(h) * 60 + int(m)

    @property
    def end_min(self) -> int:
        h, m = self.end.split(":")
        return int(h) * 60 + int(m)


def strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text or "")
                   if not unicodedata.combining(c))


def _median(values: list[float]) -> float:
    values = sorted(values)
    n = len(values)
    return values[n // 2] if n % 2 else (values[n // 2 - 1] + values[n // 2]) / 2


def parse_orario_pdf(pdf_bytes: bytes) -> dict[str, dict]:
    """Legge il PDF Untis orario classi per coordinate.

    Ogni pagina è una classe: colonne = giorni (lun-sab), righe = ore.
    In ogni cella: materia (font grande), codici docente (font medio),
    aula (font piccolo). Ritorna {CODICE_CLASSE: {display, days[[Lesson]]}}.
    """
    import pdfplumber

    schedule: dict[str, dict] = {}
    day_names = {d.lower() for d in DAYS_IT}
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page_idx, page in enumerate(pdf.pages):
            words = page.extract_words(extra_attrs=["size"]) or []
            big = [w for w in words if w.get("size", 0) > 14]
            if not big:
                continue
            display = big[0]["text"].strip()
            if not re.fullmatch(r"[1-5][A-Za-z]{2,3}", display):
                continue
            day_words = sorted(
                (w for w in words if w["text"].lower() in day_names),
                key=lambda w: w["x0"])
            if len(day_words) < 5:
                continue
            day_size = day_words[0].get("size", 11.1) or 11.1
            centers = [(w["x0"] + w["x1"]) / 2 for w in day_words]
            spacing = _median([b - a for a, b in zip(centers, centers[1:])])
            col_bounds = [(c - spacing / 2, c + spacing / 2) for c in centers]

            time_words = sorted(
                (w for w in words
                 if re.fullmatch(r"\d{1,2}:\d{2}", w["text"])
                 and (w["x0"] + w["x1"]) / 2 < col_bounds[0][0]),
                key=lambda w: w["top"])
            pairs = [(time_words[i], time_words[i + 1])
                     for i in range(0, len(time_words) - 1, 2)]
            if not pairs:
                continue
            row_centers = [((a["top"] + a["bottom"]) / 2
                            + (b["top"] + b["bottom"]) / 2) / 2
                           for a, b in pairs]
            if len(row_centers) > 1:
                row_spacing = _median(
                    [b - a for a, b in zip(row_centers, row_centers[1:])])
            else:
                row_spacing = 77.0
            row_bounds = [(c - row_spacing / 2, c + row_spacing / 2)
                          for c in row_centers]

            days: list[list[Lesson]] = []
            for x_lo, x_hi in col_bounds:
                lessons: list[Lesson] = []
                for (start_w, end_w), (y_lo, y_hi) in zip(pairs, row_bounds):
                    cell = [w for w in words
                            if x_lo <= (w["x0"] + w["x1"]) / 2 < x_hi
                            and y_lo <= (w["top"] + w["bottom"]) / 2 < y_hi]
                    subj_words = sorted(
                        (w for w in cell if w.get("size", 0) >= day_size * 0.95),
                        key=lambda w: (round(w["top"]), w["x0"]))
                    subject = clean(" ".join(w["text"] for w in subj_words))
                    subject = subject.lstrip(". ").strip()
                    if not subject:
                        continue
                    teachers: list[str] = []
                    for w in sorted(
                            (w for w in cell
                             if day_size * 0.75 <= w.get("size", 0) < day_size * 0.95),
                            key=lambda w: (round(w["top"]), w["x0"])):
                        if w["text"] not in teachers:
                            teachers.append(w["text"])
                    room_lines: list[list[dict]] = []
                    for w in sorted(
                            (w for w in cell if w.get("size", 0) < day_size * 0.75),
                            key=lambda w: (w["top"], w["x0"])):
                        if room_lines and abs(w["top"] - room_lines[-1][0]["top"]) < 3:
                            room_lines[-1].append(w)
                        else:
                            room_lines.append([w])
                    rooms: list[str] = []
                    for line in room_lines:
                        room = clean(" ".join(
                            w["text"] for w in sorted(line, key=lambda w: w["x0"])))
                        if room and room not in rooms:
                            rooms.append(room)
                    lessons.append(Lesson(start_w["text"], end_w["text"],
                                          subject, teachers, rooms, display))
                days.append(lessons)
            # Allinea a 6 giorni (lun-sab) anche se una colonna mancasse
            while len(days) < 6:
                days.append([])
            schedule[display.upper()] = {"display": display, "days": days[:6],
                                     "page": page_idx}
    return schedule


SERALE_URL = f"{BASE}/orario-classi-corso-serale-3/"
# Pagine serale candidate: se lo slug cambia a nuovo anno, il bot prova
# anche le varianti e i link "serale" trovati nelle pagine orari/home.
SERALE_URLS = [SERALE_URL,
               f"{BASE}/orario-classi-corso-serale/",
               f"{BASE}/corso-serale/",
               f"{BASE}/orario-serale/"]
# Fasce serali reali dal PDF pubblico: 17:05-18:00, 18:00-18:55,
# 18:55-19:50, 19:50-20:45, 20:45-21:40, 21:40-22:35 (Lun-Ven).
SERALE_SLOTS = [("17:05", "18:00"), ("18:00", "18:55"),
                ("18:55", "19:50"), ("19:50", "20:45"),
                ("20:45", "21:40"), ("21:40", "22:35")]


def parse_serale_rooms(pdf_bytes: bytes) -> dict[str, str]:
    """Assegnazione aule serale pubblica: {classe: aula} es. 1AS->E2-1."""
    import pdfplumber

    rooms: dict[str, str] = {}
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        text = "\n".join(page.extract_text() or "" for page in pdf.pages)
    for classe, letter, floor, num in re.findall(
            r"\b([1-5](?:[EIM]AS|AS))\s+([EM])\s*(\d)\.(\d+)\b", text):
        rooms[classe] = f"Aula {letter}{floor}-{num}"
    return rooms


def parse_serale_pdf(pdf_bytes: bytes,
                     rooms: dict[str, str] | None = None) -> dict:
    """PDF pubblico orario classi corso serale IdA.

    Una pagina per classe (1AS, 2AS, 3EAS...5MAS), Lun-Ven, fasce
    17:05-22:35, solo materie: docenti NON indicati. L'aula è quella
    assegnata nel PDF pubblico di assegnazione aule serali."""
    import pdfplumber

    rooms = rooms or {}
    schedule: dict[str, dict] = {}
    day_names = {d.lower(): i for i, d in enumerate(DAYS_IT[:5])}
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page_idx, page in enumerate(pdf.pages):
            words = page.extract_words(extra_attrs=["size"]) or []
            classe = ""
            for i, w in enumerate(words[:-1]):
                if w["text"].upper() == "CLASSE":
                    classe = words[i + 1]["text"].strip().upper()
                    break
            if not re.fullmatch(r"[1-5](?:[EIM]AS|AS)", classe):
                continue
            day_words = sorted(
                (w for w in words if w["text"].lower() in day_names),
                key=lambda w: w["x0"])
            if len(day_words) < 5:
                continue
            centers = [(w["x0"] + w["x1"]) / 2 for w in day_words]
            spacing = _median([b - a for a, b in zip(centers, centers[1:])])
            col_bounds = [(c - spacing / 2, c + spacing / 2)
                          for c in centers]
            time_words = sorted(
                (w for w in words
                 if re.fullmatch(r"\d{1,2}:\d{2}", w["text"])
                 and (w["x0"] + w["x1"]) / 2 < col_bounds[0][0]),
                key=lambda w: w["top"])
            pairs = [(time_words[i], time_words[i + 1])
                     for i in range(0, len(time_words) - 1, 2)]
            if not pairs:
                continue
            row_centers = [((a["top"] + a["bottom"]) / 2
                            + (b["top"] + b["bottom"]) / 2) / 2
                           for a, b in pairs]
            row_spacing = (_median([b - a for a, b in
                                    zip(row_centers, row_centers[1:])])
                           if len(row_centers) > 1 else 58.0)
            row_bounds = [(c - row_spacing / 2, c + row_spacing / 2)
                          for c in row_centers]
            days: list[list[Lesson]] = [[] for _ in range(6)]
            for day_idx, (x_lo, x_hi) in enumerate(col_bounds):
                for (start_w, end_w), (y_lo, y_hi) in zip(pairs,
                                                          row_bounds):
                    cell = [w for w in words
                            if x_lo <= (w["x0"] + w["x1"]) / 2 < x_hi
                            and y_lo <= (w["top"] + w["bottom"]) / 2 < y_hi
                            and w.get("size", 0) >= 13]
                    if not cell:
                        continue
                    subject = clean(" ".join(
                        w["text"] for w in sorted(
                            cell, key=lambda w: (round(w["top"]),
                                                 w["x0"]))))
                    if not subject or subject.lower() in day_names:
                        continue
                    room = rooms.get(classe, "")
                    days[day_idx].append(Lesson(
                        start_w["text"], end_w["text"], subject, [],
                        [room] if room else [], classe))
            schedule[classe] = {"display": classe, "days": days,
                                "page": page_idx, "serale": True}
    return schedule


def _fetch_pages(urls: list[str]) -> list[tuple[str, str]]:
    """Scarica pagine pubbliche candidate: [(url, html)] riuscite."""
    pages = []
    for url in urls:
        try:
            pages.append((url, fetch(url).text))
        except Exception:
            continue
    return pages


def _candidates_from_pages(pages, prefer, avoid) -> list[str]:
    """Candidati PDF da più pagine, in ordine di punteggio, senza doppioni."""
    out: list[str] = []
    for url, page_html in pages:
        for cand in find_pdf_candidates(page_html, url, prefer=prefer,
                                        avoid=avoid):
            if cand not in out:
                out.append(cand)
    return out


def _discover_from_pages(urls, prefer, avoid):
    """Prova le pagine candidate in ordine e si ferma alla prima che
    contiene link PDF utili: (pagine_riuscite, candidati_pdf)."""
    pages, candidates = [], []
    for url in urls:
        try:
            page_html = fetch(url).text
        except Exception:
            continue
        pages.append(url)
        candidates = find_pdf_candidates(page_html, url, prefer=prefer,
                                         avoid=avoid)
        if candidates:
            break
    return pages, candidates


def discover_sources() -> dict:
    """Riscopre ORA i link pubblici (nessun ID download nel codice).

    Usato dal caricamento orari e da `python bot.py --discover` per
    verificare cosa il bot prenderebbe oggi dal sito."""
    classi_pagine, classi_pdf = _discover_from_pages(
        ORARIO_URLS, prefer=("orario", "class"),
        avoid=("riservat", "docenti", "aule", "serale"))
    if not classi_pdf:  # slug cambiato: cerca dalla home
        extra_pagine, classi_pdf = _discover_from_pages(
            [f"{BASE}/"], prefer=("orario", "class"),
            avoid=("riservat", "docenti", "aule", "serale"))
        classi_pagine += extra_pagine
    aule_pagine, aule_pdf = _discover_from_pages(
        [f"{BASE}/orario-aule/", f"{BASE}/servizi/orario-aule/"],
        prefer=("orario", "aule"),
        avoid=("riservat", "docenti", "class"))
    serale_pagine, serale_pdf = _discover_from_pages(
        SERALE_URLS, prefer=("orario", "class", "serale", "aule"),
        avoid=("riservat", "docenti"))
    if not serale_pdf:
        # Slug cambiato: cerca link "serale" nelle pagine orari/home
        extra: list[str] = []
        for url in classi_pagine + [f"{BASE}/"]:
            try:
                page_html = fetch(url).text
            except Exception:
                continue
            for link in find_page_links(page_html, url, ("serale",)):
                if link not in extra:
                    extra.append(link)
        extra_pagine, serale_pdf = _discover_from_pages(
            extra[:5], prefer=("orario", "class", "serale", "aule"),
            avoid=("riservat", "docenti"))
        serale_pagine += extra_pagine
    return {"classi_pagine": classi_pagine, "classi_pdf": classi_pdf,
            "aule_pagine": aule_pagine, "aule_pdf": aule_pdf,
            "serale_pagine": serale_pagine, "serale_pdf": serale_pdf}

def get_schedule() -> tuple[dict[str, dict], str]:
    """Scarica (cache 1 ora) e parsa i PDF pubblici orario classi
    diurno + corso serale. A ogni refresh i link PDF vengono
    RISCOperti dalle pagine pubbliche: quando la scuola pubblica gli
    orari del nuovo anno con nuovi file/ID, il bot li prende da solo.
    Ogni candidato viene validato parsandolo; se nessuno è valido,
    cached() tiene l'ultimo orario buono."""
    def _load():
        sources = discover_sources()
        schedule: dict[str, dict] = {}
        pdf_url = ""
        for cand in sources["classi_pdf"][:6]:
            try:
                content = fetch(cand).content
                parsed = parse_orario_pdf(content)
            except Exception:
                continue
            if len(parsed) >= 10:  # un vero orario classi ha decine di classi
                schedule, pdf_url = parsed, cand
                _cache["orario_pdf_bytes"] = (time.time(), content)
                _cache["orario_pdf_url"] = (time.time(), cand)
                break
        if not schedule:
            return {}, ""
        # Corso serale: PDF classi + assegnazione aule, entrambi pubblici
        serale_done = False
        try:
            serale_rooms: dict[str, str] = {}
            serale_bytes = None
            parsed_serale: dict = {}
            for cand in sources["serale_pdf"][:6]:
                try:
                    data = fetch(cand).content
                except Exception:
                    continue
                try:
                    found = parse_serale_rooms(data)
                except Exception:
                    found = {}
                if found:
                    serale_rooms = found
                    if serale_bytes:
                        break  # abbiamo classi + aule
                    continue
                if serale_bytes:
                    continue  # classi già trovate, cerco solo le aule
                try:
                    parsed = parse_serale_pdf(data, serale_rooms)
                except Exception:
                    parsed = {}
                if parsed:
                    serale_bytes, parsed_serale = data, parsed
                    if serale_rooms:
                        break
            if serale_bytes and parsed_serale:
                # L'assegnazione aule potrebbe arrivare dopo le classi:
                # se mancano le aule, riparsa con quelle trovate.
                if serale_rooms and not any(
                        lesson.rooms
                        for entry in parsed_serale.values()
                        for lessons in entry["days"] for lesson in lessons):
                    parsed_serale = parse_serale_pdf(serale_bytes,
                                                     serale_rooms)
                if parsed_serale:
                    _cache["serale_pdf_bytes"] = (time.time(), serale_bytes)
                    _cache["last_good_serale"] = (time.time(), parsed_serale)
                    schedule.update(parsed_serale)
                    serale_done = True
        except Exception:
            pass  # il diurno resta utilizzabile anche senza serale
        if not serale_done:
            # Fallback: tieni l'ultimo serale valido letto in precedenza
            last = _cache.get("last_good_serale", (0, None))[1]
            if last:
                schedule.update(last)
        return schedule, pdf_url
    return cached("orario_schedule", 3600, _load)

def find_class_entry(schedule: dict, classe: str):
    """Trova la classe; accetta anche sigle senza suffisso (3EB -> 3EBn)."""
    code = normalise_class(classe)
    if code in schedule:
        return schedule[code], []
    matches = [k for k in schedule if k.startswith(code)] if len(code) >= 3 else []
    if len(matches) == 1:
        return schedule[matches[0]], []
    return None, matches


def teacher_index(schedule: dict) -> dict[str, list[list[Lesson]]]:
    """Codice docente -> lezioni per giorno (lun-sab), da tutte le classi."""
    index: dict[str, list[list[Lesson]]] = {}
    for entry in schedule.values():
        for day_idx, lessons in enumerate(entry["days"]):
            for lesson in lessons:
                for code in lesson.teachers:
                    days = index.setdefault(code.upper(), [[] for _ in range(6)])
                    if lesson not in days[day_idx]:
                        days[day_idx].append(lesson)
    for days in index.values():
        for lessons in days:
            lessons.sort(key=lambda l: (l.start_min, l.classe))
    return index


def _room_text(lesson: Lesson) -> str:
    return " / ".join(u_room(r) for r in lesson.rooms) if lesson.rooms else "aula non indicata"


def _teacher_text(lesson: Lesson) -> str:
    return "+".join(i_teacher(t) for t in lesson.teachers)


def lesson_line(lesson: Lesson, *, classe: bool = False,
                docente: bool = True, aula: bool = True) -> str:
    parts = [f"{esc(lesson.start)}–{esc(lesson.end)} {esc(lesson.subject)}"]
    if classe:
        parts.append(b_class(lesson.classe))
    if docente and lesson.teachers:
        parts.append(_teacher_text(lesson))
    if aula:
        parts.append(_room_text(lesson))
    return " · ".join(parts)


def is_serale_lesson(lesson: Lesson) -> bool:
    """Lezione del corso serale: classe serale (1AS, 3EAS, 3IAS,
    3MAS...) o fascia serale reale dalle 17:05. Serve a non far
    sembrare un'aula libera tutto il giorno quando la sera è
    occupata dal serale (richiesta di Francesca, es. Aula M1-8
    libera fino alle 18:00, poi 3MAS)."""
    if re.fullmatch(r"[1-5](?:EAS|IAS|MAS|AS)",
                    (lesson.classe or "").strip().upper()):
        return True
    return lesson.start_min >= 17 * 60 + 5


def _serale_tag(lesson: Lesson) -> str:
    return " 🌙 corso serale" if is_serale_lesson(lesson) else ""


def _next_lesson(days: list[list[Lesson]], now: datetime,
                 after_min: int | None = None):
    """Prossima lezione da adesso in poi. Ritorna (offset_giorni, Lesson)."""
    minute = now.hour * 60 + now.minute if after_min is None else after_min
    for offset in range(0, 8):
        day = now + timedelta(days=offset)
        wd = day.weekday()
        if wd > 5:
            continue
        for lesson in days[wd]:
            if offset == 0 and lesson.start_min <= minute:
                continue
            return offset, lesson
    return None


def _when_label(offset: int, now: datetime) -> str:
    if offset == 0:
        return "oggi"
    if offset == 1:
        return "domani"
    return DAYS_IT[(now + timedelta(days=offset)).weekday()]


def _now_and_next(days: list[list[Lesson]], now: datetime, *,
                  classe: bool = False, docente: bool = True,
                  aula: bool = True, project_busy=None) -> list[str]:
    """Blocchi Adesso / Ora successiva per una settimana tipo (lun-sab).

    project_busy: occupazioni di oggi da progetti pubblici in
    quell'aula (dict con start_min/end_min/start/end/name/numero/
    url), solo per chi c'è in aula/palestra/LTO. Se un progetto
    occupa l'aula adesso o più tardi oggi, va detto: l'aula non è
    libera solo perché non c'è lezione in orario."""
    wd = now.weekday()
    minute = now.hour * 60 + now.minute
    projects = sorted(project_busy or [],
                      key=lambda p: (p["start_min"], p["end_min"]))
    proj_now = [p for p in projects
                if p["start_min"] <= minute < p["end_min"]]
    proj_later = [p for p in projects if p["start_min"] > minute]
    lines: list[str] = []
    current: list[Lesson] = []
    if wd <= 5:
        current = [l for l in days[wd]
                   if l.start_min <= minute < l.end_min]
    if current:
        head = f"Adesso ({current[0].start}–{current[0].end}):"
        if len(current) == 1:
            lines.append(head + " " + lesson_line(
                current[0], classe=classe, docente=docente, aula=aula).split(" ", 1)[1]
                + (_serale_tag(current[0]) if classe else ""))
        else:
            lines.append(head)
            for lesson in current:
                lines.append("• " + lesson_line(
                    lesson, classe=classe, docente=docente, aula=aula).split(" ", 1)[1]
                    + (_serale_tag(lesson) if classe else ""))
        for proj in proj_now:
            lines.append("🧩 Anche progetto pubblico in aula: "
                         + _project_label(proj))
        after = max(l.end_min for l in current) - 1
        nxt = _next_lesson(days, now, after_min=after)
    else:
        if proj_now:
            for proj in proj_now:
                lines.append("Adesso: occupata da progetto pubblico "
                             + _project_label(proj))
        elif wd == 6:
            lines.append("Adesso: domenica, niente lezioni.")
        elif not days[wd]:
            if proj_later and classe:
                lines.append(
                    "Adesso: libera fino alle "
                    f"{esc(proj_later[0]['start'])}, poi occupata da "
                    "progetto pubblico.")
            else:
                lines.append("Adesso: niente lezioni oggi.")
        elif minute < days[wd][0].start_min:
            if proj_later and classe and \
                    proj_later[0]["start_min"] < days[wd][0].start_min:
                lines.append(
                    "Adesso: libera fino alle "
                    f"{esc(proj_later[0]['start'])}, poi occupata da "
                    "progetto pubblico.")
            elif classe and is_serale_lesson(days[wd][0]):
                lines.append(
                    "Adesso: libera fino alle "
                    f"{esc(days[wd][0].start)}, poi occupata dal serale.")
            else:
                lines.append("Adesso: lezioni non ancora iniziate.")
        elif minute >= days[wd][-1].end_min:
            if proj_later and classe:
                lines.append(
                    "Adesso: lezioni finite, libera fino alle "
                    f"{esc(proj_later[0]['start'])}, poi occupata da "
                    "progetto pubblico.")
            else:
                lines.append(f"Adesso: lezioni finite alle {esc(days[wd][-1].end)}.")
        else:
            prev = [l for l in days[wd] if l.end_min <= minute]
            nxt_today = [l for l in days[wd] if l.start_min > minute]
            gap = ""
            if proj_later and classe and (not nxt_today or
                    proj_later[0]["start_min"] < nxt_today[0].start_min):
                gap = (f" (libera fino alle {esc(proj_later[0]['start'])}, "
                       "poi occupata da progetto pubblico)")
            elif nxt_today and classe and is_serale_lesson(nxt_today[0]):
                gap = (f" (libera fino alle {esc(nxt_today[0].start)}, "
                       "poi occupata dal serale)")
            elif prev and nxt_today:
                gap = f" (pausa fino alle {esc(nxt_today[0].start)})"
            lines.append(f"Adesso: nessuna lezione{gap}.")
        nxt = _next_lesson(days, now)
    # Progetto più tardi oggi: riga con nome/orari/circolare, in
    # ordine cronologico rispetto alla prossima lezione di oggi.
    proj_lines = ["🧩 Poi occupata da progetto pubblico "
                  + _project_label(p) for p in proj_later]
    proj_before_next = bool(
        proj_lines and nxt and (nxt[0] > 0
        or proj_later[0]["start_min"] < nxt[1].start_min))
    if proj_before_next:
        lines += proj_lines
        proj_lines = []
    if nxt:
        offset, first = nxt
        # Tutte le lezioni che iniziano a quell'ora quel giorno
        group_day = (now + timedelta(days=offset)).weekday()
        group = [l for l in days[group_day]
                 if l.start_min == first.start_min]
        label = "Ora successiva"
        when = "" if offset == 0 else f"{_when_label(offset, now)} "
        head = f"{label} ({when}{first.start}–{first.end}):"
        if len(group) == 1:
            lines.append(head + " " + lesson_line(
                group[0], classe=classe, docente=docente, aula=aula).split(" ", 1)[1]
                + (_serale_tag(group[0]) if classe else ""))
        else:
            lines.append(head)
            for lesson in group:
                lines.append("• " + lesson_line(
                    lesson, classe=classe, docente=docente, aula=aula).split(" ", 1)[1]
                    + (_serale_tag(lesson) if classe else ""))
    else:
        lines.append("Ora successiva: nessuna altra lezione in settimana.")
    lines += proj_lines
    return lines


FOOTER_ORARIO = ""  # niente disclaimer ripetuto: chiesto da Francesca


def _resolve(schedule, pdf_url):
    if schedule is None:
        schedule, pdf_url = get_schedule()
    return schedule, pdf_url


def format_dove_classe(classe: str, now: datetime | None = None,
                       schedule=None, pdf_url: str = "",
                       circolari=None) -> str:
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not schedule:
        return SITE_DOWN
    entry, matches = find_class_entry(schedule, classe)
    if entry is None:
        if matches:
            opts = " ".join(b_class(schedule[m]["display"]) for m in matches)
            return f"Quale classe? {opts}"
        return class_not_found_text(classe, schedule)
    lines = [f"📍 {b_class(entry['display'])} — {DAYS_IT[now.weekday()].lower() if now.weekday() <= 5 else 'domenica'} {now:%H:%M}"
             + (" · 🌙 serale" if entry.get("serale") else "")]
    banner = suspension_banner(now.date(), "oggi",
                               serale=bool(entry.get("serale")))
    if banner:
        lines.append(banner)
        nxt = _next_lesson_on_or_after(
            entry["days"], now.date() + timedelta(days=1),
            serale=bool(entry.get("serale")))
        if nxt:
            when, lesson = nxt
            lines.append(f"Prossima lezione {_date_label(when)}: "
                         + lesson_line(lesson))
        return "\n".join(lines)
    lines += _outing_banner(entry["display"], now, circolari)
    lines += _now_and_next(entry["days"], now)
    return "\n".join(lines)


def format_orario(classe: str, giorno: str = "",
                  now: datetime | None = None,
                  schedule=None, pdf_url: str = "") -> str:
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not re.fullmatch(r"[1-5][A-Za-z]{2,3}", (classe or "").strip()):  # anche serali 1AS/3EAS
        if find_class_like_token(classe):
            return class_not_found_text(classe, schedule)
        return f"Es. /orario {b_class('4MB')} lunedi"
    if not schedule:
        return SITE_DOWN
    entry, matches = find_class_entry(schedule, classe)
    if entry is None:
        if matches:
            opts = " ".join(b_class(schedule[m]["display"]) for m in matches)
            return f"Quale classe? {opts}"
        return class_not_found_text(classe, schedule)
    day_idx = parse_day(giorno, now) if giorno else None
    if giorno and day_idx is None:
        return f"Giorno non capito. Es. /orario {b_class('4MB')} lunedi"
    if day_idx == 6:
        return f"📚 {b_class(entry['display'])} — Domenica: niente lezioni."
    if day_idx is not None:
        # Giornata singola in testo breve ora per ora ("oggi 4MB"):
        # inolrabile senza immagine, ore libere incluse.
        lines = [f"📚 {b_class(entry['display'])} — {DAYS_IT[day_idx]}"]
        target = _date_for_day_token(giorno, now)
        banner = (suspension_banner(
            target, _date_label(target),
            serale=bool(entry.get("serale"))) if target else "")
        if banner:
            lines.append(banner)
            lines.append(f"Orario teorico del "
                         f"{DAYS_IT[day_idx].lower()}:")
        lines += _day_text_lines(entry["days"], day_idx,
                                 bool(entry.get("serale")))
        return "\n".join(lines)
    lines = [f"📚 Orario {b_class(entry['display'])}"]
    for idx in range(6):
        lines.append("")
        lines.append(f"<b>{esc(DAYS_IT[idx])}</b>")
        lessons = entry["days"][idx]
        if not lessons:
            lines.append("Niente lezioni")
        for lesson in lessons:
            lines.append(lesson_line(lesson))
    if pdf_url:
        lines.append(a_link(pdf_url, "PDF completo"))
    return "\n".join(lines)


@dataclass
class Reply:
    text: str = ""
    photo: bytes | None = None
    caption: str = ""
    # Documenti Telegram: lista di (bytes, filename, caption)
    documents: list = field(default_factory=list)
    # Messaggio da inoltrare SOLO all'amministratrice (segnalazioni)
    admin_message: str = ""


def render_class_image(classe: str, schedule=None, pdf_url: str = "",
                       pdf_bytes: bytes | None = None) -> Reply:
    """Foto Telegram della pagina orario della classe, ritagliata sulla
    tabella (alta risoluzione, leggibile su telefono)."""
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not schedule:
        return Reply(text=SITE_DOWN)
    entry, matches = find_class_entry(schedule, classe)
    if entry is None:
        if matches:
            opts = " ".join(b_class(schedule[m]["display"]) for m in matches)
            return Reply(text=f"Quale classe? {opts}")
        return Reply(text=class_not_found_text(classe, schedule))
    serale = bool(entry.get("serale"))
    if serale:
        # Per le classi serali serve il PDF serale, non quello diurno
        cached_bytes = _cache.get("serale_pdf_bytes")
        pdf_bytes = cached_bytes[1] if cached_bytes else None
    elif pdf_bytes is None:
        cached_bytes = _cache.get("orario_pdf_bytes")
        pdf_bytes = cached_bytes[1] if cached_bytes else None
    if pdf_bytes is None and pdf_url and not serale:
        try:
            pdf_bytes = fetch(pdf_url).content
        except Exception:
            pdf_bytes = None
    if not pdf_bytes:
        return Reply(text=format_orario(classe, schedule=schedule,
                                        pdf_url=pdf_url))
    try:
        import pymupdf
        doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        page = doc[entry.get("page", 0)]
        # Ritaglio: nome classe + tabella, senza margini/header/footer.
        clip = (pymupdf.Rect(25, 105, 575, 585) if serale
                else pymupdf.Rect(12, 47, 545, 568))
        pix = page.get_pixmap(matrix=pymupdf.Matrix(3, 3), clip=clip)
        png = pix.tobytes("png")
    except Exception:
        return Reply(text=format_orario(classe, schedule=schedule,
                                        pdf_url=pdf_url))
    caption = f"Orario {b_class(entry['display'])}"
    if serale:
        caption += f" · 🌙 serale\n{a_link(SERALE_URL, 'PDF serale')}"
    elif pdf_url:
        caption += f"\n{a_link(pdf_url, 'PDF completo')}"
    return Reply(photo=png, caption=caption)


# Regola codice docente spiegata da Francesca: il codice sono le prime
# 4 lettere del cognome (Luzzana->LUZZ, Muzzupappa->MUZZ, Barbera->BARB);
# se due docenti hanno lo stesso cognome: 3 lettere del cognome +
# iniziale del nome. La regola serve a ricavare il codice da un cognome
# anche quando la mappa pubblica cognome->codice non è leggibile
# (Orario Aule riservato): nessuna mappa da documenti riservati è
# incorporata nel codice, i codici devono esistere negli orari pubblici.
def surname_letters(surname: str) -> str:
    """Cognome normalizzato per la regola: niente accenti, apostrofi,
    spazi o trattini (D'Angelo->DANGELO, De Luca->DELUCA, Città->CITTA)."""
    return re.sub(r"[^A-Z]", "", strip_accents(surname or "").upper())


def derive_teacher_code(surname: str) -> str:
    """Prime 4 lettere del cognome; '' se il cognome è più corto."""
    letters = surname_letters(surname)
    return letters[:4] if len(letters) >= 4 else ""


def teacher_rule_candidates(query: str, codes, surnames=None) -> list[str]:
    """Codici compatibili con un cognome secondo la regola, tra quelli
    presenti negli orari pubblici: prima il codice derivato (prime 4
    lettere), poi le varianti omonimi (3 lettere + iniziale nome).
    Esclude i codici che la mappa pubblica assegna a un altro cognome.
    Cognome di 3 lettere: solo varianti 3+iniziale. Più corto: nessuno."""
    codes = set(codes)
    smap = surnames or {}
    surname_key = strip_accents((query or "").strip()).lower()
    exact = sorted(smap.get(surname_key, set()) & codes)
    if exact:
        return exact
    letters = surname_letters(query)
    if len(letters) < 3:
        return []
    known_other = {code for name, cs in smap.items()
                   if name != surname_key for code in cs}
    derived = derive_teacher_code(query)
    out = []
    if derived and derived in codes and derived not in known_other:
        out.append(derived)
    variants = sorted(c for c in codes
                      if c[:3] == letters[:3] and c != derived
                      and c not in known_other)
    return out + variants


def _teacher_ambiguous_error(raw: str, candidates: list[str]) -> str:
    codes = " ".join(i_teacher(c) for c in candidates)
    return (f"{i_teacher(raw.title())}: più codici {codes}.\n"
            f"Scrivi iniziale nome (es. {esc(raw.title())} M) o codice esatto.")


def resolve_teacher(query: str, schedule: dict, surnames=None):
    """(codice, etichetta, errore) per cognome o codice docente.

    Solo dati pubblici: codice diretto, cognome->codice dall'incrocio
    orario classi + orario aule quando leggibile, oppure codice
    ricavato dalla regola (prime 4 lettere del cognome; omonimi:
    3 lettere + iniziale nome) se esiste negli orari pubblici.
    Omonimi e cognomi non trovati danno un errore testuale che elenca
    i codici compatibili e chiede iniziale del nome o codice esatto,
    senza inventare corrispondenze."""
    index = teacher_index(schedule)
    raw = (query or "").strip()
    code = re.sub(r"[^A-Za-z]", "", raw).upper()
    surname_key = strip_accents(raw).lower()
    smap = surnames if surnames is not None else get_surname_map(schedule)
    confirmed = TEACHER_SURNAMES.get(surname_key)
    if confirmed:
        return confirmed.upper(), f"{raw.title()} ({confirmed.upper()})", ""
    # Cognome + iniziale/nome per gli omonimi: "Corna M", "Corna Mario"
    tokens = re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ']+", raw)
    if len(tokens) >= 2 and len(surname_letters(tokens[0])) >= 3:
        surname_part = " ".join(tokens[:-1])
        initial = surname_letters(tokens[-1])[:1]
        cand = surname_letters(surname_part)[:3] + initial
        derived = derive_teacher_code(surname_part)
        ambiguous = len(smap.get(
            strip_accents(surname_part).lower(), set())) > 1
        if cand in index and (len(tokens[-1]) == 1 or ambiguous
                              or derived not in index):
            return cand, f"{surname_part.title()} ({cand})", ""
        if len(tokens[-1]) == 1 and cand not in index \
                and derived in index:
            # Es. "Barbera M": BARM non esiste, il codice in orario è
            # quello delle prime 4 lettere (BARB). Rispondi con quello
            # dichiarandolo, invece di richiedere l'iniziale in loop.
            return derived, f"{surname_part.title()} ({derived})", ""
    if code in index and len(code) == 4 and len(tokens) == 1:
        # Codice diretto: cerca anche il cognome, se ricavato dai dati pubblici
        names = sorted(k.title() for k, v in smap.items() if code in v)
        label = f"{names[0]} ({code})" if len(names) == 1 else code
        return code, label, ""
    codes = sorted(smap.get(surname_key, set()))
    if len(codes) == 1:
        return codes[0], f"{raw.title()} ({codes[0]})", ""
    if len(codes) > 1:
        return "", "", _teacher_ambiguous_error(raw, codes)
    # Cognome non in mappa pubblica: prova la regola di Francesca
    candidates = teacher_rule_candidates(raw, index.keys(), smap)
    if len(candidates) == 1:
        cand = candidates[0]
        derived = derive_teacher_code(raw)
        return cand, f"{raw.title()} ({cand})", ""
    if len(candidates) > 1:
        return "", "", _teacher_ambiguous_error(raw, candidates)
    derived = derive_teacher_code(raw)
    hint = f" Codice atteso {i_teacher(derived)}, non in orario." if derived else ""
    # Typo cognome: suggerisci solo se un unico cognome pubblico è
    # molto vicino; non rispondere come se fosse quel docente.
    close_surname = _close_unique(
        surname_key, list(smap.keys()) + list(TEACHER_SURNAMES.keys())) \
        if len(surname_key) >= 5 else ""
    if close_surname:
        hint += (f" Forse intendevi "
                 f"{i_teacher(close_surname.title())}? "
                 f"Scrivi {esc(close_surname.title())}.")
    return "", "", (f"Docente {i_teacher(raw)} non trovato, controlla "
                    f"il cognome.{hint} Codice docente: prime 4 lettere "
                    f"del cognome, es. {i_teacher('Luzzana')} → "
                    f"{i_teacher('LUZZ')}\n"
                    "Se non era un cognome, scrivi comandi o aiuto "
                    "per leggere i comandi.")


def render_teacher_image(query: str, schedule=None, pdf_url: str = "",
                         surnames=None) -> Reply:
    """Foto Telegram con la tabella settimanale del docente, generata
    dai dati pubblici incrociati. L'Orario Docenti ufficiale è riservato
    e non viene usato."""
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not schedule:
        return Reply(text=SITE_DOWN)
    code, label, error = resolve_teacher(query, schedule, surnames=surnames)
    if error:
        return Reply(text=error)
    days = teacher_index(schedule)[code]
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        return Reply(text=f"Orario {i_teacher(label)}: immagine non disponibile ora.")
    def font(size: int, bold: bool = False):
        for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSans"
                     + ("-Bold" if bold else "") + ".ttf",
                     "/usr/share/fonts/truetype/noto/NotoSans"
                     + ("-Bold" if bold else "-Regular") + ".ttf"):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
        try:
            return ImageFont.load_default(size=size)
        except TypeError:
            return ImageFont.load_default()
    width, height = 1920, 1280
    img = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(img)
    title_f, head_f, cell_f, small_f = (font(54, True), font(36, True),
                                        font(30), font(26))
    draw.text((40, 28), f"Orario {label}", fill="#10243e", font=title_f)
    draw.text((40, 98), "Ricostruito dagli orari pubblici (classi + aule) "
                        "del sito ITIS P. Paleocapa",
              fill="#44566b", font=small_f)
    left, top = 40, 150
    time_w = 190
    col_w = (width - left * 2 - time_w) // 6
    head_h, row_h = 64, 158
    # Intestazione giorni
    draw.rectangle([left, top, left + time_w, top + head_h],
                   fill="#10243e")
    draw.text((left + 16, top + 12), "Ora", fill="white", font=head_f)
    for d, name in enumerate(DAYS_IT):
        x = left + time_w + d * col_w
        draw.rectangle([x, top, x + col_w, top + head_h], fill="#10243e")
        draw.text((x + 16, top + 12), name, fill="white", font=head_f)
    def wrap(text: str, fnt, max_w: int) -> list[str]:
        lines, cur = [], ""
        for word in text.split():
            trial = f"{cur} {word}".strip()
            if draw.textlength(trial, font=fnt) <= max_w or not cur:
                cur = trial
            else:
                lines.append(cur)
                cur = word
        if cur:
            lines.append(cur)
        return lines
    for slot, (start_h, end_h) in enumerate(HOUR_SLOTS):
        y = top + head_h + slot * row_h
        fill = "#eef3f8" if slot % 2 == 0 else "white"
        draw.rectangle([left, y, width - left, y + row_h], fill=fill)
        draw.text((left + 16, y + 18), f"{slot + 1}ª ora",
                  fill="#10243e", font=head_f)
        draw.text((left + 16, y + 72), f"{start_h}:00–{end_h}:00",
                  fill="#44566b", font=small_f)
        for d in range(6):
            x = left + time_w + d * col_w
            lessons = [l for l in days[d]
                       if l.start_min < end_h * 60
                       and l.end_min > start_h * 60]
            ty = y + 12
            for lesson in lessons:
                room = " / ".join(lesson.rooms) if lesson.rooms else ""
                for text, fnt, colour in (
                        (lesson.classe, head_f, "#10243e"),
                        (lesson.subject, cell_f, "#10243e"),
                        (room, small_f, "#44566b")):
                    for line in wrap(text, fnt, col_w - 28)[:2]:
                        if ty < y + row_h - 34:
                            draw.text((x + 14, ty), line, fill=colour,
                                      font=fnt)
                        ty += 38 if fnt is head_f else 34
                ty += 6
    # Griglia
    for x in [left, left + time_w] + [left + time_w + d * col_w
                                      for d in range(1, 7)]:
        draw.line([x, top, x, top + head_h + 6 * row_h],
                  fill="#9db2c6", width=2)
    draw.line([width - left, top, width - left,
               top + head_h + 6 * row_h], fill="#9db2c6", width=2)
    for slot in range(8):
        y = top + (head_h if slot else 0) + max(slot - 1, 0) * row_h
        draw.line([left, y, width - left, y], fill="#9db2c6", width=2)
    draw.text((40, height - 52),
              "Celle vuote = ora libera nell'orario ufficiale. "
              "Variazioni giornaliere e sostituzioni non sono incluse.",
              fill="#44566b", font=small_f)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    caption = f"Orario {i_teacher(label)}"
    return Reply(photo=buf.getvalue(), caption=caption)


def extract_teacher_orario_query(text: str) -> str:
    """Da 'orario Luzzana' / 'mandami l'orario della Luzzana' /
    'orario prof De Luca' estrae cognome o codice docente."""
    tokens = re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ']+",
                        (text or "").replace("l'", " ").replace("L'", " "))
    drop = {"orario", "mandami", "inviami", "foto", "immagine", "della",
            "del", "dello", "di", "prof", "professore", "professoressa",
            "docente", "insegnante", "l", "la", "il", "lo", "le"}
    useful = [t for t in tokens if strip_accents(t).lower() not in drop]
    return " ".join(useful).strip()


def _levenshtein(a: str, b: str) -> int:
    if abs(len(a) - len(b)) > 2:
        return 99
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                           prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def surname_candidates(surname: str, codes, surnames=None) -> list[str]:
    """Codici compatibili con un cognome secondo la regola di Francesca
    (prime 4 lettere; omonimi 3 lettere + iniziale nome), tra quelli
    presenti negli orari pubblici. Vedi teacher_rule_candidates."""
    return teacher_rule_candidates(surname, codes, surnames)


def format_dove_docente(query: str, now: datetime | None = None,
                        schedule=None, pdf_url: str = "",
                        surnames=None) -> str:
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not schedule:
        return SITE_DOWN
    index = teacher_index(schedule)
    raw = (query or "").strip()
    day_label = DAYS_IT[now.weekday()] if now.weekday() <= 5 else "Domenica"
    code, label, error = resolve_teacher(raw, schedule, surnames=surnames)
    banner = suspension_banner(now.date(), "oggi")
    if code:
        lines = [f"📍 {i_teacher(label)} — {day_label.lower()} {now:%H:%M}"]
        if banner:
            lines.append(banner)
            nxt = _next_lesson_on_or_after(
                index[code], now.date() + timedelta(days=1))
            if nxt:
                when, lesson = nxt
                lines.append(f"Prossima lezione {_date_label(when)}: "
                             + lesson_line(lesson, classe=True,
                                           docente=False))
            return "\n".join(lines)
        lines += _now_and_next(index[code], now, classe=True, docente=False)
        return "\n".join(lines)
    # Omonimi / più codici compatibili con la regola: elencali con la
    # risposta di ciascuno e chiedi iniziale del nome o codice esatto.
    smap = surnames if surnames is not None else get_surname_map(schedule)
    candidates = teacher_rule_candidates(raw, index.keys(), smap)
    if len(candidates) <= 1:
        return error
    lines = [f"{i_teacher(raw.title())}: più codici. Scrivi iniziale nome o codice esatto."]
    if banner:
        lines.append(banner)
    for cand in candidates[:3]:
        lines.append("")
        lines.append(f"• {i_teacher(raw.title() + ' (' + cand + ')')} — {day_label} {now:%H:%M}")
        if banner:
            nxt = _next_lesson_on_or_after(
                index[cand], now.date() + timedelta(days=1))
            if nxt:
                when, lesson = nxt
                lines.append(f"Prossima lezione {_date_label(when)}: "
                             + lesson_line(lesson, classe=True,
                                           docente=False))
        else:
            lines += _now_and_next(index[cand], now, classe=True,
                                   docente=False)
    if len(candidates) > 3:
        lines.append("")
        lines.append("Altri: " + " ".join(i_teacher(c) for c in candidates[3:8]))
    return "\n".join(lines)


def parse_day(token: str, now: datetime) -> int | None:
    t = strip_accents((token or "").strip().lower())
    if t in ("oggi",):
        return now.weekday()
    if t in ("domani",):
        return (now + timedelta(days=1)).weekday()
    if t in ("dopodomani",):
        return (now + timedelta(days=2)).weekday()
    return DAY_ALIASES.get(t)


CLASS_QUERY_RE = re.compile(r"\b([1-5])\s*[-^]?\s*((?:[EIM]AS)|AS|[EIMT][A-F][a-z]?)\b",
                            re.IGNORECASE)


def find_class_in_text(text: str) -> str:
    m = CLASS_QUERY_RE.search(text or "")
    return f"{m.group(1)}{m.group(2).upper()}" if m else ""


TEACHER_STOPWORDS = {
    "dove", "sta", "stanno", "trova", "trovano", "prof", "professore",
    "professoressa", "docente", "insegnante", "classe", "aula", "orario",
    "adesso", "ora", "oggi", "domani", "dopodomani", "che", "chi", "il",
    "la", "lo", "le", "di", "in", "a", "e", "per", "con", "cercami",
    "dimmi", "va", "vanno", "alla", "alle", "serale", "prima", "seconda",
    "tempo", "fa", "come", "quando", "perche", "cosa",
    "terza", "quarta", "quinta", "sesta",
}


def find_teacher_in_text(text: str) -> str:
    """Estrae un possibile cognome/codice docente da un messaggio libero.
    Tiene cognomi doppi (De Luca), nome per gli omonimi (Corna Mario)
    e iniziale del nome (Corna M)."""
    tokens = re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ']+", text or "")
    useful = [t for t in tokens
              if strip_accents(t).lower() not in TEACHER_STOPWORDS
              and strip_accents(t).lower() not in DAY_ALIASES
              and len(t) >= 2]
    if not useful:
        return ""
    low = strip_accents(text or "").lower()
    # Messaggio breve (solo cognome/codice) oppure con parole chiave docente
    if len(tokens) <= 3 or any(k in low for k in
                               ("prof", "docente", "insegnante", "dove")):
        if tokens and len(tokens[-1]) == 1 and len(useful) >= 1 \
                and strip_accents(tokens[-1]).lower() not in DAY_ALIASES:
            return f"{useful[-1]} {tokens[-1].upper()}"
        return " ".join(useful[-2:])
    return ""



# ---------- Docente/classe a un'ora e giorno precisi ----------
# Esempi di Francesca: "Luzzana 1 ora lunedì" (dove va la Luzzana lunedì
# alla prima ora), "5mb 2 ora mercoledì". Senza giorno = oggi.

def parse_slot_query(text: str, now: datetime) -> dict | None:
    """Estrae ora di lezione + giorno da una frase libera.

    Ritorna None se non c'è un'ora precisa: "1 ora", "1ª ora",
    "prima ora", "alla prima", "alle 8", "ore 11", con giorno
    (lunedì...sabato, oggi, domani) o senza (= oggi)."""
    low = strip_accents(text or "").lower().replace("ª", "a").replace("°", " ")
    serale = "serale" in low
    slot = None
    clock_min = None
    m = re.search(r"\b([1-6])\s*a?\s+ora\b", low)
    if m:
        slot = int(m.group(1)) - 1
    if slot is None:
        m = re.search(r"\b(prima|seconda|terza|quarta|quinta|sesta)\s+ora\b",
                      low)
        if m:
            slot = {"prima": 1, "seconda": 2, "terza": 3, "quarta": 4,
                    "quinta": 5, "sesta": 6}[m.group(1)] - 1
    if slot is None:
        m = re.search(r"\balla\s+(prima|seconda|terza|quarta|quinta|sesta)\b",
                      low)
        if m:
            slot = {"prima": 1, "seconda": 2, "terza": 3, "quarta": 4,
                    "quinta": 5, "sesta": 6}[m.group(1)] - 1
    if slot is None:
        m = re.search(r"\b([1-6])a\b", low)  # "1ª" senza la parola ora
        if m:
            slot = int(m.group(1)) - 1
    if slot is None:
        m = re.search(r"\b(?:alle|ore|h)\s*(\d{1,2})(?::(\d{2}))?\b", low)
        if m:
            hour = int(m.group(1))
            minute = hour * 60 + int(m.group(2) or 0)
            if 17 * 60 <= minute < 22 * 60 + 35:
                starts = [17 * 60 + 5, 18 * 60, 18 * 60 + 55,
                          19 * 60 + 50, 20 * 60 + 45, 21 * 60 + 40]
                slot = max(i for i, st in enumerate(starts)
                           if minute >= st)
                serale = True
            elif 8 <= hour <= 13 and not serale:
                slot = hour - 8
            elif 14 <= hour <= 16 and not serale:
                # Pomeriggio: niente ora di lezione, ma progetti
                # pubblici possono occupare l'aula (es. alle 15:30).
                slot = hour - 8
                clock_min = minute
    if slot is None:
        return None
    # Giorno: nome, oggi/domani/dopodomani, oppure oggi di default
    day_idx = now.weekday()
    day_label = "oggi"
    if "dopodomani" in low:
        day_idx = (now + timedelta(days=2)).weekday()
        day_label = "dopodomani"
    elif "domani" in low:
        day_idx = (now + timedelta(days=1)).weekday()
        day_label = "domani"
    elif "oggi" in low:
        day_label = "oggi"
    else:
        for name, idx in DAY_ALIASES.items():
            if re.search(rf"\b{name}\b", low):
                day_idx = idx
                day_label = DAYS_IT[idx] if idx <= 5 else "Domenica"
                break
    # Data reale di quel giorno (prossima occorrenza): serve per dire
    # se cade in sospensione/festività.
    target = _date_for_day_token(
        day_label if day_label in ("oggi", "domani", "dopodomani")
        else DAYS_IT[day_idx] if day_idx <= 5 else "domenica", now)
    out = {"slot": slot, "day_idx": day_idx, "day_label": day_label,
           "serale": serale, "date": target}
    if clock_min is not None:
        out["clock_min"] = clock_min
    return out


def extract_slot_teacher(text: str) -> str:
    """Cognome/codice docente da 'Luzzana 1 ora lunedì' /
    'dove va la Luzzana lunedì alla prima ora?' (anche cognomi doppi)."""
    tokens = re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ']+", text or "")
    useful = [t for t in tokens
              if strip_accents(t).lower() not in TEACHER_STOPWORDS
              and strip_accents(t).lower() not in DAY_ALIASES]
    return " ".join(useful).strip()


def _slot_range(slot: int, serale: bool) -> tuple[int, int, str, str]:
    if serale:
        start_txt, end_txt = SERALE_SLOTS[slot]
        sh, sm = start_txt.split(":")
        eh, em = end_txt.split(":")
        return (int(sh) * 60 + int(sm), int(eh) * 60 + int(em),
                start_txt, end_txt)
    if slot >= len(HOUR_SLOTS):
        # Pomeriggio (14-16): fascia oraria generica, i progetti
        # pubblici possono occupare l'aula anche fuori lezione.
        start_h = slot + 8
        return start_h * 60, (start_h + 1) * 60, f"{start_h}:00", \
            f"{start_h + 1}:00"
    start_h, end_h = HOUR_SLOTS[slot]
    return start_h * 60, end_h * 60, f"{start_h}:00", f"{end_h}:00"


def _next_after_slot(days: list[list[Lesson]], day_idx: int,
                     after_min: int):
    """Prossima lezione dopo quell'ora, stesso giorno o giorni dopo.
    Ritorna (giorno_idx, Lesson) oppure None."""
    for offset in range(0, 8):
        idx = (day_idx + offset) % 7
        if idx > 5:
            continue
        for lesson in days[idx]:
            if offset == 0 and lesson.start_min < after_min:
                continue
            return idx, lesson
    return None


def _slot_answer_lines(days: list[list[Lesson]], q: dict, *,
                       classe: bool = False,
                       docente: bool = True, aula: bool = True,
                       project_busy=None) -> list[str]:
    """Righe 'a quell'ora: ...' oppure 'ora libera + prossima lezione'.

    project_busy: occupazioni di quel giorno da progetti pubblici
    in quell'aula; se occupano a quell'ora o più tardi quel giorno
    va detto con nome/orari/circolare, senza dire "libera"."""
    slot, day_idx = q["slot"], q["day_idx"]
    start_min, end_min, start_txt, end_txt = _slot_range(slot, q["serale"])
    if q.get("clock_min") is not None:
        start_min = q["clock_min"]
        end_min = start_min + 1
        start_txt = f"{start_min // 60}:{start_min % 60:02d}"
        head = f"alle {start_txt}"
    else:
        head = f"{slot + 1}ª ora" + (" serale" if q["serale"] else "") \
            + f" ({start_txt}–{end_txt})"
    projects = sorted(project_busy or [],
                      key=lambda p: (p["start_min"], p["end_min"]))
    proj_here = [p for p in projects
                 if p["start_min"] < end_min and p["end_min"] > start_min]
    proj_later = [p for p in projects if p["start_min"] >= end_min]
    lessons = []
    if day_idx <= 5:
        lessons = [l for l in days[day_idx]
                   if l.start_min < end_min and l.end_min > start_min]
    if lessons:
        lines = [f"{head}:"]
        for lesson in lessons:
            lines.append("• " + lesson_line(
                lesson, classe=classe, docente=docente, aula=aula).split(" ", 1)[1]
                + (_serale_tag(lesson)
                   if classe and not q["serale"] else ""))
        for proj in proj_here:
            lines.append("🧩 Anche progetto pubblico in aula: "
                         + _project_label(proj))
        for proj in proj_later:
            lines.append("🧩 Poi occupata da progetto pubblico "
                         + _project_label(proj))
        return lines
    if proj_here:
        lines = [f"{head}: occupata da progetto pubblico "
                 + _project_label(proj_here[0])]
        for proj in proj_here[1:]:
            lines.append("🧩 Anche progetto pubblico in aula: "
                         + _project_label(proj))
    else:
        lines = [f"{head}: libera."]
    nxt = _next_after_slot(days, day_idx, end_min)
    proj_lines = ["🧩 Poi occupata da progetto pubblico "
                  + _project_label(p) for p in proj_later]
    if nxt:
        idx, lesson = nxt
        when = DAYS_IT[idx].lower() if idx != day_idx else "quel giorno"
        if proj_later and classe and (idx != day_idx or
                proj_later[0]["start_min"] < lesson.start_min):
            if not proj_here:
                lines.append(
                    f"Libera fino alle {esc(proj_later[0]['start'])}, "
                    "poi occupata da progetto pubblico quel giorno.")
            lines += proj_lines
            proj_lines = []
            lines.append(f"Ora successiva {when}: " + lesson_line(lesson, classe=classe, docente=docente, aula=aula))
        elif classe and is_serale_lesson(lesson) and not q["serale"] \
                and not proj_here:
            # Aula libera di giorno ma occupata la sera dal serale:
            # dichiararlo, non farla sembrare libera tutto il giorno.
            lines.append(
                f"Libera fino alle {esc(lesson.start)}, poi occupata "
                f"dal serale {when}: "
                + lesson_line(lesson, classe=classe, docente=docente,
                              aula=aula))
        else:
            lines.append(f"Ora successiva {when}: " + lesson_line(lesson, classe=classe, docente=docente, aula=aula))
    elif classe and not q["serale"] and day_idx <= 4 and not proj_later:
        lines.append("Ora successiva: nessuna altra lezione in "
                     "settimana. Nessuna occupazione serale quel giorno.")
    else:
        lines.append("Ora successiva: nessuna altra lezione in settimana.")
    lines += proj_lines
    return lines


def _slot_suspension_lines(q: dict, serale: bool = False) -> list[str]:
    """Banner se il giorno chiesto (data reale) è in sospensione:
    la risposta che segue è l'orario teorico di quel giorno."""
    target = q.get("date")
    if not target:
        return []
    banner = suspension_banner(target, _date_label(target),
                               serale=serale)
    return [banner, "Orario teorico:"] if banner else []


def format_slot_classe(classe: str, q: dict,
                       now: datetime | None = None,
                       schedule=None, pdf_url: str = "") -> str:
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not schedule:
        return SITE_DOWN
    entry, matches = find_class_entry(schedule, classe)
    if entry is None:
        if matches:
            opts = " ".join(b_class(schedule[m]["display"]) for m in matches)
            return f"Quale classe? {opts}"
        return class_not_found_text(classe, schedule)
    serale = bool(entry.get("serale"))
    q = {**q, "serale": serale}
    day_txt = DAYS_IT[q["day_idx"]] if q["day_idx"] <= 5 else "Domenica"
    lines = [f"📍 {b_class(entry['display'])} — {day_txt.lower()}, {q['slot'] + 1}ª ora"
             + (" 🌙 serale" if serale else "")]
    if serale and q["day_idx"] == 5:
        lines.append("Sabato: niente lezioni serali.")
    lines += _slot_suspension_lines(q, serale)
    lines += _slot_answer_lines(entry["days"], q)
    return "\n".join(lines)


def format_slot_docente(query: str, q: dict,
                        now: datetime | None = None,
                        schedule=None, pdf_url: str = "",
                        surnames=None) -> str:
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not schedule:
        return SITE_DOWN
    code, label, error = resolve_teacher(query, schedule, surnames=surnames)
    if error:
        # Senza mappa cognomi (orario aule riservato sul sito) mostra i
        # codici possibili con la risposta per ciascuno, senza inventare.
        smap_fb = surnames if surnames is not None else get_surname_map(schedule)
        candidates = surname_candidates(query, teacher_index(schedule).keys(),
                                        smap_fb)
        if not candidates:
            return error
        day_txt = DAYS_IT[q["day_idx"]] if q["day_idx"] <= 5 else "Domenica"
        lines = [f"{i_teacher(query.title())}: più codici. Scrivi iniziale nome o codice esatto."]
        lines += _slot_suspension_lines(q)
        for cand in candidates[:3]:
            lines.append("")
            lines.append(f"📍 {i_teacher(cand)} — {day_txt.lower()}, {q['slot'] + 1}ª ora")
            lines += _slot_answer_lines(
                teacher_index(schedule)[cand], {**q, "serale": False},
                classe=True, docente=False)
        return "\n".join(lines)
    days = teacher_index(schedule)[code]
    q = {**q, "serale": False}  # docenti: solo orario diurno pubblico
    day_txt = DAYS_IT[q["day_idx"]] if q["day_idx"] <= 5 else "Domenica"
    lines = [f"📍 {i_teacher(label)} — {day_txt.lower()}, {q['slot'] + 1}ª ora"]
    lines += _slot_suspension_lines(q)
    lines += _slot_answer_lines(days, q, classe=True, docente=False)
    return "\n".join(lines)



# ---------- Chi c'è in un'aula / giornata in testo / chi esce prima ----------
# Richieste di Francesca: "aula M3-3", "chi c'è in aula 2-5?",
# "aula I2-3 3 ora lunedì", "oggi 4MB", "domani 5MB", "oggi Luzzana",
# "palestra libera", "quale classe esce prima oggi?".
# NON aggiunti avvisi push nuove circolari: arrivano via mail al personale.

ROOM_QUERY_RE = re.compile(r"\b([IEMT])?\s*(\d)\s*[-.]\s*(\d{1,2})\b",
                           re.IGNORECASE)


def find_room_in_text(text: str) -> str:
    """Codice aula da 'aula M3-3' / 'chi c'è in aula 2-5?' / 'I2-3'.
    Richiede la parola aula/stanza oppure un codice con lettera, per
    non confondere orari/date (es. 'alle 11', '19/01')."""
    low = strip_accents(text or "").lower()
    m = ROOM_QUERY_RE.search(text or "")
    if not m:
        return ""
    letter = (m.group(1) or "").upper()
    if not letter and not any(k in low for k in
                              ("aula", "stanza", "laboratorio", "lab")):
        return ""
    return f"{letter}{m.group(2)}-{m.group(3)}"


def _room_days(schedule: dict, room_query: str):
    """(nome_aula, giorni[[Lesson]]) per un codice aula, o (None, [])."""
    def _same_room(r):
        if room_code(r).upper() == room_query.upper():
            return True
        norm = lambda s: re.sub(r"[^a-z0-9]", "",
                                strip_accents(s).lower())
        if norm(r) == norm(room_query):
            return True
        # Laboratorio LTO: in orario può essere "LTO", "Lab. LTO"...
        if "lto" in norm(room_query):
            return bool(re.search(r"\blto\b",
                                  strip_accents(r).lower()))
        return False
    names = [r for r in all_rooms(schedule) if _same_room(r)]
    if not names:
        # Spazio noto ma mai in orario pubblico: giorni vuoti,
        # il bot dice che è libero / nessuna lezione registrata.
        if strip_accents(room_query).lower().startswith(
                ("palestra", "sp.baskin", "baskin")) \
                or "lto" in strip_accents(room_query).lower():
            return room_query, [[] for _ in range(6)]
        return None, []
    days: list[list[Lesson]] = [[] for _ in range(6)]
    seen = set()
    for entry in schedule.values():
        for day_idx, lessons in enumerate(entry["days"]):
            for lesson in lessons:
                if any(_same_room(r) for r in lesson.rooms):
                    key = (day_idx, lesson.start, lesson.classe,
                           lesson.subject)
                    if key not in seen:
                        seen.add(key)
                        days[day_idx].append(lesson)
    for lessons in days:
        lessons.sort(key=lambda l: (l.start_min, l.classe))
    return names[0], days


def format_dove_aula(room_query: str, q: dict | None = None,
                     now: datetime | None = None,
                     schedule=None, pdf_url: str = "",
                     circolari=None) -> str:
    """Chi c'è in un'aula adesso, o a un'ora/giorno precisi.

    Oltre alle lezioni in orario, segna l'occupazione da progetti
    pubblici (PON/POC/STEM/PNRR/corsi/laboratori pomeridiani) se la
    circolare pubblica indica aula+giorno+orari, con nome progetto
    e numero/link circolare. Circolare riservata o senza aula/
    orari: limite breve dichiarato, niente inventato."""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not schedule:
        return SITE_DOWN
    name, days = _room_days(schedule, room_query)
    if name is None:
        return f"Aula {u_room(room_query)} non trovata. Es. aula {u_room('M3-3')}"
    building, floor = room_building_floor(name)
    where = ""
    if building:
        where = f" ({BUILDING_LABEL[building]}"
        where += f", {_floor_label(floor)})" if floor is not None else ")"
    target = (q.get("date") if q else None) or now.date()
    # Senza ora precisa guarda anche domani, così un progetto di
    # domani in quell'aula non resta nascosto dietro "libera".
    wanted = {target} if q else {target, target + timedelta(days=1)}
    proj = _project_occupations_for_dates(wanted, circolari=circolari)
    occ_room = [p for p in proj["occupations"]
                if _project_room_matches(p, name)
                or _project_room_matches(p, room_query)]
    occ_target = [p for p in occ_room if p["date"] == target]
    occ_tomorrow = [p for p in occ_room
                    if p["date"] == target + timedelta(days=1)]
    incomplete = [i for i in proj["incomplete"]
                  if i["date"] == target
                  and _project_incomplete_for_room(i, name, room_query)]
    note = _project_limit_note(incomplete, proj["ok"])
    if q:
        # Fasce serali solo se chiesto "serale" o aula occupata la sera
        day_txt = DAYS_IT[q["day_idx"]] if q["day_idx"] <= 5 else "Domenica"
        if q.get("clock_min") is not None:
            when_txt = f"alle {q['clock_min'] // 60}:{q['clock_min'] % 60:02d}"
        else:
            when_txt = f"{q['slot'] + 1}ª ora" + (" serale" if q["serale"] else "")
        lines = [f"📍 {u_room(name)}{esc(where)} — {day_txt.lower()}, {when_txt}"]
        lines += _slot_suspension_lines(q, q["serale"])
        lines += _slot_answer_lines(days, q, classe=True, docente=True,
                                    aula=False, project_busy=occ_target)
        if note:
            lines.append(note)
        return "\n".join(lines)
    day_txt = (DAYS_IT[now.weekday()] if now.weekday() <= 5
               else "Domenica")
    lines = [f"📍 {u_room(name)}{esc(where)} — {day_txt.lower()} {now:%H:%M}"]
    banner = suspension_banner(now.date(), "oggi")
    if banner:
        lines.append(banner)
        minute = now.hour * 60 + now.minute
        for proj_occ in sorted(occ_target,
                               key=lambda p: p["start_min"]):
            if proj_occ["end_min"] > minute:
                verb = ("occupata" if proj_occ["start_min"] <= minute
                        else "poi occupata")
                lines.append(f"🧩 Oggi {verb} da progetto pubblico "
                             + _project_label(proj_occ))
        nxt = _next_lesson_on_or_after(
            days, now.date() + timedelta(days=1))
        if nxt:
            when, lesson = nxt
            lines.append(f"Prossima lezione {_date_label(when)}: "
                         + lesson_line(lesson, classe=True,
                                       docente=True, aula=False)
                         + _serale_tag(lesson))
        if note:
            lines.append(note)
        return "\n".join(lines)
    lines += _now_and_next(days, now, classe=True, docente=True,
                           aula=False, project_busy=occ_target)
    for proj_occ in sorted(occ_tomorrow, key=lambda p: p["start_min"]):
        lines.append("🧩 Domani occupata da progetto pubblico "
                     + _project_label(proj_occ))
    if note:
        lines.append(note)
    return "\n".join(lines)


def _day_text_lines(days: list[list[Lesson]], day_idx: int,
                    serale: bool, *, classe: bool = False,
                    docente: bool = True) -> list[str]:
    """Giornata ora per ora in testo breve inolrabile."""
    if day_idx == 6:
        return ["Domenica: niente lezioni."]
    lines = []
    for slot in range(6):
        start_min, end_min, start_txt, end_txt = _slot_range(slot, serale)
        lessons = [l for l in days[day_idx]
                   if l.start_min < end_min and l.end_min > start_min]
        head = f"{slot + 1}ª {start_txt}–{end_txt}:"
        if not lessons:
            lines.append(f"{head} libera")
        for lesson in lessons:
            lines.append(head + " " + lesson_line(
                lesson, classe=classe, docente=docente,
                aula=True).split(" ", 1)[1])
    return lines


def format_giorno_docente(query: str, day_idx: int,
                          now: datetime | None = None,
                          schedule=None, pdf_url: str = "",
                          surnames=None, target_date=None) -> str:
    """'oggi Luzzana' / 'lunedì Luzzana': giornata del docente in testo."""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    banner = (suspension_banner(target_date, _date_label(target_date))
              if target_date else "")
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not schedule:
        return SITE_DOWN
    code, label, error = resolve_teacher(query, schedule, surnames=surnames)
    if error:
        smap_fb = surnames if surnames is not None else get_surname_map(schedule)
        candidates = surname_candidates(query, teacher_index(schedule).keys(),
                                        smap_fb)
        if not candidates:
            return error
        lines = [f"{i_teacher(query.title())}: più codici. Scrivi iniziale nome o codice esatto."]
        if banner:
            lines += [banner, "Orario teorico:"]
        for cand in candidates[:3]:
            day_txt = DAYS_IT[day_idx] if day_idx <= 5 else "Domenica"
            lines.append("")
            lines.append(f"📚 {i_teacher(cand)} — {day_txt}")
            lines += _day_text_lines(teacher_index(schedule)[cand],
                                     day_idx, False, classe=True,
                                     docente=False)
        return "\n".join(lines)
    day_txt = DAYS_IT[day_idx] if day_idx <= 5 else "Domenica"
    lines = [f"📚 {i_teacher(label)} — {day_txt}"]
    if banner:
        lines += [banner, "Orario teorico:"]
    lines += _day_text_lines(teacher_index(schedule)[code], day_idx,
                             False, classe=True, docente=False)
    return "\n".join(lines)


def format_esce_prima(text: str, now: datetime | None = None,
                      schedule=None, pdf_url: str = "") -> str:
    """'quale classe esce prima oggi?' anche per edificio/piano:
    'chi esce prima in meccanica?' (reparti che si svuotano)."""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not schedule:
        return SITE_DOWN
    low = strip_accents(text or "").lower()
    offset, day_label = _parse_day_offset(low, now)
    target = now + timedelta(days=offset)
    notes = []
    serale = "serale" in low
    banner = suspension_banner(target.date(), day_label, serale=serale)
    if banner:
        notes.append(banner)
        nxt = next_lesson_date(target.date(), serale=serale)
        if nxt is None:
            return banner
        target = datetime(nxt.year, nxt.month, nxt.day,
                          tzinfo=target.tzinfo)
        day_label = _date_label(nxt)
        notes.append("Mostro il prossimo giorno di lezione:")
    while target.weekday() == 6:
        target += timedelta(days=1)
        notes.append("Domenica: mostro lunedì.")
        day_label = "lunedì"
    wd = target.weekday()
    q = parse_aule_query(text, now)
    building, floor = q["building"], q["floor"]
    by_end: dict[int, list[tuple[str, Lesson]]] = {}
    for entry in schedule.values():
        if bool(entry.get("serale")) != serale:
            continue
        lessons = entry["days"][wd]
        if not lessons:
            continue
        end = max(l.end_min for l in lessons)
        last = [l for l in lessons if l.end_min == end][0]
        if building or floor is not None:
            rooms = [(room_building_floor(r)) for r in last.rooms]
            if not any((not building or b == building)
                       and (floor is None or f == floor)
                       for b, f in rooms):
                continue
        by_end.setdefault(end, []).append((entry["display"], last))
    scope = ""
    if building:
        scope = f" in {BUILDING_LABEL[building]}"
        if floor is not None:
            scope += f" {_floor_label(floor)}"
    if serale:
        scope += " 🌙 serale"
    day_txt = DAYS_IT[wd].lower()
    if not by_end:
        return "\n".join(notes + [
            f"Nessuna lezione {esc(day_label if '/' in day_label else day_label + ' ' + day_txt)}{esc(scope)}."])
    when_txt = day_label if "/" in day_label else f"{day_label} {day_txt}"
    lines = notes + [f"🏁 <b>Esce prima</b> {esc(when_txt)}{esc(scope)}"]
    ends = sorted(by_end)
    for i, end in enumerate(ends[:3]):
        group = sorted(by_end[end])
        end_txt = group[0][1].end
        lines.append(f"{esc(end_txt)} ({len(group)}):")
        if len(group) <= 8:
            for display, last in group:
                lines.append(f"• {b_class(display)} {esc(last.subject)} · {_room_text(last)}")
        else:
            # Elenco compatto: su Telegram una lista lunga viene tagliata
            lines.append(" ".join(b_class(display) for display, _ in group))
    if len(ends) > 3:
        rest = sum(len(by_end[e]) for e in ends[3:])
        last_end = by_end[ends[-1]][0][1].end
        lines.append(f"Altre {rest}: fino alle {esc(last_end)}.")
    return "\n".join(lines)


# ---------- Uscite/gite/cinema/progetti dalle circolari pubbliche ----------

MONTHS_IT = {"gennaio": 1, "febbraio": 2, "marzo": 3, "aprile": 4,
             "maggio": 5, "giugno": 6, "luglio": 7, "agosto": 8,
             "settembre": 9, "ottobre": 10, "novembre": 11, "dicembre": 12}


def extract_dates(text: str, ref: date | None = None) -> set[date]:
    """Date da testo circolare: 19/01/2027, 19-01-2027, 19 gennaio 2027,
    'giorno 18 dicembre' (anno dedotto dalla data di riferimento)."""
    ref = ref or date.today()
    out: set[date] = set()
    t = strip_accents(text or "").lower()
    for d, m, y in re.findall(r"\b(\d{1,2})[/.\-](\d{1,2})[/.\-](20\d{2})\b", t):
        try:
            out.add(date(int(y), int(m), int(d)))
        except ValueError:
            pass
    for d, mon, y in re.findall(
            r"\b(\d{1,2})\s+(" + "|".join(MONTHS_IT) + r")\s+(20\d{2})\b", t):
        try:
            out.add(date(int(y), MONTHS_IT[mon], int(d)))
        except ValueError:
            pass
    if not out:
        for d, mon in re.findall(
                r"\b(?:giorno|il|del|dal|al)\s+(\d{1,2})\s+("
                + "|".join(MONTHS_IT) + r")\b", t):
            for year in (ref.year, ref.year + 1, ref.year - 1):
                try:
                    cand = date(year, MONTHS_IT[mon], int(d))
                except ValueError:
                    continue
                if abs((cand - ref).days) <= 200:
                    out.add(cand)
                    break
    return out


def is_outing(c: Circolare) -> bool:
    hay = strip_accents(c.titolo + " " + c.testo).lower()
    return any(k in hay for k in GITA_KEYWORDS)


def outing_for_class(classe: str, target: date,
                     circolari: list[Circolare] | None = None):
    """Circolare pubblica di uscita per classe+data, o None.
    Ritorna (circolare|None, controllo_riuscito)."""
    classe = normalise_class(classe)
    try:
        items = circolari if circolari is not None else fetch_circolari(limit=60)
    except Exception:
        return None, False
    for c in items:
        title_low = strip_accents(c.titolo).lower()
        if not (any(k in title_low for k in GITA_KEYWORDS)
                or classe in extract_classes(c.titolo)):
            continue
        hay = c.titolo + " " + c.testo
        if classe not in extract_classes(hay) or target not in extract_dates(hay, target):
            if not c.testo:
                try:
                    fetch_circolare_text(c)
                except requests.RequestException:
                    return None, False
                hay = c.titolo + " " + c.testo
        if (is_outing(c) and classe in extract_classes(hay)
                and target in extract_dates(hay, target)):
            return c, True
    return None, True


def _outing_banner(classe: str, now: datetime, circolari) -> list[str]:
    lines: list[str] = []
    today = now.date()
    c, ok = outing_for_class(classe, today, circolari)
    if c:
        lines.append(f"🚌 {b_class(classe)} oggi fuori: {a_link(c.url, short_title(c.titolo))}")
    elif not ok:
        lines.append("⚠️ Uscite di oggi non controllate: " + SITE_DOWN)
    c2, _ = outing_for_class(classe, today + timedelta(days=1), circolari)
    if c2:
        lines.append(f"🚌 {b_class(classe)} domani fuori: {a_link(c2.url, short_title(c2.titolo))}")
    return lines


# ---------- Aule libere per edificio/piano/ora ----------

# Mappa codici aula -> edificio/piano, regola confermata da Francesca:
# lettera = palazzina (T tessile, I informatica, M meccanica,
# E elettrotecnica), primo numero = piano+1 (1 = piano terra,
# 2 = 1° piano, 3 = 2° piano). Es. T1-3 terra tessile, T2-3 1° piano
# tessile, I1-3 terra informatica, M1-8 terra meccanica, E2-3 1° piano
# elettrotecnica. Nessuna lettera = sede, stessa regola sul primo numero
# (1- terra, 2- 1° piano, 3- 2° piano).
# Eccezioni verificate nei reparti reali (Comunicazione n. 54):
# aula 1-8 è nel reparto 4, 1° piano sede ala sinistra; le aule tintoria
# elencate sotto sono il reparto 7, piano terra. Palestre e laboratori
# con solo nome (senza codice) non hanno piano indicato in orario:
# piano None, non inventato.
TINTORIA_ROOMS = {"1-12", "1-14", "1-15", "1-17", "1-90", "1-91", "1-92",
                  "1-93", "1-94", "1-95", "1-96"}
BUILDING_ALIASES = [
    ("tintoria", ("tintoria",)),
    ("informatica", ("informatica", "info")),
    ("elettrotecnica", ("elettrotecnica", "elettro")),
    ("meccanica", ("meccanica",)),
    ("tessile", ("tessile", "sistema moda", "moda")),
    ("palestre", ("palestra", "palestre", "baskin")),
    ("sede", ("sede", "centrale", "principale")),
]
BUILDING_LABEL = {"sede": "Sede", "tintoria": "Tintoria",
                  "informatica": "Informatica",
                  "elettrotecnica": "Elettrotecnica",
                  "meccanica": "Meccanica", "tessile": "Tessile/Sistema Moda",
                  "palestre": "Palestre"}
HOUR_SLOTS = [(8, 9), (9, 10), (10, 11), (11, 12), (12, 13), (13, 14)]
ORDINAL_IT = {"prima": 1, "seconda": 2, "terza": 3, "quarta": 4,
              "quinta": 5, "sesta": 6, "primo": 1, "secondo": 2,
              "terzo": 3, "quarto": 4, "quinto": 5, "sesto": 6}


def room_code(room: str) -> str:
    m = re.search(r"\b([IEMT]?\d+-\d+)\b", room or "")
    return m.group(1).upper() if m else (room or "").strip()


def room_building_floor(room: str):
    """(edificio, piano 0=terra/1/2/None se non indicato)."""
    code = room_code(room)
    low = strip_accents(room or "").lower()
    if "palestra" in low or "baskin" in low:
        return "palestre", None
    if "tecn. tes" in low or "terr. occ" in low:
        # Laboratori tessili con solo nome, senza codice: il piano non è
        # indicato nei PDF pubblici, quindi non viene inventato.
        return "tessile", None
    m = re.fullmatch(r"([IEMT]?)(\d+)-(\d+)", code)
    if not m:
        return None, None
    letter, digit = m.group(1), int(m.group(2))
    floor = digit - 1
    if letter == "I":
        return "informatica", floor
    if letter == "E":
        return "elettrotecnica", floor
    if letter == "M":
        return "meccanica", floor
    if letter == "T":
        return "tessile", floor
    if code in TINTORIA_ROOMS:
        return "tintoria", 0
    if code == "1-8":
        return "sede", 1
    return "sede", floor


def all_rooms(schedule: dict) -> list[str]:
    rooms = set()
    for entry in schedule.values():
        for lessons in entry["days"]:
            for lesson in lessons:
                rooms.update(lesson.rooms)
    return sorted(rooms, key=lambda r: (room_building_floor(r)[0] or "",
                                        room_building_floor(r)[1] or 0,
                                        room_code(r)))


def _parse_day_offset(low: str, now: datetime) -> tuple[int, str]:
    if "dopodomani" in low:
        return 2, "dopodomani"
    if "domani" in low:
        return 1, "domani"
    for name, idx in DAY_ALIASES.items():
        if re.search(rf"\b{name}\b", low):
            offset = (idx - now.weekday()) % 7
            label = "oggi" if offset == 0 else (
                "domani" if offset == 1 else DAYS_IT[idx] if idx <= 5 else "domenica")
            return offset, label
    return 0, "oggi"


def parse_aule_query(text: str, now: datetime):
    """Estrae edificio/piano/ora/giorno da una frase libera."""
    low = strip_accents(text or "").lower().replace("°", " ").replace("ª", "a")
    building = ""
    for name, aliases in BUILDING_ALIASES:
        if any(re.search(rf"\b{a}\b", low) for a in aliases):
            building = name
            break
    offset, day_label = _parse_day_offset(low, now)
    # Ora di lezione specifica: "4 ora", "quarta ora", "alle 11", "ore 11"
    slot = None
    clock_note = ""
    clock_min = None
    m = re.search(r"\b([1-6])\s*a?\s+ora\b", low)
    if m:
        slot = int(m.group(1)) - 1
    else:
        m = re.search(r"\b(" + "|".join(ORDINAL_IT) + r")\s+ora\b", low)
        if m:
            slot = ORDINAL_IT[m.group(1)] - 1
    serale = "serale" in low
    if slot is None:
        m = re.search(r"\b(?:alle|ore|h)\s*(\d{1,2})(?::(\d{2}))?\b", low)
        if m and 8 <= int(m.group(1)) <= 13 and not serale:
            slot = int(m.group(1)) - 8
            clock_note = f"dalle {int(m.group(1))}:00"
        elif m and 14 <= int(m.group(1)) <= 16 and not serale:
            # Pomeriggio: progetti pubblici possono occupare le
            # aule anche fuori dalle ore di lezione ("alle 15:30").
            slot = int(m.group(1)) - 8
            clock_min = int(m.group(1)) * 60 + int(m.group(2) or 0)
            clock_note = f"alle {int(m.group(1))}:{m.group(2) or '00'}"
        elif m and 17 <= int(m.group(1)) <= 22:
            # Fasce serali reali: 17:05, 18:00, 18:55, 19:50, 20:45, 21:40
            minute = int(m.group(1)) * 60 + int(m.group(2) or 0)
            starts = [17 * 60 + 5, 18 * 60, 18 * 60 + 55, 19 * 60 + 50,
                      20 * 60 + 45, 21 * 60 + 40]
            slot = max(i for i, st in enumerate(starts) if minute >= st)
            serale = True
            clock_note = f"dalle {m.group(1)}:{m.group(2) or '00'}"
    # Piano: togli prima la parte "N ora" per non confonderla col piano
    rest = re.sub(r"\b[1-6]\s*a?\s+ora\b", " ", low)
    rest = re.sub(r"\b(?:" + "|".join(ORDINAL_IT) + r")\s+ora\b", " ", rest)
    floor = None
    if re.search(r"\bpiano\s+terra\b|\bterra\b", rest):
        floor = 0
    else:
        m = re.search(r"\b([0-3])\s*(?:o\s+)?piano\b", rest)
        if m:
            floor = int(m.group(1))
        else:
            m = re.search(r"\bpiano\s+([0-3])\b", rest)
            if m:
                floor = int(m.group(1))
            else:
                m = re.search(r"\b(primo|secondo|terzo)\s+piano\b", rest)
                if m:
                    floor = ORDINAL_IT[m.group(1)]
                else:
                    m = re.search(r"\bpiano\s+(primo|secondo|terzo)\b", rest)
                    if m:
                        floor = ORDINAL_IT[m.group(1)]
    return {"building": building, "floor": floor, "slot": slot,
            "offset": offset, "day_label": day_label, "clock": clock_note,
            "clock_min": clock_min, "serale": serale}


def _floor_label(floor: int) -> str:
    return "piano terra" if floor == 0 else f"{floor}° piano"


def _free_until_text(later_lessons: list[Lesson], wd: int,
                     serale_query: bool, *, brief: bool = False,
                     later_projects=None) -> str:
    """Fino a quando un'aula libera resta libera quel giorno.

    Se la prossima occupazione è del corso serale lo dichiara
    esplicitamente con orari serali reali (es. Aula M1-8 libera
    fino alle 18:00, poi occupata dal serale: 3MAS MAT
    18:00–18:55), senza farla sembrare libera tutto il giorno.
    Se prima del serale/lezione c'è un progetto pubblico che
    occupa l'aula, dichiara quello (nome/orari/circolare).
    Se non c'è nessuna occupazione successiva in un giorno con
    serale (lun-ven), dice che non c'è occupazione serale."""
    projects = sorted(later_projects or [],
                      key=lambda p: (p["start_min"], p["end_min"]))
    nxt = sorted(later_lessons, key=lambda l: l.start_min)
    if projects and (not nxt
                     or projects[0]["start_min"] < nxt[0].start_min):
        proj = projects[0]
        if brief:
            return (f" fino alle {esc(proj['start'])}, poi progetto "
                    + _project_label(proj))
        return (f"libera fino alle {esc(proj['start'])}, poi "
                "occupata da progetto pubblico: "
                + _project_label(proj))
    if nxt:
        lesson = nxt[0]
        if is_serale_lesson(lesson) and not serale_query:
            if brief:
                return (f" fino alle {esc(lesson.start)}, poi serale "
                        f"{b_class(lesson.classe)} "
                        f"{esc(lesson.subject)} "
                        f"{esc(lesson.start)}–{esc(lesson.end)}")
            return (f"libera fino alle {esc(lesson.start)}, poi "
                    f"occupata dal serale: {b_class(lesson.classe)} "
                    f"{esc(lesson.subject)} "
                    f"{esc(lesson.start)}–{esc(lesson.end)}")
        if is_serale_lesson(lesson) and serale_query:
            return (f" fino alle {esc(lesson.start)} (ora successiva "
                    f"serale {b_class(lesson.classe)} "
                    f"{esc(lesson.subject)} "
                    f"{esc(lesson.start)}–{esc(lesson.end)})"
                    if brief else
                    f"fino alle {esc(lesson.start)} (ora successiva "
                    f"serale {b_class(lesson.classe)} "
                    f"{esc(lesson.subject)} "
                    f"{esc(lesson.start)}–{esc(lesson.end)})")
        return (f" fino alle {esc(lesson.start)}" if brief else
                f"fino alle {esc(lesson.start)} (ora successiva "
                f"{b_class(lesson.classe)} {esc(lesson.subject)})")
    if serale_query:
        return " fino a fine serale" if brief else "fino a fine serale"
    if wd <= 4:
        return (" fino a fine giornata (niente serale)" if brief else
                "fino a fine giornata (nessuna occupazione serale)")
    return " fino a fine lezioni" if brief else "fino a fine lezioni"


def format_aule_libere(text: str, now: datetime | None = None,
                       schedule=None, pdf_url: str = "",
                       circolari=None) -> str:
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not schedule:
        return SITE_DOWN
    q = parse_aule_query(text, now)
    # "aule libere adesso" senza piano/palazzina: elenco breve di
    # tutte le aule libere ora, raggruppate per edificio/piano.
    all_mode = not q["building"] and q["floor"] is None
    building = q["building"] or ("" if all_mode else "sede")
    floor = q["floor"]
    target = now + timedelta(days=q["offset"])
    notes: list[str] = []
    # Fascia oraria (diurna o serale)
    slot = q["slot"]
    serale = q.get("serale", False)
    if slot is None and not serale and q["offset"] == 0 \
            and now.weekday() <= 4 and 17 * 60 + 5 <= now.hour * 60 + now.minute < 22 * 60 + 35:
        serale = True  # la sera rispondo sulle fasce serali reali
    if slot is None and serale:
        if q["offset"] == 0 and now.weekday() <= 4:
            minute = now.hour * 60 + now.minute
            starts = [17 * 60 + 5, 18 * 60, 18 * 60 + 55, 19 * 60 + 50,
                      20 * 60 + 45, 21 * 60 + 40]
            slot = max([i for i, st in enumerate(starts) if minute >= st],
                       default=0)
            if minute < starts[0]:
                notes.append("Serale non iniziato: mostro 1ª ora.")
        else:
            slot = 0
    clock_min = q.get("clock_min")
    if slot is None:
        if q["offset"] == 0 and 8 <= now.hour < 14:
            slot = now.hour - 8
        elif q["offset"] == 0 and 14 <= now.hour < 17 \
                and now.weekday() <= 5:
            # Pomeriggio adesso: progetti pubblici possono
            # occupare le aule anche fuori dalle ore di lezione.
            slot = now.hour - 8
            clock_min = now.hour * 60 + now.minute
        elif q["offset"] == 0 and now.hour < 8 and now.weekday() <= 5:
            slot = 0
            notes.append("Lezioni non iniziate: mostro 1ª ora.")
        else:
            # Prossima fascia utile
            if q["offset"] == 0:
                target = now + timedelta(days=1)
                q = {**q, "offset": 1, "day_label": "domani"}
            slot = 0
            notes.append("Fuori orario: mostro prossima 1ª ora.")
    elif q["offset"] == 0 and not serale and slot < len(HOUR_SLOTS) \
            and now.hour >= HOUR_SLOTS[slot][1]:
        notes.append(f"{slot + 1}ª ora già passata.")
    while target.weekday() == 6 or (serale and target.weekday() == 5):
        target += timedelta(days=1)
        notes.append("Weekend: mostro lunedì.")
        q = {**q, "day_label": "lunedì"}
    banner_lines: list[str] = []
    banner = suspension_banner(target.date(), q["day_label"],
                               serale=serale)
    if banner:
        nxt = next_lesson_date(target.date(), serale=serale)
        if nxt is None:
            return banner
        banner_lines = [banner, "Mostro il prossimo giorno di lezione:"]
        target = datetime(nxt.year, nxt.month, nxt.day,
                          tzinfo=target.tzinfo)
        q = {**q, "day_label": _date_label(nxt)}
        notes = [n for n in notes if "già passata" not in n]
    wd = target.weekday()
    if serale:
        start_txt, end_txt = SERALE_SLOTS[slot]
        start_min = int(start_txt.split(":")[0]) * 60 + int(start_txt.split(":")[1])
        end_min = int(end_txt.split(":")[0]) * 60 + int(end_txt.split(":")[1])
        slot_label = f"{slot + 1}ª ora 🌙 serale ({start_txt}–{end_txt})"
    elif clock_min is not None:
        start_min = clock_min
        end_min = start_min + 1
        start_txt = f"{start_min // 60}:{start_min % 60:02d}"
        end_txt = start_txt
        slot_label = f"alle {start_txt}"
    else:
        start_h, end_h = HOUR_SLOTS[slot]
        start_txt, end_txt = f"{start_h}:00", f"{end_h}:00"
        start_min, end_min = start_h * 60, end_h * 60
        slot_label = f"{slot + 1}ª ora ({start_txt}–{end_txt})"
    # Universo aule dell'edificio/piano (solo aule presenti nell'orario)
    universe = []
    for room in all_rooms(schedule):
        b, f = room_building_floor(room)
        if all_mode or (b == building and (floor is None or f == floor)):
            universe.append(room)
    # Sede piano terra = anche tintoria (codici 1-..., reparto tintoria)
    if building == "sede" and floor == 0:
        universe += [r for r in all_rooms(schedule)
                     if room_building_floor(r) == ("tintoria", 0)
                     and r not in universe]
        notes.append("Includo tintoria.")
    if building == "tintoria" and floor not in (None, 0):
        notes.append("Tintoria: piano terra.")
        floor = 0
        universe = [r for r in all_rooms(schedule)
                    if room_building_floor(r) == ("tintoria", 0)]
    if building == "palestre":
        pass
    if building == "palestre" and floor is not None:
        notes.append("Palestre: tutte.")
        floor = None
        universe = [r for r in all_rooms(schedule)
                    if room_building_floor(r)[0] == "palestre"]
    if building == "tessile" and floor is not None:
        senza_codice = [r for r in all_rooms(schedule)
                        if room_building_floor(r) == ("tessile", None)]
        if senza_codice:
            notes.append("Lab. tessili senza codice: piano non indicato.")
    # Occupazioni da progetti pubblici quel giorno (solo circolari
    # pubbliche con aula+giorno+orari espliciti; riservate/senza
    # aula/orari = limite dichiarato, niente inventato).
    proj = _project_occupations_for_dates({target.date()},
                                          circolari=circolari)
    proj_occ = proj["occupations"]

    def _proj_in_scope(occ) -> bool:
        if all_mode:
            return True
        b, f = room_building_floor(occ["room"])
        if building == "sede" and floor == 0 and (b, f) == ("tintoria", 0):
            return True
        return b == building and (floor is None or f == floor)

    proj_scope = [p for p in proj_occ if _proj_in_scope(p)]
    # Aula di progetto mai in orario lezioni: entra nell'universo
    # quel giorno, così non sparisce dal conteggio.
    for occ in proj_scope:
        if not any(_project_room_matches(occ, room) for room in universe):
            universe.append(occ["room"])
    if not universe:
        hint = ""
        if floor == 3:
            hint = f"\nCodici 3-… = 2° piano. Prova: aule libere 2 piano {esc(building)}"
        return ("\n".join(banner_lines + [
            f"Nessuna aula {esc(BUILDING_LABEL[building])}"
                + (f" {esc(_floor_label(floor))}" if floor is not None else "")
                + " in orario." + hint]))
    occupied: dict[str, Lesson] = {}
    later: dict[str, list[Lesson]] = {}
    for entry in schedule.values():
        for lesson in entry["days"][wd]:
            for room in lesson.rooms:
                if room not in universe:
                    continue
                if lesson.start_min < end_min and lesson.end_min > start_min:
                    occupied[room] = lesson
                elif lesson.start_min >= end_min:
                    later.setdefault(room, []).append(lesson)
    proj_here: dict[str, list[dict]] = {}
    proj_later: dict[str, list[dict]] = {}
    for occ in proj_scope:
        for room in universe:
            if not _project_room_matches(occ, room):
                continue
            if occ["start_min"] < end_min and occ["end_min"] > start_min:
                proj_here.setdefault(room, []).append(occ)
            elif occ["start_min"] >= end_min:
                proj_later.setdefault(room, []).append(occ)
    free = [r for r in universe
            if r not in occupied and r not in proj_here]
    # Righe occupate da progetto (nome/orari/numero+link), una per
    # occupazione anche se l'aula ha più nomi in orario.
    proj_here_lines = []
    seen_proj = set()
    for occ in sorted(proj_scope,
                      key=lambda p: (p["start_min"], p["room"])):
        if not (occ["start_min"] < end_min
                and occ["end_min"] > start_min):
            continue
        key = (occ["room"], occ["start_min"], occ["end_min"],
               occ["url"])
        if key in seen_proj:
            continue
        seen_proj.add(key)
        proj_here_lines.append(
            f"• {u_room(occ['room'])} occupata "
            + _project_label(occ))
    incomplete = [i for i in proj["incomplete"]
                  if i["date"] == target.date()
                  and _project_incomplete_in_scope(
                      i, building, floor, all_mode)]
    proj_note = _project_limit_note(incomplete, proj["ok"])
    if all_mode:
        day_txt = q["day_label"]
        lines = banner_lines + [
            f"🔓 <b>Aule libere</b> — {esc(day_txt)} "
            f"{esc(DAYS_IT[wd].lower())}, {esc(slot_label)}: "
            f"{len(free)} su {len(universe)}"]
        lines += notes
        groups: dict[tuple, list[str]] = {}
        for room in free:
            groups.setdefault(room_building_floor(room), []).append(room)
        for (b, f) in sorted(groups, key=lambda k: (k[0] or "",
                                                    k[1] if k[1] is not None else 9)):
            rooms = groups[(b, f)]
            label = BUILDING_LABEL.get(b, b or "Sede")
            if f is not None:
                label += f" {_floor_label(f)}"
            shown = []
            for room in rooms[:4]:
                until = _free_until_text(
                    later.get(room, []), wd, serale, brief=True,
                    later_projects=proj_later.get(room, []))
                shown.append(f"{u_room(room)}{until}")
            extra = f" +{len(rooms) - 4}" if len(rooms) > 4 else ""
            lines.append(f"• {esc(label)}: {len(rooms)} libere — "
                         + ", ".join(shown) + extra)
        if not free:
            lines.append("Nessuna aula libera in orario.")
        if proj_here_lines:
            lines.append("🧩 <b>Occupate da progetti pubblici:</b>")
            lines += proj_here_lines
        if proj_note:
            lines.append(proj_note)
        return "\n".join(lines)
    floor_txt = f" {_floor_label(floor)}" if floor is not None else ""
    day_txt = q["day_label"]
    lines = banner_lines + [f"🔓 <b>Aule libere</b> {esc(BUILDING_LABEL[building])}{esc(floor_txt)} — "
             f"{esc(day_txt)} {esc(DAYS_IT[wd].lower())}, {esc(slot_label)}"]
    lines += notes
    if not free:
        lines.append(f"Nessuna libera su {len(universe)}.")
    else:
        lines.append(f"Libere {len(free)} su {len(universe)}:")
        for room in free:
            lines.append(
                f"• {u_room(room)} "
                + _free_until_text(later.get(room, []), wd, serale,
                                   later_projects=proj_later.get(room, [])))
    if proj_here_lines:
        lines.append("🧩 <b>Occupate da progetti pubblici:</b>")
        lines += proj_here_lines
    if proj_note:
        lines.append(proj_note)
    return "\n".join(lines)


# ---------- Cognomi docente dall'Orario Aule pubblico ----------

def parse_aule_pdf(pdf_bytes: bytes) -> dict[str, list[list[tuple]]]:
    """Orario Aule: {aula: giorni[[(start, cognome, classe)]]}.
    Nelle celle ci sono cognome intero e classe."""
    import pdfplumber

    out: dict[str, list[list[tuple]]] = {}
    day_names = {d.lower() for d in DAYS_IT}
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page in pdf.pages:
            words = page.extract_words(extra_attrs=["size"]) or []
            big = [w for w in words if w.get("size", 0) > 14]
            if not big:
                continue
            title = clean(" ".join(w["text"] for w in
                                   sorted(big, key=lambda w: w["x0"])))
            day_words = sorted((w for w in words
                                if w["text"].lower() in day_names),
                               key=lambda w: w["x0"])
            if len(day_words) < 5:
                continue
            day_size = day_words[0].get("size", 11.1) or 11.1
            centers = [(w["x0"] + w["x1"]) / 2 for w in day_words]
            spacing = _median([b - a for a, b in zip(centers, centers[1:])])
            col_bounds = [(c - spacing / 2, c + spacing / 2) for c in centers]
            time_words = sorted(
                (w for w in words
                 if re.fullmatch(r"\d{1,2}:\d{2}", w["text"])
                 and (w["x0"] + w["x1"]) / 2 < col_bounds[0][0]),
                key=lambda w: w["top"])
            pairs = [(time_words[i], time_words[i + 1])
                     for i in range(0, len(time_words) - 1, 2)]
            if not pairs:
                continue
            row_centers = [((a["top"] + a["bottom"]) / 2
                            + (b["top"] + b["bottom"]) / 2) / 2
                           for a, b in pairs]
            row_spacing = (_median([b - a for a, b in
                                    zip(row_centers, row_centers[1:])])
                           if len(row_centers) > 1 else 77.0)
            row_bounds = [(c - row_spacing / 2, c + row_spacing / 2)
                          for c in row_centers]
            days: list[list[tuple]] = []
            for x_lo, x_hi in col_bounds:
                cells = []
                for (start_w, _), (y_lo, y_hi) in zip(pairs, row_bounds):
                    cell = [w for w in words
                            if x_lo <= (w["x0"] + w["x1"]) / 2 < x_hi
                            and y_lo <= (w["top"] + w["bottom"]) / 2 < y_hi]
                    # Nell'Orario Aule la classe è in font grande,
                    # il cognome docente in font medio.
                    classe = clean(" ".join(
                        w["text"] for w in sorted(
                            (w for w in cell
                             if w.get("size", 0) >= day_size * 0.95),
                            key=lambda w: (round(w["top"]), w["x0"]))))
                    surname = clean(" ".join(
                        w["text"] for w in sorted(
                            (w for w in cell
                             if day_size * 0.75 <= w.get("size", 0)
                             < day_size * 0.95),
                            key=lambda w: (round(w["top"]), w["x0"]))))
                    if surname:
                        cells.append((start_w["text"], surname, classe))
                days.append(cells)
            while len(days) < 6:
                days.append([])
            out[title] = days[:6]
    return out


def surname_code_map(schedule: dict, aule: dict) -> dict[str, set[str]]:
    """Incrocia orario classi (codici) e orario aule (cognomi interi)
    per aula/giorno/ora/classe. Solo corrispondenze osservate nei PDF."""
    by_code: dict[tuple, list[str]] = {}
    for title, days in aule.items():
        code = room_code(title)
        for wd, cells in enumerate(days):
            for start, surname, classe in cells:
                by_code.setdefault((code, wd, start, normalise_class(classe)),
                                   []).append(surname)
    mapping: dict[str, set[str]] = {}
    for entry in schedule.values():
        for wd, lessons in enumerate(entry["days"]):
            for lesson in lessons:
                for room in lesson.rooms:
                    surnames = by_code.get(
                        (room_code(room), wd, lesson.start,
                         normalise_class(lesson.classe)), [])
                    if len(surnames) == len(lesson.teachers):
                        for surname, code in zip(surnames, lesson.teachers):
                            key = strip_accents(surname).lower().strip(" .")
                            mapping.setdefault(key, set()).add(code.upper())
    return mapping


def get_surname_map(schedule: dict) -> dict[str, set[str]]:
    """Cognomi docente dall'Orario Aule pubblico, link riscoperto a
    ogni refresh (cache 1 ora, fallback all'ultima mappa valida)."""
    def _load():
        pages = _fetch_pages([f"{BASE}/orario-aule/",
                              f"{BASE}/servizi/orario-aule/"])
        for cand in _candidates_from_pages(
                pages, prefer=("orario", "aule"),
                avoid=("riservat", "docenti", "class"))[:6]:
            try:
                mapping = surname_code_map(
                    schedule, parse_aule_pdf(fetch(cand).content))
            except Exception:
                continue
            if mapping:
                _cache["aule_pdf_url"] = (time.time(), cand)
                return mapping
        return {}
    return cached("surname_map", 3600, _load)


# ---------- Progetti/attività di oggi dalle circolari pubbliche ----------

PROJECT_KEYWORDS = ("progett", "laborator", "corso", "attivit", "pcto",
                    "fsl", "orientamento", "incontro", "cinema", "teatro",
                    "uscita", "visita", "stage", "formazione", "seminario",
                    "conferenza", "spettacolo", "film")


def _extract_time_range(hay: str) -> str:
    m = re.search(r"\b(?:dalle|ore|h)?\s*(\d{1,2})[:.](\d{2})\s*"
                  r"(?:-|–|alle|a)\s*(\d{1,2})[:.](\d{2})\b", hay or "")
    if m:
        return (f"{int(m.group(1))}:{m.group(2)}–"
                f"{int(m.group(3))}:{m.group(4)}")
    m = re.search(r"\bore\s+(\d{1,2})\s*[-–]\s*(\d{1,2})\b", hay or "")
    if m:
        return f"{int(m.group(1))}:00–{int(m.group(2))}:00"
    m = re.search(r"\b(?:alle|ore)\s+(\d{1,2})[:.](\d{2})\b", hay or "")
    if m:
        return f"dalle {int(m.group(1))}:{m.group(2)}"
    return ""


def _extract_place(hay: str) -> str:
    m = re.search(r"\b(?:aula|lab\.?|laboratorio)\s+([IEMT]?\d+[-.]\d+)\b",
                  hay or "", re.IGNORECASE)
    if m:
        return "Aula " + m.group(1).upper().replace(".", "-")
    low = strip_accents(hay or "").lower()
    for place in ("cinema capitol", "palestra", "aula magna", "auditorium",
                  "biblioteca", "teatro"):
        if place in low:
            return place.title()
    m = re.search(r"(?:presso|luogo|sede)\s*[:\-]?\s*([^.;\n]{3,60})",
                  hay or "", re.IGNORECASE)
    return clean(m.group(1)) if m else ""


def _extract_teachers(hay: str) -> str:
    names = []
    for m in re.finditer(
            r"(?:referent[ei]|accompagnator[ei]|tutor|proff?\.|prof\.ssa|"
            r"docent[ei])\s*[:\-]?\s*"
            r"([A-ZÀ-Ö][a-zà-öø-ÿ']+(?:\s+[A-ZÀ-Ö][a-zà-öø-ÿ']+)?"
            r"(?:\s+e\s+[A-ZÀ-Ö][a-zà-öø-ÿ']+(?:\s+[A-ZÀ-Ö][a-zà-öø-ÿ']+)?)?)",
            hay or ""):
        name = clean(m.group(1))
        if name and name not in names and len(name) > 2:
            names.append(name)
    return ", ".join(names[:3])


def format_progetti(text: str, now: datetime | None = None,
                    circolari=None) -> str:
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    low = strip_accents(text or "").lower()
    offset, day_label = _parse_day_offset(low, now)
    target = (now + timedelta(days=offset)).date()
    classe = find_class_in_text(text)
    prof = ""
    m = re.search(r"\b(?:prof\.?|professore|professoressa|docente)\s+"
                  r"([A-Za-zÀ-ÖØ-öø-ÿ']+)", text or "", re.IGNORECASE)
    if m:
        prof = strip_accents(m.group(1)).lower()
    try:
        items = circolari if circolari is not None else fetch_circolari(limit=60)
    except Exception:
        return SITE_DOWN
    found = []
    for c in items:
        title_low = strip_accents(c.titolo).lower()
        if not any(k in title_low for k in PROJECT_KEYWORDS):
            continue
        hay = c.titolo + " " + c.testo
        if target not in extract_dates(hay, target) and not c.testo:
            fetch_circolare_text(c)
            hay = c.titolo + " " + c.testo
        if target not in extract_dates(hay, target):
            continue
        classes = extract_classes(hay)
        if classe and classe not in classes:
            continue
        if prof and prof not in strip_accents(hay).lower():
            continue
        found.append((c, classes, _extract_time_range(hay),
                      _extract_place(hay), _extract_teachers(hay)))
    when = f"{day_label} ({target:%d/%m/%Y})"
    if not found:
        extra = f" per {b_class(classe)}" if classe else ""
        return f"Nessun progetto {esc(when)}{extra} nelle circolari pubbliche."
    def sort_key(item):
        t = item[2]
        m = re.match(r"(?:dalle\s+)?(\d{1,2}):(\d{2})", t)
        return (0, int(m.group(1)) * 60 + int(m.group(2))) if m else (1, 0)
    found.sort(key=sort_key)
    lines = [f"🧩 <b>Progetti</b> {esc(when)}"]
    for c, classes, ora, luogo, docenti in found[:10]:
        lines.append(f"• {a_link(c.url, short_title(c.titolo))}")
        meta = []
        if classes:
            meta.append(" ".join(b_class(x) for x in classes))
        if docenti:
            meta.append(i_teacher(docenti))
        if ora:
            meta.append(esc(ora))
        if luogo:
            meta.append(u_room(luogo))
        if meta:
            lines.append("  " + " · ".join(meta))
    return "\n".join(lines)



# ---------- Occupazione aule da progetti pubblici ----------
# Richiesta di Francesca: se c'è un progetto/PON/POC/STEM/PNRR/
# corso/laboratorio pomeridiano, il bot deve dire che occupa
# l'aula dalle ore alle ore. Solo circolari pubbliche, nessun
# login: l'occupazione viene segnata SOLO se la circolare indica
# esplicitamente aula + giorno + orari associabili senza
# ambiguità. Circolare riservata o senza aula/orari: niente
# inventato, limite breve dichiarato se rilevante per quel giorno.
# Il testo letto è titolo + pagina pubblica; se la pagina non
# basta e il PDF della circolare è pubblico, si legge anche il
# testo del PDF (con tetti di dimensione/pagine, in cache).

PROJECT_OCC_RE = re.compile(
    r"progett|\bpon\b|\bpoc\b|\bstem\b|\bpnrr\b|cors[oi]\b|"
    r"laboratorio\s+pomeridiano|attivita\s+pomeridiana|\bpcto\b|\bfsl\b")
_PROJECT_PDF_CACHE: dict[str, str] = {}
_PROJECT_PDF_LIMIT = 6 * 1024 * 1024


def _project_label(occ: dict) -> str:
    """'14:30–16:30 Nome progetto · Circ. n. 700' (numero = link)."""
    numero = occ.get("numero")
    if numero and occ.get("url"):
        circ = a_link(occ["url"], f"Circ. n. {numero}")
    elif occ.get("url"):
        circ = a_link(occ["url"], "circolare")
    elif numero:
        circ = f"Circ. n. {numero}"
    else:
        circ = ""
    label = (f"{esc(occ['start'])}–{esc(occ['end'])} "
             f"<b>{esc(short_title(occ.get('name') or 'Progetto', 80))}</b>")
    return label + (f" · {circ}" if circ else "")


def _project_name(c: Circolare) -> str:
    nome = _clean_circolare_title(c.titolo)
    nome = re.sub(r"^Circ\. n\. \d+\s*-\s*", "", nome)
    return clean(nome) or "Progetto"


def _project_numero(c: Circolare):
    m = re.search(r"circ\.?\s*n\.?\s*(\d+)", strip_accents(c.titolo),
                  re.IGNORECASE)
    if m:
        return int(m.group(1))
    parsed = circolare_number_from_url(c.url)
    return parsed[0] if parsed else None


def _is_project_occ_candidate(c: Circolare) -> bool:
    hay = strip_accents(c.titolo + " " + (c.testo or "")).lower()
    if not PROJECT_OCC_RE.search(hay):
        return False
    # "Corso serale" da solo è già nell'orario serale pubblico:
    # non duplicarlo come progetto.
    if "corso serale" in hay and not re.search(
            r"progett|\bpon\b|\bpoc\b|\bstem\b|\bpnrr\b", hay):
        return False
    return True


def _project_time_ranges(hay: str) -> list[tuple[int, int, str, str]]:
    """Intervalli orari espliciti: (start_min, end_min, start, end).
    Solo "dalle/ore 14:30 alle 16:30", "14:30-16:30", "ore 14-16".
    Un solo orario di inizio non basta: fine non inventata."""
    text = strip_accents(hay or "").lower()
    found: list[tuple[int, int, str, str]] = []

    def _add(sh, sm, eh, em):
        sh, sm, eh, em = int(sh), int(sm or 0), int(eh), int(em or 0)
        start, end = sh * 60 + sm, eh * 60 + em
        if not (6 * 60 <= start < end <= 23 * 60):
            return
        if end - start > 10 * 60:
            return
        item = (start, end, f"{sh}:{sm:02d}", f"{eh}:{em:02d}")
        if item not in found:
            found.append(item)

    for m in re.finditer(
            r"\b(\d{1,2})[:.](\d{2})\s*(?:-|–|—|alle|a)\s*"
            r"(?:ore\s*)?(\d{1,2})[:.](\d{2})\b", text):
        _add(m.group(1), m.group(2), m.group(3), m.group(4))
    for m in re.finditer(
            r"\b(?:dalle|ore)\s*(?:ore\s*)?(\d{1,2})(?:[:.](\d{2}))?\s*"
            r"(?:-|–|—|alle|a)\s*(?:ore\s*)?(\d{1,2})(?:[:.](\d{2}))?\b",
            text):
        _add(m.group(1), m.group(2), m.group(3), m.group(4))
    return sorted(found)


def _project_rooms(hay: str) -> list[str]:
    """Aule esplicite: codici con contesto aula/lab o con lettera
    palazzina, più spazi noti LTO/palestre/baskin. "Palestra" senza
    numero è ambigua e non viene segnata."""
    text = hay or ""
    low = strip_accents(text).lower()
    rooms: list[str] = []

    def _add(room):
        if room and room not in rooms:
            rooms.append(room)

    for m in re.finditer(
            r"\b(?:aula|lab\.?|laboratorio|stanza|locale)\s+"
            r"([iemt]?\d)\s*[-.]\s*(\d{1,2})\b", low):
        _add(f"Aula {m.group(1).upper()}-{m.group(2)}")
    for m in re.finditer(r"\b([iemt]\d)-(\d{1,2})\b", low):
        _add(f"Aula {m.group(1).upper()}-{m.group(2)}")
    if re.search(r"\bpalestra\s*1\b", low):
        _add("Palestra 1")
    if re.search(r"\bpalestra\s*2\b", low):
        _add("Palestra 2")
    if re.search(r"\bpalestra\s*fit\b", low):
        _add("Palestra Fit")
    if re.search(r"\bbaskin\b", low):
        _add("Sp.Baskin")
    if re.search(r"\blto\b", low):
        _add("Laboratorio LTO")
    return rooms


def _project_dates(hay: str, ref: date) -> set[date]:
    """Giorni espliciti, inclusi intervalli "dal 11 al 15 gennaio
    2027" espansi giorno per giorno. Via la data di pubblicazione."""
    text = re.sub(r"pubblicato:?\s*\d{1,2}[./]\d{1,2}[./]20\d{2}",
                  " ", strip_accents(hay or "").lower())
    out: set[date] = set()

    def _expand(start: date, end: date):
        if end < start or (end - start).days > 62:
            out.update({start, end})
            return
        cur = start
        while cur <= end:
            out.add(cur)
            cur += timedelta(days=1)

    months = "|".join(MONTHS_IT)
    for d1, d2, mon, year in re.findall(
            r"\bdal(?:l')?\s*(\d{1,2})\s+al\s+(\d{1,2})\s+(" + months +
            r")\s+(20\d{2})\b", text):
        try:
            _expand(date(int(year), MONTHS_IT[mon], int(d1)),
                    date(int(year), MONTHS_IT[mon], int(d2)))
        except ValueError:
            pass
    for d1, mon1, d2, mon2, year in re.findall(
            r"\bdal(?:l')?\s*(\d{1,2})\s+(" + months + r")\s+al\s+"
            r"(\d{1,2})\s+(" + months + r")\s+(20\d{2})\b", text):
        try:
            _expand(date(int(year), MONTHS_IT[mon1], int(d1)),
                    date(int(year), MONTHS_IT[mon2], int(d2)))
        except ValueError:
            pass
    for d1, m1, d2, m2, year in re.findall(
            r"\bdal\s+(\d{1,2})[/.\-](\d{1,2})\s+al\s+"
            r"(\d{1,2})[/.\-](\d{1,2})[/.\-](20\d{2})\b", text):
        try:
            _expand(date(int(year), int(m1), int(d1)),
                    date(int(year), int(m2), int(d2)))
        except ValueError:
            pass
    for d1, d2, mon, year in re.findall(
            r"\b(\d{1,2})\s*(?:-|–)\s*(\d{1,2})\s+(" + months +
            r")\s+(20\d{2})\b", text):
        try:
            _expand(date(int(year), MONTHS_IT[mon], int(d1)),
                    date(int(year), MONTHS_IT[mon], int(d2)))
        except ValueError:
            pass
    out |= extract_dates(text, ref)
    # "11 gennaio" senza anno: anno più vicino alla data chiesta.
    for d, mon in re.findall(r"\b(\d{1,2})\s+(" + months + r")\b",
                             text):
        best = None
        for year in (ref.year - 1, ref.year, ref.year + 1):
            try:
                cand = date(year, MONTHS_IT[mon], int(d))
            except ValueError:
                continue
            if best is None or abs((cand - ref).days) < \
                    abs((best - ref).days):
                best = cand
        if best is not None and abs((best - ref).days) <= 200:
            out.add(best)
    return out


def _project_weekdays(hay: str) -> set[int]:
    """Ricorrenza esplicita: "ogni lunedì", "tutti i martedì"."""
    low = strip_accents(hay or "").lower()
    out = set()
    for name, idx in DAY_ALIASES.items():
        if idx <= 5 and re.search(
                rf"\b(?:ogni|tutti i|tutte le)\s+{name}\b", low):
            out.add(idx)
    return out


def _project_segments(hay: str) -> list[str]:
    parts = re.split(r"[;\n•|]+|\.\s+(?=[A-ZÀ-Ö])", hay or "")
    return [clean(p) for p in parts if clean(p)]


def _project_occ_from_text(c: Circolare, hay: str,
                           ref: date) -> list[dict]:
    """Occupazioni associabili senza ambiguità da un testo.

    Prima per segmento (stessa frase: aula+giorno+orari insieme);
    se nessun segmento basta, sull'intera circolare solo se aule/
    orari/giorni non sono ambigui (più aule E più orari = pairing
    ignoto, non inventato)."""
    nome = _project_name(c)
    numero = _project_numero(c)

    def _build(rooms, times, dates, weekdays):
        occ = []
        for room in rooms:
            for start_min, end_min, start, end in times:
                base = {"room": room, "start_min": start_min,
                        "end_min": end_min, "start": start,
                        "end": end, "name": nome, "numero": numero,
                        "url": c.url}
                for when in sorted(dates):
                    occ.append({**base, "date": when, "weekday": None})
                if not dates:
                    for wd in sorted(weekdays):
                        occ.append({**base, "date": None,
                                    "weekday": wd})
        return occ

    found: list[dict] = []
    for segment in _project_segments(hay):
        rooms = _project_rooms(segment)
        times = _project_time_ranges(segment)
        dates = _project_dates(segment, ref)
        weekdays = _project_weekdays(segment)
        if not rooms or not times or not (dates or weekdays):
            continue
        if len(rooms) > 1 and len(times) > 1:
            continue  # pairing aula-orario ignoto
        if len(dates) > 31 or len(times) > 4:
            continue
        found += _build(rooms, times, dates, weekdays)
    if not found:
        rooms = _project_rooms(hay)
        times = _project_time_ranges(hay)
        dates = _project_dates(hay, ref)
        weekdays = _project_weekdays(hay)
        if rooms and times and (dates or weekdays) \
                and not (len(rooms) > 1 and len(times) > 1) \
                and len(dates) <= 31 and len(times) <= 4:
            found = _build(rooms, times, dates, weekdays)
    deduped = []
    seen = set()
    for occ in found:
        key = (occ["room"], occ["date"], occ["weekday"],
               occ["start_min"], occ["end_min"], occ["url"])
        if key not in seen:
            seen.add(key)
            deduped.append(occ)
    return deduped


def _download_pdf_capped(url: str, limit: int = _PROJECT_PDF_LIMIT):
    try:
        with requests.get(url, headers={"User-Agent": USER_AGENT},
                          timeout=TIMEOUT, stream=True) as resp:
            if resp.status_code != 200:
                return None
            chunks, total = [], 0
            for chunk in resp.iter_content(65536):
                total += len(chunk)
                if total > limit:
                    return None
                chunks.append(chunk)
    except Exception:
        return None
    data = b"".join(chunks)
    return data if data[:5] == b"%PDF-" else None


def _project_pdf_text(c: Circolare) -> str:
    """Testo del PDF pubblico della circolare, se la pagina non
    basta. Solo PDF pubblici linkati/incorporati in pagina, con
    tetti; riservata = nessun PDF, stringa vuota. In cache."""
    if c.url in _PROJECT_PDF_CACHE:
        return _PROJECT_PDF_CACHE[c.url]
    text = ""
    try:
        resp = fetch(c.url)
        info = extract_circolare_page(resp.text, c.url)
        if not info["reserved"]:
            import pdfplumber
            for _title, pdf_url in info["pdfs"][:2]:
                data = _download_pdf_capped(pdf_url)
                if not data:
                    continue
                try:
                    with pdfplumber.open(io.BytesIO(data)) as pdf:
                        pages = [(page.extract_text() or "")
                                 for page in pdf.pages[:6]]
                    text = clean(" ".join(pages))[:12000]
                except Exception:
                    text = ""
                if text:
                    break
    except Exception:
        text = ""
    _PROJECT_PDF_CACHE[c.url] = text
    return text


def _project_room_matches(occ: dict, room_name: str) -> bool:
    """L'occupazione è di quell'aula? Codici uguali, oppure stesso
    spazio noto (LTO/palestra/baskin) anche con nomi diversi."""
    occ_room = occ.get("room") or ""
    if room_code(occ_room).upper() == room_code(room_name).upper() \
            and re.search(r"\d+-\d+", occ_room):
        return True
    low_occ = strip_accents(occ_room).lower()
    low_room = strip_accents(room_name or "").lower()
    if "lto" in low_occ:
        return bool(re.search(r"\blto\b", low_room))
    for token in ("palestra 1", "palestra 2", "palestra fit",
                  "baskin"):
        if token in low_occ:
            return token in low_room
    norm = lambda s: re.sub(r"[^a-z0-9]", "", strip_accents(s).lower())
    return bool(norm(occ_room)) and norm(occ_room) == norm(room_name)


def _project_incomplete_for_room(inc: dict, name: str,
                                 room_query: str) -> bool:
    """Limite rilevante per chi c'è in quell'aula: circolare
    riservata di quel giorno, progetto in quell'aula senza orari,
    o progetto con orari ma senza aula indicata."""
    if inc.get("reserved"):
        return True
    rooms = inc.get("rooms") or []
    if not rooms:
        return bool(inc.get("times"))
    return any(_project_room_matches({"room": r}, name)
               or _project_room_matches({"room": r}, room_query)
               for r in rooms)


def _project_incomplete_in_scope(inc: dict, building: str,
                                 floor, all_mode: bool) -> bool:
    if all_mode or inc.get("reserved") or not inc.get("rooms"):
        return True
    for room in inc["rooms"]:
        b, f = room_building_floor(room)
        if building == "sede" and floor == 0 and (b, f) == ("tintoria", 0):
            return True
        if b == building and (floor is None or f == floor):
            return True
    return False


def _project_limit_note(incomplete: list[dict], ok: bool) -> str:
    """Limite breve, solo se rilevante: sito giù, oppure progetto
    di quel giorno in circolare riservata / senza aula/orari."""
    if not ok:
        return ("⚠️ Progetti pubblici non controllati: " + SITE_DOWN)
    if not incomplete:
        return ""
    links = []
    for inc in incomplete[:3]:
        numero = inc.get("numero")
        label = f"Circ. n. {numero}" if numero else "circolare"
        links.append(a_link(inc["url"], label) if inc.get("url")
                     else esc(label))
    return ("⚠️ Occupazione da alcuni progetti pubblici non "
            "verificabile: circolare riservata o senza aula/orari ("
            + ", ".join(links) + ").")


def _project_occupations_for_dates(wanted: set[date],
                                   circolari=None) -> dict:
    """Occupazioni progetto per quei giorni, da circolari pubbliche.

    Ritorna {occupations, incomplete, ok}. ok=False solo se
    l'elenco circolari pubbliche è irraggiungibile. Le circolari
    candidate sono quelle il cui titolo/testo indica progetto/
    PON/POC/STEM/PNRR/corso/laboratorio pomeridiano; il testo
    pagina viene letto senza login e, se non basta, il PDF
    pubblico. Testo già presente (test) = nessuna rete."""
    ref = min(wanted) if wanted else date.today()
    try:
        items = circolari if circolari is not None \
            else fetch_circolari(limit=60)
    except Exception:
        return {"occupations": [], "incomplete": [], "ok": False}
    occupations: list[dict] = []
    incomplete: list[dict] = []
    processed = 0
    for c in items or []:
        if processed >= 25:
            break
        if not _is_project_occ_candidate(c):
            continue
        processed += 1
        had_text = bool(c.testo)
        if not had_text:
            try:
                fetch_circolare_text(c)
            except requests.RequestException:
                return {"occupations": occupations,
                        "incomplete": incomplete, "ok": False}
            except Exception:
                c.testo = ""
        hay = c.titolo + " " + (c.testo or "")
        reserved = "è riservato" in (c.testo or "") or \
            "contenuto riservato" in (c.testo or "").lower()
        occ = [] if reserved else _project_occ_from_text(c, hay, ref)
        if not occ and not reserved and not had_text:
            pdf_text = _project_pdf_text(c)
            if pdf_text:
                hay = hay + " " + pdf_text
                occ = _project_occ_from_text(c, hay, ref)
        # Giorni richiesti coperti da questa circolare
        covered = set()
        for item in occ:
            for when in wanted:
                if item["date"] == when or (
                        item["date"] is None
                        and item["weekday"] == when.weekday()):
                    covered.add(when)
                    occupations.append({**item, "date": when,
                                        "weekday": None})
        # Limite rilevante: progetto citato per un giorno richiesto
        # ma occupazione non ricavabile (riservata, senza aula,
        # senza orari o pairing ambiguo). Niente inventato.
        mentioned = _project_dates(hay, ref)
        weekdays = _project_weekdays(hay)
        for when in sorted(wanted):
            if when in covered:
                continue
            if when not in mentioned and when.weekday() not in weekdays:
                continue
            incomplete.append({
                "date": when, "rooms": _project_rooms(hay),
                "times": _project_time_ranges(hay),
                "reserved": reserved, "numero": _project_numero(c),
                "url": c.url, "name": _project_name(c)})
    deduped = []
    seen = set()
    for occ in occupations:
        key = (occ["room"], occ["date"], occ["start_min"],
               occ["end_min"], occ["url"])
        if key not in seen:
            seen.add(key)
            deduped.append(occ)
    return {"occupations": deduped, "incomplete": incomplete,
            "ok": True}


# ---------- Ricerca dentro l'orario / giornata / Museo T.I.M.E. ----------
# Suggerimenti accettati da Francesca: "quando ha lezione la 4MB con
# Luzzana?", "che classi ha Luzzana?", "quando fa matematica la 4MB?",
# "aule libere adesso" senza piano, "cosa c'è oggi a scuola?" ed
# eventi Museo T.I.M.E. Solo dati pubblici.

MUSEO_TIME_URL = BASE + "/museo-time/"


def _merge_lessons(pairs):
    """[(day_idx, Lesson)] -> righe compatte, ore consecutive unite."""
    pairs = sorted(pairs, key=lambda p: (p[0], p[1].start_min))
    groups = []
    for day_idx, lesson in pairs:
        if groups:
            g_day, g_first, g_last = groups[-1]
            if (g_day == day_idx
                    and g_last.end_min == lesson.start_min
                    and g_last.subject == lesson.subject
                    and g_last.teachers == lesson.teachers
                    and g_last.rooms == lesson.rooms
                    and g_last.classe == lesson.classe):
                groups[-1] = (g_day, g_first, lesson)
                continue
        groups.append((day_idx, lesson, lesson))
    return groups


def _search_lines(pairs, *, classe=True, docente=True):
    lines = []
    for day_idx, first, last in _merge_lessons(pairs):
        merged = Lesson(first.start, last.end, first.subject,
                        first.teachers, first.rooms, first.classe)
        lines.append(f"• {DAYS_IT[day_idx].lower()} "
                     + lesson_line(merged, classe=classe,
                                   docente=docente))
    return lines


def _norm_subject(text: str) -> str:
    """Materia normalizzata: niente accenti/punteggiatura, spazi singoli.
    Es. "Sc. Motorie" -> "sc motorie", "Italiano e" -> "italiano e"."""
    low = strip_accents(text or "").lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", low)).strip()


# Varianti materia -> prefissi delle materie come scritte (anche
# troncate/abbreviate) nell'orario pubblico classi/serale. Es.
# religione = "Religione" diurno + "IRC" serale; educazione fisica /
# scienze motorie = "Sc. Motorie"; matematica = "Matematica" + "MAT".
SUBJECT_ALIASES = {
    "matematica": ("matematica", "mat"),
    "italiano": ("italiano", "ita"),
    "lingua italiana": ("italiano", "ita"),
    "inglese": ("inglese", "ing"),
    "lingua inglese": ("inglese", "ing"),
    "francese": ("francese",),
    "tedesco": ("tedesco",),
    "spagnolo": ("spagnolo",),
    "storia": ("storia", "sto"),
    "storia dell arte": ("storia dell arte",),
    "geografia": ("geografia",),
    "filosofia": ("filosofia",),
    "latino": ("latino",),
    "fisica": ("fisica", "s i fisica", "fis", "sc sp fisi"),
    "chimica": ("chimica", "chim", "s i chimic", "sc sp chim"),
    "chimica organica": ("chimica organica", "chim"),
    "biologia": ("biologia", "s i biolog"),
    "scienze": ("scienze naturali", "s i", "sc sp", "sci"),
    "scienze naturali": ("scienze naturali", "s i biolog",
                         "s i chimic", "s i fisica", "sc sp"),
    "scienze integrate": ("s i",),
    "religione": ("religione", "irc"),
    "religione cattolica": ("religione", "irc"),
    "irc": ("religione", "irc"),
    "insegnamento religione cattolica": ("religione", "irc"),
    "informatica": ("informatica", "info"),
    "info e reti": ("info e reti",),
    "tecnologie informatiche": ("tecn infor",),
    "meccanica": ("meccanica", "mec", "tecn mecca", "fond mecc"),
    "elettrotecnica": ("elettrot", "elt", "fond elt", "elet"),
    "elettronica": ("elettronica", "elettrot e", "elet"),
    "tecnologia": ("tecnologia", "tecnologie", "sc e tecn", "tec"),
    "tecnologie": ("tecnologia", "tecnologie", "sc e tecn", "tec"),
    "disegno": ("disegno",),
    "disegno e progettazione": ("disegno e p",),
    "diritto": ("diritto", "dir"),
    "diritto ed economia": ("diritto ed",),
    "economia": ("economia",),
    "arte": ("arte",),
    "musica": ("musica",),
    "sistemi": ("sistemi", "sis"),
    "sistemi e reti": ("sistemi e r", "sisreti"),
    "reti": ("sistemi e r", "info e reti", "sisreti"),
    "sistemi automatici": ("sistemi aut",),
    "automazione": ("automazione", "sistemi aut"),
    "tessile": ("tessile",),
    "moda": ("moda",),
    "laboratorio": ("laboratorio",),
    "educazione civica": ("educazione civica",),
    "educazione fisica": ("sc motorie", "scienze motorie",
                          "educazione fisica", "educazione motoria"),
    "educazione motoria": ("sc motorie", "scienze motorie",
                           "educazione fisica", "educazione motoria"),
    "scienze motorie": ("sc motorie", "scienze motorie",
                        "educazione fisica", "educazione motoria"),
    "scienze motorie e sportive": ("sc motorie", "scienze motorie",
                                   "educazione fisica"),
    "sc motorie": ("sc motorie", "scienze motorie"),
    "motorie": ("sc motorie", "scienze motorie"),
    "telecomunicazioni": ("telecomunic", "tel"),
    "contabilita aziendale": ("contabilita",),
}


def _subject_matches(subject: str, query: str) -> bool:
    """La materia in orario corrisponde alla materia chiesta/variante?"""
    subj = _norm_subject(subject)
    if not subj:
        return False
    if query == "laboratorio":
        return "laboratorio" in subj or "lab" in subj.split()
    if query == "scienze" and subj in ("sc motorie", "scienze motorie"):
        return False  # scienze motorie è educazione fisica, non scienze
    prefixes = SUBJECT_ALIASES.get(query, (query,))
    return any(subj.startswith(prefix) for prefix in prefixes)


def _subject_in_text(text: str, subjects) -> str:
    """Materia citata nella frase, tra quelle presenti in orario."""
    low = strip_accents(text or "").lower()
    # Varianti prima (più lunghe prima): "educazione fisica" deve
    # trovare "Sc. Motorie", "religione" anche "IRC", ecc.
    low_norm = " " + _norm_subject(text) + " "
    for query in sorted(SUBJECT_ALIASES, key=len, reverse=True):
        if f" {query} " in low_norm:
            for subject in subjects:
                if _subject_matches(subject, query):
                    return subject
    best = ""
    for subject in subjects:
        norm = strip_accents(subject).lower()
        if norm and norm in low and len(norm) > len(best):
            best = subject
    if best:
        return best
    for subject in subjects:
        for token in re.findall(r"[a-z]{5,}", strip_accents(subject).lower()):
            if re.search(rf"\b{token}\b", low):
                return subject
    return ""


def _teacher_query_in_search(text: str, classe: str) -> str:
    tokens = re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ']+", text or "")
    stop = TEACHER_STOPWORDS | {
        "quando", "lezione", "lezioni", "classi", "classe", "materie",
        "materia", "insegna", "ha", "fa", "con", "che", "quali",
        "matematica", "italiano", "inglese", "storia", "fisica",
        "chimica", "meccanica", "informatica", "elettrotecnica",
        "tecnologia", "disegno", "religione", "scienze", "geografia",
        "diritto", "economia", "sistemi", "reti", "automazione",
        "tessile", "moda", "laboratorio", "educazione", "motoria",
    }
    useful = [t for t in tokens
              if strip_accents(t).lower() not in stop
              and strip_accents(t).lower() not in DAY_ALIASES
              and normalise_class(t) != classe and len(t) >= 3]
    return " ".join(useful[-2:]) if useful else ""


def is_timetable_search(text: str) -> bool:
    low = strip_accents(text or "").lower()
    if re.search(r"\b(che|quali)\s+classi\s+ha\b", low):
        return True
    if re.search(r"\b(che|quali)\s+materie\s+(ha|insegna|fa)\b", low):
        return True
    if "quando" in low and any(k in low for k in (
            "lezione", "lezioni", "matematica", "italiano", "inglese",
            "storia", "fisica", "chimica", "meccanica", "informatica",
            "elettrotecnica", "tecnologia", "con ")):
        return True
    return False


def format_timetable_search(text: str, now: datetime | None = None,
                            schedule=None, pdf_url: str = "",
                            surnames=None) -> str:
    """Ricerca settimanale: classe+docente, docente->classi,
    classe/docente+materia. Risposte corte formattate."""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not schedule:
        return SITE_DOWN
    low = strip_accents(text or "").lower()
    classe = find_class_in_text(text)
    index = teacher_index(schedule)
    docente_q = _teacher_query_in_search(text, classe)
    code = label = ""
    if docente_q:
        code, label, _err = resolve_teacher(docente_q, schedule,
                                            surnames=surnames)
        if not code:
            cands = teacher_rule_candidates(
                docente_q, index.keys(),
                surnames if surnames is not None
                else get_surname_map(schedule))
            if len(cands) == 1:
                code, label = cands[0], f"{docente_q.title()} ({cands[0]})"
            elif len(cands) > 1 and not classe:
                return (f"{i_teacher(docente_q.title())}: più codici "
                        + " ".join(i_teacher(c) for c in cands[:5])
                        + ". Scrivi iniziale nome o codice esatto.")
    # "che classi ha Luzzana?"
    if re.search(r"\b(che|quali)\s+classi\s+ha\b", low) and code:
        by_class: dict[str, list[str]] = {}
        for day_idx, lessons in enumerate(index[code][:6]):
            for lesson in lessons:
                days = by_class.setdefault(lesson.classe, [])
                name = DAYS_IT[day_idx][:3].lower()
                if name not in days:
                    days.append(name)
        if not by_class:
            return f"{i_teacher(label)}: nessuna classe in orario pubblico."
        lines = [f"👩‍🏫 {i_teacher(label)} — classi:"]
        for cls in sorted(by_class):
            lines.append(f"• {b_class(cls)} "
                         f"({esc(', '.join(by_class[cls]))})")
        return "\n".join(lines)
    # Classe (con docente e/o materia) o docente+materia
    if classe:
        entry, matches = find_class_entry(schedule, classe)
        if entry is None:
            return class_not_found_text(classe, schedule)
        subjects = {l.subject for lessons in entry["days"]
                    for l in lessons}
        subject = _subject_in_text(text, subjects)
        pairs = [(d, l) for d, lessons in enumerate(entry["days"])
                 for l in lessons
                 if (not code or code in l.teachers)
                 and (not subject or l.subject == subject)]
        head = f"📚 {b_class(entry['display'])}"
        if code:
            head += f" con {i_teacher(label)}"
        if subject:
            head += f" · {esc(subject)}"
        if not pairs:
            return head + ": nessuna lezione in orario."
        return "\n".join([head] + _search_lines(pairs, classe=False))
    if code:
        subjects = {l.subject for lessons in index[code]
                    for l in lessons}
        subject = _subject_in_text(text, subjects)
        pairs = [(d, l) for d, lessons in enumerate(index[code][:6])
                 for l in lessons
                 if not subject or l.subject == subject]
        head = f"📚 {i_teacher(label)}"
        if subject:
            head += f" · {esc(subject)}"
        if not pairs:
            return head + ": nessuna lezione in orario."
        return "\n".join([head] + _search_lines(pairs, docente=False))
    return CLARIFY


def _is_museo_circolare(c: Circolare) -> bool:
    title = strip_accents(c.titolo).lower()
    return bool(re.search(r"\bmuseo\b", title)
                or re.search(r"\btime\b", title))


def museo_events(circolari=None, now: datetime | None = None,
                 include_past: bool = False):
    """Eventi Museo T.I.M.E. datati da circolari pubbliche.
    Ritorna [(data, Circolare)] da oggi in poi (anche passati se
    include_past), ordinati. Nessuna data inventata: solo date
    scritte in titolo/testo circolare."""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    today = now.date()
    items = (circolari if circolari is not None
             else fetch_circolari(limit=60))
    out = []
    for c in items:
        if not _is_museo_circolare(c):
            continue
        hay = c.titolo + " " + c.testo
        dates = extract_dates(hay, today)
        if not dates and not c.testo:
            fetch_circolare_text(c)
            dates = extract_dates(c.titolo + " " + c.testo, today)
        for d in dates:
            if include_past or d >= today:
                out.append((d, c))
    out.sort(key=lambda p: p[0])
    return out


def museo_booking_info() -> str:
    """Info prenotazione dalla pagina pubblica Museo TIME (cache 1h).
    La pagina dice 'Aperture del Museo TIME su PRENOTAZIONE'."""
    def _load():
        try:
            page = fetch(MUSEO_TIME_URL).text
        except Exception:
            return ""
        text = clean(BeautifulSoup(page, "html.parser").get_text(" "))
        if "prenotazione" in strip_accents(text).lower():
            return "Aperture su prenotazione."
        return ""
    try:
        return cached("museo_time_info", 3600, _load)
    except Exception:
        return ""


def is_museo_question(text: str) -> bool:
    low = strip_accents(text or "").lower()
    return "museo" in low or bool(re.search(r"\btime\b", low))


def _museo_target_date(text: str, now: datetime):
    """(data, etichetta, giorno_esplicito) per domande museo."""
    low = strip_accents(text or "").lower()
    today = now.date()
    if "dopodomani" in low:
        return today + timedelta(days=2), "Dopodomani", True
    if "domani" in low:
        return today + timedelta(days=1), "Domani", True
    if "ieri" in low:
        return today - timedelta(days=1), "Ieri", True
    if "oggi" in low:
        return today, "Oggi", True
    m = re.search(r"\b(\d{1,2})\s+(" + "|".join(MONTHS_IT) +
                  r")(?:\s+(20\d{2}))?\b", low)
    if m:
        day, mon = int(m.group(1)), MONTHS_IT[m.group(2)]
        years = [int(m.group(3))] if m.group(3) \
            else [today.year, today.year + 1]
        for year in years:
            try:
                cand = date(year, mon, day)
            except ValueError:
                continue
            if len(years) == 1 or cand >= today \
                    or (today - cand).days <= 60:
                return cand, f"Il {cand.day}/{cand.month}", True
    m = re.search(r"\b(\d{1,2})[/.\-](\d{1,2})(?:[/.\-](20\d{2}))?\b", low)
    if m:
        try:
            d = date(int(m.group(3) or today.year),
                     int(m.group(2)), int(m.group(1)))
            return d, f"Il {d.day}/{d.month}", True
        except ValueError:
            pass
    for name in DAY_ALIASES:
        if re.search(rf"\b{name}\b", low):
            d = _date_for_day_token(name, now)
            return d, _date_label(d).capitalize(), True
    return today, "Oggi", False


def _museo_event_details(c: Circolare, target: date) -> dict:
    """Nome evento, orario, numero circolare da titolo/testo pubblici."""
    if not c.testo:
        fetch_circolare_text(c)
    hay = c.titolo + " " + c.testo
    numero = None
    m = re.search(r"circ\.?\s*n\.?\s*(\d+)", strip_accents(c.titolo),
                  re.IGNORECASE)
    if m:
        numero = int(m.group(1))
    else:
        parsed = circolare_number_from_url(c.url)
        numero = parsed[0] if parsed else None
    nome = _clean_circolare_title(c.titolo)
    nome = re.sub(r"^Circ\. n\. \d+\s*-\s*", "", nome)
    return {"circolare": c, "numero": numero, "nome": nome,
            "ora": _extract_time_range(hay), "data": target}


def museo_events_on(target: date, circolari=None,
                    now: datetime | None = None) -> list[dict]:
    """Tutti gli eventi Museo T.I.M.E. di quel giorno (circolari
    pubbliche), con dettagli. Nessuna data inventata."""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    items = (circolari if circolari is not None
             else fetch_circolari(limit=60))
    out = []
    for c in items:
        if not _is_museo_circolare(c):
            continue
        hay = c.titolo + " " + c.testo
        dates = extract_dates(hay, target)
        if target not in dates and not c.testo:
            fetch_circolare_text(c)
            dates = extract_dates(c.titolo + " " + c.testo, target)
        if target in dates:
            out.append(_museo_event_details(c, target))
    return out


def _museo_details_dedup(pairs) -> list[dict]:
    """Dettagli eventi senza doppioni stessa circolare/data."""
    out, seen = [], set()
    for d, c in pairs:
        ev = _museo_event_details(c, d)
        key = (d, c.url, ev["nome"], ev["ora"])
        if key in seen:
            continue
        seen.add(key)
        out.append(ev)
    return out


def _museo_event_lines(ev: dict) -> list[str]:
    c = ev["circolare"]
    lines = [f"• {esc(short_title(ev['nome'], 120))}"]
    ora = ev["ora"] or "orario non indicato in circolare"
    numero = ev["numero"]
    circ_txt = f"Circ. n. {numero}" if numero else "Circolare"
    lines.append(f"  🕐 {esc(ora)} · {esc(circ_txt)} · "
                 + a_link(c.url, "link circolare"))
    return lines


def format_museo_time(text: str = "", now: datetime | None = None,
                      circolari=None) -> str:
    """'cosa c'è al Museo oggi?' / 'eventi museo time' (solo testo;
    con i PDF ci pensa museo_reply)."""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    target, label, explicit = _museo_target_date(text, now)
    if explicit:
        events = museo_events_on(target, circolari=circolari, now=now)
        if not events:
            lines = [f"🏛️ {esc(label)} non è previsto nessun evento "
                     "al Museo T.I.M.E."]
            info = museo_booking_info()
            if info:
                lines.append(esc(info))
            lines.append(a_link(MUSEO_TIME_URL,
                                "Pagina Museo T.I.M.E."))
            return "\n".join(lines)
        if target < now.date():
            lines = ["🏛️ <b>Museo T.I.M.E.</b> — già passato: "
                     f"{_date_label(target)}"]
        else:
            lines = [f"🏛️ <b>Museo T.I.M.E.</b> — {esc(label.lower())} "
                     f"{target.day}/{target.month}/{target.year}"]
        for ev in events:
            lines += _museo_event_lines(ev)
        return "\n".join(lines)
    all_events = museo_events(circolari=circolari, now=now,
                              include_past=True)
    events = [(d, c) for d, c in all_events if d >= now.date()]
    lines = ["🏛️ <b>Museo T.I.M.E.</b>"]
    if events:
        for d, c in events[:8]:
            ev = _museo_event_details(c, d)
            lines.append(f"{d.day}/{d.month}/{d.year}:")
            lines += _museo_event_lines(ev)
    else:
        lines.append("Nessun evento in programma nelle circolari "
                     "pubbliche.")
        past = [(d, c) for d, c in all_events if d < now.date()]
        if past:
            last_day = max(d for d, _c in past)
            lines.append(f"Ultimo già passato: {_date_label(last_day)}")
            for ev in _museo_details_dedup(
                    [(d, c) for d, c in past if d == last_day]):
                lines += _museo_event_lines(ev)
    info = museo_booking_info()
    if info:
        lines.append(esc(info))
    lines.append(a_link(MUSEO_TIME_URL, "Pagina Museo T.I.M.E."))
    return "\n".join(lines)


def museo_reply(text: str = "", now: datetime | None = None,
                circolari=None, fetcher=None, downloader=None) -> Reply:
    """Eventi Museo T.I.M.E. del giorno chiesto, ognuno con dati e
    PDF della circolare come documento. Riservata: link + accedi con
    la mail scolastica, niente PDF."""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    target, label, explicit = _museo_target_date(text, now)
    past_fallback = False
    if not explicit:
        all_events = museo_events(circolari=circolari, now=now,
                                  include_past=True)
        upcoming = [(d, c) for d, c in all_events if d >= now.date()]
        if upcoming:
            # Prossimi eventi: dettagli + PDF di ciascuno
            events = _museo_details_dedup(upcoming)
            head = "🏛️ <b>Museo T.I.M.E.</b> — prossimi eventi"
        else:
            past = [(d, c) for d, c in all_events if d < now.date()]
            if not past:
                return Reply(text=format_museo_time(
                    text, now=now, circolari=circolari))
            last_day = max(d for d, _c in past)
            events = _museo_details_dedup(
                [(d, c) for d, c in past if d == last_day])
            past_fallback = True
            head = ("🏛️ <b>Museo T.I.M.E.</b> — nessun prossimo evento "
                    "in programma nelle circolari pubbliche.\n"
                    f"Ultimo già passato: {_date_label(last_day)}")
    else:
        events = museo_events_on(target, circolari=circolari, now=now)
        if not events:
            return Reply(text=format_museo_time(text, now=now,
                                                circolari=circolari))
        if target < now.date():
            head = ("🏛️ <b>Museo T.I.M.E.</b> — già passato: "
                    f"{_date_label(target)}")
        else:
            head = (f"🏛️ <b>Museo T.I.M.E.</b> — {esc(label.lower())} "
                    f"{target.day}/{target.month}/{target.year}")
    lines = [head]
    documents = []
    for ev in events:
        if not explicit and not past_fallback:
            d = ev["data"]
            lines.append(f"{d.day}/{d.month}/{d.year}:")
        lines += _museo_event_lines(ev)
        numero = ev["numero"]
        if numero is None:
            continue
        info = resolve_circolare(numero, circolari=circolari,
                                 fetcher=fetcher, now=now)
        if info.get("status") == "reserved":
            lines.append("  🔒 Circolare riservata al personale. "
                         "Aprila sul sito e accedi con la tua mail "
                         "scolastica: "
                         + a_link(info["url"], "vai alla circolare"))
            continue
        if info.get("status") == "error":
            lines.append("  ⚠️ " + SITE_DOWN)
            continue
        if info.get("status") != "public" or not info.get("pdfs"):
            continue
        for title, url in info["pdfs"][:MAX_CIRCOLARE_DOCS]:
            data = download_public_pdf(url, downloader=downloader)
            if data is None:
                lines.append("  PDF: " + a_link(url, "scarica PDF"))
                continue
            filename = unquote(
                urlparse(url).path.rstrip("/").split("/")[-1])
            filename = re.sub(r"[^A-Za-z0-9._-]+", "-",
                              filename).strip("-.")
            if not filename.lower().endswith(".pdf"):
                filename = f"circ-n-{numero}.pdf"
            documents.append((data, filename,
                              _circolare_caption(info)[:1024]))
    if past_fallback:
        info = museo_booking_info()
        if info:
            lines.append(esc(info))
        lines.append(a_link(MUSEO_TIME_URL, "Pagina Museo T.I.M.E."))
    return Reply(text="\n".join(lines), documents=documents)

# ---------- Open Day / EspeRiciclo / recupero / CdC / consiglio ----------
# Regola di Francesca: scrivendo il tema ("open day", "espericiclo",
# "corsi di recupero", "cdc", "consiglio di istituto") il bot manda
# SOLO il prossimo evento imminente da circolari pubbliche (giorno,
# orari, numero circolare, link, PDF), poi dice gli altri giorni e
# come chiedere un altro giorno: "espericiclo 15 gennaio".
# "cdc 4MB" filtra per classe. Singolare e plurale dei temi
# ("consigli di classe", "collegi docenti", ...) stessa risposta. Se non c'è nessun prossimo evento,
# mostra l'ultimo già passato dichiarandolo tale; un giorno preciso
# passato viene dichiarato già passato. Circolare riservata: link +
# accedi con la mail scolastica, niente PDF. Solo dati pubblici.

TOPIC_EVENTS = {
    "open_day": {
        "emoji": "🎓", "label": "Open Day", "command": "open day",
        "noun": "eventi",
        "candidate": r"open\s*days?|orientamento\s+in\s+entrata",
        "match": r"open\s*days?|orientamento\s+in\s+entrata",
        "none_next": "Nessun Open Day in programma nelle circolari pubbliche.",
        "none_day": "non è previsto nessun Open Day",
        "dedup": "date",
    },
    "espericiclo": {
        "emoji": "♻️", "label": "EspeRiciclo", "command": "espericiclo",
        "noun": "eventi",
        # Titoli candidati anche senza il nome (es. "Swap Party"):
        # si legge il testo pubblico e si richiede "espericiclo" lì.
        "candidate": r"espericicl[oi]|espe\s*ricicl[oi]|swap|sostenib|ambiente|ricicl[oi]|ecolog",
        "match": r"espericicl[oi]|espe\s*ricicl[oi]",
        "none_next": "Nessun evento EspeRiciclo in programma nelle circolari pubbliche.",
        "none_day": "non è previsto nessun evento EspeRiciclo",
        "dedup": "date",
    },
    "recupero": {
        "emoji": "📚", "label": "Corsi di recupero",
        "command": "corsi di recupero", "noun": "corsi",
        "candidate": r"recuper[oi]|\bcors[oi]\b",
        "match": r"cors[oi]\s+di\s+recuper[oi]|recuper[oi]",
        "none_next": "Nessun corso di recupero in programma nelle circolari pubbliche.",
        "none_day": "non è previsto nessun corso di recupero",
        "dedup": "date_materia_classi",
    },
    "cdc": {
        "emoji": "👥", "label": "Consiglio di classe", "command": "cdc",
        "noun": "consigli",
        "candidate": r"\bcdc\b|consigl(?:io|i)\s+di\s+classe",
        "match": r"\bcdc\b|consigl(?:io|i)\s+di\s+classe",
        "none_next": "Nessun consiglio di classe in programma nelle circolari pubbliche.",
        "none_day": "non è previsto nessun consiglio di classe",
        "dedup": "date_classi",
    },
    "consiglio_istituto": {
        "emoji": "🏛️", "label": "Consiglio di istituto",
        "command": "consiglio di istituto", "noun": "consigli",
        "candidate": r"consigl(?:io|i)\s+(?:di\s+|d['’]\s*)?istituto",
        "match": r"consigl(?:io|i)\s+(?:di\s+|d['’]\s*)?istituto",
        "none_next": "Nessun consiglio di istituto in programma nelle circolari pubbliche.",
        "none_day": "non è previsto nessun consiglio di istituto",
        "dedup": "date",
    },
    "collegio": {
        "emoji": "👩‍🏫", "label": "Collegio docenti",
        "command": "collegio docenti", "noun": "collegi",
        "candidate": r"colleg(?:io|i)\s+(?:dei\s+)?docenti",
        "match": r"colleg(?:io|i)\s+(?:dei\s+)?docenti",
        "none_next": "Nessun collegio docenti in programma nelle circolari pubbliche.",
        "none_day": "non è previsto nessun collegio docenti",
        "dedup": "date",
    },
    "ricevimento": {
        "emoji": "👪", "label": "Ricevimento genitori / colloqui",
        "command": "ricevimento genitori", "noun": "ricevimenti",
        "candidate": r"riceviment[oi]|colloqu(?:io|i)",
        "match": r"riceviment[oi]|colloqu(?:io|i)",
        "none_next": "Nessun ricevimento genitori / colloquio in programma nelle circolari pubbliche.",
        "none_day": "non è previsto nessun ricevimento genitori / colloquio",
        "dedup": "date",
    },
    "assemblea": {
        "emoji": "✊", "label": "Assemblea sindacale",
        "command": "assemblea sindacale", "noun": "assemblee",
        "altri": "altre assemblee",
        "candidate": r"assemble[ae]\s+sindacal[ei]",
        "match": r"assemble[ae]\s+sindacal[ei]",
        "none_next": "Nessuna assemblea sindacale in programma nelle circolari pubbliche.",
        "none_day": "non è prevista nessuna assemblea sindacale",
        "dedup": "date",
    },
    "sciopero": {
        "emoji": "🚫", "label": "Sciopero scuola", "command": "scioperi",
        "noun": "scioperi",
        "candidate": r"scioper",
        "match": r"scioper",
        "none_next": "Nessuno sciopero della scuola in programma nelle fonti pubbliche controllate.",
        "none_day": "non è previsto nessuno sciopero della scuola",
        "dedup": "date",
    },
}

_MONTH_NAMES_IT = ["", "gennaio", "febbraio", "marzo", "aprile",
                   "maggio", "giugno", "luglio", "agosto",
                   "settembre", "ottobre", "novembre", "dicembre"]


def topic_event_key(text: str) -> str:
    """Tema evento chiesto nella frase, o '' se nessuno."""
    low = strip_accents(text or "").lower()
    if re.search(r"scioper", low):
        return "sciopero"
    if re.search(r"assemble[ae]\s+sindacal[ei]", low):
        return "assemblea"
    if re.search(r"colleg(?:io|i)\s+(?:dei\s+)?docenti", low):
        return "collegio"
    if re.search(r"riceviment[oi]|colloqu(?:io|i)", low):
        return "ricevimento"
    if re.search(r"consigl(?:io|i)\s+(?:di\s+|d['’]\s*)?istituto", low):
        return "consiglio_istituto"
    if re.search(r"\bcdc\b|consigl(?:io|i)\s+di\s+classe", low):
        return "cdc"
    if re.search(r"espericicl[oi]|espe\s*ricicl[oi]", low):
        return "espericiclo"
    if re.search(r"open\s*days?", low):
        return "open_day"
    if re.search(r"cors[oi]\s+di\s+recuper[oi]|recuper[oi]\b", low) \
            and ("corso" in low or "corsi" in low
                 or "recupero" in low):
        # "corsi di recupero" / "corso di recupero"; anche solo
        # "recupero" con giorno/classe, ma non frasi generiche.
        if "recupero" in low or "recuperi" in low:
            return "recupero"
    return ""


def _topic_target_date(text: str, now: datetime):
    """(data|None, esplicito) da '15 gennaio', '15/01', '15 gennaio
    2027', oggi/domani/dopodomani, nome del giorno. None se nessun
    giorno chiesto (= prossimo imminente)."""
    low = strip_accents(text or "").lower()
    today = now.date()
    if "dopodomani" in low:
        return today + timedelta(days=2), True
    if "domani" in low:
        return today + timedelta(days=1), True
    if "ieri" in low:
        return today - timedelta(days=1), True
    if "oggi" in low:
        return today, True
    m = re.search(r"\b(\d{1,2})\s+(" + "|".join(MONTHS_IT) +
                  r")(?:\s+(20\d{2}))?\b", low)
    if m:
        day, mon = int(m.group(1)), MONTHS_IT[m.group(2)]
        if m.group(3):
            years = [int(m.group(3))]
        else:
            years = [today.year, today.year + 1]
        for year in years:
            try:
                cand = date(year, mon, day)
            except ValueError:
                continue
            # Senza anno: "15 gennaio" a fine dicembre = gennaio
            # prossimo; una data appena passata resta quella.
            if len(years) == 1 or cand >= today \
                    or (today - cand).days <= 60:
                return cand, True
        return None, True
    m = re.search(r"\b(\d{1,2})[/.\-](\d{1,2})"
                  r"(?:[/.\-](20\d{2}))?\b", low)
    if m:
        day, mon = int(m.group(1)), int(m.group(2))
        years = [int(m.group(3))] if m.group(3) \
            else [today.year, today.year + 1]
        for year in years:
            try:
                cand = date(year, mon, day)
            except ValueError:
                continue
            if len(years) == 1 or cand >= today \
                    or (today - cand).days <= 60:
                return cand, True
        return None, True
    for name in DAY_ALIASES:
        if re.search(rf"\b{name}\b", low):
            return _date_for_day_token(name, now), True
    return None, False


def _topic_dates(hay: str, ref: date) -> set[date]:
    """Date evento da titolo/testo: extract_dates + intervalli tipo
    '18-22 gennaio 2027' / '18 e 22 gennaio'. Via la data di
    pubblicazione, che non è la data dell'evento."""
    cleaned = re.sub(r"pubblicato:?\s*\d{1,2}[./]\d{1,2}[./]20\d{2}",
                     " ", strip_accents(hay or "").lower())
    out = extract_dates(cleaned, ref)
    for d1, d2, mon, year in re.findall(
            r"\b(\d{1,2})\s*(?:-|–|e)\s*(\d{1,2})\s+("
            + "|".join(MONTHS_IT) + r")\s+(20\d{2})\b", cleaned):
        for d in (d1, d2):
            try:
                out.add(date(int(year), MONTHS_IT[mon], int(d)))
            except ValueError:
                pass
    return out


def _topic_materia(c: Circolare) -> str:
    """Materia di un corso di recupero dal titolo, se indicata."""
    title = _clean_circolare_title(c.titolo)
    title = re.sub(r"^Circ\. n\. \d+\s*-\s*", "", title)
    m = re.search(r"recupero\s+(?:di\s+)?(.+?)(?:\s*[-–]\s*|\s+class[ei]\b"
                  r"|\s+per\s+le\s+class|\s+il\s+\d|\s+del\s+\d|$)",
                  title, re.IGNORECASE)
    if m:
        materia = clean(m.group(1)).strip(" -–:")
        # Scarta code generiche che non sono una materia.
        if materia and strip_accents(materia).lower() not in (
                "classi", "classe", "studenti", "alunni"):
            return materia[:60]
    m = re.search(r"corso\s+di\s+(.+?)(?:\s*[-–]\s*|\s+class[ei]\b|$)",
                  title, re.IGNORECASE)
    if m and "recupero" in strip_accents(title).lower():
        return clean(m.group(1)).strip(" -–:")[:60]
    return ""


def _topic_event_details(key: str, c: Circolare,
                         target: date | None) -> dict:
    if not c.testo:
        fetch_circolare_text(c)
    hay = c.titolo + " " + c.testo
    numero = None
    m = re.search(r"circ\.?\s*n\.?\s*(\d+)", strip_accents(c.titolo),
                  re.IGNORECASE)
    if m:
        numero = int(m.group(1))
    else:
        parsed = circolare_number_from_url(c.url)
        numero = parsed[0] if parsed else None
    nome = _clean_circolare_title(c.titolo)
    nome = re.sub(r"^Circ\. n\. \d+\s*-\s*", "", nome)
    return {
        "key": key, "circolare": c, "numero": numero, "nome": nome,
        "ora": (_extract_time_range(hay) or (
            "intera giornata" if key == "sciopero"
            and "intera giornata" in strip_accents(hay).lower()
            else "")), "data": target,
        "classi": extract_classes(hay),
        "materia": _topic_materia(c) if key == "recupero" else "",
        "aula": _extract_place(hay) if key == "recupero" else "",
        "reserved_hint": "è riservato" in c.testo
        or "contenuto riservato" in c.testo.lower(),
        "proclamato": "", "fonte_url": "", "fonte_label": "",
    }


def _topic_dedup_key(key: str, ev: dict):
    mode = TOPIC_EVENTS[key]["dedup"]
    if mode == "date_materia_classi":
        return (ev["data"], strip_accents(ev["materia"]).lower(),
                tuple(ev["classi"]))
    if mode == "date_classi":
        return (ev["data"], tuple(ev["classi"]))
    return (ev["data"],)


def _topic_event_score(ev: dict, classe: str = "") -> float:
    """A parità di giorno vince la circolare principale, non
    integrazioni/elenchi presenze."""
    title = strip_accents(ev["circolare"].titolo).lower()
    score = min(len(title), 140) / 100.0
    for word in ("integrazione", "presenze", "elenco", "rettifica",
                 "variazione"):
        if word in title:
            score -= 10
    if classe and classe in ev["classi"]:
        score += 5
    return score


def topic_events(key: str, circolari=None,
                 now: datetime | None = None,
                 classe: str = "", scioperi_data=None,
                 scioperi_fetcher=None, target_hint=None):
    """(eventi datati, circolari senza data) per un tema, da
    circolari pubbliche. Datati ordinati per giorno, deduplicati
    (una circolare principale per giorno/evento). Nessuna data
    inventata: solo date scritte in titolo/testo."""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    today = now.date()
    cfg = TOPIC_EVENTS[key]
    items = (circolari if circolari is not None
             else fetch_circolari(limit=60))
    dated: list[dict] = []
    undated: list[dict] = []
    for c in items:
        title_low = strip_accents(c.titolo).lower()
        if not re.search(cfg["candidate"], title_low) \
                and not (c.testo and re.search(
                    cfg["match"],
                    strip_accents(c.testo).lower())):
            continue
        if not c.testo:
            fetch_circolare_text(c)  # sito giù: sale SITE_DOWN
        hay_low = strip_accents(c.titolo + " " + c.testo).lower()
        if not re.search(cfg["match"], hay_low):
            continue
        if key == "sciopero" and ("revoc" in hay_low
                                  or "differit" in hay_low):
            continue  # sciopero revocato/differito: escluso
        classi = extract_classes(c.titolo + " " + c.testo)
        if classe and classe not in classi:
            # Con filtro classe (cdc 4MB) tiene solo le circolari
            # che citano la classe; le generiche senza classi
            # citate restano solo se senza data (riservate), con
            # avviso in risposta che non è verificabile.
            if classi or _topic_dates(c.titolo, today) \
                    or _topic_dates(c.testo, today):
                continue
            undated.append(_topic_event_details(key, c, None))
            continue
        dates = _topic_dates(c.titolo, today)
        if not dates:
            dates = _topic_dates(c.testo, today)
        if not dates:
            undated.append(_topic_event_details(key, c, None))
            continue
        for d in dates:
            dated.append(_topic_event_details(key, c, d))
    best: dict = {}
    for ev in dated:
        k = _topic_dedup_key(key, ev)
        if k not in best or _topic_event_score(ev, classe) \
                > _topic_event_score(best[k], classe):
            best[k] = ev
    dated = sorted(best.values(),
                   key=lambda e: (e["data"], e["nome"].lower()))
    source_error = ""
    if key == "sciopero":
        # Fonti online in ordine: circolari scuola (sopra) +
        # Cruscotto pubblico Funzione Pubblica. A parità di giorno
        # vince la circolare della scuola (con PDF), arricchita
        # con chi lo ha proclamato dal Cruscotto.
        # Anche il passato recente: senza prossimi scioperi si
        # mostra l'ultimo già passato, non solo "nessuno".
        start = min(today - timedelta(days=180),
                    target_hint or today)
        end = max(today + timedelta(days=180),
                  target_hint or today)
        try:
            if scioperi_data is not None:
                online = parse_scioperi_cruscotto(scioperi_data)
            else:
                online = fetch_scioperi_cruscotto(
                    start, end, fetcher=scioperi_fetcher)
        except Exception:
            online = []
            source_error = ("Cruscotto scioperi (Funzione Pubblica) "
                            "non raggiungibile")
        by_day = {e["data"]: e for e in dated}
        for ev in online:
            if ev["data"] in by_day:
                if ev.get("proclamato") \
                        and not by_day[ev["data"]].get("proclamato"):
                    by_day[ev["data"]]["proclamato"] = \
                        ev["proclamato"]
                continue
            dated.append(ev)
        dated.sort(key=lambda e: (e["data"], e["nome"].lower()))
    return dated, undated, source_error


# ---------- Scioperi scuola: Cruscotto pubblico Funzione Pubblica ----------
# Fonte online pubblica senza login verificata 25/12/2026:
# Cruscotto degli scioperi nel pubblico impiego (Dipartimento della
# Funzione Pubblica), API pubblica usata dal sito stesso:
# gepas-api.perlapa.gov.it/api/Public/Scioperi/Pubblicati
# Si tengono solo scioperi che interessano il comparto scuola
# (ISTRUZIONE RICERCA / settore SCUOLE, o sciopero generale),
# nazionali o Bergamo/Lombardia, esclusi i revocati e quelli di
# altre singole amministrazioni/territori (es. trasporti locali).
SCIOPERI_API_URL = ("https://gepas-api.perlapa.gov.it/api"
                    "/Public/Scioperi/Pubblicati")
SCIOPERI_PAGE_URL = "https://crusc-gepas.perlapa.gov.it/"


def _sciopero_relevant(item: dict, entry: dict) -> bool:
    stato = strip_accents(str(
        (item.get("statoSciopero") or {}).get("descrizione", ""))
    ).lower()
    if "revoc" in stato or "differ" in stato:
        return False
    tipologia = strip_accents(str(
        (item.get("tipologiaSciopero") or {}).get("descrizione", ""))
    ).lower()
    comparti = entry.get("compartiCoinvolti") or []
    scuola = False
    amministrazioni = []
    for comp in comparti:
        nome = strip_accents(str(
            comp.get("descrizioneComparto", ""))).lower()
        settore = strip_accents(str(
            comp.get("descrizioneSettore", ""))).lower()
        if "istruzione" in nome or "scuol" in settore:
            scuola = True
        amministrazioni += comp.get("amministrazioni") or []
    if tipologia == "generale":
        scuola = True
    if not scuola:
        hay = strip_accents(
            str(item.get("denominazioneSciopero", "")) + " "
            + str(entry.get("soggettiCoinvolti", ""))).lower()
        if not any(k in hay for k in ("scuol", "docent", "ata",
                                      "istruzione")):
            return False
    if amministrazioni:
        # Sciopero di singole amministrazioni: solo se riguarda
        # Bergamo/Lombardia/Paleocapa, non altri territori/enti.
        names = strip_accents(" ".join(
            str(a.get("descrizione", "")) for a in amministrazioni)
        ).lower()
        if not any(k in names for k in ("bergamo", "lombardia",
                                        "paleocapa")):
            return False
    return True


def parse_scioperi_cruscotto(items) -> list[dict]:
    """Eventi sciopero scuola dal JSON pubblico del Cruscotto."""
    out = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        for entry in item.get("dateSciopero") or []:
            if not _sciopero_relevant(item, entry):
                continue
            try:
                when = datetime.fromtimestamp(
                    int(entry["data"]) / 1000,
                    ZoneInfo("Europe/Rome")).date()
            except (KeyError, TypeError, ValueError, OSError):
                continue
            sigle = entry.get("sigleSindacaliCheIndicono") or []
            partecipano = entry.get("sigleSindacaliChePartecipano") or []
            proclamato = ", ".join(str(x) for x in sigle)
            if partecipano:
                proclamato += (" (adesioni: "
                               + ", ".join(str(x) for x in partecipano)
                               + ")")
            ora = ("intera giornata" if entry.get("interaGiornata")
                   else clean(str(entry.get("periodoSciopero", ""))))
            detail_id = item.get("id") or ""
            fonte = (SCIOPERI_PAGE_URL + "detail/" + str(detail_id)
                     if detail_id else SCIOPERI_PAGE_URL)
            out.append({
                "key": "sciopero", "circolare": None, "numero": None,
                "nome": clean(str(item.get(
                    "denominazioneSciopero", "Sciopero scuola"))),
                "ora": ora, "data": when, "classi": [],
                "materia": "", "aula": "", "reserved_hint": False,
                "proclamato": proclamato, "fonte_url": fonte,
                "fonte_label": "Cruscotto scioperi (Funzione Pubblica)",
            })
    out.sort(key=lambda e: e["data"])
    return out


def fetch_scioperi_cruscotto(start: date, end: date,
                             fetcher=None) -> list[dict]:
    """Scioperi scuola dal Cruscotto pubblico nel periodo chiesto.
    fetcher iniettabile per i test: fetcher(params) -> lista JSON.
    Solleva requests.RequestException se la fonte non risponde."""
    def _load():
        if fetcher is not None:
            return parse_scioperi_cruscotto(fetcher({
                "DataInizioPeriodo": start.isoformat(),
                "DataFinePeriodo": end.isoformat()}))
        items = []
        page = 1
        while page <= 10:
            resp = requests.get(SCIOPERI_API_URL, params={
                "OrderBy": "DataInizioSciopero", "Ascending": "true",
                "ScioperoDeiProssimi30Giorni": "false",
                "DataInizioPeriodo": start.isoformat(),
                "DataFinePeriodo": end.isoformat(),
                "PageNumber": page, "PageSize": 50,
            }, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
            resp.raise_for_status()
            batch = resp.json()
            if not isinstance(batch, list):
                break
            items += batch
            try:
                pagination = json.loads(
                    resp.headers.get("pagination", "{}"))
                total_pages = int(pagination.get("totalPages", 1))
            except (ValueError, TypeError):
                total_pages = 1
            if page >= total_pages or not batch:
                break
            page += 1
        return parse_scioperi_cruscotto(items)
    if fetcher is not None:
        return _load()
    return cached(f"scioperi_cruscotto_{start}_{end}", 3600, _load)


def _topic_event_lines(ev: dict) -> list[str]:
    c = ev["circolare"]
    lines = [f"• {esc(short_title(ev['nome'], 120))}"]
    ora = ev["ora"] or "orario non indicato in circolare"
    if c is not None:
        circ_txt = (f"Circ. n. {ev['numero']}" if ev["numero"]
                    else "Circolare")
        lines.append(f"  🕐 {esc(ora)} · {esc(circ_txt)} · "
                     + a_link(c.url, "link circolare"))
    else:
        lines.append(f"  🕐 {esc(ora)} · "
                     + a_link(ev.get("fonte_url") or SCIOPERI_PAGE_URL,
                              ev.get("fonte_label") or "fonte"))
    if ev.get("proclamato"):
        lines.append(f"  Proclamato da: {esc(ev['proclamato'])}")
    meta = []
    if ev["key"] == "recupero":
        meta.append("Materia: " + (esc(ev["materia"])
                                   if ev["materia"]
                                   else "non indicata in circolare"))
        meta.append("Classi: " + (" ".join(
            b_class(x) for x in ev["classi"])
            if ev["classi"] else "non indicate in circolare"))
        if ev["aula"]:
            meta.append(u_room(ev["aula"]))
    elif ev["key"] == "cdc" and ev["classi"]:
        meta.append("Classi: " + " ".join(
            b_class(x) for x in ev["classi"]))
    if meta:
        lines.append("  " + " · ".join(meta))
    return lines


def _topic_other_dates_line(key: str, other_dates: list[date],
                            classe: str = "") -> str:
    cfg = TOPIC_EVENTS[key]
    altri = cfg.get("altri", f"altri {cfg['noun']}")
    cmd = cfg["command"]
    if classe:
        cmd = f"{cmd} {classe}"
    istruzione = ("Se vuoi sapere un altro evento, scrivi: "
                  f"<b>{esc(cmd)} [giorno]</b>")
    if not other_dates:
        return (f"Non ci sono {altri} in programma "
                f"nelle circolari pubbliche.\n{istruzione}.")
    giorni = ", ".join(_date_label(d) for d in other_dates[:8])
    if len(other_dates) > 8:
        giorni += ", …"
    first = other_dates[0]
    example = f"{cmd} {first.day} {_MONTH_NAMES_IT[first.month]}"
    return (f"Ci sono {altri} i giorni: {esc(giorni)}.\n"
            f"{istruzione} (es. {esc(example)}).")


def _topic_ask_other_day_line(key: str, classe: str = "") -> str:
    cfg = TOPIC_EVENTS[key]
    cmd = cfg["command"]
    if classe:
        cmd = f"{cmd} {classe}"
    return ("Se vuoi sapere un altro evento, scrivi: "
            f"<b>{esc(cmd)} [giorno]</b>.")


def _topic_select(key: str, text: str, now: datetime,
                  circolari=None, scioperi_data=None,
                  scioperi_fetcher=None):
    """(head, eventi da mostrare, altre date, senza data, classe,
    target, esplicito, errore fonte, stato) secondo la regola del
    prossimo imminente. Stato: "last_past" se, senza prossimi, si
    mostra l'ultimo già passato; "explicit_past" per un giorno
    preciso passato; altrimenti ""."""
    cfg = TOPIC_EVENTS[key]
    classe = find_class_in_text(text) if key in ("cdc", "recupero") \
        else ""
    target, explicit = _topic_target_date(text, now)
    dated, undated, source_error = topic_events(
        key, circolari=circolari, now=now, classe=classe,
        scioperi_data=scioperi_data,
        scioperi_fetcher=scioperi_fetcher, target_hint=target)
    today = now.date()
    if explicit and target is not None:
        shown = [e for e in dated if e["data"] == target]
        other = sorted({e["data"] for e in dated
                        if e["data"] >= today and e["data"] != target})
        if shown and target < today:
            head = (f"{cfg['emoji']} <b>{esc(cfg['label'])}</b> — "
                    f"già passato: {_date_label(target)}")
            state = "explicit_past"
        else:
            head = (f"{cfg['emoji']} <b>{esc(cfg['label'])}</b> — "
                    f"{_date_label(target)}")
            state = ""
        if classe:
            head += f" · {b_class(classe)}"
        return (head, shown, other, undated, classe, target,
                explicit, source_error, state)
    upcoming = [e for e in dated if e["data"] >= today]
    if not upcoming:
        past = [e for e in dated if e["data"] < today]
        if past:
            last_day = max(e["data"] for e in past)
            shown = [e for e in past if e["data"] == last_day]
            head = (f"{cfg['emoji']} {cfg['none_next']}\n"
                    f"Ultimo già passato: {_date_label(last_day)}")
            if classe:
                head += f" · {b_class(classe)}"
            return (head, shown, [], undated, classe, target,
                    explicit, source_error, "last_past")
        return ("", [], [], undated, classe, target, explicit,
                source_error, "")
    first_day = upcoming[0]["data"]
    shown = [e for e in upcoming if e["data"] == first_day]
    other = sorted({e["data"] for e in upcoming
                    if e["data"] != first_day})
    head = (f"{cfg['emoji']} <b>{esc(cfg['label'])}</b> — "
            f"prossimo: {_date_label(first_day)}")
    if classe:
        head += f" · {b_class(classe)}"
    return (head, shown, other, undated, classe, target,
                explicit, source_error, "")


def _topic_undated_lines(key: str, undated: list[dict],
                         classe: str = "") -> list[str]:
    """Circolare sul tema senza data visibile nelle informazioni
    pubbliche (spesso riservata: CdC, consiglio di istituto)."""
    if not undated:
        return []
    ev = undated[0]
    cfg = TOPIC_EVENTS[key]
    lines = [f"{cfg['emoji']} <b>{esc(cfg['label'])}</b> — data non "
             "indicata nelle informazioni pubbliche:"]
    lines += _topic_event_lines(ev)
    if classe and classe not in ev["classi"]:
        lines.append(f"  Non è verificabile dalle informazioni "
                     f"pubbliche se riguarda la {b_class(classe)}.")
    return lines


def format_topic_event(key: str, text: str = "",
                       now: datetime | None = None,
                       circolari=None, scioperi_data=None,
                       scioperi_fetcher=None) -> str:
    """Versione solo testo (link circolare, niente documento)."""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    cfg = TOPIC_EVENTS[key]
    (head, shown, other, undated, classe, target, explicit,
     source_error, state) = _topic_select(
        key, text, now, circolari=circolari,
        scioperi_data=scioperi_data, scioperi_fetcher=scioperi_fetcher)
    if not shown:
        if source_error and not undated:
            return (f"⚠️ {SITE_DOWN} Fonte non raggiungibile: "
                    f"{esc(source_error)}.")
        if explicit and target is not None:
            lines = [f"{cfg['emoji']} Il {target.day}/"
                     f"{target.month}/{target.year} "
                     f"{cfg['none_day']}"
                     + (f" per la {b_class(classe)}" if classe else "")
                     + "."]
            lines += _topic_undated_lines(key, undated, classe)
            return "\n".join(lines)
        if undated:
            return "\n".join(
                _topic_undated_lines(key, undated, classe))
        return f"{cfg['emoji']} {cfg['none_next']}"
    lines = [head]
    for ev in shown[:8]:
        lines += _topic_event_lines(ev)
        if ev["reserved_hint"]:
            lines.append("  🔒 Circolare riservata al personale. "
                         "Aprila sul sito e accedi con la tua mail "
                         "scolastica: "
                         + a_link(ev["circolare"].url,
                                  "vai alla circolare"))
    if state == "last_past":
        lines += _topic_undated_lines(key, undated, classe)
        lines.append(_topic_ask_other_day_line(key, classe))
    else:
        lines.append(_topic_other_dates_line(key, other, classe))
    if source_error:
        lines.append(f"⚠️ {SITE_DOWN} Fonte non raggiungibile: "
                     f"{esc(source_error)}.")
    return "\n".join(lines)


def topic_event_reply(key: str, text: str = "",
                      now: datetime | None = None,
                      circolari=None, fetcher=None,
                      downloader=None, scioperi_data=None,
                      scioperi_fetcher=None) -> Reply:
    """Prossimo evento del tema (o quello del giorno chiesto; senza
    prossimi, l'ultimo già passato), con PDF della circolare come
    documento. Riservata: link + accedi con la mail scolastica,
    niente PDF."""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    cfg = TOPIC_EVENTS[key]
    (head, shown, other, undated, classe, target, explicit,
     source_error, state) = _topic_select(
        key, text, now, circolari=circolari,
        scioperi_data=scioperi_data, scioperi_fetcher=scioperi_fetcher)
    if not shown and not explicit and undated:
        shown = undated[:1]
        head = ""
    if not shown:
        return Reply(text=format_topic_event(
            key, text, now=now, circolari=circolari,
            scioperi_data=scioperi_data,
            scioperi_fetcher=scioperi_fetcher))
    lines = [head] if head else []
    if not head:
        lines += _topic_undated_lines(key, shown, classe)
        shown_events = shown
    else:
        shown_events = shown[:8]
        for ev in shown_events:
            lines += _topic_event_lines(ev)
        if state == "last_past" and undated:
            lines += _topic_undated_lines(key, undated, classe)
            shown_events = shown_events + undated[:1]
    documents = []
    for ev in shown_events:
        if len(documents) >= 8:
            break
        if ev["circolare"] is None:
            continue  # fonte online (Cruscotto): link già in testo
        numero = ev["numero"]
        if numero is not None:
            info = resolve_circolare(numero, circolari=circolari,
                                     fetcher=fetcher, now=now)
        else:
            info = _info_from_url(ev["circolare"].url,
                                  fetcher=fetcher)
            if info is None:
                continue
        if info.get("status") == "reserved":
            lines.append("  🔒 Circolare riservata al personale. "
                         "Aprila sul sito e accedi con la tua mail "
                         "scolastica: "
                         + a_link(info["url"], "vai alla circolare"))
            continue
        if info.get("status") == "error":
            lines.append("  ⚠️ " + SITE_DOWN)
            continue
        if info.get("status") != "public" or not info.get("pdfs"):
            continue
        for title, url in info["pdfs"][:MAX_CIRCOLARE_DOCS]:
            if len(documents) >= 8:
                break
            data = download_public_pdf(url, downloader=downloader)
            if data is None:
                lines.append("  PDF: " + a_link(url, "scarica PDF"))
                continue
            filename = unquote(
                urlparse(url).path.rstrip("/").split("/")[-1])
            filename = re.sub(r"[^A-Za-z0-9._-]+", "-",
                              filename).strip("-.")
            if not filename.lower().endswith(".pdf"):
                filename = f"circ-n-{numero}.pdf" if numero \
                    else "circolare.pdf"
            caption = (_circolare_caption(info) if numero is not None
                       else esc(short_title(ev["nome"], 160)) + "\n"
                       + a_link(ev["circolare"].url,
                                "Pagina circolare"))
            documents.append((data, filename, caption[:1024]))
    if head and state == "last_past":
        lines.append(_topic_ask_other_day_line(key, classe))
    elif head:
        lines.append(_topic_other_dates_line(key, other, classe))
    if source_error:
        lines.append(f"⚠️ {SITE_DOWN} Fonte non raggiungibile: "
                     f"{esc(source_error)}.")
    return Reply(text="\n".join(lines), documents=documents)


def is_today_at_school_question(text: str) -> bool:
    low = strip_accents(text or "").lower()
    return bool(re.search(
        r"(cosa|che|che cosa)\s+c'?e\s+(oggi|domani)\s+a\s+scuola", low)
        or "cosa succede oggi a scuola" in low
        or "novita oggi a scuola" in low
        or "cosa c'e' oggi" in low)


def format_today_at_school(text: str = "",
                           now: datetime | None = None,
                           circolari=None) -> str:
    """'cosa c'è oggi a scuola?': uscite/progetti/eventi da circolari
    pubbliche + Museo T.I.M.E. se un evento è quel giorno."""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    low = strip_accents(text or "").lower()
    offset, day_label = _parse_day_offset(low, now)
    target = (now + timedelta(days=offset)).date()
    lines = [f"🏫 <b>A scuola</b> {esc(day_label)} "
             f"({target.day}/{target.month}/{target.year})"]
    banner = suspension_banner(target, day_label)
    if banner:
        lines.append(banner)
    items = (circolari if circolari is not None
             else fetch_circolari(limit=60))
    found = []
    for c in items:
        title_low = strip_accents(c.titolo).lower()
        if not (any(k in title_low for k in PROJECT_KEYWORDS)
                or _is_museo_circolare(c)):
            continue
        hay = c.titolo + " " + c.testo
        if target not in extract_dates(hay, target) and not c.testo:
            fetch_circolare_text(c)
            hay = c.titolo + " " + c.testo
        if target in extract_dates(hay, target):
            found.append(c)
    museo_today = [c for d, c in museo_events(circolari=items, now=now)
                   if d == target]
    for c in museo_today:
        if c not in found:
            found.append(c)
    if found:
        for c in found[:8]:
            classes = extract_classes(c.titolo + " " + c.testo)
            line = "• " + a_link(c.url, short_title(c.titolo))
            if classes:
                line += " " + " ".join(b_class(x) for x in classes)
            if _is_museo_circolare(c):
                line += " 🏛️"
            lines.append(line)
    elif not banner:
        lines.append("Nessuna uscita, progetto o evento nelle "
                     "circolari pubbliche.")
    return "\n".join(lines)




# ---------- Orari segreteria ----------
# Fonte primaria pubblica verificata 25/12/2026: pagina Orari Uffici
# a.s. 2026/2027. Uffici Segreteria lun-sab 10:45-13:00, giovedì anche
# 14:30-16:30; in sospensione didattica uffici per utenza 10:00-13:00;
# chiusure istituto elencate in pagina. La pagina viene riletta
# periodicamente (cache 1h); se irraggiungibile si usano i valori
# verificati qui sotto. Una pagina più vecchia con orari diversi
# (lun-ven 11-13, sab 10-12) NON viene usata.
SEGRETERIA_URL = BASE + "/istituto/orari-di-apertura/"
SEGRETERIA_FALLBACK = {
    "morning": ("10:45", "13:00"),
    "thursday_pm": ("14:30", "16:30"),
    "suspension": ("10:00", "13:00"),
    "closures": {
        date(2026, 12, 7), date(2026, 12, 24), date(2026, 12, 31),
        date(2027, 1, 2), date(2027, 3, 27), date(2027, 7, 24),
        date(2027, 7, 31), date(2027, 8, 7), date(2027, 8, 14),
        date(2027, 8, 21), date(2027, 8, 26),
    },
}
# Festività nazionali in cui la segreteria è chiusa (oltre a domeniche
# e chiusure istituto). In sospensione non festiva resta aperta 10-13.
NATIONAL_HOLIDAYS = {
    date(2026, 10, 4), date(2026, 11, 1), date(2026, 12, 8),
    date(2026, 12, 25), date(2026, 12, 26), date(2027, 1, 1),
    date(2027, 1, 6), date(2027, 3, 28), date(2027, 3, 29),
    date(2027, 4, 25), date(2027, 5, 1), date(2027, 6, 2),
}


def segreteria_info() -> dict:
    """Orari/chiusure dalla pagina pubblica Orari Uffici (cache 1h),
    con fallback ai valori verificati 2026/2027."""
    def _load():
        page = fetch(SEGRETERIA_URL).text
        text = clean(BeautifulSoup(page, "html.parser").get_text(" "))
        low = strip_accents(text).lower()
        info = {k: (set(v) if isinstance(v, set) else v)
                for k, v in SEGRETERIA_FALLBACK.items()}
        m = re.search(
            r"uffici segreteria dal lunedi al sabato dalle "
            r"(\d{1,2})[.:](\d{2}) alle (\d{1,2})[.:](\d{2}) "
            r"giovedi dalle (\d{1,2})[.:](\d{2}) alle "
            r"(\d{1,2})[.:](\d{2})", low)
        if m:
            g = m.groups()
            info["morning"] = (f"{int(g[0])}:{g[1]}",
                               f"{int(g[2])}:{g[3]}")
            info["thursday_pm"] = (f"{int(g[4])}:{g[5]}",
                                   f"{int(g[6])}:{g[7]}")
        m = re.search(
            r"sospensione dell'attivita didattica, l'apertura degli "
            r"uffici per l'utenza e assicurata dalle ore "
            r"(\d{1,2})[.:](\d{2}) alle ore (\d{1,2})[.:](\d{2})", low)
        if m:
            g = m.groups()
            info["suspension"] = (f"{int(g[0])}:{g[1]}",
                                  f"{int(g[2])}:{g[3]}")
        idx = low.find("giorni di chiusura istituto")
        if idx >= 0:
            segment = low[idx:idx + 600]
            closures = set()
            for d, mon, y in re.findall(
                    r"(\d{1,2})\s+(" + "|".join(MONTHS_IT) +
                    r")\s+(20\d{2})", segment):
                try:
                    closures.add(date(int(y), MONTHS_IT[mon], int(d)))
                except ValueError:
                    pass
            if closures:
                info["closures"] = closures
        return info
    try:
        return cached("segreteria_info", 3600, _load)
    except Exception:
        # Sito irraggiungibile e nessun dato in cache: orari verificati
        # di riserva, ma la risposta lo dichiara (SITE_DOWN).
        info = dict(SEGRETERIA_FALLBACK)
        info["_site_down"] = True
        return info


def _segreteria_open_slots(d: date, info: dict):
    """[(inizio, fine)] apertura quel giorno, [] se chiusa."""
    if d.weekday() == 6 or d in NATIONAL_HOLIDAYS \
            or d in info["closures"]:
        return []
    if no_lesson_period(d) is not None:
        # Sospensione didattica: uffici per utenza 10:00-13:00
        return [info["suspension"]]
    slots = [info["morning"]]
    if d.weekday() == 3:  # giovedì pomeriggio
        slots.append(info["thursday_pm"])
    return slots


def is_segreteria_question(text: str) -> bool:
    low = strip_accents(text or "").lower()
    return "segreteria" in low or "orari uffici" in low \
        or "ufficio aperto" in low


def format_segreteria(text: str = "",
                      now: datetime | None = None) -> str:
    """'segreteria' / 'orari segreteria' / 'segreteria domani' /
    'segreteria giovedì' -> orari di apertura di quel giorno."""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    target, label, _explicit = _museo_target_date(text, now)
    info = segreteria_info()
    slots = _segreteria_open_slots(target, info)
    day_txt = _date_label(target)
    when = label.lower() if label.lower() in ("oggi", "domani") \
        else day_txt
    when_paren = f" ({esc(day_txt)})" if when != day_txt else ""
    if slots:
        orari = " e ".join(f"{a}–{b}" for a, b in slots)
        lines = [f"🏢 <b>Segreteria</b> {esc(when)}{when_paren}: "
                 f"aperta {esc(orari)}."]
        if no_lesson_period(target) is not None:
            lines.append("Orario in sospensione didattica.")
    else:
        if target.weekday() == 6:
            reason = "domenica"
        elif target in info["closures"]:
            reason = "chiusura istituto"
        else:
            reason = "festività"
        lines = [f"🏢 <b>Segreteria</b> {esc(when)}{when_paren}: "
                 f"chiusa ({esc(reason)})."]
        cand = target + timedelta(days=1)
        for _ in range(370):
            nxt_slots = _segreteria_open_slots(cand, info)
            if nxt_slots:
                orari = " e ".join(f"{a}–{b}" for a, b in nxt_slots)
                lines.append(f"Prossima apertura: "
                             f"{_date_label(cand)}, {esc(orari)}.")
                break
            cand += timedelta(days=1)
    if info.get("_site_down"):
        lines.append("⚠️ " + SITE_DOWN
                     + " Orari qui sopra da ultima verifica.")
    lines.append(a_link(SEGRETERIA_URL, "Orari Uffici"))
    return "\n".join(lines)




# ---------- Palestra 1/2, Baskin, Fit, Laboratorio LTO ----------
GYM_ROOM_PATTERNS = (
    (r"\bpalestra\s*1\b", "Palestra 1"),
    (r"\bpalestra\s*2\b", "Palestra 2"),
    (r"\bpalestra\s*fit\b|\bfit\b", "Palestra Fit"),
    (r"\bbaskin\b", "Sp.Baskin"),
    (r"\blto\b", "Laboratorio LTO"),
)


def find_gym_room(text: str) -> str:
    """'palestra 1' / 'palestra 2' / 'baskin' / 'spazio baskin' /
    'palestra fit' -> nome spazio come in orario pubblico."""
    low = strip_accents(text or "").lower()
    if "liber" in low and not re.search(
            r"palestra\s*[12]\b|baskin|palestra\s*fit|\blto\b", low):
        return ""
    for pattern, name in GYM_ROOM_PATTERNS:
        if re.search(pattern, low):
            return name
    return ""


def _lto_circolari_lines(now: datetime, circolari=None,
                         exclude_urls=None) -> list[str]:
    """Eventi/corsi in LTO da circolari pubbliche, oggi/prossimi.
    exclude_urls: circolari già mostrate come occupazione progetto
    oggi/domani, da non ripetere."""
    try:
        items = circolari if circolari is not None \
            else fetch_circolari(limit=40)
    except requests.RequestException:
        return ["⚠️ " + SITE_DOWN]
    today = now.date()
    found = []
    for c in items or []:
        if exclude_urls and c.url in exclude_urls:
            continue
        hay = c.titolo + " " + (c.testo or "")
        if not re.search(r"\blto\b", strip_accents(hay).lower()):
            if c.testo:
                continue
            # Titolo senza LTO e testo non letto: non scaricare tutto
            continue
        dates = sorted(d for d in extract_dates(hay, today)
                       if d >= today)
        if not dates:
            continue
        numero = None
        m = re.search(r"circ\.?\s*n\.?\s*(\d+)",
                      strip_accents(c.titolo), re.IGNORECASE)
        if m:
            numero = int(m.group(1))
        found.append((dates[0], c, numero))
    if not found:
        return []
    found.sort(key=lambda x: x[0])
    lines = ["Eventi/corsi in LTO da circolari pubbliche:"]
    for when, c, numero in found[:3]:
        circ = f" · Circ. n. {numero}" if numero else ""
        lines.append(f"• {_date_label(when)} · "
                     f"{esc(short_title(c.titolo, 80))}{circ} · "
                     + a_link(c.url, "link circolare"))
    return lines


def format_gym_room(name: str, text: str = "",
                    now: datetime | None = None,
                    schedule=None, pdf_url: str = "",
                    circolari=None) -> str:
    """Chi c'è in Palestra 1/2, Sp.Baskin, Palestra Fit, Laboratorio
    LTO adesso (+ ora successiva), o a ora/giorno chiesti. Per LTO
    anche eventi/corsi da circolari pubbliche oggi/prossimi; se LTO
    non risulta occupato in orario pubblico lo dice (format_dove_aula
    su giorni vuoti) e dà la prossima occupazione se presente."""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    q = parse_slot_query(text, now)
    out = format_dove_aula(name, q=q, now=now, schedule=schedule,
                           pdf_url=pdf_url, circolari=circolari)
    if "lto" in strip_accents(name).lower():
        sched, _pdf = _resolve(schedule, pdf_url)
        if sched:
            _name, days = _room_days(sched, name)
            if not any(days):
                out += ("\nLaboratorio LTO non risulta occupato "
                        "nell'orario pubblico.")
        proj = _project_occupations_for_dates(
            {now.date(), now.date() + timedelta(days=1)},
            circolari=circolari)
        exclude = {p["url"] for p in proj["occupations"]
                   if _project_room_matches(p, name)}
        lines = _lto_circolari_lines(now, circolari=circolari,
                                     exclude_urls=exclude)
        if lines:
            out += "\n" + "\n".join(lines)
    return out



_OFFSET_WORDS = {"un": 1, "una": 1, "uno": 1, "due": 2, "tre": 3,
                 "quattro": 4, "cinque": 5, "sei": 6}


def parse_time_offset_hours(text: str) -> int:
    """'tra un'ora' -> 1, 'tra 2 ore' -> 2, altrimenti 0."""
    low = strip_accents(text or "").lower()
    m = re.search(r"\btra\s+(\d+|un|una|uno|due|tre|quattro|cinque|"
                  r"sei)\s*(?:ora|ore|h)\b", low)
    if not m:
        m = re.search(r"\btra\s+un'?ora\b", low)
        return 1 if m else 0
    token = m.group(1)
    return int(token) if token.isdigit() else _OFFSET_WORDS.get(token, 0)


def is_class_exit_question(text: str) -> bool:
    low = strip_accents(text or "").lower()
    return bool(re.search(
        r"a che ora esce|quando esce|ora di uscita|ultima ora", low))


def format_class_exit(classe: str, text: str = "",
                      now: datetime | None = None,
                      schedule=None, pdf_url: str = "") -> str:
    """'a che ora esce la 4MB oggi?' -> ultima lezione, aula, docente."""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not schedule:
        return SITE_DOWN
    entry, matches = find_class_entry(schedule, classe)
    if entry is None:
        if matches:
            opts = " ".join(b_class(schedule[m]["display"])
                            for m in matches)
            return f"Quale classe? {opts}"
        return class_not_found_text(classe, schedule)
    low = strip_accents(text or "").lower()
    offset, day_label = _parse_day_offset(low, now)
    target = (now + timedelta(days=offset)).date()
    serale = bool(entry.get("serale"))
    lines = []
    banner = suspension_banner(target, day_label, serale=serale)
    if banner:
        lines.append(banner)
        nxt = next_lesson_date(target + timedelta(days=1)
                               if target == now.date() else target,
                               serale=serale)
        if nxt is None:
            return banner
        target = nxt
        day_label = _date_label(target)
        lines.append("Prossimo giorno di lezione:")
    if target.weekday() == 6:
        target += timedelta(days=1)
        day_label = "lunedì"
    lessons = entry["days"][target.weekday()] \
        if target.weekday() <= 5 else []
    if not lessons:
        lines.append(f"🎒 {b_class(entry['display'])} {esc(day_label)}: "
                     f"nessuna lezione in orario.")
        return "\n".join(lines)
    last = max(lessons, key=lambda l: (l.end_min, l.start_min))
    end_txt = f"{last.end_min // 60}:{last.end_min % 60:02d}"
    lines.append(f"🎒 {b_class(entry['display'])} esce "
                 f"{esc(day_label)} alle {end_txt}.")
    lines.append("Ultima ora: " + lesson_line(last))
    return "\n".join(lines)


# Dati pubblici dal sito della scuola.
SCHOOL_PHONE = "035 319388"
SCHOOL_ADDRESS = "Via Mauro Gavazzeni 29, 24125 Bergamo"


def is_contact_question(text: str) -> str:
    """'telefono scuola' -> 'telefono', 'indirizzo scuola' ->
    'indirizzo', altrimenti ''."""
    low = strip_accents(text or "").lower()
    if re.search(r"\btelefono\b|\bcentralino\b|\bnumero\b.*\bscuola\b",
                 low):
        return "telefono"
    if re.search(r"\bindirizzo\b|\bdove si trova la scuola\b|"
                 r"\bvia della scuola\b", low):
        return "indirizzo"
    return ""


def format_contact(kind: str) -> str:
    if kind == "telefono":
        return (f"☎️ Centralino scuola: {SCHOOL_PHONE}\n"
                + a_link(BASE, "www.itispaleocapa.edu.it"))
    return (f"📍 ITIS P. Paleocapa: {SCHOOL_ADDRESS}\n"
            + a_link(BASE, "www.itispaleocapa.edu.it"))




# ---------- Campanella / che ora è a scuola ----------
def _current_lesson_slot(now: datetime):
    """(slot, serale, start_min, end_min) dell'ora in corso, o None.
    Diurno 1ª-6ª 8:00-14:00; serale 17:05-22:35 (Lun-Ven)."""
    minutes = now.hour * 60 + now.minute
    if now.weekday() <= 5 and 8 * 60 <= minutes < 14 * 60:
        slot = minutes // 60 - 8
        return slot, False, (8 + slot) * 60, (9 + slot) * 60
    if now.weekday() <= 4:
        for slot in range(6):
            start_min, end_min, _s, _e = _slot_range(slot, True)
            if start_min <= minutes < end_min:
                return slot, True, start_min, end_min
    return None


def is_bell_question(text: str) -> bool:
    low = strip_accents(text or "").lower()
    return "campanella" in low


def is_school_time_question(text: str) -> bool:
    low = strip_accents(text or "").lower()
    return bool(re.search(
        r"che ora e a scuola|che ora e'? a scuola|"
        r"che ora di lezione|in che ora siamo|"
        r"che ora e adesso a scuola", low))


def format_bell(now: datetime | None = None) -> str:
    """'Quando suona la campanella?' -> fine ora in corso + minuti."""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    banner = suspension_banner(now.date(), "oggi")
    if banner:
        return "🔔 " + banner
    cur = _current_lesson_slot(now)
    if cur is None:
        if now.weekday() == 6:
            return "🔔 Domenica: niente lezioni, niente campanella."
        return ("🔔 Fuori orario di lezione: la campanella suona "
                "alle 8:00–14:00 (serale 17:05–22:35).")
    slot, serale, _start_min, end_min = cur
    end_txt = f"{end_min // 60}:{end_min % 60:02d}"
    remaining = end_min - (now.hour * 60 + now.minute)
    label = f"{slot + 1}ª ora" + (" serale" if serale else "")
    return (f"🔔 Campanella alle {end_txt} "
            f"(fine {label}, mancano {remaining} min).")


def format_school_time(now: datetime | None = None) -> str:
    """'Che ora è a scuola?' -> ora Europe/Rome + ora di lezione."""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    head = f"🕐 A scuola sono le {now:%H:%M}"
    banner = suspension_banner(now.date(), "oggi")
    if banner:
        return head + ".\n" + banner
    cur = _current_lesson_slot(now)
    if cur is None:
        if now.weekday() == 6:
            return head + ": domenica, niente lezioni."
        return (head + ": fuori orario di lezione "
                "(diurno 8:00–14:00, serale 17:05–22:35).")
    slot, serale, start_min, end_min = cur
    start_txt = f"{start_min // 60}:{start_min % 60:02d}"
    end_txt = f"{end_min // 60}:{end_min % 60:02d}"
    label = f"{slot + 1}ª ora" + (" serale" if serale else "")
    return f"{head}: {label} ({start_txt}–{end_txt})."



# ---------- Email e telefoni pubblici degli uffici ----------
# Solo indirizzi/numeri verificati sul sito pubblico il 25/12/2026:
# pagina Contatti (centralino, mail istituzionale, PEC, collaboratori
# del Dirigente), organigramma PaleoGramma 2026/27 (dirigente, DSGA,
# ufficio tecnico, affari generali/segreteria dirigenza, staff) e
# documenti pubblici sul sito (didattica@). personale@ e segreteria@
# NON risultano pubblicati sul sito pubblico attuale: non vengono
# inventati, il bot lo dice e dà mail istituzionale/centralino.
# Telefoni: sul sito pubblico c'è solo il centralino, nessun interno
# ufficio pubblicato.
CONTACTS_URL = BASE + "/contatti/"
OFFICE_CONTACTS = [
    {"label": "Ufficio personale", "alone": True, "email": "",
     "aliases": ("ufficio personale", "personale")},
    {"label": "Ufficio didattica", "alone": True,
     "email": "didattica@itispaleocapa.it",
     "aliases": ("ufficio didattica", "didattica")},
    {"label": "Affari generali", "alone": True,
     "email": "affarigenerali@itispaleocapa.it",
     "aliases": ("affari generali",)},
    {"label": "DSGA", "alone": True, "email": "dsga@itispaleocapa.it",
     "aliases": ("dsga", "dirigente amministrativo")},
    {"label": "Ufficio tecnico", "alone": True,
     "email": "ufficiotecnico@itispaleocapa.it",
     "aliases": ("ufficio tecnico", "tecnico")},
    {"label": "Dirigente scolastico", "alone": True,
     "email": "dirigente@itispaleocapa.it",
     "aliases": ("dirigente scolastico", "dirigente", "preside",
                 "presidenza")},
    {"label": "Segreteria dirigenza", "alone": True,
     "email": "segreteriadirigenza@itispaleocapa.it",
     "note": "comunicazioni con il Dirigente, appuntamenti",
     "aliases": ("segreteria dirigenza",)},
    {"label": "Staff didattica (area didattica)", "alone": True,
     "email": "staff.didattica@itispaleocapa.it",
     "aliases": ("staff didattica", "area didattica")},
    {"label": "Staff organizzazione (area organizzazione)", "alone": True,
     "email": "staff.organizzazione@itispaleocapa.it",
     "aliases": ("staff organizzazione", "area organizzazione",
                 "ufficio organizzazione", "organizzazione")},
    {"label": "Inclusione", "email": "inclusione@itispaleocapa.it",
     "aliases": ("inclusione",)},
    {"label": "Didattica serale / corso serale", "alone": True,
     "email": "didatticaserale@itispaleocapa.it",
     "aliases": ("didattica serale", "corso serale", "serale")},
    {"label": "RSPP / sicurezza", "alone": True, "email": "rspp@itispaleocapa.it",
     "aliases": ("rspp", "sicurezza")},
    {"label": "Segreteria", "email": "bgtf010003@istruzione.it",
     "note": "mail istituzionale",
     "aliases": ("segreteria",)},
    {"label": "Scuola (mail istituzionale)",
     "email": "bgtf010003@istruzione.it",
     "aliases": ("scuola", "istituto", "istituzionale")},
    {"label": "PEC scuola", "alone": True,
     "email": "bgtf010003@pec.istruzione.it",
     "aliases": ("pec",)},
]


def _find_office(text: str):
    low = strip_accents(text or "").lower()
    best = None
    for office in OFFICE_CONTACTS:
        for alias in office["aliases"]:
            if re.search(rf"\b{re.escape(alias)}\b", low):
                if best is None or len(alias) > best[0]:
                    best = (len(alias), office)
    return best[1] if best else None


def office_contact_kind(text: str) -> str:
    """'email_list' | 'phone_list' | 'email' | 'phone' | 'unknown'
    | '' per domande su email/telefoni degli uffici.

    Qualsiasi richiesta con "ufficio ..." è una richiesta su un
    ufficio e va gestita qui, PRIMA del riconoscimento docente:
    "Ufficio contabilità" da solo non è un cognome (bug visto live
    il 25/12/2026: rispondeva "Docente Ufficio contabilità non
    trovato... Codice atteso UFFI")."""
    low = strip_accents(text or "").lower().strip(" ?!.")
    if re.search(r"(email|mail|indirizz\w*).{0,20}\buffici\b|"
                 r"\buffici\b.{0,20}(email|mail)", low) \
            or low in ("email uffici", "mail uffici",
                       "indirizzi email", "email degli uffici",
                       "uffici", "elenco uffici"):
        return "email_list"
    if re.search(r"(numeri|telefoni).{0,20}(telefono|\buffici\b)|"
                 r"telefoni uffici|numeri di telefono", low):
        return "phone_list"
    if re.search(r"\bindirizzo\s+(della\s+)?scuola\b", low):
        return ""
    # Orari di apertura: li gestisce la funzione segreteria.
    if "orari uffici" in low or "ufficio aperto" in low:
        return ""
    office = _find_office(text)
    wants_phone = bool(re.search(r"\btelefono\b|\bnumero\b|"
                                 r"\bchiamare\b", low))
    wants_email = bool(re.search(r"\bemail\b|\bmail\b|"
                                 r"\bindirizzo\b|@", low))
    has_ufficio = bool(re.search(r"\buffic(?:io|i)\b", low))
    if office is not None:
        # "ufficio personale" da solo -> email dell'ufficio;
        # "segreteria" da sola resta gli orari (altra funzione).
        if wants_phone:
            return "phone"
        if wants_email or office.get("alone") or has_ufficio:
            return "email"
        return ""
    if has_ufficio:
        # Ufficio non tra quelli pubblici verificati (contabilità,
        # acquisti, cassa...), con o senza email/telefono davanti.
        return "unknown"
    return ""


def _public_offices_line() -> str:
    labels = [office["label"] for office in OFFICE_CONTACTS
              if office["email"]
              and not office["label"].startswith("Scuola")]
    return "Uffici pubblici disponibili: " + " · ".join(labels)


def _unknown_office_label(text: str) -> str:
    """'email ufficio contabilità' -> 'Ufficio contabilità'."""
    tokens = re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ']+", text or "")
    stop = {"email", "mail", "telefono", "numero", "numeri",
            "indirizzo", "orari", "orario", "aperto", "aperta",
            "per", "del", "della", "dello", "dei", "delle", "il",
            "la", "lo", "le", "che", "quale", "qual", "dove",
            "quando", "chiamare", "contattare", "contatto"}
    for idx, token in enumerate(tokens):
        if strip_accents(token).lower() in ("ufficio", "uffici"):
            words = []
            for word in tokens[idx + 1:idx + 5]:
                if strip_accents(word).lower() in stop:
                    break
                words.append(word.lower())
            if words:
                return "Ufficio " + " ".join(words)
            return "Questo ufficio"
    return "Questo ufficio"


def format_office_contact(text: str) -> str:
    """Email/telefono pubblico di un ufficio, o elenco breve."""
    kind = office_contact_kind(text)
    if kind == "email_list":
        lines = ["📧 <b>Email uffici</b> (pubbliche, dal sito)"]
        for office in OFFICE_CONTACTS:
            if office["email"]:
                lines.append(f"• {esc(office['label'])}: "
                             f"{esc(office['email'])}")
            else:
                lines.append(f"• {esc(office['label'])}: nessuna "
                             "mail pubblica verificata sul sito")
        lines.append(a_link(CONTACTS_URL, "Pagina Contatti"))
        return "\n".join(lines)
    if kind == "phone_list":
        return ("☎️ <b>Telefoni pubblici</b>\n"
                f"• Centralino scuola: {SCHOOL_PHONE}\n"
                "Sul sito pubblico non sono pubblicati numeri "
                "diretti/interni degli uffici: chiama il centralino "
                "e chiedi dell'ufficio.\n"
                + a_link(CONTACTS_URL, "Pagina Contatti"))
    office = _find_office(text)
    if kind == "phone" and office is not None:
        if office["label"].startswith(("Scuola", "Segreteria")):
            return (f"☎️ Centralino scuola: {SCHOOL_PHONE}\n"
                    + a_link(CONTACTS_URL, "Pagina Contatti"))
        lines = [f"☎️ {esc(office['label'])}: nessun numero diretto "
                 "pubblico sul sito.",
                 f"Centralino scuola: {SCHOOL_PHONE} "
                 "(chiedi dell'ufficio)."]
        if not office["email"]:
            lines.append("Mail istituzionale: "
                         "bgtf010003@istruzione.it")
            lines.append(_public_offices_line())
        return "\n".join(lines)
    if kind == "unknown" or office is None:
        # Mai parlare di docente/codice: è un ufficio, solo non è
        # tra quelli con mail/telefono pubblici verificati.
        return (f"🏢 <b>{esc(_unknown_office_label(text))}</b>: "
                "non c'è una mail né un telefono pubblico "
                "verificato per questo ufficio sul sito della "
                "scuola.\n"
                "Mail istituzionale: bgtf010003@istruzione.it · "
                f"centralino {SCHOOL_PHONE}\n"
                + _public_offices_line() + "\n"
                "Scrivi <b>email uffici</b> per gli indirizzi.")
    if not office["email"]:
        return (f"📧 {esc(office['label'])}: nessuna mail pubblica "
                "verificata sul sito della scuola, non la invento.\n"
                "Mail istituzionale: bgtf010003@istruzione.it · "
                f"centralino {SCHOOL_PHONE}\n"
                + _public_offices_line())
    note = f" ({esc(office['note'])})" if office.get("note") else ""
    return (f"📧 {esc(office['label'])}: {esc(office['email'])}{note}\n"
            f"☎️ Centralino: {SCHOOL_PHONE}")



# ---------- Modulistica ----------
# Verificato sul sito pubblico 25/12/2026: "Modulistica per le
# Famiglie" è pubblica; "Modulistica per il Personale" senza login
# risponde "Pagina non trovata o riservata al personale" (moduli
# personale dopo autenticazione, es. circ. 153 modello 029). Il bot
# manda solo i link: nessun modulo riservato scaricato/inviato.
MODULISTICA_FAMIGLIE_URL = (BASE + "/tipologia-documento/"
                            "modulistica-famiglie/")
MODULISTICA_PERSONALE_URL = (BASE + "/tipologia-documento/"
                             "modulistica-personale/")


def is_modulistica_question(text: str) -> bool:
    low = strip_accents(text or "").lower()
    return bool(re.search(r"\bmodulistica\b|\bmoduli\b|"
                          r"\bmodulo\b", low))


def format_modulistica(text: str = "") -> str:
    low = strip_accents(text or "").lower()
    lines = ["🗂️ <b>Modulistica</b>",
             "• Famiglie (pubblica): "
             + a_link(MODULISTICA_FAMIGLIE_URL,
                      "Modulistica per le Famiglie"),
             "• Personale: è in area riservata, accedi sul sito "
             "con la tua mail scolastica: "
             + a_link(MODULISTICA_PERSONALE_URL,
                      "Modulistica per il Personale")]
    if "personale" in low:
        lines.append("La modulistica per il personale non è "
                     "pubblica: serve l'accesso con la mail "
                     "scolastica.")
    return "\n".join(lines)



# ---------- Materia da sola ----------
# "Matematica" da sola non è un cognome docente (bug visto live il
# 25/12/2026: "Docente Matematica non trovato... Codice atteso
# MATE"). Francesca ha chiesto entrambe le cose: elenco di tutti i
# docenti di quella materia (codice, cognome solo se pubblico, e
# classi) + sotto il suggerimento per gli orari di una classe.
# Es. suo: "Se scrivo religione tutti i docenti e codici".
# Gli errori di battitura evidenti ("matematca") vengono
# corretti da typo_correction con "Forse intendevi...?".
SUBJECTS_ALONE = set(SUBJECT_ALIASES)


def subject_alone_query(text: str) -> str:
    """Materia chiesta da sola ("religione", "docenti di matematica",
    "chi insegna italiano?"), normalizzata, else ''."""
    low = _norm_subject(text)
    low = re.sub(r"^(la|il|lo|le|materia)\s+", "", low)
    m = re.match(r"^(?:elenco\s+)?(?:docenti|professori|prof|"
                 r"insegnanti)(?:\s+di|\s+del|\s+della)?\s+(.+)$", low)
    if m:
        low = m.group(1).strip()
    else:
        m = re.match(r"^chi\s+insegna\s+(.+)$", low)
        if m:
            low = m.group(1).strip()
    return low if low in SUBJECT_ALIASES else ""


def _class_sort_key(classe: str):
    m = re.match(r"(\d+)(.*)", classe or "")
    return (int(m.group(1)), m.group(2)) if m else (99, classe or "")


def format_subject_teachers(text: str, schedule=None, pdf_url: str = "",
                            surnames=None) -> str:
    """Materia da sola -> tutti i docenti di quella materia
    dall'orario pubblico classi (codice; cognome solo se pubblico/
    verificato, mai inventato; classi in cui la insegna) + sotto:
    "Se vuoi gli orari di una classe, scrivi: quando fa [materia]
    la 4MB?". Materia assente dall'orario pubblico: detto breve."""
    query = subject_alone_query(text)
    if not query:
        return ""
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not schedule:
        return SITE_DOWN
    display = {"irc": "Religione (IRC)",
               "insegnamento religione cattolica": "Religione (IRC)",
               "religione cattolica": "Religione",
               "lingua italiana": "Italiano",
               "lingua inglese": "Inglese"}.get(
                   query, query[:1].upper() + query[1:])
    suggestion = {"irc": "religione",
                  "insegnamento religione cattolica": "religione",
                  "religione cattolica": "religione",
                  "lingua italiana": "italiano",
                  "lingua inglese": "inglese"}.get(query, query)
    teachers: dict[str, set[str]] = {}
    no_teacher: dict[str, set[str]] = {}
    matched = False
    for entry in schedule.values():
        classe = entry.get("display", "")
        for lessons in entry.get("days", []):
            for lesson in lessons:
                if not _subject_matches(lesson.subject, query):
                    continue
                matched = True
                if lesson.teachers:
                    for code in lesson.teachers:
                        teachers.setdefault(code.upper(), set()).add(classe)
                else:
                    no_teacher.setdefault(lesson.subject, set()).add(classe)
    if not matched:
        return (f"📚 <b>{esc(display)}</b>: materia non risulta "
                "nell'orario pubblico.\n"
                "Scrivi comandi o aiuto per leggere i comandi.")
    # Cognome solo se pubblico/verificato: mappa cognome->codici
    # dall'Orario Aule pubblico (se leggibile) + confermati.
    smap = surnames
    if smap is None:
        try:
            smap = get_surname_map(schedule)
        except Exception:
            smap = {}
    names_by_code: dict[str, set[str]] = {}
    for surname, codes in (smap or {}).items():
        for code in codes:
            names_by_code.setdefault(code.upper(), set()).add(surname)
    for surname, code in TEACHER_SURNAMES.items():
        names_by_code.setdefault(code.upper(), set()).add(surname)

    def label(code: str) -> str:
        names = sorted(names_by_code.get(code, set()))
        return f"{names[0].title()} ({code})" if len(names) == 1 else code

    lines = []
    if teachers:
        lines.append(f"📚 <b>Docenti di {esc(display)}</b> "
                     f"({len(teachers)}):")
        for code in sorted(teachers, key=lambda c: label(c).lower()):
            classes = " ".join(
                b_class(c) for c in sorted(teachers[code],
                                           key=_class_sort_key))
            lines.append(f"• {i_teacher(label(code))} — {classes}")
    else:
        lines.append(f"📚 <b>Docenti di {esc(display)}</b>: nessun "
                     "docente indicato nell'orario pubblico.")
    for subject in sorted(no_teacher):
        classes = " ".join(
            b_class(c) for c in sorted(no_teacher[subject],
                                       key=_class_sort_key))
        lines.append(f"Docente non indicato nell'orario pubblico "
                     f"per {esc(subject)}: {classes}")
    lines.append("Se vuoi gli orari di una classe, scrivi: "
                 f"<b>quando fa {esc(suggestion)} la 4MB?</b>")
    return "\n".join(lines)

HELP = 'Ciao, sono <b>PaleocapaBot</b> 👋\nScrivimi normalmente, non capisco solo i comandi 😊\n\n🎒 <b><i>4MB</i></b> → ti dico dove si trova la classe in quel momento e con chi\n👩\u200d🏫 Cognome docente → ti dico dove si trova il docente in quel momento e con chi\n🏫 aule libere 1 piano sede → ti dico quali aule sono libere in quel momento in quel piano\n\nCodice docente: prime 4 lettere del cognome. Omonimi: 3 lettere + iniziale nome.\nScrivi /aiuto per tutti gli esempi 📖\n\n<i>Bot non ufficiale, utilizza solo dati pubblici del sito scolastico - www.itispaleocapa.edu.it</i>\n© <b><i><u>Francesca Farese</u></i></b>'


AIUTO = (
    "📖 <b>Aiuto PaleocapaBot</b>\n"
    "Scrivimi normalmente, non capisco solo i comandi 😊\n\n"
    "<b>4MB</b> → <i>dove sta la classe adesso + ora successiva</i>\n"
    "<b>5MB 2 ora mercoledì</b> → <i>dove va a quell'ora</i>\n"
    "<b>oggi 4MB</b> → <i>giornata intera</i>\n"
    "<b>orario 4MB</b> → <i>foto orario classe</i>\n"
    "<b>Luzzana</b> → <i>dove sta la docente adesso + ora successiva</i>\n"
    "<b>Luzzana 1 ora lunedì</b> → <i>dove va a quell'ora</i>\n"
    "<b>orario Luzzana</b> → <i>foto orario docente</i>\n"
    "Codice docente: prime 4 lettere del cognome, <b>Luzzana</b> → LUZZ. Omonimi: 3 lettere + iniziale nome.\n"
    "<b>aula M3-3</b> → <i>chi c'è dentro, anche progetti pubblici</i>\n"
    "<b>aule libere 1 piano sede</b> → <i>aule libere adesso, occupate da progetti pubblici escluse</i>\n"
    "<b>aule libere adesso</b> → <i>tutte le aule libere adesso</i>\n"
    "<b>palestra 1</b> → <i>chi c'è adesso + ora successiva, anche progetti</i>\n"
    "<b>baskin</b> → <i>chi c'è adesso + ora successiva</i>\n"
    "<b>LTO</b> → <i>chi c'è in laboratorio LTO adesso + ora successiva, anche progetti</i>\n"
    "<b>dove sta la 4MB tra un'ora?</b> → <i>dove sarà tra un'ora</i>\n"
    "<b>a che ora esce la 4MB oggi?</b> → <i>ultima ora, aula e docente</i>\n"
    "<b>chi esce prima oggi?</b> → <i>classe che finisce per prima</i>\n"
    "<b>3IAS</b> → <i>corso serale, dove sta adesso</i>\n"
    "<b>c'è scuola oggi?</b> → <i>se ci sono lezioni o sospensione</i>\n"
    "<b>quando riprendono le lezioni?</b> → <i>data di ripresa</i>\n"
    "<b>quando ha lezione la 4MB con Luzzana?</b> → <i>giorni e ore insieme</i>\n"
    "<b>che classi ha Luzzana?</b> → <i>classi della docente</i>\n"
    "<b>matematica</b> → <i>tutti i docenti e codici di matematica + classi</i>\n"
    "<b>religione</b> → <i>tutti i docenti e codici di religione + classi</i>\n"
    "<b>quando fa matematica la 4MB?</b> → <i>giorni e ore di matematica della classe</i>\n"
    "<b>cosa c'è oggi a scuola?</b> → <i>uscite, progetti ed eventi di oggi</i>\n"
    "<b>cosa c'è al Museo oggi?</b> → <i>eventi Museo T.I.M.E. con PDF circolare</i>\n"
    "<b>open day</b> → <i>prossimo Open Day o ultimo passato, con PDF</i>\n"
    "<b>espericiclo</b> → <i>prossimo evento EspeRiciclo o ultimo passato, con PDF</i>\n"
    "<b>corsi di recupero</b> → <i>prossimo corso o ultimo passato, con PDF</i>\n"
    "<b>cdc</b> → <i>prossimo consiglio di classe o ultimo passato</i>\n"
    "<b>cdc 4MB</b> → <i>prossimo consiglio della 4MB o ultimo passato</i>\n"
    "<b>consiglio di istituto</b> → <i>prossimo consiglio o ultimo passato</i>\n"
    "<b>collegio docenti</b> → <i>prossimo collegio o ultimo passato</i>\n"
    "<b>ricevimento genitori</b> → <i>prossimi colloqui o ultimi passati</i>\n"
    "<b>assemblea sindacale</b> → <i>prossima assemblea o ultima passata</i>\n"
    "<b>scioperi</b> → <i>prossimo sciopero scuola o ultimo passato</i>\n"
    "<b>ufficio personale</b> → <i>email dell'ufficio personale</i>\n"
    "<b>email uffici</b> → <i>elenco email pubbliche degli uffici</i>\n"
    "<b>numeri telefono</b> → <i>numeri pubblici della scuola</i>\n"
    "<b>segreteria</b> → <i>orari di apertura di oggi</i>\n"
    "<b>ultima circolare</b> → <i>PDF dell'ultima circolare</i>\n"
    "<b>circolare 345</b> → <i>PDF della circolare 345</i>\n"
    "<b>ultime circolari</b> → <i>elenco circolari recenti</i>\n"
    "<b>gite</b> → <i>uscite e gite in programma</i>\n"
    "<b>che progetti ci sono oggi?</b> → <i>progetti di oggi</i>\n"
    "<b>telefono scuola</b> → <i>numero centralino</i>\n"
    "<b>indirizzo scuola</b> → <i>indirizzo istituto</i>\n"
    "<b>quando suona la campanella?</b> → <i>fine ora in corso e minuti mancanti</i>\n"
    "<b>che ora è a scuola?</b> → <i>ora attuale e ora di lezione</i>\n"
    "<b>modulistica</b> → <i>moduli famiglie e personale</i>\n"
    "<b>comandi</b> → <i>elenco di tutti i comandi</i>\n"
    "<b>aiuto</b> → <i>elenco di tutti i comandi</i>\n"
    "<b>segnalazione + messaggio</b> → <i>segnala un errore o un problema a Francesca</i>\n"
    "\n<i>Bot non ufficiale, utilizza solo dati pubblici del sito scolastico - www.itispaleocapa.edu.it</i>\n"
    "© <b><i><u>Francesca Farese</u></i></b>")

CLARIFY = ('Non ho capito, scrivi comandi o aiuto per leggere i '
           'comandi.\nEs. <b>4MB</b> · <b>Luzzana</b> · '
           '<b>aule libere 1 piano sede</b> · <b>open day</b>')


def _is_removed_lab_question(text: str) -> bool:
    """Laboratori rimossi su richiesta di Francesca: nessuna aula
    associata, risposta generica non capito (mai inventare aula,
    mai trattarli come cognome docente). Le segnalazioni non sono
    toccate: il loro testo resta libero."""
    low = strip_accents(text or "").lower().strip()
    if low.startswith("segnalazione") or low.startswith("/segnalazione"):
        return False
    return bool(re.search(r"\b(ge[wv]iss|barcella|bacella)\b", low))

# ---------- Errori di battitura evidenti ----------
# Francesca: correzione per tutto ("Si per tutto"). Se un comando/
# materia/tema noto è scritto con un typo evidente (matematca,
# consiglio di classee, espericilco, segretria, circolrai...), il
# bot dice "Forse intendevi [corretto]?" e dà comunque la risposta
# giusta. Solo correzioni molto probabili (stessa iniziale,
# distanza 1, candidato unico); mai indovinare cognomi/classi:
# per quelli si suggerisce senza rispondere come se fossero giusti
# (vedi class_not_found_text e resolve_teacher).
_TYPO_KNOWN_WORDS = {
    "consiglio", "consigli", "classe", "classi", "istituto",
    "collegio", "collegi", "docenti", "docente", "assemblea",
    "assemblee", "sindacale", "sindacali", "ricevimento",
    "ricevimenti", "genitori", "colloquio", "colloqui", "recupero",
    "recuperi", "corso", "corsi", "espericiclo", "espericicli",
    "segreteria", "circolare", "circolari", "modulistica", "moduli",
    "comandi", "aiuto", "segnalazione", "aule", "aula", "libere",
    "libera", "palestra", "baskin", "museo", "progetti", "progetto",
    "gite", "gita", "telefono", "indirizzo", "campanella", "email",
    "uffici", "ufficio", "personale", "didattica", "tecnico",
    "generali", "affari", "orario", "sciopero", "scioperi",
    "laboratorio", "ultima", "ultime", "numeri", "scuola",
    "lezione", "lezioni", "materia", "materie",
}
_TYPO_COMMON_WORDS = {
    "quando", "dove", "sta", "stanno", "oggi", "domani",
    "dopodomani", "adesso", "cosa", "come", "che", "chi", "per",
    "con", "della", "delle", "degli", "alla", "alle", "ora", "ore",
    "giorno", "prossima", "prossimo", "elenco", "insegnanti",
    "piano", "sede", "informatica", "meccanica", "elettrotecnica",
    "tessile", "esce", "uscita", "uscite", "tra", "una", "uno",
    "due", "tre", "quattro", "cinque", "sei", "prima", "seconda",
    "terza", "quarta", "quinta", "sesta", "lunedi", "martedi",
    "mercoledi", "giovedi", "venerdi", "sabato", "domenica",
    "gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno",
    "luglio", "agosto", "settembre", "ottobre", "novembre",
    "dicembre", "serale", "libero", "liberi", "aperto", "aperta",
    "chiuso", "chiusa", "insegna", "ha", "fa", "quali", "quale",
    "altri", "altre", "altro", "evento", "eventi",
}


def _typo_vocabulary() -> set[str]:
    words = set(_TYPO_KNOWN_WORDS)
    for alias in SUBJECT_ALIASES:
        words.update(alias.split())
    return {w for w in words if len(w) >= 5}


def _is_recognized_command(text: str) -> bool:
    low = strip_accents(text or "").lower()
    return bool(
        topic_event_key(text) or subject_alone_query(text)
        or is_segreteria_question(text) or is_museo_question(text)
        or office_contact_kind(text) or is_modulistica_question(text)
        or is_timetable_search(text)
        or low.strip(" ?!") in ("comandi", "aiuto", "help")
        or "circolar" in low or "aule liber" in low
        or "palestra" in low or "baskin" in low or "progett" in low
        or "gita" in low or "gite" in low or "campanella" in low
        or "telefono" in low or "indirizzo" in low
        or low.startswith("segnalazione")
        or ("orario" in low and find_class_like_token(text))
        or re.search(r"\blto\b", low))


def typo_correction(text: str):
    """(testo corretto, frase da mostrare) per typo evidenti di
    comandi/materie/temi noti, else None. Mai cognomi/classi."""
    raw = (text or "").strip()
    if not raw or raw.startswith("/"):
        return None
    if strip_accents(raw).lower().startswith("segnalazione"):
        return None  # testo della segnalazione: mai toccarlo
    vocab = _typo_vocabulary()
    corrected = raw
    changed = False
    # Sostituisci dalla fine per non spostare gli indici
    for m in reversed(list(re.finditer(r"[A-Za-zÀ-ÖØ-öø-ÿ']+", raw))):
        token = strip_accents(m.group(0)).lower().strip("'")
        if len(token) < 5 or token in vocab \
                or token in _TYPO_COMMON_WORDS:
            continue
        close = _close_unique(token, vocab)
        if not close:
            continue
        corrected = (corrected[:m.start()] + close
                     + corrected[m.end():])
        changed = True
    if not changed or corrected == raw:
        return None
    if not _is_recognized_command(corrected):
        return None
    display = corrected.strip(" ?!")
    return corrected, display

# ---------- Statistiche d'uso (solo amministratrice) ----------
# Contatori aggregati e privacy-safe: nessun contenuto delle domande,
# nessun elenco nominativo di chi ha cercato cosa. Degli utenti si salva
# solo un hash dell'ID Telegram, per contare gli utenti unici.
# L'ID di Francesca non e' una credenziale; si puo' cambiare senza
# toccare il codice impostando su Railway la variabile
# ADMIN_TELEGRAM_ID (se impostata e valida, ha precedenza sul default).
DEFAULT_ADMIN_TELEGRAM_ID = 785036726
STATS_CATEGORIES = ("classe", "docente", "aule libere", "orario foto",
                    "progetti", "circolari", "gite", "altro/non capito")
_STATS: dict | None = None
_STATS_LOCK = threading.Lock()
_STATS_FILE_OVERRIDE: str | None = None


def admin_telegram_id() -> int:
    raw = os.environ.get("ADMIN_TELEGRAM_ID", "").strip()
    if raw:
        try:
            return int(raw)
        except ValueError:
            pass  # variabile non valida: si torna al default
    return DEFAULT_ADMIN_TELEGRAM_ID


def is_admin(user_id) -> bool:
    try:
        return user_id is not None and int(user_id) == admin_telegram_id()
    except (TypeError, ValueError):
        return False


# ---------- Segnalazioni (solo all'amministratrice) ----------
# "segnalazione <testo>" o "/segnalazione <testo>": il bot inoltra il
# messaggio SOLO a Francesca (admin_telegram_id) con nome/username del
# mittente, e conferma all'utente. Anti-spam base in memoria: massimo
# 5 segnalazioni all'ora per utente (amministratrice esente).
SEGNALAZIONE_MAX_PER_HOUR = 5
_SEGNALAZIONI: dict = {}
_SEGNALAZIONI_LOCK = threading.Lock()
_SEGNALAZIONE_RE = re.compile(
    r"^/?segnalazion[ei](?:@\w+)?\b[\s:\-–—]*(.*)$",
    re.IGNORECASE | re.DOTALL)


def parse_segnalazione(text: str) -> str | None:
    """Testo della segnalazione ('' se manca), None se non è una
    segnalazione. Riconosce solo l'inizio messaggio, per non
    intercettare frasi normali che citano la parola."""
    m = _SEGNALAZIONE_RE.match((text or "").strip())
    return m.group(1).strip() if m else None


def _segnalazione_allowed(user_id, now: datetime) -> bool:
    if user_id is None or is_admin(user_id):
        return True
    cutoff = now - timedelta(hours=1)
    with _SEGNALAZIONI_LOCK:
        stamps = [t for t in _SEGNALAZIONI.get(user_id, [])
                  if t > cutoff]
        if len(stamps) >= SEGNALAZIONE_MAX_PER_HOUR:
            _SEGNALAZIONI[user_id] = stamps
            return False
        stamps.append(now)
        _SEGNALAZIONI[user_id] = stamps
        return True


def segnalazione_reply(text: str, user_id=None, user_name: str = "",
                       username: str = "",
                       now: datetime | None = None) -> Reply | None:
    """Reply per una segnalazione, o None se il messaggio non lo è.
    L'inoltro vero lo fa run_bot con reply.admin_message."""
    body = parse_segnalazione(text)
    if body is None:
        return None
    if not body:
        return Reply(text=(
            "📣 Per segnalare un errore o un problema a Francesca, "
            "scrivi <b>segnalazione</b> seguito dal messaggio.\n"
            "Es. segnalazione la <b><i>4MB</i></b> oggi era in "
            "<i><u>Aula M3-3</u></i>"))
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    if not _segnalazione_allowed(user_id, now):
        return Reply(text=(
            "Hai già inviato diverse segnalazioni nell'ultima ora: "
            "riprova più tardi, grazie."))
    sender = clean(user_name) or "Utente Telegram"
    if username:
        sender += f" (@{clean(username).lstrip('@')})"
    if user_id is not None:
        sender += f" · ID {user_id}"
    admin_text = ("📣 <b>Nuova segnalazione</b>\n"
                  f"Da: {esc(sender)}\n"
                  f"{esc(body[:1500])}")
    return Reply(text="Grazie, segnalazione inviata a Francesca.",
                 admin_message=admin_text)


def _reset_segnalazioni_for_test() -> None:
    with _SEGNALAZIONI_LOCK:
        _SEGNALAZIONI.clear()


def is_statistics_request(text: str) -> bool:
    raw = (text or "").strip()
    if not raw:
        return False
    cmd = raw.split()[0].lower().split("@")[0]
    if cmd == "/statistiche":
        return True
    return strip_accents(raw).lower().strip(" ?!") == "statistiche"


def _stats_file() -> str:
    if _STATS_FILE_OVERRIDE is not None:
        return _STATS_FILE_OVERRIDE
    raw = os.environ.get("STATS_FILE", "").strip()
    if raw.lower() in ("off", "none", "no"):
        return ""
    if raw:
        return raw
    return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "stats.json")


def _empty_stats() -> dict:
    return {"users": {}, "messages_total": 0, "messages_by_day": {},
            "categories": {c: 0 for c in STATS_CATEGORIES},
            "first_activity": None, "last_activity": None}


def _load_stats() -> dict:
    """Carica i contatori dal file JSON locale, se esiste. Qualsiasi
    problema (file assente/corrotto/non scrivibile) degrada a contatori
    in memoria: le statistiche non devono mai bloccare il bot."""
    global _STATS
    if _STATS is not None:
        return _STATS
    stats = _empty_stats()
    path = _stats_file()
    if path:
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                if isinstance(data.get("users"), dict):
                    stats["users"] = data["users"]
                if isinstance(data.get("messages_total"), int):
                    stats["messages_total"] = data["messages_total"]
                if isinstance(data.get("messages_by_day"), dict):
                    stats["messages_by_day"] = data["messages_by_day"]
                if isinstance(data.get("categories"), dict):
                    for cat in STATS_CATEGORIES:
                        value = data["categories"].get(cat)
                        if isinstance(value, int):
                            stats["categories"][cat] = value
                for key in ("first_activity", "last_activity"):
                    if isinstance(data.get(key), str):
                        stats[key] = data[key]
        except (OSError, ValueError):
            pass
    _STATS = stats
    return stats


def _save_stats() -> None:
    path = _stats_file()
    if not path or _STATS is None:
        return
    try:
        tmp = f"{path}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(_STATS, fh, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:
        pass  # es. filesystem di sola lettura: restano in memoria


def _user_hash(user_id) -> str:
    return hashlib.sha256(
        f"paleocapabot:{user_id}".encode("utf-8")).hexdigest()[:16]


def classify_request(text: str, reply_text: str = "",
                     is_photo: bool = False) -> str:
    """Categoria aggregata della richiesta, senza conservarne il testo."""
    if is_photo:
        return "orario foto"
    if reply_text.startswith("Non ho capito"):
        return "altro/non capito"
    raw = (text or "").strip()
    low = strip_accents(raw).lower()
    cmd = raw.split()[0].lower().split("@")[0] if raw.split() else ""
    if cmd in ("/start", "/aiuto", "/help") or low.strip(" ?!") in (
            "aiuto", "help", "comandi"):
        return "altro/non capito"
    if topic_event_key(raw):
        return "circolari"
    if "progett" in low:
        return "progetti"
    if cmd == "/circolari" or "circolar" in low:
        return "circolari"
    if "esce prima" in low or "escono prima" in low:
        return "altro/non capito"
    if "liber" in low and ("aul" in low or "stanz" in low or "lab" in low
                           or "palestr" in low or "baskin" in low):
        return "aule libere"
    if cmd in ("/gite", "/uscite") or any(
            k in low for k in ("gita", "gite", "uscita", "uscite",
                               "viaggio")):
        return "gite"
    if "orario" in low:
        day_tokens = [t for t in re.findall(r"[a-z]+", low)
                      if t in DAY_ALIASES
                      or t in ("oggi", "domani", "dopodomani")]
        if not day_tokens:
            return "orario foto"
    if find_class_in_text(raw):
        return "classe"
    if find_room_in_text(raw):
        return "altro/non capito"
    if office_contact_kind(raw) or subject_alone_query(raw):
        return "altro/non capito"
    if find_teacher_in_text(raw) or extract_slot_teacher(raw):
        return "docente"
    return "altro/non capito"


def record_usage(user_id, text: str, now: datetime | None = None,
                 reply_text: str = "", is_photo: bool = False):
    """Registra un messaggio nei contatori aggregati. Il comando
    /statistiche non viene conteggiato. Ritorna la categoria o None."""
    if user_id is None or is_statistics_request(text):
        return None
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    category = classify_request(text, reply_text=reply_text,
                                is_photo=is_photo)
    stamp = now.isoformat(timespec="seconds")
    day = now.date().isoformat()
    with _STATS_LOCK:
        stats = _load_stats()
        user = stats["users"].setdefault(
            _user_hash(user_id), {"first": stamp, "last": stamp})
        if stamp < user.get("first", stamp):
            user["first"] = stamp
        if stamp > user.get("last", stamp):
            user["last"] = stamp
        stats["messages_total"] += 1
        stats["messages_by_day"][day] = \
            stats["messages_by_day"].get(day, 0) + 1
        # Tiene solo gli ultimi ~90 giorni di conteggi giornalieri.
        cutoff = (now.date() - timedelta(days=90)).isoformat()
        stats["messages_by_day"] = {
            d: n for d, n in stats["messages_by_day"].items()
            if d >= cutoff}
        stats["categories"][category] = \
            stats["categories"].get(category, 0) + 1
        if not stats["first_activity"] or stamp < stats["first_activity"]:
            stats["first_activity"] = stamp
        if not stats["last_activity"] or stamp > stats["last_activity"]:
            stats["last_activity"] = stamp
        _save_stats()
    return category


def _fmt_activity(stamp) -> str:
    if not stamp:
        return "nessuna attività registrata"
    try:
        return datetime.fromisoformat(stamp).strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return str(stamp)


def format_statistics(now: datetime | None = None) -> str:
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    today = now.date()
    with _STATS_LOCK:
        stats = _load_stats()
        users = list(stats["users"].values())
        messages_total = stats["messages_total"]
        messages_today = stats["messages_by_day"].get(
            today.isoformat(), 0)
        categories = dict(stats["categories"])
        first_activity = stats["first_activity"]
        last_activity = stats["last_activity"]

    def _active_since(days_ago: int) -> int:
        start = today - timedelta(days=days_ago)
        count = 0
        for user in users:
            try:
                last_day = datetime.fromisoformat(
                    user.get("last", "")).date()
            except (ValueError, AttributeError):
                continue
            if start <= last_day <= today:
                count += 1
        return count

    lines = [
        "📊 <b>Statistiche</b> (solo amministratrice)",
        f"Utenti: {len(users)} · oggi {_active_since(0)} · 7 giorni {_active_since(6)}",
        f"Messaggi: {messages_total} · oggi {messages_today}",
    ]
    for cat in STATS_CATEGORIES:
        lines.append(f"• {esc(cat)}: {categories.get(cat, 0)}")
    lines.append(f"Prima: {_fmt_activity(first_activity)} · "
                 f"Ultima: {_fmt_activity(last_activity)}")
    lines.append("Contatori aggregati; si azzerano a ogni redeploy senza volume.")
    return "\n".join(lines)


def _reset_stats_for_test(path: str = "") -> None:
    global _STATS, _STATS_FILE_OVERRIDE
    _STATS_FILE_OVERRIDE = path
    _STATS = _empty_stats()


def _forget_stats_cache_for_test() -> None:
    global _STATS
    _STATS = None


def _answer_text_inner(text: str, now: datetime | None = None,
                schedule=None, pdf_url: str = "", circolari=None,
                surnames=None, user_id=None) -> str:
    """Logica delle risposte in linguaggio naturale, usata da bot e dry-run."""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    raw = (text or "").strip()
    parts = raw.split()
    if not parts:
        return HELP
    cmd = parts[0].lower().split("@")[0]
    arg = parts[1] if len(parts) > 1 else ""
    arg2 = parts[2] if len(parts) > 2 else ""
    low = strip_accents(raw).lower()
    classe = find_class_in_text(raw)

    if is_statistics_request(raw):
        if is_admin(user_id):
            return format_statistics(now=now)
        return ("Questo comando è riservato all'amministratrice "
                "del bot.")
    if cmd == "/start":
        return HELP
    if cmd in ("/aiuto", "/help") or low.strip(" ?!") in (
            "aiuto", "help", "comandi", "cosa sai fare", "che sai fare"):
        return AIUTO
    segn = segnalazione_reply(raw, user_id=user_id, now=now)
    if segn is not None:
        return segn.text
    class_error = _class_validation_error(raw, schedule=schedule,
                                          pdf_url=pdf_url)
    if class_error:
        return class_error
    topic_key = topic_event_key(raw)
    if topic_key:
        return format_topic_event(topic_key, raw, now=now,
                                  circolari=circolari)
    if is_ultima_circolare_request(raw):
        return format_ultima_circolare_text(circolari=circolari)
    numero_circ = parse_circolare_number(raw)
    if numero_circ is not None:
        return format_circolare_number_text(
            resolve_circolare(numero_circ, circolari=circolari, now=now))
    if cmd == "/circolari" or "circolar" in low:
        items = circolari if circolari is not None else fetch_circolari()
        return format_circolari(items)
    if cmd in ("/gite", "/uscite"):
        items = circolari if circolari is not None else fetch_circolari(limit=40)
        return format_gite(items, arg or classe)
    if cmd == "/orario":
        if not arg:
            return f"Es. /orario {b_class('4MB')}"
        return format_orario(arg, arg2, now=now,
                             schedule=schedule, pdf_url=pdf_url)
    if cmd in ("/dove", "/dovesta"):
        if not arg:
            return f"Es. {b_class('4MB')} o {i_teacher('Luzzana')}"
        if find_class_in_text(arg):
            return format_dove_classe(arg, now=now, schedule=schedule,
                                      pdf_url=pdf_url, circolari=circolari)
        return format_dove_docente(" ".join(parts[1:]), now=now,
                                   schedule=schedule, pdf_url=pdf_url,
                                   surnames=surnames)
    if cmd.startswith("/"):
        return CLARIFY

    # Sospensione/festività: "c'è scuola oggi?", "quando riprendono?"
    if is_school_day_question(raw):
        return format_school_day_question(raw, now=now)

    # Modulistica famiglie pubblica / personale riservata
    if is_modulistica_question(raw):
        return format_modulistica(raw)

    # Email/telefoni pubblici uffici: "ufficio personale",
    # "telefono ufficio didattica", "email uffici", "pec"
    if office_contact_kind(raw):
        return format_office_contact(raw)

    # Segreteria: "segreteria", "segreteria domani/giovedì"
    if is_segreteria_question(raw):
        return format_segreteria(raw, now=now)

    # Museo T.I.M.E.: "eventi museo time", "cosa c'è al museo?"
    if is_museo_question(raw):
        return format_museo_time(raw, now=now, circolari=circolari)

    # "cosa c'è oggi a scuola?": uscite/progetti/eventi + museo
    if is_today_at_school_question(raw):
        return format_today_at_school(raw, now=now, circolari=circolari)

    # Ricerca in orario: "quando ha lezione la 4MB con Luzzana?",
    # "che classi ha Luzzana?", "quando fa matematica la 4MB?"
    if is_timetable_search(raw):
        return format_timetable_search(raw, now=now, schedule=schedule,
                                       pdf_url=pdf_url,
                                       surnames=surnames)

    # Progetti/attività di oggi/domani/giorno, anche per classe o prof
    if "progett" in low or (
            "attivita" in low and ("oggi" in low or "domani" in low)):
        return format_progetti(raw, now=now, circolari=circolari)

    # Campanella / che ora è a scuola
    if is_bell_question(raw):
        return format_bell(now=now)
    if is_school_time_question(raw):
        return format_school_time(now=now)

    # Telefono / indirizzo scuola (dati pubblici dal sito)
    contact = is_contact_question(raw)
    if contact:
        return format_contact(contact)

    # Palestra 1 / Palestra 2 / Baskin / Palestra Fit da soli:
    # chi c'è adesso + ora successiva (o a ora/giorno chiesti)
    gym_room = find_gym_room(raw)
    if gym_room:
        return format_gym_room(gym_room, raw, now=now,
                               schedule=schedule, pdf_url=pdf_url,
                               circolari=circolari)

    # "a che ora esce la 4MB oggi?"
    if classe and is_class_exit_question(raw):
        return format_class_exit(classe, raw, now=now,
                                 schedule=schedule, pdf_url=pdf_url)

    # "dove sta la 4MB tra un'ora?" / "tra 2 ore"
    offset_h = parse_time_offset_hours(raw)
    if offset_h and classe:
        shifted = now + timedelta(hours=offset_h)
        label = "un'ora" if offset_h == 1 else f"{offset_h} ore"
        return (f"Tra {label} ({shifted:%H:%M}):\n"
                + format_dove_classe(classe, now=shifted,
                                     schedule=schedule,
                                     pdf_url=pdf_url,
                                     circolari=circolari))

    # Quale classe esce prima (anche per edificio/piano)
    if "esce prima" in low or "escono prima" in low \
            or "uscita prima" in low:
        return format_esce_prima(raw, now=now, schedule=schedule,
                                 pdf_url=pdf_url)

    # Aule/palestre libere per edificio/piano/ora/giorno
    if "liber" in low and ("aul" in low or "stanz" in low or "lab" in low
                           or "palestr" in low or "baskin" in low):
        return format_aule_libere(raw, now=now, schedule=schedule,
                                  pdf_url=pdf_url, circolari=circolari)

    # Chi c'è in un'aula: "aula M3-3", "chi c'è in aula 2-5?",
    # "aula I2-3 3 ora lunedì"
    room_query = find_room_in_text(raw)
    if room_query:
        return format_dove_aula(room_query,
                                q=parse_slot_query(raw, now),
                                now=now, schedule=schedule,
                                pdf_url=pdf_url, circolari=circolari)

    # Uscite/gite/cinema di una classe (non "dove sta")
    if any(k in low for k in ("gita", "gite", "uscita", "uscite",
                              "viaggio")) and "dove" not in low:
        items = circolari if circolari is not None else fetch_circolari(limit=40)
        return format_gite(items, classe)

    # Docente/classe a un'ora e giorno precisi:
    # "Luzzana 1 ora lunedì", "5mb 2 ora mercoledì", "Barbera 3 ora
    # martedì", "dove va la Luzzana lunedì alla prima ora?" (senza
    # giorno = oggi; anche "3IAS 2 ora serale lunedì")
    slot_q = parse_slot_query(raw, now)
    if slot_q:
        if classe:
            return format_slot_classe(classe, slot_q, now=now,
                                      schedule=schedule, pdf_url=pdf_url)
        docente_slot = extract_slot_teacher(raw)
        if docente_slot:
            return format_slot_docente(docente_slot, slot_q, now=now,
                                       schedule=schedule,
                                       pdf_url=pdf_url, surnames=surnames)

    # Giornata in testo breve: "oggi 4MB", "domani 5MB", "lunedì 4MB",
    # "oggi Luzzana" (senza immagine, ora per ora)
    day_word = next((t for t in re.findall(r"[a-z]+", low)
                     if t in DAY_ALIASES
                     or t in ("oggi", "domani", "dopodomani")), "")
    if day_word and "orario" not in low and "dove" not in low \
            and len(parts) <= 5:
        day_idx = parse_day(day_word, now)
        if classe:
            return format_orario(classe, day_word, now=now,
                                 schedule=schedule, pdf_url=pdf_url)
        docente_giorno = extract_slot_teacher(raw)
        if docente_giorno:
            return format_giorno_docente(
                docente_giorno, day_idx, now=now, schedule=schedule,
                pdf_url=pdf_url, surnames=surnames,
                target_date=_date_for_day_token(day_word, now))

    # Orario di un giorno in testo; senza giorno ci pensa answer_reply (foto)
    if "orario" in low and classe:
        tokens = [strip_accents(t).lower()
                  for t in re.findall(r"[A-Za-zÀ-ÿ]+", raw)]
        day_tokens = [t for t in tokens if t in DAY_ALIASES
                      or t in ("oggi", "domani", "dopodomani")]
        if day_tokens:
            return format_orario(classe, day_tokens[0], now=now,
                                 schedule=schedule, pdf_url=pdf_url)
        return format_orario(classe, now=now, schedule=schedule,
                             pdf_url=pdf_url)
    if "orario" in low and not classe:
        return f"Orario di chi? Es. orario {b_class('4MB')}, orario {i_teacher('Luzzana')}"

    # Sigla classe inesistente tipo "9ZZ" / "6MB"
    if not classe:
        m_bad = re.search(r"\b(\d[A-Za-z]{2,3})\b", raw)
        if m_bad and len(parts) <= 4:
            return class_not_found_text(m_bad.group(1), schedule)

    # Classe libera: "4mb", "dove sta la 4MB?", "dove si trova la classe 4 mb"
    if classe:
        tokens = [strip_accents(t).lower()
                  for t in re.findall(r"[A-Za-zÀ-ÿ]+", raw)]
        day_tokens = [t for t in tokens if t in DAY_ALIASES]
        if day_tokens and len(parts) <= 4 and "dove" not in low:
            return format_orario(classe, day_tokens[0], now=now,
                                 schedule=schedule, pdf_url=pdf_url)
        return format_dove_classe(classe, now=now, schedule=schedule,
                                  pdf_url=pdf_url, circolari=circolari)

    # Materia da sola: "Matematica"/"religione" -> tutti i docenti
    # e codici di quella materia + classi, e sotto il suggerimento
    # per gli orari di una classe. Mai scambiata per un cognome.
    materia = format_subject_teachers(raw, schedule=schedule,
                                      pdf_url=pdf_url,
                                      surnames=surnames)
    if materia:
        return materia

    # Docente: codice, cognome, "dove sta il prof ...?"
    docente = find_teacher_in_text(raw)
    if docente:
        return format_dove_docente(docente, now=now, schedule=schedule,
                                   pdf_url=pdf_url, surnames=surnames)
    return CLARIFY




def answer_text(text: str, now: datetime | None = None,
                schedule=None, pdf_url: str = "", circolari=None,
                surnames=None, user_id=None) -> str:
    """answer_text con rete di sicurezza: sito lento/irraggiungibile
    -> messaggio breve, nessun dettaglio tecnico all'utente.
    Typo evidente di comando/materia/tema noto: "Forse intendevi
    [corretto]?" + risposta giusta."""
    if _is_removed_lab_question(text):
        return CLARIFY
    typo = typo_correction(text)
    prefix = ""
    if typo:
        text, display = typo
        prefix = f"Forse intendevi <b>{esc(display)}</b>?\n"
    try:
        return prefix + _answer_text_inner(
            text, now=now, schedule=schedule, pdf_url=pdf_url,
            circolari=circolari, surnames=surnames, user_id=user_id)
    except requests.RequestException:
        return prefix + SITE_DOWN


def _documents_from_info(info: dict, downloader=None):
    """(documenti, allegati saltati) dai PDF pubblici di una circolare."""
    numero = info.get("numero")
    pdfs = info.get("pdfs") or []
    documents, skipped = [], []
    for idx, (title, url) in enumerate(pdfs):
        if len(documents) >= MAX_CIRCOLARE_DOCS:
            skipped.append((title, url))
            continue
        data = download_public_pdf(url, downloader=downloader)
        if data is None:
            skipped.append((title, url))
            continue
        filename = unquote(urlparse(url).path.rstrip("/").split("/")[-1])
        filename = re.sub(r"[^A-Za-z0-9._-]+", "-", filename).strip("-.")
        if not filename.lower().endswith(".pdf"):
            filename = f"circ-n-{numero}.pdf"
        extra = f"({idx + 1}/{len(pdfs)})" if len(pdfs) > 1 else ""
        documents.append((data, filename,
                          _circolare_caption(info, extra)[:1024]))
    return documents, skipped


def _reply_from_info(info: dict, downloader=None,
                     prefix: str = "") -> Reply:
    """Documento/i PDF di una circolare pubblica già risolta."""
    if info.get("status") != "public" or not info.get("pdfs"):
        text = format_circolare_number_text(info)
        return Reply(text=(prefix + "\n" + text) if prefix else text)
    documents, skipped = _documents_from_info(info, downloader=downloader)
    if not documents:
        lines = ([prefix] if prefix else []) + [
            _circolare_caption(info),
            "PDF non scaricabile ora, riprova più tardi. Ecco il link:"]
        for title, url in info["pdfs"]:
            lines.append(f"• {a_link(url, short_title(title, 80) or 'PDF')}")
        return Reply(text="\n".join(lines))
    lines = [prefix] if prefix else []
    if skipped:
        lines.append("Altri allegati (link, non inviati come documento):")
        for title, url in skipped:
            lines.append(f"• {a_link(url, short_title(title, 80) or 'PDF')}")
    return Reply(text="\n".join(lines), documents=documents)


def circolare_pdf_reply(numero: int, circolari=None, fetcher=None,
                        downloader=None,
                        now: datetime | None = None) -> Reply:
    """'circolare 345' -> documento/i PDF pubblici su Telegram.

    Se la circolare è riservata/non trovata/senza PDF pubblico, o il
    file è troppo grande per Telegram, risposta breve con link."""
    info = resolve_circolare(numero, circolari=circolari,
                             fetcher=fetcher, now=now)
    return _reply_from_info(info, downloader=downloader)


# ---------- Ultima circolare ----------
_ULTIMA_CIRCOLARE_RE = re.compile(
    r"^(?:mandami\s+|inviami\s+)?(?:l['’]\s*)?ultima\s+circolare"
    r"(?:\s+pdf)?[?.!]*$"
    r"|^circolare\s+piu\s+recente[?.!]*$")


def is_ultima_circolare_request(text: str) -> bool:
    low = strip_accents(text or "").lower().strip()
    return bool(_ULTIMA_CIRCOLARE_RE.match(low))


def _info_from_url(url: str, fetcher=None) -> dict | None:
    fetcher = fetcher or _fetch_page_allow_404
    try:
        resp = fetcher(url)
    except requests.RequestException:
        raise
    except Exception:
        return None
    if getattr(resp, "status_code", 0) != 200:
        return None
    info = extract_circolare_page(resp.text, url)
    found = circolare_number_from_url(url)
    info["numero"] = found[0] if found else None
    info["status"] = "reserved" if info["reserved"] else "public"
    return info


def _scan_latest_circolare(circolari=None, fetcher=None):
    """(note, info) scorrendo l'elenco dal più recente: info è la
    prima circolare pubblica con PDF; note dichiara se l'ultima in
    assoluto è riservata o senza PDF pubblico."""
    items = circolari if circolari is not None else fetch_circolari(limit=30)
    notes: list[str] = []
    fetch_failed = False
    for idx, c in enumerate(items[:15]):
        try:
            info = _info_from_url(c.url, fetcher=fetcher)
        except requests.RequestException:
            fetch_failed = True
            continue
        if info is None:
            continue
        numero = info.get("numero")
        label = (f"Circ. n. {numero}" if numero is not None
                 else short_title(c.titolo, 60))
        if info["status"] == "reserved":
            if idx == 0:
                notes.append(
                    f"🔒 L'ultima circolare in assoluto è la "
                    f"<b>{esc(label)}</b>, riservata al personale.\n"
                    "Aprila sul sito e accedi con la tua mail "
                    "scolastica: " + a_link(c.url, "vai alla circolare"))
            continue
        if not info.get("pdfs"):
            if idx == 0:
                notes.append(
                    f"📰 L'ultima circolare è la <b>{esc(label)}</b>, "
                    "senza PDF pubblico in pagina: "
                    + a_link(c.url, "vai alla circolare"))
            continue
        if notes:
            notes.append(f"Ecco l'ultima pubblica, <b>{esc(label)}</b>:")
        return notes, info
    if fetch_failed and not notes:
        # Nessuna pagina letta per errore di rete: SITE_DOWN, non
        # "nessuna circolare trovata".
        raise requests.ConnectionError("sito irraggiungibile")
    return notes, None


def ultima_circolare_reply(circolari=None, fetcher=None,
                           downloader=None,
                           now: datetime | None = None) -> Reply:
    """'ultima circolare' -> PDF come documento. Se l'ultima in
    assoluto è riservata, lo dichiara con link+login e manda
    l'ultima pubblica."""
    notes, info = _scan_latest_circolare(circolari=circolari,
                                         fetcher=fetcher)
    prefix = "\n".join(notes)
    if info is None:
        lines = ([prefix] if prefix else []) + [
            "Nessuna circolare pubblica con PDF trovata. "
            + a_link(BASE + "/circolare/", "Elenco circolari")]
        return Reply(text="\n".join(lines))
    return _reply_from_info(info, downloader=downloader, prefix=prefix)


def format_ultima_circolare_text(circolari=None, fetcher=None) -> str:
    """Versione solo testo di 'ultima circolare' (link ai PDF)."""
    notes, info = _scan_latest_circolare(circolari=circolari,
                                         fetcher=fetcher)
    lines = list(notes)
    if info is None:
        lines.append("Nessuna circolare pubblica con PDF trovata. "
                     + a_link(BASE + "/circolare/", "Elenco circolari"))
        return "\n".join(lines)
    lines.append(_circolare_caption(info))
    for title, url in info["pdfs"]:
        label = short_title(title, 80) or "PDF"
        lines.append(f"• {a_link(url, label)}")
    return "\n".join(lines)


def _photo_reply(reply: Reply, now: datetime | None) -> Reply:
    """Foto orario: se oggi è sospensione, dillo in didascalia."""
    if reply.photo:
        when = now or datetime.now(ZoneInfo("Europe/Rome"))
        banner = suspension_banner(when.date(), "oggi")
        if banner:
            reply.caption = (banner + "\n" + reply.caption)[:1024]
    return reply


def _answer_reply_inner(text: str, now: datetime | None = None,
                 schedule=None, pdf_url: str = "",
                 pdf_bytes: bytes | None = None, circolari=None,
                 surnames=None, user_id=None, circolare_fetcher=None,
                 pdf_downloader=None, user_name: str = "",
                 username: str = "") -> Reply:
    """Risposta completa: foto per 'orario <classe>' e per
    'orario <cognome/codice docente>', testo per il resto."""
    parts = (text or "").strip().split()
    if parts:
        segn = segnalazione_reply(text, user_id=user_id,
                                  user_name=user_name,
                                  username=username, now=now)
        if segn is not None:
            return segn
        class_error = _class_validation_error(
            text, schedule=schedule, pdf_url=pdf_url)
        if class_error:
            return Reply(text=class_error)
        topic_key = topic_event_key(text)
        if topic_key:
            return topic_event_reply(
                topic_key, text, now=now, circolari=circolari,
                fetcher=circolare_fetcher,
                downloader=pdf_downloader)
        if is_ultima_circolare_request(text):
            return ultima_circolare_reply(
                circolari=circolari, fetcher=circolare_fetcher,
                downloader=pdf_downloader, now=now)
        numero_circ = parse_circolare_number(text)
        if numero_circ is not None:
            return circolare_pdf_reply(
                numero_circ, circolari=circolari,
                fetcher=circolare_fetcher, downloader=pdf_downloader,
                now=now)
        if is_museo_question(text):
            return museo_reply(text, now=now, circolari=circolari,
                               fetcher=circolare_fetcher,
                               downloader=pdf_downloader)
        # "ufficio ..." è sempre un ufficio, mai un docente/foto
        # orario docente: lo gestisce answer_text.
        if office_contact_kind(text):
            return Reply(text=answer_text(
                text, now=now, schedule=schedule, pdf_url=pdf_url,
                circolari=circolari, surnames=surnames, user_id=user_id))
        cmd = parts[0].lower().split("@")[0]
        classe = find_class_in_text(text)
        low_tokens = [strip_accents(t).lower()
                      for t in re.findall(r"[A-Za-zÀ-ÿ]+", text)]
        has_day = any(t in DAY_ALIASES or t in ("oggi", "domani", "dopodomani")
                      for t in low_tokens)
        # "orario Luzzana 1 ora" / "orario 5mb 2 ora mercoledì": è una
        # domanda su un'ora precisa, non la foto dell'orario intero.
        if parse_slot_query(text, now or datetime.now(
                ZoneInfo("Europe/Rome"))):
            return Reply(text=answer_text(
                text, now=now, schedule=schedule, pdf_url=pdf_url,
                circolari=circolari, surnames=surnames, user_id=user_id))
        if cmd == "/orario" and len(parts) >= 2 and not has_day:
            if find_class_in_text(parts[1]):
                return _photo_reply(render_class_image(
                    parts[1], schedule=schedule, pdf_url=pdf_url,
                    pdf_bytes=pdf_bytes), now)
            return _photo_reply(render_teacher_image(
                " ".join(parts[1:]), schedule=schedule,
                pdf_url=pdf_url, surnames=surnames), now)
        if classe and "orario" in low_tokens and not has_day \
                and not cmd.startswith("/"):
            return _photo_reply(render_class_image(
                classe, schedule=schedule, pdf_url=pdf_url,
                pdf_bytes=pdf_bytes), now)
        if "orario" in low_tokens and not classe \
                and not cmd.startswith("/"):
            docente = extract_teacher_orario_query(text)
            if docente:
                return _photo_reply(render_teacher_image(
                    docente, schedule=schedule, pdf_url=pdf_url,
                    surnames=surnames), now)
            return Reply(text=f"Orario di chi? Es. orario {b_class('4MB')}, orario {i_teacher('Luzzana')}")
    return Reply(text=answer_text(text, now=now, schedule=schedule,
                                  pdf_url=pdf_url, circolari=circolari,
                                  surnames=surnames, user_id=user_id))



def answer_reply(text: str, now: datetime | None = None,
                 schedule=None, pdf_url: str = "",
                 pdf_bytes: bytes | None = None, circolari=None,
                 surnames=None, user_id=None, circolare_fetcher=None,
                 pdf_downloader=None, user_name: str = "",
                 username: str = "") -> Reply:
    if _is_removed_lab_question(text):
        return Reply(text=CLARIFY)
    typo = typo_correction(text)
    prefix = ""
    if typo:
        text, display = typo
        prefix = f"Forse intendevi <b>{esc(display)}</b>?\n"
    try:
        reply = _answer_reply_inner(
            text, now=now, schedule=schedule, pdf_url=pdf_url,
            pdf_bytes=pdf_bytes, circolari=circolari, surnames=surnames,
            user_id=user_id, circolare_fetcher=circolare_fetcher,
            pdf_downloader=pdf_downloader, user_name=user_name,
            username=username)
    except requests.RequestException:
        return Reply(text=prefix + SITE_DOWN)
    if prefix:
        if reply.photo:
            reply.caption = (prefix + reply.caption)[:1024]
        else:
            reply.text = prefix + reply.text
    return reply


def run_bot() -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        sys.exit("Manca TELEGRAM_BOT_TOKEN: impostala come variabile d'ambiente, "
                 "non scriverla nel codice.")
    from telegram import Update
    from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

    async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
        text = update.message.text if update.message else ""
        user_id = (update.effective_user.id
                   if update.effective_user else None)
        user_name = (update.effective_user.full_name
                     if update.effective_user else "")
        username = (update.effective_user.username or ""
                    if update.effective_user else "")
        # Ricostruisci il comando con gli argomenti per riusare answer_text()
        if text.startswith("/") and context.args:
            text = text.split()[0] + " " + " ".join(context.args)
        try:
            reply = answer_reply(text, user_id=user_id,
                                 user_name=user_name,
                                 username=username)
        except Exception:
            # Mai silenzio su Telegram: errore nei log Railway + avviso
            import traceback
            traceback.print_exc()
            record_usage(user_id, text, reply_text=CLARIFY)
            await update.message.reply_text(
                SITE_DOWN,
                parse_mode="HTML")
            return
        # Contatori aggregati privacy-safe (niente contenuto domande);
        # /statistiche non viene conteggiato.
        record_usage(user_id, text, reply_text=reply.text,
                     is_photo=bool(reply.photo))
        if reply.admin_message:
            # Segnalazione: inoltra SOLO all'amministratrice, prima di
            # confermare all'utente. Se l'inoltro fallisce, dillo.
            try:
                await context.bot.send_message(
                    chat_id=admin_telegram_id(),
                    text=reply.admin_message[:4000],
                    parse_mode="HTML")
            except Exception:
                import traceback
                traceback.print_exc()
                await update.message.reply_text(
                    "Non sono riuscito a inviare la segnalazione, "
                    "riprova più tardi.", parse_mode="HTML")
                return
        if reply.documents:
            if reply.text:
                await update.message.reply_text(reply.text,
                                                parse_mode="HTML")
            for data, filename, caption in reply.documents:
                await update.message.reply_document(
                    document=io.BytesIO(data), filename=filename,
                    caption=caption[:1024], parse_mode="HTML")
        elif reply.photo:
            await update.message.reply_photo(
                photo=io.BytesIO(reply.photo),
                caption=reply.caption[:1024], parse_mode="HTML")
        else:
            text_out = reply.text
            if len(text_out) > 4000:  # non tagliare un tag HTML a metà
                text_out = text_out[:3900].rsplit("\n", 1)[0]
            await update.message.reply_text(text_out, parse_mode="HTML")

    # Precarica l'orario in background: la prima risposta sarà più veloce.
    def _prewarm():
        schedule, _ = get_schedule()
        if schedule:
            get_surname_map(schedule)
    threading.Thread(target=_prewarm, daemon=True).start()
    app = Application.builder().token(token).build()
    for name in ("start", "aiuto", "circolari", "circolare", "orario", "gite", "uscite",
                 "dove", "statistiche", "segnalazione"):
        app.add_handler(CommandHandler(name, on_message))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_message))
    print("PaleocapaBot avviato (polling). Ctrl+C per fermarlo.")
    app.run_polling()


def _synthetic_schedule() -> dict:
    def lesson(start, end, subject, teacher, room, classe="4MB"):
        return Lesson(start, end, subject, [teacher], [room], classe)
    days = [[] for _ in range(6)]
    days[0] = [lesson("8:00", "9:00", "Meccanica", "ZANO", "Aula M3-3"),
               lesson("9:00", "10:00", "Meccanica", "ZANO", "Aula M3-3"),
               lesson("10:00", "11:00", "Matematica", "DELU", "Aula M3-3")]
    days[1] = [lesson("8:00", "9:00", "Italiano", "VITE", "Aula M3-3")]
    return {"4MB": {"display": "4MB", "days": days}}


def dry_run(pdf_file: str = "", aule_file: str = "",
            serale_file: str = "", serale_aule_file: str = "") -> None:
    """Test senza token: esempi locali + simulazioni orario/docente.

    Con --pdf-file <file> parsa il PDF reale scaricato e mostra esempi veri.
    """
    sample = """
    <html><body>
      <article><h2><a href="/circolare/circ-n-413-2/">Circ. n. 413 - Sospensione lezioni</a></h2>
      <span>21/12/2026</span></article>
      <article><h2><a href="/circolare/circ-n-370-2/">Circ. n. 370 - 2IA uscita didattica Cinema Capitol</a></h2></article>
      <a href="/circolare/circ-n-413-2/?pdf=true">PDF</a>
    </body></html>"""
    items = parse_circolari_html(sample)
    assert len(items) == 2, items
    items[1].testo = "Classi coinvolte: 2IA Giorno: 19/01/2027 Uscita didattica a Bergamo"
    print(format_circolari(items))
    print()
    print(format_gite(items, "2IA"))
    print()
    # --- Singola circolare per numero con PDF (struttura reale sito) ---
    for frase in ("circolare 345", "circ. 345", "circolare n. 345",
                  "/circolare 345", "mandami il pdf della circolare 345"):
        assert parse_circolare_number(frase) == 345, frase
    assert parse_circolare_number("ultime circolari") is None
    assert parse_circolare_number("circolari") is None
    assert circolare_number_from_url(
        f"{BASE}/circolare/circ-n-345-2/") == (345, 2)
    emb = base64.b64encode(json.dumps({
        "url": f"{BASE}/wp-content/uploads/2026/11/Circ.-n.-345-test.pdf",
        "title": "Circ. n. 345 3IC - Corso di Matematica"}).encode()).decode()
    pagina_circ = f"""
    <html><body><main>
      <h1>Circ. n. 345</h1><p>3IC - Corso di Matematica</p>
      <article>
        <iframe title="Circ. n. 345" src="{BASE}/?pdfemb-data={emb}"></iframe>
        <a href="/wp-content/uploads/2026/11/allegato.pdf">Allegato</a>
        <a href="{BASE}/circolare/circ-n-345-2/?pdf=true">Genera PDF</a>
      </article>
      <p><strong>Pubblicato:</strong> 30.11.2026</p>
    </main></body></html>"""
    info345 = extract_circolare_page(
        pagina_circ, f"{BASE}/circolare/circ-n-345-2/")
    assert info345["oggetto"] == "3IC - Corso di Matematica", info345
    assert info345["data"] == "30/11/2026" and not info345["reserved"]
    # PDF incorporato + allegato diretto; "Genera PDF" escluso (copertina)
    assert [u.rsplit("/", 1)[-1] for _, u in info345["pdfs"]] == [
        "Circ.-n.-345-test.pdf", "allegato.pdf"], info345["pdfs"]

    class _Resp:
        def __init__(self, status_code, text=""):
            self.status_code, self.text = status_code, text

    def _fake_fetch(url):
        if url.endswith("circ-n-345-2/"):
            return _Resp(200, pagina_circ)
        if "circ-n-414-2" in url:
            return _Resp(200, "<main>Il contenuto della circolare "
                              "n.414 è riservato.</main>")
        if url.endswith("circ-n-414/"):  # anno prima, pubblica: NON usare
            return _Resp(200, pagina_circ)
        return _Resp(404, "not found")

    fake_pdf = b"%PDF-1.7 contenuto di prova"
    reply345 = answer_reply("circolare 345", circolare_fetcher=_fake_fetch,
                            pdf_downloader=lambda url: fake_pdf)
    assert len(reply345.documents) == 2, reply345
    assert reply345.documents[0][0] == fake_pdf
    assert reply345.documents[0][1] == "Circ.-n.-345-test.pdf"
    assert "<b>Circ. n. 345</b>" in reply345.documents[0][2]
    assert "<b><i>3IC</i></b>" in reply345.documents[0][2]
    assert "Pagina circolare" in reply345.documents[0][2]
    print(">>> circolare 345 (documento):")
    print(reply345.documents[0][1], "|", reply345.documents[0][2])
    # Riservata più recente: niente documento, niente anno prima
    reply414 = answer_reply("circ. 414", circolare_fetcher=_fake_fetch,
                            pdf_downloader=lambda url: fake_pdf)
    assert not reply414.documents and "riservata" in reply414.text.lower()
    assert "circ-n-414-2" in reply414.text, reply414.text
    # Francesca: riservata -> link diretto + accedi con mail scolastica
    assert "🔒" in reply414.text and "riservata al personale" in reply414.text
    assert "accedi con la tua mail scolastica" in reply414.text
    assert "vai alla circolare" in reply414.text
    print(">>> circ. 414 riservata:")
    print(reply414.text)
    print()
    # PDF troppo grande/non scaricabile: link invece del documento
    reply_big = answer_reply("circolare 345", circolare_fetcher=_fake_fetch,
                             pdf_downloader=lambda url: None)
    assert not reply_big.documents and "link" in reply_big.text
    assert download_public_pdf("x", downloader=lambda u: b"non pdf") is None
    assert download_public_pdf(
        "x", downloader=lambda u: b"%PDF-" + b"0" * TELEGRAM_DOC_LIMIT) is None
    assert extract_classes("Classi 1IC - 2MA e 3^MB") == ["1IC", "2MA", "3MB"]
    assert find_class_in_text("dove sta la 4 mb?") == "4MB"
    assert find_teacher_in_text("prof Rossi") == "Rossi"
    # Regola piani di Francesca: lettera=palazzina, primo numero=piano+1,
    # nessuna lettera=sede.
    assert room_building_floor("Aula T1-3") == ("tessile", 0)
    assert room_building_floor("Aula T2-3") == ("tessile", 1)
    assert room_building_floor("Aula I1-3") == ("informatica", 0)
    assert room_building_floor("Aula I2-3") == ("informatica", 1)
    assert room_building_floor("M1-8 Lab.") == ("meccanica", 0)
    assert room_building_floor("Aula M2-8") == ("meccanica", 1)
    assert room_building_floor("E1-10 Lab.") == ("elettrotecnica", 0)
    assert room_building_floor("Aula E2-3") == ("elettrotecnica", 1)
    assert room_building_floor("1-32 Aula Dise") == ("sede", 0)
    assert room_building_floor("Aula 2-1") == ("sede", 1)
    assert room_building_floor("Aula 3-3") == ("sede", 2)
    # Eccezioni verificate: 1-8 al 1° piano sede, tintoria al terra,
    # palestre/laboratori con solo nome senza piano inventato.
    assert room_building_floor("Aula 1-8") == ("sede", 1)
    assert room_building_floor("Aula 1-12") == ("tintoria", 0)
    assert room_building_floor("Palestra 1") == ("palestre", None)
    assert room_building_floor("Lab. Tecn. Tes") == ("tessile", None)
    assert extract_teacher_orario_query("orario Luzzana") == "Luzzana"
    assert extract_teacher_orario_query(
        "mandami l'orario della Luzzana") == "Luzzana"
    assert extract_teacher_orario_query("orario prof De Luca") == "De Luca"
    pdf = find_orario_pdf_url(
        '<a href="/orario-classi/?download=67425">Orario classi PDF</a>',
        f"{BASE}/orario-classi/")
    assert pdf.endswith("download=67425"), pdf
    # Riscoperta link a nuovo anno: nuovo ID download, vecchio ancora in
    # pagina, più link da evitare (docenti riservato, aule). Deve vincere
    # l'orario classi dell'anno più recente, senza ID scritti nel codice.
    page_nuovo_anno = """
    <ul>
      <li><a href="/orario-classi/?download=67425">Orario classi 2026/2027</a></li>
      <li><a href="/orario-classi/?download=99999">Orario classi 2027/2028</a></li>
      <li><a href="/orario-docenti/?download=11111">Orario docenti riservato</a></li>
      <li><a href="/orario-aule/?download=22222">Orario aule 2027/2028</a></li>
    </ul>"""
    cands = find_pdf_candidates(page_nuovo_anno, f"{BASE}/orario-classi/",
                                prefer=("orario", "class"),
                                avoid=("riservat", "docenti", "aule", "serale"))
    assert cands[0].endswith("download=99999"), cands
    # Fallback cache: refresh vuoto/errore tiene l'ultimo valore valido
    _cache["test_fallback"] = (0, {"vecchio": 1})
    assert cached("test_fallback", 3600, lambda: {}) == {"vecchio": 1}
    _cache["test_fallback"] = (0, {"vecchio": 1})
    def _boom():
        raise RuntimeError("sito giù")
    assert cached("test_fallback", 3600, _boom) == {"vecchio": 1}
    del _cache["test_fallback"]
    # Ora+giorno precisi: "Luzzana 1 ora lunedì", "5mb 2 ora mercoledì"
    tz_test = ZoneInfo("Europe/Rome")
    mon_test = datetime(2027, 1, 11, 9, 30, tzinfo=tz_test)  # lunedì
    q = parse_slot_query("Luzzana 1 ora lunedì", mon_test)
    assert q == {"slot": 0, "day_idx": 0, "day_label": "Lunedì",
                 "serale": False, "date": date(2027, 1, 11)}, q
    q = parse_slot_query("5mb 2 ora mercoledì", mon_test)
    assert (q["slot"], q["day_idx"]) == (1, 2), q
    q = parse_slot_query("dove va la Luzzana lunedì alla prima ora?",
                         mon_test)
    assert (q["slot"], q["day_idx"]) == (0, 0), q
    assert extract_slot_teacher(
        "dove va la Luzzana lunedì alla prima ora?") == "Luzzana"
    q = parse_slot_query("Barbera 3 ora martedì", mon_test)
    assert (q["slot"], q["day_idx"]) == (2, 1), q
    q = parse_slot_query("Luzzana 1 ora", mon_test)  # senza giorno = oggi
    assert (q["slot"], q["day_idx"], q["day_label"]) == (0, 0, "oggi"), q
    q = parse_slot_query("3IAS 2 ora serale lunedì", mon_test)
    assert (q["slot"], q["day_idx"], q["serale"]) == (1, 0, True), q
    assert parse_slot_query("Luzzana", mon_test) is None
    assert parse_slot_query("orario 4MB lunedi", mon_test) is None
    # Chi c'è in un'aula / giornata testo / palestra / chi esce prima
    assert find_room_in_text("aula M3-3") == "M3-3"
    assert find_room_in_text("chi c'è in aula 2-5?") == "2-5"
    assert find_room_in_text("aula I2-3 3 ora lunedì") == "I2-3"
    assert find_room_in_text("Luzzana 1 ora lunedì") == ""
    assert find_room_in_text("alle 11") == ""

    # Regola codice docente di Francesca: prime 4 lettere del cognome
    # (Luzzana->LUZZ, Muzzupappa->MUZZ, Barbera->BARB); omonimi:
    # 3 lettere + iniziale nome. /start la spiega con tutti gli esempi.
    assert derive_teacher_code("Luzzana") == "LUZZ"
    assert derive_teacher_code("Muzzupappa") == "MUZZ"
    assert derive_teacher_code("Barbera") == "BARB"
    assert derive_teacher_code("D'Angelo") == "DANG"
    assert derive_teacher_code("De Luca") == "DELU"
    assert derive_teacher_code("Città") == "CITT"
    assert derive_teacher_code("Roi") == ""  # cognome corto: 3+iniziale
    # /start approvato da Francesca: 3 esempi, niente cognomi,
    # niente "collaboratrice scolastica/CS", niente "chiedete a lei".
    for esempio in ("Ciao, sono <b>PaleocapaBot</b> 👋",
                    "Scrivimi normalmente, non capisco solo i comandi 😊",
                    "🎒 <b><i>4MB</i></b> → ti dico dove si trova la classe "
                    "in quel momento e con chi",
                    "👩‍🏫 Cognome docente → ti dico dove si trova il docente "
                    "in quel momento e con chi",
                    "🏫 aule libere 1 piano sede → ti dico quali aule sono "
                    "libere in quel momento in quel piano",
                    "Codice docente: prime 4 lettere del cognome. "
                    "Omonimi: 3 lettere + iniziale nome.",
                    "Scrivi /aiuto per tutti gli esempi 📖"):
        assert esempio in HELP, esempio
    for vietato in ("Luzzana", "Muzzupappa", "Barbera",
                    "collaboratrice", "chiedete a lei", "chiedere a lei"):
        assert vietato not in HELP, vietato
    assert len(HELP) < 900, len(HELP)  # /start corto, chiesto da Francesca
    print(f">>> /start ({len(HELP)} caratteri):")
    print(HELP)
    print()
    print(f">>> /aiuto ({len(AIUTO)} caratteri):")
    print(AIUTO)
    print()

    for frase in ("<i>Bot non ufficiale, utilizza solo dati pubblici del "
                  "sito scolastico - www.itispaleocapa.edu.it</i>",
                  "© <b><i><u>Francesca Farese</u></i></b>"):
        assert frase in HELP, frase
        assert frase in AIUTO, frase
    for vietato in ("collaboratrice", "chiedete a lei", "chiedere a lei"):
        assert vietato not in AIUTO, vietato
    assert answer_text("/start") == HELP
    assert answer_text("/aiuto") == AIUTO and len(AIUTO) < 4096
    assert answer_text("comandi") == AIUTO
    assert answer_text("aiuto") == AIUTO
    assert "<b>Luzzana</b> → LUZZ" in AIUTO
    assert "<b>aula M3-3</b>" in AIUTO and "aule libere" in AIUTO
    assert "statistiche" not in HELP.lower()
    assert "statistiche" not in AIUTO.lower()
    stats_path = "/tmp/paleocapa-bot-stats-test.json"
    if os.path.exists(stats_path):
        os.remove(stats_path)
    _reset_stats_for_test(stats_path)
    mon_stats = datetime(2027, 1, 11, 9, 30,
                         tzinfo=ZoneInfo("Europe/Rome"))
    for denied in (answer_text("/statistiche", now=mon_stats, user_id=123),
                   answer_text("statistiche", now=mon_stats, user_id=123),
                   answer_text("/statistiche", now=mon_stats)):
        assert "riservato all'amministratrice" in denied, denied
        assert "Utenti:" not in denied, denied
    out = answer_text("/statistiche", now=mon_stats,
                      user_id=DEFAULT_ADMIN_TELEGRAM_ID)
    assert "Utenti: 0" in out, out
    print(">>> /statistiche da amministratrice (vuote):")
    print(out)
    print()
    # Messaggi simulati: 3 utenti, categorie una per tipo
    assert record_usage(111, "4mb", now=mon_stats) == "classe"
    assert record_usage(111, "Luzzana", now=mon_stats) == "docente"
    assert record_usage(222, "aule libere 1 piano sede",
                        now=mon_stats) == "aule libere"
    assert record_usage(222, "orario 4mb", now=mon_stats,
                        is_photo=True) == "orario foto"
    assert record_usage(333, "che progetti ci sono oggi?",
                        now=mon_stats - timedelta(days=8)) == "progetti"
    assert record_usage(333, "ultime circolari",
                        now=mon_stats - timedelta(days=1)) == "circolari"
    assert record_usage(111, "gite", now=mon_stats) == "gite"
    assert record_usage(222, "che tempo fa oggi?", now=mon_stats,
                        reply_text=CLARIFY) == "altro/non capito"
    # /statistiche non si auto-conteggia
    assert record_usage(DEFAULT_ADMIN_TELEGRAM_ID, "/statistiche",
                        now=mon_stats) is None
    out = answer_text("statistiche", now=mon_stats,
                      user_id=DEFAULT_ADMIN_TELEGRAM_ID)
    for atteso in ("Utenti: 3", "oggi 2", "7 giorni 3",
                   "Messaggi: 8", "oggi 6",
                   "• classe: 1", "• docente: 1", "• aule libere: 1",
                   "• orario foto: 1", "• progetti: 1",
                   "• circolari: 1", "• gite: 1",
                   "• altro/non capito: 1",
                   "Prima: 03/01/2027 09:30",
                   "Ultima: 11/01/2027 09:30",
                   "si azzerano a ogni redeploy senza volume"):
        assert atteso in out, (atteso, out)
    assert "Luzzana" not in out and "4mb" not in out.lower(), out
    print(">>> statistiche da amministratrice (dopo messaggi simulati):")
    print(out)
    print()
    # Persistenza su file JSON: ricaricando da disco i contatori restano
    _forget_stats_cache_for_test()
    out = format_statistics(now=mon_stats)
    assert "Messaggi: 8" in out, out
    with open(stats_path, encoding="utf-8") as fh:
        saved = fh.read()
    assert "Luzzana" not in saved and "111" not in saved, saved
    # ADMIN_TELEGRAM_ID su Railway ha precedenza sul default
    os.environ["ADMIN_TELEGRAM_ID"] = "999"
    try:
        assert is_admin(999)
        assert not is_admin(DEFAULT_ADMIN_TELEGRAM_ID)
        out = answer_text("/statistiche", now=mon_stats, user_id=999)
        assert "Utenti: 3" in out, out
    finally:
        del os.environ["ADMIN_TELEGRAM_ID"]
    assert is_admin(DEFAULT_ADMIN_TELEGRAM_ID)
    _reset_stats_for_test("")
    if os.path.exists(stats_path):
        os.remove(stats_path)

    # Schedule sintetica con i codici della regola + omonimi Corna
    # (CORM/CORL inventati solo per il test, nessuna mappa riservata).
    def _sched_docenti(codes):
        days = [[] for _ in range(6)]
        for i, code in enumerate(codes):
            days[0].append(Lesson("9:00", "10:00", "Matematica",
                                  [code], ["Aula 3-14"], "2ID"))
            days[0].append(Lesson("10:00", "11:00", "Fisica",
                                  [code], ["Aula 3-14"], "2ID"))
        return {"2ID": {"display": "2ID", "days": days}}
    sched_regola = _sched_docenti(["LUZZ", "MUZZ", "BARB", "CORM", "CORL"])
    mon_regola = datetime(2027, 1, 11, 9, 30,
                          tzinfo=ZoneInfo("Europe/Rome"))
    for cognome, codice in (("Luzzana", "LUZZ"), ("Muzzupappa", "MUZZ"),
                            ("Barbera", "BARB")):
        out = answer_text(cognome, now=mon_regola, schedule=sched_regola,
                          circolari=[], surnames={})
        assert f"<b><i>{cognome} ({codice})</i></b>" in out, out
        print(f">>> {cognome} (regola, mappa vuota):")
        print(out)
        print()
    out = answer_text("Corna", now=mon_regola, schedule=sched_regola,
                      circolari=[], surnames={})
    assert "CORM" in out and "CORL" in out and "iniziale" in out, out
    print(">>> Corna (omonimi, chiede iniziale/codice):")
    print(out)
    print()
    out = answer_text("Corna M", now=mon_regola, schedule=sched_regola,
                      circolari=[], surnames={})
    assert "CORM" in out and "più codici" not in out, out
    print(">>> Corna M (iniziale nome):")
    print(out)
    print()
    code, label, error = resolve_teacher("Corna M", sched_regola,
                                         surnames={})
    assert code == "CORM" and not error, (code, label, error)
    code, label, error = resolve_teacher("Sconosciuto", sched_regola,
                                         surnames={})
    assert not code and "SCON" in error, error
    assert teacher_rule_candidates("Roi", ["ROIM", "ROIL"]) == ["ROIL", "ROIM"]
    assert teacher_rule_candidates("Re", ["REMA"]) == []

    tz = ZoneInfo("Europe/Rome")
    schedule = _synthetic_schedule()
    # Lunedì 11/1/2027 in lezione; pomeriggio; domenica 10/1/2027
    for query, when in [
            ("4mb", datetime(2027, 1, 11, 8, 30, tzinfo=tz)),
            ("4mb", datetime(2027, 1, 11, 15, 0, tzinfo=tz)),
            ("ZANO", datetime(2027, 1, 11, 8, 30, tzinfo=tz)),
            ("ZANO 1 ora lunedì", datetime(2027, 1, 11, 9, 30, tzinfo=tz)),
            ("4MB 3 ora lunedì", datetime(2027, 1, 11, 9, 30, tzinfo=tz)),
            ("4MB 5 ora lunedì", datetime(2027, 1, 11, 9, 30, tzinfo=tz)),
            ("Zanotti", datetime(2027, 1, 10, 10, 0, tzinfo=tz))]:
        print(answer_text(query, now=when, schedule=schedule,
                          circolari=[], surnames={}))
        print()

    # Formattazione HTML approvata: classi/docenti <b><i>, aule
    # <i><u>, "Ora successiva" (mai "Poi"), niente footer
    out = answer_text("4mb", now=datetime(2027, 1, 11, 8, 30, tzinfo=tz),
                      schedule=schedule, circolari=[], surnames={})
    assert "<b><i>4MB</i></b>" in out and "<b><i>ZANO</i></b>" in out, out
    assert "<i><u>Aula M3-3</u></i>" in out, out
    assert "Ora successiva" in out and "Poi" not in out, out
    assert "Secondo l'orario ufficiale" not in out, out
    assert "Nessuna uscita trovata" not in out, out
    assert len(out) < 220, (len(out), out)
    print(f">>> 4mb adesso formattato ({len(out)} caratteri):")
    print(out)
    print()

    # --- Sospensione didattica / festività (calendario USR Lombardia) ---
    assert no_lesson_period(date(2026, 12, 25))["label"] == \
        "Vacanze natalizie"
    assert no_lesson_period(date(2027, 1, 11)) is None  # lunedì normale
    assert no_lesson_period(date(2027, 3, 29))["label"] == \
        "Vacanze pasquali"
    assert next_lesson_date(date(2026, 12, 25)) == date(2027, 1, 7)
    assert next_lesson_date(date(2027, 3, 25)) == date(2027, 3, 31)
    natale = datetime(2026, 12, 25, 9, 30, tzinfo=tz)  # venerdì, sosp.
    for query in ("4mb", "ZANO", "aula M3-3", "oggi 4MB",
                  "aule libere 1 piano sede", "palestra libera",
                  "quale classe esce prima oggi?",
                  "c'è scuola oggi?", "quando riprendono le lezioni?",
                  "quando finiscono le vacanze?"):
        out = answer_text(query, now=natale, schedule=schedule,
                          circolari=[], surnames={})
        assert "Vacanze natalizie" in out, (query, out)
        assert "non ci sono lezioni" in out, (query, out)
        print(f">>> {query}  [Natale 25/12/2026]")
        print(out)
        print()
    out = answer_text("4mb", now=natale, schedule=schedule,
                      circolari=[], surnames={})
    assert "Adesso" not in out and "7/1/2027" in out, out
    out = answer_text("oggi 4MB", now=natale, schedule=schedule,
                      circolari=[], surnames={})
    assert "Orario teorico" in out, out
    # Lunedì normale: nessuna banner, risposta come sempre
    lun_normale = datetime(2027, 1, 11, 8, 30, tzinfo=tz)
    out = answer_text("4mb", now=lun_normale, schedule=schedule,
                      circolari=[], surnames={})
    assert "Vacanze" not in out and "Adesso" in out, out
    out = answer_text("c'è scuola oggi?", now=lun_normale,
                      schedule=schedule, circolari=[], surnames={})
    assert out.startswith("✅"), out
    print(">>> c'è scuola oggi?  [lunedì 11/1/2027]")
    print(out)
    print()
    # Pasqua 2027: 25-30/3 sospensione, si torna mercoledì 31/3
    pasqua = datetime(2027, 3, 29, 9, 30, tzinfo=tz)  # Lunedì dell'Angelo
    out = answer_text("4mb", now=pasqua, schedule=schedule,
                      circolari=[], surnames={})
    assert "🐣 Vacanze pasquali" in out and "31/3/2027" in out, out
    print(">>> 4mb  [Pasqua 29/3/2027]")
    print(out)
    print()
    out = answer_text("domani c'è lezione?",
                      now=datetime(2027, 3, 24, 18, 0, tzinfo=tz),
                      schedule=schedule, circolari=[], surnames={})
    assert "Vacanze pasquali" in out, out
    # Carnevale e Immacolata
    out = answer_text("c'è scuola oggi?",
                      now=datetime(2027, 2, 8, 9, 0, tzinfo=tz),
                      schedule=schedule, circolari=[], surnames={})
    assert "🎭" in out and "10/2/2027" in out, out
    out = answer_text("4mb", now=datetime(2026, 12, 8, 9, 30, tzinfo=tz),
                      schedule=schedule, circolari=[], surnames={})
    assert "Immacolata" in out and "Adesso" not in out, out
    # Slot in giorno di sospensione: banner + orario teorico
    out = answer_text("4mb 2 ora mercoledì", now=natale,
                      schedule=schedule, circolari=[], surnames={})
    assert "Vacanze natalizie" in out, out  # mercoledì 30/12 sospeso
    # Serale in sospensione
    serale_sched = {"3IAS": {"display": "3IAS", "serale": True,
                             "days": [[Lesson("17:05", "18:00", "INFO",
                                              [], ["Aula M3-8"], "3IAS")]
                                      if i == 3 else []
                                      for i in range(6)]}}
    out = answer_text("3IAS", now=datetime(2026, 12, 25, 18, 30,
                                           tzinfo=tz),
                      schedule=serale_sched, circolari=[], surnames={})
    assert "Vacanze natalizie" in out and "7/1/2027" in out, out
    print(">>> 3IAS serale  [Natale 25/12/2026]")
    print(out)
    print()

    # --- Ricerca orario / aule adesso / giornata / Museo T.I.M.E. ---
    out = answer_text("quando ha lezione la 2ID con Luzzana?",
                      now=lun_normale, schedule=sched_regola,
                      circolari=[], surnames={})
    assert "2ID" in out and "Luzzana (LUZZ)" in out and "lunedì" in out, out
    print(">>> quando ha lezione la 2ID con Luzzana?")
    print(out)
    print()
    out = answer_text("che classi ha Luzzana?", now=lun_normale,
                      schedule=sched_regola, circolari=[], surnames={})
    assert "classi:" in out and "2ID" in out, out
    print(">>> che classi ha Luzzana?")
    print(out)
    print()
    out = answer_text("quando fa matematica la 4MB?", now=lun_normale,
                      schedule=schedule, circolari=[], surnames={})
    assert "Matematica" in out and "lunedì" in out and "DELU" in out, out
    print(">>> quando fa matematica la 4MB?")
    print(out)
    print()
    out = answer_text("aule libere adesso",
                      now=datetime(2027, 1, 11, 12, 30, tzinfo=tz),
                      schedule=schedule, circolari=[], surnames={})
    assert "Aule libere" in out and "M3-3" in out, out
    print(">>> aule libere adesso")
    print(out)
    print()
    out = answer_text("cosa c'è oggi a scuola?", now=natale,
                      schedule=schedule, circolari=[], surnames={})
    assert "Vacanze natalizie" in out, out
    print(">>> cosa c'è oggi a scuola?  [Natale]")
    print(out)
    print()
    circ_oggi = [Circolare(
        titolo="Circ. n. 370 - 2IA-5IA-5MB cinema Capitol 19-01-2027",
        url=f"{BASE}/circolare/circ-n-370-2/",
        testo="Uscita didattica cinema. Giorno 19/01/2027."),
        Circolare(
            titolo="Circ. n. 500 - Evento Museo TIME 19-01-2027",
            url=f"{BASE}/circolare/circ-n-500-2/",
            testo="Conferenza al Museo TIME il 19/01/2027 dalle 10:00 alle 12:00.")]
    out = answer_text("cosa c'è oggi a scuola?",
                      now=datetime(2027, 1, 19, 9, 0, tzinfo=tz),
                      schedule=schedule, circolari=circ_oggi,
                      surnames={})
    assert "circ-n-370-2" in out and "Museo TIME" in out, out
    print(">>> cosa c'è oggi a scuola?  [19/1/2027]")
    print(out)
    print()
    _cache["museo_time_info"] = (time.time(),
                                 "Aperture su prenotazione.")
    out = answer_text("eventi museo time",
                      now=datetime(2027, 1, 11, 9, 0, tzinfo=tz),
                      schedule=schedule, circolari=circ_oggi,
                      surnames={})
    assert "Museo T.I.M.E." in out and "19/1/2027" in out, out
    assert "prenotazione" in out and "museo-time" in out, out
    print(">>> eventi museo time")
    print(out)
    print()
    out = answer_text("cosa c'è al museo?",
                      now=datetime(2027, 1, 11, 9, 0, tzinfo=tz),
                      schedule=schedule, circolari=[], surnames={})
    assert "Nessun evento" in out and "museo-time" in out, out
    print(">>> cosa c'è al museo?  [nessun evento]")
    print(out)
    print()
    # Museo oggi con PDF: due eventi stesso giorno, mandati tutti
    emb500 = base64.b64encode(json.dumps({
        "url": f"{BASE}/wp-content/uploads/2027/01/Circ.-n.-500-Museo.pdf",
        "title": "Circ. n. 500 Evento Museo TIME"}).encode()).decode()
    pagina500 = f"""<html><body><main>
      <h1>Circ. n. 500</h1><p>Evento Museo TIME</p>
      <iframe src="{BASE}/?pdfemb-data={emb500}"></iframe>
      <p><strong>Pubblicato:</strong> 10.01.2027</p>
    </main></body></html>"""
    circ_museo = circ_oggi + [Circolare(
        titolo="Circ. n. 501 - Laboratorio Museo TIME 19-01-2027",
        url=f"{BASE}/circolare/circ-n-501-2/",
        testo="Laboratorio al Museo TIME il 19/01/2027 "
              "dalle 14:00 alle 16:00.")]
    def _fake_fetch_museo(url):
        if "circ-n-498" in url or "circ-n-499" in url \
                or "circ-n-500" in url or "circ-n-501" in url:
            return _Resp(200, pagina500)
        if "circ-n-502" in url:
            return _Resp(200, "<main>Il contenuto della circolare "
                              "n.502 è riservato.</main>")
        return _Resp(404, "not found")
    rep = answer_reply("cosa c'è al Museo oggi?",
                       now=datetime(2027, 1, 19, 9, 0, tzinfo=tz),
                       schedule=schedule, circolari=circ_museo,
                       surnames={}, circolare_fetcher=_fake_fetch_museo,
                       pdf_downloader=lambda url: fake_pdf)
    assert len(rep.documents) == 2, rep
    assert "10:00–12:00" in rep.text and "14:00–16:00" in rep.text, rep.text
    assert "Circ. n. 500" in rep.text and "Circ. n. 501" in rep.text
    assert "link circolare" in rep.text
    print(">>> cosa c'è al Museo oggi?  [2 eventi + PDF]")
    print(rep.text)
    print("Documenti:", [d[1] for d in rep.documents])
    print()
    # Nessun evento oggi
    rep = answer_reply("cosa c'è al Museo oggi?",
                       now=datetime(2027, 1, 11, 9, 0, tzinfo=tz),
                       schedule=schedule, circolari=[],
                       surnames={}, circolare_fetcher=_fake_fetch_museo,
                       pdf_downloader=lambda url: fake_pdf)
    assert not rep.documents
    assert "Oggi non è previsto nessun evento" in rep.text, rep.text
    print(">>> cosa c'è al Museo oggi?  [nessun evento]")
    print(rep.text)
    print()
    # Evento con circolare riservata: link + mail scolastica, niente PDF
    circ_ris = [Circolare(
        titolo="Circ. n. 502 - Evento Museo TIME 19-01-2027",
        url=f"{BASE}/circolare/circ-n-502-2/",
        testo="Evento Museo TIME il 19/01/2027.")]
    rep = answer_reply("cosa c'è al Museo oggi?",
                       now=datetime(2027, 1, 19, 9, 0, tzinfo=tz),
                       schedule=schedule, circolari=circ_ris,
                       surnames={}, circolare_fetcher=_fake_fetch_museo,
                       pdf_downloader=lambda url: fake_pdf)
    assert not rep.documents, rep
    assert "riservata al personale" in rep.text, rep.text
    assert "accedi con la tua mail scolastica" in rep.text, rep.text
    assert "orario non indicato in circolare" in rep.text, rep.text
    print(">>> cosa c'è al Museo oggi?  [circolare riservata]")
    print(rep.text)
    print()

    # Museo senza prossimi: ultimo già passato (solo il più recente)
    # con PDF; giorno preciso passato dichiarato già passato.
    circ_museo_passati = [
        Circolare(titolo="Circ. n. 498 - Evento Museo TIME 05-01-2027",
                  url=f"{BASE}/circolare/circ-n-498-2/",
                  testo="Evento Museo TIME il 05/01/2027 "
                        "dalle 9:00 alle 10:00."),
        Circolare(titolo="Circ. n. 499 - Conferenza Museo TIME "
                         "08-01-2027",
                  url=f"{BASE}/circolare/circ-n-499-2/",
                  testo="Conferenza al Museo TIME il 08/01/2027 "
                        "dalle 11:00 alle 12:30.")]
    rep = answer_reply("eventi museo time",
                       now=datetime(2027, 1, 11, 9, 0, tzinfo=tz),
                       schedule=schedule,
                       circolari=circ_museo_passati, surnames={},
                       circolare_fetcher=_fake_fetch_museo,
                       pdf_downloader=lambda url: fake_pdf)
    assert "nessun prossimo evento" in rep.text, rep.text
    assert "Ultimo già passato:" in rep.text, rep.text
    assert "8/1/2027" in rep.text and "11:00–12:30" in rep.text, rep.text
    assert "Circ. n. 499" in rep.text and "link circolare" in rep.text
    assert "Circ. n. 498" not in rep.text, rep.text
    assert len(rep.documents) == 1, rep
    print(">>> eventi museo time  [ultimo già passato + PDF]")
    print(rep.text)
    print("Documenti:", [d[1] for d in rep.documents])
    print()
    rep = answer_reply("cosa c'è al Museo il 8/1/2027?",
                       now=datetime(2027, 1, 11, 9, 0, tzinfo=tz),
                       schedule=schedule,
                       circolari=circ_museo_passati, surnames={},
                       circolare_fetcher=_fake_fetch_museo,
                       pdf_downloader=lambda url: fake_pdf)
    assert "già passato:" in rep.text and "8/1/2027" in rep.text, rep.text
    assert len(rep.documents) == 1, rep
    print(">>> Museo 8/1/2027  [giorno preciso già passato]")
    print(rep.text)
    print()
    out = answer_text("cosa c'è al Museo 8 gennaio?",
                      now=datetime(2027, 1, 11, 9, 0, tzinfo=tz),
                      schedule=schedule,
                      circolari=circ_museo_passati, surnames={})
    assert "già passato:" in out and "Circ. n. 499" in out, out
    # Museo riservato già passato: link + mail scolastica, niente PDF
    rep = answer_reply("eventi museo time",
                       now=datetime(2027, 1, 20, 9, 0, tzinfo=tz),
                       schedule=schedule, circolari=circ_ris,
                       surnames={}, circolare_fetcher=_fake_fetch_museo,
                       pdf_downloader=lambda url: fake_pdf)
    assert "Ultimo già passato:" in rep.text, rep.text
    assert "19/1/2027" in rep.text, rep.text
    assert not rep.documents, rep
    assert "riservata al personale" in rep.text, rep.text
    assert "accedi con la tua mail scolastica" in rep.text, rep.text
    print(">>> eventi museo time  [ultimo passato riservato]")
    print(rep.text)
    print()

    # --- Temi evento: prossimo imminente + altre date + PDF ---
    # Open Day, EspeRiciclo, recupero, CdC, consiglio di istituto,
    # collegio, ricevimento, assemblea, scioperi. Regola Francesca:
    # solo il prossimo imminente, poi altre date e "[comando] [giorno]".
    circ_temi = [
        Circolare(titolo="Circ. n. 600 - Open Day 16 gennaio 2027",
                  url=f"{BASE}/circolare/circ-n-600-2/",
                  testo="Open Day il 16/01/2027 dalle 14:00 alle 18:30."),
        Circolare(titolo="Circ. n. 601 - Open Day 16 gennaio 2027 "
                         "integrazione presenze",
                  url=f"{BASE}/circolare/circ-n-601-2/",
                  testo="Integrazione presenze Open Day 16/01/2027."),
        Circolare(titolo="Circ. n. 602 - Open Day 30 gennaio 2027",
                  url=f"{BASE}/circolare/circ-n-602-2/",
                  testo="Open Day il 30/01/2027 dalle 9:00 alle 13:00."),
        Circolare(titolo="Circ. n. 610 - Swap Party",
                  url=f"{BASE}/circolare/circ-n-610-2/",
                  testo="Il gruppo EspeRiciclo invita: ritrovo il "
                        "20/01/2027 alle ore 14:30."),
        Circolare(titolo="Circ. n. 611 - EspeRiciclo uscita "
                         "27 gennaio 2027",
                  url=f"{BASE}/circolare/circ-n-611-2/",
                  testo="Uscita EspeRiciclo il 27/01/2027 "
                        "dalle 9:00 alle 12:00."),
        Circolare(titolo="Circ. n. 620 - Corso di recupero Matematica "
                         "- classi 2IA 2IB",
                  url=f"{BASE}/circolare/circ-n-620-2/",
                  testo="Corso di recupero Matematica il 19/01/2027 "
                        "dalle 14:30 alle 16:30 in aula 2-5."),
        Circolare(titolo="Circ. n. 621 - Corso di recupero Inglese "
                         "- classi 3MB",
                  url=f"{BASE}/circolare/circ-n-621-2/",
                  testo="Corso di recupero Inglese il 26/01/2027 "
                        "dalle 14:30 alle 15:30."),
        Circolare(titolo="Circ. n. 630 - Consigli di classe 4MB "
                         "18 gennaio 2027",
                  url=f"{BASE}/circolare/circ-n-630-2/",
                  testo="Consiglio di classe 4MB il 18/01/2027 "
                        "dalle 15:00 alle 16:00."),
        Circolare(titolo="Circ. n. 631 - Consigli di classe 5MB "
                         "19 gennaio 2027",
                  url=f"{BASE}/circolare/circ-n-631-2/",
                  testo="Consiglio di classe 5MB il 19/01/2027."),
        Circolare(titolo="Circ. n. 632 - Consigli di classe 3IA "
                         "20 gennaio 2027",
                  url=f"{BASE}/circolare/circ-n-632-2/",
                  testo="Consigli di classe 3IA il 20/01/2027 "
                        "dalle 16:00 alle 17:00."),
        Circolare(titolo="Circ. n. 640 - Consiglio di istituto "
                         "21 gennaio 2027",
                  url=f"{BASE}/circolare/circ-n-640-2/",
                  testo="Consiglio di istituto il 21/01/2027 "
                        "dalle 17:00 alle 19:00."),
        Circolare(titolo="Circ. n. 650 - Collegio docenti "
                         "22 gennaio 2027",
                  url=f"{BASE}/circolare/circ-n-650-2/",
                  testo="Collegio docenti il 22/01/2027 "
                        "dalle 14:30 alle 16:30."),
        Circolare(titolo="Circ. n. 660 - Colloqui collettivi genitori "
                         "28 gennaio 2027",
                  url=f"{BASE}/circolare/circ-n-660-2/",
                  testo="Ricevimento genitori colloqui il 28/01/2027 "
                        "dalle 15:00 alle 18:00."),
        Circolare(titolo="Circ. n. 670 - Assemblea sindacale "
                         "15 gennaio 2027",
                  url=f"{BASE}/circolare/circ-n-670-2/",
                  testo="Assemblea sindacale il 15/01/2027 "
                        "dalle 11:00 alle 13:00."),
        Circolare(titolo="Circ. n. 680 - Sciopero comparto scuola "
                         "29 gennaio 2027",
                  url=f"{BASE}/circolare/circ-n-680-2/",
                  testo="Sciopero intera giornata il 29/01/2027 "
                        "personale scuola."),
        Circolare(titolo="Circ. n. 590 - Open Day 13 dicembre 2026",
                  url=f"{BASE}/circolare/circ-n-590-2/",
                  testo="Open Day il 13/12/2026 dalle 14:00 alle 18:30."),
        Circolare(titolo="Circ. n. 591 - Swap Party",
                  url=f"{BASE}/circolare/circ-n-591-2/",
                  testo="Il gruppo EspeRiciclo invita: ritrovo il "
                        "11/12/2026 alle ore 14:30."),
    ]

    def _fake_fetch_temi(url):
        m_num = re.search(r"circ-n-(\d+)", url)
        numero = m_num.group(1) if m_num else "0"
        if numero in ("630", "640"):
            return _Resp(200, f"<main>Il contenuto della circolare "
                              f"n.{numero} è riservato.</main>")
        emb = base64.b64encode(json.dumps({
            "url": f"{BASE}/wp-content/uploads/2027/01/"
                   f"Circ.-n.-{numero}-tema.pdf",
            "title": f"Circ. n. {numero}"}).encode()).decode()
        return _Resp(200, f"""<html><body><main>
          <h1>Circ. n. {numero}</h1><p>Evento tema</p>
          <iframe src="{BASE}/?pdfemb-data={emb}"></iframe>
          <p><strong>Pubblicato:</strong> 10.01.2027</p>
        </main></body></html>""")

    def _ms(y, m, d):
        return str(int(datetime(y, m, d, 1, tzinfo=tz).timestamp()
                       * 1000))
    scioperi_fake = [
        {"id": "x1", "denominazioneSciopero": "Sciopero scuola",
         "tipologiaSciopero": {"descrizione": "singolocomparto"},
         "statoSciopero": {"descrizione": "pubblicato"},
         "dateSciopero": [{
             "data": _ms(2027, 1, 29), "interaGiornata": True,
             "sigleSindacaliCheIndicono": ["USB SCUOLA"],
             "sigleSindacaliChePartecipano": [],
             "soggettiCoinvolti": "Personale docente e ATA",
             "compartiCoinvolti": [{
                 "descrizioneComparto": "ISTRUZIONE RICERCA",
                 "descrizioneSettore": "SCUOLE",
                 "amministrazioni": []}]}]},
        {"id": "x2", "denominazioneSciopero": "Sciopero trasporti Roma",
         "tipologiaSciopero": {"descrizione": "singolaamministrazione"},
         "statoSciopero": {"descrizione": "pubblicato"},
         "dateSciopero": [{
             "data": _ms(2027, 1, 20), "interaGiornata": False,
             "periodoSciopero": "dalle 8 alle 12",
             "sigleSindacaliCheIndicono": ["USB"],
             "compartiCoinvolti": [{
                 "descrizioneComparto": "FUNZIONI LOCALI",
                 "amministrazioni": [{"descrizione": "Roma Capitale"}]}]}]},
        {"id": "x3", "denominazioneSciopero": "Sciopero scuola revocato",
         "tipologiaSciopero": {"descrizione": "singolocomparto"},
         "statoSciopero": {"descrizione": "revocato"},
         "dateSciopero": [{
             "data": _ms(2027, 1, 22), "interaGiornata": True,
             "sigleSindacaliCheIndicono": ["CGIL"],
             "compartiCoinvolti": [{
                 "descrizioneComparto": "ISTRUZIONE RICERCA",
                 "descrizioneSettore": "SCUOLE",
                 "amministrazioni": []}]}]},
        {"id": "x4", "denominazioneSciopero": "Sciopero generale",
         "tipologiaSciopero": {"descrizione": "generale"},
         "statoSciopero": {"descrizione": "pubblicato"},
         "dateSciopero": [{
             "data": _ms(2027, 2, 5), "interaGiornata": True,
             "sigleSindacaliCheIndicono": ["CGIL", "UIL"],
             "sigleSindacaliChePartecipano": [],
             "soggettiCoinvolti": "Tutto il personale",
             "compartiCoinvolti": []}]},
    ]
    temi_attesi = [
        ("open day", "16/1/2027", "14:00–18:30", "Circ. n. 600",
         "open day [giorno]", "open day 30 gennaio"),
        ("espericiclo", "20/1/2027", "dalle 14:30", "Circ. n. 610",
         "espericiclo [giorno]", "espericiclo 27 gennaio"),
        ("corsi di recupero", "19/1/2027", "Materia: Matematica",
         "Circ. n. 620", "corsi di recupero [giorno]",
         "corsi di recupero 26 gennaio"),
        ("cdc", "18/1/2027", "15:00–16:00", "Circ. n. 630",
         "cdc [giorno]", "cdc 19 gennaio"),
        ("consiglio di istituto", "21/1/2027", "17:00–19:00",
         "Circ. n. 640", "consiglio di istituto [giorno]", None),
        ("collegio docenti", "22/1/2027", "14:30–16:30",
         "Circ. n. 650", "collegio docenti [giorno]", None),
        ("ricevimento genitori", "28/1/2027", "15:00–18:00",
         "Circ. n. 660", "ricevimento genitori [giorno]", None),
        ("assemblea sindacale", "15/1/2027", "11:00–13:00",
         "Circ. n. 670", "assemblea sindacale [giorno]", None),
    ]
    for query, giorno, dettaglio, circ, istruzione, esempio in temi_attesi:
        rep = answer_reply(query, now=lun_normale, schedule=schedule,
                           circolari=circ_temi, surnames={},
                           circolare_fetcher=_fake_fetch_temi,
                           pdf_downloader=lambda url: fake_pdf)
        assert giorno in rep.text, (query, rep.text)
        assert dettaglio in rep.text, (query, rep.text)
        assert circ in rep.text and "link circolare" in rep.text, rep.text
        assert istruzione in rep.text, (query, rep.text)
        if esempio:
            assert esempio in rep.text, (query, rep.text)
        print(f">>> {query}  [prossimo imminente]")
        print(rep.text)
        print("Documenti:", [d[1] for d in rep.documents])
        print()
    # Singolare/plurale dei temi: stessa risposta. In particolare
    # "consigli di classe" (plurale) e CdC con classe indicata.
    varianti_temi = [
        ("consigli di classe", "cdc", "18/1/2027", "Circ. n. 630"),
        ("consiglio di classe", "cdc", "18/1/2027", "Circ. n. 630"),
        ("cdc", "cdc", "18/1/2027", "Circ. n. 630"),
        ("consiglio di classe 3ia", "cdc", "20/1/2027",
         "Circ. n. 632"),
        ("cdc 3IA", "cdc", "20/1/2027", "Circ. n. 632"),
        ("consigli di classe 3IA", "cdc", "20/1/2027",
         "Circ. n. 632"),
        ("consigli di istituto", "consiglio_istituto", "21/1/2027",
         "Circ. n. 640"),
        ("collegi docenti", "collegio", "22/1/2027", "Circ. n. 650"),
        ("corso di recupero", "recupero", "19/1/2027",
         "Circ. n. 620"),
        ("assemblee sindacali", "assemblea", "15/1/2027",
         "Circ. n. 670"),
        ("ricevimenti genitori", "ricevimento", "28/1/2027",
         "Circ. n. 660"),
        ("colloqui", "ricevimento", "28/1/2027", "Circ. n. 660"),
        ("colloquio", "ricevimento", "28/1/2027", "Circ. n. 660"),
        ("open days", "open_day", "16/1/2027", "Circ. n. 600"),
        ("espericicli", "espericiclo", "20/1/2027", "Circ. n. 610"),
        ("sciopero", "sciopero", "29/1/2027", "Circ. n. 680"),
        ("scioperi", "sciopero", "29/1/2027", "Circ. n. 680"),
    ]
    schedule_temi = dict(schedule)
    schedule_temi["3IA"] = {"display": "3IA",
                            "days": [[] for _ in range(6)]}
    for query, key, giorno, circ in varianti_temi:
        assert topic_event_key(query) == key, (query,
                                               topic_event_key(query))
        if key == "sciopero":
            rep = topic_event_reply(
                key, query, now=lun_normale, circolari=circ_temi,
                fetcher=_fake_fetch_temi,
                downloader=lambda url: fake_pdf,
                scioperi_data=scioperi_fake)
        else:
            rep = answer_reply(query, now=lun_normale,
                               schedule=schedule_temi,
                               circolari=circ_temi, surnames={},
                               circolare_fetcher=_fake_fetch_temi,
                               pdf_downloader=lambda url: fake_pdf)
        assert giorno in rep.text, (query, rep.text)
        assert circ in rep.text and "link circolare" in rep.text, \
            (query, rep.text)
        if "3IA" in query.upper():
            assert "3IA" in rep.text, (query, rep.text)
            assert "16:00–17:00" in rep.text, (query, rep.text)
            assert len(rep.documents) == 1, (query, rep)
        print(f">>> {query}  [variante singolare/plurale]")
        print(rep.text)
        print()
    # Open Day: solo il prossimo, integrazione stesso giorno esclusa
    rep = answer_reply("open day", now=lun_normale, schedule=schedule,
                       circolari=circ_temi, surnames={},
                       circolare_fetcher=_fake_fetch_temi,
                       pdf_downloader=lambda url: fake_pdf)
    assert len(rep.documents) == 1, rep
    assert "integrazione" not in rep.text.lower(), rep.text
    assert "30/1/2027" in rep.text, rep.text  # altre date
    # Giorno specifico e giorno senza evento
    out = answer_text("open day 30 gennaio", now=lun_normale,
                      schedule=schedule, circolari=circ_temi,
                      surnames={})
    assert "30/1/2027" in out and "Circ. n. 602" in out, out
    out = answer_text("open day 15 gennaio", now=lun_normale,
                      schedule=schedule, circolari=circ_temi,
                      surnames={})
    assert "non è previsto nessun Open Day" in out, out
    out = answer_text("espericiclo 15 gennaio", now=lun_normale,
                      schedule=schedule, circolari=circ_temi,
                      surnames={})
    assert "non è previsto nessun evento EspeRiciclo" in out, out
    print(">>> open day / espericiclo 15 gennaio  [nessun evento]")
    print(out)
    print()
    # Giorno preciso passato: evento dichiarato già passato, con PDF
    for query, giorno, circ in (
            ("open day 13 dicembre 2026", "13/12/2026", "Circ. n. 590"),
            ("espericiclo 11 dicembre 2026", "11/12/2026",
             "Circ. n. 591")):
        rep = answer_reply(query, now=lun_normale, schedule=schedule,
                           circolari=circ_temi, surnames={},
                           circolare_fetcher=_fake_fetch_temi,
                           pdf_downloader=lambda url: fake_pdf)
        assert "già passato:" in rep.text, (query, rep.text)
        assert giorno in rep.text and circ in rep.text, rep.text
        assert "link circolare" in rep.text, rep.text
        assert len(rep.documents) == 1, (query, rep)
        print(f">>> {query}  [giorno preciso già passato]")
        print(rep.text)
        print()
    out = answer_text("espericiclo ieri",
                      now=datetime(2026, 12, 12, 9, 0, tzinfo=tz),
                      schedule=schedule, circolari=circ_temi,
                      surnames={})
    assert "già passato:" in out and "11/12/2026" in out, out
    assert "Circ. n. 591" in out, out
    # CdC per classe e CdC riservata: link + mail scolastica, no PDF
    rep = answer_reply("cdc 4MB", now=lun_normale, schedule=schedule,
                       circolari=circ_temi, surnames={},
                       circolare_fetcher=_fake_fetch_temi,
                       pdf_downloader=lambda url: fake_pdf)
    assert "18/1/2027" in rep.text and "4MB" in rep.text, rep.text
    assert not rep.documents, rep
    assert "riservata al personale" in rep.text, rep.text
    assert "accedi con la tua mail scolastica" in rep.text, rep.text
    print(">>> cdc 4MB  [circolare riservata]")
    print(rep.text)
    print()
    rep = answer_reply("consiglio di istituto", now=lun_normale,
                       schedule=schedule, circolari=circ_temi,
                       surnames={}, circolare_fetcher=_fake_fetch_temi,
                       pdf_downloader=lambda url: fake_pdf)
    assert not rep.documents and "riservata" in rep.text, rep
    # Nessun evento in programma
    out = answer_text("open day", now=lun_normale, schedule=schedule,
                      circolari=[], surnames={})
    assert "Nessun Open Day in programma" in out, out
    # Scioperi: circolare scuola + Cruscotto, revocati/trasporti fuori
    rep = topic_event_reply("sciopero", "scioperi", now=lun_normale,
                            circolari=circ_temi,
                            fetcher=_fake_fetch_temi,
                            downloader=lambda url: fake_pdf,
                            scioperi_data=scioperi_fake)
    assert "29/1/2027" in rep.text, rep.text
    assert "intera giornata" in rep.text, rep.text
    assert "Proclamato da: USB SCUOLA" in rep.text, rep.text
    assert "5/2/2027" in rep.text, rep.text  # altre date (generale)
    assert "scioperi [giorno]" in rep.text, rep.text
    assert "Roma" not in rep.text and "revocato" not in rep.text, rep.text
    assert len(rep.documents) == 1, rep  # PDF circolare scuola
    print(">>> scioperi  [circolare scuola + Cruscotto]")
    print(rep.text)
    print("Documenti:", [d[1] for d in rep.documents])
    print()
    # Scioperi solo da Cruscotto (nessuna circolare scuola)
    rep = topic_event_reply("sciopero", "prossimo sciopero",
                            now=lun_normale, circolari=[],
                            scioperi_data=scioperi_fake)
    assert "29/1/2027" in rep.text and not rep.documents, rep
    assert "Cruscotto scioperi" in rep.text, rep.text
    assert "Proclamato da: USB SCUOLA" in rep.text, rep.text
    print(">>> prossimo sciopero  [solo Cruscotto]")
    print(rep.text)
    print()
    out = format_topic_event("sciopero", "scioperi 15 gennaio",
                             now=lun_normale, circolari=circ_temi,
                             scioperi_data=scioperi_fake)
    assert "non è previsto nessuno sciopero" in out, out
    out = format_topic_event("sciopero", "scioperi", now=lun_normale,
                             circolari=[], scioperi_data=[])
    assert "Nessuno sciopero della scuola in programma" in out, out
    # Fonte Cruscotto irraggiungibile: frase sito + fonte dichiarata
    def _scioperi_down(params):
        raise requests.ConnectionError("timeout simulato")
    out = format_topic_event("sciopero", "scioperi", now=lun_normale,
                             circolari=[],
                             scioperi_fetcher=_scioperi_down)
    assert SITE_DOWN in out and "Cruscotto" in out, out
    print(">>> scioperi  [Cruscotto irraggiungibile]")
    print(out)
    print()
    # Senza prossimi: ultimo già passato per ogni tema (10/2/2027,
    # dopo tutti gli eventi di prova), dichiarato tale, con PDF;
    # consiglio di istituto riservato: link + mail, niente PDF.
    dopo_eventi = datetime(2027, 2, 10, 9, 0, tzinfo=tz)
    passati_attesi = [
        ("open day", "30/1/2027", "Circ. n. 602", 1),
        ("espericiclo", "27/1/2027", "Circ. n. 611", 1),
        ("corsi di recupero", "26/1/2027", "Circ. n. 621", 1),
        ("cdc", "20/1/2027", "Circ. n. 632", 1),
        ("consiglio di istituto", "21/1/2027", "Circ. n. 640", 0),
        ("collegio docenti", "22/1/2027", "Circ. n. 650", 1),
        ("ricevimento genitori", "28/1/2027", "Circ. n. 660", 1),
        ("assemblea sindacale", "15/1/2027", "Circ. n. 670", 1),
    ]
    for query, giorno, circ, n_docs in passati_attesi:
        rep = answer_reply(query, now=dopo_eventi, schedule=schedule,
                           circolari=circ_temi, surnames={},
                           circolare_fetcher=_fake_fetch_temi,
                           pdf_downloader=lambda url: fake_pdf)
        assert "in programma" in rep.text, (query, rep.text)
        assert "Ultimo già passato:" in rep.text, (query, rep.text)
        assert giorno in rep.text and circ in rep.text, rep.text
        assert "link circolare" in rep.text, rep.text
        assert "[giorno]" in rep.text, (query, rep.text)
        assert len(rep.documents) == n_docs, (query, rep)
        print(f">>> {query}  [ultimo già passato]")
        print(rep.text)
        print("Documenti:", [d[1] for d in rep.documents])
        print()
    rep = answer_reply("consiglio di istituto", now=dopo_eventi,
                       schedule=schedule, circolari=circ_temi,
                       surnames={}, circolare_fetcher=_fake_fetch_temi,
                       pdf_downloader=lambda url: fake_pdf)
    assert "riservata al personale" in rep.text, rep.text
    assert "accedi con la tua mail scolastica" in rep.text, rep.text
    # CdC per classe senza prossimi: ultimo passato riservato
    rep = answer_reply("cdc 4MB",
                       now=datetime(2027, 1, 20, 9, 0, tzinfo=tz),
                       schedule=schedule, circolari=circ_temi,
                       surnames={}, circolare_fetcher=_fake_fetch_temi,
                       pdf_downloader=lambda url: fake_pdf)
    assert "Ultimo già passato:" in rep.text, rep.text
    assert "18/1/2027" in rep.text and "4MB" in rep.text, rep.text
    assert not rep.documents and "riservata" in rep.text, rep
    print(">>> cdc 4MB  [ultimo passato riservato]")
    print(rep.text)
    print()
    # Ultimo passato + circolare senza data visibile: entrambi detti
    circ_cdc_mista = [
        Circolare(titolo="Circ. n. 630 - Consigli di classe 4MB "
                         "18 gennaio 2027",
                  url=f"{BASE}/circolare/circ-n-630-2/",
                  testo="Consiglio di classe 4MB il 18/01/2027 "
                        "dalle 15:00 alle 16:00."),
        Circolare(titolo="Circ. n. 632 - Consigli di classe",
                  url=f"{BASE}/circolare/circ-n-632-2/",
                  testo="Il contenuto della circolare n.632 è "
                        "riservato. Consiglio di classe.")]
    out = format_topic_event("cdc", "cdc", now=dopo_eventi,
                             circolari=circ_cdc_mista)
    assert "Ultimo già passato:" in out and "18/1/2027" in out, out
    assert "data non indicata" in out and "Circ. n. 632" in out, out
    print(">>> cdc  [ultimo passato + senza data]")
    print(out)
    print()
    # Scioperi senza prossimi: ultimo passato da Cruscotto (generale
    # 5/2) e, senza dati online, ultima circolare scuola (29/1+PDF)
    rep = topic_event_reply("sciopero", "scioperi", now=dopo_eventi,
                            circolari=circ_temi,
                            fetcher=_fake_fetch_temi,
                            downloader=lambda url: fake_pdf,
                            scioperi_data=scioperi_fake)
    assert "Ultimo già passato:" in rep.text, rep.text
    assert "5/2/2027" in rep.text, rep.text
    assert "Proclamato da: CGIL, UIL" in rep.text, rep.text
    assert "Cruscotto scioperi" in rep.text, rep.text
    assert not rep.documents, rep
    print(">>> scioperi  [ultimo passato Cruscotto]")
    print(rep.text)
    print()
    rep = topic_event_reply("sciopero", "scioperi", now=dopo_eventi,
                            circolari=circ_temi,
                            fetcher=_fake_fetch_temi,
                            downloader=lambda url: fake_pdf,
                            scioperi_data=[])
    assert "Ultimo già passato:" in rep.text, rep.text
    assert "29/1/2027" in rep.text and "Circ. n. 680" in rep.text
    assert len(rep.documents) == 1, rep
    print(">>> scioperi  [ultimo passato circolare scuola + PDF]")
    print(rep.text)
    print()
    out = format_topic_event("sciopero", "scioperi 29 gennaio 2027",
                             now=dopo_eventi, circolari=circ_temi,
                             scioperi_data=scioperi_fake)
    assert "già passato:" in out and "29/1/2027" in out, out
    assert "Circ. n. 680" in out, out
    # Ultimo passato anche se il Cruscotto non risponde
    out = format_topic_event("sciopero", "scioperi", now=dopo_eventi,
                             circolari=circ_temi,
                             scioperi_fetcher=_scioperi_down)
    assert "Ultimo già passato:" in out and "29/1/2027" in out, out
    assert SITE_DOWN in out and "Cruscotto" in out, out
    print(">>> scioperi  [ultimo passato, Cruscotto giù]")
    print(out)
    print()

    # --- Email e telefoni pubblici degli uffici (verificati) ---
    contatti_attesi = [
        ("ufficio didattica", "didattica@itispaleocapa.it"),
        ("affari generali", "affarigenerali@itispaleocapa.it"),
        ("dsga", "dsga@itispaleocapa.it"),
        ("ufficio tecnico", "ufficiotecnico@itispaleocapa.it"),
        ("dirigente", "dirigente@itispaleocapa.it"),
        ("segreteria email", "bgtf010003@istruzione.it"),
        ("email scuola", "bgtf010003@istruzione.it"),
        ("pec", "bgtf010003@pec.istruzione.it"),
        ("staff didattica", "staff.didattica@itispaleocapa.it"),
        ("staff organizzazione", "staff.organizzazione@itispaleocapa.it"),
    ]
    for query, mail in contatti_attesi:
        out = answer_text(query, now=lun_normale, schedule=schedule,
                          circolari=[], surnames={})
        assert mail in out, (query, out)
    # Ufficio personale: nessuna mail pubblica verificata, non inventata
    out = answer_text("ufficio personale", now=lun_normale,
                      schedule=schedule, circolari=[], surnames={})
    assert "nessuna mail pubblica verificata" in out, out
    assert "personale@itispaleocapa.it" not in out, out
    assert "bgtf010003@istruzione.it" in out, out
    assert SCHOOL_PHONE in out, out
    assert "Uffici pubblici disponibili:" in out, out
    print(">>> ufficio personale  [mail non pubblica verificata]")
    print(out)
    print()
    out = answer_text("email uffici", now=lun_normale,
                      schedule=schedule, circolari=[], surnames={})
    assert "Email uffici" in out and "dsga@itispaleocapa.it" in out, out
    assert "personale@itispaleocapa.it" not in out, out
    print(">>> email uffici")
    print(out)
    print()
    for query in ("telefono ufficio personale",
                  "telefono ufficio didattica"):
        out = answer_text(query, now=lun_normale, schedule=schedule,
                          circolari=[], surnames={})
        assert "nessun numero diretto pubblico" in out, (query, out)
        assert SCHOOL_PHONE in out, (query, out)
    for query in ("telefono segreteria", "telefono scuola"):
        out = answer_text(query, now=lun_normale, schedule=schedule,
                          circolari=[], surnames={})
        assert "Centralino scuola: " + SCHOOL_PHONE in out, (query, out)
    out = answer_text("numeri telefono", now=lun_normale,
                      schedule=schedule, circolari=[], surnames={})
    assert "Centralino scuola: " + SCHOOL_PHONE in out, out
    out = answer_text("telefoni uffici", now=lun_normale,
                      schedule=schedule, circolari=[], surnames={})
    assert SCHOOL_PHONE in out, out
    print(">>> numeri telefono / telefoni uffici")
    print(out)
    print()
    out = answer_text("email ufficio acquisti", now=lun_normale,
                      schedule=schedule, circolari=[], surnames={})
    assert "non c'è una mail né un telefono pubblico verificato" in out, out
    # Bug live 25/12/2026: "Ufficio contabilità" da solo (e simili)
    # NON è un docente: niente "Docente ... Codice atteso UFFI".
    for query in ("Ufficio contabilità", "ufficio contabilità",
                  "email ufficio contabilità",
                  "telefono ufficio contabilità",
                  "ufficio acquisti", "ufficio cassa",
                  "orario ufficio contabilità"):
        out = answer_text(query, now=lun_normale, schedule=schedule,
                          circolari=[], surnames={})
        assert "non c'è una mail né un telefono pubblico " \
               "verificato" in out, (query, out)
        assert "bgtf010003@istruzione.it" in out, (query, out)
        assert SCHOOL_PHONE in out, (query, out)
        assert "Uffici pubblici disponibili:" in out, (query, out)
        assert "Ufficio didattica" in out, (query, out)
        assert "Docente" not in out, (query, out)
        assert "Codice" not in out, (query, out)
        assert "UFFI" not in out, (query, out)
    rep = answer_reply("Ufficio contabilità", now=lun_normale,
                       schedule=schedule, circolari=[], surnames={})
    assert not rep.photo and "Docente" not in rep.text, rep
    assert "Ufficio contabilità" in rep.text, rep
    print(">>> Ufficio contabilità  [ufficio sconosciuto, non docente]")
    print(rep.text)
    print()
    # Materia da sola (Francesca: entrambe le cose): tutti i docenti
    # e codici di quella materia + classi, e sotto il suggerimento
    # per gli orari di una classe. Mai scambiata per un cognome.
    def _sched_materie():
        def days_with(lessons):
            days = [[] for _ in range(6)]
            days[0] = lessons
            return days
        return {
            "4MB": {"display": "4MB", "days": days_with([
                Lesson("10:00", "11:00", "Matematica", ["DELU"],
                       ["Aula M3-3"], "4MB"),
                Lesson("11:00", "12:00", "Religione", ["BREN"],
                       ["Aula M3-3"], "4MB"),
                Lesson("12:00", "13:00", "Sc. Motorie", ["DERO"],
                       ["Palestra 1"], "4MB")])},
            "2ID": {"display": "2ID", "days": days_with([
                Lesson("8:00", "9:00", "Matematica", ["LUZZ"],
                       ["Aula 3-14"], "2ID"),
                Lesson("9:00", "10:00", "Religione", ["CASC"],
                       ["Aula 3-14"], "2ID"),
                Lesson("10:00", "11:00", "Italiano e", ["VITE"],
                       ["Aula 3-14"], "2ID")])},
            "3IAS": {"display": "3IAS", "serale": True,
                     "days": days_with([
                         Lesson("17:05", "18:00", "IRC", [],
                                ["Aula M3-8"], "3IAS"),
                         Lesson("18:00", "18:55", "MAT", [],
                                ["Aula M3-8"], "3IAS")])},
        }
    sched_materie = _sched_materie()
    sched_materie["3IA"] = {"display": "3IA",
                            "days": [[] for _ in range(6)]}
    # Matematica: codici + classi, cognome solo se pubblico (LUZZ),
    # MAT serale senza docente dichiarato, suggerimento sotto.
    out = answer_text("Matematica", now=lun_normale,
                      schedule=sched_materie, circolari=[],
                      surnames={"luzzana": {"LUZZ"}})
    assert "Docenti di Matematica" in out and "(2)" in out, out
    assert "<b><i>DELU</i></b>" in out and "<b><i>4MB</i></b>" in out, out
    assert "<b><i>Luzzana (LUZZ)</i></b>" in out, out
    assert "<b><i>2ID</i></b>" in out, out
    assert "Docente non indicato" in out and "MAT" in out, out
    assert "Se vuoi gli orari di una classe, scrivi:" in out, out
    assert "quando fa matematica la 4MB?" in out, out
    assert "non trovato" not in out and "Codice atteso" not in out, out
    print(">>> Matematica  [materia da sola: docenti e codici]")
    print(out)
    print()
    # Religione / IRC: tutti i docenti e codici (esempio Francesca)
    for query in ("religione", "IRC", "docenti di religione",
                  "chi insegna religione?"):
        out = answer_text(query, now=lun_normale,
                          schedule=sched_materie, circolari=[],
                          surnames={})
        assert "Docenti di Religione" in out, (query, out)
        assert "<b><i>BREN</i></b>" in out, (query, out)
        assert "<b><i>CASC</i></b>" in out, (query, out)
        assert "Docente non indicato" in out and "IRC" in out, (query, out)
        assert "quando fa religione la 4MB?" in out, (query, out)
    print(">>> religione  [tutti i docenti e codici]")
    print(out)
    print()
    # Varianti: educazione fisica/scienze motorie -> Sc. Motorie;
    # italiano -> Italiano e (troncata in orario)
    for query, code in (("educazione fisica", "DERO"),
                        ("scienze motorie", "DERO"),
                        ("italiano", "VITE")):
        out = answer_text(query, now=lun_normale,
                          schedule=sched_materie, circolari=[],
                          surnames={})
        assert f"<b><i>{code}</i></b>" in out, (query, out)
        assert f"quando fa {query} la 4MB?" in out, (query, out)
    # Il suggerimento funziona: "quando fa educazione fisica la 4MB?"
    out = answer_text("quando fa educazione fisica la 4MB?",
                      now=lun_normale, schedule=sched_materie,
                      circolari=[], surnames={})
    assert "Sc. Motorie" in out and "DERO" in out, out
    # Materia non in orario pubblico: detto breve + comandi/aiuto
    out = answer_text("francese", now=lun_normale,
                      schedule=sched_materie, circolari=[], surnames={})
    assert "non risulta nell'orario pubblico" in out, out
    assert "scrivi comandi o aiuto per leggere i comandi" \
        in out.lower(), out
    print(">>> francese  [materia non in orario pubblico]")
    print(out)
    print()
    assert "<b>matematica</b> → <i>" in AIUTO
    assert "<b>religione</b> → <i>" in AIUTO

    # Modulistica: famiglie pubblica, personale riservata
    for query in ("modulistica", "moduli", "modulistica personale",
                  "moduli personale"):
        out = answer_text(query, now=lun_normale, schedule=schedule,
                          circolari=[], surnames={})
        assert "modulistica-famiglie" in out, (query, out)
        assert "area riservata" in out, (query, out)
        assert "mail scolastica" in out, (query, out)
    print(">>> modulistica / modulistica personale")
    print(out)
    print()
    assert "<b>modulistica</b> → <i>" in AIUTO

    # --- "comandi" = elenco /aiuto; non capito con frase esatta ---
    assert answer_text("comandi", now=lun_normale,
                       schedule=schedule, circolari=[],
                       surnames={}) == AIUTO
    assert answer_reply("comandi", now=lun_normale, schedule=schedule,
                        circolari=[], surnames={}).text == AIUTO
    # /aiuto nuovo formato: ogni comando a capo, grassetto -> corsivo
    righe_comando = [r for r in AIUTO.split("\n")
                     if r.startswith("<b>") and "→ <i>" in r]
    assert len(righe_comando) >= 40, righe_comando
    for atteso in ("<b>open day</b> → <i>", "<b>espericiclo</b> → <i>",
                   "<b>corsi di recupero</b> → <i>", "<b>cdc</b> → <i>",
                   "<b>consiglio di istituto</b> → <i>",
                   "<b>collegio docenti</b> → <i>",
                   "<b>ricevimento genitori</b> → <i>",
                   "<b>assemblea sindacale</b> → <i>",
                   "<b>scioperi</b> → <i>",
                   "<b>ufficio personale</b> → <i>",
                   "<b>email uffici</b> → <i>",
                   "<b>numeri telefono</b> → <i>",
                   "<b>comandi</b> → <i>"):
        assert atteso in AIUTO, atteso
    out = answer_text("xyzzy plover qwerty", now=lun_normale,
                      schedule=schedule, circolari=[], surnames={})
    assert "scrivi comandi o aiuto per leggere i comandi" in out, out
    out = answer_text("??? 12345", now=lun_normale,
                      schedule=schedule, circolari=[], surnames={})
    assert out == CLARIFY, out
    assert "scrivi comandi o aiuto per leggere i comandi" in out, out
    print(">>> messaggio incomprensibile")
    print(out)
    print()

    # Sito lento/irraggiungibile: messaggio breve, niente tecnicismi
    _orig_get_schedule = globals()["get_schedule"]
    def _site_down():
        raise requests.ConnectionError("timeout")
    globals()["get_schedule"] = _site_down
    try:
        out = answer_text("4mb", now=lun_normale, circolari=[],
                          surnames={})
        assert out == SITE_DOWN, out
        rep = answer_reply("4mb", now=lun_normale, circolari=[],
                           surnames={})
        assert rep.text == SITE_DOWN, rep
    finally:
        globals()["get_schedule"] = _orig_get_schedule
    print(">>> sito irraggiungibile:")
    print(out)
    print()
    # --- Segnalazioni: solo all'amministratrice, anti-spam ---
    _reset_segnalazioni_for_test()
    rep = answer_reply("segnalazione la 4MB oggi era in aula M3-3",
                       now=lun_normale, schedule=schedule, circolari=[],
                       surnames={}, user_id=111,
                       user_name="Mario Rossi", username="marior")
    assert rep.text == "Grazie, segnalazione inviata a Francesca.", rep
    assert "Mario Rossi (@marior)" in rep.admin_message, rep
    assert "la 4MB oggi era in aula M3-3" in rep.admin_message, rep
    print(">>> segnalazione [inoltro solo amministratrice]")
    print(rep.text)
    print(rep.admin_message)
    print()
    rep = answer_reply("/segnalazione orario sbagliato",
                       now=lun_normale, schedule=schedule, circolari=[],
                       surnames={}, user_id=222, user_name="Anna")
    assert rep.admin_message and "orario sbagliato" in rep.admin_message
    rep = answer_reply("segnalazione", now=lun_normale,
                       schedule=schedule, circolari=[], surnames={},
                       user_id=333)
    assert not rep.admin_message and "Es. segnalazione" in rep.text, rep
    print(">>> segnalazione [senza testo: spiega]")
    print(rep.text)
    print()
    _reset_segnalazioni_for_test()
    for i in range(SEGNALAZIONE_MAX_PER_HOUR):
        rep = answer_reply(f"segnalazione prova {i}", now=lun_normale,
                           schedule=schedule, circolari=[], surnames={},
                           user_id=444, user_name="Spam")
        assert rep.admin_message, rep
    rep = answer_reply("segnalazione una di troppo", now=lun_normale,
                       schedule=schedule, circolari=[], surnames={},
                       user_id=444, user_name="Spam")
    assert not rep.admin_message and "riprova più tardi" in rep.text, rep
    print(">>> segnalazione [anti-spam]")
    print(rep.text)
    print()
    assert "<b>segnalazione + messaggio</b>" in AIUTO
    assert "ultima circolare" in AIUTO

    # --- Ultima circolare: PDF; riservata dichiarata + ultima pubblica ---
    def _fake_fetch_ultima(url):
        if "circ-n-414" in url:
            return _Resp(200, "<main>Il contenuto della circolare "
                              "n.414 è riservato.</main>")
        if "circ-n-345" in url:
            return _Resp(200, pagina_circ)
        return _Resp(404, "not found")
    circ_ultima = [
        Circolare(titolo="Circ. n. 414 - Preposti",
                  url=f"{BASE}/circolare/circ-n-414-2/"),
        Circolare(titolo="Circ. n. 345 - Corso di Matematica",
                  url=f"{BASE}/circolare/circ-n-345-2/")]
    rep = answer_reply("ultima circolare", now=lun_normale,
                       schedule=schedule, circolari=circ_ultima,
                       surnames={}, circolare_fetcher=_fake_fetch_ultima,
                       pdf_downloader=lambda url: fake_pdf)
    assert rep.documents, rep
    assert "riservata al personale" in rep.text, rep.text
    assert "accedi con la tua mail scolastica" in rep.text, rep.text
    assert "ultima pubblica" in rep.text and "345" in rep.text, rep.text
    print(">>> ultima circolare [ultima riservata + ultima pubblica PDF]")
    print(rep.text)
    print("Documenti:", [d[1] for d in rep.documents])
    print()
    rep = answer_reply("ultima circolare", now=lun_normale,
                       schedule=schedule, circolari=circ_ultima[1:],
                       surnames={}, circolare_fetcher=_fake_fetch_ultima,
                       pdf_downloader=lambda url: fake_pdf)
    assert rep.documents and "riservata" not in rep.text, rep
    print(">>> ultima circolare [pubblica, PDF]")
    print("Documenti:", [d[1] for d in rep.documents])
    print()

    # --- Sito irraggiungibile in TUTTI i flussi che leggono il sito ---
    _orig_fetch = globals()["fetch"]
    def _fetch_down(url):
        raise requests.ConnectionError("timeout simulato")
    globals()["fetch"] = _fetch_down
    _cache.pop("circolari", None)
    _cache.pop("segreteria_info", None)
    try:
        for query in ("ultime circolari", "gite",
                      "che progetti ci sono oggi?",
                      "cosa c'è oggi a scuola?",
                      "cosa c'è al Museo oggi?", "ultima circolare",
                      "open day", "espericiclo", "corsi di recupero",
                      "cdc", "consiglio di istituto",
                      "collegio docenti", "ricevimento genitori",
                      "assemblea sindacale", "scioperi"):
            out = answer_text(query, now=lun_normale,
                              schedule=schedule, circolari=None,
                              surnames={})
            assert out == SITE_DOWN, (query, out)
            print(f">>> sito giù: {query} -> {out}")
        rep = answer_reply("circolare 345", now=lun_normale,
                           schedule=schedule, circolari=[],
                           surnames={},
                           circolare_fetcher=_fetch_down,
                           pdf_downloader=lambda url: fake_pdf)
        assert rep.text == SITE_DOWN and not rep.documents, rep
        print(f">>> sito giù: circolare 345 -> {rep.text}")
        rep = answer_reply("ultima circolare", now=lun_normale,
                           schedule=schedule, circolari=circ_ultima,
                           surnames={}, circolare_fetcher=_fetch_down,
                           pdf_downloader=lambda url: fake_pdf)
        assert rep.text == SITE_DOWN and not rep.documents, rep
        print(f">>> sito giù: ultima circolare (pagine) -> {rep.text}")
        rep = answer_reply("orario 4MB", now=lun_normale, schedule={},
                           circolari=[], surnames={})
        assert rep.text == SITE_DOWN and not rep.photo, rep
        print(f">>> sito giù: orario foto -> {rep.text}")
        out = answer_text("segreteria", now=lun_normale,
                          schedule=schedule, circolari=[], surnames={})
        assert SITE_DOWN in out and "10:45–13:00" in out, out
        print(">>> sito giù: segreteria (orari verificati + avviso)")
        print(out)
        print()
    finally:
        globals()["fetch"] = _orig_fetch
        _cache.pop("circolari", None)
        _cache["segreteria_info"] = (time.time(), SEGRETERIA_FALLBACK)
    # Classe/docente inesistente
    out = answer_text("9ZZ", now=lun_normale, schedule=schedule,
                      circolari=[], surnames={})
    assert "non trovata, controlla la sigla" in out and "4MB" in out, out
    out = answer_text("4ZZ", now=lun_normale, schedule=schedule,
                      circolari=[], surnames={})
    assert "non trovata, controlla la sigla" in out, out
    print(">>> 9ZZ / 4ZZ:")
    print(out)
    print()
    out = answer_text("Sconosciuto", now=lun_normale,
                      schedule=sched_regola, circolari=[], surnames={})
    assert "non trovato, controlla il cognome" in out, out
    assert "prime 4 lettere" in out and "LUZZ" in out, out
    print(">>> docente inesistente:")
    print(out)
    print()
    # Classe inesistente in tutti i flussi: detto breve, mai inventata
    for query in ("9ZZ", "orario 9ZZ", "cdc 9ZZ",
                  "consiglio di classe 9ZZ", "consigli di classe 9ZZ",
                  "quando fa matematica la 9ZZ?",
                  "dove sta la 9ZZ tra un'ora?",
                  "a che ora esce la 9ZZ oggi?", "oggi 9ZZ",
                  "9ZZ 2 ora mercoledì", "gite 9ZZ",
                  "che progetti ci sono oggi per la 9ZZ?",
                  "corsi di recupero 9ZZ"):
        out = answer_text(query, now=lun_normale, schedule=schedule,
                          circolari=circ_temi, surnames={})
        assert "Classe <b><i>9ZZ</i></b> non trovata, controlla " \
            "la sigla. Es. <b><i>4MB</i></b>" in out, (query, out)
        assert "Scrivi comandi o aiuto per leggere i comandi." \
            in out, (query, out)
    rep = answer_reply("orario 9ZZ", now=lun_normale,
                       schedule=schedule, circolari=[], surnames={})
    assert "non trovata" in rep.text and not rep.photo, rep
    # Typo classe: suggerisce senza rispondere come se fosse giusta
    out = answer_text("4BM", now=lun_normale, schedule=schedule,
                      circolari=[], surnames={})
    assert "non trovata" in out, out
    assert "Forse intendevi <b><i>4MB</i></b>?" in out, out
    assert "Adesso" not in out, out
    print(">>> classe inesistente in tutti i flussi / typo 4BM")
    print(out)
    print()
    # Errori di battitura evidenti: "Forse intendevi...?" + risposta
    typo_attesi = [
        ("matematca", "matematica", "Docenti di Matematica",
         sched_materie),
        ("consiglio di classee", "consiglio di classe",
         "Circ. n. 630", schedule),
        ("consigli di classee 3IA", "consigli di classe 3IA",
         "Circ. n. 632", sched_materie),
        ("espericilco", "espericiclo", "Circ. n. 610", schedule),
        ("segretria", "segreteria", "10:45–13:00", schedule),
        ("ultime circolrai", "ultime circolari", "Circ. n.", schedule),
        ("circolrae 345", "circolare 345", "Circ. n. 345", schedule),
        ("modulistca", "modulistica", "modulistica-famiglie",
         schedule),
        ("comadndi", "comandi", "Aiuto PaleocapaBot", schedule),
    ]
    for query, corretto, atteso, sched in typo_attesi:
        out = answer_text(query, now=lun_normale, schedule=sched,
                          circolari=circ_temi, surnames={})
        assert out.startswith(
            f"Forse intendevi <b>{corretto}</b>?"), (query, out)
        assert atteso in out, (query, out)
        print(f">>> {query}  [typo]")
        print(out)
        print()
    # Typo cognome: suggerisce, non risponde come quel docente
    out = answer_text("Luzzna", now=lun_normale,
                      schedule=sched_materie, circolari=[],
                      surnames={"luzzana": {"LUZZ"}})
    assert "non trovato" in out and "Forse intendevi" in out, out
    assert "Luzzana" in out and "Adesso" not in out, out
    print(">>> Luzzna  [typo cognome: solo suggerimento]")
    print(out)
    print()

    # Segreteria: lunedì, giovedì (anche pomeriggio), domenica,
    # 24/12 chiusura istituto, sospensione 28/12 aperta 10-13
    _cache["segreteria_info"] = (time.time(), SEGRETERIA_FALLBACK)
    out = answer_text("segreteria", now=lun_normale,
                      schedule=schedule, circolari=[], surnames={})
    assert "10:45–13:00" in out and "orari-di-apertura" in out, out
    print(">>> segreteria  [lunedì]")
    print(out)
    print()
    out = answer_text("segreteria giovedì", now=lun_normale,
                      schedule=schedule, circolari=[], surnames={})
    assert "10:45–13:00" in out and "14:30–16:30" in out, out
    print(">>> segreteria giovedì")
    print(out)
    print()
    out = answer_text("orari segreteria",
                      now=datetime(2027, 1, 10, 9, 0, tzinfo=tz),
                      schedule=schedule, circolari=[], surnames={})
    assert "chiusa (domenica)" in out and "11/1/2027" in out, out
    print(">>> segreteria  [domenica]")
    print(out)
    print()
    out = answer_text("segreteria",
                      now=datetime(2026, 12, 24, 9, 0, tzinfo=tz),
                      schedule=schedule, circolari=[], surnames={})
    assert "chiusa (chiusura istituto)" in out, out
    assert "28/12/2026" in out and "10:00–13:00" in out, out
    print(">>> segreteria  [24/12 chiusura]")
    print(out)
    print()
    out = answer_text("segreteria domani",
                      now=datetime(2026, 12, 27, 9, 0, tzinfo=tz),
                      schedule=schedule, circolari=[], surnames={})
    assert "aperta 10:00–13:00" in out, out
    print(">>> segreteria domani  [28/12 sospensione]")
    print(out)
    print()

    # Palestra 1/2, Baskin, Fit da soli; tra un'ora; uscita; contatti
    sched_gym = _synthetic_schedule()
    sched_gym["4MB"]["days"][0].append(
        Lesson("9:00", "10:00", "Scienze Motorie", ["MOTI"],
               ["Palestra 1"], "4MB"))
    sched_gym["4MB"]["days"][0].append(
        Lesson("10:00", "11:00", "Scienze Motorie", ["MOTI"],
               ["Sp.Baskin"], "4MB"))
    for query, atteso in (("palestra 1", "Palestra 1"),
                          ("palestra 2", "Palestra 2"),
                          ("baskin", "Sp.Baskin"),
                          ("spazio baskin", "Sp.Baskin"),
                          ("palestra fit", "Palestra Fit")):
        out = answer_text(query, now=lun_normale, schedule=sched_gym,
                          circolari=[], surnames={})
        assert atteso in out, (query, out)
        print(f">>> {query}")
        print(out)
        print()
    out = answer_text("palestra 1", now=lun_normale, schedule=sched_gym,
                      circolari=[], surnames={})
    assert "Scienze Motorie" in out and "4MB" in out, out
    # Laboratorio LTO: chi c'è adesso + ora successiva, ora/giorno,
    # eventi/corsi da circolari pubbliche oggi/prossimi
    sched_lto = _synthetic_schedule()
    sched_lto["4MB"]["days"][0].append(
        Lesson("8:00", "9:00", "Laboratorio", ["LABO"],
               ["Lab. LTO"], "4MB"))
    sched_lto["4MB"]["days"][0].append(
        Lesson("9:00", "10:00", "Laboratorio", ["LABO"],
               ["LTO"], "4MB"))
    circ_lto = [
        Circolare(titolo="Circ. n. 690 - Corso in laboratorio LTO "
                         "15 gennaio 2027",
                  url=f"{BASE}/circolare/circ-n-690-2/",
                  testo="Corso nel laboratorio LTO il 15/01/2027 "
                        "dalle 14:30 alle 16:30."),
        Circolare(titolo="Circ. n. 691 - Evento LTO passato",
                  url=f"{BASE}/circolare/circ-n-691-2/",
                  testo="Evento in LTO il 10/12/2026."),
    ]
    for query in ("LTO", "laboratorio LTO", "aula LTO",
                  "chi c'è in LTO?"):
        out = answer_text(query, now=lun_normale, schedule=sched_lto,
                          circolari=circ_lto, surnames={})
        assert "LTO" in out, (query, out)
        assert "Adesso" in out and "4MB" in out, (query, out)
        assert "Ora successiva" in out, (query, out)
        assert "Eventi/corsi in LTO" in out, (query, out)
        assert "Circ. n. 690" in out and "15/1/2027" in out, \
            (query, out)
        assert "Circ. n. 691" not in out, (query, out)
        print(f">>> {query}")
        print(out)
        print()
    out = answer_text("LTO 2 ora lunedì", now=lun_normale,
                      schedule=sched_lto, circolari=circ_lto,
                      surnames={})
    assert "2ª ora" in out and "4MB" in out, out
    # LTO mai occupato in orario pubblico: detto, niente inventato
    out = answer_text("LTO", now=lun_normale, schedule=schedule,
                      circolari=[], surnames={})
    assert "non risulta occupato nell'orario pubblico" in out, out
    print(">>> LTO  [mai occupato in orario pubblico]")
    print(out)
    print()
    assert "<b>LTO</b> → <i>" in AIUTO
    # Laboratori rimossi su richiesta di Francesca: nessuna aula
    # associata, risposta generica non capito, fuori da /aiuto
    for query in ("gewiss", "geviss", "laboratorio gewiss",
                  "aula gewiss", "gewiss 2 ora lunedì",
                  "barcella", "bacella", "laboratorio Barcella",
                  "laboratorio Bacella", "orario gewiss",
                  "orario barcella"):
        out = answer_text(query, now=lun_normale, schedule=schedule,
                          circolari=[], surnames={})
        assert out == CLARIFY, (query, out)
        assert "E2-7" not in out and "Docente" not in out, (query, out)
        print(f">>> {query}  [rimosso: non capito generico]")
        print(out)
        print()
    for nome in ("gewiss", "geviss", "barcella", "bacella"):
        assert nome not in AIUTO.lower(), nome
    assert "<b>LTO</b> → <i>" in AIUTO
    # Aula libera di giorno ma occupata la sera dal serale
    # (screenshot Francesca: Aula M1-8 fino alle 18:00, poi 3MAS MAT):
    # va dichiarato esplicitamente, con orari serali reali.
    sched_aula_serale = _synthetic_schedule()
    giorni_3mas = [[] for _ in range(6)]
    giorni_3mas[0] = [
        Lesson("18:00", "18:55", "MAT", [], ["Aula M1-8"], "3MAS"),
        Lesson("19:50", "20:45", "Scienze Motorie", [],
               ["Palestra 1"], "3MAS"),
        Lesson("20:45", "21:40", "Laboratorio", [],
               ["Lab. LTO"], "3MAS"),
    ]
    sched_aula_serale["3MAS"] = {"display": "3MAS",
                                 "days": giorni_3mas, "serale": True}
    giorni_3ma = [[] for _ in range(6)]
    giorni_3ma[0] = [Lesson("12:00", "13:00", "Italiano", ["VITE"],
                            ["Aula M2-1"], "3MA")]
    sched_aula_serale["3MA"] = {"display": "3MA", "days": giorni_3ma}
    giorni_5ma = [[] for _ in range(6)]
    giorni_5ma[0] = [Lesson("8:00", "9:00", "Storia", ["STOR"],
                            ["Aula M3-5"], "5MA")]
    sched_aula_serale["5MA"] = {"display": "5MA", "days": giorni_5ma}
    out = answer_text("aule libere 3 ora meccanica", now=lun_normale,
                      schedule=sched_aula_serale, circolari=[],
                      surnames={})
    assert ("Aula M1-8</u></i> libera fino alle 18:00, poi occupata "
            "dal serale: <b><i>3MAS</i></b> MAT 18:00–18:55") in out, out
    assert ("Aula M2-1</u></i> fino alle 12:00 (ora successiva "
            "<b><i>3MA</i></b> Italiano)") in out, out
    assert ("Aula M3-5</u></i> fino a fine giornata "
            "(nessuna occupazione serale)") in out, out
    print(">>> aule libere 3 ora meccanica  [M1-8 poi serale 3MAS]")
    print(out)
    print()
    out = answer_text("aule libere adesso", now=lun_normale,
                      schedule=sched_aula_serale, circolari=[],
                      surnames={})
    assert "poi serale" in out and "3MAS" in out \
        and "18:00–18:55" in out, out
    print(">>> aule libere adesso  [poi serale]")
    print(out)
    print()
    mon_1030 = datetime(2027, 1, 11, 10, 30, tzinfo=tz)
    out = answer_text("aula M1-8", now=mon_1030,
                      schedule=sched_aula_serale, circolari=[],
                      surnames={})
    assert ("libera fino alle 18:00, poi occupata dal serale") in out, out
    assert "3MAS" in out and "corso serale" in out, out
    print(">>> aula M1-8  [libera, poi serale]")
    print(out)
    print()
    out = answer_text("aula M1-8 3 ora lunedì", now=lun_normale,
                      schedule=sched_aula_serale, circolari=[],
                      surnames={})
    assert ("Libera fino alle 18:00, poi occupata dal serale "
            "quel giorno: 18:00–18:55 MAT") in out, out
    assert "3MAS" in out, out
    print(">>> aula M1-8 3 ora lunedì  [poi serale]")
    print(out)
    print()
    for query in ("palestra 1", "LTO"):
        out = answer_text(query, now=mon_1030,
                          schedule=sched_aula_serale, circolari=[],
                          surnames={})
        assert "poi occupata dal serale" in out, (query, out)
        assert "3MAS" in out and "corso serale" in out, (query, out)
        print(f">>> {query}  [libera, poi serale]")
        print(out)
        print()
    # Occupazione aule da progetti pubblici (PON/POC/STEM/PNRR/
    # corso/laboratorio pomeridiano): solo se circolare pubblica
    # indica aula+giorno+orari. Riservata/senza orari = limite
    # dichiarato, niente inventato. Serale M1-8 resta dichiarato.
    circ_progetti = [
        Circolare(titolo="Circ. n. 700 - Progetto STEM Robotica",
                  url=f"{BASE}/circolare/circ-n-700-2/",
                  testo="Progetto STEM Robotica lunedì 11 gennaio 2027 "
                        "dalle 14:30 alle 16:30 in aula M3-3."),
        Circolare(titolo="Circ. n. 701 - PON Informatica",
                  url=f"{BASE}/circolare/circ-n-701-2/",
                  testo="Corso PON il 11/01/2027 ore 15-17 in "
                        "laboratorio LTO."),
        Circolare(titolo="Circ. n. 702 - POC Sport",
                  url=f"{BASE}/circolare/circ-n-702-2/",
                  testo="Progetto POC il 11/01/2027 dalle 14:00 alle "
                        "16:00 in Palestra 1."),
        Circolare(titolo="Circ. n. 703 - Progetto PNRR riservato "
                         "11 gennaio 2027",
                  url=f"{BASE}/circolare/circ-n-703-2/",
                  testo="Il contenuto della circolare n.703 è "
                        "riservato."),
        Circolare(titolo="Circ. n. 704 - Corso pomeridiano",
                  url=f"{BASE}/circolare/circ-n-704-2/",
                  testo="Corso pomeridiano il 11/01/2027 in aula "
                        "M3-3."),
        Circolare(titolo="Circ. n. 705 - Laboratorio pomeridiano "
                         "Meccanica",
                  url=f"{BASE}/circolare/circ-n-705-2/",
                  testo="Laboratorio pomeridiano il 11/01/2027 dalle "
                        "14:30 alle 16:30 in aula M1-8."),
    ]
    # Aula libera a 3ª ora ma occupata da progetto prima del
    # serale: libera fino alle 14:30, poi progetto (non serale).
    out = answer_text("aule libere 3 ora meccanica", now=lun_normale,
                      schedule=sched_aula_serale,
                      circolari=circ_progetti, surnames={})
    assert ("Aula M1-8</u></i> libera fino alle 14:30, poi occupata "
            "da progetto pubblico: 14:30–16:30") in out, out
    assert "Laboratorio pomeridiano Meccanica" in out, out
    assert "Circ. n. 705" in out and "circ-n-705-2" in out, out
    assert "non verificabile" in out and "Circ. n. 703" in out, out
    assert "Circ. n. 704" in out, out
    print(">>> aule libere 3 ora meccanica  [poi progetto, prima serale]")
    print(out)
    print()
    # Pomeriggio alle 15: M3-3 occupata da STEM, esclusa dalle
    # libere ed elencata con nome/orari/circolare; M1-8 occupata
    # dal laboratorio pomeridiano, niente "libera fino alle 18".
    out = answer_text("aule libere alle 15 meccanica", now=lun_normale,
                      schedule=sched_aula_serale,
                      circolari=circ_progetti, surnames={})
    assert "Occupate da progetti pubblici" in out, out
    assert ("Aula M3-3</u></i> occupata 14:30–16:30 "
            "<b>Progetto STEM Robotica</b>") in out, out
    assert "Circ. n. 700" in out and "circ-n-700-2" in out, out
    assert "Aula M1-8</u></i> occupata 14:30–16:30" in out, out
    assert "libera fino alle 18:00" not in out, out
    print(">>> aule libere alle 15 meccanica  [occupate da progetti]")
    print(out)
    print()
    # Aule libere adesso alle 15: anche Palestra 1 e LTO occupate.
    out = answer_text("aule libere adesso",
                      now=datetime(2027, 1, 11, 15, 0, tzinfo=tz),
                      schedule=sched_aula_serale,
                      circolari=circ_progetti, surnames={})
    assert "Palestra 1</u></i> occupata 14:00–16:00" in out, out
    assert "POC Sport" in out and "Circ. n. 702" in out, out
    assert "Laboratorio LTO</u></i> occupata 15:00–17:00" in out, out
    assert "PON Informatica" in out and "Circ. n. 701" in out, out
    print(">>> aule libere adesso  [15:00, progetti occupano]")
    print(out)
    print()
    # Chi c'è in aula adesso / più tardi / a ora precisa.
    out = answer_text("aula M3-3",
                      now=datetime(2027, 1, 11, 15, 0, tzinfo=tz),
                      schedule=sched_aula_serale,
                      circolari=circ_progetti, surnames={})
    assert ("Adesso: occupata da progetto pubblico 14:30–16:30 "
            "<b>Progetto STEM Robotica</b>") in out, out
    assert "Circ. n. 700" in out, out
    print(">>> aula M3-3  [15:00, occupata da progetto STEM]")
    print(out)
    print()
    out = answer_text("aula M3-3", now=mon_1030,
                      schedule=sched_aula_serale,
                      circolari=circ_progetti, surnames={})
    assert "Poi occupata da progetto pubblico 14:30–16:30" in out, out
    assert out.index("Poi occupata da progetto") < \
        out.index("Ora successiva"), out
    print(">>> aula M3-3  [10:30, poi progetto]")
    print(out)
    print()
    out = answer_text("aula M3-3 alle 15:30", now=lun_normale,
                      schedule=sched_aula_serale,
                      circolari=circ_progetti, surnames={})
    assert ("alle 15:30: occupata da progetto pubblico "
            "14:30–16:30") in out, out
    print(">>> aula M3-3 alle 15:30  [occupata da progetto]")
    print(out)
    print()
    # Palestra e LTO occupate da progetto adesso.
    out = answer_text("palestra 1",
                      now=datetime(2027, 1, 11, 15, 0, tzinfo=tz),
                      schedule=sched_aula_serale,
                      circolari=circ_progetti, surnames={})
    assert ("Adesso: occupata da progetto pubblico 14:00–16:00 "
            "<b>POC Sport</b>") in out, out
    assert "Circ. n. 702" in out, out
    print(">>> palestra 1  [15:00, occupata da POC]")
    print(out)
    print()
    out = answer_text("LTO",
                      now=datetime(2027, 1, 11, 15, 30, tzinfo=tz),
                      schedule=sched_aula_serale,
                      circolari=circ_progetti, surnames={})
    assert ("Adesso: occupata da progetto pubblico 15:00–17:00 "
            "<b>PON Informatica</b>") in out, out
    assert out.count("Circ. n. 701") == 1, out  # niente duplicato
    print(">>> LTO  [15:30, occupato da PON]")
    print(out)
    print()
    # Senza progetti quel giorno: serale M1-8 come prima.
    out = answer_text("aule libere 3 ora meccanica", now=lun_normale,
                      schedule=sched_aula_serale, circolari=[],
                      surnames={})
    assert ("Aula M1-8</u></i> libera fino alle 18:00, poi occupata "
            "dal serale: <b><i>3MAS</i></b> MAT 18:00–18:55") in out, out
    out = answer_text("dove sta la 4MB tra un'ora?", now=lun_normale,
                      schedule=schedule, circolari=[], surnames={})
    assert "Tra un'ora (09:30)" in out and "Meccanica" in out, out
    print(">>> dove sta la 4MB tra un'ora?")
    print(out)
    print()
    out = answer_text("dove sta la 4MB tra 2 ore?",
                      now=datetime(2027, 1, 11, 8, 30, tzinfo=tz),
                      schedule=schedule, circolari=[], surnames={})
    assert "Tra 2 ore (10:30)" in out, out
    out = answer_text("a che ora esce la 4MB oggi?", now=lun_normale,
                      schedule=schedule, circolari=[], surnames={})
    assert "esce oggi alle 11:00" in out and "DELU" in out, out
    print(">>> a che ora esce la 4MB oggi?")
    print(out)
    print()
    out = answer_text("telefono scuola", now=lun_normale,
                      schedule=schedule, circolari=[], surnames={})
    assert "035 319388" in out, out
    print(">>> telefono scuola")
    print(out)
    print()
    out = answer_text("indirizzo scuola", now=lun_normale,
                      schedule=schedule, circolari=[], surnames={})
    assert "Via Mauro Gavazzeni 29, 24125 Bergamo" in out, out
    print(">>> indirizzo scuola")
    print(out)
    print()
    for esempio in ("palestra 1", "baskin", "tra un'ora",
                    "a che ora esce", "telefono scuola",
                    "indirizzo scuola", "segreteria",
                    "circolare 345", "Museo", "aule libere adesso",
                    "quando ha lezione", "che classi ha",
                    "c'è scuola oggi", "quando riprendono",
                    "campanella", "che ora è a scuola",
                    "open day", "espericiclo", "corsi di recupero",
                    "cdc", "consiglio di istituto",
                    "collegio docenti", "ricevimento genitori",
                    "assemblea sindacale", "scioperi",
                    "ufficio personale", "email uffici",
                    "numeri telefono", "comandi"):
        assert esempio in AIUTO, esempio

    # Campanella / che ora è a scuola
    out = answer_text("quando suona la campanella?", now=lun_normale,
                      schedule=schedule, circolari=[], surnames={})
    assert "Campanella alle 9:00" in out and "30 min" in out, out
    print(">>> quando suona la campanella?  [lunedì 8:30]")
    print(out)
    print()
    out = answer_text("che ora è a scuola?", now=lun_normale,
                      schedule=schedule, circolari=[], surnames={})
    assert "08:30" in out and "1ª ora (8:00–9:00)" in out, out
    print(">>> che ora è a scuola?  [lunedì 8:30]")
    print(out)
    print()
    out = answer_text("che ora è a scuola?",
                      now=datetime(2027, 1, 11, 18, 30, tzinfo=tz),
                      schedule=schedule, circolari=[], surnames={})
    assert "2ª ora serale (18:00–18:55)" in out, out
    print(">>> che ora è a scuola?  [serale 18:30]")
    print(out)
    print()
    out = answer_text("quando suona la campanella?",
                      now=datetime(2026, 12, 25, 9, 30, tzinfo=tz),
                      schedule=schedule, circolari=[], surnames={})
    assert "Vacanze natalizie" in out, out
    print(">>> quando suona la campanella?  [Natale]")
    print(out)
    print()
    out = answer_text("che ora è a scuola?",
                      now=datetime(2027, 1, 11, 15, 30, tzinfo=tz),
                      schedule=schedule, circolari=[], surnames={})
    assert "fuori orario" in out, out
    print(">>> che ora è a scuola?  [fuori orario]")
    print(out)
    print()
    if pdf_file:
        with open(pdf_file, "rb") as fh:
            real = parse_orario_pdf(fh.read())
        real_bytes = open(pdf_file, "rb").read()
        if serale_file:
            srooms = (parse_serale_rooms(open(serale_aule_file, "rb").read())
                      if serale_aule_file else {})
            serale_bytes = open(serale_file, "rb").read()
            _cache["serale_pdf_bytes"] = (time.time(), serale_bytes)
            serale_sched = parse_serale_pdf(serale_bytes, srooms)
            real.update(serale_sched)
            print(f"Classi serali pubbliche: {sorted(serale_sched)}")
            print(f"Aule assegnate serale: {srooms}")
            print()
        for cls in ("4MB", "1EA"):
            img = render_class_image(cls, schedule=real, pdf_bytes=real_bytes)
            assert img.photo, img.text
            out = f"/tmp/orario-{cls}.png"
            with open(out, "wb") as fh:
                fh.write(img.photo)
            import struct
            width, height = struct.unpack(">II", img.photo[16:24])
            print(f"Foto orario {cls}: {out} {width}x{height} "
                  f"{len(img.photo) // 1024} KB, didascalia: {img.caption!r}")
        print(f"PDF reale: {len(real)} classi parsate: "
              + ", ".join(sorted(real)[:8]) + ", ...")
        print()
        # Cognomi dall'Orario Aule pubblico (se fornito)
        smap = {}
        if aule_file:
            with open(aule_file, "rb") as fh:
                smap = surname_code_map(real, parse_aule_pdf(fh.read()))
            print(f"Cognomi docente ricavati dall'Orario Aule: {len(smap)} "
                  f"(es. Zanotti={sorted(smap.get('zanotti', []))}, "
                  f"Vitali={sorted(smap.get('vitali', []))}, "
                  f"Luzzana={sorted(smap.get('luzzana', []))})")
            covered = set().union(*smap.values()) if smap else set()
            total_codes = set(teacher_index(real))
            print(f"Codici docente coperti da cognome: {len(covered)} "
                  f"su {len(total_codes)}; senza cognome: "
                  f"{len(total_codes - covered)} "
                  f"{sorted(total_codes - covered)}")
            print()
            # Foto orario docente per tutti i cognomi ricavati (qui 3 esempi)
            for query in ("orario Luzzana", "orario Barbera",
                          "orario Zanotti", "orario Vitali",
                          "orario ZANO", "orario Corna",
                          "orario Sconosciuto"):
                rep = answer_reply(query, schedule=real, surnames=smap)
                if rep.photo:
                    name = query.split()[-1]
                    out = f"/tmp/orario-docente-{name}.png"
                    with open(out, "wb") as fh:
                        fh.write(rep.photo)
                    import struct
                    width, height = struct.unpack(">II", rep.photo[16:24])
                    print(f">>> {query}: foto {out} {width}x{height} "
                          f"{len(rep.photo) // 1024} KB, "
                          f"didascalia: {rep.caption!r}")
                else:
                    print(f">>> {query}: testo: {rep.text}")
            print()
        print(format_orario("4MB", "lunedi", schedule=real))
        print()
        for query, when in [
                ("4mb", datetime(2027, 1, 11, 9, 30, tzinfo=tz)),
                ("1EA", datetime(2027, 1, 12, 7, 30, tzinfo=tz)),
                ("3TA", datetime(2027, 1, 9, 13, 30, tzinfo=tz)),
                ("ZANO", datetime(2027, 1, 11, 9, 30, tzinfo=tz)),
                ("VITE", datetime(2027, 1, 11, 17, 0, tzinfo=tz)),
                ("Vitali", datetime(2027, 1, 11, 9, 30, tzinfo=tz)),
                ("4mb", datetime(2027, 1, 10, 10, 0, tzinfo=tz))]:
            print(answer_text(query, now=when, schedule=real,
                              circolari=[], surnames=smap))
            print()

        # Circolare reale nota: Circ. 370 cinema 19/01/2027
        circ370 = [Circolare(
            titolo="Circ. n. 370 - 2IA-5IA-5MB. Visione film SE DOMANI "
                   "NON TORNO, cinema Capitol Bergamo_19-01-2027",
            url=f"{BASE}/circolare/circ-n-370-2/",
            testo="Uscita didattica cinema Capitol. Classi 2IA 5IA 5MB. "
                  "Giorno 19/01/2027.")]
        mon = datetime(2027, 1, 11, 9, 30, tzinfo=tz)  # lunedì
        # Materia da sola su orario reale: matematica e religione
        for query, attesi in (("matematica", ("DELU", "LUZZ")),
                              ("religione", ("BREN", "CASC", "FUMA"))):
            out = answer_text(query, now=mon, schedule=real,
                              circolari=[], surnames=smap)
            assert f"Docenti di {query.capitalize()}" in out, out
            for code in attesi:
                assert code in out, (query, code, out)
            assert f"quando fa {query} la 4MB?" in out, out
            print(f">>> {query}  [orario reale: docenti e codici]")
            print(out)
            print()
        battery = [
            ("dove sta la 4MB?", mon),
            ("dove si trova la classe 4 mb adesso", mon),
            ("dove sta il prof Zanotti?", mon),
            ("Luzzana", mon),
            ("Barbera", mon),
            ("Luzzana 1 ora lunedì", mon),
            ("Luzzana lunedì 1 ora", mon),
            ("dove va la Luzzana lunedì alla prima ora?", mon),
            ("Barbera 3 ora martedì", mon),
            ("4MB 2 ora venerdì", mon),
            ("5mb 2 ora mercoledì", mon),
            ("Luzzana 1 ora", mon),
            ("3IAS 2 ora serale lunedì", mon),
            ("aula M3-3", mon),
            ("chi c'è in aula 2-5?", mon),
            ("aula I2-3 3 ora lunedì", mon),
            ("oggi 4MB", mon),
            ("domani 5MB", mon),
            ("lunedì 4MB", mon),
            ("oggi Luzzana", mon),
            ("palestra libera", mon),
            ("palestre libere 3 ora", mon),
            ("quale classe esce prima oggi?", mon),
            ("chi esce prima domani?", mon),
            ("chi esce prima in meccanica?", mon),
            ("3IAS", datetime(2027, 1, 11, 18, 30, tzinfo=tz)),
            ("1AS", datetime(2027, 1, 11, 17, 30, tzinfo=tz)),
            ("aule libere serale 2 piano elettrotecnica",
             datetime(2027, 1, 11, 18, 30, tzinfo=tz)),
            ("aule libere 4 ora serale 1 piano meccanica",
             datetime(2027, 1, 11, 9, 30, tzinfo=tz)),
            ("aule libere alle 19 2 piano meccanica",
             datetime(2027, 1, 11, 9, 30, tzinfo=tz)),
            ("aule libere 1 piano sede", mon),
            ("aule libere 2 piano sede", mon),
            ("che aule sono libere al primo piano della sede?", mon),
            ("aule libere 1 piano informatica", mon),
            ("aule libere 4 ora 1 piano sede", mon),
            ("aule libere quarta ora primo piano informatica", mon),
            ("domani alla quarta ora che aule sono libere in "
             "informatica primo piano?", mon),
            ("aule libere alle 11 2 piano meccanica", mon),
            ("aule libere piano terra tessile", mon),
            ("aule libere 1 piano tessile", mon),
            ("aule libere piano terra informatica", mon),
            ("aule libere piano terra meccanica", mon),
            ("aule libere 1 piano meccanica", mon),
            ("aule libere piano terra elettrotecnica", mon),
            ("aule libere 1 piano elettrotecnica", mon),
            ("aule libere piano terra sede", mon),
            ("aule libere 3 piano sede", mon),
            ("ultime circolari", mon),
            ("uscite della 2IA", mon),
            ("2IA", datetime(2027, 1, 19, 9, 30, tzinfo=tz)),
            ("che progetti ci sono oggi?",
             datetime(2027, 1, 19, 9, 30, tzinfo=tz)),
            ("progetti domani", datetime(2027, 1, 18, 9, 30, tzinfo=tz)),
            ("progetti 5MB", datetime(2027, 1, 19, 9, 30, tzinfo=tz)),
            ("che progetti ci sono oggi?", mon),
            ("che tempo fa oggi?", mon),
        ]
        for query, when in battery:
            print(f">>> {query}  [{when:%a %d/%m/%Y %H:%M}]")
            circ = circ370 if when.year == 2027 or "uscite" in query else []
            print(answer_text(query, now=when, schedule=real,
                              circolari=circ, surnames=smap))
            print()
    print("Dry-run OK: circolari, PDF circolare per numero, gite, dove-sta classe/docente con ora "
          "successiva, docente/classe a ora+giorno precisi, aule libere, "
          "progetti, uscite di oggi, chi c'è in aula, giornata in testo, "
          "palestra libera, chi esce prima, statistiche solo amministratrice, "
          "riscoperta link PDF, segnalazioni, ultima circolare, "
          "sito irraggiungibile in tutti i flussi e linguaggio "
          "naturale funzionano.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="PaleocapaBot")
    parser.add_argument("--dry-run", action="store_true",
                        help="testa il parsing senza token Telegram")
    parser.add_argument("--pdf-file", default="",
                        help="PDF orario classi locale per il dry-run")
    parser.add_argument("--now", default="",
                        help="data/ora simulata ISO, es. 2027-01-11T09:30")
    parser.add_argument("--query", default="",
                        help="messaggio da simulare, es. '4mb' o 'ZANO'")
    parser.add_argument("--aule-file", default="",
                        help="PDF orario aule locale per il dry-run")
    parser.add_argument("--serale-file", default="",
                        help="PDF orario classi serale locale per il dry-run")
    parser.add_argument("--serale-aule-file", default="",
                        help="PDF assegnazione aule serale locale")
    parser.add_argument("--image-out", default="",
                        help="dove salvare la foto se la risposta è un'immagine")
    parser.add_argument("--discover", action="store_true",
                        help="mostra i link PDF riscoperti ora dal sito "
                             "pubblico (classi/aule/serale), senza token")
    args = parser.parse_args()
    if args.discover:
        for key, urls in discover_sources().items():
            print(f"{key}:")
            for url in urls:
                print(f"  {url}")
            if not urls:
                print("  (nessuno)")
    elif args.query:
        tz = ZoneInfo("Europe/Rome")
        when = (datetime.fromisoformat(args.now).replace(tzinfo=tz)
                if args.now else datetime.now(tz))
        sched = None
        raw = None
        if args.pdf_file:
            with open(args.pdf_file, "rb") as fh:
                raw = fh.read()
            sched = parse_orario_pdf(raw)
        reply = answer_reply(args.query, now=when, schedule=sched,
                             pdf_bytes=raw)
        if reply.photo:
            out = args.image_out or "/tmp/orario-foto.png"
            with open(out, "wb") as fh:
                fh.write(reply.photo)
            print(f"[foto salvata in {out}, {len(reply.photo) // 1024} KB]")
            print(reply.caption)
        else:
            print(reply.text)
    elif args.dry_run:
        dry_run(args.pdf_file, args.aule_file, args.serale_file,
                args.serale_aule_file)
    else:
        run_bot()
