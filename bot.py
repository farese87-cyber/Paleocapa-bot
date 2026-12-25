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
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

BASE = "https://www.itispaleocapa.edu.it"
USER_AGENT = "PaleocapaBot/0.1 (bot Telegram di prova; dati pubblici Paleocapa)"
TIMEOUT = 20

# Pagine pubbliche note / probabili del sito WordPress della scuola.
# Il bot le prova in ordine e usa la prima che risponde con link utili.
CIRCOLARI_URLS = [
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
        href = urljoin(page_url, a["href"])
        if "/circolare/" not in href:
            continue
        # Evita link pdf=true duplicati: preferisci la pagina della circolare.
        href = href.split("?")[0]
        title = clean(a.get_text(" "))
        if not title or len(title) < 4:
            # Cerca un titolo vicino (h2/h3/article)
            parent = a.find_parent(["article", "li", "div"])
            if parent:
                heading = parent.find(["h1", "h2", "h3", "h4"])
                title = clean(heading.get_text(" ")) if heading else ""
        if not title:
            slug = urlparse(href).path.rstrip("/").split("/")[-1]
            title = slug.replace("-", " ").title()
        # Data vicino al link, se presente
        data = ""
        parent = a.find_parent(["article", "li", "div"])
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
        for url in CIRCOLARI_URLS:
            try:
                items = parse_circolari_html(fetch(url).text, url)
            except Exception:
                continue
            for it in items:
                all_items.setdefault(it.url, it)
            if len(all_items) >= 10:
                break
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
    except Exception:
        c.testo = ""
    return c.testo


def format_circolari(items: list[Circolare], limit: int = 10) -> str:
    if not items:
        return ("Non ho trovato circolari pubbliche sul sito in questo momento.\n"
                f"Controlla qui: {BASE}/circolari/")
    lines = ["Ultime circolari pubbliche Paleocapa:"]
    for c in items[:limit]:
        data = f" ({c.data})" if c.data else ""
        lines.append(f"• {c.titolo}{data}\n{c.url}")
    return "\n".join(lines)


def normalise_class(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", raw or "").upper()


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
        dove = f" per la {classe}" if classe else ""
        return (f"Nessuna uscita/gita trovata nelle ultime circolari pubbliche{dove}.\n"
                "Attenzione: alcune uscite sono comunicate solo in circolari riservate "
                "o sul registro, quindi qui potrei non vederle.")
    lines = ["Uscite / gite dalle circolari pubbliche:"]
    for c in gite[:10]:
        classi = ", ".join(extract_classes(c.titolo + " " + c.testo)[:8])
        dates = sorted(extract_dates(c.titolo + " " + c.testo))
        quando = ""
        if dates:
            quando = "\nGiorno: " + ", ".join(
                d.strftime("%d/%m/%Y") for d in dates[:4])
        lines.append(f"• {c.titolo}" + (f"\nClassi: {classi}" if classi else "")
                     + quando + f"\n{c.url}")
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
    return " / ".join(lesson.rooms) if lesson.rooms else "aula non indicata"


def _teacher_text(lesson: Lesson) -> str:
    return "+".join(lesson.teachers)


def lesson_line(lesson: Lesson, *, classe: bool = False,
                docente: bool = True) -> str:
    parts = [f"{lesson.start}–{lesson.end} {lesson.subject}"]
    if classe:
        parts.append(f"classe {lesson.classe}")
    if docente and lesson.teachers:
        parts.append(f"con {_teacher_text(lesson)}")
    parts.append(_room_text(lesson))
    return " · ".join(parts)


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
                  classe: bool = False, docente: bool = True) -> list[str]:
    """Blocchi Adesso / Ora successiva per una settimana tipo (lun-sab)."""
    wd = now.weekday()
    minute = now.hour * 60 + now.minute
    lines: list[str] = []
    current: list[Lesson] = []
    if wd <= 5:
        current = [l for l in days[wd]
                   if l.start_min <= minute < l.end_min]
    if current:
        head = f"Adesso ({current[0].start}–{current[0].end}):"
        if len(current) == 1:
            lines.append(head + " " + lesson_line(
                current[0], classe=classe, docente=docente).split(" ", 1)[1])
        else:
            lines.append(head)
            for lesson in current:
                lines.append("• " + lesson_line(
                    lesson, classe=classe, docente=docente).split(" ", 1)[1])
        after = max(l.end_min for l in current) - 1
        nxt = _next_lesson(days, now, after_min=after)
    else:
        if wd == 6:
            lines.append("Adesso: oggi è domenica, niente lezioni.")
        elif not days[wd]:
            lines.append(f"Adesso: oggi ({DAYS_IT[wd].lower()}) niente "
                         "lezioni nell'orario ufficiale.")
        elif minute < days[wd][0].start_min:
            lines.append("Adesso: le lezioni non sono ancora iniziate.")
        elif minute >= days[wd][-1].end_min:
            lines.append(f"Adesso: le lezioni di oggi sono finite "
                         f"alle {days[wd][-1].end}.")
        else:
            prev = [l for l in days[wd] if l.end_min <= minute]
            nxt_today = [l for l in days[wd] if l.start_min > minute]
            gap = ""
            if prev and nxt_today:
                gap = (f" (pausa/ora libera tra le "
                       f"{max(l.end for l in prev)} e le {nxt_today[0].start})")
            lines.append(f"Adesso: nessuna lezione in corso{gap}.")
        nxt = _next_lesson(days, now)
    if nxt:
        offset, first = nxt
        # Tutte le lezioni che iniziano a quell'ora quel giorno
        group_day = (now + timedelta(days=offset)).weekday()
        group = [l for l in days[group_day]
                 if l.start_min == first.start_min]
        label = "Ora successiva" if current else "Prossima lezione"
        when = "" if offset == 0 else f"{_when_label(offset, now)} "
        head = f"{label} ({when}{first.start}–{first.end}):"
        if len(group) == 1:
            lines.append(head + " " + lesson_line(
                group[0], classe=classe, docente=docente).split(" ", 1)[1])
        else:
            lines.append(head)
            for lesson in group:
                lines.append("• " + lesson_line(
                    lesson, classe=classe, docente=docente).split(" ", 1)[1])
    else:
        lines.append("Ora successiva: nessuna altra lezione in settimana "
                     "nell'orario ufficiale.")
    return lines


FOOTER_ORARIO = ("Secondo l'orario ufficiale pubblicato: variazioni, "
                 "sostituzioni, festività/sospensioni e uscite del giorno "
                 "possono cambiare aula o docente.")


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
        return ("Non riesco a leggere il PDF pubblico dell'orario classi "
                f"in questo momento.\nPagina: {BASE}/orario-classi/")
    entry, matches = find_class_entry(schedule, classe)
    if entry is None:
        if matches:
            opts = ", ".join(schedule[m]["display"] for m in matches)
            return f"Quale classe intendi? Possibilità: {opts}. Scrivi la sigla completa."
        return (f"Classe {normalise_class(classe)} non trovata nell'orario "
                "ufficiale.\nScrivi la sigla così: 4MB, 1EA, 3TA.")
    lines = [f"📍 {entry['display']} — {DAYS_IT[now.weekday()] if now.weekday() <= 5 else 'Domenica'} "
             f"{now:%H:%M}"]
    if entry.get("serale"):
        lines.append("Corso serale IdA (Lun–Ven 17:05–22:35): aula "
                     "assegnata dal PDF pubblico; docente non indicato "
                     "nell'orario pubblico serale.")
    lines += _outing_banner(entry["display"], now, circolari)
    lines += _now_and_next(entry["days"], now)
    lines.append(FOOTER_ORARIO)
    return "\n".join(lines)


def format_orario(classe: str, giorno: str = "",
                  now: datetime | None = None,
                  schedule=None, pdf_url: str = "") -> str:
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    if not re.fullmatch(r"[1-5][A-Za-z]{2,3}", (classe or "").strip()):  # anche serali 1AS/3EAS
        return "Scrivi la classe così: /orario 4MB  oppure  /orario 4MB lunedi"
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not schedule:
        return ("Non riesco a leggere il PDF pubblico dell'orario classi "
                f"in questo momento.\nPagina: {BASE}/orario-classi/")
    entry, matches = find_class_entry(schedule, classe)
    if entry is None:
        if matches:
            opts = ", ".join(schedule[m]["display"] for m in matches)
            return f"Quale classe intendi? Possibilità: {opts}. Scrivi la sigla completa."
        return (f"Classe {normalise_class(classe)} non trovata nell'orario "
                f"ufficiale.\nPDF completo: {pdf_url}")
    day_idx = parse_day(giorno, now) if giorno else None
    if giorno and day_idx is None:
        return ("Giorno non capito. Scrivi per esempio: /orario 4MB lunedi, "
                "/orario 4MB oggi, /orario 4MB domani")
    if day_idx == 6:
        return (f"📚 {entry['display']} — Domenica\n"
                "Niente lezioni la domenica.\n"
                f"Per lunedì scrivi: /orario {entry['display']} lunedi")
    if day_idx is not None:
        # Giornata singola in testo breve ora per ora ("oggi 4MB"):
        # inolrabile senza immagine, ore libere incluse.
        lines = [f"📚 {entry['display']} — {DAYS_IT[day_idx]}"]
        lines += _day_text_lines(entry["days"], day_idx,
                                 bool(entry.get("serale")))
        lines.append(FOOTER_ORARIO)
        return "\n".join(lines)
    lines = [f"📚 Orario {entry['display']}"]
    for idx in range(6):
        lines.append("")
        lines.append(DAYS_IT[idx])
        lessons = entry["days"][idx]
        if not lessons:
            lines.append("Niente lezioni")
        for lesson in lessons:
            lines.append(lesson_line(lesson))
    if pdf_url:
        lines.append("")
        lines.append(f"PDF completo: {pdf_url}")
    lines.append("Materie e docenti come nel PDF ufficiale (codici docente).")
    return "\n".join(lines)


@dataclass
class Reply:
    text: str = ""
    photo: bytes | None = None
    caption: str = ""


def render_class_image(classe: str, schedule=None, pdf_url: str = "",
                       pdf_bytes: bytes | None = None) -> Reply:
    """Foto Telegram della pagina orario della classe, ritagliata sulla
    tabella (alta risoluzione, leggibile su telefono)."""
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not schedule:
        return Reply(text="Non riesco a leggere il PDF pubblico dell'orario "
                          f"classi in questo momento.\nPagina: {BASE}/orario-classi/")
    entry, matches = find_class_entry(schedule, classe)
    if entry is None:
        if matches:
            opts = ", ".join(schedule[m]["display"] for m in matches)
            return Reply(text=f"Quale classe intendi? Possibilità: {opts}. "
                              "Scrivi la sigla completa, es. orario 4MB")
        return Reply(text=f"Classe {normalise_class(classe)} non trovata "
                          "nell'orario ufficiale.\nScrivi per esempio: "
                          "orario 4MB, orario 1EA, orario 3TA")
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
    caption = f"Orario {entry['display']}"
    if serale:
        caption += ("\nCorso serale IdA: docente non indicato "
                    f"nell'orario pubblico.\nPDF: {SERALE_URL}")
    elif pdf_url:
        caption += f"\nPDF completo: {pdf_url}"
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
    return (f"Per il cognome «{raw.title()}» ci sono più codici "
            f"compatibili nell'orario ufficiale: "
            f"{', '.join(candidates)}.\n"
            "Il codice docente sono le prime 4 lettere del cognome "
            "(Luzzana → LUZZ); con omonimi è 3 lettere del cognome + "
            "iniziale del nome. Dimmi l'iniziale del nome (es. "
            f"«{raw.title()} M») oppure scrivi il codice esatto "
            f"(es. orario {candidates[0]}).")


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
            return cand, (f"{surname_part.title()} ({cand}, codice "
                          "3 lettere + iniziale nome)"), ""
        if len(tokens[-1]) == 1 and cand not in index \
                and derived in index:
            # Es. "Barbera M": BARM non esiste, il codice in orario è
            # quello delle prime 4 lettere (BARB). Rispondi con quello
            # dichiarandolo, invece di richiedere l'iniziale in loop.
            return derived, (f"{surname_part.title()} ({derived}, codice "
                             "ricavato dalla regola: prime 4 lettere del "
                             f"cognome; {cand} non c'è in orario)"), ""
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
        how = ("prime 4 lettere del cognome" if cand == derived
               else "3 lettere del cognome + iniziale nome")
        return cand, (f"{raw.title()} ({cand}, codice ricavato dalla "
                      f"regola: {how})"), ""
    if len(candidates) > 1:
        return "", "", _teacher_ambiguous_error(raw, candidates)
    derived = derive_teacher_code(raw)
    hint = (f" Con la regola prime 4 lettere sarebbe {derived}, ma "
            "quel codice non c'è nell'orario ufficiale." if derived
            else " Il codice docente sono le prime 4 lettere del "
                 "cognome (Luzzana → LUZZ); con omonimi, 3 lettere + "
                 "iniziale del nome.")
    return "", "", (f"Non trovo un docente «{raw}» nei dati pubblici "
                    "(orario classi + orario aule). Controlla "
                    "l'ortografia del cognome oppure scrivi il codice "
                    f"docente di 4 lettere, per esempio: orario LUZZ."
                    f"{hint}")


def render_teacher_image(query: str, schedule=None, pdf_url: str = "",
                         surnames=None) -> Reply:
    """Foto Telegram con la tabella settimanale del docente, generata
    dai dati pubblici incrociati. L'Orario Docenti ufficiale è riservato
    e non viene usato."""
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not schedule:
        return Reply(text="Non riesco a leggere il PDF pubblico dell'orario "
                          f"classi in questo momento.\nPagina: {BASE}/orario-classi/")
    code, label, error = resolve_teacher(query, schedule, surnames=surnames)
    if error:
        return Reply(text=error)
    days = teacher_index(schedule)[code]
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        return Reply(text=f"Orario {label}: non riesco a generare "
                          "l'immagine in questo momento.")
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
    caption = (f"Orario {label}\nRicostruito dagli orari pubblici "
               "(classi + aule): l'Orario Docenti ufficiale è riservato.")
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
        return ("Non riesco a leggere il PDF pubblico dell'orario classi "
                f"in questo momento.\nPagina: {BASE}/orario-classi/")
    index = teacher_index(schedule)
    raw = (query or "").strip()
    day_label = DAYS_IT[now.weekday()] if now.weekday() <= 5 else "Domenica"
    code, label, error = resolve_teacher(raw, schedule, surnames=surnames)
    if code:
        lines = [f"📍 Docente {label} — {day_label} {now:%H:%M}"]
        lines += _now_and_next(index[code], now, classe=True, docente=False)
        lines.append(FOOTER_ORARIO)
        return "\n".join(lines)
    # Omonimi / più codici compatibili con la regola: elencali con la
    # risposta di ciascuno e chiedi iniziale del nome o codice esatto.
    smap = surnames if surnames is not None else get_surname_map(schedule)
    candidates = teacher_rule_candidates(raw, index.keys(), smap)
    if len(candidates) <= 1:
        return error
    lines = [f"Per il cognome «{raw.title()}» ci sono più codici "
             "compatibili nell'orario ufficiale (prime 4 lettere del "
             "cognome; con omonimi, 3 lettere + iniziale del nome).",
             "Dimmi l'iniziale del nome (es. "
             f"«{raw.title()} M») oppure scrivi il codice esatto. "
             "Intanto, per ciascuno:"]
    for cand in candidates[:3]:
        lines.append("")
        lines.append(f"• Docente {raw.title()} ({cand}) — {day_label} "
                     f"{now:%H:%M}")
        lines += _now_and_next(index[cand], now, classe=True,
                               docente=False)
    if len(candidates) > 3:
        lines.append("")
        lines.append("Altri codici compatibili: "
                     + ", ".join(candidates[3:8])
                     + ". Scrivi il codice esatto per la risposta certa.")
    lines.append(FOOTER_ORARIO)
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
    return {"slot": slot, "day_idx": day_idx, "day_label": day_label,
            "serale": serale}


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
                       docente: bool = True) -> list[str]:
    """Righe 'a quell'ora: ...' oppure 'ora libera + prossima lezione'."""
    slot, day_idx = q["slot"], q["day_idx"]
    start_min, end_min, start_txt, end_txt = _slot_range(slot, q["serale"])
    head = f"{slot + 1}ª ora" + (" serale" if q["serale"] else "") \
        + f" ({start_txt}–{end_txt})"
    lessons = []
    if day_idx <= 5:
        lessons = [l for l in days[day_idx]
                   if l.start_min < end_min and l.end_min > start_min]
    if lessons:
        lines = [f"{head}:"]
        for lesson in lessons:
            lines.append("• " + lesson_line(
                lesson, classe=classe, docente=docente).split(" ", 1)[1])
        return lines
    if day_idx == 6:
        lines = [f"Domenica niente lezioni, quindi anche la {head} è libera."]
    else:
        lines = [f"La {head} è libera: niente lezione in orario ufficiale."]
    nxt = _next_after_slot(days, day_idx, end_min)
    if nxt:
        idx, lesson = nxt
        when = DAYS_IT[idx].lower() if idx != day_idx else "quel giorno"
        lines.append(f"Prossima lezione: {when} "
                     + lesson_line(lesson, classe=classe, docente=docente))
    else:
        lines.append("Nessuna altra lezione in settimana nell'orario "
                     "ufficiale.")
    return lines


def format_slot_classe(classe: str, q: dict,
                       now: datetime | None = None,
                       schedule=None, pdf_url: str = "") -> str:
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not schedule:
        return ("Non riesco a leggere il PDF pubblico dell'orario classi "
                f"in questo momento.\nPagina: {BASE}/orario-classi/")
    entry, matches = find_class_entry(schedule, classe)
    if entry is None:
        if matches:
            opts = ", ".join(schedule[m]["display"] for m in matches)
            return (f"Quale classe intendi? Possibilità: {opts}. "
                    "Scrivi la sigla completa.")
        return (f"Classe {normalise_class(classe)} non trovata nell'orario "
                "ufficiale.\nScrivi la sigla così: 4MB, 1EA, 3TA.")
    serale = bool(entry.get("serale"))
    q = {**q, "serale": serale}
    day_txt = DAYS_IT[q["day_idx"]] if q["day_idx"] <= 5 else "Domenica"
    lines = [f"📍 {entry['display']} — {day_txt}, {q['slot'] + 1}ª ora"
             + (" serale" if serale else "")]
    if serale:
        lines.append("Corso serale IdA: docente non indicato nell'orario "
                     "pubblico serale.")
        if q["day_idx"] == 5:
            lines.append("Il sabato niente lezioni serali.")
    lines += _slot_answer_lines(entry["days"], q)
    lines.append(FOOTER_ORARIO)
    return "\n".join(lines)


def format_slot_docente(query: str, q: dict,
                        now: datetime | None = None,
                        schedule=None, pdf_url: str = "",
                        surnames=None) -> str:
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not schedule:
        return ("Non riesco a leggere il PDF pubblico dell'orario classi "
                f"in questo momento.\nPagina: {BASE}/orario-classi/")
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
        lines = [f"Per il cognome «{query.title()}» ci sono più codici "
                 "compatibili con la regola (prime 4 lettere; omonimi: "
                 "3 lettere + iniziale nome). Dimmi l'iniziale del nome "
                 f"(es. «{query.title()} M») o il codice esatto. "
                 "Intanto, per ciascuno:"]
        for cand in candidates[:3]:
            lines.append("")
            lines.append(f"📍 Docente {cand} — {day_txt}, "
                         f"{q['slot'] + 1}ª ora")
            lines += _slot_answer_lines(
                teacher_index(schedule)[cand], {**q, "serale": False},
                classe=True, docente=False)
        lines.append(FOOTER_ORARIO)
        return "\n".join(lines)
    days = teacher_index(schedule)[code]
    q = {**q, "serale": False}  # docenti: solo orario diurno pubblico
    day_txt = DAYS_IT[q["day_idx"]] if q["day_idx"] <= 5 else "Domenica"
    lines = [f"📍 Docente {label} — {day_txt}, {q['slot'] + 1}ª ora"]
    lines += _slot_answer_lines(days, q, classe=True, docente=False)
    lines.append(FOOTER_ORARIO)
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
    names = [r for r in all_rooms(schedule)
             if room_code(r).upper() == room_query.upper()]
    if not names:
        return None, []
    days: list[list[Lesson]] = [[] for _ in range(6)]
    seen = set()
    for entry in schedule.values():
        for day_idx, lessons in enumerate(entry["days"]):
            for lesson in lessons:
                if any(room_code(r).upper() == room_query.upper()
                       for r in lesson.rooms):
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
                     schedule=None, pdf_url: str = "") -> str:
    """Chi c'è in un'aula adesso, o a un'ora/giorno precisi."""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not schedule:
        return ("Non riesco a leggere il PDF pubblico dell'orario classi "
                f"in questo momento.\nPagina: {BASE}/orario-classi/")
    name, days = _room_days(schedule, room_query)
    if name is None:
        return (f"Aula {room_query} non trovata nell'orario ufficiale.\n"
                "Scrivi il codice così: aula M3-3, aula 2-5, aula I2-3. "
                "Aule mai presenti in orario e uffici non compaiono.")
    building, floor = room_building_floor(name)
    where = ""
    if building:
        where = f" ({BUILDING_LABEL[building]}"
        where += f", {_floor_label(floor)})" if floor is not None else ")"
    if q:
        # Fasce serali solo se chiesto "serale" o aula occupata la sera
        day_txt = DAYS_IT[q["day_idx"]] if q["day_idx"] <= 5 else "Domenica"
        lines = [f"📍 {name}{where} — {day_txt}, {q['slot'] + 1}ª ora"
                 + (" serale" if q["serale"] else "")]
        lines += _slot_answer_lines(days, q, classe=True, docente=True)
    else:
        day_txt = (DAYS_IT[now.weekday()] if now.weekday() <= 5
                   else "Domenica")
        lines = [f"📍 {name}{where} — {day_txt} {now:%H:%M}"]
        lines += _now_and_next(days, now, classe=True, docente=True)
    lines.append(FOOTER_ORARIO)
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
                lesson, classe=classe, docente=docente).split(" ", 1)[1])
    return lines


def format_giorno_docente(query: str, day_idx: int,
                          now: datetime | None = None,
                          schedule=None, pdf_url: str = "",
                          surnames=None) -> str:
    """'oggi Luzzana' / 'lunedì Luzzana': giornata del docente in testo."""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not schedule:
        return ("Non riesco a leggere il PDF pubblico dell'orario classi "
                f"in questo momento.\nPagina: {BASE}/orario-classi/")
    code, label, error = resolve_teacher(query, schedule, surnames=surnames)
    if error:
        smap_fb = surnames if surnames is not None else get_surname_map(schedule)
        candidates = surname_candidates(query, teacher_index(schedule).keys(),
                                        smap_fb)
        if not candidates:
            return error
        lines = [f"Per il cognome «{query.title()}» ci sono più codici "
                 "compatibili con la regola (prime 4 lettere; omonimi: "
                 "3 lettere + iniziale nome). Dimmi l'iniziale del nome "
                 f"(es. «{query.title()} M») o il codice esatto. "
                 "Intanto, per ciascuno:"]
        for cand in candidates[:3]:
            day_txt = DAYS_IT[day_idx] if day_idx <= 5 else "Domenica"
            lines.append("")
            lines.append(f"📚 Docente {cand} — {day_txt}")
            lines += _day_text_lines(teacher_index(schedule)[cand],
                                     day_idx, False, classe=True,
                                     docente=False)
        lines.append(FOOTER_ORARIO)
        return "\n".join(lines)
    day_txt = DAYS_IT[day_idx] if day_idx <= 5 else "Domenica"
    lines = [f"📚 Docente {label} — {day_txt}"]
    lines += _day_text_lines(teacher_index(schedule)[code], day_idx,
                             False, classe=True, docente=False)
    lines.append(FOOTER_ORARIO)
    return "\n".join(lines)


def format_esce_prima(text: str, now: datetime | None = None,
                      schedule=None, pdf_url: str = "") -> str:
    """'quale classe esce prima oggi?' anche per edificio/piano:
    'chi esce prima in meccanica?' (reparti che si svuotano)."""
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not schedule:
        return ("Non riesco a leggere il PDF pubblico dell'orario classi "
                f"in questo momento.\nPagina: {BASE}/orario-classi/")
    low = strip_accents(text or "").lower()
    offset, day_label = _parse_day_offset(low, now)
    target = now + timedelta(days=offset)
    notes = []
    while target.weekday() == 6:
        target += timedelta(days=1)
        notes.append("Domenica niente lezioni: ti mostro lunedì.")
        day_label = "lunedì"
    wd = target.weekday()
    serale = "serale" in low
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
        scope += " (corso serale)"
    day_txt = DAYS_IT[wd].lower()
    if not by_end:
        return (f"Nessuna classe con lezioni {day_label} {day_txt}{scope} "
                "nell'orario ufficiale.")
    lines = [f"🏁 Chi esce prima {day_label} {day_txt}{scope}:"]
    lines += notes
    ends = sorted(by_end)
    for i, end in enumerate(ends[:3]):
        group = sorted(by_end[end])
        end_txt = group[0][1].end
        label = "Escono prima" if i == 0 else "Poi"
        lines.append(f"{label} alle {end_txt} ({len(group)} "
                     f"{'classe' if len(group) == 1 else 'classi'}):")
        if len(group) <= 8:
            for display, last in group:
                lines.append(f"• {display} — ultima ora {last.subject} · "
                             f"{_room_text(last)}")
        else:
            # Elenco compatto: su Telegram una lista lunga viene tagliata
            lines.append(", ".join(display for display, _ in group))
    if len(ends) > 3:
        rest = sum(len(by_end[e]) for e in ends[3:])
        last_end = by_end[ends[-1]][0][1].end
        lines.append(f"Le altre {rest} classi escono dopo, "
                     f"fino alle {last_end}.")
    lines.append(FOOTER_ORARIO)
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
                fetch_circolare_text(c)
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
        lines.append(f"🚌 Oggi la {normalise_class(classe)} è fuori secondo "
                     f"una circolare pubblica: {c.titolo}\n{c.url}")
        lines.append("Quindi oggi l'orario in aula qui sotto può non valere.")
    elif ok:
        lines.append("Nessuna uscita trovata nelle circolari pubbliche per "
                     "oggi (potrebbe essercene una in circolare riservata "
                     "o sul registro).")
    else:
        lines.append("Non sono riuscito a controllare le circolari "
                     "pubbliche per eventuali uscite di oggi.")
    tomorrow = today + timedelta(days=1)
    c2, _ = outing_for_class(classe, tomorrow, circolari)
    if c2:
        lines.append(f"🚌 Domani la {normalise_class(classe)} è fuori "
                     f"secondo una circolare pubblica: {c2.titolo}\n{c2.url}")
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
            "serale": serale}


def _floor_label(floor: int) -> str:
    return "piano terra" if floor == 0 else f"{floor}° piano"


def format_aule_libere(text: str, now: datetime | None = None,
                       schedule=None, pdf_url: str = "") -> str:
    now = now or datetime.now(ZoneInfo("Europe/Rome"))
    schedule, pdf_url = _resolve(schedule, pdf_url)
    if not schedule:
        return ("Non riesco a leggere il PDF pubblico dell'orario classi "
                f"in questo momento.\nPagina: {BASE}/orario-classi/")
    q = parse_aule_query(text, now)
    if not q["building"] and q["floor"] is None:
        return ("Dimmi edificio e piano, per esempio:\n"
                "• aule libere 1 piano sede\n"
                "• che aule sono libere al primo piano della sede?\n"
                "• aule libere 4 ora 1 piano informatica\n"
                "• domani alla quarta ora che aule sono libere in "
                "meccanica 2 piano?")
    building = q["building"] or "sede"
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
                notes.append("Le lezioni serali non sono ancora iniziate: "
                             "ti mostro la 1ª ora serale (17:05–18:00).")
        else:
            slot = 0
    if slot is None:
        if q["offset"] == 0 and 8 <= now.hour < 14:
            slot = now.hour - 8
        elif q["offset"] == 0 and now.hour < 8 and now.weekday() <= 5:
            slot = 0
            notes.append("Adesso le lezioni non sono ancora iniziate: "
                         "ti mostro la 1ª ora (8:00–9:00).")
        else:
            # Prossima fascia utile
            if q["offset"] == 0:
                target = now + timedelta(days=1)
                q = {**q, "offset": 1, "day_label": "domani"}
            slot = 0
            notes.append("Fuori orario lezioni: ti mostro la prossima "
                         "fascia, 1ª ora (8:00–9:00).")
    elif q["offset"] == 0 and not serale and now.hour >= HOUR_SLOTS[slot][1]:
        notes.append(f"La {slot + 1}ª ora di oggi è già passata: "
                     "ti rispondo comunque per quell'ora di oggi.")
    while target.weekday() == 6 or (serale and target.weekday() == 5):
        target += timedelta(days=1)
        notes.append("Nel weekend niente lezioni"
                     + (" serali" if serale else "")
                     + ": ti mostro lunedì.")
        q = {**q, "day_label": "lunedì"}
    wd = target.weekday()
    if serale:
        start_txt, end_txt = SERALE_SLOTS[slot]
        start_min = int(start_txt.split(":")[0]) * 60 + int(start_txt.split(":")[1])
        end_min = int(end_txt.split(":")[0]) * 60 + int(end_txt.split(":")[1])
        notes.append("Fascia serale: aule assegnate alle classi serali "
                     "dal PDF pubblico; laboratori serali senza aula "
                     "indicata non compaiono come occupati.")
    else:
        start_h, end_h = HOUR_SLOTS[slot]
        start_txt, end_txt = f"{start_h}:00", f"{end_h}:00"
        start_min, end_min = start_h * 60, end_h * 60
    # Universo aule dell'edificio/piano (solo aule presenti nell'orario)
    universe = []
    for room in all_rooms(schedule):
        b, f = room_building_floor(room)
        if b == building and (floor is None or f == floor):
            universe.append(room)
    # Sede piano terra = anche tintoria (codici 1-..., reparto tintoria)
    if building == "sede" and floor == 0:
        universe += [r for r in all_rooms(schedule)
                     if room_building_floor(r) == ("tintoria", 0)
                     and r not in universe]
        notes.append("Nel piano terra sede includo anche le aule "
                     "della tintoria (codici 1-...).")
    if building == "tintoria" and floor not in (None, 0):
        notes.append("La tintoria è al piano terra.")
        floor = 0
        universe = [r for r in all_rooms(schedule)
                    if room_building_floor(r) == ("tintoria", 0)]
    if building == "palestre":
        notes.append("Spazi scienze motorie come compaiono in orario "
                     "(Palestra 1, Palestra 2, Palestra Fit, Sp.Baskin): "
                     "se uno spazio non è in orario pubblico, qui non "
                     "compare.")
    if building == "palestre" and floor is not None:
        notes.append("Per le palestre l'orario non indica un piano: "
                     "te le mostro tutte.")
        floor = None
        universe = [r for r in all_rooms(schedule)
                    if room_building_floor(r)[0] == "palestre"]
    if building == "tessile" and floor is not None:
        senza_codice = [r for r in all_rooms(schedule)
                        if room_building_floor(r) == ("tessile", None)]
        if senza_codice:
            notes.append("Laboratori tessili senza codice in orario ("
                         + ", ".join(senza_codice)
                         + "): piano non indicato, non compaiono in "
                         "questa ricerca per piano.")
    if not universe:
        hint = ""
        if floor == 3:
            hint = ("\nNell'orario pubblico non ci sono aule del 3° piano "
                    f"{BUILDING_LABEL[building].lower()}: servirebbero "
                    "codici con primo numero 4, mentre i codici con "
                    "primo numero 3 sono al 2° piano. "
                    f"Prova: aule libere 2 piano {building}")
        return (f"Nessuna aula {BUILDING_LABEL[building]}"
                + (f" {_floor_label(floor)}" if floor is not None else "")
                + " presente nell'orario pubblico." + hint)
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
    free = [r for r in universe if r not in occupied]
    floor_txt = f" {_floor_label(floor)}" if floor is not None else ""
    day_txt = q["day_label"]
    lines = [f"🔓 Aule libere {BUILDING_LABEL[building]}{floor_txt} — "
             f"{day_txt} {DAYS_IT[wd].lower()}, {slot + 1}ª ora"
             + (" serale" if serale else "")
             + f" ({start_txt}–{end_txt})"]
    lines += notes
    if not free:
        lines.append(f"Nessuna aula libera: tutte le {len(universe)} aule "
                     "di questo piano sono occupate in quest'ora "
                     "nell'orario ufficiale.")
    else:
        lines.append(f"Libere {len(free)} su {len(universe)}:")
        for room in free:
            nxt = sorted(later.get(room, []), key=lambda l: l.start_min)
            if nxt:
                lines.append(f"• {room} — libera fino alle {nxt[0].start} "
                             f"(poi {nxt[0].classe} {nxt[0].subject})")
            else:
                lines.append(f"• {room} — libera fino a fine lezioni")
    lines.append("Secondo l'orario ufficiale: aule mai presenti in orario "
                 "non compaiono, e variazioni/uscite del giorno possono "
                 "cambiare le cose.")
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
        return ("Non sono riuscito a leggere le circolari pubbliche "
                f"in questo momento.\nControlla qui: {BASE}/circolari/")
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
        extra = f" per la {classe}" if classe else ""
        return (f"Nessun progetto/attività trovato nelle circolari "
                f"pubbliche per {when}{extra}.\n"
                "Attenzione: progetti comunicati solo in circolari "
                "riservate, sul registro o a voce qui non si vedono.")
    def sort_key(item):
        t = item[2]
        m = re.match(r"(?:dalle\s+)?(\d{1,2}):(\d{2})", t)
        return (0, int(m.group(1)) * 60 + int(m.group(2))) if m else (1, 0)
    found.sort(key=sort_key)
    lines = [f"🧩 Progetti/attività di {when} "
             "(dalle circolari pubbliche):"]
    for c, classes, ora, luogo, docenti in found[:10]:
        lines.append("")
        lines.append(f"• {c.titolo}")
        lines.append("  Classi: " + (", ".join(classes) if classes
                                     else "non indicate in circolare"))
        lines.append("  Docente: " + (docenti or "non indicato in circolare"))
        lines.append("  Ora: " + (ora or "non indicata in circolare"))
        lines.append("  Aula/luogo: " + (luogo or "non indicato in circolare"))
        lines.append(f"  {c.url}")
    lines.append("")
    lines.append("Solo circolari pubbliche: se un progetto è comunicato "
                 "in modo riservato o sul registro, qui non compare.")
    return "\n".join(lines)


HELP = "Ciao, sono PaleocapaBot 👋\nCapisco frasi normali, non solo comandi. Scrivi per esempio:\n\n📍 Dove sta una classe\n• 4mb  /  dove sta la 4MB?\n  → aula, materia e docente adesso + ora successiva; se oggi è fuori per gita, cinema o progetto secondo le circolari pubbliche, te lo dico subito\n• 5mb 2 ora mercoledì  /  4MB 2 ora venerdì\n  → dove va la classe a quell'ora quel giorno (senza giorno = oggi)\n• oggi 4MB  /  domani 5MB  /  lunedì 4MB\n  → giornata ora per ora in testo, senza immagine\n• orario 4mb  /  mandami l'orario della 4MB\n  → foto dell'orario della classe\n\n👩\u200d🏫 Docenti: il codice sono le prime 4 lettere del cognome\nLuzzana → LUZZ · Muzzupappa → MUZZ · Barbera → BARB\nSe due docenti hanno lo stesso cognome, il codice è: 3 lettere del cognome + iniziale del nome.\n• LUZZ  /  Luzzana  /  dove sta la prof Luzzana?\n  → dove sta adesso il docente (classe, aula, materia) + ora successiva. Col cognome ricavo il codice con la regola qui sopra; se ci sono omonimi ti elenco i codici e ti chiedo l'iniziale del nome o il codice esatto\n• Luzzana 1 ora lunedì  /  Barbera 3 ora martedì\n  → dove va il docente a quell'ora quel giorno; se è ora libera te lo dico e indico la prossima lezione\n• oggi Luzzana  → giornata del docente in testo\n• orario LUZZ  /  orario Luzzana\n  → foto con l'orario settimanale del docente\n\n🏫 Aule\n• aula M3-3  /  chi c'è in aula 2-5?  /  aula I2-3 3 ora lunedì\n  → chi c'è in quell'aula adesso o a quell'ora, + ora successiva\n• aule libere 1 piano sede  /  aule libere 4 ora 1 piano sede\n• aule libere piano terra tessile  /  aule libere 1 piano informatica\n  (anche meccanica, elettrotecnica, tintoria, palestre; con ora e giorno: domani alla quarta ora che aule sono libere in informatica primo piano?)\n• palestra libera  /  palestre libere 3 ora\n• quale classe esce prima oggi?  /  chi esce prima in meccanica?\n\n🌙 Corso serale\n• 3IAS (la sera)  /  orario 3IAS  /  3IAS 2 ora serale lunedì\n• aule libere serale 2 piano elettrotecnica\n\n📰 Circolari, uscite e progetti\n• ultime circolari  /  circolari\n• gite  /  uscite della 4MB\n• che progetti ci sono oggi?  /  progetti domani  /  progetti 4MB\n\nComandi: /orario 4MB · /orario LUZZ · /orario 4MB lunedi · /circolari · /gite · /aiuto\n⚠️ Bot non ufficiale: fanno fede l'orario e le circolari ufficiali della scuola; variazioni, sostituzioni e festività possono cambiare aula o docente.\n🔒 Privacy: nessuna violazione della privacy, perché il bot fa riferimento solo a circolari e orari pubblicati sul sito ufficiale della scuola, senza dati riservati o personali.\nBot creato da Francesca Farese – collaboratrice scolastica (CS). Per qualsiasi informazione potete chiedere a lei."


AIUTO = "PaleocapaBot — cosa puoi scrivermi (frasi normali, non solo comandi):\n\n• 4mb / dove sta la 4MB? → dove sta la classe adesso + ora successiva\n• 5mb 2 ora mercoledì → dove va la classe a quell'ora quel giorno\n• oggi 4MB / domani 5MB → giornata della classe in testo\n• orario 4mb → foto dell'orario della classe\n• LUZZ / Luzzana → dove sta il docente adesso + ora successiva\n• Luzzana 1 ora lunedì → dove va il docente a quell'ora quel giorno\n• oggi Luzzana → giornata del docente in testo\n• orario LUZZ / orario Luzzana → foto dell'orario del docente\n• aula M3-3 / chi c'è in aula 2-5? → chi c'è in quell'aula\n• aule libere 1 piano sede / aule libere 4 ora 1 piano sede\n• palestra libera / quale classe esce prima oggi?\n• 3IAS / orario 3IAS / aule libere serale 2 piano elettrotecnica\n• che progetti ci sono oggi? / progetti domani\n• ultime circolari / gite / uscite della 4MB\n\n👩\u200d🏫 Codice docente = prime 4 lettere del cognome: Luzzana → LUZZ, Muzzupappa → MUZZ, Barbera → BARB. Con omonimi: 3 lettere del cognome + iniziale del nome. Col cognome ricavo il codice con questa regola; se ci sono più codici compatibili te li elenco e ti chiedo l'iniziale del nome o il codice esatto.\n\nComandi: /orario 4MB · /orario LUZZ · /circolari · /gite · /aiuto\n⚠️ Bot non ufficiale: fanno fede l'orario e le circolari ufficiali della scuola.\n🔒 Privacy: nessuna violazione della privacy, perché il bot fa riferimento solo a circolari e orari pubblicati sul sito ufficiale della scuola, senza dati riservati o personali.\nBot creato da Francesca Farese – collaboratrice scolastica (CS). Per qualsiasi informazione potete chiedere a lei."

CLARIFY = "Non sono sicuro di aver capito. Prova a dirmelo così, per esempio:\n• 4mb (dove sta adesso la classe)\n• LUZZ oppure Luzzana (dove sta adesso il docente: il codice sono le prime 4 lettere del cognome, Luzzana → LUZZ; con omonimi, 3 lettere + iniziale del nome)\n• Luzzana 1 ora lunedì  /  5mb 2 ora mercoledì\n• orario 4mb (foto orario classe)  /  orario LUZZ (foto orario docente)\n• aula M3-3  /  chi c'è in aula 2-5?\n• oggi 4MB  /  oggi Luzzana\n• aule libere 1 piano sede  /  aule libere 4 ora 2 piano meccanica\n• palestra libera\n• quale classe esce prima oggi?\n• che progetti ci sono oggi?\n• ultime circolari  /  uscite della 4MB"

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
    if reply_text.startswith("Non sono sicuro di aver capito"):
        return "altro/non capito"
    raw = (text or "").strip()
    low = strip_accents(raw).lower()
    cmd = raw.split()[0].lower().split("@")[0] if raw.split() else ""
    if cmd in ("/start", "/aiuto", "/help") or low.strip(" ?!") in (
            "aiuto", "help", "comandi"):
        return "altro/non capito"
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
        "📊 Statistiche PaleocapaBot (solo amministratrice)",
        f"Utenti unici totali: {len(users)}",
        f"Utenti attivi oggi: {_active_since(0)}",
        f"Utenti attivi ultimi 7 giorni: {_active_since(6)}",
        f"Messaggi totali: {messages_total}",
        f"Messaggi oggi: {messages_today}",
        "",
        "Richieste per tipo:",
    ]
    for cat in STATS_CATEGORIES:
        lines.append(f"• {cat}: {categories.get(cat, 0)}")
    lines += [
        "",
        f"Prima attività: {_fmt_activity(first_activity)}",
        f"Ultima attività: {_fmt_activity(last_activity)}",
        "",
        "Dati aggregati: non registro il contenuto delle domande né "
        "chi ha cercato cosa. Il comando /statistiche non viene "
        "conteggiato.",
        "Nota: su Railway senza volume i contatori si azzerano a ogni "
        "redeploy/riavvio; per renderli permanenti serve un volume o "
        "un database.",
    ]
    return "\n".join(lines)


def _reset_stats_for_test(path: str = "") -> None:
    global _STATS, _STATS_FILE_OVERRIDE
    _STATS_FILE_OVERRIDE = path
    _STATS = _empty_stats()


def _forget_stats_cache_for_test() -> None:
    global _STATS
    _STATS = None


def answer_text(text: str, now: datetime | None = None,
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
    if cmd == "/circolari" or "circolar" in low:
        items = circolari if circolari is not None else fetch_circolari()
        return format_circolari(items)
    if cmd in ("/gite", "/uscite"):
        items = circolari if circolari is not None else fetch_circolari(limit=40)
        return format_gite(items, arg or classe)
    if cmd == "/orario":
        if not arg:
            return "Scrivi la classe così: /orario 4MB"
        return format_orario(arg, arg2, now=now,
                             schedule=schedule, pdf_url=pdf_url)
    if cmd in ("/dove", "/dovesta"):
        if not arg:
            return "Scrivi una classe (4MB) o un cognome/codice docente (Zanotti/ZANO)."
        if find_class_in_text(arg):
            return format_dove_classe(arg, now=now, schedule=schedule,
                                      pdf_url=pdf_url, circolari=circolari)
        return format_dove_docente(" ".join(parts[1:]), now=now,
                                   schedule=schedule, pdf_url=pdf_url,
                                   surnames=surnames)
    if cmd.startswith("/"):
        return CLARIFY

    # Progetti/attività di oggi/domani/giorno, anche per classe o prof
    if "progett" in low or (
            "attivita" in low and ("oggi" in low or "domani" in low)):
        return format_progetti(raw, now=now, circolari=circolari)

    # Quale classe esce prima (anche per edificio/piano)
    if "esce prima" in low or "escono prima" in low \
            or "uscita prima" in low:
        return format_esce_prima(raw, now=now, schedule=schedule,
                                 pdf_url=pdf_url)

    # Aule/palestre libere per edificio/piano/ora/giorno
    if "liber" in low and ("aul" in low or "stanz" in low or "lab" in low
                           or "palestr" in low or "baskin" in low):
        return format_aule_libere(raw, now=now, schedule=schedule,
                                  pdf_url=pdf_url)

    # Chi c'è in un'aula: "aula M3-3", "chi c'è in aula 2-5?",
    # "aula I2-3 3 ora lunedì"
    room_query = find_room_in_text(raw)
    if room_query:
        return format_dove_aula(room_query,
                                q=parse_slot_query(raw, now),
                                now=now, schedule=schedule,
                                pdf_url=pdf_url)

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
            return format_giorno_docente(docente_giorno, day_idx, now=now,
                                         schedule=schedule,
                                         pdf_url=pdf_url,
                                         surnames=surnames)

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
        return ("Di quale classe o docente vuoi l'orario? Scrivi per "
                "esempio: orario 4MB, orario Luzzana, orario ZANO")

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

    # Docente: codice, cognome, "dove sta il prof ...?"
    docente = find_teacher_in_text(raw)
    if docente:
        return format_dove_docente(docente, now=now, schedule=schedule,
                                   pdf_url=pdf_url, surnames=surnames)
    return CLARIFY



def answer_reply(text: str, now: datetime | None = None,
                 schedule=None, pdf_url: str = "",
                 pdf_bytes: bytes | None = None, circolari=None,
                 surnames=None, user_id=None) -> Reply:
    """Risposta completa: foto per 'orario <classe>' e per
    'orario <cognome/codice docente>', testo per il resto."""
    parts = (text or "").strip().split()
    if parts:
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
                return render_class_image(parts[1], schedule=schedule,
                                          pdf_url=pdf_url,
                                          pdf_bytes=pdf_bytes)
            return render_teacher_image(" ".join(parts[1:]),
                                        schedule=schedule,
                                        pdf_url=pdf_url,
                                        surnames=surnames)
        if classe and "orario" in low_tokens and not has_day \
                and not cmd.startswith("/"):
            return render_class_image(classe, schedule=schedule,
                                      pdf_url=pdf_url, pdf_bytes=pdf_bytes)
        if "orario" in low_tokens and not classe \
                and not cmd.startswith("/"):
            docente = extract_teacher_orario_query(text)
            if docente:
                return render_teacher_image(docente, schedule=schedule,
                                            pdf_url=pdf_url,
                                            surnames=surnames)
            return Reply(text="Di quale classe o docente vuoi l'orario? "
                              "Scrivi per esempio: orario 4MB, "
                              "orario Luzzana, orario ZANO")
    return Reply(text=answer_text(text, now=now, schedule=schedule,
                                  pdf_url=pdf_url, circolari=circolari,
                                  surnames=surnames, user_id=user_id))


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
        # Ricostruisci il comando con gli argomenti per riusare answer_text()
        if text.startswith("/") and context.args:
            text = text.split()[0] + " " + " ".join(context.args)
        try:
            reply = answer_reply(text, user_id=user_id)
        except Exception:
            # Mai silenzio su Telegram: errore nei log Railway + avviso
            import traceback
            traceback.print_exc()
            record_usage(user_id, text, reply_text=CLARIFY)
            await update.message.reply_text(
                "Scusa, qualcosa è andato storto nel leggere i dati "
                "della scuola. Riprova tra un minuto.")
            return
        # Contatori aggregati privacy-safe (niente contenuto domande);
        # /statistiche non viene conteggiato.
        record_usage(user_id, text, reply_text=reply.text,
                     is_photo=bool(reply.photo))
        if reply.photo:
            await update.message.reply_photo(
                photo=io.BytesIO(reply.photo), caption=reply.caption[:1024])
        else:
            await update.message.reply_text(reply.text[:4000])

    # Precarica l'orario in background: la prima risposta sarà più veloce.
    def _prewarm():
        schedule, _ = get_schedule()
        if schedule:
            get_surname_map(schedule)
    threading.Thread(target=_prewarm, daemon=True).start()
    app = Application.builder().token(token).build()
    for name in ("start", "aiuto", "circolari", "orario", "gite", "uscite",
                 "dove", "statistiche"):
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
    mon_test = datetime(2026, 12, 28, 9, 30, tzinfo=tz_test)  # lunedì
    q = parse_slot_query("Luzzana 1 ora lunedì", mon_test)
    assert q == {"slot": 0, "day_idx": 0, "day_label": "Lunedì",
                 "serale": False}, q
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
    for esempio in ("Luzzana → LUZZ", "Muzzupappa → MUZZ",
                    "Barbera → BARB", "3 lettere del cognome + iniziale",
                    "4mb", "5mb 2 ora mercoledì", "orario 4mb",
                    "Luzzana 1 ora lunedì", "orario LUZZ", "aula M3-3",
                    "oggi 4MB", "palestra libera",
                    "quale classe esce prima oggi?",
                    "aule libere 1 piano sede", "che progetti ci sono oggi?",
                    "ultime circolari", "uscite della 4MB", "3IAS"):
        assert esempio in HELP, esempio
    assert len(HELP) < 4000  # limite invio Telegram in on_message

    for frase in ("Bot non ufficiale",
                  "fanno fede l'orario e le circolari ufficiali",
                  "nessuna violazione della privacy",
                  "sito ufficiale della scuola",
                  "Bot creato da Francesca Farese – collaboratrice "
                  "scolastica (CS)",
                  "Per qualsiasi informazione potete chiedere a lei"):
        assert frase in HELP, frase
        assert frase in AIUTO, frase
    assert answer_text("/start") == HELP
    assert answer_text("/aiuto") == AIUTO and len(AIUTO) < len(HELP)
    assert "Luzzana → LUZZ" in AIUTO and "aule libere" in AIUTO
    # Statistiche solo amministratrice (Francesca, ID non segreto):
    # /statistiche e "statistiche" negati agli altri, mai in /start//aiuto,
    # contatori aggregati senza contenuto delle domande.
    assert "statistiche" not in HELP.lower()
    assert "statistiche" not in AIUTO.lower()
    stats_path = "/tmp/paleocapa-bot-stats-test.json"
    if os.path.exists(stats_path):
        os.remove(stats_path)
    _reset_stats_for_test(stats_path)
    mon_stats = datetime(2026, 12, 28, 9, 30,
                         tzinfo=ZoneInfo("Europe/Rome"))
    for denied in (answer_text("/statistiche", now=mon_stats, user_id=123),
                   answer_text("statistiche", now=mon_stats, user_id=123),
                   answer_text("/statistiche", now=mon_stats)):
        assert "riservato all'amministratrice" in denied, denied
        assert "Utenti unici" not in denied, denied
    out = answer_text("/statistiche", now=mon_stats,
                      user_id=DEFAULT_ADMIN_TELEGRAM_ID)
    assert "Utenti unici totali: 0" in out, out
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
    for atteso in ("Utenti unici totali: 3", "Utenti attivi oggi: 2",
                   "Utenti attivi ultimi 7 giorni: 3",
                   "Messaggi totali: 8", "Messaggi oggi: 6",
                   "• classe: 1", "• docente: 1", "• aule libere: 1",
                   "• orario foto: 1", "• progetti: 1",
                   "• circolari: 1", "• gite: 1",
                   "• altro/non capito: 1",
                   "Prima attività: 20/12/2026 09:30",
                   "Ultima attività: 28/12/2026 09:30",
                   "senza volume i contatori si azzerano"):
        assert atteso in out, (atteso, out)
    assert "Luzzana" not in out and "4mb" not in out.lower(), out
    print(">>> statistiche da amministratrice (dopo messaggi simulati):")
    print(out)
    print()
    # Persistenza su file JSON: ricaricando da disco i contatori restano
    _forget_stats_cache_for_test()
    out = format_statistics(now=mon_stats)
    assert "Messaggi totali: 8" in out, out
    with open(stats_path, encoding="utf-8") as fh:
        saved = fh.read()
    assert "Luzzana" not in saved and "111" not in saved, saved
    # ADMIN_TELEGRAM_ID su Railway ha precedenza sul default
    os.environ["ADMIN_TELEGRAM_ID"] = "999"
    try:
        assert is_admin(999)
        assert not is_admin(DEFAULT_ADMIN_TELEGRAM_ID)
        out = answer_text("/statistiche", now=mon_stats, user_id=999)
        assert "Utenti unici totali: 3" in out, out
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
    mon_regola = datetime(2026, 12, 28, 9, 30,
                          tzinfo=ZoneInfo("Europe/Rome"))
    for cognome, codice in (("Luzzana", "LUZZ"), ("Muzzupappa", "MUZZ"),
                            ("Barbera", "BARB")):
        out = answer_text(cognome, now=mon_regola, schedule=sched_regola,
                          circolari=[], surnames={})
        assert codice in out and "ricavato dalla regola" in out, out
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
    # Lunedì 28/12/2026 in lezione; pomeriggio; domenica 27/12/2026
    for query, when in [
            ("4mb", datetime(2026, 12, 28, 8, 30, tzinfo=tz)),
            ("4mb", datetime(2026, 12, 28, 15, 0, tzinfo=tz)),
            ("ZANO", datetime(2026, 12, 28, 8, 30, tzinfo=tz)),
            ("ZANO 1 ora lunedì", datetime(2026, 12, 28, 9, 30, tzinfo=tz)),
            ("4MB 3 ora lunedì", datetime(2026, 12, 28, 9, 30, tzinfo=tz)),
            ("4MB 5 ora lunedì", datetime(2026, 12, 28, 9, 30, tzinfo=tz)),
            ("Zanotti", datetime(2026, 12, 27, 10, 0, tzinfo=tz))]:
        print(answer_text(query, now=when, schedule=schedule,
                          circolari=[], surnames={}))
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
                ("4mb", datetime(2026, 12, 28, 9, 30, tzinfo=tz)),
                ("1EA", datetime(2026, 12, 29, 7, 30, tzinfo=tz)),
                ("3TA", datetime(2027, 1, 2, 13, 30, tzinfo=tz)),
                ("ZANO", datetime(2026, 12, 28, 9, 30, tzinfo=tz)),
                ("VITE", datetime(2026, 12, 28, 17, 0, tzinfo=tz)),
                ("Vitali", datetime(2026, 12, 28, 9, 30, tzinfo=tz)),
                ("4mb", datetime(2026, 12, 27, 10, 0, tzinfo=tz))]:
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
        mon = datetime(2026, 12, 28, 9, 30, tzinfo=tz)  # lunedì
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
            ("3IAS", datetime(2026, 12, 28, 18, 30, tzinfo=tz)),
            ("1AS", datetime(2026, 12, 28, 17, 30, tzinfo=tz)),
            ("aule libere serale 2 piano elettrotecnica",
             datetime(2026, 12, 28, 18, 30, tzinfo=tz)),
            ("aule libere 4 ora serale 1 piano meccanica",
             datetime(2026, 12, 28, 9, 30, tzinfo=tz)),
            ("aule libere alle 19 2 piano meccanica",
             datetime(2026, 12, 28, 9, 30, tzinfo=tz)),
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
    print("Dry-run OK: circolari, gite, dove-sta classe/docente con ora "
          "successiva, docente/classe a ora+giorno precisi, aule libere, "
          "progetti, uscite di oggi, chi c'è in aula, giornata in testo, "
          "palestra libera, chi esce prima, statistiche solo amministratrice, "
          "riscoperta link PDF e linguaggio "
          "naturale funzionano.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="PaleocapaBot")
    parser.add_argument("--dry-run", action="store_true",
                        help="testa il parsing senza token Telegram")
    parser.add_argument("--pdf-file", default="",
                        help="PDF orario classi locale per il dry-run")
    parser.add_argument("--now", default="",
                        help="data/ora simulata ISO, es. 2026-12-28T09:30")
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
