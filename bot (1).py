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
import html
import io
import os
import re
import sys
import time
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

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
    "viaggio d'istruzione", "gita", "uscita a", "visita a",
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


def cached(key: str, ttl: int, fn):
    now = time.time()
    if key in _cache and now - _cache[key][0] < ttl:
        return _cache[key][1]
    value = fn()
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
        # Ordina per numero circolare decrescente se presente nel titolo/url
        def num(c: Circolare) -> int:
            m = re.search(r"(\d{2,4})", c.titolo + " " + c.url)
            return int(m.group(1)) if m else 0
        return sorted(all_items.values(), key=num, reverse=True)[:limit]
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
        if not c.testo:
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
        date = DATE_RE.findall(c.testo)
        quando = ""
        if date:
            d, m, y = date[-1]
            quando = f"\nGiorno citato: {d}/{m}/{y}"
        lines.append(f"• {c.titolo}" + (f"\nClassi: {classi}" if classi else "")
                     + quando + f"\n{c.url}")
    return "\n".join(lines)


def find_orario_pdf_url(page_html: str, page_url: str) -> str:
    soup = BeautifulSoup(page_html, "html.parser")
    candidates = []
    for a in soup.find_all("a", href=True):
        href = urljoin(page_url, a["href"])
        label = clean(a.get_text(" ")).lower()
        if "download=" in href or href.lower().endswith(".pdf"):
            score = 0
            if "orario" in label or "orario" in href.lower():
                score += 2
            if "class" in label:
                score += 2
            candidates.append((score, href))
    if not candidates:
        return ""
    return sorted(candidates, reverse=True)[0][1]


def pdf_text_by_page(pdf_bytes: bytes) -> list[str]:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(pdf_bytes))
    return [(p.extract_text() or "") for p in reader.pages]


def find_class_pages(pages: list[str], classe: str) -> list[int]:
    classe = normalise_class(classe)
    hits = []
    for i, text in enumerate(pages):
        # Nel PDF Untis ogni pagina inizia con la classe, es. "1EA"
        head = clean(text[:400]).upper()
        if re.search(rf"\b{re.escape(classe)}\b", head):
            hits.append(i)
    return hits


def format_orario(classe: str) -> str:
    classe = normalise_class(classe)
    if not re.fullmatch(r"[1-5][A-Z]{2,4}", classe):
        return "Scrivi la classe così: /orario 1EA  oppure  /orario 3MB"

    def _load():
        for url in ORARIO_URLS:
            try:
                pdf_url = find_orario_pdf_url(fetch(url).text, url)
            except Exception:
                continue
            if pdf_url:
                return pdf_url
        return ""
    pdf_url = cached("orario_pdf", 3600, _load)
    if not pdf_url:
        return f"Non ho trovato il PDF pubblico dell'orario classi.\nPagina: {BASE}/orario-classi/"
    try:
        pages = cached("orario_pages", 3600,
                       lambda: pdf_text_by_page(fetch(pdf_url).content))
    except Exception as e:
        return f"Ho trovato il PDF orario ma non riesco a leggerlo ({e}).\n{pdf_url}"
    hits = find_class_pages(pages, classe)
    if not hits:
        return (f"Classe {classe} non trovata nel PDF orario pubblico.\n"
                f"Controlla la sigla o apri il PDF: {pdf_url}")
    excerpt = clean(pages[hits[0]])[:900]
    return (f"Orario classe {classe} (dal PDF pubblico, pagina {hits[0] + 1}):\n"
            f"{excerpt}\n\nPDF completo: {pdf_url}\n"
            "Nota: nel PDF le materie sono in tabella, per leggerle bene apri il PDF.")


HELP = (
    "Ciao, sono PaleocapaBot.\n"
    "Rispondo solo con dati pubblici del sito ITIS P. Paleocapa.\n\n"
    "Comandi:\n"
    "/circolari - ultime circolari pubbliche\n"
    "/orario 1EA - orario di una classe\n"
    "/gite - uscite e gite dalle circolari\n"
    "/gite 3MB - uscite di una classe\n"
    "/aiuto - questo messaggio"
)


def answer_text(text: str) -> str:
    """Logica delle risposte, usata sia dal bot sia dal dry-run."""
    parts = (text or "").strip().split()
    if not parts:
        return HELP
    cmd = parts[0].lower().split("@")[0]
    arg = parts[1] if len(parts) > 1 else ""
    if cmd in ("/start", "/aiuto", "/help"):
        return HELP
    if cmd == "/circolari":
        return format_circolari(fetch_circolari())
    if cmd == "/orario":
        return format_orario(arg) if arg else "Scrivi la classe così: /orario 1EA"
    if cmd in ("/gite", "/uscite"):
        return format_gite(fetch_circolari(limit=40), arg)
    return "Non ho capito. Scrivi /aiuto per vedere i comandi."


def run_bot() -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        sys.exit("Manca TELEGRAM_BOT_TOKEN: impostala come variabile d'ambiente, "
                 "non scriverla nel codice.")
    from telegram import Update
    from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

    async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
        text = update.message.text if update.message else ""
        # Ricostruisci il comando con gli argomenti per riusare answer_text()
        if text.startswith("/") and context.args:
            text = text.split()[0] + " " + " ".join(context.args)
        await update.message.reply_text(answer_text(text)[:4000])

    app = Application.builder().token(token).build()
    for name in ("start", "aiuto", "circolari", "orario", "gite", "uscite"):
        app.add_handler(CommandHandler(name, on_message))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_message))
    print("PaleocapaBot avviato (polling). Ctrl+C per fermarlo.")
    app.run_polling()


def dry_run() -> None:
    """Test senza token: usa esempi locali, nessuna chiamata a Telegram."""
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
    pages = ["Orario 1EA lunedi martedi Matematica Aula 3-3",
             "Orario 1EB lunedi Inglese Aula 1-95"]
    assert find_class_pages(pages, "1ea") == [0]
    assert extract_classes("Classi 1IC - 2MA e 3^MB") == ["1IC", "2MA", "3MB"]
    pdf = find_orario_pdf_url(
        '<a href="/orario-classi/?download=67425">Orario classi PDF</a>',
        f"{BASE}/orario-classi/")
    assert pdf.endswith("download=67425"), pdf
    print("Dry-run OK: parsing circolari, gite, classi e link orario funzionano.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="PaleocapaBot")
    parser.add_argument("--dry-run", action="store_true",
                        help="testa il parsing senza token Telegram")
    args = parser.parse_args()
    dry_run() if args.dry_run else run_bot()
