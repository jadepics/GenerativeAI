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

In `handoff.json` trovi il manifest in `aippunti.manifest_path` e la richiesta
in `request_path`. Usa quei due file dello stesso run. Per il riferimento
STT puoi passare `--ground-truth PERCORSO/complete.json` se l'export preliminare
è abbinato al run e contiene un solo script. Se hai il testo di riferimento
già estratto, usa `--reference PERCORSO/reference_transcript.txt`.

Per un audio segmentato leggiamo la `raw_transcription` riunita da AIppunti.
Prima di valutare singoli segmenti, più audio o più trascrizioni candidate
serve un abbinamento esplicito tra fonti e artefatti. La vista segmentata di
WorldBench resta da collaudare con il runner.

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
i campi. Con la rubrica v2 il nuovo esempio coincide. Il test sugli appunti di
un run reale abbinato a WorldBench resta aperto.

## I file principali

- `valuta_run.py` raccoglie i risultati e scrive il report.
- `metrics/` contiene i controlli su trascrizione, PDF ed eventi.
- `worldbench_input.py` legge il riferimento dalla Ground Truth.
- `judge/` contiene la rubrica, il pilot e il confronto con le annotazioni.
- `tests/fixtures/` raccoglie i file sintetici usati nelle prove.
