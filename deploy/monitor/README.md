# External monitor (#41)

A Cloudflare Worker, `speechrelay-monitor`, on the free plan (owner,
2026-09-25). Every five minutes it checks:

| check | healthy | down |
| --- | --- | --- |
| `control`: `https://app.speechrelay.online/api/health` | 200 | anything else, or no answer in 10 s |
| `api`: `https://api.speechrelay.online/ready` | 200 (window open), 530 (window closed: the tunnel has no connector) | anything else, e.g. 502/503 while a window is open |

A down check is retried once after 5 s. Mail goes to the owner's verified
Email Routing destination (the `ALERT_TO` secret) from
`monitor@speechrelay.online`, only when a check crosses between healthy and
down: one alert, one recovery. The last state is kept in one SQLite-backed
Durable Object. The Worker has no route, no `workers.dev` address and no fetch
handler, so it adds nothing reachable from the internet.

It does not notice a fleet window left open (cost), and it cannot report its
own failure: if Cloudflare stops running it, no mail says so. Each run prints
one JSON summary line to Workers Logs, which is how to see it working.

## Test, deploy, observe

```bash
node --test deploy/monitor/monitor.test.mjs          # the logic, no network
cd deploy/monitor
npx wrangler@4 deploy                                # needs Workers Scripts: Edit
npx wrangler@4 tail speechrelay-monitor --format json
```

Wrangler reads `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID`. Of the
tokens in `dicon_serve/.env`, none can write a Worker (2026-09-25): two are
zone-scoped, `cf_t2` reads scripts only, and `cf_t3` is an account token that
reads scripts and Email Routing but cannot upload. The deploy used a token the
owner minted for it. Reading the destination address needs Email Routing read,
which `cloudflare_token` and `cf_t3` have; pipe it into
`wrangler secret put ALERT_TO` so it is never printed.

## Proving the alert path

Point one check at a failing address, wait for a run, then remove it:

```bash
printf %s https://app.speechrelay.online/api/health-monitor-check | npx wrangler@4 secret put CONTROL_URL
# next run: "control down" mail; then
npx wrangler@4 secret delete CONTROL_URL
# next run: "control recovered" mail; the run after sends nothing
```
