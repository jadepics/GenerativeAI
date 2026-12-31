# AIppunti–WorldBench — Versione 2 (prima pipeline agentica)

## WorldBench

La [Ground Truth preliminare segmentata](worldbench/README.md#gt-segmentata) lavora
sugli originali privati. Conserva unità e fatti con provenienza, assegna i punteggi
durante la revisione locale e consolida deterministicamente in Python.
L’incremento 5 resta aperto. Le prove offline WorldBench hanno superato 157 test.
La qualità reale, la sostenibilità sul piano gratuito per 90 minuti e il formato
per Persona 3 richiedono ancora verifica. Controllare budget e autorizzazioni prima
di ogni invio.
## AIppunti

AIppunti v2 usa un orchestratore LLM con **tool calling locale**, trascrive audio con Groq, estrae testo da PDF e genera appunti in Markdown e PDF. La CLI autonoma conserva il manifest, gli eventi e gli artefatti di ogni run. La pipeline è stata provata con Groq. I test locali simulano le risposte dei provider.

## Requisiti

- Windows, macOS o Linux, **Python >= 3.10**.
- Connessione internet alle API di Groq solo per modelli/STT. Non è prevista ricerca web.
- Account Groq con **piano Free** e **API key personale**, creata su https://console.groq.com/keys .
- Si raccomanda di **non attivare** una carta/piano a pagamento per il progetto a budget zero; l'applicazione non può ispezionare tutte le impostazioni di fatturazione di Groq.

## 1. Configurare il clone locale

Dopo il clone o il pull, esegui il setup dalla root del repository. Il setup
crea `.venv`, installa le dipendenze da `requirements.txt` e copia
`aippunti/.env.example` in `aippunti/.env` solo al primo avvio. Il file
`.env` già presente viene conservato anche quando ripeti il setup.

Su Windows PowerShell, prepara l'ambiente e verifica AIppunti con i test locali.

```powershell
py -3 run_aippunti.py --setup
py -3 run_aippunti.py --help
.\.venv\Scripts\python.exe -B -m unittest tests.test_foundation tests.test_agent tests.test_rag tests.test_notes_review
```

Su macOS e Linux, usa `python3` al posto di `py -3` e `./.venv/bin/python`
al posto di `.\.venv\Scripts\python.exe`. Il setup scarica le dipendenze
Python. La verifica successiva usa provider simulati e funziona senza
chiavi API. Ripeti il setup dopo un aggiornamento di `requirements.txt`.

Per la prima prova con Groq, apri `aippunti/.env` e imposta `GROQ_API_KEY`.

```ini
GROQ_API_KEY=gsk_LA_TUA_CHIAVE_REALE
AIPPUNTI_ORCHESTRATOR_MODEL=openai/gpt-oss-120b
```

Le altre impostazioni possono rimanere quelle proposte in `.env.example`. `GROQ_API_KEY` è un segreto: non condividerla e non pubblicare `.env` su GitHub.

Per segmentare MP3 e M4A, installa anche FFmpeg e rendi disponibili
`ffmpeg` e `ffprobe` nel PATH.

## 2. Controlla la connessione senza spendere quote di chat

Dalla root del repository:

```powershell
py -3 run_aippunti.py --check-groq
```

Esegue `GET /models` e stampa se i modelli configurati sono elencati nell'account; non avvia completions o trascrizioni. Non garantisce che ci siano quote rimanenti.

Se il controllo segnala `HTTP 403, errore 1010`, Cloudflare ha bloccato la richiesta. Contatta l'assistenza Groq con il codice e l'orario dell'errore. La prova con il PDF demo richiede un controllo dei modelli riuscito.

## 3. Prima esecuzione

Il file `aippunti/richiesta.json` è già pronto per il PDF dimostrativo
incluso. Su Windows, dalla root:

```powershell
py -3 run_aippunti.py
```

Su macOS e Linux, usa `python3 run_aippunti.py`. Il launcher passa alla
CLI le opzioni come `--resume`, `--request` e `--ask`. Risolvi i percorsi
relativi di `--request` e `--run` dalla cartella da cui avvii il comando.
Il comando diretto dalla cartella `aippunti/` continua a essere disponibile.

Dovresti vedere:

```text
run.json: ...\results\run_<id>\run.json
status: completed
```

**Il successo effettivo dipende dal comportamento del modello e dalle quote di Groq**. In caso di errore, il programma stampa `motivo:` e registra i dettagli in `run.json` e `events.jsonl`.

Il contratto JSON pubblico resta invariato:

```json
{
  "message": "Genera appunti universitari completi.",
  "attachments": ["materials/lezione_demo.pdf"],
  "output_dir": "results"
}
```

Per usare un audio, copia un file MP3 nella cartella `aippunti/materials/` e cambia `attachments` in `["materials/lezione.mp3"]`. Per un audio **e** un PDF, usa entrambi i percorsi nella stessa lista.

## 4. Come funziona l'orchestratore

Per una prova con Gemini come orchestratore e Groq come generatore degli appunti,
configura `AIPPUNTI_ORCHESTRATOR_PROVIDER=gemini` e `AIPPUNTI_NOTES_PROVIDER=groq`.
Usa una chiave `GEMINI_API_KEY` associata a un progetto Free Tier. Gemini usa
`gemini-3.1-flash-lite` per scegliere i tool. Groq gestisce la generazione
degli appunti e Whisper se la richiesta contiene audio. Conta le chiamate e i
token per `purpose` e `provider` in `events.jsonl`. Esegui `main.py` per
misurare l'orchestrazione. Con `--resume` il controller riusa le trascrizioni
e passa direttamente al generatore configurato.

### Confrontare Groq e Cloudflare con la stessa trascrizione

In Cloudflare Workers AI, usa un account sul piano Workers Free. Nella
sezione **Use REST API** copia l'Account ID e crea il token con il modello
**Workers AI API Token**. Aggiungi al file locale `aippunti/.env`
`CLOUDFLARE_ACCOUNT_ID` e `CLOUDFLARE_API_TOKEN`.
[Configurazione REST](https://developers.cloudflare.com/workers-ai/get-started/rest-api/) ·
[Quota Workers Free](https://developers.cloudflare.com/workers-ai/platform/pricing/)

Dalla cartella `aippunti`, lancia le due prove con lo stesso JSON che
punta all'audio già trascritto e alla stessa directory dei risultati:

```powershell
$env:AIPPUNTI_NOTES_PROVIDER = 'groq'
..\.venv\Scripts\python.exe main.py --request .\richiesta.json --resume

$env:AIPPUNTI_NOTES_PROVIDER = 'cloudflare'
..\.venv\Scripts\python.exe main.py --request .\richiesta.json --resume
```

Il generatore Cloudflare usa `@cf/openai/gpt-oss-120b`. Per confrontarlo
con Groq sullo stesso modello di base, usa una trascrizione breve e una
richiesta senza modelli imposti. Con le impostazioni del catalogo, Groq
seleziona `openai/gpt-oss-120b` per quella ripresa. Ogni esecuzione crea
una nuova cartella. In `run.json`, controlla che `reused_from` punti alla
stessa trascrizione. Confronta gli appunti in `notes.md` e i tempi e token
in `events.jsonl`. Il consumo di Neurons è visibile nella dashboard
Cloudflare.

### Revisione della bozza prima del PDF

Per attivarla, imposta `AIPPUNTI_REVIEW_PROVIDER=cloudflare` in
`aippunti/.env` con le credenziali Workers AI di un account Free.
Il modello `@cf/openai/gpt-oss-120b` confronta la bozza finale con
trascrizione e documenti e propone eventuali sostituzioni. AIppunti
verifica gli ID delle fonti e applica in un solo passaggio le sostituzioni
con un'occorrenza esatta e univoca. Il provider degli appunti si
configura separatamente con `AIPPUNTI_NOTES_PROVIDER`.

La run salva `artifacts/notes_review.json` con rilievi, pagine o intervalli
audio e copertura. Se è stato applicato un intervento, la run conserva la
bozza originale e `artifacts/notes_corrected.md`. Il manifest collega il
Markdown finale al rapporto. Se il contesto delle fonti supera la soglia
configurata, il rapporto indica che la revisione usa passaggi selezionati.
Una revisione fallita o un rilievo bloccante senza correzione applicabile
lascia disponibili il rapporto e la bozza per l'ispezione.

La revisione confronta gli appunti con i materiali allegati. Per
certificare la correttezza scientifica delle fonti servono verifiche
ulteriori.

### Fare domande su una lezione già elaborata

Usa `--ask` con `--run`, indicando una cartella della run o il suo
`run.json`. La ricerca testuale avviene in locale sulle pagine estratte
e sui segmenti audio con timestamp. AIppunti invia al generatore configurato
per gli appunti soltanto i passaggi selezionati e la domanda. I riferimenti
a file, pagina e intervallo audio vengono ricavati dagli artefatti della run.

```powershell
..\.venv\Scripts\python.exe main.py --run .\results\run_ID --ask "Qual è la strategia LRU?"
```

Aggiungi `--retrieve-only` per ispezionare i passaggi selezionati senza
chiamate API. Il comando legge gli artefatti della lezione e stampa
risposta e fonti nel terminale.

L'orchestratore utilizza il modello configurato **esternamente** con `AIPPUNTI_ORCHESTRATOR_MODEL` (default: `openai/gpt-oss-120b`). Ad ogni iterazione può richiamare:

| Tool | Funzione |
| --- | --- |
| `transcribe_audio(source_id, model)` | Groq Whisper, preserva la risposta originale in `artifacts/stt_NNN.json` |
| `read_document(source_id)` | Estrae testo selezionabile da PDF e salva pagine in `artifacts/document_NNN.json` |
| `generate_notes(model)` | Usa le fonti effettivamente elaborate e produce `artifacts/notes_draft_NNN.md` |
| `render_pdf()` | Finalizza `notes.md` e `appunti.pdf` con conversione locale |

Il modello sceglie tool e ordine, può ripeterli e revisionare le bozze. Ogni chiamata viene autorizzata dal codice: il LLM può indicare solo `source_id` validi, non percorsi arbitrari. Nessuna shell né browser web.

**Modelli di tool autorizzati** (modificabili nel catalogo `aippunti/config/models.json`, NON dal prompt per l'orchestratore):

- STT: `whisper-large-v3-turbo` e `whisper-large-v3`.
- Note: `openai/gpt-oss-120b` e `openai/gpt-oss-20b`.

Esempio di richiesta con vincolo obbligatorio per un tool:

```text
Utilizza il modello whisper-large-v3 per la trascrizione. Genera appunti completi.
```

La V2 riconosce le forme `usa/utilizza/impiega/scegli il modello ID per la trascrizione` o `... per gli appunti`. La comprensione libera di **tutte** le possibili parafrasi non è ancora implementata: il parser dei vincoli va ampliato e testato prima del benchmark definitivo. Il modello non può aggirare un vincolo riconosciuto.

## 5. Sicurezza e limiti della versione

- **Budget**: applicazione configurata per provider Groq e modelli limitati nel catalogo. Non compra crediti né effettua upgrade. **Non può garantire 0 € da sola se l'account è a pagamento**: mantenere attivo il Free Tier senza upgrade.
- **Isolamento**: allowlist degli input in `aippunti/materials/` e degli output in `aippunti/results/`, con controllo sui percorsi risolti. Non è isolamento di processo/OS: usare permessi separati o container con mount limitati per impedirne fisicamente l'accesso a Ground Truth.
- **Dati**: per STT l'audio originale viene inviato a Groq; per la generazione delle note viene inviato il testo estratto. Non caricare materiali sensibili senza autorizzazione.
- **Audio lungo**: AIppunti divide localmente gli audio sopra
  `AIPPUNTI_AUDIO_SEGMENT_SECONDS` (300 secondi per default) o sopra il
  limite di upload. Ogni segmento deve rientrare nel limite locale di
  25 MiB. Per MP3 e M4A, aggiungi `ffmpeg` e `ffprobe` al PATH.
  La suddivisione dei WAV PCM usa la libreria standard di Python.
  `run.json` registra il piano e i file `stt_segment_*.json` con il risultato
  grezzo di Whisper, il modello e i tempi nell'audio originale. La
  trascrizione completa in `stt_*.json` conserva i tempi assoluti per il RAG.
  Dopo un errore, rilancia `main.py --resume` con la stessa richiesta e
  la stessa durata dei segmenti. AIppunti carica solo i segmenti mancanti
  per il piano e il modello compatibili.
- **PDF in input**: soltanto PDF con testo selezionabile, nessun OCR, immagini o diagrammi.
- **PDF in output**: titoli, paragrafi, elenchi e blocchi di codice; formule LaTeX, tabelle complesse e immagini non hanno supporto fedele in questa versione.
- **Testo lungo**: sopra `AIPPUNTI_MAX_SOURCE_CHARS` (11.000 caratteri per
  impostazione predefinita), AIppunti divide il testo di ciascuna fonte in
  blocchi. Salva ogni risultato in `artifacts/notes_checkpoint_NNNN.md` e
  registra origine, modello e impronta in `run.json`. Usa `--resume` con
  la stessa richiesta e lo stesso provider per proseguire dai blocchi
  compatibili. Se gli appunti dei blocchi rientrano nel limite, AIppunti
  li unifica con il modello. Se lo superano, li assembla localmente in
  ordine. La soglia si applica al testo dopo l'estrazione o la trascrizione.
- **Retry**: massimo un retry per errori HTTP 500/502/503/504; per HTTP 429 si segnala il limite, senza attesa lunga né acquisti.
- **Limiti globali**: numero massimo di iterazioni, tool call e chiamate API configurabile esternamente via `.env`. Nessun ciclo senza limite.
- **Compatibilità**: su Windows e Linux i font PDF si appoggiano a quelli già presenti nel sistema. Non vengono distribuiti file di font.

## 6. Risultati

```text
results/
  run_<timestamp>_<random>/
    run.json             # ID, stato, timestamp, artefatti, errore
    notes.md             # Appunti strutturati finali
    appunti.pdf          # PDF finale
    events.jsonl         # Evento per riga, decisioni, chiamate, retry, tempi, token
    artifacts/
      stt_001.json       # Output originale del provider STT, se usato
      document_001.json  # Testo estratto dal PDF, se usato
      notes_draft_001.md # Bozze immutabili
```

In caso di errore possono mancare PDF e/o Markdown finali, ma vengono conservati gli intermedi precedentemente salvati. Lo stato `partial` è possibile se il PDF è stato prodotto da un sottoinsieme delle fonti; significato di stato e formati estesi vanno concordati con il gruppo.

Eventi disponibili: `run_started`, `request_validated`, `engine_configured`, `orchestrator_step_started`, `orchestrator_decision`, `tool_completed`, `tool_failed`, `provider_call_started`, `provider_call_completed`, `provider_call_failed`, `provider_retry`, `artifact_created`, `run_finished`, ecc. `cost_usd=null` significa **costo non misurato**, non 0 € fatturati.

## 7. Test locali senza chiave API

Dalla cartella principale:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

La suite comprende test offline sia di AIppunti sia di WorldBench. I test
AIppunti usano un provider Groq simulato per controllare chiamate ai tool,
output, PDF e sicurezza.

## 8. Decisioni ancora aperte / integrazione con il gruppo

- `--request`, percorsi relativi e codici di uscita sono convenzioni provvisorie, senza cambiare il JSON approvato.
- Schemi dettagliati di `events.jsonl` e degli artefatti da concordare con Persona 3.
- Policy sulle contraddizioni tra fonti e accesso a conoscenza web restano sospese; nessuna ricerca web è stata implementata.
- Migliorare estrazione dei vincoli modello da prompt, error recovery, gestione audio lunghi e note oltre il contesto.
- Isolamento dei processi e delle directory: V2 offre soltanto restrizioni applicative, non garanzie di sandbox OS.

## Documentazione tecnica Groq

- API REST e compatibilità: https://console.groq.com/docs/openai
- Tool calling locale: https://console.groq.com/docs/tool-use/local-tool-calling
- Speech to text: https://console.groq.com/docs/speech-to-text
- Free Tier / Rate Limits: https://console.groq.com/docs/rate-limits
