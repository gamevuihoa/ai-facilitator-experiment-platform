import { useEffect, useState } from "react";
import { useT } from "./i18n";
import { elapsedSeconds, formatClock } from "./time";
import type { RoomStatus } from "./types";

interface CountdownProps {
  startedAt: string | null | undefined;
  durationSeconds: number;
  status: RoomStatus;
}

export default function Countdown({ startedAt, durationSeconds, status }: CountdownProps) {
  const [now, setNow] = useState(() => Date.now());
  const t = useT();

  useEffect(() => {
    const interval = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(interval);
  }, []);

  if (status !== "active" || !startedAt) return null;
  const elapsed = elapsedSeconds(startedAt, now);
  if (elapsed === null) return <p className="timer">{t("time_remaining", { time: "--:--" })}</p>;
  const remaining = Math.max(durationSeconds - elapsed, 0);
  const overtime = Math.max(elapsed - durationSeconds, 0);
  const tone = remaining === 0 ? "expired" : remaining <= 300 ? "warning" : "";
  return (
    <p className={`timer ${tone}`}>
      {remaining === 0
        ? `${t("time_up")} (+${formatClock(overtime)})`
        : t("time_remaining", { time: formatClock(remaining) })}
    </p>
  );
}
