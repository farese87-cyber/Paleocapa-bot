# PaleocapaBot

Bot Telegram di prova per Francesca e per chi vuole usarlo.
Nome: **PaleocapaBot** — username: **PaleocapaBot**

Risponde solo con dati **pubblici** pubblicati sul sito
[ITIS P. Paleocapa](https://www.itispaleocapa.edu.it):
circolari pubbliche, orario delle classi (PDF pubblico), uscite/gite
citate nelle circolari pubbliche.

Non legge mail, non usa login, non vede circolari riservate.

## Comandi

- `/start` o `/aiuto` — elenco comandi
- `/circolari` — ultime circolari pubbliche, con link
- `/orario 1EA` — orario di una classe dal PDF pubblico
- `/gite` — uscite e gite trovate nelle ultime circolari pubbliche
- `/gite 3MB` — uscite di una classe precisa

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

## Limiti da sapere

- Vede solo quello che è pubblico sul sito. Circolari riservate ai docenti/ATA,
  comunicazioni sul registro e mail **non** le vede.
- Le gite le ricava dalle circolari pubbliche: se un'uscita è comunicata
  solo in modo riservato, il bot non la trova e lo dice.
- L'orario classi è un PDF a tabella (Untis): il bot trova la pagina della
  classe e manda un estratto + link al PDF. Per leggere bene le materie
  conviene aprire il PDF.
- Se la scuola cambia indirizzi o struttura del sito, potrebbe servire
  aggiornare gli URL in `bot.py` (liste `CIRCOLARI_URLS` e `ORARIO_URLS`).
- Prima di condividerlo con tante persone, vale la pena chiedere alla
  scuola se va bene usare il nome Paleocapa per un bot non ufficiale.
