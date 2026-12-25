# PaleocapaBot

Bot Telegram di prova per Francesca e per chi vuole usarlo.
Nome: **PaleocapaBot** — username: **PaleocapaBot**

Risponde solo con dati **pubblici** pubblicati sul sito
[ITIS P. Paleocapa](https://www.itispaleocapa.edu.it):
circolari pubbliche, orario delle classi (PDF pubblico), uscite/gite
citate nelle circolari pubbliche.

Non legge mail, non usa login, non vede circolari riservate.

## Cosa capisce (frasi normali, non solo comandi)

- **Classe**: `4mb`, `dove sta la 4MB?`, `dove si trova la classe 4 mb adesso`
  → dove si trova **adesso** la classe secondo l'orario ufficiale (aula,
  materia, docente, ora inizio/fine), cosa fa nell'**ora successiva** e,
  se oggi/domani è fuori per gita/cinema/teatro/progetto/visita secondo una
  circolare pubblica, te lo dice in testa con link. Se non trova uscite
  pubbliche lo dichiara (potrebbero essercene in circolari riservate).
- **Docente**: `Luzzana`, `Barbera`, `Zanotti`, `dove sta il prof
  Zanotti?`, `ZANO` → dove si trova adesso il docente (classe, aula,
  materia) e ora successiva, anche scrivendo solo il cognome. Il cognome
  viene collegato al codice incrociando i due PDF pubblici (orario classi
  con codici + orario aule con cognomi interi): 108 cognomi ricavati al
  test del 25/12/2026, che coprono 111 codici su 135 (es. Luzzana=LUZZ,
  Barbera=BARB, Zanotti=ZANO, Vitali=VITE). Restano 24 codici senza
  cognome ricavato: per quelli scrivi il codice (es. `ARCU`).
  Omonimi elencati tutti; se il cognome non è certo, mostra i codici
  possibili senza inventare.
- **Foto orario classe**: `orario 4mb`, `mandami l'orario della 4MB`,
  `/orario 4MB` → foto della pagina orario della classe ritagliata dal
  PDF ufficiale. `/orario 4MB lunedi` (anche `oggi`/`domani`) → testo
  di quel giorno.
- **Foto orario docente**: `orario Luzzana`, `orario Barbera`,
  `orario ZANO` → foto con la tabella settimanale del docente
  (Lun–Sab, 1ª–6ª ora, classe/materia/aula, celle vuote = ora libera),
  generata dai dati pubblici incrociati. Funziona per tutti i 108
  cognomi ricavati e, con il codice, anche per i 24 codici senza
  cognome. L'Orario Docenti ufficiale è riservato e non viene usato.
  Omonimi: il bot chiede il codice esatto.
- **Aule libere**: `aule libere 1 piano sede`,
  `che aule sono libere al primo piano della sede?`,
  `aule libere 2 piano sede`, `aule libere piano terra tessile`,
  `aule libere 1 piano informatica` e così via per sede, tintoria,
  informatica, elettrotecnica, meccanica, tessile/sistema moda, palestre
  e piani terra/1°/2°. Con ora specifica: `aule libere 4 ora 1 piano sede`,
  `aule libere quarta ora...`, `aule libere alle 11...`, anche con giorno:
  `domani alla quarta ora che aule sono libere in informatica primo piano?`,
  `aule libere lunedi 4 ora 1 piano sede`. Ore di lezione: 1ª 8–9, 2ª 9–10,
  3ª 10–11, 4ª 11–12, 5ª 12–13, 6ª 13–14. Dice anche fino a che ora
  restano libere. Regola dei codici aula: la lettera è la palazzina
  (T tessile, I informatica, M meccanica, E elettrotecnica) e il primo
  numero è piano+1 (1 = piano terra, 2 = 1° piano, 3 = 2° piano):
  T1-3 terra tessile, T2-3 1° piano tessile, I1-3 terra informatica,
  M1-8 terra meccanica, E2-3 1° piano elettrotecnica. Senza lettera è
  la sede, stessa regola: 1-… terra, 2-… 1° piano, 3-… 2° piano.
  Quindi `aule libere 3 piano sede` risponde che nell'orario pubblico
  non ci sono aule del 3° piano sede e suggerisce il 2° piano.
- **Corso serale IdA**: `3IAS`, `1AS`, `orario 3IAS`,
  `aule libere serale 2 piano elettrotecnica`,
  `aule libere 4 ora serale 1 piano meccanica`, `aule libere alle 19...`
  → classi serali pubbliche 1AS, 2AS, 3EAS, 4EAS, 5EAS, 3IAS, 4IAS,
  5IAS, 3MAS, 4MAS, 5MAS, Lun–Ven con fasce reali 17:05–18:00,
  18:00–18:55, 18:55–19:50, 19:50–20:45, 20:45–21:40, 21:40–22:35.
  Aula dalla assegnazione aule serali pubblica (es. 1AS in E2-1,
  3IAS in M3-8). Il docente serale **non** è indicato nell'orario
  pubblico serale e l'Orario Docenti serale non è pubblico: il bot lo
  dichiara senza inventarlo. La sera, `aule libere...` senza ora usa
  automaticamente la fascia serale in corso.
- **Progetti**: `che progetti ci sono oggi?`, `progetti domani`,
  `progetti lunedi`, `progetti 4MB`, `progetti con prof Zanotti`
  → progetti/attività/laboratori/corsi/PCTO/orientamento/cinema di quel
  giorno dalle circolari pubbliche, con classi, docente, ora e aula/luogo
  **solo se indicati in circolare** (altrimenti "non indicato in
  circolare"), ordinati per ora quando nota, con link.
- **Circolari e uscite**: `ultime circolari`, `circolari`, `/circolari`;
  `gite`, `uscite della 4MB`, `/gite 3MB`.
- Se non capisce, chiede chiarimento con esempi invece di dare errore.
- `/start` o `/aiuto` — esempi di frasi

## Il token (importante)

Il token che BotFather ti ha dato è come una password.

- **Non** scriverlo in chat.
- **Non** scriverlo nel codice.
- Va messo solo come variabile d'ambiente `TELEGRAM_BOT_TOKEN`
  sul servizio dove gira il bot (Railway, Fly.io o il tuo computer).

## Provarlo sul computer

Serve Python 3.11 o più nuovo.

```bash
cd paleocapa-bot
pip install -r requirements.txt
python bot.py --dry-run
```

Il dry-run testa il parsing senza token e senza Telegram.

Per avviarlo davvero (il token lo inserisci tu, nel terminale):

```bash
export TELEGRAM_BOT_TOKEN="incolla-qui-il-token"
python bot.py
```

Poi apri Telegram, cerca **@PaleocapaBot** e scrivi `/start`.
Finché il programma è acceso, il bot risponde. Se lo chiudi, si ferma.

## Farlo girare gratis su Railway

1. Crea un account su [railway.app](https://railway.app).
2. Metti questa cartella su GitHub (senza token: nel codice non c'è).
3. Su Railway: **New Project → Deploy from GitHub repo** e scegli il repo.
4. Railway legge `Procfile` e avvia `python bot.py` come worker.
5. Nel progetto vai in **Variables** e aggiungi:
   `TELEGRAM_BOT_TOKEN` = il token di BotFather.
6. Fai **Deploy**. Quando è verde, prova il bot su Telegram.

Nota: il piano gratuito ha un piccolo credito mensile. Un bot leggero
come questo di solito ci sta dentro, ma se il credito finisce il bot
si ferma fino al mese dopo o finché non passi al piano Hobby (circa 5 $/mese).

## Farlo girare gratis/economico su Fly.io

1. Crea un account su [fly.io](https://fly.io) e installa `flyctl`.
2. Nella cartella del bot:

```bash
fly launch --no-deploy   # scegli un nome unico, regione vicina (es. fra)
fly secrets set TELEGRAM_BOT_TOKEN="incolla-qui-il-token"
fly deploy
fly logs
```

Il file `fly.toml` è già pronto (macchina piccola, 256 MB).
Fly.io può chiedere una carta anche per il piano con credito gratuito.

## Aggiornare il bot su GitHub/Railway

Quando il codice cambia, su GitHub nel repo `Paleocapa-bot`:
**Add file → Upload files**, carica `bot.py`, `requirements.txt` e
`README.md` sostituendo i vecchi (stessi nomi), poi **Commit changes**.
Railway vede il nuovo commit e redeploya da solo: non serve toccare
il token nelle Variables.

## Limiti da sapere

- Vede solo quello che è pubblico sul sito. Circolari riservate ai docenti/ATA,
  comunicazioni sul registro e mail **non** le vede.
- Le gite le ricava dalle circolari pubbliche: se un'uscita è comunicata
  solo in modo riservato, il bot non la trova e lo dice.
- L'orario classi è un PDF a tabella (Untis): il bot lo legge per
  coordinate (giorni × ore × materia/docente/aula). Le materie restano
  abbreviate come nel PDF (es. "Sistemi e A", "Tecn. Mecca").
- "Dove sta adesso" segue l'orario ufficiale settimanale: **non** vede
  variazioni giornaliere, sostituzioni, festività/sospensioni didattiche,
  né uscite non citate in circolari pubbliche. In quei giorni la risposta
  può non corrispondere alla realtà.
- I docenti nell'orario classi sono codici di 4 lettere (ZANO, VITE...),
  ma l'Orario Aule pubblico riporta i cognomi interi: incrociando i due
  PDF per aula/giorno/ora/classe il bot ricava cognome→codice (108
  cognomi al test, 111 codici coperti su 135; 24 codici restano senza
  cognome e si cercano col codice). L'Orario Docenti resta riservato e
  non viene usato: la foto `orario <cognome>` è una tabella generata
  dai dati pubblici. Cognomi non ricavati o ambigui: il bot lo dichiara
  e propone i codici possibili.
- Aule libere: l'universo è solo le 85 aule/laboratori/palestre presenti
  nei PDF pubblici; aule mai in orario, uffici e locali a uso non
  programmato non compaiono. Mappa: lettera = palazzina (T/I/M/E),
  primo numero = piano+1 (1 terra, 2 primo piano, 3 secondo piano);
  senza lettera = sede (1- terra, 2- 1° piano, 3- 2° piano).
  Eccezioni verificate nei reparti reali: aula 1-8 al 1° piano sede,
  aule tintoria (1-12, 1-14, 1-15, 1-17, 1-90…1-96) al piano terra
  (incluse in `aule libere piano terra sede` e cercabili con
  `aule libere tintoria`). Palestre e laboratori tessili con solo nome
  (Lab. Tecn. Tessili e Aula, Lab. Terr. Occup.) non hanno codice/piano
  in orario: compaiono senza filtro piano, non in una ricerca per piano.
- Progetti/uscite: solo circolari pubbliche recenti, con date/classi
  estratte da oggetto/testo. Docente, ora e aula spesso mancano in
  circolare e vengono dichiarati "non indicato". Una circolare con più
  date/classi può essere riassunta in modo grossolano: il link fa fede.
- La foto orario è la pagina della classe ritagliata sulla tabella
  (1599×1563 px): su telefono si legge bene, ingrandendo con le dita.
- Corso serale: coperto dai PDF pubblici serali (orario classi dal
  19.10.26 + assegnazione aule 2026/27). Limiti: solo materie e aula
  assegnata, niente docenti serali (non pubblici), laboratori serali
  senza aula specifica in orario, niente sabato serale.
- Se la scuola cambia indirizzi o struttura del sito, potrebbe servire
  aggiornare gli URL in `bot.py` (liste `CIRCOLARI_URLS` e `ORARIO_URLS`).
- Prima di condividerlo con tante persone, vale la pena chiedere alla
  scuola se va bene usare il nome Paleocapa per un bot non ufficiale.
