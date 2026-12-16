"""Shared OmniVoice loading, prompt caching, generation, and timing.

Used by both the FastAPI service and the command-line pipeline runner so the
measured path is the same path used by the application.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from pathlib import Path

import numpy as np


def load_omnivoice(model_dir: Path, *, device: str = "cuda:0"):
    """Load the production configuration: model fp16, audio tokenizer fp32."""
    import torch
    from omnivoice import OmniVoice
    import omnivoice.models.omnivoice as ovm

    # OmniVoice loads its audio tokenizer independently and drops the
    # use_kernels=False option. Suppress optional kernels on that load too;
    # keep the tokenizer's default fp32 dtype.
    tokenizer_class = ovm.HiggsAudioV2TokenizerModel
    original_from_pretrained = tokenizer_class.from_pretrained

    def tokenizer_from_pretrained(path, *args, **kwargs):
        kwargs.setdefault("use_kernels", False)
        return original_from_pretrained(path, *args, **kwargs)

    tokenizer_class.from_pretrained = staticmethod(tokenizer_from_pretrained)
    try:
        model = OmniVoice.from_pretrained(
            str(model_dir),
            device_map=device,
            dtype=torch.float16,
            attn_implementation="sdpa",
            use_kernels=False,
        )
    finally:
        tokenizer_class.from_pretrained = classmethod(original_from_pretrained.__func__)
    model.eval()
    return model


class VoicePipeline:
    """Reusable inference pipeline bound to one loaded OmniVoice model.

    Only the (expensive) reference voice-clone prompt is cached, as a small
    LRU. Text preparation is deliberately not cached: measured at ~1-10 ms
    against seconds of inference, and caching it meant monkey-patching two
    private OmniVoice methods with fragile tensor-identity keys.
    """

    def __init__(self, model, *, max_prompts: int = 8):
        self.model = model
        self._prompts: OrderedDict[tuple[str, str], object] = OrderedDict()
        self._prompt_lock = threading.Lock()
        self._generation_lock = threading.Lock()
        self._max_prompts = max(1, int(max_prompts))

    @property
    def generation_lock(self) -> threading.Lock:
        """Serializes access to the model (also for diagnostics like the tokenizer test)."""
        return self._generation_lock

    def set_max_prompts(self, max_prompts: int) -> None:
        with self._prompt_lock:
            self._max_prompts = max(1, int(max_prompts))
            while len(self._prompts) > self._max_prompts:
                self._prompts.popitem(last=False)

    def clear_prompt_cache(self) -> None:
        with self._prompt_lock:
            self._prompts.clear()

    def invalidate_voice(self, fingerprint: str) -> None:
        with self._prompt_lock:
            for key in [key for key in self._prompts if key[0] == fingerprint]:
                self._prompts.pop(key, None)

    def get_prompt(self, master_path: Path, ref_text: str, fingerprint: str) -> tuple[object, float, bool]:
        import torch

        cache_key = (fingerprint, ref_text)
        with self._prompt_lock:
            cached = self._prompts.get(cache_key)
            if cached is not None:
                self._prompts.move_to_end(cache_key)
                return cached, 0.0, True

            torch.cuda.synchronize()
            started = time.perf_counter()
            with torch.inference_mode():
                prompt = self.model.create_voice_clone_prompt(
                    ref_audio=str(master_path), ref_text=ref_text or None
                )
            torch.cuda.synchronize()
            elapsed = time.perf_counter() - started
            self._prompts[cache_key] = prompt
            while len(self._prompts) > self._max_prompts:
                self._prompts.popitem(last=False)
            return prompt, elapsed, False

    def generate_line(
        self,
        *,
        text: str,
        master_path: Path,
        ref_text: str,
        fingerprint: str,
        out_path: Path,
        language: str | None,
        num_step: int,
        speed: float,
        sample_rate: int,
    ) -> dict:
        with self._generation_lock:
            return self._generate_line_locked(
                text=text,
                master_path=master_path,
                ref_text=ref_text,
                fingerprint=fingerprint,
                out_path=out_path,
                language=language,
                num_step=num_step,
                speed=speed,
                sample_rate=sample_rate,
            )

    def _generate_line_locked(
        self,
        *,
        text: str,
        master_path: Path,
        ref_text: str,
        fingerprint: str,
        out_path: Path,
        language: str | None,
        num_step: int,
        speed: float,
        sample_rate: int,
    ) -> dict:
        import soundfile as sf
        import torch
        from omnivoice.models.omnivoice import OmniVoiceGenerationConfig

        prompt, reference_prompt_seconds, reference_prompt_cache_hit = self.get_prompt(
            master_path, ref_text, fingerprint
        )
        # Text preparation is not cached (measured ~1-10 ms): report 0 so the
        # prompt_* metrics describe the reference prompt only.
        text_prompt_seconds = 0.0
        text_prompt_cache_hit = True
        decode_seconds = 0.0
        tokenizer = self.model.audio_tokenizer
        original_decode = tokenizer.decode

        def timed_decode(*args, **kwargs):
            nonlocal decode_seconds
            torch.cuda.synchronize()
            started = time.perf_counter()
            result = original_decode(*args, **kwargs)
            torch.cuda.synchronize()
            decode_seconds += time.perf_counter() - started
            return result

        tokenizer.decode = timed_decode
        torch.cuda.synchronize()
        started = time.perf_counter()
        try:
            with torch.inference_mode():
                audios = self.model.generate(
                    text=text,
                    language=language or None,
                    voice_clone_prompt=prompt,
                    speed=speed,
                    generation_config=OmniVoiceGenerationConfig(
                        num_step=max(4, int(num_step))
                    ),
                )
            torch.cuda.synchronize()
        finally:
            tokenizer.decode = original_decode
        total_generation_seconds = time.perf_counter() - started

        if not audios:
            raise RuntimeError("il modello non ha prodotto audio")
        samples = np.asarray(audios[0], dtype=np.float32).reshape(-1)
        if samples.size == 0:
            raise RuntimeError("il modello ha prodotto un audio vuoto")
        if not np.isfinite(samples).all():
            raise RuntimeError("il modello ha prodotto campioni NaN o infiniti")

        out_path.parent.mkdir(parents=True, exist_ok=True)
        write_started = time.perf_counter()
        sf.write(str(out_path), samples, sample_rate, subtype="PCM_16")
        write_seconds = time.perf_counter() - write_started
        duration = len(samples) / sample_rate
        prompt_seconds = reference_prompt_seconds + text_prompt_seconds
        return {
            "duration": duration,
            "prompt_seconds": prompt_seconds,
            "reference_prompt_seconds": reference_prompt_seconds,
            "reference_prompt_cache_hit": reference_prompt_cache_hit,
            "text_prompt_seconds": text_prompt_seconds,
            "text_prompt_cache_hit": text_prompt_cache_hit,
            "prompt_cache_hit": reference_prompt_cache_hit and text_prompt_cache_hit,
            "decode_seconds": decode_seconds,
            "infer_seconds": max(
                0.0, total_generation_seconds - decode_seconds - text_prompt_seconds
            ),
            "generation_seconds": total_generation_seconds,
            "write_seconds": write_seconds,
            "audio_samples": int(samples.size),
            "audio_rms": float(np.sqrt(np.mean(samples ** 2))),
            "audio_peak": float(np.max(np.abs(samples))),
        }
