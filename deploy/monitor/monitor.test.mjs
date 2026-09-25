// node --test deploy/monitor/monitor.test.mjs
import assert from "node:assert/strict";
import { test } from "node:test";
import { CHECKS, classify, composeMail, transitions } from "./monitor.mjs";

const [control, api] = CHECKS;
const entry = (state, status) => ({
  state,
  status,
  url: "https://x.test/",
  since: "t",
});

test("a closed window is healthy for api but a 530 is down for control", () => {
  assert.equal(classify(api, 530), "closed");
  assert.equal(classify(control, 530), "down");
  for (const status of [0, 404, 502, 503])
    assert.equal(classify(api, status), "down");
  assert.equal(classify(api, 200), "ok");
});

test("an outage mails once going down and once coming back", () => {
  const runs = [
    { control: entry("ok", 200), api: entry("closed", 530) },
    { control: entry("down", 503), api: entry("ok", 200) }, // window opened too
    { control: entry("down", 503), api: entry("ok", 200) },
    { control: entry("ok", 200), api: entry("closed", 530) },
  ];
  const mailed = runs
    .slice(1)
    .map((run, i) => transitions(runs[i], run).map((c) => c.name));
  assert.deepEqual(mailed, [["control"], [], ["control"]]);
});

test("the first run mails only what starts down", () => {
  assert.deepEqual(
    transitions({}, { control: entry("ok", 200), api: entry("closed", 530) }),
    [],
  );
  assert.deepEqual(
    transitions({}, { control: entry("down", 0) }).map((c) => c.name),
    ["control"],
  );
});

test("the mail names what changed and is a valid plain-text message", () => {
  const at = "2026-09-25T12:00:00.000Z";
  const opts = {
    from: "monitor@speechrelay.online",
    to: "owner@example.test",
    at,
  };
  const down = composeMail([{ name: "api", ...entry("down", 502) }], opts);
  assert.equal(down.subject, "SpeechRelay monitor: api down");
  assert.match(
    down.raw,
    /^From: SpeechRelay monitor <monitor@speechrelay\.online>\r\n/,
  );
  assert.match(down.raw, /\r\nMessage-ID: <\d+\.\w+@speechrelay\.online>\r\n/);
  assert.match(down.raw, /\r\n\r\nChecked at 2026-09-25T12:00:00\.000Z\./);
  assert.match(down.raw, /api: down \(HTTP 502\)/);
  const up = composeMail([{ name: "control", ...entry("ok", 200) }], opts);
  assert.equal(up.subject, "SpeechRelay monitor: control recovered");
  assert.match(
    composeMail([{ name: "control", ...entry("down", 0) }], opts).raw,
    /HTTP no answer/,
  );
});
