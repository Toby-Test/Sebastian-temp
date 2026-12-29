// Runs the page script with stand-in browser parts. Started by test_page_voice.py.
"use strict";
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const SOURCE = fs.readFileSync(path.join(__dirname, "../sebastian/static/app.js"), "utf8");
const tick = () => new Promise((resolve) => setTimeout(resolve, 5));

function page(answer, { refuse = false } = {}) {
  const nodes = {};
  const node = () => ({ hidden: true, textContent: "", style: {}, addEventListener() {}, classList: { toggle() {} } });
  const log = { requests: [], played: [], players: [] };
  class Audio {
    constructor() { this.ended = false; log.players.push(this); }
    async play() {
      if (refuse && this.src !== "blob:silence") throw Object.assign(new Error("no"), { name: "NotAllowedError" });
      if (this.src === "blob:silence") return;
      log.played.push(this.src);
      this.onplaying?.();
    }
    pause() {}
    finish() { this.ended = true; this.onended?.(); this.ended = false; }
  }
  const context = vm.createContext({
    Audio, AbortController, console,
    Blob: class { constructor() { this.name = "silence"; } },
    URL: { createObjectURL: (blob) => `blob:${blob.name}`, revokeObjectURL() {} },
    document: { getElementById: (id) => (nodes[id] ??= node()), querySelectorAll: () => [], addEventListener() {} },
    localStorage: { getItem: () => null, setItem() {} },
    location: { hash: "" }, history: { replaceState() {} }, navigator: {}, window: { scrollTo() {} },
    setInterval() {}, clearTimeout,
    setTimeout: (fn, ms) => setTimeout(fn, ms === 1000 ? 0 : ms).unref(),
    fetch: (url, options) => {
      if (url !== "/api/speak") return new Promise(() => {});
      const { part } = JSON.parse(options.body);
      log.requests.push(part);
      return answer(part, options.signal, log.requests.length);
    },
  });
  vm.runInContext(SOURCE, context);
  return { log, nodes, run: (code) => vm.runInContext(code, context) };
}

const sound = (part, total) => ({ ok: true, headers: { get: () => String(total) }, blob: async () => ({ name: `part${part}` }) });

const tests = {
  async "plays every part in order and starts before the rest are made"() {
    const waiting = {};
    const { log, nodes, run } = page((part) => (part === 0 ? sound(0, 3)
      : new Promise((resolve) => { waiting[part] = () => resolve(sound(part, 3)); })));
    run('speak("Hello")');
    assert.equal(nodes["stop-voice"].textContent, "Preparing… Stop");
    await tick();
    assert.deepEqual(log.played, ["blob:part0"]);
    assert.equal(nodes["stop-voice"].textContent, "Stop");
    waiting[1](); await tick();
    assert.deepEqual(log.requests, [0, 1, 2], "the next part is made while one plays");
    log.players[0].finish(); await tick();
    waiting[2](); await tick();
    log.players[0].finish(); await tick();
    log.players[0].finish(); await tick();
    assert.deepEqual(log.played, ["blob:part0", "blob:part1", "blob:part2"]);
    assert.equal(nodes["stop-voice"].hidden, true);
  },
  async "a second tap while preparing does not start another read"() {
    const { log, run } = page(() => new Promise(() => {}));
    run('speak("Hello"); speak("Hello")');
    await tick();
    assert.deepEqual(log.requests, [0]);
  },
  async "an update waits for a read that is still being prepared"() {
    const { run } = page(() => new Promise(() => {}));
    run('speak("Hello")');
    assert.ok(run("unsaved()"));
  },
  async "stopping cancels the request"() {
    let signal;
    const { run } = page((part, given) => { signal = given; return new Promise(() => {}); });
    run('speak("Hello")');
    run("stopVoice()");
    assert.equal(signal.aborted, true);
  },
  async "a dropped connection is tried again"() {
    const { log, nodes, run } = page(async (part, signal, count) => {
      if (count === 1) throw new TypeError("dropped");
      return sound(part, 1);
    });
    run('speak("Hello")');
    await tick(); await tick();
    assert.deepEqual(log.played, ["blob:part0"]);
    assert.equal(nodes["voice-error"].hidden, true);
  },
  async "failures stay on screen"() {
    const cases = [
      [async () => { throw new TypeError("dropped"); }, {}, /lost the connection/, 3],
      [async () => ({ ok: false, json: async () => ({ error: "My voice is unavailable just now." }) }), {}, /unavailable/, 1],
      [async (part) => sound(part, 1), { refuse: true }, /blocked the sound/, 1],
    ];
    for (const [answer, options, expected, requests] of cases) {
      const { log, nodes, run } = page(answer, options);
      run('speak("Hello")');
      for (let i = 0; i < 6; i++) await tick();
      assert.equal(nodes["voice-error"].hidden, false);
      assert.match(nodes["voice-error"].textContent, expected);
      assert.equal(log.requests.length, requests);
      run('toast("Something else")');
      assert.equal(nodes["voice-error"].hidden, false);
      assert.equal(nodes["stop-voice"].hidden, true);
    }
  },
};

(async () => {
  for (const [name, test] of Object.entries(tests)) {
    try { await test(); } catch (err) { console.error(`FAILED: ${name}\n${err.stack}`); process.exit(1); }
  }
  console.log(`${Object.keys(tests).length} page tests passed`);
  process.exit(0);
})();
