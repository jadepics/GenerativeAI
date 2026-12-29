# Laboratorio privato: gruppi sparsi, revisione e copertura

Prototipo separato, non importato da WorldBench. Nessun aggiornamento del formato condiviso.
Dalla root applicativa con requisiti già presenti, disattivare sempre WB_GROUP_SEND.
Il modulo genera le fixture solo in una directory temporanea tramite la diagnostica corrente.
Non invia dati in modalità offline. Il Test 3 legge il record storico delle 183 occorrenze
nella directory locale originale, necessario anche per l'avvio sugli altri campioni.
Non usare risultati o oracoli come allegati. Non eseguire contemporaneamente alla pipeline reale.

```powershell
$env:WB_GROUP_SEND=$null; $env:WB_GROUP_CASE=$null; python -B -m experiments.groups
python -B -m unittest experiments.test_groups
```

Ogni finestra contiene fino a 24 ID locali e 24 vicini globali. I termini comuni a
più di 64 ID non contribuiscono. Punteggio per somma di frequenze inverse comuni,
spareggio per ID. Nessuna separazione fra fonti. La revisione ripete l'esame del
gruppo completo con la proposta e può integrarla o respingerla. Omissioni residue
rimangono ignote. Le decisioni discordanti tra finestre diventano incerte. La
partizione usa solo legami equivalenti diretti completi tra tutti i membri. Il catalogo
privato è separato dagli ID consolidati. Una relazione errata ma coerente può passare.
Nessuna capacità di riconoscimento semantico dimostrata.

La simulazione applica la ricerca e i gruppi di produzione come confronto. Il finto
modello restituisce i riferimenti attesi visibili, senza correzioni o troncamenti.
Per lecture90 una riga per prova e per dense90 sei misure per circuito, con le
sovrapposizioni di script_blocks. Sono proxy. Test 3 usa i dati estratti e le tre
righe ripetute 49, 98 e 147. cross è il campione a tre fonti rigenerato in memoria:
24 soggetti con due valori concordi e un terzo incompatibile, metà parafrasati.
Non confonderlo con il JSON PDF breve. Il riferimento non è inviato a Gemini.
Output: caso, occorrenze, attesi, coppie correnti, metriche attuali, confronti
distinti esposti nei gruppi, metriche sperimentali, singoletti. Le metriche indicano
chiamate, input, output e coppie attese visibili. Input stimato sui caratteri
dei prompt in proporzione ai quattro tentativi riusciti del Test 3, output su
tre caratteri per token. Costi di schema, possibili revisioni extra e retry esclusi.
Nessun preventivo vincolante.

| Caso | Chiamate precedenti → gruppi | Coppie visibili nei gruppi | Equivalenze esposte | Conflitti esposti |
|---|---|---:|---|---|
| test3 | 72 → 16 | 7533 | 3/3 | nessuno atteso |
| cross | 24 → 6 | 2123 | 24/24 | 29/48 |
| lecture90 | 162 → 46 | 24361 | 11/11 | nessuno atteso |
| dense90 | 1938 → 276 | 116632 | 72/72 | nessuno atteso |

Il limite teorico di esposizione è 1128 coppie per finestra piena, non una
classificazione esplicita di ciascuna. La ricerca costa al più la somma dei quadrati
delle liste ammesse, con frequenza limitata. Il confronto esaustivo di tutti i
gruppi non è previsto. Rischi: richiami ignorati per lessico molto ripetuto,
assenza di riferimenti fra finestre e risposte troppo lunghe quando molte relazioni
sono vere. Il prototipo non suddivide automaticamente le risposte troncate.
Con 3240 concetti autonomi anche solo i punteggi a gruppi di 32 richiederebbero
204 invii prima di correzioni. Il limite locale resta 40. Prototipo non idoneo
all'integrazione.

### Solo dopo autorizzazione esplicita separata

Verificare il piano gratuito, le quote e l'autorizzazione per tutti i testi e nomi.
Non procedere con quote insufficienti. Avviare un solo caso e un solo processo.
Il monitor sperimentale usa un'istantanea cumulativa privata dei registri esistenti,
senza prenotare nel registro corrente. Le richieste del laboratorio non saranno
visibili nel registro di produzione: riconciliarle manualmente prima di ogni successiva
attività reale. Nessun automatismo per trasferire consumi o autorizzazioni.
Le prove iniziali devono restare sintetiche. Nomi ammessi: test3, cross, lecture90, dense90.
Le due lezioni lunghe eccedono già il limite locale per un'esecuzione a freddo.

```powershell
$env:WB_GROUP_CASE='test3'; $env:WB_GROUP_SEND='authorized'; try { python -B -m experiments.groups } finally { Remove-Item Env:WB_GROUP_SEND, Env:WB_GROUP_CASE }
```

Controllare experimental_groups/runs sotto la root dati privata. Confrontare
comparison.json, usage.json e complete.json. Su errore leggere failed.json e
preservare il lavoro privato. Ripetendo lo stesso caso la Session cerca richieste
identiche già validate nel laboratorio. Il percorso remoto non è collaudato.
