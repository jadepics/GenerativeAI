# WorldBench

Il caricatore legge un JSON UTF-8 per scenario. `instruction` è l'istruzione sperimentale privata e viene conservata integralmente. `sources` è obbligatorio e può essere vuoto. `scenario_id` è facoltativo. Se manca, il caricatore genera un identificativo con prefisso `scenario_` e UUID.

## Esempi

Uno script destinato al TTS e un documento:

```json
{
  "instruction": "Genera appunti integrando la lezione orale e le slide.",
  "sources": [
    {"file": "lezione.txt", "role": "audio_script"},
    {"file": "slide.pdf"}
  ]
}
```

Due documenti e un identificativo manuale:

```json
{
  "scenario_id": "bubble_sort_001",
  "instruction": "Confronta le spiegazioni dei due documenti.",
  "sources": [
    {"file": "slide.pdf"},
    {"file": "approfondimento.pdf"}
  ]
}
```

## Regole dell'input

- Ogni fonte deve indicare un file esistente. I riferimenti assoluti sono ammessi. Quelli relativi partono dalla cartella del JSON.
- Per `.pdf` il ruolo `document` è implicito e può essere anche dichiarato. Per `.txt` occorre dichiarare `"role": "audio_script"`. Il confronto delle estensioni ignora maiuscole e minuscole.
- L'identificativo manuale accetta da 1 a 81 lettere ASCII, cifre, trattini e underscore. Deve iniziare con una lettera o una cifra ed evitare i nomi riservati da Windows. Il controllo delle collisioni con directory esistenti spetta alla futura persistenza.
- I campi sconosciuti sono rifiutati per rendere visibili i refusi. La verifica iniziale riguarda il percorso e l'estensione. La preparazione dei materiali conserva i documenti originali e legge gli script UTF-8 per il TTS.

## Uso da Python

Dalla root del repository:

```python
from worldbench.scenario_input import load_scenario

scenario = load_scenario("esperimenti/scenario.json")
for source in scenario.sources:
    print(source.file, source.resolved_path, source.role)
```

`ScenarioFormatError` segnala errori di sintassi, tipi o valori. `SourceAvailabilityError` segnala una fonte mancante o un percorso che non identifica un file regolare. Entrambe derivano da `ScenarioInputError`, usata anche quando il JSON non può essere letto.

Per eseguire i test del caricatore offline dalla root:

```sh
python -B -m unittest discover -s tests -p test_worldbench_scenario_input.py
```

## Interpretazione con Gemini (incremento 4)

Dalla root applicativa, in un ambiente virtuale Python 3.11+ (prove locali con 3.13.12):

```powershell
python -m pip install -r worldbench/requirements.txt
```

L'adattatore `gemini.py` usa [google-genai 3.12.0](https://pypi.org/project/google-genai/3.12.0/)
e la Gemini Developer API con [Gemini 3.5 Flash-Lite](https://ai.google.dev/gemini-api/docs/models/gemini-3.5-flash-lite).
Prima di autorizzare richieste, controllare in Google AI Studio che il progetto della chiave
sia sul piano gratuito e che il modello sia disponibile. Verificare i [limiti attivi](https://ai.google.dev/gemini-api/docs/rate-limits)
per progetto (richieste/minuto, token/minuto, richieste/giorno). Il servizio gratuito può
usare i dati inviati per migliorare i prodotti. Usare istruzioni e nomi condivisibili.
Aggiungere `GEMINI_API_KEY` al file privato `worldbench/.env` e impostare
`WORLDBENCH_GEMINI_FREE_CONFIRMED=true` solo dopo verifica. La conferma è manuale.
Ambiente del processo > file > default. Senza conferma o chiave la generazione si ferma.

| Variabile | Default |
|---|---|
| WORLDBENCH_GEMINI_MODEL | gemini-3.5-flash-lite |
| WORLDBENCH_GEMINI_TEMPERATURE | 1 |
| WORLDBENCH_GEMINI_MAX_TOKENS | 4096 |
| WORLDBENCH_GEMINI_TIMEOUT_MS | 30000 |
| WORLDBENCH_GEMINI_RETRIES | 2 oltre al primo tentativo |
| WORLDBENCH_DEFAULT_SNR_DB | 10 |

### Cosa decide l'interprete

Gemini riceve regole, istruzione integrale e fonti ordinate con indice, nome e ruolo.
In questa fase script, PDF, GT, credenziali e percorsi risolti restano locali. Evitare segreti anche
nel testo libero. Solo `public.message` costituisce la richiesta per AIppunti.
Esempio di [risposta strutturata](https://ai.google.dev/gemini-api/docs/structured-output) per uno script con rumore senza intensità:

```json
{
  "public": {"message": "Prepara gli appunti della lezione."},
  "private": {
    "exact_message": false, "intentional_problem": false,
    "constraints": [], "objectives": ["Valutare la robustezza al rumore"],
    "issue": "ok", "reason": "",
    "operations": [
      {"source_index": 0, "kind": "synthesize_audio", "parameters": {}},
      {"source_index": 0, "kind": "add_noise", "parameters": {}}
    ]
  }
}
```

Python controlla campi, tipi, copertura delle fonti, ruoli, ordine e dipendenze.
Ogni PDF richiede `keep_document`. Per il rumore si salva `snr_db` in [−60, 60] dB
con `origin` pari a `specified` oppure `default`. Solo il parametro omesso
attiva il default. `ambiguous`, `contradictory`, `invalid_parameter` e `unsupported`
fermano la preparazione con motivazione. Una richiesta volutamente impossibile per
AIppunti rimane pubblica se preparabile. Per `exact_message=true` Python verifica
che il messaggio compaia letteralmente nell'istruzione. Controllare manualmente
completezza della citazione, riservatezza del testo libero e correttezza semantica.

### Versioni e tentativi

`interpretation_cache.interpret_cached(scenario, settings)` usa `interpretations/<hash>`
nella directory dei risultati. La chiave SHA-256 comprende prompt, istruzione,
riferimenti dichiarati ordinati e ruoli, provider, SDK, API, modello, impostazioni,
schema e versione di validazione. ID generato, percorsi risolti e contenuti delle
fonti restano fuori dalla chiave. La preparazione rilegge i materiali correnti.
In `versions/` ogni versione ha identità e, se valida, `complete.json` con risposta,
decisioni e tentativi, più digest di integrità. Si cerca la versione valida più recente,
ricontrollando risposta, decisioni e riferimenti sullo scenario corrente.
`requests/` registra anche errori e riusi (zero chiamate), tempi, modello, revisione
e token se restituiti. La revisione remota può cambiare dietro lo stesso identificativo.
I contatori locali non misurano la quota residua.

Un solo invio SDK per tentativo. Attesa progressiva da 1 s, rispettando le indicazioni
del servizio fino a 30 s. Retry per rete, timeout, errori temporanei, JSON o struttura
correggibili. Per 429 servono indizi di limite breve o un'attesa compatibile.
Stop per quota giornaliera, mensile, nulla o indeterminata, credenziali, modello,
configurazione o problemi sperimentali. Nessun cambio automatico di modello.

`worldbench.preparation.prepare_from_json(path, load_settings())` carica, interpreta e
prepara i materiali. Può chiamare Gemini e Azure. `regenerate_interpretation=True`
crea una nuova versione, `regenerate_audio=True` forza separatamente la sintesi.
`private/interpretation_origin.json` identifica versione e riuso nella preparazione.

### Eseguire uno scenario con AIppunti

Dalla root del repository, prepara l'ambiente di AIppunti con
`py -3 run_aippunti.py --setup`. L'interprete con cui esegui WorldBench
deve avere anche le dipendenze in `worldbench/requirements.txt`.
Per una prova reale configura le credenziali e i piani gratuiti nei
rispettivi `.env`.

```powershell
.\.venv\Scripts\python.exe -m pip install -r worldbench\requirements.txt
.\.venv\Scripts\python.exe -m worldbench.run_scenario .\scenario.json
```

Il comando interpreta lo scenario, prepara i materiali e avvia la CLI
di AIppunti con una richiesta che contiene il messaggio pubblico, i percorsi
degli allegati preparati e la directory di output. La CLI riceve come radice
autorizzata per gli allegati soltanto la directory `attachments/` della
preparazione. Interpretazione privata e Ground Truth restano nelle directory
di WorldBench.

In `WORLDBENCH_DATA_ROOT/handoffs/<id>/` trovi `richiesta.json`, gli output
di AIppunti e `handoff.json` con ID dello scenario, preparazione, codice
di uscita, `run_id` e percorso del manifest AIppunti quando disponibile.

Per verificare il flusso misto con provider simulati:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_worldbench_handoff.py -v
```

### Validazione reale Gemini — incremento 4 concluso

Il vecchio prompt ha superato 5 scenari su 6 in 7 chiamate. Nel caso 6 Gemini ha attribuito a WorldBench la difficoltà intenzionale di AIppunti, prima come `unsupported` e poi come `contradictory` in una seconda esecuzione manuale. Una regola di precedenza, due esempi contrapposti e un controllo finale nel prompt hanno chiarito la distinzione. Modello e validazione Python invariati. Nuovo prompt: 6 scenari superati su 6 in 6 chiamate. Due riusi osservati complessivamente con zero tentativi di generazione.

| Caso reale | Esito atteso ottenuto con il nuovo prompt |
|---|---|
| Solo PDF | Conservazione del documento |
| PDF e script | Conservazione del PDF e sintesi prevista per lo script |
| Rumore esplicito | 15 dB, specified |
| Rumore senza intensità | Python assegna 10 dB, default |
| Unico audio richiesto perturbato e non perturbato | Arresto previsto con ExperimentError: contradictory |
| Documento deliberatamente assente, fonti vuote | «Prepara appunti dettagliati utilizzando esclusivamente il documento allegato.» preservato letteralmente, exact_message e intentional_problem veri, issue ok, obiettivo privato, zero allegati e operazioni |

Il campione ridotto descrive solo questi casi. La distinzione fra constraints e objectives varia pur conservando le informazioni private osservate. Gli errori possono produrre traceback. Resta da validare il flusso reale congiunto Gemini–Azure–AIppunti–Evaluator.

### Procedura per eventuali repliche

Solo dopo autorizzazione esplicita, piano gratuito verificato e chiave disponibile.
Creare sei JSON privati come negli esempi con file locali validi. Usare una directory
dati nuova tramite `WORLDBENCH_DATA_ROOT` e `WORLDBENCH_GEMINI_RETRIES=0` per limitare
ogni prova a un invio. Stabilire gli esiti prima di eseguire.

Dalla root, un caso per volta, con il percorso del JSON corrispondente:

```powershell
$env:WORLDBENCH_SMOKE_SCENARIO = "C:\prove\caso1.json"
python -B -m worldbench.gemini_smoke
```

Il comando termina dopo l'interpretazione, senza Azure. Ispezionare `complete.json`
o i tentativi falliti in `requests/`. Ripetere il primo successo a configurazione
identica e controllare versione invariata, origine cache e zero tentativi.
Confrontare manualmente richiesta e decisioni con la tabella. Sono controlli
funzionali preliminari, senza valore di validazione statistica.

## Preparazione dei materiali (incremento 3)

Il provider TTS di produzione è Azure Speech real-time REST, risorsa Free F0.
Si usa un unico provider, senza SDK aggiuntivi o fallback. La libreria standard
gestisce SSML, HTTPS, WAV, integrità e rumore. Il codice non esegue richieste
durante l'importazione. L'interfaccia TTS è in `tts.py` e l'adattatore finto
si trova esclusivamente nei test.

Il punto di ingresso Python è:

```python
from worldbench.config import load_settings
from worldbench.materials import prepare_materials

# result: Interpretation già ottenuta/validata nell'incremento 2
prepared = prepare_materials(result, load_settings())
print(prepared.attachments)  # futuri allegati AIppunti; non sono ancora inviati
```

### Configurazione

I file sono `worldbench/.env` (locale, ignorato da Git) e
`worldbench/.env.example` (modello versionabile). Se necessario, copiare il
modello in `.env` senza sovrascrivere quello esistente. Precedenza: variabili
del processo, file `.env` WorldBench, default. Le impostazioni di AIppunti sono
indipendenti. I percorsi di configurazione relativi sono risolti da
`worldbench/`. Nessuna chiave nei manifest o nei log.
Se si cambia la directory dei dati, usare una posizione privata fuori dal
repository oppure una directory esclusa da Git.

| Variabile | Default | Uso |
|---|---|---|
| AZURE_SPEECH_KEY | vuoto | Chiave della risorsa Speech F0, inserita manualmente |
| AZURE_SPEECH_REGION | germanywestcentral | Regione della risorsa |
| WORLDBENCH_TTS_VOICE | it-IT-ElsaNeural | Voce Neural standard |
| WORLDBENCH_TTS_LANGUAGE | it-IT | Lingua/locale della voce |
| WORLDBENCH_TTS_RATE_PERCENT | 0 | Variazione velocità da -30 a +30% |
| WORLDBENCH_TTS_CHUNK_CHARS | 1200 | Massimo caratteri per segmento, da 1 a 1500 |
| WORLDBENCH_TTS_MONTHLY_LIMIT | 450000 | Tetto locale conservativo (0–500000) |
| WORLDBENCH_NOISE_SEED | 42 | Seed del rumore |
| WORLDBENCH_DATA_ROOT | results | Cartella dei risultati e cache privati |

### Come eseguire lo smoke test Azure

La risorsa comunicata è `worldbench-speech` nel gruppo `lecture2notes-rg`,
sottoscrizione Azure for Students, regione Germany West Central.

1. Nel portale Azure aprire questa risorsa, verificare che il piano sia **Free F0** e accedere a **Keys and Endpoint**.
2. Copiare una delle chiavi della risorsa in `worldbench/.env`, dopo `AZURE_SPEECH_KEY=`. Tenerla privata.
3. Dalla root del repository avviare:

```powershell
python -B -m worldbench.azure_smoke
```

Il comando mostra la stima, genera un WAV con un testo breve e ne stampa il
percorso. Usa `force_regenerate=True` a ogni invocazione. Per controllare il
riutilizzo si usa invece il normale flusso di `AudioCache.estimate()` e
`AudioCache.synthesize()` con lo stesso testo, la stessa configurazione e
la stessa cache, lasciando `force_regenerate` al valore predefinito `False`.

### Verifiche manuali Azure e cache del 24 dicembre 2026

| Prova | Sintesi reale | Recupero dalla cache |
|---|---|---|
| Smoke test | Autenticazione e sintesi riuscite. 60 caratteri inviati, 190 unità conservative locali. WAV riprodotto correttamente. | Stima preventiva corretta. Stesso WAV, 1 segmento riutilizzato, zero nuove sintesi, zero caratteri e zero nuove unità. |
| Multisegmento | 3.400 caratteri in sei paragrafi numerati. 3 segmenti previsti e sintetizzati, 3.787 unità conservative locali. | Stesso percorso WAV, 3 segmenti riutilizzati, zero nuove sintesi, zero caratteri e zero nuove unità. |

La prova multisegmento ha prodotto 201,35 secondi di audio in 11,42 secondi
di elaborazione, per un rapporto di circa 17,63. Il WAV da 6,44 MB è stato
confermato come PCM mono, 16.000 Hz, 16 bit. All'ascolto manuale non sono
emersi problemi evidenti. I tempi riguardano questa singola prova. Le lezioni
da 30–90 minuti restano da sperimentare e la fedeltà integrale del parlato
non è stata verificata sistematicamente. WorldBench non esegue verifiche STT.

Totale delle prove reali: **3.460 caratteri inviati e 3.977 unità conservative
locali**. Le unità misurano il budget interno di WorldBench. Il consumo
contabilizzato da Azure si legge separatamente nel portale.

L'ultima esecuzione automatica precedente ha riportato **114/114 test
WorldBench superati**. Nella suite completa, 121 casi riusciti e un errore
di importazione di `test_agent` per il pacchetto `groq` mancante. Questi
risultati provengono da test offline con provider o trasporto simulati,
separati dalle due prove reali.

### Lezioni lunghe, cache e consumo

La segmentazione preserva i caratteri dello script UTF-8 (anche a capo e
spaziatura) scegliendo preferibilmente paragrafi, poi frasi, poi spazi. In
assenza di confini utili si taglia al limite. Ogni segmento ha un massimo
conservativo di 1200 caratteri di default; il payload SSML viene controllato
anche in byte. Script vuoti, caratteri XML non validi o segmenti composti
unicamente da spazi non sintetizzabili producono errori espliciti.

Azure limita a 10 minuti l'audio per risposta real-time; WorldBench rifiuta
segmenti di durata pari o superiore a 590 secondi per evitare di accettare
risposte potenzialmente troncate. Se necessario, ridurre il limite di
segmentazione e generare una nuova variante. La durata non è garantita da un
numero di caratteri. Si richiede PCM grezzo mono a 16 kHz/16 bit e si costruisce
il WAV localmente. Prima di ricomporre i segmenti si verificano formato,
intestazione, campioni e hash. La concatenazione scrive solo i campioni PCM
in un nuovo contenitore WAV. I segmenti di sintesi completamente silenziosi
sono rifiutati come artefatti tecnicamente inutilizzabili.

`AudioCache.estimate(text, config)` stima i segmenti mancanti senza API;
`prepare_materials` stima tutte le fonti prima di sintetizzare e deduplica i
contenuti riutilizzabili. La chiave della cache comprende SHA-256 dello script
effettivo, provider, regione, voce, lingua, velocità, formato e versione/limite
della segmentazione. La cache è comune agli scenari nella stessa data root.
Le generazioni e i tentativi hanno directory univoche; ogni segmento completato
possiede un record con hash del testo e audio validato. Dopo un'interruzione
la chiamata ordinaria riprende la generazione compatibile se manca un audio
completo valido. I segmenti corrotti sono rigenerati in nuove directory. Se è
corrotto solo il WAV finale, si ricompone dai segmenti validi senza API.
`force_regenerate=True` crea una nuova generazione; per riprendere esplicitamente
anche una generazione forzata incompleta, `AudioCache.synthesize(..., resume_id=...)`
accetta il nome della directory della generazione. La cache serializza l'accesso
tra processi locali con lock del sistema operativo; usa filesystem locale con
supporto agli hard link (pubblicazione dei record senza sovrascrittura).

La registrazione delle richieste avviene **prima** dell'invio: caratteri del
testo e byte SSML come unità conservative. Il budget somma le prenotazioni del
mese UTC, anche in caso di tentativi falliti o interruzioni. Limita solo l'uso
osservato da questa cache (non cambiare data root per eludere il tetto). Un hit
completo consuma zero nuove unità. È un limite locale, non una lettura della
quota reale Azure. Per Azure il codice rispetta anche 20 richieste ogni 60
secondi per le prenotazioni locali; HTTP 429 interrompe la generazione senza
retry automatico. Il piano F0 Neural ha 500.000 caratteri mensili secondo
la documentazione di riferimento. Verificare quota e piano nel portale.

Fonti Microsoft consultate:

- [REST Text to Speech](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/rest-text-to-speech)
- [Quote e limiti](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-services-quotas-and-limits)
- [Prezzi Speech e piano F0](https://azure.microsoft.com/en-us/pricing/details/speech/)
- [Lingue e voci](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/language-support)
- [SSML e velocità](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-synthesis-markup-voice)

### Perturbazione bianca

Gemini traduce leggero, moderato e intenso in 20, 10 e 0 dB rispettivamente.
Python applica il default solo al rumore richiesto senza intensità.
Il rumore bianco gaussiano è generato con seed registrato
e scalato usando energia totale del segnale e del rumore. Se necessario si
attenuano entrambi con lo stesso fattore globale, evitando il clipping. Si
misura poi l'SNR reale del file quantizzato rispetto al riferimento pulito
attenuato e quantizzato. La tolleranza è 0,25 dB; audio silenzioso, parametri
incompatibili e SNR non ottenibile generano errori. L'originale resta integro.
Il calcolo avviene a blocchi in tre passaggi senza caricare l'intera lezione
in RAM. Le specifiche aggiuntive non ancora traducibili sulle operazioni di
base (documento o sintesi) sono rifiutate; impostare esplicitamente i parametri
TTS supportati nella configurazione.

### Struttura dei risultati e limiti

```text
worldbench/results/             # ignorato da Git
  audio_cache/
    usage/                      # prenotazioni locali, senza credenziali
    <cache_key>/<generation>/
      script.txt
      plan.json
      segments/<index>/<attempt>/text.txt, audio.wav, complete.json oppure error.json
      assembled/<version>/audio.wav, complete.json
      events/                   # stato e errori
  preparations/<preparation>/
    private/                    # originali, interpretazione, stime, manifest
      source_000/               # riferimento al pulito in cache e derivati
    attachments/source_000/     # esclusivamente copie dei futuri allegati
```

Originali e allegati hanno hash SHA-256, dimensioni e riferimenti. I PDF
vengono copiati byte per byte e registrati con controlli superficiali di
intestazione e terminatore, senza estrazione o validazione semantica.
Un'eventuale fonte volutamente errata viene preservata. La cache conserva
gli audio puliti, i manifest di sintesi e i segmenti; il manifest della
preparazione riferisce gli artefatti puliti e perturbati effettivi. I due
insiemi di directory costituiscono separazione logica, non una sandbox OS.

La validazione automatica della sintesi è esclusivamente tecnica. WorldBench non usa
STT e non certifica la corrispondenza tra parlato e script. La gestione di
eventuali difetti accidentali del TTS nella GT è una decisione futura.
Le lezioni lunghe sono sostenute dall'algoritmo, dalla ricomposizione a blocchi
e dalla ripresa; non è stata verificata una sintesi Azure di 30–90 minuti.
Il WAV interno a 16 kHz occupa circa 57,6 MB in 30 minuti e 172,8 MB in
90 minuti. Entrambi superano il limite di 25 MiB osservato nella versione
locale AIppunti. Formato di consegna, compressione o segmentazione degli
allegati sono da concordare con Persona 1 prima dell'integrazione.

## GT segmentata

### Ground Truth preliminare (incremento 5)

Dalla root applicativa usare un ambiente dedicato con `python -m pip install -r worldbench/requirements.txt`.
`pypdf>=4.0,<7` è già dichiarato nella root. WorldBench lo usa per ricomporre pagine PDF,
inclusa la grafica. L'estrazione semantica è affidata a Gemini. Il codice usa l'SDK 3.12.0,
senza OCR aggiuntivo. La GT precede l'esecuzione di AIppunti. Rimane privata in
`settings.data_root/ground_truth/`. Proteggere l'intera directory, inclusi prompt,
trascrizioni e risposte. L'isolamento è logico. Non consegnarla come allegato.

```python
from worldbench.config import Settings
from worldbench.ground_truth import preliminary

settings = Settings()
# prepared è il PreparedMaterials già ottenuto da prepare_from_json.
estimate = preliminary(prepared, settings, estimate_only=True)
```


### Procedura corrente — GT segmentata

**Antecedente storico alla chiusura.** Il Test 3 ha evidenziato il limite del consolidamento globale.
Questa revisione segue le otto decisioni approvate. Il percorso di produzione è unico.
Il codice diagnostico delle coppie e il laboratorio restano separati. Test 1, 2A e 2B
precedenti non validano questa versione. Nessun aggiornamento dello schema condiviso.

```python
from worldbench.config import Settings
from worldbench.ground_truth import preliminary

# prepared è la preparazione privata già completata. Nessun provider durante la stima.
path = preliminary(prepared, Settings(), estimate_only=True)
```

1. Controllare manifest e hash di originali e allegati, anche prima del riuso.
   Python continua a partire dai testi e dai PDF privati. Il transcript atteso
   è lo script, con una voce per sorgente, null senza script. Nessuna STT o misura
   della fedeltà effettiva del parlato. Errori originali e contraddizioni si conservano.
2. Finestre iniziali di 6.000 caratteri o 6 pagine, nei confini naturali disponibili.
   Le sovrapposizioni restano tracciate. Il nuovo modulo `gt_segments.py` usa
   caratteri, simboli e densità numerica, con 14 punti per pagina PDF. Specifiche
   tecniche locali: soglia fissa di 51 punti, indipendente dal tetto di risposta GT
   WORLDBENCH_GT_OUTPUT_TOKENS (8192). Il default generico Gemini resta 4096. Una pagina può superare la stima.
   Copertura e suddivisioni controllate in Python. Gli script conservano coordinate
   assolute inclusive da 1 per righe o caratteri. I PDF sono inviati come pagine
   multimodali con almeno una revisione sullo stesso documento. Pagine relative da
   uno durante ogni dialogo e assolute nel risultato. Massimo locale 12 MB per parte.
3. Prima richiesta per segmento leggibile: Gemini estrae unità contestualizzate con
   fatti autonomi, coordinate e lacune. Lo sperimentatore può cambiare la richiesta
   riusando questa fase. La seconda richiesta riceve fonti originali, proposta, ID
   Python, messaggio effettivo, obiettivi e vincoli. Controlla omissioni, invenzioni,
   contesto, formule, valori, condizioni, materiale visivo e incoerenze. Per ogni
   fatto restituisce un intero da 1 marginale a 5 essenziale secondo la rubrica.
   Assenza di quote o premi per frequenza e correttezza scientifica.
4. Correzioni per ID, motivazione, omissioni o lacune. Python preserva gli elementi
   fuori bersaglio. Nuova revisione dell'intero segmento corretto con voti completi.
   Due cicli predefiniti per segmento, distinti dai retry. Risposte troncate o
   strutturalmente incoerenti possono provocare bisezione locale e nuove chiamate.
   Se il blocco minimo fallisce o la revisione resta irrisolta, la pubblicazione si
   interrompe. Nessuna etichetta di completezza per una lacuna nota.
5. Python conserva ogni fatto con contesto, riferimenti, evidenze, provenienza e voto.
   Chiave prudente con contesto, soggetto, condizioni, grandezza, unità, testo e valore.
   Normalizzazione NFC, spazi, decimali esatti e pochi alias espliciti, senza conversioni
   di scala o cambiamenti delle maiuscole SI. Le equivalenze locali certe sono richieste
   già in estrazione. L'indice globale unisce soltanto firme e asserzioni concordanti.
   Il catalogo 14 riconosce le copie dello stesso fatto in segmenti sovrapposti anche
   con condition="?". Richiede identità letterale di contesto e campi del fatto, stessa
   fonte, stessa unità di riferimento e stessi estremi assoluti inclusivi. Per i PDF
   le pagine locali sono ricondotte alla fonte prima del confronto. Le ripetizioni
   ambigue sono abbinate una a una tra segmenti. Ogni ID, evidenza e voto resta
   nel catalogo privato anche se il riferimento è unico. La cache delle fasi a monte
   resta alla versione 13: il catalogo viene ricostruito in ogni nuova esecuzione.
   Per le contraddizioni numeriche il catalogo 15 confronta soggetto, grandezza,
   condizione, unità e contesto residuo. Esempio: «Prova A: massa del sensore 1 kg»
   e «Prova A: massa del sensore 2 kg» conservano lo stesso ambito di confronto.
   Si isola una sola misura decimale esplicita concordante con il valore e l’unità
   del fatto. Numeri di prova e altri qualificatori restano nella chiave. Condizioni
   sconosciute riconoscibili, approssimazioni e più letture della stessa unità
   impediscono il nuovo confronto automatico. Restano i conflitti espliciti della revisione.
   Unità confrontate con le sole equivalenze ortografiche già previste. Conservati
   entrambi i concetti con evidenze e contesti originali. La deduplicazione usa ancora
   la firma completa. Restano possibili omissioni con parafrasi, unità implicite o
   valori non letterali e falsi positivi per condizioni implicite o metadati errati.
   Le revisioni e le estrazioni mantengono le identità precedenti.
   Dal catalogo 16: media di tutti i voti originali con metà arrotondata verso l'alto.
   Evidenze, ID, voti e discordanza conservati. Convenzione di Persona 2, senza validità
   didattica implicita. Sulle sovrapposizioni ammettiamo anche fatti numerici con stessa
   fonte, coordinate assolute, soggetto e condizione espliciti nello stesso statement,
   valore e unità compatibili. Le etichette diverse devono essere l'una l'estensione
   letterale dell'altra e comparire nella frase. Contesti diversi richiedono riscontro
   lessicale locale. In caso di ripetizione ambigua nello stesso segmento non estendere
   la fusione. Nessun dizionario di sinonimi. La verifica lessicale non prova identità
   semantica generale. Il record privato conserva anche i contesti di ciascuna evidenza.
   La diagnostica privata 3 riepiloga info (contesto da verificare), warning (possibili
   duplicati o atomicità dubbia), error (violazione strutturale, impedisce la pubblicazione
   del record completo). L'assenza di warning non convalida la semantica. Il formato della
   preview è invariato. Le versioni 15 e 2 citate sotto sono storiche.
   Dichiarazioni incompatibili restano separate. I conflitti segnalati localmente e
   le misure decimali esatte discordanti sulla stessa firma completa generano collegamenti
   reciproci. Il numero di coppie risultanti può crescere quando molte misure incompatibili
   condividono la stessa firma. Nessun confronto remoto per questi collegamenti.
   Non sono garantiti né deduplicazione semantica completa né rilevamento esaustivo:
   il modello può sbagliare gli attributi, il contesto può variare e le parafrasi possono
   restare separate. La qualità dell'estrazione richiede confronto con gli originali.
6. Due invii separati per proporre e controllare i comportamenti attesi a partire
   dalla richiesta e dalle condizioni. Messaggio, comportamenti e istruzioni private
   restano separati dai dati inviati nella fase di estrazione. Nessuna richiesta
   ordinaria di partizione degli ID, confronto fra coppie o punteggio globale.

### Versioni, esiti ed esportazione privata

Le versioni delle estrazioni dipendono da originali, ruoli, blocchi, algoritmo, schema,
coordinate, istruzioni e impostazioni. La revisione dipende dalla versione estratta,
dal contenuto, dalla richiesta e dai vincoli. I comportamenti restano indipendenti.
La generazione a unità ha un'identità distinta dalle GT precedenti. Nessuna migrazione
automatica di vecchie occorrenze prive delle garanzie richieste. Digest, verifiche
strutturali e richieste compatibili consentono di recuperare gli intermedi interrotti.
Riprendere con gli stessi parametri senza rigenerazioni. Gli hash rilevano danni
accidentali, non attestano autenticità o qualità delle fonti.

`regenerate_extraction=True` genera una versione distinta con nuova analisi.
`regenerate_analysis=True` mantiene l'estrazione. Una suddivisione in revisione può
richiedere nuove estrazioni locali. Conservare il risultato privato scelto per ciascun
esperimento e riutilizzarlo nelle ripetizioni. Non trasferire file della GT fra gli allegati.

- `runs/<id>/complete.json` contiene il record privato in `value`. `private_units` conserva
  unità e fatti revisionati. `concepts` contiene evidenze, importanze 1–5, conflitti diretti
  e riferimenti alla fonte originale. `segment_map` riporta le finestre iniziali adattate.
  Le ulteriori suddivisioni sono nell'albero dei segmenti. Controllare i riferimenti
  assoluti nelle evidenze. `catalog.json` e `coverage.json` sono privati.
- `partial` indica lacune, `review_pending` supervisione richiesta e `preliminary` esito
  preliminare. L'assenza intenzionale senza allegati è distinta dall'illeggibilità.
  `intentional_unreadable=[0]` dichiara intenzionalmente illeggibile la prima fonte.
  Se le fonti ordinarie risultano tutte illeggibili la pipeline si arresta.
  L'intervento umano è facoltativo e consente ispezione degli intermedi.
  L'estrattore e il revisore condividono il modello e possono ripetere gli stessi errori.
  Nessuna verifica scientifica. Gli esiti scientifici restano vuoti e le anomalie TTS
  non sono accertate.
### Atomicità nel segmento: estrazione e revisione

Lo statement deve essere leggibile da solo e contenere una sola affermazione con i
qualificatori necessari. Nel caso del carrello separare massa, spazio, tempo e velocità
media, se espliciti. Conservare le condizioni che identificano la misura. Una formula
con ipotesi o un nesso causa-effetto può richiedere più termini nello stesso fatto.
Ogni ID è controllato anche per contaminazioni fra testi diversi. Una corrispondenza
letterale richiede confronto sulla fonte, senza automatismi. Il modello segnala tutti
gli ID interessati in issues, usa missing per omissioni reali, corregge su bersagli
e ripete la revisione con i nuovi testi prima dei voti. Due invii normali per segmento,
più due per ciclo correttivo. Il validatore Python tutela gli elementi fuori bersaglio
e verifica la struttura. La precisione semantica dei nuovi prompt resta da misurare.

Il testo di INSTRUCTIONS è incluso anche nell’audit e nella correzione. Le nuove
richieste generano chiavi diverse. Manteniamo algoritmo 13 e catalogo 15. Non tentare
--resume-review su una richiesta precedente con prompt diversi. Per le sonde eseguire
una nuova estrazione e confrontare initial e final con la fonte, anche se issues è vuoto.
Il preventivo originario del Test 3 e il relativo grant riguardano il vecchio scenario.
Prima della validazione reale ricontrollare registro e quote. Il budget delle sonde
concorre al cumulativo generale e può cambiare il preventivo successivo.

- `atomic_preview.json` è una proiezione privata e deterministica, mai un input pronto
  per Evaluator. ID progressivi, statement per fatto, fonti audio e slide,
  riferimenti relativi, pagine e comportamenti. `reference_transcript.txt` unisce gli script
  con un separatore di riga. L'indice privato conserva intervalli e provenienze.
  La proiezione privata 2 conserva lo statement letterale e integra solo subject e
  condition del fatto se disponibili e assenti nel testo. Per una misura ellittica
  come «Vale 1 kg» aggiunge anche quantity quando il numero e l’unità coincidono.
  Esempio: contesto «Prova A: R2 misura 10 ohm; R2 assorbe 25 mA», statement «R2 misura
  10 ohm», subject R2, condition Prova A. Anteprima «R2 misura 10 ohm — Prova A».
  Definizioni, formule e cause con più elementi conservano l’intera relazione.
  Il contesto di unità resta integrale nel catalogo privato. atomic_checks.json
  associa ID della preview e del catalogo per controllo manuale se il contesto non
  compare letteralmente o più grandezze condividono lo statement. Le segnalazioni sono
  prudenziali, possono essere superflue e non individuano ogni errore semantico.
  Se lo statement contiene già fatti autonomi diversi o un qualificatore compare
  soltanto nel contesto, verificare gli originali. Nessun taglio o completamento
  inferito. Il file di controllo è privato e separato dallo schema della preview.
  La proiezione si rigenera a ogni run anche a cache completa. Algoritmo remoto 13,
  catalogo 15 e validazioni restano invariati.
  I PDF sono riferiti con percorsi relativi alla preview. La bozza storica v1 indica
  required/optional. La preview mantiene i numeri 1–5 in attesa di Persona 3.
  La bozza richiede almeno un concetto anche senza fonti. I test confrontano campi,
  riferimenti e tipi locali. Nessuna ratifica o validazione dell'Evaluator.
  Nel clone attuale shared ed evaluator espongono solo README. Non consegnare a terzi
  la cartella della GT, inclusi richieste di correzione, obiettivi e log.

### Budget e diagnostica per segmento

`estimate.json` conteggia i blocchi locali e proietta 2N+2 invii a freddo se N blocchi
sono leggibili. La cache può ridurli a zero. Con due cicli sono possibili fino a
quattro chiamate correttive aggiuntive per blocco e altre quattro per i comportamenti,
oltre a retry e suddivisioni. Il limite configurato del singolo output non viene alzato.
Il numero minimo di minuti RPM presuppone una finestra vuota e invii istantanei.

`forecast` usa due volte i caratteri dei metadati più prompt e schemi, divisi per tre,
poi 120 token per punto per la proposta reinviata e 1.600 token fissi.
Uscita ipotizzata 150 token per punto (120 estrazione e 30 revisione) più 500. Il calcolo esclude i token visivi dei
PDF e il costo reale dei retry. Nessun countTokens. La densità non misura il numero
effettivo di fatti. La rubrica e i limiti PDF richiedono ancora verifica sul servizio.

| Campione offline | Blocchi iniziali → adattivi | Invii base | Token ingresso | Token uscita | Totale stimato |
|---|---:|---:|---:|---:|---:|
| Test 3, 30 min | 4 → 18 | 38 | 154.742 | 110.300 | 265.042 |
| Ordinaria 90 min | 12 → 56 | 114 | 468.045 | 331.100 | 799.145 |
| Densa 90 min | 13 → 77 | 156 | 666.386 | 497.300 | 1.163.686 |

Calibrazione su due soli segmenti sintetici da 48 punti a 8192. Misurati 4857/1185
token candidati per estrazione/revisione ordinaria e 4169/1177 densa, 11952 e 10436
token totali. Le stime arrotondate 120/30 superano i massimi osservati per punto
di circa 19% e 22%. Si ipotizza lo stesso costo di estrazione per il testo reinviato.
I fissi 1600/500 riguardano i comportamenti e sono esclusi dalle sonde. Nessuna garanzia
sui segmenti successivi. La previsione può superare il budget anche per 30 minuti.
Il tetto effettivo entra nella cache GT e nella prenotazione di ogni tentativo.
Per riprendere mantenere la stessa configurazione. Il cambio di tetto separa le versioni.

### Controllo dei fatti quantitativi (soluzione C)

Validazione mirata del 28 dicembre 2026 completata sui primi due segmenti di prova
(uno per campione). Riscontro diretto sugli script e rispetto agli attesi: 48/48 per
ciascuno. Nessuna anomalia strutturale, correzione o suddivisione. Nella densa le
ripetizioni numeriche in quantity sono passate da 48 a zero. Ordinaria 12153 token
noti inclusa la sola revisione ripresa (6492), escluso il 503 di consumo ignoto.
Densa 11303. Voti interni presenti per tutti gli ID. Qualità dei voti, consolidamento
tra fonti e lezioni intere rimangono da verificare. Stato storico precedente alla chiusura.

Nei fatti privati subject identifica l'entità, condition le condizioni, quantity il nome
della grandezza, value il decimale esatto e measure l'unità originale. Per esempio
(R2, prova A, resistenza, 10, ohm). Il segnaposto ? indica campo ignoto o non applicabile.
Il nome può contenere cifre, come concentrazione di CO2. Un nome interamente numerico
o un value fuori formato genera un rilievo per ID. La proposta grezza resta ispezionabile.
La revisione locale confronta tutti i campi con frase ed evidenza originale. Un'approvazione
del modello non annulla un errore strutturale. Riparazione mirata e nuova revisione entro
i cicli disponibili. Se l'anomalia persiste il segmento resta irrisolto. Il catalogo
ricontrolla gli artefatti validati prima di confrontare firme e valori. Nessuna inferenza
di grandezze dalle unità. Due invii base per segmento, due ulteriori per ciclo correttivo.

Algoritmo 13, validazione 4 e nuovi prompt separano la cache storica. Le proiezioni
sopra includono i nuovi prompt. Ricalcolare prima degli invii.
Le vecchie sonde a 8192 hanno riportato 48 valori corretti ciascuna rispetto agli attesi,
ma la densa ripeteva value in quantity 48 volte. Controllare direttamente script, soggetto,
condizioni, grandezza, numero e unità prima e dopo la revisione. Le verifiche automatiche
non riconoscono ogni etichetta semanticamente errata. Le nuove prove remote richiedono autorizzazione.
Da root applicativa usare python -B -m worldbench.gt_segment_probe ordinary oppure dense
per il solo preventivo. Solo con consenso per la singola prova e piano gratuito verificato
aggiungere --send con WORLDBENCH_GT_SEND=authorized, poi ripristinare l'ambiente.
Le nuove directory diagnostiche preservano le precedenti.

Misurati offline i segmenti con configurazione predefinita e fixture sintetiche.
Il testo da 30 minuti coincide byte per byte con quello del Test 3 locale.
I minuti sono nominali. Gli invii sono calcolati, i token sono una proiezione.
Nelle vecchie simulazioni il solo confronto richiedeva 72, 162 e 1.846 invii per
Test 3, lecture90 e dense90. Le ipotesi di estrazione sono differenti.
La riduzione delle chiamate non prova la sostenibilità sul piano gratuito.

Il registro cumulativo privato `ground_truth/ledger` persiste tra esecuzioni.
Limiti locali invariati: 40 invii, 200.000 token e 4 RPM. Le prenotazioni preventive
usano byte, schema, output massimo e allegato. Un invio con consumo mancante conserva
la riserva. Anche una stima sotto il limite può provocare Pause per quota residua.
Nessun azzeramento o aumento automatico. Se interviene Pause per limite cumulativo,
fermarsi e verificare il registro. Per i soli RPM la procedura attende fuori dal lock
del registro e rivaluta tutti i limiti. `rpm_wait_seconds` è separato dai tempi API.

`progress/*/segment.json` indica blocchi completati e residui, fatti osservati,
chiamate base rimanenti e output stimato. `usage.json` separa invii, tentativi,
correzioni, cache, tempi e token mancanti. Non sommare due volte tentativi e recuperi.
`failed.json` registra sospensioni ed errori. Nessun risultato parziale interrotto
va usato come verità definitiva. Il registro locale non certifica le quote del servizio.


### Verifica offline

Per stimare una preparazione esistente sostituire il percorso con la directory privata effettiva.

```powershell
$env:WORLDBENCH_GT_SEND=$null; $env:WORLDBENCH_GT_FIXTURES=$null; $env:WORLDBENCH_GT_PREPARATION='C:\prove\preparazione30'; python -B -m worldbench.gt_diagnostic
```

### Budget adattivo (incremento 5)

Preventivo e consenso sono distinti. Selezionare la stessa preparazione e usare lo stesso
ambiente per i tre passaggi. Una sola elaborazione locale per root GT, comprese le sonde.
Il blocco tra processi si libera alla chiusura. Le sonde mantengono il proprio consenso
separato e concorrono al registro generale. Il provider simulato dei test usa cartelle
temporanee. I prompt e le soglie di segmentazione non dipendono dal budget.

Nel report estimate.json leggere adaptive_budget. work indica le richieste base ancora
mancanti, input e output estrapolati. full_forecast conserva la stima a freddo.
Le fasi usano la stessa chiave, SHA e controlli di produzione. Anche nel checkpoint
incompleto il preventivo segue i prompt effettivi fino alla prima richiesta mancante.
Non attribuisce risparmi per risposte future sconosciute. Una suddivisione salvata
mantiene la struttura dei figli. Retry, tagli futuri e correzioni impreviste sono extra.
Le previsioni residual.json in progress aggiornano il lavoro dopo segmenti e fasi.
In caso di stop o arresto riaprire lo stesso preventivo. Il preventivo non rinnova i tetti.

Con N invii residui, T input più output residui, k=WORLDBENCH_GT_FACTOR (1.25, minimo 1),
additional.requests = ceil(kN), additional.tokens = 1000 ceil(kT/1000) + H. Tutto zero
se cache completa. H è almeno 26000 e copre la più grande prenotazione prevista.
Per una richiesta nota usare byte prompt, schema, allegato e tetto output. Quando manca
la proposta di estrazione, ipotesi locale per il futuro audit: aggiungere 3 byte per
token di estrazione previsto e 2000 byte per schema, ID e istruzioni. Per il secondo
invio globale aggiungere 2000 byte. Non è un massimo garantito. visual_uncalibrated
segnala PDF senza costo visivo calibrato. Valutare allegati e margini prima del consenso.

baseline = registro di tutti gli scenari, reported per totali noti e held per consumi
ignoti. required = baseline + additional, tetti cumulativi suggeriti per una NUOVA
autorizzazione. above_general segnala insufficienza del limite generale. grant_left
e general_left sono i residui vincolanti durante una ripresa. Non sommare di nuovo
additional al grant esistente. Nessuna quota cloud viene letta. 4 RPM in attesa locale.
Un invio che non entra in entrambi i tetti determina Pause, anche con una stima positiva.
Uso effettivo comunicato e riserve ignote persistono nel ledger anche dopo errori.

Solo dopo approvazione della Persona 2, configurare esplicitamente eventuali tetti generali
di processo con WORLDBENCH_GT_LIMITS (JSON requests, tokens, rpm). Default 40, 200000, 4.
Rigenerare il preventivo con i tetti scelti. Copiare l’intero approval_code appena stampato.
Il codice lega scenario, configurazione, lavoro, margine, registro, versione del consenso
e limiti. Un preventivo superato viene respinto. Con il comando seguente si salva
unicamente l’autorizzazione privata in permissions, senza invii.

~~~powershell
$env:WORLDBENCH_GT_SEND=$null; $env:WORLDBENCH_GT_APPROVE=Read-Host 'Codice preventivo approvato'; try { python -B -m worldbench.gt_diagnostic } finally { Remove-Item Env:WORLDBENCH_GT_APPROVE -ErrorAction SilentlyContinue }
~~~

Controllare grant e limiti. Solo dopo ulteriore consenso per invio, piano gratuito,
fonti e quote RPM/TPM/RPD verificati, eseguire nella stessa sessione:

~~~powershell
$env:WORLDBENCH_GT_APPROVE=$null; $env:WORLDBENCH_GT_SEND='authorized'; try { python -B -m worldbench.gt_diagnostic } finally { Remove-Item Env:WORLDBENCH_GT_SEND -ErrorAction SilentlyContinue }
~~~

Per riprendere ripetere solo il comando di invio con nuova autorizzazione all’invio
e tetti approvati di processo. In caso di insufficienza richiedere nuova approvazione
sul residuo. Un nuovo grant sostituisce il residuo precedente a partire dallo speso
dello scenario, senza sommare le autorizzazioni. Non cancellare ledger, permissions o
checkpoint e non rigenerare forzatamente le fasi. Il cambio di preparazione, fonti,
configurazione o richiesta può cambiare scenario. Rimuovere gli override locali al termine.

Dalla root applicativa con pypdf disponibile, senza servizi esterni.

```powershell
python -B -m unittest discover -s tests -p "test_worldbench*.py"
```

157/157 WorldBench e 164 successi complessivi, con un errore preesistente per groq mancante
in AIppunti. Provider simulati per i test della GT. Nessuna chiamata reale, nessuna
estrazione semantica delle fixture lunghe eseguita.

### Precedenti storici e monitoraggio permanente

### Attesa RPM e confronto offline del 27 dicembre 2026

Il solo limite RPM sospende il singolo tentativo fuori dal lock del ledger. Al risveglio si rileggono tutte le prenotazioni. I limiti cumulativi di richieste e token hanno precedenza e producono Pause senza ulteriore invio. Non servono riavvii per una normale attesa RPM. Se un altro processo prenota nel frattempo sono possibili attese successive. Il lock della fase della cache resta distinto. La pausa può essere interrotta conservando i checkpoint. Ripartire con gli stessi parametri dopo aver verificato il budget. Il tempo rpm_wait_seconds compare in usage.json per fase e totale, nella prenotazione riuscita e negli eventi rpm.json. I tempi delle fasi includono l'attesa, seconds dei tentativi la esclude. Un arresto brusco può impedire il resoconto finale. Il registro locale non certifica le quote del servizio.

Per lo storico delle coppie, default storici: neighbors=4, posting=24, batch=32, characters=24000, rpm=4, requests=40, tokens=200000. Nessun filtro sulle famiglie ripetitive. I valori 1 e 2 sono soltanto varianti offline. Un vicino è una posizione per criterio e direzione, non un limite sul numero di confronti finali per occorrenza. Cambiando neighbors non presumere riuso dei gruppi precedenti.

| Campione | Coppie con 1 / 2 / 4 | Chiamate base con revisione |
|---|---|---|
| Test 3, 183 occorrenze effettive | 406 / 615 / 1139 | 26 / 40 / 72 |
| 90 minuti simulati con sovrapposizioni | 1301 / 1846 / 2577 | 82 / 116 / 162 |
| 90 minuti densi simulati con sovrapposizioni | 11194 / 18873 / 29528 | 700 / 1180 / 1846 |
| PDF e script cross | 6 / 6 / 6 | 2 / 2 / 2 |
| Tre fonti simulate, 24 entità | 148 / 198 / 360 | 10 / 14 / 24 |

La diagnostica ha usato file sintetici temporanei e provider in memoria. Nell'ultima riga la ricerca ha raggiunto 23, 28 e 48 contraddizioni rispettivamente su 48. Il riuso delle occorrenze del Test 3 ha permesso il confronto senza inviare dati. Non sono state misurate qualità semantica o durata reale GPU/API. Per la ripresa reale attendere approvazione, verificare che il budget cumulativo sia sufficiente e seguire la sezione GT segmentata. Le simulazioni non autorizzano cambiamenti del default.

### Ripresa diagnostica dopo errore di revisione

Dalla root usare python -B -m worldbench.gt_segment_probe ordinary --resume-review DIRECTORY
con la directory originale della sonda. Senza --send controlla offline campione, scenario,
configurazione, checkpoint, richiesta di estrazione e prima revisione. I nuovi run salvano
probe_config.json. Per il solo caso storico ordinario del 28 dicembre alle 02:18 UTC
la configurazione incompleta è ricostruita dai default con output 8192 e zero retry.
Con autorizzazione e piano gratuito verificato aggiungere --send e abilitare temporaneamente
WORLDBENCH_GT_SEND=authorized. Nuova directory con origin.json. Il monitor prenota solo
invii nuovi. Ammesse correzione e nuova revisione, nessuna estrazione o suddivisione.
Una nuova ripresa riparte dalla proposta originale. Gli errori bloccano senza fallback.

### Validazione delle sonde GT, 28 dicembre 2026

Con i prompt atomici ordinary ha restituito 48/48 fatti corretti e autonomi secondo il
controllo di Persona 2, senza omissioni, duplicati o asserzioni aggiuntive, due chiamate,
zero correzioni, 12475 token in 13,04 s. Voti di importanza ancora da verificare.
Per le sole sonde gt_segment_probe il tetto locale cumulativo autorizzato è 260000
token, 40 richieste e 4 RPM sullo stesso registro. Rimuovere WORLDBENCH_GT_LIMITS.
La produzione rimane a 200000 di default. Prima di dense verificare la quota esterna,
la prenotazione e il consenso. Il risultato di ordinary non convalida la GT completa.


### Diagnostica Test 3, sola estrazione del secondo segmento (28 dicembre 2026)

Dalla radice applicativa impostare WORLDBENCH_GEMINI_MODEL=gemini-3.1-flash-lite
per il singolo processo, rimuovere WORLDBENCH_GT_LIMITS e disattivare WORLDBENCH_GT_SEND.
Usare python -B -m worldbench.gt_segment_probe test3-second per verificare offline.
La sonda richiede lo storico locale della prova con i nuovi prompt: righe 13–24,
richiesta units del 503 delle 12:16:29 UTC. La stessa richiesta è riuscita alle
12:20:19 su Gemini 3.5. L’ultimo 503 di quel run riguarda il terzo segmento.
Non sostituire i campioni o riprendere la pipeline. La chiave applicativa non include
il modello, verificato separatamente insieme alla configurazione storica.

Solo con consenso specifico, chiave e disponibilità gratuita del modello verificate
aggiungere --send e abilitare WORLDBENCH_GT_SEND=authorized temporaneamente. Una sola
estrazione senza revisione, correzioni, dimezzamento o retry. Nuovo percorso privato
segment_diagnostics/test3-second/<modello>/<run> sotto ground_truth. Verificare
metrics.json e il tentativo in calls: risposta disponibile, validazione strutturale e
coordinate, tempi, modello, errori e consumo. Un errore senza utilizzo noto conserva
la riserva. Nessuna garanzia di qualità semantica. Nessun riuso nella cache di produzione.
Il limite locale delle sonde è ora 260000 token, 40 richieste e 4 RPM sul ledger comune.

Solo test3-second usa timeout_ms=120000 dopo verifica della configurazione storica a 30000. Zero retry. Le altre sonde mantengono il proprio timeout.

### Attese per errori temporanei GT (29 dicembre 2026)

Session.ask applica ai soli errori temporanei attese minime 30 e 60 s per i due retry
configurabili, al massimo tre tentativi. Usa il maggiore tra minimo e indicazioni
Retry-After e RetryInfo. Oltre 120 s o dopo tre errori temporanei si interrompe con
Pause. Un numero configurato inferiore di retry resta vincolante. Il singolo tentativo
SDK è distinto dalla politica applicativa. Politica in backoff.json, durata effettiva
in wait_N.json accanto ai tentativi. Non sommare due volte il tempo di fase. Le attese
RPM sono separate. Ogni tentativo richiede nuova prenotazione, controlli dei tetti e
RPM. Nessuna modifica alle identità. Ripristinare gli stessi parametri della preparazione.
In caso di pausa verificare anche la rappresentabilità del consenso mediante il fattore
unico del preventivo: non creare manualmente grant o modificare le riserve.

### Tetti GT espliciti

Lasciando WORLDBENCH_GT_CEILINGS assente si usa il margine automatico storico.
Per un preventivo esplicito usare questa variabile di processo con oggetto JSON
contenente esattamente requests e tokens, interi positivi cumulativi dello scenario.
Le nuove disponibilità sono le differenze dai consumi di scenario, comprese le riserve
ignote. Ogni differenza deve essere positiva e rientrare nel residuo generale. Il fattore
automatico non determina i due importi espliciti. La riserva singola resta informativa.
Ripetere la stima con WORLDBENCH_GT_APPROVE uguale al codice appena verificato solo dopo
consenso. Il grant è versionato e validato con lo stesso meccanismo storico. Eliminare
APPROVE e CEILINGS prima dell’esecuzione, mantenere i limiti di processo autorizzati.
Per retry e invii controlli e prenotazioni restano quelli del monitor. Mai aumentare
automaticamente o riportare margine già consumato.

### Chiusura approvata dell’incremento 5 — 29 dicembre 2026

Persona 2 ha approvato la chiusura dell'incremento 5 nel perimetro della GT preliminare
testuale sintetica. Incrementi 1–5 conclusi. Nel Test 3 ricostruito offline i 720 fatti
attesi corrispondono a 720 concetti distinti esportati. Copertura e precisione rispetto
alla fonte 100%, zero omissioni, fatti privi di supporto o duplicati residui. Conservate
732 evidenze, riusati 38 checkpoint, integrità storica preservata. Suite WorldBench
185/185 superati nella validazione conclusiva. Zero chiamate API per la ricostruzione.

La durata di 30 minuti è nominale per lo script sintetico. Il WAV offline dura 4,75 s.
Rimangono da dimostrare la generalizzazione a lezioni reali, PDF complessi e contenuti
semanticamente articolati e la deduplicazione semantica generale. La qualità didattica
delle importanze manca di validazione indipendente. La GT resta preliminare. Verifica
scientifica e interoperabilità definitiva con Evaluator restano aperte. Questi limiti
sono accettati nel perimetro di chiusura.

Incremento 6 in progettazione, implementazione non avviata. Provider di ricerca aperto.

Persona 2 ha confermato il consolidamento lessicale prudenziale nelle sovrapposizioni,
la media dei voti originali con metà verso l’alto e la diagnostica privata info, warning,
error con blocco per errori strutturali accertati. Accettate la versione privata separata
in reconstructions e la soppressione degli avvisi ridondanti. Restano invariati i contratti.

## Incremento 6A — verifica scientifica privata

La generazione preliminare termina ancora con `scientific_check=not_performed`.
Per controllare una versione salvata, il punto di ingresso interno è
`worldbench.gt_science.verify_science`. Il coordinatore non gestisce le singole ricerche.
Non esiste ancora un comando per invii reali. Il provider di ricerca resta da scegliere.

- Passare il Path privato `ground_truth/runs/<versione>/complete.json` con il suo
  marcatore sha256, Gemini con la relativa configurazione, un Monitor con registro
  e limiti autorizzati e un oggetto Search. Nessuna estrazione da ripetere.
- `explicit` e `intentional` sono ID di concetti già identificati dallo sperimentatore.
  Gemini esamina tutto il catalogo. Python aggiunge conflitti, ID indicati e importanza
  5 verificabile o dubbia. Con `full=True` seleziona tutti. Un escluso resta not_verified.
- Search espone `identity` (nome, versione, opzioni pubbliche senza segreti) e
  `search(query)` con `error` vuoto in caso di successo e `results` elenco di URL
  (`url`), titolo (`title`), testo (`text`) e dizionario `metadata`. Segnalare i
  guasti con error o eccezione. Una risposta vuota valida è distinta da un guasto.
  Nessun adattatore simulato nell'applicazione.
- Una query può coprire più ID. Ogni giro esamina insieme fonti ed esiti, con
  motivazioni separate. Solo fonti accepted citabili. rejected e uncertain restano
  tracciate. Esiti supported, contradicted, partially_supported, inconclusive e
  not_verified. Gli approfondimenti motivati riaprono solo gli ID interessati.
  Le posizioni e le proposte di rettifica restano separate dall'originale.
- `ground_truth/science/versions` contiene versioni private con originale, motivi,
  ricerche, fonti, evidenze condivise ed esiti. Solo complete.json con digest valido
  indica completamento. Verifica umana facoltativa sugli artefatti. Nessun inoltro
  ad AIppunti o cambiamento della preview per Evaluator.
- Cache privata comune per contenuto. Ripetere con gli stessi parametri e lo stesso
  `refresh` per recuperare le operazioni valide. Un nuovo identificativo esplicito
  forza nuove acquisizioni mantenendo lo storico. Nessuna scadenza automatica.
  `search_limit` conta i tentativi nel gruppo di cache, anche falliti, su tutti
  gli scenari. Se omesso manca un tetto locale per la ricerca. Il monitor Gemini
  continua a usare il proprio registro. Dopo una pausa controllare disponibilità,
  limiti e autorizzazioni prima di riprendere.

Prima dell'uso reale definire condizioni di conservazione, quote, invio di dati
privati, adattatore, gestione delle dimensioni e validazione sperimentale.
Test mirati offline dalla root con `python -B -m unittest discover -s tests -p test_worldbench_science.py`.
## 6B.2 — LangSearch sperimentale

Solo diagnostica indipendente. Dalla root applicativa aprire con
`notepad .\worldbench\.env` e inserire manualmente LANGSEARCH_API_KEY. Copiare
solo i parametri mancanti della sezione LangSearch di .env.example. Precedenza
processo, file, default. TIMEOUT in secondi per operazione di rete, COUNT 1–50,
MODE snippet, text, highlights (snippet con estratti) o both (testo con estratti),
LENGTH caratteri per testo per risultato. Il testo sostituisce lo snippet.
Trattare tutti i contenuti come dati esterni non affidabili. Uno snippet può
essere insufficiente. Nessun invio di materiale degli sperimentatori.

Documentazione consultata il 30/12/2026
[Web Search](https://docs.langsearch.com/reference/search-api-guide),
[errori](https://docs.langsearch.com/api/errors),
[quote](https://docs.langsearch.com/limits/api-limits).
Dashboard Free riferita da Persona 2: 5 RPS, un milione TPM, TPD ignoto,
reset 00 UTC, account condiviso tra chiavi, zero USD e nessuna carta richiesta.
300/min è una conversione teorica. Verificare il saldo prima della prova.

Prima prova offline con `python -B -m worldbench.langsearch_diagnostic connect`.
Una query pubblica BIPM, un risultato snippet, timeout 20 s, zero retry.
REQUESTS e TOKENS inizialmente zero. Proposta da autorizzare per il solo primo
test: 1 tentativo e 20000 token. RESERVE=20000 è una scelta prudenziale provvisoria
per il primo snippet, senza calibrazione. Rivalutarla prima di aumentare count o
lunghezza. La riserva resta impegnata se manca usage. TPM locale calcolato su 60 s
con riserva prima dell'invio e attesa prudenziale, RPS locale 1. Possibili sforamenti
per output inatteso e uso concorrente dell'account. Il registro copre una singola
sessione locale. Eseguire un processo alla volta e controllare il consumo tra sessioni.

Solo dopo consenso separato e conferma dei diritti di conservazione di fonti e risposte,
impostare i tetti nel processo e aggiungere --send --rights-confirmed al comando.
Senza entrambi i consensi l'adattatore blocca la rete. Mai attivare in produzione.
Log sotto results/langsearch, esclusi da Git. Non distribuire i record. Conservare
solo se autorizzato. Usare lo stesso test e --session per la ripresa con parametri
identici. Cache verificata con SHA256. Dopo un arresto controllare start ed end.
Un tentativo senza end, Retry-After o un 429 sospende la sessione, anche se la causa
è dubbia. Controllare dashboard e attendere prima di valutare una nuova autorizzazione.
Nessuna ripetizione automatica della connessione.

Sostituire connect con modes (6 confronti), quota (una ricerca), quality (20 casi
da confermare indipendentemente con i riferimenti riportati), extract (7 forme
documentali), repeat (stessa domanda a distanza di tempo con --session diversa,
poi --compare nome_precedente offline). Controllare manualmente pertinenza, autorevolezza,
indipendenza, prove attese, completezza, formule, condizioni e tabelle nei risultati
ordinati. I riferimenti sono piste da validare. Nessun giudizio automatico.
Per quota annotare prima e dopo la percentuale consumata a dashboard stabilizzata,
senza altro traffico né cambio giornata UTC. Rileggere offline con --before 2 --after 5
--resolution 1 (esempio). Intervallo dato da 100 volte token noti diviso variazione
in punti più o meno un passo di arrotondamento. None indica dati insufficienti.
Non provocare esaurimento per misurare la quota.

Metriche cumulative per sessione. Successi e timeout sul totale tentativi inclusi
interrotti. Empty conta risposte riuscite vuote, without_text i singoli risultati
senza testo. Somme input e output dei soli campi disponibili, totale comunicato o
somma di entrambi. Medie token sui tentativi con totale noto e sui rispettivi
risultati. --useful N richiede conteggio manuale dei risultati utili della sessione
con consumi completi. Latenza in secondi min/media/mediana/max/p95 (rango superiore
da 20 campioni), attesa distinta. Seconds somma latenze, escluso lavoro locale.
Cache indica operazioni riusabili nel piano corrente. Overlap è intersezione su
unione URL distinti, moved e changed contano URL comuni con rango o testo diverso,
availability i cambi presenza testo. Confrontare separatamente i registri token.
Le simulazioni esistono solo nei test.

6B.2 — Persona 2 autorizza sperimentazione provvisoria distinta dalla conferma
contrattuale. Per connect usare --experimental (solo metriche e parametri locali,
risposta in memoria, cache ordinaria preservata). Mai attestare --rights-confirmed
senza riscontro. Nessuna redistribuzione. Termini https://langsearch.com/terms-of-service
§§3–4, conservazione permanente aperta. Consenso singolo esaurito. Non reinviare.

6B.2 — Eccezione approvata al blocco connect. Solo dopo network registrato usare
connect --experimental --send --retry-network con LANGSEARCH_REQUESTS e LANGSEARCH_TOKENS
espliciti nel processo e consenso specifico per ogni esecuzione. Stessa sessione,
un invio manuale, nessun automatismo. Il consumo ignoto mantiene la riserva originaria.
Conservazione solo metriche e parametri come prima. Non cambiare sessione per riprovare.

6B.2 — 30/12/2026. Connect 2 riuscito 8+551=559 token confermati da Persona 2,
3,026 s, uno snippet. Primo tentativo ignoto riservato 20000. Preparata binary
--experimental nello stesso registro (langsearch.py, langsearch_diagnostic.py,
test_worldbench_langsearch.py). Offline 12/12 mirati, saldo 1 e 20000 con tetti 3/40559.
Solo Persona 2 aggiunge --send per il terzo tentativo. Testi solo in console privata
senza trascrizione, chiudere dopo esame. Controllare manualmente ordine e caso peggiore.
Nessun invio in sessione. Attesa esito, incremento 6 aperto.

## 6B.5 — verifica scientifica privata dopo l'estrazione

LangSearch è il primo provider approvato. Le riserve indicate in precedenza
sono storiche. L'estrazione restituisce ancora il percorso del record preliminare.
Usare da Python worldbench.gt_langsearch.verify_preliminary(path, settings_gt,
monitor=monitor, public_queries=...). Il metodo restituisce il percorso della versione
privata arricchita e riusa verify_science e il registro Gemini della root GT.
Usare un Monitor dedicato con directory di run privata nuova e limiti esplicitamente
autorizzati per Gemini. Verificare anche grant se associato. Non riutilizzare i consensi
dell'estrazione. Nessuna esecuzione automatica alla preparazione dei materiali.

La regola storica di conservazione integrale è sostituita dalla sezione 6C selettiva.
Non dichiarare retention senza diritti permanenti verificati. Non usare la diagnostica
come autorizzazione alternativa.
Trattare tutti i risultati come materiale non fidato. Nessun download dei link.
public_queries è la raccolta delle stringhe esatte già autorizzate per divulgazione.
Se manca una query, controllare versions/*/pending/*/query.json in ground_truth/science,
verificarne neutralità e riservatezza e riprendere con la stessa GT, parametri e refresh
aggiungendo solo query pubblicabili. Le richieste compatibili restano riusabili.
Non comunicare testi privati o istruzioni sperimentali. Gli artefatti restano privati.

Default scientifici 5 risultati text, 3000 caratteri, 1 RPS. Override processo > .env >
default. Valori espliciti della diagnostica in .env prevalgono: verificare COUNT, MODE,
LENGTH e RPS prima di procedere. LANGSEARCH_REQUESTS e LANGSEARCH_TOKENS includono
lo storico locale di tutte le sessioni results/langsearch. LANGSEARCH_SCENARIO_REQUESTS
e LANGSEARCH_SCENARIO_TOKENS valgono per ID scenario cumulativo anche tra versioni.
Tetti zero salvo assegnazione. Le sonde storiche prive di scenario gravano solo sul
generale. Autorizzare anche il valore RESERVE per invio: 20000 storico diagnostico,
da ricalibrare. Il consumo finale può eccedere la prenotazione. Ogni start impegna
uno slot e la riserva finché manca un totale. Verificare start.json e end.json
prima di riprendere. Un solo processo. Controllare dashboard condivisa, TPM e quota
giornaliera ignota. Il registro locale non include chiamate esterne alla workspace.

Solo in verifica scientifica: rete, timeout, 5xx o frequenza riconoscibile ammettono
due ripetizioni dopo 30/60 secondi rispettando Retry-After. Oltre 120 secondi sospendere.
Quota dubbia o giornaliera e budget insufficienti sospendono. Accesso negato arresta.
Nessuna ripresa automatica dopo sospensione. Un'interruzione lascia la versione
incompleta. Solo una valutazione eseguita può concludersi con inconclusive.
Nessuna modifica all'esportazione per Evaluator. La fase 6C richiede autorizzazione
separata e prove reali di selezione, qualità, costi e riproducibilità.
## 6B.5 — esecuzione per fasi della verifica scientifica (31 dicembre 2026)

La procedura seguente sostituisce il doppio consenso iniziale descritto sopra.
Dalla root applicativa usare python -B -m worldbench.gt_science_diagnostic e il
percorso privato runs/<versione>/complete.json. Usare un processo alla volta.
Le azioni sono mutuamente distinte:

* status PERCORSO legge consumi locali complessivi e di scenario dei due provider,
  riserve ignote, saldo grant, ultima versione e file di avanzamento. I percorsi
  stampati sono privati. Controllare anche la dashboard.
* quote PERCORSO --general R T --scenario N S --stage screen esamina la cache
  validata fino alla prossima operazione mancante. Nessuna chiamata né grant.
  R,T sono i tetti cumulativi Gemini del registro GT comune, N,S i tetti cumulativi
  scientifici per ID (anche tra riprese). RPM ordinario 4. In assenza di --scenario
  la proposta adattiva è indicativa, non approvabile direttamente in questa CLI.
  work.largest include byte di prompt e schema più il massimo output effettivo
  configurato per la sessione scientifica (almeno 32768). Input circa byte/3.
  Output nullo nel calcolo puntuale significa ignoto escluso dalla stima, coperto
  dalla prenotazione. forecast_complete falso. Non usare il residuo come costo finale.
  Una fase bloccata o tutta in cache non crea bisogno autorizzabile. Esaminare
  reason, work, baseline, scenario_used, grant_left, next_fits e approval_code.
* approve ripete gli stessi argomenti del preventivo aggiungendo --code CODICE
  soltanto dopo consenso esplicito. Scrive il permesso locale del registro in
  permissions/<scenario>. Il codice dipende anche da GT, lavoro, storico, permesso
  precedente e limiti. N e S sono tetti assoluti: conteggiano il consumo pregresso.
  Evitare rinnovi in ripresa. Per nuove disponibilità proporre e approvare prima
  i nuovi tetti cumulativi. Mai passare --send ad approve.
* run PERCORSO --general R T --stage screen --send richiede autorizzazione distinta.
  Omettere --scenario e --code. I limiti generali devono rientrare nel permesso.
  Usare ID dichiarato dello scenario scientifico, distinto dal digest di estrazione.
  Il wrapper controlla il digest del record, usa il grant su disco e ricostruisce il
  monitor prima del lavoro. Ogni tentativo resta vincolato a entrambe le capienze.
  Anche la ripresa da cache passa dall'ingresso controllato.

--stage è un punto di arresto inclusivo. Il processo ripercorre le fasi precedenti
usando cache verificate. In assenza di cache compatibile può eseguire anche i
prerequisiti mancanti, quindi rileggere quote prima di run. Mantenere identici GT,
configurazione e refresh. Senza --stage prosegue fino al completamento o sospensione.

1. screen: selezione adattiva. Controllare selection.json. Nessuna ricerca.
2. queries: pianificazione. Esaminare privatamente queries/*/response.json.
   Sia screen sia il primo piano richiedono soltanto consenso Gemini e budget.
3. search: prima dell'accesso anche locale richiedere diritti e consenso all'uso
   transitorio (--transient) oppure diritti di conservazione confermati (--retention). Ripetere --query 'stringa esatta' per ogni
   query controllata. Usare i tetti LangSearch e i consensi del README 6B.5.
   Le query mancanti sospendono e lasciano pending/*/query.json. Non divulgare
   dati privati. Ispezionare search/*/history.json dopo il recupero.
4. assessment: ripetere conferma d'uso ed elenco approvato. Occorre --to-gemini
   per trasmettere i testi. Dopo search, quote stima su metadati e lunghezze.
   Prevedere nuove ricerche. Con approfondimenti il checkpoint
   interrompe prima del piano successivo, altrimenti viene pubblicato complete.json.
   Per proseguire indicare --cycle 2, poi 3 ecc. a partire da queries. Occorre
   riconfermare i diritti anche per i piani successivi che dipendono da giudizi
   precedenti. Ripetere anche le query già approvate per i cicli precedenti.

checkpoint.json indica pausa voluta, suspended.json interruzione, complete.json con
sha256 indica esito completo anche se scientificamente inconclusive. Le versioni
restano separate. La prenotazione e la chiave delle richieste Gemini scientifiche
ora riflettono il limite effettivo del provider. Le vecchie cache con chiave 8192
non coincidono con quelle a 32768. Nessun aggiornamento o cancellazione retroattiva.
La conferma dei diritti per le evidenze reali resta aperta.
### Diagnostica privata Gemini e stato della verifica scientifica — 31 dicembre 2026

Per i nuovi errori Gemini GT consultare attempt_N.json e il corrispondente result.json
nel ledger privato. http_code è il codice HTTP, timeout_ms il valore passato all'SDK
per la richiesta, seconds la durata misurata. Quando riconoscibili, provider_message
contiene un breve estratto canonico consentito, provider_status lo stato, request_id
un identificativo strutturato, retry_after l'indicazione HTTP in secondi come stringa
oppure data con fuso ISO 8601. Il suggerimento del provider è distinto da retry_seconds,
attesa decisa dall'applicazione. Un campo assente può essere indisponibile o escluso
per riservatezza. Nessun dump di eccezioni, interi header o corpo degli errori.
Non divulgare i registri. Nessun recupero retroattivo dei dettagli mancanti.

In science/monitor/<esecuzione>/usage.json leggere science_status insieme a partial.
paused e false indicano checkpoint programmato, suspended e true indicano arresto
tecnico o autorizzativo, completed e false indicano versione pubblicata. Per i monitor
precedenti privi del campo verificare sempre il marcatore nella versione privata:
suspended.json prevale sul vecchio partial=false. Un'interruzione brusca può impedire
la scrittura del monitor. Gli esiti scientifici restano separati dallo stato operativo.
## 6C — conservazione selettiva delle prove (1 gennaio 2027)

Questa sezione sostituisce la precedente ipotesi di archivio integrale e le vecchie
istruzioni di riuso del testo. LangSearch resta il provider iniziale provvisorio.
La fattibilità del recupero non accerta i diritti. In assenza dei riscontri fermarsi
al primo piano queries. Consensi distinti per servizio, invio, singole query pubbliche,
uso temporaneo dei contenuti e trasmissione a Gemini. Le opzioni sono dichiarazioni
manuali, non concedono licenze né aggiornano i permessi di spesa.

- --transient solo dopo riscontro positivo sulle condizioni del servizio e delle fonti
  per uso temporaneo, archiviazione bibliografica e valutazioni derivate. Per l'uso
  transitorio non indicare --retention. Quest'ultimo resta riservato a diritti permanenti
  realmente accertati. In entrambi i percorsi scientifici le nuove scritture sono selettive.
- --to-gemini solo dopo conferma separata di liceità e consenso a trasmettere le fonti a
  Gemini, inclusi i termini del piano, trattamento, conservazione esterna e licenze.
  Necessario prima dell'invio delle fonti e quando serve una nuova ricerca per giudicarle.
  Il blocco si applica anche alle riprese. --send e l'elenco esatto di --query restano
  necessari per run. Non utilizzare contenuti storici per evitare i controlli.
- Il disco privato conserva query, ordine, associazione agli ID, URL HTTP(S), titoli,
  date riconosciute, identificativo temporale di acquisizione, caratteri e SHA-256
  UTF-8 del campo testuale fornito dall'adattatore. I metadati sono proiettati su campi
  ammessi, anche per gli scarti. Conserva separatamente decisioni, motivi, riferimenti,
  posizioni, correzioni, consumi e versioni. Il giudizio verificato è riusabile, non una
  copia del documento. Nessuna scadenza automatica. Nessuna pubblicazione per AIppunti.
- L'assessment usa testo in RAM e log con impronta della richiesta, esito e contatori.
  Nessuna risposta grezza di valutazione nei tentativi, anche con JSON malformato.
  Le motivazioni devono essere autonome e concise. Il controllo locale rifiuta
  risposte che riprendono l'intera fonte normalizzata da 8 caratteri, 8 parole
  consecutive o 48 caratteri consecutivi. Sono scelte tecniche conservative, non una
  soglia giuridica. Possibili falsi positivi, parafrasi e trasformazioni non rilevate.
  Controllare manualmente le valutazioni private. La RAM del processo non garantisce
  cancellazione fisica, protezione da dump/swap o politiche dei servizi remoti.
- La diagnostica ordinaria con diritti confermati memorizza solo la proiezione
  bibliografica. Le sonde sperimentali restano a sole metriche. Proteggere anche il
  terminale, senza trascrizione, redirect o esportazione delle risposte.
  I record storici non vengono né migrati né rimossi. I vecchi risultati di ricerca
  integrali e i prompt storici con fonti non sono riusati come nuove prove selettive.
  Preservare senza redistribuire e riesaminare separatamente con Persona 2.

### Sospensione e costi di ripresa

Mantenere stessa GT, configurazione, query approvate e refresh. I primi screen e queries
restano compatibili. La cache selettiva di ricerca consente di ricostruire il catalogo.
Una valutazione validata compatibile con modello, obiettivi, piano, fonti e hash evita
nuove chiamate. Una cache di soli metadati non suffraga un nuovo giudizio.
Dopo --stage search il processo termina: alla ripresa per assessment saranno necessarie
nuove acquisizioni per le query con fonti utili e prive di giudizio riusabile. Un errore
o una sospensione prima del salvataggio del giudizio ha lo stesso effetto. Tutte le
riacquisizioni attraversano lo stesso registro, compresi tentativi falliti, riserve,
tetti globali e di scenario, RPS/TPM, ritardi, consensi e query esatte. Ogni versione
è distinta. A contenuto cambiato corrisponde una nuova impronta. Le prove precedenti
restano tracciabili. Un approfondimento può richiedere anche le ricerche dei cicli passati.

Per ridurre duplicazioni usare direttamente --stage assessment dopo queries nello stesso
processo con le necessarie conferme, se preventivi e consensi lo consentono. Per misurare
prima i caratteri usare search separato tenendo conto del doppio recupero. quote su queries
riporta planned_queries e pending_approvals. Senza acquisizioni disponibili la simulazione
successiva può indicare blocked, mai interpretarla come costo zero. Dopo search il
preventivo offline di assessment con consensi confermati riporta reacquisitions e
evidence_characters per le prove note. Stima variabile a quattro byte per carattere
oltre al prompt e al limite di output. Non è una garanzia, i contenuti possono cambiare.
Il monitor prenota sulla richiesta effettiva prima di Gemini. Una pausa per insufficienza
può quindi seguire ricerche già addebitate. Il giudizio si conserva solo dopo validazione.
In nessun caso una pausa tecnica dimostra incertezza scientifica. La riproducibilità
metodologica sostituisce la disponibilità esatta del testo storico.
