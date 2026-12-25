# PaleocapaBot

Bot Telegram di prova per Francesca e per chi vuole usarlo.
Nome: **PaleocapaBot** — username: **PaleocapaBot**

Risponde solo con dati **pubblici** pubblicati sul sito
[ITIS P. Paleocapa](https://www.itispaleocapa.edu.it):
circolari pubbliche, orario delle classi (PDF pubblico), uscite/gite
citate nelle circolari pubbliche.

Non legge mail, non usa login, non vede circolari riservate.

*Bot non ufficiale, utilizza solo dati pubblici del sito
scolastico - www.itispaleocapa.edu.it*

© ***<u>Francesca Farese</u>***

## Formato risposte

Risposte corte, senza disclaimer ripetuti. Formattazione Telegram HTML
approvata da Francesca: **classi in grassetto+corsivo**,
**cognomi/codici docenti in grassetto+corsivo**,
aule *in corsivo+sottolineato*. Mai "Poi": si scrive "Ora successiva".
Esempio:
📍 ***4MB*** — lunedì 09:30
Adesso (9:00–10:00): Meccanica · ***ZANO*** · *<u>Aula M3-3</u>*
Ora successiva (10:00–11:00): Matematica · ***DELU*** · *<u>Aula M3-3</u>*

## Cosa capisce (frasi normali, non solo comandi)

- **Classe**: `4mb`, `dove sta la 4MB?`, `dove si trova la classe 4 mb adesso`
  → dove si trova **adesso** la classe secondo l'orario ufficiale (aula,
  materia, docente, ora inizio/fine), cosa fa nell'**ora successiva** e,
  se oggi/domani è fuori per gita/cinema/teatro/progetto/visita secondo una
  circolare pubblica, te lo dice in testa con link.
- **Docente**: `Luzzana`, `Barbera`, `Zanotti`, `dove sta il prof
  Zanotti?`, `ZANO` → dove si trova adesso il docente (classe, aula,
  materia) e ora successiva, anche scrivendo solo il cognome.
  **Regola codice docente** (spiegata anche in `/start`): il codice
  sono le prime 4 lettere del cognome (Luzzana → LUZZ,
  Muzzupappa → MUZZ, Barbera → BARB); se due docenti hanno lo stesso
  cognome, 3 lettere del cognome + iniziale del nome. Col cognome il
  bot ricava il codice con questa regola; gestisce apostrofi/accenti/spazi
  (D'Angelo → DANG, De Luca → DELU) e cognomi corti di 3 lettere
  (varianti 3+iniziale). Se esistono più codici compatibili (omonimi
  reali, es. Corna → CORC/CORM, o codici con le stesse prime 3
  lettere) li elenca tutti con la risposta di ciascuno e chiede
  l'iniziale del nome (`Corna M`) o il codice esatto, senza inventare.
  In più, quando l'Orario Aule è leggibile, il cognome viene collegato
  al codice incrociando orario classi (codici) e Orario Aule (cognomi
  interi): 108 cognomi ricavati al test del 25/12/2026, che coprono
  111 codici su 135. Nessuna mappa cognomi da documenti riservati è
  incorporata nel codice.
- **Docente/classe a un'ora e giorno precisi**: `Luzzana 1 ora lunedì`,
  `Luzzana lunedì 1 ora`, `dove va la Luzzana lunedì alla prima ora?`,
  `Barbera 3 ora martedì`, `4MB 2 ora venerdì`, `5mb 2 ora mercoledì`,
  anche `1ª ora`, `prima ora`, `alle 8`, senza giorno = oggi, e
  `3IAS 2 ora serale lunedì` per il serale → dove va a quell'ora quel
  giorno (classe/materia/aula, fascia oraria); se è ora libera lo dice
  e indica la prossima lezione.
- **Chi c'è in un'aula**: `aula M3-3`, `chi c'è in aula 2-5?`,
  `aula I2-3 3 ora lunedì` → adesso o all'ora richiesta: classe,
  materia, docente e ora successiva; se libera, prossima occupazione.
  Codici con/senza lettera (T/I/M/E o sede).
- **Giornata in testo breve**: `oggi 4MB`, `domani 5MB`, `lunedì 4MB`,
  `oggi Luzzana` → giornata ora per ora in testo inolrabile, senza
  immagine, ore libere incluse.
- **Palestra libera**: `palestra libera`, `palestre libere 3 ora` →
  quali spazi scienze motorie (Palestra 1, Palestra 2, Palestra Fit,
  Sp.Baskin, come compaiono in orario) sono liberi adesso/all'ora
  richiesta. Se uno spazio non è in orario pubblico, non compare.
- **Chi esce prima**: `quale classe esce prima oggi?`,
  `chi esce prima domani?`, `chi esce prima in meccanica?` (anche per
  edificio/piano) → classi raggruppate per ora di fine lezioni, dalle
  più presto, utile per i reparti che si svuotano.
- **Foto orario classe**: `orario 4mb`, `mandami l'orario della 4MB`,
  `/orario 4MB` → foto della pagina orario della classe ritagliata dal
  PDF ufficiale. `/orario 4MB lunedi` (anche `oggi`/`domani`) → testo
  di quel giorno.
- **Foto orario docente**: `orario Luzzana`, `orario Barbera`,
  `orario ZANO` → foto con la tabella settimanale del docente
  (Lun–Sab, 1ª–6ª ora, classe/materia/aula, celle vuote = ora libera),
  generata dai dati pubblici. Funziona col codice e col cognome
  (codice ricavato dalla regola prime 4 lettere). L'Orario Docenti
  ufficiale è riservato e non viene
  usato. Omonimi/più codici compatibili: il bot li elenca e chiede
  l'iniziale del nome o il codice esatto.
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
  restano libere: se la prossima occupazione è del corso serale lo
  dichiara esplicitamente con gli orari serali reali (es. "Aula M1-8
  libera fino alle 18:00, poi occupata dal serale: 3MAS MAT
  18:00–18:55"), senza farla sembrare libera tutto il giorno; se in
  un giorno con serale (lun–ven) non c'è nessuna occupazione
  successiva, dice "fino a fine giornata (nessuna occupazione
  serale)". Stessa dichiarazione per `aule libere adesso`, chi c'è
  in un'aula (`aula M1-8`, `aula M1-8 3 ora lunedì`), palestre e
  laboratorio LTO. **Occupazione da progetti pubblici**: se una
  circolare pubblica di progetto/PON/POC/STEM/PNRR/corso/
  laboratorio pomeridiano indica esplicitamente **aula + giorno +
  orari**, quell'aula non risulta libera in quella fascia e viene
  elencata come "occupata 14:30–16:30 Nome progetto · Circ. n. X"
  (numero = link alla circolare); se il progetto è più tardi quel
  giorno, "libera fino alle 14:30, poi occupata da progetto
  pubblico", anche prima dell'occupazione serale. Vale per
  `aule libere...` (anche pomeridiane: `aule libere alle 15
  meccanica`, `aule libere adesso` alle 15), chi c'è in aula
  (`aula M3-3`, `aula M3-3 alle 15:30`), palestre e LTO. Solo
  dati pubblici, nessun login: testo pagina circolare e, se non
  basta, testo del PDF pubblico. Se la circolare è **riservata**
  o **senza aula/orari** (o con pairing aula-orario ambiguo),
  niente viene inventato: una riga breve dichiara che
  l'occupazione da alcuni progetti pubblici di quel giorno non è
  verificabile, con link alle circolari. Regola dei codici aula:
  la lettera è la palazzina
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
  pubblico serale e l'Orario Docenti serale non è pubblico. La sera,
  `aule libere...` senza ora usa
  automaticamente la fascia serale in corso.
- **Progetti**: `che progetti ci sono oggi?`, `progetti domani`,
  `progetti lunedi`, `progetti 4MB`, `progetti con prof Zanotti`
  → progetti/attività/laboratori/corsi/PCTO/orientamento/cinema di quel
  giorno dalle circolari pubbliche, con classi, docente, ora e aula/luogo
  **solo se indicati in circolare**, ordinati per ora quando nota,
  con link cliccabile sul titolo. Gli stessi progetti pubblici con
  aula+giorno+orari espliciti segnano l'aula occupata in
  `aule libere...`, chi c'è in aula, palestre e LTO (vedi Aule
  libere).
- **Circolari e uscite**: `ultime circolari`, `circolari`, `/circolari`;
  `gite`, `uscite della 4MB`, `/gite 3MB`.
- **Ultima circolare**: `ultima circolare` da sola → manda l'ultima
  circolare pubblica con **PDF come documento**. Se l'ultima in
  assoluto è riservata, lo dichiara con link + "accedi con la tua
  mail scolastica" e manda l'ultima pubblica, dicendolo.
- **Segnalazioni**: `segnalazione <messaggio>` o
  `/segnalazione <messaggio>` → il bot inoltra la segnalazione
  **solo a Francesca** (amministratrice, `ADMIN_TELEGRAM_ID` se
  impostata) con nome/username del mittente, e risponde "Grazie,
  segnalazione inviata a Francesca." Senza testo spiega come usarlo
  con esempio. Anti-spam: massimo 5 segnalazioni all'ora per utente.
- **PDF di una circolare**: `circolare 345`, `circ. 345`,
  `circolare n. 345`, `/circolare 345` → il bot trova la circolare
  pubblica più recente con quel numero sul sito e invia il **PDF vero
  come documento Telegram**, con didascalia breve (numero, oggetto,
  data, link alla pagina). Se ci sono più allegati PDF pubblici li
  invia tutti (massimo 5 documenti; gli altri, o quelli sopra il
  limite Telegram di 50 MB, vengono elencati con link). Se la
  circolare è riservata o non pubblica, lo dice e manda solo il link
  alla pagina: non legge niente senza login e non manda la circolare
  dell'anno prima con lo stesso numero. Il link "Genera PDF" del sito
  non viene usato: genera solo una copertina, non il contenuto.
- **Sospensione didattica / festività**: se oggi/domani/data chiesta
  cade in sospensione, festività o vacanze, le risposte classe/
  docente/aule libere/palestra/chi esce prima/giornata iniziano con
  una riga breve (es. "🎄 Vacanze natalizie: oggi non ci sono
  lezioni. Riprendono giovedì 7/1/2027.") e mostrano prossima lezione
  o orario teorico dichiarato, mai la classe "in aula adesso".
  `c'è scuola oggi?`, `domani c'è lezione?`,
  `quando riprendono le lezioni?` rispondono con le date.
  Date verificate 25/12/2026 su calendario regionale USR Lombardia/MIM
  (lezioni 14/9/2026–8/6/2027; Natale 23/12/2026–6/1/2027;
  Carnevale 8–9/2/2027; Pasqua 25–30/3/2027; festività nazionali) e
  pagina pubblica Orari Uffici per le chiusure istituto
  (7/12/2026, 24/12, 31/12, 2/1/2027, 27/3, 24/7, 31/7, 7/8, 14/8,
  21/8, 26/8/2027 Santo Patrono). Tabella 2026/27 nel codice:
  **a settembre va aggiornata** per il nuovo anno. Stessa logica per
  il corso serale.
- **Circolare riservata**: `circolare 414` se riservata → link diretto
  alla pagina e "accedi con la tua mail scolastica". Nessuna
  credenziale chiesta dal bot, nessun login nel bot.
- **Ricerca in orario**: `quando ha lezione la 4MB con Luzzana?`,
  `che classi ha Luzzana?`, `quando fa matematica la 4MB?` → risposte
  corte raggruppate per giorno, ore consecutive unite. Una materia da
  sola (`matematica`, `religione`, `italiano`, anche `docenti di
  matematica` / `chi insegna religione?`) non è un cognome docente:
  il bot elenca **tutti i docenti di quella materia** dall'orario
  pubblico classi (codice docente, cognome solo se pubblico/
  verificato, mai inventato, e classi in cui la insegna) e sotto
  aggiunge "Se vuoi gli orari di una classe, scrivi: quando fa
  [materia] la 4MB?". Varianti gestite: religione/IRC (IRC serale
  senza docente indicato, dichiarato), educazione fisica/scienze
  motorie = "Sc. Motorie", matematica = "Matematica" + "MAT" serale.
  Materia assente dall'orario pubblico: detto breve con la frase
  comandi/aiuto.
- **Aule libere adesso** (senza piano/palazzina): elenco breve
  raggruppato per edificio/piano, con fino a che ora.
- **Cosa c'è oggi a scuola?**: riassunto corto da circolari pubbliche
  (uscite, progetti, eventi, Museo se oggi) con link; se sospensione
  lo dice.
- **Museo T.I.M.E.**: `cosa c'è al Museo oggi?` (anche domani/data) →
  per ogni evento da circolari pubbliche: nome, da che ora a che ora
  (o "orario non indicato in circolare"), numero circolare, link e
  **PDF inviato come documento**; più eventi = tutti; nessun evento
  quel giorno = "Oggi non è previsto nessun evento al Museo T.I.M.E."
  più info aperture su prenotazione e link alla pagina pubblica
  https://www.itispaleocapa.edu.it/museo-time/ . Con `eventi museo
  time` senza giorno, se non c'è nessun prossimo evento mostra
  **l'ultimo già passato** dichiarandolo tale (nome, data, orari,
  numero circolare, link e PDF); un giorno preciso passato viene
  dichiarato già passato. Circolare riservata: link + mail
  scolastica, niente PDF. Nessuna data inventata.
- **Segreteria**: `segreteria`, `segreteria domani`,
  `segreteria giovedì` → orari di quel giorno dalla pagina pubblica
  Orari Uffici 2026/2027 (riletta periodicamente, cache 1 ora):
  lun–sab 10:45–13:00, giovedì anche 14:30–16:30; in sospensione
  didattica uffici per utenza 10:00–13:00; domenica/festività/
  chiusura istituto = chiusa + prossima apertura. Link alla pagina
  in risposta. La vecchia pagina servizio segreteria con orari
  diversi non viene usata.
- **Palestra 1 / 2 / Baskin / Fit / Laboratorio LTO**: `palestra 1`,
  `palestra 2`, `baskin`, `spazio baskin`, `palestra fit`, `LTO`,
  `laboratorio LTO`, `aula LTO` → chi c'è adesso + ora successiva
  (classe/docente se in orario pubblico), anche con ora/giorno
  chiesti, inclusa l'occupazione da progetti pubblici con
  aula+giorno+orari in circolare (nome/orari/numero+link). Per LTO
  anche eventi/corsi da circolari pubbliche oggi/prossimi; se LTO
  non risulta occupato nell'orario pubblico lo dice e dà la
  prossima occupazione se presente.
- **Tra un'ora / uscita**: `dove sta la 4MB tra un'ora?`,
  `tra 2 ore`; `a che ora esce la 4MB oggi?` → ultima ora, aula,
  docente.
- **Telefono / indirizzo**: `telefono scuola` → centralino
  035 319388; `indirizzo scuola` → Via Mauro Gavazzeni 29,
  24125 Bergamo (dati pubblici dal sito).
- **Prossimo evento imminente** (regola di Francesca): `open day`,
  `espericiclo`, `corsi di recupero`, `cdc` / `consiglio di classe`
  (anche `cdc 4MB` per classe), `consiglio di istituto`,
  `collegio docenti`, `ricevimento genitori` / `colloqui`,
  `assemblea sindacale`, `scioperi` → manda **solo il prossimo
  imminente**. Singolare e plurale danno la stessa risposta:
  `consigli di classe`, `consigli di istituto`, `collegi docenti`,
  `assemblee sindacali`, `ricevimenti genitori`, `open days`,
  `espericicli`, `sciopero`/`scioperi`; anche con classe, es.
  `consiglio di classe 3IA`, `cdc 3IA`, `consigli di classe 3IA`.
  L'evento viene dalle circolari pubbliche (nome, giorno, orari o
  "orario non indicato in circolare", numero circolare, link e
  **PDF come documento**; per i corsi di recupero anche materia,
  classi e aula se indicata), poi "Ci sono altri eventi i giorni
  [date]. Se vuoi sapere un altro evento, scrivi: **[comando]
  [giorno]**". Con giorno preciso (`open day 15 gennaio`,
  `espericiclo 15 gennaio`, `cdc 15 gennaio`, `scioperi 15 gennaio`)
  → evento di quel giorno o "quel giorno non è previsto nessun…";
  se quel giorno è passato, l'evento viene dichiarato **già
  passato**. Se non c'è nessun prossimo evento in programma, mostra
  **l'ultimo già passato** dichiarandolo tale (nome, data, orari se
  indicati, numero circolare, link e PDF), invece del solo "nessun
  evento"; se esiste anche una circolare sul tema senza data
  visibile nelle informazioni pubbliche, la segnala. Circolare riservata
  (frequente per CdC e consiglio di istituto): link + "accedi con
  la tua mail scolastica", niente PDF. Se la data non è nelle
  informazioni pubbliche, lo dichiara senza inventarla.
- **Scioperi anche online**: `scioperi` / `prossimo sciopero` →
  fonti pubbliche in ordine: circolari pubbliche della scuola su
  sciopero comparto scuola + **Cruscotto degli scioperi nel
  pubblico impiego** (Dipartimento della Funzione Pubblica,
  https://crusc-gepas.perlapa.gov.it/ , API pubblica senza login).
  Solo scioperi che interessano il comparto scuola/personale
  scolastico nazionale o Bergamo/Lombardia; esclusi trasporti
  locali di altre città e scioperi revocati/differiti. Prossimo
  imminente con data, chi lo ha proclamato se indicato, intera
  giornata/orari, link fonte e PDF circolare scuola se esiste; poi
  altre date + `scioperi [giorno]`. Senza prossimi scioperi mostra
  l'ultimo già passato (circolare scuola o Cruscotto, che viene
  interrogato anche sul passato recente), dichiarato tale. Se la fonte online è
  irraggiungibile: "Il sito della scuola non risponde, riprova più
  tardi" dichiarando la fonte non raggiungibile. Nessuna data
  inventata (al 25/12/2026 nessun sciopero scuola di gennaio nelle
  fonti controllate, ultimo 18/12/2026).
- **Email uffici pubblici**: `ufficio personale`, `ufficio
  didattica`, `affari generali`, `dsga`, `ufficio tecnico`,
  `dirigente`, `segreteria email`, `email scuola`, `pec`,
  `email uffici` → solo indirizzi **verificati pubblici** sul sito
  (pagina Contatti, organigramma PaleoGramma 2026/27, documenti
  pubblici), mai inventati: didattica@, affarigenerali@, dsga@,
  ufficiotecnico@, dirigente@, segreteriadirigenza@,
  staff.didattica@, staff.organizzazione@, inclusione@,
  didatticaserale@, rspp@ (tutti @itispaleocapa.it), mail
  istituzionale bgtf010003@istruzione.it, PEC
  bgtf010003@pec.istruzione.it. **personale@itispaleocapa.it non
  risulta pubblicata sul sito pubblico** (verificato 25/12/2026):
  a `ufficio personale` il bot risponde che non c'è una mail
  pubblica verificata e non la inventa, dando mail istituzionale,
  centralino ed elenco degli uffici pubblici disponibili. Qualsiasi
  richiesta con `ufficio ...` (`Ufficio contabilità` da solo,
  `email ufficio contabilità`, `telefono ufficio contabilità`,
  `ufficio acquisti`, `ufficio cassa`) è gestita come ufficio
  **prima** del riconoscimento docente: se l'ufficio non è tra
  quelli pubblici verificati, il bot dice che non c'è una mail né
  un telefono pubblico verificato per quell'ufficio, con mail
  istituzionale bgtf010003@istruzione.it, centralino 035 319388 ed
  elenco uffici pubblici disponibili, senza mai parlare di
  docente/codice.
- **Telefoni pubblici**: `telefono ufficio personale`,
  `telefono segreteria`, `numeri telefono`, `telefoni uffici` →
  unico numero pubblico verificato sul sito: centralino
  **035 319388**. Nessun numero diretto/interno degli uffici è
  pubblicato: il bot lo dice e rimanda al centralino. Mai numeri
  privati/personali.
- **Modulistica**: `modulistica` / `moduli` / `modulistica
  personale` → link alla **Modulistica per le Famiglie** (pubblica:
  https://www.itispaleocapa.edu.it/tipologia-documento/modulistica-famiglie/)
  e nota che la **modulistica per il personale è in area
  riservata** (dopo autenticazione): accedi sul sito con la tua
  mail scolastica, link
  https://www.itispaleocapa.edu.it/tipologia-documento/modulistica-personale/ .
  Nessun modulo riservato viene scaricato o inviato dal bot.
- **Campanella / ora a scuola**: `quando suona la campanella?` →
  fine dell'ora in corso e minuti mancanti; `che ora è a scuola?` →
  ora Europe/Rome e ora di lezione (diurno 1ª–6ª 8:00–14:00, serale
  17:05–22:35). Fuori orario/sospensione lo dice breve.
- **Sito giù**: in tutti i flussi che leggono il sito (orari,
  circolari, PDF, Museo, segreteria, progetti, gite, cosa c'è oggi)
  un timeout/errore di rete non lascia mai silenzio né errori
  tecnici: il bot risponde "Il sito della scuola non risponde,
  riprova più tardi." Se ha dati validi in cache (o gli orari
  segreteria verificati) risponde con quelli dichiarando l'avviso.
- **Classe inesistente**: in tutti i flussi (classe da sola,
  orario classe, `cdc 9ZZ`, quando fa materia, tra un'ora, a che
  ora esce, gite/progetti per classe...) → "Classe 9ZZ non trovata,
  controlla la sigla. Es. 4MB" + "Scrivi comandi o aiuto per
  leggere i comandi.", mai risposta inventata o generica. Typo
  classe (`4BM`) → suggerisce l'unica classe vicina esistente
  senza rispondere come se fosse quella. Docente non trovato →
  regola codice; typo cognome → suggerisce l'unico cognome
  pubblico vicino senza rispondere come quel docente.
- **Errori di battitura evidenti**: comando/materia/tema noto con
  typo (`matematca`, `consiglio di classee`, `espericilco`,
  `segretria`, `circolrai`...) → "Forse intendevi [corretto]?" e
  comunque la risposta giusta. Solo correzioni molto probabili
  (stessa iniziale, distanza 1, candidato unico); mai indovinare
  a caso cognomi/classi.
- Se non capisce, risponde breve: "Non ho capito, **scrivi comandi
  o aiuto per leggere i comandi**." con esempi.
- `/start` — messaggio di benvenuto **corto** approvato da Francesca:
  solo 3 esempi (classe, cognome docente senza esempi con cognomi,
  aule libere), regola codice docente, riga bot non ufficiale/dati
  pubblici e © Francesca Farese. `/aiuto` (e **`comandi`** o
  **`aiuto`** da soli) — elenco di **tutti** i comandi nel formato
  approvato da Francesca: "il comando lo fai in grassetto e la
  risposta in corsivo. Ogni comando vai a capo", cioè una riga per
  comando `<b>comando</b> → <i>risposta</i>`, inclusi open day,
  espericiclo, corsi di recupero, cdc, consiglio di istituto,
  collegio docenti, ricevimento genitori, assemblea sindacale,
  scioperi, email/telefoni uffici, modulistica e segnalazione.
  Chiusura: bot non ufficiale + © Francesca Farese.

## Si aggiorna da solo a nuovo anno?

In gran parte sì, senza ricaricare codice:

- **Circolari, uscite e progetti**: letti dal sito pubblico con cache
  di 15 minuti. Le circolari nuove compaiono da sole; l'ordine è
  quello della pagina (più recenti prima), quindi anche quando a
  nuovo anno la numerazione riparte da 1 il bot mostra quelle giuste.
  Niente avvisi push per le nuove circolari, per scelta: arrivano via
  mail a tutto il personale.
- **Orari classi, aule e serale**: nessun ID di download è scritto nel
  codice. A ogni refresh (cache 1 ora) il bot riscopre i link PDF
  dalle pagine pubbliche orario-classi / orario-aule / corso serale,
  sceglie il file più probabile (parole nel link, anno più recente) e
  lo valida parsandolo: quando la scuola pubblica gli orari del nuovo
  anno con nuovi file, li prende da solo. Nuove classi e nuovi codici
  docente vengono ricavati automaticamente dai PDF. Verifica cosa
  prenderebbe oggi con: `python bot.py --discover`
- **Fallback**: se al refresh il sito è giù o la pagina è cambiata e la
  nuova lettura è vuota, il bot continua a usare l'ultimo orario/
  elenco circolari valido invece di restare senza dati.
- **Potrebbe richiedere un intervento**: se la scuola cambia struttura
  o indirizzi delle pagine orari (slug nuovi non tra quelli provati),
  formato dei PDF Untis, fasce orarie serali o nomi delle palestre.
  La mappa edifici/piani (lettera T/I/M/E, primo numero = piano+1,
  senza lettera sede) è stabile finché i codici aula restano questi.
- **Attenzione cognomi docente**: la mappa cognome→codice si ricava
  incrociando orario classi e Orario Aule. Al controllo del 25/12/2026
  la pagina Orario Aule sul sito risulta "Contenuto riservato al
  personale scolastico" e non espone il PDF senza login: su Railway,
  senza login, la mappa cognomi può quindi restare vuota. In quel caso
  la ricerca per cognome usa la regola (prime 4 lettere del cognome:
  Luzzana → LUZZ, Muzzupappa → MUZZ) e,
  se più codici sono compatibili, li elenca chiedendo l'iniziale del
  nome o il codice esatto. La ricerca per codice funziona sempre.
  Se la scuola rende di nuovo pubblico l'Orario Aule, il bot lo
  riscopre e ricava i cognomi da solo.

## Statistiche d'uso (solo amministratrice)

Scrivendo `/statistiche` (oppure `statistiche`) l'amministratrice
Francesca vede contatori aggregati: utenti unici totali, utenti attivi
oggi e negli ultimi 7 giorni, messaggi totali e di oggi, conteggio per
tipo di richiesta (classe, docente, aule libere, orario foto, progetti,
circolari, gite, altro/non capito), prima e ultima attività.

- Risponde **solo** all'account Telegram di Francesca
  (ID `785036726`, che non è una credenziale). A chiunque altro il bot
  risponde che il comando è riservato all'amministratrice, senza
  mostrare nessuna statistica. `/start` e `/aiuto` non pubblicizzano
  questo comando.
- Per cambiare amministratrice senza toccare il codice: su Railway,
  in **Variables**, impostare `ADMIN_TELEGRAM_ID` con il nuovo ID
  numerico. Se impostata e valida, ha precedenza sul default nel
  codice; poi fare redeploy.
- Privacy: vengono salvati solo contatori aggregati e un hash
  dell'ID Telegram di ciascun utente (per contare gli utenti unici).
  Non viene registrato il contenuto delle domande né chi ha cercato
  cosa, e non ci sono elenchi nominativi. Il comando `/statistiche`
  stesso non viene conteggiato.
- I contatori stanno in memoria e in un file JSON locale
  (`stats.json`, escluso da Git). **Su Railway senza volume i dati si
  azzerano a ogni redeploy/riavvio**; per renderli permanenti serve
  collegare un volume Railway (e puntare la variabile `STATS_FILE`
  al percorso sul volume) oppure un database.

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
  comunicazioni sul registro e mail **non** le vede. Per `circolare <numero>`
  invia solo PDF incorporati/allegati nella pagina pubblica; se la pagina
  pubblica non ha PDF, o il file supera i 50 MB di Telegram, manda il link.
- Le gite le ricava dalle circolari pubbliche: se un'uscita è comunicata
  solo in modo riservato, il bot non la trova e lo dice.
- L'orario classi è un PDF a tabella (Untis): il bot lo legge per
  coordinate (giorni × ore × materia/docente/aula). Le materie restano
  abbreviate come nel PDF (es. "Sistemi e A", "Tecn. Mecca").
- "Dove sta adesso" segue l'orario ufficiale settimanale: **non** vede
  variazioni giornaliere, sostituzioni, né uscite non citate in
  circolari pubbliche. Festività/sospensioni/chiusure istituto
  2026/27 verificate vengono invece riconosciute e dichiarate
  (tabella da aggiornare a settembre per il nuovo anno); eventuali
  ponti/chiusure deliberate e non pubbliche non sono inclusi.
- I docenti nell'orario classi sono codici di 4 lettere (LUZZ, MUZZ,
  BARB...): prime 4 lettere del cognome, con omonimi 3 lettere +
  iniziale del nome. Col cognome il bot ricava il codice con questa
  regola e lo dichiara; se più codici sono compatibili li elenca e
  chiede l'iniziale del nome o il codice esatto. Quando l'Orario Aule
  è pubblico, incrociando i due PDF ricava anche cognome→codice
  (108 cognomi al test, 111 codici coperti su 135). Nessuna mappa da
  documenti riservati è nel codice. L'Orario Docenti resta riservato
  e non viene usato: la foto `orario <cognome>` è una tabella
  generata dai dati pubblici.
- Aule libere: l'universo è solo le 85 aule/laboratori/palestre presenti
  nei PDF pubblici, più l'eventuale aula di un progetto pubblico
  quel giorno; aule mai in orario, uffici e locali a uso non
  programmato non compaiono. Occupazione da progetti: solo
  circolari pubbliche recenti il cui titolo/testo indica progetto/
  PON/POC/STEM/PNRR/corso/laboratorio pomeridiano e che indicano
  esplicitamente aula+giorno+orari associabili senza ambiguità
  (testo pagina, poi PDF pubblico se la pagina non basta).
  Circolare riservata, senza aula/orari o con pairing ambiguo:
  occupazione non verificabile, dichiarata con link, mai
  inventata. "Palestra" senza numero non viene segnata.
  Mappa: lettera = palazzina (T/I/M/E),
  primo numero = piano+1 (1 terra, 2 primo piano, 3 secondo piano);
  senza lettera = sede (1- terra, 2- 1° piano, 3- 2° piano).
  Eccezioni verificate nei reparti reali: aula 1-8 al 1° piano sede,
  aule tintoria (1-12, 1-14, 1-15, 1-17, 1-90…1-96) al piano terra
  (incluse in `aule libere piano terra sede` e cercabili con
  `aule libere tintoria`). Palestre e laboratori tessili con solo nome
  (Lab. Tecn. Tessili e Aula, Lab. Terr. Occup.) non hanno codice/piano
  in orario: compaiono senza filtro piano, non in una ricerca per piano.
- Eventi imminenti (open day, espericiclo, recupero, CdC, consiglio
  di istituto, collegio, ricevimento, assemblea): solo circolari
  pubbliche; date/orari estratti da oggetto/testo, campi mancanti
  dichiarati. Molti CdC/consigli possono stare in circolari
  riservate: in quel caso solo link + mail scolastica. Scioperi:
  circolari scuola + Cruscotto Funzione Pubblica, filtrati sul
  comparto scuola nazionale/Bergamo-Lombardia, revocati esclusi.
- Email/telefoni: solo quelli verificati pubblici sul sito;
  personale@ non risulta pubblicata e non viene data; unico
  telefono pubblico il centralino 035 319388, nessun interno.
  Modulistica personale riservata: solo link, nessun modulo.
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
