# Evaluator

Parti dal `run.json` scritto da AIppunti. L'Evaluator legge i file della run,
calcola le metriche disponibili e salva `evaluation.json`. Puoi rifare i
controlli su un run salvato anche senza quota Groq.

## Una prova da terminale

Esegui i comandi dalla root del repository. Se manca il `.venv`, crealo con
`py -3 run_aippunti.py --setup`. Il setup installa anche `pypdf`.

```powershell
$python = '.\.venv\Scripts\python.exe'
& $python -B -m unittest discover -s evaluator/tests -v
New-Item -ItemType Directory -Force evaluator/results | Out-Null
& $python -B -m evaluator --run evaluator/tests/fixtures/stt_demo/run/run.json --reference evaluator/tests/fixtures/stt_demo/reference.txt --output evaluator/results/evaluation-demo.json
```

Su macOS e Linux usa `python3` per il setup e `./.venv/bin/python` per
l'Evaluator. Scegli un nome nuovo per ogni report. Git ignora `evaluator/results/`.

## Il PDF dimostrativo di AIppunti

Avvia `py -3 run_aippunti.py` con la configurazione concordata dal gruppo.
Copia il percorso del manifest stampato da AIppunti e passa anche il file
di richiesta originale.

```powershell
& $python -B -m evaluator --run 'aippunti/results/run_ID/run.json' --request aippunti/richiesta.json --output evaluator/results/evaluation-pdf.json
```

Con solo PDF, WER e CER risultano `not_applicable`. Il report dice se il PDF
finale esiste, si apre e contiene testo estraibile. Se ci sono le note, confronta
i due testi dopo la normalizzazione. Nel riepilogo degli eventi trovi chiamate,
durate e retry. Puoi risalire al log per controllare quale modello è stato usato.

## Un run preparato da WorldBench

Passa `handoff.json` prodotto da `worldbench.run_scenario` e il
`complete.json` della Ground Truth, con il file `sha256` accanto. Il
comando legge dall'handoff lo scenario, la richiesta, la preparazione e
il manifest di AIppunti. Verifica che l'export appartenga alla stessa
preparazione e che l'ID e lo stato della run coincidano.

```powershell
& $python -B -m evaluator --handoff 'PERCORSO/handoff.json' --ground-truth 'PERCORSO/complete.json' --output 'evaluator/results/evaluation-worldbench.json'
```

Per una run parziale, `source_coverage` mostra gli ID delle fonti
richieste, usate e rimaste fuori. Per un run fallito la valutazione
riusa gli artefatti intermedi disponibili. Se al manifest manca la
mappa delle fonti usate, il controllo risulta indisponibile.

Il riferimento per WER e CER viene da `value.transcript`. Il Judge
legge `value.concepts` nel `complete.json` e si può attivare con
`--judge` oppure `--judge-response`. In entrambi i casi
`--handoff` fornisce già il manifest della preparazione. Per
esaminare soltanto la run puoi passare l'handoff anche senza l'export.

Con `--run` puoi ancora indicare a mano il manifest e la richiesta.
Usa `--reference` per un riferimento TXT oppure `--ground-truth`
per un export WorldBench. Per un audio segmentato leggiamo la
`raw_transcription` riunita da AIppunti. Il calcolo STT su più
registrazioni richiede un abbinamento esplicito tra trascrizioni e
riferimenti.

## Judge e completezza su un run WorldBench

Aggiungi `--judge-response` per rivalidare una risposta già salvata. Gli appunti
devono appartenere al run e le fonti della risposta devono coincidere con
quelle dell'export. Con audio serve anche `--judge-preparation`, che punta al
manifest privato della preparazione (campo `preparation_manifest` nel
`handoff.json`). L'Evaluator controlla lo script e associa l'audio originale
tramite gli hash registrati da WorldBench e da AIppunti. Per le slide verifica
gli hash e legge il testo estraibile del PDF.

```powershell
$runJudgeArgs = @(
    '--run', 'PERCORSO/run.json',
    '--request', 'PERCORSO/richiesta.json',
    '--ground-truth', 'PERCORSO/complete.json',
    '--judge-preparation', 'PREPARAZIONE/private/complete.json'
)
& $python -B -m evaluator @runJudgeArgs --judge-response 'PERCORSO/risposta.json' --output 'evaluator/results/evaluation-replay.json'
& $python -B -m evaluator @runJudgeArgs --judge --output 'evaluator/results/evaluation-live.json'
```

`--judge` usa `aippunti/.env` o il file selezionato con `--judge-env-file`.
I casi brevi usano una richiesta. Sui casi più lunghi, l'Evaluator divide
i concetti in gruppi e controlla ciascun gruppo sugli appunti. Se gli appunti
richiedono più finestre, il Judge considera un concetto coperto quando lo
riconosce in almeno una finestra. Gli incerti prevalgono sui mancanti. Una
risposta con ID mancanti, inaspettati o duplicati lascia i punteggi indisponibili.

Il controllo di fedeltà confronta gli appunti con tutte le fonti e verifica
le coppie di conflitto indicate dal catalogo. Le fonti sono lo script di
riferimento e il testo estratto dai PDF. Se questo confronto non entra nei
limiti della richiesta o fallisce, il Judge segnala `partial` e conserva i
punteggi di copertura validi. I campi di fedeltà sono `null` in quel caso.
`--judge-max-calls` imposta il limite per una valutazione online (12 di
default). Il report registra le risposte dei gruppi e può essere passato
a `--judge-response` per ripetere i controlli offline.

`completeness_simple` divide il numero di ID coperti per il totale.
`completeness_weighted` divide il peso dei coperti per quello di tutti gli
ID, usando l'importanza 1–5 del catalogo. I concetti incerti restano nel
denominatore e hanno un conteggio a parte. Se la risposta supera la
validazione ma la stessa coppia è giudicata incompatibile e compatibile
in due campi, il Judge è \`partial\`. Le metriche di completezza sono
calcolate e \`judge.conflict_validation\` riporta le coppie incoerenti.
Una risposta invalida lascia i punteggi indisponibili. Il report
conserva WER, CER, controlli PDF e log.

## Rileggere la risposta del Judge

Questo esempio usa appunti sintetici e una risposta già salvata. Il codice
controlla che la risposta appartenga a quegli appunti e a quelle fonti, poi
ricalcola il confronto con l'annotazione e salva la sezione `judge`.

```powershell
$judgeArgs = @(
    '--run', 'evaluator/tests/fixtures/judge_saved_demo/run.json',
    '--output', 'evaluator/results/evaluation-judge.json',
    '--judge-pilot', 'evaluator/tests/fixtures/judge_saved_demo/pilot.json',
    '--judge-fixture', 'evaluator/tests/fixtures/judge_holdout_v2.json',
    '--judge-case', 'holdout_falso_conflitto_pressione',
    '--judge-sample', 'misure_corrette_con_conclusione_errata'
)
& $python -B -m evaluator @judgeArgs
```

Per una nuova prova online su dati sintetici, usa `python -m evaluator.judge.pilot`
con `--fixture`, `--env-file` e `--output`. Con `--single` parte una
sola chiamata, per un caso con una sola variante. Le risposte attese restano
locali. Nel primo pilot 5 varianti su 6 coincidono con le annotazioni in tutti
i campi. Con la rubrica v2 il nuovo esempio coincide. Il collaudo con un export effettivo WorldBench abbinato al run resta aperto.

## I file principali

- `valuta_run.py` raccoglie i risultati e scrive il report.
- `metrics/` contiene i controlli su trascrizione, PDF ed eventi.
- `worldbench_input.py` legge il riferimento dalla Ground Truth.
- `judge/` contiene la rubrica, il pilot e il confronto con le annotazioni.
- `tests/fixtures/` raccoglie i file sintetici usati nelle prove.
