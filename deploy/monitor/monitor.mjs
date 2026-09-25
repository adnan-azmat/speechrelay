// The free external monitor's logic (#41), kept free of Worker APIs so
// `node --test deploy/monitor/monitor.test.mjs` can run it. worker.mjs is the runtime glue.

export const CHECKS = [
  // 503 whenever the database is behind the migration journal (#199).
  { name: "control", url: "https://app.speechrelay.online/api/health" },
  // Outside a fleet window the tunnel has no connector and Cloudflare
  // answers 530; that is the normal closed state, not an outage.
  {
    name: "api",
    url: "https://api.speechrelay.online/ready",
    closedStatus: 530,
  },
];

// "ok" and "closed" are healthy; anything else (a 5xx, a 404, a timeout,
// which arrives here as status 0) is "down".
export function classify(check, status) {
  if (status === 200) return "ok";
  if (check.closedStatus !== undefined && status === check.closedStatus)
    return "closed";
  return "down";
}

// Mail only when a check crosses between healthy and down, so an outage
// sends one alert and one recovery, not one message per cron run. A check
// with no previous state (first run) mails only if it starts down.
export function transitions(previous, current) {
  const healthy = (state) => state !== "down";
  return Object.entries(current)
    .filter(([name, now]) => {
      const before = previous[name]?.state;
      return before === undefined
        ? now.state === "down"
        : healthy(before) !== healthy(now.state);
    })
    .map(([name, now]) => ({ name, ...now }));
}

export function composeMail(changes, { from, to, at }) {
  const down = changes.filter((c) => c.state === "down");
  const subject = down.length
    ? `SpeechRelay monitor: ${down.map((c) => c.name).join(", ")} down`
    : `SpeechRelay monitor: ${changes.map((c) => c.name).join(", ")} recovered`;
  const lines = changes.map(
    (c) => `${c.name}: ${c.state} (HTTP ${c.status || "no answer"}) ${c.url}`,
  );
  const body = [
    `Checked at ${at}.`,
    "",
    ...lines,
    "",
    "Sent once per change by the Cloudflare Worker speechrelay-monitor",
    "(dicon_serve deploy/monitor). A closed fleet window (api 530) is normal.",
  ].join("\r\n");
  const raw = [
    `From: SpeechRelay monitor <${from}>`,
    `To: ${to}`,
    `Subject: ${subject}`,
    `Date: ${new Date(at).toUTCString()}`,
    `Message-ID: <${Date.parse(at)}.${Math.random().toString(36).slice(2)}@${from.split("@")[1]}>`,
    "MIME-Version: 1.0",
    "Content-Type: text/plain; charset=utf-8",
    "",
    body,
    "",
  ].join("\r\n");
  return { subject, raw };
}
