import { ReactNode, useEffect, useState } from "react";
import { api } from "./api";
import { TimeZoneContext } from "./timeZoneContext";

export function TimeZoneProvider({ children }: { children: ReactNode }) {
  const [timeZone, setTimeZone] = useState("UTC");
  useEffect(() => {
    let active = true;
    let timer: number | undefined;
    let attempt = 0;
    const load = () => {
      api<{ timezone?: string }>("/api/settings/general")
        .then((settings) => {
          if (active) setTimeZone(settings.timezone || "UTC");
        })
        .catch(() => {
          if (!active) return;
          attempt += 1;
          timer = window.setTimeout(load, Math.min(60_000, 2_000 * 2 ** attempt));
        });
    };
    load();
    return () => {
      active = false;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, []);
  return (
    <TimeZoneContext.Provider value={{ timeZone, setTimeZone }}>
      {children}
    </TimeZoneContext.Provider>
  );
}
