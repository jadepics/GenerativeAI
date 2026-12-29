from collections.abc import Sequence


def _normalize(text: str) -> str:
    # La punteggiatura rimane nel confronto.
    lower = text.lower()
    return " ".join(lower.split())


def _error_rate(reference: Sequence[str], hypothesis: Sequence[str]) -> float:
    if not reference:
        raise ValueError("Il testo di riferimento non può essere vuoto.")
    # Se il prefisso di riferimento è vuoto, ogni unità dell'ipotesi è un inserimento.
    previous_row = list(range(len(hypothesis) + 1))
    for row_index, reference_unit in enumerate(reference, start=1):
        current_row = [row_index]
        for column_index, hypothesis_unit in enumerate(hypothesis, start=1):
            deletion = previous_row[column_index] + 1
            insertion = current_row[column_index - 1] + 1
            substitution = previous_row[column_index - 1] + (
                reference_unit != hypothesis_unit
            )
            current_row.append(min(deletion, insertion, substitution))
        previous_row = current_row

    return previous_row[-1] / len(reference)

def wer(reference: str, hypothesis: str) -> float:
    """Errori per parola del riferimento."""
    return _error_rate(_normalize(reference).split(), _normalize(hypothesis).split())


def cer(reference: str, hypothesis: str) -> float:
    """Errori per carattere del riferimento, spazi compresi."""
    return _error_rate(_normalize(reference), _normalize(hypothesis))
