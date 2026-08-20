export function formatClock(totalSeconds: number) {
  const safeSeconds = Number.isFinite(totalSeconds) ? Math.max(0, Math.floor(totalSeconds)) : 0;
  const minutes = Math.floor(safeSeconds / 60);
  const seconds = safeSeconds % 60;
  return `${minutes}:${seconds < 10 ? `0${seconds}` : seconds}`;
}

export function elapsedSeconds(startedAt: string, now: number) {
  const started = Date.parse(startedAt);
  if (!Number.isFinite(started) || !Number.isFinite(now)) return null;
  return Math.max(0, Math.floor((now - started) / 1000));
}

export function formatMessageTime(createdAt: string, locale: string) {
  const timestamp = Date.parse(createdAt);
  if (!Number.isFinite(timestamp)) return "--:--";
  const date = new Date(timestamp);
  try {
    return date.toLocaleTimeString(locale);
  } catch {
    const hours = date.getHours();
    const minutes = date.getMinutes();
    const seconds = date.getSeconds();
    const twoDigits = (value: number) => value < 10 ? `0${value}` : String(value);
    return `${twoDigits(hours)}:${twoDigits(minutes)}:${twoDigits(seconds)}`;
  }
}
