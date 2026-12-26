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

## Ground Truth preliminare (incremento 5)

Dalla root applicativa usare un ambiente dedicato con `python -m pip install -r worldbench/requirements.txt`.
`pypdf>=4.0,<7` è già dichiarato nella root. WorldBench lo usa per ricomporre pagine PDF,
inclusa la grafica. L'estrazione semantica è affidata a Gemini. Il codice usa l'SDK 3.12.0,
senza OCR aggiuntivo. La GT precede l'esecuzione di AIppunti. Rimane privata in
`settings.data_root/ground_truth/`. Proteggere l'intera directory, inclusi prompt,
trascrizioni e risposte. L'isolamento è logico. Non consegnarla come allegato.

```python
from worldbench.config import load_settings
from worldbench.ground_truth import preliminary

settings = load_settings()
# prepared è il PreparedMaterials già ottenuto da prepare_from_json.
estimate = preliminary(prepared, settings, estimate_only=True)
```

La stima locale riporta blocchi, caratteri, byte PDF e chiamate di base (due per blocco
leggibile, due per il consolidamento se necessario e due per l'analisi). Correzioni,
suddivisioni e retry possono aumentare il totale. La cache può ridurlo fino a zero.

1. L'ingresso controlla manifest, copie originali e hash. La trascrizione attesa archivia
   ogni script originale con indice. Vale null senza script. Nessun STT o verifica del parlato.
2. Estrazione indipendente dalla richiesta. Finestre iniziali di 6.000 caratteri o 6 pagine
   con contesto sovrapposto dove possibile. Riferimenti inclusivi da uno per pagina,
   riga o carattere assoluto per righe lunghe. Indici delle fonti da zero. PDF inviati
   direttamente come documenti multimodali. Limite locale 12 MB per parte prima di base64.
   Risposte locali incomplete o troncate provocano suddivisione finché possibile.
3. Il consolidamento globale assegna ogni fatto a un solo gruppo di equivalenza.
   Il primo membro identifica il concetto. Restano i riferimenti e i conflitti reciproci.
   L'analisi usa richiesta letterale quando prevista, scenario, vincoli e operazioni.
   Il modello assegna importanza 1–5 e descrive comportamenti osservabili.
4. Python controlla formato, intervalli, identità, completezza degli ID e reciprocità.
   Una richiesta separata allo stesso modello ricontrolla ogni fase. Per l'estrazione
   riceve anche il blocco originale, per le fasi globali il catalogo e i dati pertinenti.
   Sono possibili errori correlati. Nessuna verifica scientifica. `cycles=2` limita
   le correzioni per fase o blocco indipendentemente dai retry tecnici. Si preservano
   gli elementi fuori bersaglio. Errori residui interrompono la pubblicazione.
5. `runs/<id>/complete.json` contiene il risultato in `value`, con digest separato.
   Conservare il percorso e le versioni per le ripetizioni. Le due cache in `extractions`
   e `analyses` controllano identità, SHA-256 e struttura. `regenerate_extraction=True`
   produce una nuova versione che richiede una nuova analisi. `regenerate_analysis=True`
   conserva l'estrazione. Le versioni precedenti restano disponibili. Dopo interruzione
   rilanciare a parità di input senza forzare per recuperare le chiamate complete.
   Consultare `work/` per richieste, verifiche, proposte, tempi e token disponibili.
   Non si garantisce la ripetibilità di una generazione remota.

`preliminary` indica un risultato preliminare. `supervision=True` marca `review_pending`
per ispezione privata. `partial` prevale in presenza di lacune. Tutti gli esiti hanno
`definitive=false`. Consultare `coverage.json` e `failed.json` in caso di problemi.
Se nessuna fonte è leggibile la generazione si arresta, salvo difficoltà intenzionale
esplicitata con `intentional_unreadable=[0]` per la prima fonte (elencare tutte quelle
interessate). L'assenza deliberata produce `absence=true` e concetti vuoti.
Un TXT non UTF-8 viene già respinto in preparazione. Lo stato di supervisione consente
ispezione, senza interfaccia di approvazione. Gli hash rilevano alterazioni accidentali,
senza autenticare l'autore. L'integrazione globale richiede un catalogo che entri nel
contesto locale di 400.000 caratteri per prompt e nella risposta. Le fasi globali usano
almeno 32.768 token di budget di output. Se si superano i limiti il flusso può fermarsi
con artefatti intermedi. Restano da provare lezioni da 30–90 minuti, fedeltà semantica,
dimensioni delle richieste, SDK con PDF reali e prestazioni. Nessuna esecuzione congiunta
con AIppunti o Evaluator.

### Vincoli Google e fonti tecniche

[Gemini 3.5 Flash Lite](https://ai.google.dev/gemini-api/docs/models/gemini-3.5-flash-lite)
documenta PDF, output strutturati, 1.048.576 token in ingresso e 65.536 in uscita e
un livello gratuito. [Elaborazione documenti](https://ai.google.dev/gemini-api/docs/document-processing)
indica 50 MB e 1.000 pagine per PDF. Il codice usa parti inline, senza Files API.
[SDK Python 3.12.0](https://pypi.org/project/google-genai/3.12.0/) e
[JSON strutturato](https://ai.google.dev/gemini-api/docs/structured-output) per Part.from_bytes
e schema di risposta. Compatibilità valutata staticamente, da verificare nel servizio.
Controllare [quote per progetto](https://ai.google.dev/gemini-api/docs/rate-limits)
in AI Studio prima delle prove. La disponibilità del piano dipende dal progetto.
I [termini](https://ai.google.dev/gemini-api/terms) prevedono possibili utilizzi dei
dati e revisione umana per servizi gratuiti, con regole specifiche per SEE, Svizzera
e Regno Unito, anche per la distribuzione di client. Usare solo dati sintetici
autorizzati. Vengono trasmessi script, pagine, proposte e, in analisi, messaggio,
istruzione e decisioni private. Verificare anche il diritto di inviare questi ultimi.

### Diagnostica reale separata — in attesa di autorizzazione

PowerShell dalla root, una riga alla volta. Prima creare i campioni locali.

```powershell
$env:WORLDBENCH_GT_FIXTURES='create'
python -B -m worldbench.gt_diagnostic
Remove-Item Env:WORLDBENCH_GT_FIXTURES
```

Usare il percorso stampato. In assenza di autorizzazione fermarsi ai campioni.
Dopo autorizzazione separata alla preparazione, configurare Gemini gratuito e
Azure F0 solo se occorre sintesi. Iniziare con text.json. La preparazione può
consumare quota dell'interprete e del TTS. Per una preparazione esistente saltare
la seconda riga e indicare la directory contenente private e attachments.

```powershell
$env:WORLDBENCH_GT_INPUT='C:\prove\text.json'
python -B -c "import os; from worldbench.preparation import prepare_from_json; from worldbench.config import load_settings; print(prepare_from_json(os.environ['WORLDBENCH_GT_INPUT'],load_settings()).directory)"
$env:WORLDBENCH_GT_PREPARATION='C:\prove\preparazione'
$env:WORLDBENCH_GT_SEND=$null
python -B -m worldbench.gt_diagnostic
```

Leggere la stima. Solo dopo conferma del piano gratuito, della quota e del consenso
esplicito all'invio dei contenuti al servizio, per un caso alla volta:

```powershell
$env:WORLDBENCH_GT_SEND='authorized'
python -B -m worldbench.gt_diagnostic
Remove-Item Env:WORLDBENCH_GT_SEND
```

| JSON | Controllo manuale atteso |
|---|---|
| text | A=1 e B=2 a pagina 1 |
| pdf_2a | Test 2A, sample_centered.pdf. Pagina 1 A=1 e B=2. Pagina 2 C=A+B e barra B visivamente doppia di A, senza dedurre scale numeriche. |
| pdf_2b | Test 2B, sample.pdf originale. Valutare successivamente l’incertezza dell’attribuzione delle barre. |
| pdf | Alias storico del 2B |
| long | Verificare più intervalli, ripetizioni unificate e conflitto A=4 alla fine |
| mixed | Riferimenti PDF e script conservati, conflitto esplicito |
| broken | Arresto per PDF illeggibile |
| partial | Lacuna registrata per il secondo file, risultati leggibili conservati |
| empty | Richiesta letterale e comportamento per assenza, nessuna trascrizione |

Confrontare con gli originali anche omissioni, riferimenti, scale, vincoli e
comportamenti. Ripetere lo stesso input per verificare i due riusi senza invii.
Cambiare soltanto la richiesta e controllare il riuso della sola estrazione.
Mantenere i file fuori dal controllo versione. Le prove simulate non misurano
qualità didattica o scientifica.

### Verifica offline della GT

Dalla root applicativa con i requisiti WorldBench disponibili:
`python -B -m unittest discover -s tests -p "test_worldbench_gt.py"`.
Ultima verifica con 25 nuovi test in 114/114 WorldBench. La suite complessiva
ha registrato 121 successi e un problema già presente di importazione di groq.
I PDF sono sintetici e il provider è simulato. Per richiamare una versione
conservata, leggere `value` in `complete.json` e confrontare il digest SHA-256
dell'intero record tramite `worldbench.gt_protocol.digest` con `sha256`.
I dati di riferimento e i log possono contenere istruzioni private.

### Consolidamento offline prima delle prove reali

Versione 3. Prima del riuso verificare manifest, originali, allegati e hash del derivato. Il controllo dei WAV non attesta il parlato. Le finestre possono sovrapporsi. Il controllo degli estremi rileva buchi e la suddivisione adattiva deve ricostruire l’intervallo originale. La partizione esaustiva degli ID e la reciprocità dei conflitti erano già controllate. La copertura semantica resta da verificare. Nessuna soglia di concetti. Le correzioni preservano le occorrenze estranee e limitano le aggiunte salvo omissioni esplicite. La pertinenza delle modifiche correlate resta affidata anche al revisore semantico.

Per i consumi leggere una sola volta ciascun file di tentativo. Un campo assente o null è ignoto, zero è un valore osservato. Il provider allega i contatori disponibili anche agli errori di blocco e troncamento. La verifica offline dei consumi usa errori simulati.

Per generare campioni senza rete, dalla root applicativa:

```powershell
$env:WORLDBENCH_GT_FIXTURES='create'; try { python -B -m worldbench.gt_diagnostic } finally { Remove-Item Env:WORLDBENCH_GT_FIXTURES }
```

lecture30, lecture60 e lecture90 sono serie sintetiche con sei prove numeriche distinte per minuto nominale. L’output indica minuti nominali, parole, caratteri, segmenti e invii base. Verificare i dati del primo, centrale e ultimo esperimento, le unità e le relazioni. Durata indicativa e stima senza retry o correzioni. Prima di autorizzare la preparazione audio valutare separatamente Azure. Su preparazione autorizzata esistente:

```powershell
$env:WORLDBENCH_GT_SEND=$null; $env:WORLDBENCH_GT_PREPARATION='C:\prove\preparazione'; python -B -m worldbench.gt_diagnostic
```

Atteso estimate.json. Solo dopo autorizzazione per il singolo caso e verifica Free Tier:

```powershell
$env:WORLDBENCH_GT_SEND='authorized'; try { python -B -m worldbench.gt_diagnostic } finally { Remove-Item Env:WORLDBENCH_GT_SEND }
```

Procedere in ordine crescente. Controllare copertura e versioni intermedie. Il catalogo globale può superare il budget d’uscita o la finestra di contesto. In caso di arresto conservare i checkpoint e discutere un eventuale consolidamento gerarchico prima di implementarlo.

### Ripresa dopo la prima validazione reale GT

Il PDF testuale è riuscito, incluso il riuso. Il PDF multimodale ha fallito con il vecchio protocollo. Ora il revisore segnala omission in estrazione con targets vuoto, oppure correction con bersagli esistenti. Per omissioni nei comportamenti usare correction sul campo behaviors. Il consolidamento usa gli ID dei membri interessati. Le coordinate PDF nel dialogo locale sono relative da uno. Python converte dopo la revisione e prima della ricomposizione. Le lacune libere riportano segmento originale e convenzione locale. Script invariati. Cache GT algoritmo 4, validazione 2, storico preservato. Ultima suite offline 119/119 WorldBench e 126 successi complessivi con groq mancante.

Per il 2A utilizzare la preparazione di pdf_2a.json con sample_centered.pdf. Riservare la precedente preparazione pdf al 2B. Ripetere sulla preparazione selezionata, senza ripreparare o invocare Azure. Dalla root applicativa, prima la stima locale:

```powershell
$env:WORLDBENCH_GT_SEND=$null; $env:WORLDBENCH_GT_PREPARATION='C:\prove\preparazione_pdf'; python -B -m worldbench.gt_diagnostic
```

Solo dopo autorizzazione esplicita e verifica del piano gratuito e dei materiali:

```powershell
$env:WORLDBENCH_GT_SEND='authorized'; try { python -B -m worldbench.gt_diagnostic } finally { Remove-Item Env:WORLDBENCH_GT_SEND }
```

Controllare A=1 e B=2 a pagina 1, C=A+B e confronto qualitativo delle barre a pagina 2. Non attribuire una scala numerica assente. Controllare le revisioni e il riuso in una replica autorizzata. Esito reale del nuovo prompt ancora aperto.
