// Cloudflare Worker entry point for the free monitor (#41). It has no fetch
// handler and no route: it runs only on its cron trigger, so it adds nothing
// reachable from the internet.
import { DurableObject } from "cloudflare:workers";
import { EmailMessage } from "cloudflare:email";
import { CHECKS, classify, composeMail, transitions } from "./monitor.mjs";

async function probe(url) {
  try {
    const response = await fetch(url, {
      redirect: "manual",
      signal: AbortSignal.timeout(10_000),
      headers: { "user-agent": "speechrelay-monitor" },
    });
    return response.status;
  } catch {
    return 0;
  }
}

// The last known state lives in one SQLite-backed Durable Object (free plan).
// Unlike KV, whose reads may lag writes by about a minute, it is consistent, so
// consecutive runs never compare against a stale state.
export class MonitorState extends DurableObject {
  async read(key) {
    return (await this.ctx.storage.get(key)) ?? null;
  }
  async write(key, value) {
    await this.ctx.storage.put(key, value);
  }
}

async function run(env) {
  const at = new Date().toISOString();
  const store = env.STATE.get(env.STATE.idFromName("monitor"));
  const previous = (await store.read("state"))?.checks ?? {};
  const current = {};
  for (const check of CHECKS) {
    // CONTROL_URL / API_URL exist only to force a failure when proving the
    // alert path; production leaves them unset.
    const url = env[`${check.name.toUpperCase()}_URL`] || check.url;
    let status = await probe(url);
    // One retry 5 s later absorbs a single dropped request or cold start.
    if (classify(check, status) === "down") {
      await new Promise((resolve) => setTimeout(resolve, 5_000));
      status = await probe(url);
    }
    const state = classify(check, status);
    const since =
      previous[check.name]?.state === state ? previous[check.name].since : at;
    current[check.name] = { state, status, url, since };
  }

  const changes = transitions(previous, current);
  let record = null;
  if (changes.length) {
    const mail = composeMail(changes, {
      from: env.ALERT_FROM,
      to: env.ALERT_TO,
      at,
    });
    record = { at, subject: mail.subject, ok: true };
    try {
      await env.MAIL.send(
        new EmailMessage(env.ALERT_FROM, env.ALERT_TO, mail.raw),
      );
    } catch (error) {
      record.ok = false;
      record.error = String(error?.message ?? error).slice(0, 300);
    }
    await store.write("last_mail", record);
  }
  // One line per run in Workers Logs: the only way to see the monitor work,
  // since it has no route. The mail record carries no address.
  const summary = Object.fromEntries(
    Object.entries(current).map(([name, c]) => [
      name,
      `${c.state} ${c.status}`,
    ]),
  );
  console.log(JSON.stringify({ at, checks: summary, mail: record }));
  // Keep the old state after a failed send, so the next run tries again.
  if (record && !record.ok) return;
  // `at` shows the monitor itself is alive.
  await store.write("state", { at, checks: current });
}

export default {
  async scheduled(_controller, env, ctx) {
    ctx.waitUntil(run(env));
  },
};
