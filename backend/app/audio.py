"""Operazioni audio: conversione, master delle voci, merge e export MP3.

Il modello lavora a 24 kHz mono: qui tutto resta a 24 kHz mono.
Solo l'export finale viene ricampionato a 44.1 kHz per l'MP3 a 192 kbps
(MPEG-1: a 24 kHz il massimo sarebbe 160 kbps).
"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

from . import config


class AudioError(RuntimeError):
    pass


def _part_path(dst: Path) -> Path:
    """Percorso temporaneo per scritture atomiche: il file finale compare
    solo a scrittura completata (un crash lascia al più un .part da spazzare)."""
    return dst.with_name(f"{dst.stem}.part{dst.suffix}")


def _run(args: list[str]) -> None:
    proc = subprocess.run(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode != 0:
        tail = proc.stderr.decode("utf-8", "replace").strip().splitlines()[-6:]
        raise AudioError("ffmpeg: " + " | ".join(tail))


def probe_duration(path: Path) -> float:
    """Durata via ffprobe. Solleva AudioError se il file non è leggibile:
    i chiamanti devono distinguere errore da durata 0 (es. validazione upload)."""
    proc = subprocess.run(
        [
            config.ffprobe_bin(),
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=nw=1:nk=1",
            str(path),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode != 0:
        tail = proc.stderr.decode("utf-8", "replace").strip().splitlines()[-3:]
        raise AudioError(f"ffprobe: {' | '.join(tail) or path}")
    try:
        return max(0.0, float(proc.stdout.decode().strip()))
    except Exception as exc:
        raise AudioError(f"durata non leggibile: {path.name}") from exc


def wave_duration(path: Path) -> float:
    """Durata di un WAV interno letta in-process (niente subprocess ffprobe)."""
    info = sf.info(str(path))
    return info.frames / info.samplerate if info.samplerate else 0.0


def to_24k_mono_wav(src: Path, dst: Path, normalize: bool = False) -> float:
    """Converte un file qualsiasi in WAV 24 kHz mono PCM16."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    args = [config.ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(src)]
    if normalize:
        args += ["-af", "loudnorm=I=-16:TP=-1.5:LRA=11"]
    tmp = _part_path(dst)
    args += [
        "-ac",
        "1",
        "-ar",
        str(config.SAMPLE_RATE),
        "-c:a",
        "pcm_s16le",
        str(tmp),
    ]
    try:
        _run(args)
        tmp.replace(dst)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return wave_duration(dst)


def concat_wavs(parts: list[Path], dst: Path) -> float:
    """Concatena WAV con gli stessi parametri (24 kHz mono PCM16)."""
    if not parts:
        raise AudioError("nessun segmento da concatenare")
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = _part_path(dst)
    try:
        if len(parts) == 1:
            _run([config.ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(parts[0]), "-c", "copy", str(tmp)])
            tmp.replace(dst)
            return wave_duration(dst)

        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as handle:
            for part in parts:
                escaped = str(part).replace("'", "'\\''")
                handle.write(f"file '{escaped}'\n")
            list_path = Path(handle.name)
        try:
            _run(
                [
                    config.ffmpeg_bin(),
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    str(list_path),
                    "-ac",
                    "1",
                    "-ar",
                    str(config.SAMPLE_RATE),
                    "-c:a",
                    "pcm_s16le",
                    str(tmp),
                ]
            )
        finally:
            list_path.unlink(missing_ok=True)
        tmp.replace(dst)
        return wave_duration(dst)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def read_mono(path: Path) -> np.ndarray:
    data, sample_rate = sf.read(str(path), dtype="float32", always_2d=True)
    mono = data.mean(axis=1) if data.shape[1] > 1 else data[:, 0]
    if sample_rate != config.SAMPLE_RATE:
        raise AudioError(f"campionamento inatteso {sample_rate} per {path.name}")
    return mono


def merge_with_gap(paths: list[Path], gap_ms: int, dst: Path) -> float:
    """Unisce le righe valide a 24 kHz con una pausa tra loro, in streaming:
    una riga alla volta in RAM, scrittura incrementale su disco."""
    if not paths:
        raise AudioError("nessuna riga valida da esportare")
    dst.parent.mkdir(parents=True, exist_ok=True)
    gap = np.zeros(int(config.SAMPLE_RATE * max(0, gap_ms) / 1000), dtype=np.float32)
    total_frames = 0
    tmp = _part_path(dst)
    try:
        with sf.SoundFile(str(tmp), mode="w", samplerate=config.SAMPLE_RATE, channels=1, subtype="PCM_16") as out:
            for index, path in enumerate(paths):
                if index and gap.size:
                    out.write(gap)
                    total_frames += gap.size
                chunk = read_mono(path)
                out.write(chunk)
                total_frames += len(chunk)
        tmp.replace(dst)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return total_frames / config.SAMPLE_RATE


def encode_mp3(src_wav: Path, dst_mp3: Path) -> float:
    """Ricampiona a 44.1 kHz ed esporta MP3 192 kbps mono."""
    dst_mp3.parent.mkdir(parents=True, exist_ok=True)
    tmp = _part_path(dst_mp3)
    try:
        _run(
            [
                config.ffmpeg_bin(),
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(src_wav),
                "-ar",
                str(config.EXPORT_SAMPLE_RATE),
                "-ac",
                "1",
                "-c:a",
                "libmp3lame",
                "-b:a",
                config.EXPORT_BITRATE,
                str(tmp),
            ]
        )
        tmp.replace(dst_mp3)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return probe_duration(dst_mp3)


def safe_filename(name: str, fallback: str = "audio") -> str:
    cleaned = "".join(ch for ch in name if ch.isalnum() or ch in " ._-").strip()
    return cleaned or fallback
