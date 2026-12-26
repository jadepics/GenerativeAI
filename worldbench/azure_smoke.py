"""Prova Azure esplicita e breve; invocare soltanto con una risorsa Free F0."""

from .audio_cache import AudioCache
from .config import load_settings
from .tts import AzureSpeechTTS


def main() -> None:
    settings = load_settings()
    provider = AzureSpeechTTS(settings.azure_key)
    provider.check_ready()
    cache = AudioCache(settings.data_root / "audio_cache", provider, settings.monthly_limit)
    text = "Questa è una breve prova della sintesi vocale di WorldBench."
    estimate = cache.estimate(text, settings.speech, force_regenerate=True)
    print(f"Caratteri da inviare: {estimate.characters}; unità locali conservative: {estimate.conservative_units}")
    audio = cache.synthesize(text, settings.speech, force_regenerate=True)
    print(f"WAV generato: {audio.path}")


if __name__ == "__main__":
    main()
