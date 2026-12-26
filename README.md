# AIppunti–WorldBench — Versione 2 (prima pipeline agentica)

## WorldBench

Il clone locale contiene il caricatore degli scenari, l'interprete Gemini con cache versionata e la
preparazione dei materiali con Azure Speech, cache WAV e rumore bianco. Il
24 dicembre 2026 sono riuscite le verifiche manuali di sintesi reale e
riutilizzo della cache, con un testo breve e un testo in tre segmenti.
L'ultima suite automatica WorldBench, separata dalle prove manuali, ha
riportato 119 test superati. La [Ground Truth preliminare privata](worldbench/README.md#ground-truth-preliminare-incremento-5) è disponibile con prove offline. La prima prova GT testuale è riuscita. Il PDF multimodale richiede una nuova validazione. Incremento 4 concluso. L’interprete Gemini ha superato i sei scenari reali dopo la correzione del prompt. La validazione congiunta dei componenti resta aperta. Lezioni da 30–90 minuti e formato finale degli
allegati da consegnare ad AIppunti restano da verificare e concordare.
Vedi [WorldBench](worldbench/README.md) per risultati, configurazione e comandi.

## AIppunti

**Stato:** questa versione implementa un orchestratore LLM con **tool calling locale**, STT via Groq, estrazione di PDF testuali, generazione Markdown e conversione PDF. Ogni esecuzione conserva il manifest, gli eventi e gli artefatti. Non richiede WorldBench/Evaluator. Il codice non è stato ancora provato contro un account Groq reale: i test offline usano un provider simulato.

## Requisiti

- Windows, macOS o Linux, **Python >= 3.10**.
- Connessione internet alle API di Groq solo per modelli/STT. Non è prevista ricerca web.
- Account Groq con **piano Free** e **API key personale**, creata su https://console.groq.com/keys .
- Si raccomanda di **non attivare** una carta/piano a pagamento per il progetto a budget zero; l'applicazione non può ispezionare tutte le impostazioni di fatturazione di Groq.

## 1. Installazione su Windows PowerShell

Dalla root del repository, dove si trova `requirements.txt`:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
cd aippunti
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

Dentro `.env`, sostituisci SOLO il valore di `GROQ_API_KEY`:

```ini
GROQ_API_KEY=gsk_LA_TUA_CHIAVE_REALE
AIPPUNTI_ORCHESTRATOR_MODEL=openai/gpt-oss-120b
```

Le altre impostazioni possono rimanere quelle proposte in `.env.example`. `GROQ_API_KEY` è un segreto: non condividerla e non pubblicare `.env` su GitHub.

Il comando `pip install -r requirements.txt` installa anche l'SDK ufficiale Groq. L'applicazione gestisce e registra i propri retry.

## 2. Controlla la connessione senza spendere quote di chat

Da `aippunti/`:

```powershell
..\.venv\Scripts\python.exe check_groq.py
```

Esegue `GET /models` e stampa se i modelli configurati sono elencati nell'account; non avvia completions o trascrizioni. Non garantisce che ci siano quote rimanenti.

Se il controllo segnala `HTTP 403, errore 1010`, Cloudflare ha bloccato la richiesta. Contatta l'assistenza Groq con il codice e l'orario dell'errore. La prova con il PDF demo richiede un controllo dei modelli riuscito.

## 3. Prima esecuzione

Il file `richiesta.json` è già pronto per il piccolo PDF dimostrativo incluso:

```powershell
..\.venv\Scripts\python.exe main.py
```

Oppure, dalla stessa directory, se le dipendenze sono installate nel Python di default:

```powershell
python main.py
```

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
- **Audio**: V2 limita singoli file STT a **25 MB**. Audio lunghi/chunking, rumore, diarizzazione, formati meno comuni non sono ancora trattati in modo avanzato.
- **PDF in input**: soltanto PDF con testo selezionabile, nessun OCR, immagini o diagrammi.
- **PDF in output**: titoli, paragrafi, elenchi e blocchi di codice; formule LaTeX, tabelle complesse e immagini non hanno supporto fedele in questa versione.
- **Testo lungo**: generazione appunti limitata per default a **11.000 caratteri** complessivi, senza troncamento silenzioso. La segmentazione gerarchica è in programma.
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
