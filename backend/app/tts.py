"""Motore TTS: carica OmniVoice dai pesi locali e genera una riga alla volta."""

from __future__ import annotations

import threading
from pathlib import Path

import numpy as np

from . import config, db, voice_pipeline

_model = None
_model_lock = threading.Lock()
_model_error: str | None = None
_model_loading = False
_pipeline: voice_pipeline.VoicePipeline | None = None
_device = "cuda:0"

PROMPT_CACHE_SETTING = "prompt_cache_size"
PROMPT_CACHE_DEFAULT = 8
PROMPT_CACHE_MIN = 1
PROMPT_CACHE_MAX = 32
_prompt_cache_size: int | None = None


def _clamp_prompt_cache(value) -> int:
    try:
        size = int(value)
    except (TypeError, ValueError):
        return PROMPT_CACHE_DEFAULT
    return max(PROMPT_CACHE_MIN, min(PROMPT_CACHE_MAX, size))


def prompt_cache_size() -> int:
    """Dimensione cache prompt di riferimento (persistita, default 8)."""
    global _prompt_cache_size
    if _prompt_cache_size is None:
        try:
            _prompt_cache_size = _clamp_prompt_cache(db.get_setting(PROMPT_CACHE_SETTING))
        except Exception:  # noqa: BLE001 - DB non ancora inizializzato: vale il default
            _prompt_cache_size = PROMPT_CACHE_DEFAULT
    return _prompt_cache_size


def set_prompt_cache_size(value: int) -> int:
    global _prompt_cache_size
    _prompt_cache_size = _clamp_prompt_cache(value)
    try:
        db.set_setting(PROMPT_CACHE_SETTING, str(_prompt_cache_size))
    except Exception:  # noqa: BLE001 - resta applicato in memoria per la sessione
        pass
    if _pipeline is not None:
        _pipeline.set_max_prompts(_prompt_cache_size)
    return _prompt_cache_size

def gpu_info() -> dict | None:
    """Memoria GPU del processo, in GB. Lettura dal driver: costo trascurabile."""
    try:
        import torch

        if not torch.cuda.is_available():
            return None
        free, total = torch.cuda.mem_get_info()
        return {
            "allocated_gb": round(torch.cuda.memory_allocated() / 1e9, 2),
            "reserved_gb": round(torch.cuda.memory_reserved() / 1e9, 2),
            "free_gb": round(free / 1e9, 2),
            "total_gb": round(total / 1e9, 2),
        }
    except Exception:  # noqa: BLE001
        return None


def engine_status() -> dict:
    return {
        "loaded": _model is not None,
        "loading": _model_loading,
        "error": _model_error,
        "device": _device,
        "dtype": "float16",
        "tokenizer_dtype": "float32",
        "model_present": (config.MODEL_DIR / "model.safetensors").exists(),
    }


def load_model() -> object:
    """Carica il modello (una volta sola) in float16 su GPU."""
    global _model, _model_error, _model_loading, _pipeline
    if _model is not None:
        return _model
    with _model_lock:
        if _model is not None:
            return _model

        if not (config.MODEL_DIR / "model.safetensors").exists():
            raise RuntimeError(
                f"Pesi non trovati in {config.MODEL_DIR}. Esegui scripts/download_model.py."
            )

        import torch

        if not torch.cuda.is_available():
            raise RuntimeError("CUDA non disponibile: il modello richiede una GPU NVIDIA.")

        _model_loading = True
        _model_error = None
        try:
            model = voice_pipeline.load_omnivoice(config.MODEL_DIR, device=_device)
        except Exception as exc:  # noqa: BLE001
            _model_error = f"{exc.__class__.__name__}: {exc}"
            raise
        finally:
            _model_loading = False
        _model = model
        _pipeline = voice_pipeline.VoicePipeline(model, max_prompts=prompt_cache_size())
        _model_error = None
        return _model


def load_in_background() -> None:
    def run() -> None:
        try:
            load_model()
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=run, name="model-loader", daemon=True).start()


def invalidate_voice(fingerprint: str) -> None:
    if _pipeline is not None:
        _pipeline.invalidate_voice(fingerprint)


def clear_prompts() -> None:
    if _pipeline is not None:
        _pipeline.clear_prompt_cache()


def generate_line(
    *,
    text: str,
    master_path: Path,
    ref_text: str,
    fingerprint: str,
    out_path: Path,
    language: str | None,
    num_step: int,
    speed: float,
) -> dict:
    """Delega al percorso di inferenza condiviso con il tester CLI."""
    load_model()
    assert _pipeline is not None
    result = _pipeline.generate_line(
        text=text,
        master_path=master_path,
        ref_text=ref_text,
        fingerprint=fingerprint,
        out_path=out_path,
        language=language,
        num_step=num_step,
        speed=speed,
        sample_rate=config.SAMPLE_RATE,
    )
    return result


def test_tokenizer(master_path: Path, out_path: Path) -> dict:
    """Giro encode→decode del tokenizer audio sul master: misura qualità e tempo."""
    import soundfile as sf
    import torch

    model = load_model()
    tokenizer = model.audio_tokenizer

    data, rate = sf.read(str(master_path), dtype="float32", always_2d=False)
    if data.ndim > 1:
        data = data.mean(axis=1)
    if rate != model.sampling_rate:
        # Master atteso già a 24 kHz: ricampionamento lineare solo diagnostico,
        # evita la dipendenza diretta da torchaudio.
        target_len = int(round(len(data) * model.sampling_rate / rate))
        data = np.interp(
            np.linspace(0.0, 1.0, target_len, endpoint=False),
            np.linspace(0.0, 1.0, len(data), endpoint=False),
            data,
        ).astype(np.float32)

    device = tokenizer.device
    tensor = torch.from_numpy(data.astype(np.float32)).to(device).view(1, 1, -1)

    assert _pipeline is not None
    # Stesso lock della generazione: mai inferenza concorrente sulla GPU e
    # mai encode/decode mentre tokenizer.decode è monkey-patchato.
    with _pipeline.generation_lock:
        torch.cuda.synchronize()
        started = torch.cuda.Event(enable_timing=True)
        finished = torch.cuda.Event(enable_timing=True)
        started.record()
        with torch.inference_mode():
            codes = tokenizer.encode(tensor).audio_codes
            decoded = tokenizer.decode(codes).audio_values
        finished.record()
        torch.cuda.synchronize()
        elapsed = started.elapsed_time(finished) / 1000

    audio = decoded.detach().float().cpu().numpy().reshape(-1)
    original = data.reshape(-1)
    length = min(len(audio), len(original))
    a, b = audio[:length], original[:length]
    correlation = float(np.corrcoef(a, b)[0, 1]) if length > 1 else 0.0
    nan = int(np.isnan(audio).sum())
    peak = float(np.abs(audio).max()) if audio.size else 0.0

    out_path.parent.mkdir(parents=True, exist_ok=True)
    safe_audio = np.nan_to_num(audio, nan=0.0, posinf=0.0, neginf=0.0)
    sf.write(str(out_path), safe_audio, model.sampling_rate, subtype="PCM_16")

    dtype = str(next(tokenizer.parameters()).dtype).replace("torch.", "")
    return {
        "tokenizer_dtype": dtype,
        "seconds": round(elapsed, 3),
        "audio_seconds": round(len(audio) / model.sampling_rate, 2),
        "source_seconds": round(len(original) / model.sampling_rate, 2),
        "rms": round(float(np.sqrt(np.mean(a**2))) if a.size else 0.0, 4),
        "peak": round(peak, 4),
        "correlation": round(correlation, 4),
        "nan_samples": nan,
        "clip_ratio": round(float(np.mean(np.abs(a) > 0.999)), 4) if a.size else 0.0,
        "file": str(out_path.relative_to(config.ROOT)),
        "vram": gpu_info(),
    }
