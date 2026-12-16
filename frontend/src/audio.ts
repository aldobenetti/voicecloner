let current: HTMLAudioElement | null = null;

export function playUrl(url: string): void {
  if (current) {
    current.pause();
    current = null;
  }
  const audio = new Audio(`${url}${url.includes("?") ? "&" : "?"}t=${Date.now()}`);
  current = audio;
  void audio.play().catch(() => {
    /* il browser può bloccare la riproduzione: l'utente riprova */
  });
}

export function formatDuration(seconds: number | null | undefined): string {
  if (!seconds || seconds <= 0) return "—";
  const total = Math.round(seconds);
  const minutes = Math.floor(total / 60);
  const rest = total % 60;
  return `${minutes}:${String(rest).padStart(2, "0")}`;
}
