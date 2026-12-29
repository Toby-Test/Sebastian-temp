"use strict";

const VIEWS = ["brief", "chat", "tasks", "coach", "approvals", "more"];
let state = null;
let view = "brief";
let speech = null;
let toastTimer = null;
let sending = false;
let recording = null;
let loadedPage = null;
const drafts = {};
const seenAlerts = new Set(JSON.parse(localStorage.getItem("sebastian-alerts") || "[]"));

const $ = (id) => document.getElementById(id);

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "value") node.value = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function toast(message, error = false) {
  const box = $("toast");
  box.textContent = message;
  box.classList.toggle("error", error);
  box.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { box.hidden = true; }, error ? 6000 : 3500);
}

async function api(path, body, raw, signal) {
  const options = body === undefined && raw === undefined ? {} : raw !== undefined ? {
    method: "POST",
    headers: { "Content-Type": "audio/wav", "X-Sebastian": "1" },
    body: raw,
  } : {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Sebastian": "1" },
    body: JSON.stringify(body),
  };
  let response;
  try {
    response = await fetch(path, { ...options, signal });
  } catch {
    throw new Error("I can't reach Sebastian. Please check that Tailscale is connected.");
  }
  if (!response.ok) {
    let message = "Something went wrong.";
    try { message = (await response.json()).error || message; } catch { /* keep default */ }
    throw Object.assign(new Error(message), { answered: true });
  }
  return response;
}

// An installed page can stay open through an update and keep running the old script.
function unsaved() {
  return recording || speech || $("chat-input").value || Object.values(drafts).some(Boolean);
}

async function refresh() {
  try {
    state = await (await api("/api/state")).json();
    loadedPage ??= state.page;
    if (state.page !== loadedPage && !unsaved()) {
      location.reload();
      return;
    }
    render();
    notifyAlerts();
  } catch (err) {
    $("status").textContent = "Not connected";
    toast(err.message, true);
  }
}

async function act(action, fields = {}) {
  try {
    const result = await (await api("/api/action", { action, ...fields })).json();
    state = result.state;
    render();
    toast(result.message);
    return true;
  } catch (err) {
    toast(err.message, true);
    return false;
  }
}

function button(label, handler, cls = "small") {
  const node = el("button", { type: "button", class: cls }, label);
  node.addEventListener("click", async () => {
    node.disabled = true;
    try { await handler(); } finally { node.disabled = false; }
  });
  return node;
}

function card(title, ...children) {
  return el("div", { class: "card" }, title ? el("h3", {}, title) : null, ...children);
}

function list(items, renderItem, empty) {
  if (!items.length) return el("p", { class: "muted" }, empty);
  return el("ul", { class: "list" }, items.map((item) => el("li", {}, renderItem(item))));
}

function numbered(item, text) {
  return el("div", {}, el("span", { class: "num" }, `${item.id}.`), text);
}

function field(name, placeholder, { multiline = false, required = true, max = 500, initial = "" } = {}) {
  const node = el(multiline ? "textarea" : "input", {
    placeholder, "aria-label": placeholder, maxlength: max, required,
    rows: multiline ? 3 : undefined, type: multiline ? undefined : "text",
    value: drafts[name] ?? initial,
  });
  node.addEventListener("input", () => { drafts[name] = node.value; });
  return node;
}

function form(fields, label, submit) {
  const node = el("form", { class: "stack" }, fields, el("button", { type: "submit", class: "primary" }, label));
  node.addEventListener("submit", async (event) => {
    event.preventDefault();
    const btn = node.querySelector("button[type=submit]");
    btn.disabled = true;
    const ok = await submit();
    if (!ok) btn.disabled = false;
  });
  return node;
}

async function submitDraft(action, values, keys) {
  const saved = keys.map((k) => [k, drafts[k]]);
  keys.forEach((k) => delete drafts[k]);
  const ok = await act(action, values);
  if (!ok) saved.forEach(([k, v]) => { if (v !== undefined) drafts[k] = v; });
  return ok;
}

// Voice

const PART_TIMEOUT = 90000;
const START_TIMEOUT = 15000;

function stopVoice() {
  if (speech) {
    const run = speech;
    speech = null;
    run.abort.abort();
    run.finish?.();
    run.player.pause();
    run.wake?.release().catch(() => {});
  }
  $("stop-voice").hidden = true;
}

function showSpeech(preparing) {
  speech.preparing = preparing;
  $("stop-voice").textContent = preparing ? "Preparing… Stop" : "Stop";
  $("stop-voice").hidden = false;
}

async function fetchPart(run, part, tries = 3) {
  const attempt = new AbortController();
  const cancel = () => attempt.abort();
  run.abort.signal.addEventListener("abort", cancel);
  const timer = setTimeout(cancel, PART_TIMEOUT);
  try {
    const response = await api("/api/speak", { text: run.text, part }, undefined, attempt.signal);
    run.total = Number(response.headers.get("X-Speech-Parts")) || 1;
    return await response.blob();
  } catch (err) {
    if (err.answered || tries <= 1 || speech !== run) {
      throw err.answered ? err : new Error("I lost the connection while reading. Please check that Tailscale is connected.");
    }
  } finally {
    clearTimeout(timer);
    run.abort.signal.removeEventListener("abort", cancel);
  }
  await new Promise((resolve) => setTimeout(resolve, 1000));
  return fetchPart(run, part, tries - 1);
}

// Parts are made one after another without waiting for playback, so a slow machine can build a lead.
function makeParts(run, part = 0) {
  run.made[part] = fetchPart(run, part).then((blob) => {
    if (speech === run && part + 1 < run.total) makeParts(run, part + 1);
    return blob;
  });
  run.made[part].catch(() => {}); // Reported when this part's turn to play comes.
}

async function playPart(run, blob) {
  const url = URL.createObjectURL(blob);
  const { player } = run;
  let timer;
  try {
    await new Promise((resolve, reject) => {
      const broken = () => reject(new Error("This phone could not play the sound I made."));
      run.finish = resolve;
      timer = setTimeout(() => reject(new Error("The sound did not start on this phone.")), START_TIMEOUT);
      player.onended = resolve;
      player.onerror = broken;
      player.onplaying = () => { clearTimeout(timer); if (speech === run) showSpeech(false); };
      player.onpause = () => { if (!player.ended) reject(new Error("The sound was interrupted.")); };
      player.src = url;
      player.play().catch((err) => (err.name === "NotAllowedError"
        ? reject(new Error("Your browser blocked the sound. Please tap Read aloud again.")) : broken()));
    });
  } finally {
    clearTimeout(timer);
    player.onended = player.onerror = player.onplaying = player.onpause = null;
    URL.revokeObjectURL(url);
  }
}

async function speak(text) {
  if (speech?.preparing && speech.text === text) return;
  stopVoice();
  $("voice-error").hidden = true;
  $("toast").hidden = true;
  const run = speech = { text, player: new Audio(), abort: new AbortController(), made: [], total: 1 };
  showSpeech(true);
  // Starting the player during the tap lets it play later, when the first part is ready.
  const silence = URL.createObjectURL(encodeWav(new Int16Array(160), 16000));
  run.player.src = silence;
  run.player.play().catch(() => {}).finally(() => URL.revokeObjectURL(silence));
  navigator.wakeLock?.request("screen").then((lock) => {
    if (speech === run) run.wake = lock; else lock.release();
  }).catch(() => {});
  try {
    makeParts(run);
    for (let part = 0; part < run.total; part++) {
      const late = setTimeout(() => { if (speech === run) showSpeech(true); }, 300);
      const blob = await run.made[part].finally(() => clearTimeout(late));
      if (speech !== run) return;
      await playPart(run, blob);
      if (speech !== run) return;
    }
    stopVoice();
  } catch (err) {
    if (speech !== run) return;
    stopVoice();
    $("voice-error").textContent = `${err.message}\nTap to close.`;
    $("voice-error").hidden = false;
  }
}

function speakButton(text, cls = "small") {
  return state.voice ? button("Read aloud", () => { speak(text); }, cls) : null;
}

function rememberAlerts(ids) {
  ids.forEach((id) => seenAlerts.add(id));
  localStorage.setItem("sebastian-alerts", JSON.stringify([...seenAlerts].slice(-80)));
}

async function notifyAlerts() {
  if (!state || !("Notification" in window) || Notification.permission !== "granted") return;
  const fresh = (state.alerts || []).filter((alert) => !seenAlerts.has(alert.id));
  for (const alert of fresh) {
    try {
      const registration = await navigator.serviceWorker?.ready;
      if (registration) {
        await registration.showNotification(alert.title, {
          body: alert.body, tag: alert.id, icon: "/icon.svg", data: { url: alert.url },
        });
      } else {
        new Notification(alert.title, { body: alert.body, tag: alert.id, icon: "/icon.svg" });
      }
    } catch { /* The in-page brief still shows the same items. */ }
  }
  rememberAlerts((state.alerts || []).map((alert) => alert.id));
}

async function enableNotifications() {
  if (!("Notification" in window)) {
    toast("This browser cannot show notifications.", true);
    return;
  }
  const permission = await Notification.requestPermission();
  if (permission !== "granted") {
    toast("Notifications stay off until you allow them.", true);
    return;
  }
  if (navigator.serviceWorker) {
    const registration = await navigator.serviceWorker.register("/sw.js");
    if (registration.periodicSync) {
      try { await registration.periodicSync.register("sebastian-alerts", { minInterval: 15 * 60 * 1000 }); }
      catch { /* Periodic wake is optional. The open page still checks. */ }
    }
  }
  notifyAlerts();
  toast("I will notify you about the brief, approvals and attention items.");
}

function encodeWav(samples, rate) {
  const buffer = new ArrayBuffer(44 + samples.length * 2);
  const view = new DataView(buffer);
  const write = (offset, text) => { for (let i = 0; i < text.length; i++) view.setUint8(offset + i, text.charCodeAt(i)); };
  write(0, "RIFF");
  view.setUint32(4, 36 + samples.length * 2, true);
  write(8, "WAVE");
  write(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  write(36, "data");
  view.setUint32(40, samples.length * 2, true);
  samples.forEach((sample, i) => view.setInt16(44 + i * 2, sample, true));
  return new Blob([buffer], { type: "audio/wav" });
}

function downsample(buffer, target = 16000) {
  const input = buffer.getChannelData(0);
  if (buffer.sampleRate === target) {
    return Int16Array.from(input, (sample) => Math.max(-32767, Math.min(32767, sample * 32767)));
  }
  const ratio = buffer.sampleRate / target;
  const length = Math.max(1, Math.round(input.length / ratio));
  const out = new Int16Array(length);
  for (let i = 0; i < length; i++) {
    const sample = input[Math.min(input.length - 1, Math.round(i * ratio))];
    out[i] = Math.max(-32767, Math.min(32767, sample * 32767));
  }
  return out;
}

async function toggleSpeak() {
  const button = $("speak-in");
  if (recording) {
    recording.stop();
    return;
  }
  if (!navigator.mediaDevices?.getUserMedia) {
    toast("This browser cannot record speech.", true);
    return;
  }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const context = new AudioContext();
    const source = context.createMediaStreamSource(stream);
    const processor = context.createScriptProcessor(4096, 1, 1);
    const chunks = [];
    processor.onaudioprocess = (event) => chunks.push(new Float32Array(event.inputBuffer.getChannelData(0)));
    source.connect(processor);
    processor.connect(context.destination);
    const started = Date.now();
    recording = {
      stop: async () => {
        processor.disconnect();
        source.disconnect();
        stream.getTracks().forEach((track) => track.stop());
        await context.close();
        recording = null;
        button.classList.remove("recording");
        button.textContent = "Speak";
        const length = chunks.reduce((sum, part) => sum + part.length, 0);
        const merged = new Float32Array(length);
        let offset = 0;
        chunks.forEach((part) => { merged.set(part, offset); offset += part.length; });
        const fake = { sampleRate: context.sampleRate, getChannelData: () => merged };
        if (Date.now() - started < 400 || !length) {
          toast("Please speak for a little longer.", true);
          return;
        }
        await sendSpeech(encodeWav(downsample(fake), 16000));
      },
    };
    button.classList.add("recording");
    button.textContent = "Stop";
    toast("Listening… tap Stop when you have finished.");
    setTimeout(() => { if (recording) recording.stop(); }, 30000);
  } catch {
    toast("I need the microphone to hear you.", true);
  }
}

async function sendSpeech(blob) {
  if (sending || !state) return;
  sending = true;
  renderChat();
  try {
    const result = await (await api("/api/listen", undefined, blob)).json();
    state = result.state;
    if (state.voice && result.message) speak(result.message);
  } catch (err) {
    toast(err.message, true);
  } finally {
    sending = false;
    render();
    if (view === "chat") window.scrollTo(0, document.body.scrollHeight);
  }
}

// Views

function renderBrief() {
  const root = $("view-brief");
  const brief = state.brief;
  const parts = [];
  if (!state.model.connected) parts.push(el("div", { class: "card alert" }, state.model.reason));
  if ("Notification" in window && Notification.permission !== "granted") {
    parts.push(el("div", { class: "card" },
      el("p", {}, "Allow notifications for the morning brief, pending approvals and other attention items."),
      el("p", { class: "muted" }, "A notification only opens this page. It never sends mail, spends money or changes a signed-off plan."),
      el("div", { class: "row" }, button("Allow notifications", enableNotifications, "primary"))));
  }
  if (state.approvals.length) {
    const n = state.approvals.length;
    parts.push(el("div", { class: "card alert" },
      el("p", {}, `${n} request${n === 1 ? "" : "s"} awaiting your approval.`),
      el("div", { class: "row tight" }, button("Review", () => show("approvals"), "small primary"))));
  }
  if (!brief) {
    parts.push(card("Morning brief",
      el("p", { class: "muted" }, `Today's brief will be ready at ${state.brief_time}.`),
      el("div", { class: "row" }, button("Prepare it now", () => act("brief"), "primary"))));
  } else {
    const prepared = new Date(brief.prepared_at).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: state.timezone });
    parts.push(el("div", {},
      el("h2", {}, brief.date),
      el("p", {}, brief.greeting.split(".")[0] + "."),
      el("p", { class: "muted" }, `Prepared at ${prepared}`),
      el("div", { class: "row" }, button("Refresh", () => act("brief")), speakButton(brief.text))));
    const sections = brief.sections.filter((s) => s.items.length);
    if (!sections.length) parts.push(card(null, el("p", {}, "Nothing is waiting for you today.")));
    for (const section of sections) {
      parts.push(card(section.heading, list(section.items, (item) => [
        item.id && item.kind !== "approval" ? numbered(item, item.title) : el("div", {}, item.title),
        item.detail ? el("p", { class: "muted pre" }, item.detail) : null,
      ])));
    }
  }
  root.replaceChildren(...parts);
}

function renderChat() {
  const root = $("messages");
  const items = state.messages.map((m) => el("li", { class: `msg ${m.role}` },
    m.text, m.role === "assistant" ? speakButton(m.text, "") : null));
  if (!items.length) {
    items.push(el("li", { class: "msg assistant" }, "At your service. Ask me anything, or type help to see my commands."));
  }
  if (sending) items.push(el("li", { class: "msg assistant muted" }, "One moment…"));
  root.replaceChildren(...items);
}

function renderTasks() {
  const title = field("task", "New task");
  const delegable = el("input", { type: "checkbox" });
  const handoff = field("handoff", "Something for me to take on");
  const attention = field("attention", "Something to keep an eye on");

  $("view-tasks").replaceChildren(
    card("Your tasks",
      list(state.tasks, (t) => [
        el("div", {}, el("span", { class: "num" }, `${t.id}.`), t.title,
          t.can_hand_off ? el("span", { class: "tag" }, "could hand off") : null),
        el("div", { class: "row tight" },
          button("Done", () => act("complete_task", { id: t.id })),
          button("Hand to Sebastian", () => act("hand_off_task", { id: t.id }))),
      ], "No open tasks."),
      el("div", { class: "row" }, form([title, el("label", { class: "check" }, delegable, "I could hand this off")],
        "Add task", () => submitDraft("add_task", { title: title.value, can_hand_off: delegable.checked }, ["task"])))),
    card("Handoffs",
      list(state.handoffs, (h) => {
        const key = `result-${h.id}`;
        const result = field(key, "What was done?", { multiline: true, required: false, max: 2000 });
        return [numbered(h, h.title),
          el("details", { open: drafts[key] !== undefined },
            el("summary", { class: "muted" }, "Record as finished"),
            form([result], "Finish", () => submitDraft("finish_handoff", { id: h.id, result: result.value }, [key])))];
      }, "No handoffs in progress."),
      el("div", { class: "row" }, form([handoff], "Add handoff",
        () => submitDraft("add_handoff", { title: handoff.value }, ["handoff"])))),
    card("Awaiting your sign-off",
      list(state.signoffs, (s) => [
        numbered(s, s.title),
        s.detail ? el("p", { class: "muted pre" }, s.detail) : null,
        el("div", { class: "row tight" },
          button("Sign off", () => act("signoff", { id: s.id }), "small ok"),
          button("Send back", () => act("return", { id: s.id }))),
      ], "Nothing awaiting sign-off.")),
    card("Needs your attention",
      list(state.attention, (a) => [numbered(a, a.title),
        el("div", { class: "row tight" }, button("Clear", () => act("clear_attention", { id: a.id })))],
        "Nothing else needs your attention."),
      el("div", { class: "row" }, form([attention], "Add item",
        () => submitDraft("add_attention", { title: attention.value }, ["attention"])))),
  );
}

function approvalDetail(a) {
  const p = a.payload || {};
  if (a.kind === "plan_change") {
    return [el("p", { class: "muted pre" }, `Now: ${p.before || "(empty)"}`),
      el("p", { class: "pre" }, `Proposed: ${p.after}`)];
  }
  return p.details ? el("p", { class: "muted pre" }, p.details) : null;
}

function renderApprovals() {
  const kind = el("select", { "aria-label": "Kind of request" },
    el("option", { value: "send" }, "Send"),
    el("option", { value: "spend" }, "Spend"),
    el("option", { value: "outbound" }, "Outbound action"));
  const summary = field("approval", "What needs approving?");
  const pending = state.approvals.map((a) => el("div", { class: "card" },
    el("p", { class: "muted" }, `Request ${a.id} · ${a.label}`),
    el("h3", {}, a.summary),
    approvalDetail(a),
    el("div", { class: "row" },
      button("Approve", () => act("approve", { id: a.id, digest: a.digest }), "ok"),
      button("Decline", () => act("decline", { id: a.id, digest: a.digest }), "danger"))));
  $("view-approvals").replaceChildren(
    el("div", {}, el("h2", {}, "Approvals"),
      el("p", { class: "muted" }, "Nothing is sent, spent or changed on a signed-off plan without your say-so.")),
    ...(pending.length ? pending : [card(null, el("p", { class: "muted" }, "Nothing is awaiting your approval."))]),
    state.decided.length ? card("Recently decided", list(state.decided, (a) => [
      numbered(a, a.summary), el("p", { class: "muted" }, a.outcome)])) : "",
    card("Raise a request", form([kind, summary], "Raise request",
      () => submitDraft("propose_action", { kind: kind.value, summary: summary.value }, ["approval"]))),
  );
}

function macroLine(label, done, target) {
  const shown = `${done || 0}${target != null ? " / " + target : ""}`;
  return el("p", {}, `${label}: ${shown}`);
}

function renderCoach() {
  const coach = state.coach || { domains: [], goals: [], entries: [], today: [] };
  const profile = coach.profile || {};
  const targets = coach.targets || {};
  const todayMacros = coach.today_macros || {};
  const domain = el("select", { "aria-label": "Coaching area" },
    ...(coach.domains || []).map((item) => el("option", { value: item.id }, item.label)));
  const note = field("coach-note", "What did you do?", { multiline: true });
  const value = field("coach-value", "Progress value, if you have one", { required: false, max: 20 });
  const goalPick = el("select", { "aria-label": "Tracked goal" },
    el("option", { value: "" }, "No tracked goal"),
    ...(coach.goals || []).map((goal) => el("option", { value: String(goal.id) }, `${goal.id}. ${goal.title}`)));
  const kcal = field("kcal", "kcal", { required: false, max: 8 });
  const protein = field("protein", "Protein g", { required: false, max: 8 });
  const carbs = field("carbs", "Carbs g", { required: false, max: 8 });
  const fat = field("fat", "Fat g", { required: false, max: 8 });
  const meal = field("macro-note", "Meal or note, optional", { required: false });
  const title = field("coach-goal", "Fitness or training goal");
  const goalDomain = el("select", { "aria-label": "Goal area" },
    ...(coach.domains || []).map((item) => el("option", { value: item.id }, item.label)));
  const target = field("coach-target", "Target, if numeric", { required: false, max: 20 });
  const unit = field("coach-unit", "Unit, such as km", { required: false, max: 40 });
  const goalPlan = field("coach-plan", "Current approach", { multiline: true, required: false, max: 2000 });
  const lower = el("input", { type: "checkbox" });
  const weight = field("profile-weight", "Weight kg", { required: false, max: 8, initial: profile.weight_kg ?? "" });
  const height = field("profile-height", "Height cm", { required: false, max: 8, initial: profile.height_cm ?? "" });
  const sex = field("profile-sex", "Sex", { required: false, max: 40, initial: profile.sex || "" });
  const notes = field("profile-notes", "Training notes", { multiline: true, required: false, max: 2000, initial: profile.notes || "" });
  const mobility = field("profile-mobility", "Mobility", { multiline: true, required: false, max: 500, initial: profile.mobility || "" });
  const phaseNotes = field("profile-phase-notes", "Goal phase notes", { multiline: true, required: false, max: 500, initial: profile.phase_notes || "" });
  const phase = el("select", { "aria-label": "Goal phase" },
    ...(coach.phases || []).map((item) => el("option", {
      value: item.id, selected: item.id === (profile.phase || "mass"),
    }, item.label)));
  const targetKcal = field("target-kcal", "Target kcal", { required: false, max: 8, initial: targets.kcal ?? "" });
  const targetProtein = field("target-protein", "Target protein g", { required: false, max: 8, initial: targets.protein ?? "" });
  const targetCarbs = field("target-carbs", "Target carbohydrate g", { required: false, max: 8, initial: targets.carbs ?? "" });
  const targetFat = field("target-fat", "Target fat g", { required: false, max: 8, initial: targets.fat ?? "" });
  const moreFat = el("input", { type: "checkbox" });
  moreFat.checked = Boolean(profile.accepts_more_fat);
  const measureKind = el("select", { "aria-label": "Measurement" },
    ...(coach.measurements || []).map((item) => el("option", { value: item.id }, `${item.label} (${item.unit})`)));
  const measureValue = field("measure-value", "Measurement value", { required: false, max: 8 });
  const exercise = field("set-exercise", "Exercise");
  const setNumber = field("set-number", "Set number", { required: false, max: 4 });
  const reps = field("set-reps", "Reps", { required: false, max: 4 });
  const load = field("set-load", "Load kg", { required: false, max: 8 });
  const how = field("set-how", "How did the set go?", { multiline: true });
  const phaseLabel = ((coach.phases || []).find((item) => item.id === profile.phase) || {}).label || profile.phase;
  const plan = coach.today_plan || {};
  const session = plan.session || {};
  const readiness = plan.readiness || {};
  const checkin = coach.checkin || {};
  const grip = field("checkin-grip", "Grip kg, best of 3", { required: false, max: 8, initial: checkin.grip_kg ?? "" });
  const soreness = field("checkin-soreness", "Soreness 1 to 5", { required: false, max: 4, initial: checkin.soreness ?? "" });
  const sleep = field("checkin-sleep", "Sleep 1 to 5", { required: false, max: 4, initial: checkin.sleep_score ?? "" });
  const checkWeight = field("checkin-weight", "Bodyweight kg", { required: false, max: 8, initial: checkin.bodyweight_kg ?? "" });
  const exerciseLines = (session.exercises || []).map((item) => {
    const rir = item.rir_adjust ? ` · ${item.rir_adjust} reps in reserve` : "";
    return el("li", {},
      el("div", {}, `${item.name}: ${item.sets} × ${item.reps_label || item.reps}`),
      el("p", { class: "muted" }, `Rest ${item.rest}${rir}. ${item.cues}`));
  });
  const mealLines = ((plan.nutrition || {}).timeline || {}).meals || [];
  const suppLines = ((plan.supplements || {}).schedule) || [];

  $("view-coach").replaceChildren(
    el("div", {}, el("h2", {}, "Coach"),
      el("p", { class: "muted" }, "Records stay on this machine. Today's session, readiness and calories are worked out here. A stalled goal proposes a changed approach. Signed-off plans still wait for approval.")),
    card("Today's session",
      el("p", {}, `${plan.label || ""} · ${plan.phase || ""}`),
      el("p", {}, `${plan.day_type || ""} · ${plan.session_name || ""}`),
      plan.rir && plan.day_type === "Training" ? el("p", { class: "muted" }, `Effort: ${plan.rir} reps in reserve.`) : null,
      plan.session_window ? el("p", { class: "muted" }, `Usual window ${plan.session_window.start} to ${plan.session_window.end}.`) : null,
      readiness.level ? el("p", {}, `Readiness: ${readiness.level}${readiness.pct != null ? " · " + readiness.pct.toFixed(1) + "%" : ""}`) : null,
      readiness.baseline_7day_kg != null ? el("p", { class: "muted" }, `7-day baseline ${readiness.baseline_7day_kg.toFixed(1)} kg`) : null,
      (readiness.reasons || []).length ? el("p", { class: "muted" }, readiness.reasons.join(" ")) : null,
      readiness.session_adjustment ? el("p", { class: "muted" }, readiness.session_adjustment) : null,
      session.kind === "training" && readiness.level !== "recovery day"
        ? el("div", {},
          plan.warmup ? el("p", { class: "muted pre" }, "Warm-up: " + plan.warmup) : null,
          el("ul", { class: "list" }, ...exerciseLines),
          plan.stretch ? el("p", { class: "muted" }, plan.stretch.name) : null)
        : el("p", { class: "pre" }, session.plan || readiness.session_adjustment || ""),
      session.recovery_choice ? el("p", { class: "muted" }, "Choice: mobility/rest, or move the session. Nothing is moved automatically.") : null,
      coach.session ? el("p", { class: "pre" }, `${coach.session.status.replace("_", " ")}: ${coach.session.proposal}`) : null,
      el("p", { class: "muted" }, plan.safety || "")),
    card("Morning check-in",
      el("p", { class: "muted" }, "Grip after waking and before caffeine, dominant hand, best of 3. Soreness 1 none to 5 very stiff. Sleep 1 poor to 5 great."),
      form([el("div", { class: "row tight" }, grip, soreness, sleep, checkWeight)], "Save check-in",
        () => submitDraft("log_checkin", {
          grip_kg: grip.value || undefined, soreness: soreness.value || undefined,
          sleep: sleep.value || undefined, bodyweight_kg: checkWeight.value || undefined,
        }, ["checkin-grip", "checkin-soreness", "checkin-sleep", "checkin-weight"]))),
    card("Mobility today",
      el("p", {}, "10 min morning routine and 10 min night routine."),
      plan.thursday_mobility ? el("p", {}, plan.thursday_mobility.name + ", " + plan.thursday_mobility.minutes + " min.") : null,
      plan.day_type === "Rest" && !plan.thursday_mobility ? el("p", { class: "muted" }, "Easy walk or a lighter repeat of the mobility workout if you like.") : null,
      plan.stretch ? el("p", { class: "muted" }, "After training: " + plan.stretch.name + ".") : null),
    card("Food today",
      el("p", { class: "muted" }, ((plan.nutrition || {}).timeline || {}).totals_note || "About 3,050 kcal, the same on rest days."),
      el("ul", { class: "list" }, ...mealLines.map((meal) => el("li", {},
        el("div", {}, `${meal.time} · ${meal.item}`),
        el("p", { class: "muted" }, meal.details)))),
      plan.nutrition && plan.nutrition.shake
        ? el("p", { class: "muted pre" }, plan.nutrition.shake.join(" "))
        : null),
    card("Supplements today",
      el("ul", { class: "list" }, ...suppLines.map((item) => el("li", {},
        el("div", {}, item.time),
        el("p", { class: "muted" }, item.take)))),
      el("p", { class: "muted" }, "Creatine stays as it is. Ashwagandha: " + (((plan.supplements || {}).ashwagandha || {}).status || "unset") + ".")),
    card("Profile and phase",
      profile.weight_kg || profile.height_cm
        ? el("p", {}, `${profile.weight_kg ?? "?"} kg · ${profile.height_cm ?? "?"} cm${profile.sex ? " · " + profile.sex : ""}`)
        : el("p", { class: "muted" }, "No profile saved yet."),
      phaseLabel ? el("p", { class: "muted" }, `Phase: ${phaseLabel}`) : null,
      profile.phase_notes ? el("p", { class: "muted pre" }, profile.phase_notes) : null,
      profile.notes ? el("p", { class: "muted pre" }, profile.notes) : null,
      profile.mobility ? el("p", { class: "muted pre" }, profile.mobility) : null,
      form([
        weight, height, sex, phase, phaseNotes, notes, mobility,
        el("div", { class: "row tight" }, targetKcal, targetProtein, targetCarbs, targetFat),
        el("label", { class: "check" }, moreFat, "Extra fat is acceptable"),
      ], "Save profile", () => submitDraft("save_coach_profile", {
        weight_kg: weight.value || undefined, height_cm: height.value || undefined, sex: sex.value,
        phase: phase.value, phase_notes: phaseNotes.value, notes: notes.value, mobility: mobility.value,
        kcal: targetKcal.value || undefined, protein: targetProtein.value || undefined,
        carbs: targetCarbs.value || undefined, fat: targetFat.value || undefined,
        accepts_more_fat: moreFat.checked,
      }, ["profile-weight", "profile-height", "profile-sex", "profile-notes", "profile-mobility",
        "profile-phase-notes", "target-kcal", "target-protein", "target-carbs", "target-fat"]))),
    card("Today's macros",
      todayMacros.logged || targets.kcal != null
        ? el("div", {},
          macroLine("kcal", todayMacros.kcal, targets.kcal),
          macroLine("Protein g", todayMacros.protein, targets.protein),
          macroLine("Carbohydrate g", todayMacros.carbs, targets.carbs),
          macroLine("Fat g", todayMacros.fat, targets.fat))
        : el("p", { class: "muted" }, "No macros logged yet today."),
      form([el("div", { class: "row tight" }, kcal, protein, carbs, fat), meal], "Save macros",
        () => submitDraft("log_macros", {
          kcal: kcal.value || undefined, protein: protein.value || undefined,
          carbs: carbs.value || undefined, fat: fat.value || undefined, note: meal.value,
        }, ["kcal", "protein", "carbs", "fat", "macro-note"]))),
    card("Measurements",
      list(coach.recent_measurements || [], (item) => [
        el("div", {}, `${item.kind.replace("_", " ")}: ${item.value} ${item.unit}`),
        el("p", { class: "muted" }, item.day),
      ], "No measurements yet."),
      form([measureKind, measureValue], "Save measurement",
        () => submitDraft("log_measurement", { kind: measureKind.value, value: measureValue.value },
          ["measure-value"]))),
    card("Sets",
      list(coach.today_sets || [], (item) => [
        el("div", {}, `${item.exercise}${item.reps != null ? " · " + item.reps + " reps" : ""}${item.load_kg != null ? " · " + item.load_kg + " kg" : ""}`),
        el("p", { class: "muted" }, item.how),
      ], "No sets logged yet today."),
      form([exercise, setNumber, reps, load, how], "Save set",
        () => submitDraft("log_set", {
          exercise: exercise.value, set_number: setNumber.value || undefined,
          reps: reps.value || undefined, load_kg: load.value || undefined, how: how.value,
        }, ["set-exercise", "set-number", "set-reps", "set-load", "set-how"]))),
    card("Recovery",
      coach.session
        ? el("p", { class: "pre" }, `${coach.session.status.replace("_", " ")}: ${coach.session.proposal}`)
        : el("p", { class: "muted" }, "If you are sore or too tired, I can propose a lighter session for today."),
      el("div", { class: "row" },
        button("I'm sore", () => act("propose_lighter", { reason: "sore" })),
        button("I'm too tired", () => act("propose_lighter", { reason: "tired" })))),
    card("Today",
      list(coach.today || [], (entry) => [
        el("div", {}, `${(coach.domains.find((d) => d.id === entry.domain) || {}).label || entry.domain}: ${entry.note}`),
        entry.value != null ? el("p", { class: "muted" }, `Value ${entry.value}`) : null,
      ], "Nothing logged yet today.")),
    card("Log an entry",
      form([domain, note, goalPick, value], "Save entry",
        () => submitDraft("log_coach", {
          domain: domain.value, note: note.value, goal_id: goalPick.value || undefined,
          value: value.value || undefined,
        }, ["coach-note", "coach-value"]))),
    card("Tracked goals",
      list(coach.goals || [], (goal) => {
        const key = `coach-plan-${goal.id}`;
        const edit = field(key, "Plan", { multiline: true, max: 2000, initial: goal.plan });
        return [
          el("div", {}, el("span", { class: "num" }, `${goal.id}.`), goal.title,
            el("span", { class: "tag" }, (coach.domains.find((d) => d.id === goal.domain) || {}).label || goal.domain),
            goal.signed_off ? el("span", { class: "tag" }, "signed off") : null,
            goal.stalled ? el("span", { class: "tag" }, "stalled") : null),
          goal.target != null ? el("p", { class: "muted" }, `Target ${goal.target}${goal.unit ? " " + goal.unit : ""}`) : null,
          goal.plan ? el("p", { class: "muted pre" }, goal.plan) : null,
          goal.proposed ? el("p", { class: "pre" }, `Proposed: ${goal.proposed}`) : null,
          el("details", { open: drafts[key] !== undefined },
            el("summary", { class: "muted" }, goal.signed_off ? "Propose a change" : "Edit approach"),
            form([edit], goal.signed_off ? "Request change" : "Save approach",
              () => submitDraft("change_coach_plan", { id: goal.id, plan: edit.value }, [key]))),
          !goal.signed_off && goal.plan ? el("div", { class: "row tight" },
            button("Sign off plan", () => act("sign_off_coach_plan", { id: goal.id }))) : null,
        ];
      }, "No tracked coaching goals."),
      el("div", { class: "row" }, form([
        title, goalDomain, target, unit, goalPlan,
        el("label", { class: "check" }, lower, "Lower is better"),
      ], "Add goal", () => submitDraft("add_coach_goal", {
        title: title.value, domain: goalDomain.value, target: target.value || undefined,
        unit: unit.value, plan: goalPlan.value, lower_better: lower.checked,
      }, ["coach-goal", "coach-target", "coach-unit", "coach-plan"])))),
    card("Recent entries",
      list(coach.entries || [], (entry) => [
        el("div", { class: "muted" }, `${entry.day} · ${(coach.domains.find((d) => d.id === entry.domain) || {}).label || entry.domain}`),
        el("div", {}, entry.note),
      ], "No coaching entries yet.")),
  );
}

function renderMore() {
  const memory = field("memory", "Something for me to remember", { multiline: true });
  const goal = field("goal", "New goal");
  const longRange = el("input", { type: "checkbox" });
  const m = state.model;
  const logBox = el("div", { class: "log" });
  const log = el("details", {}, el("summary", {}, "Show recent log"), logBox);
  log.addEventListener("toggle", async () => {
    if (!log.open) return;
    try {
      const { entries } = await (await api("/api/log")).json();
      logBox.replaceChildren(list(entries, (e) => [
        el("div", { class: "muted" }, `${new Date(e.at).toLocaleString("en-GB", { timeZone: state.timezone })} · ${e.kind}`),
        el("div", {}, e.detail.action || e.detail.event || e.detail.role || e.detail.day || ""),
      ], "The log is empty."));
    } catch (err) { toast(err.message, true); }
  });

  $("view-more").replaceChildren(
    card("Memory",
      list(state.memories, (x) => [numbered(x, x.text),
        el("div", { class: "row tight" }, button("Forget", () => act("forget", { id: x.id }), "small danger"))],
        "I have nothing stored yet."),
      el("div", { class: "row" }, form([memory], "Remember",
        () => submitDraft("remember", { text: memory.value }, ["memory"])))),
    card("Goals and plans",
      list(state.goals, (g) => {
        const key = `plan-${g.id}`;
        const plan = field(key, "Plan", { multiline: true, max: 2000, initial: g.plan });
        return [
          el("div", {}, el("span", { class: "num" }, `${g.id}.`), g.title,
            g.long_range ? el("span", { class: "tag" }, "long-range") : null,
            g.signed_off ? el("span", { class: "tag" }, "signed off") : null),
          g.plan ? el("p", { class: "muted pre" }, g.plan) : null,
          el("details", { open: drafts[key] !== undefined },
            el("summary", { class: "muted" }, g.signed_off ? "Propose a change" : "Edit plan"),
            form([plan], g.signed_off ? "Request change" : "Save plan",
              () => submitDraft("change_plan", { id: g.id, plan: plan.value }, [key]))),
          !g.signed_off && g.plan ? el("div", { class: "row tight" },
            button("Sign off plan", () => act("sign_off_plan", { id: g.id }))) : null,
        ];
      }, "No goals recorded."),
      el("div", { class: "row" }, form([goal, el("label", { class: "check" }, longRange, "Long-range, keep it quiet")],
        "Add goal", () => submitDraft("add_goal", { title: goal.value, long_range: longRange.checked }, ["goal"])))),
    card("Reasoning",
      el("p", { class: "muted" }, m.model),
      el("p", {}, `US$${m.spent.toFixed(2)} of US$${m.cap.toFixed(2)} this month`),
      el("meter", { min: 0, max: m.cap || 1, value: m.spent, "aria-label": "Monthly spend" })),
    card("Log", log),
  );
}

function render() {
  if (!state) return;
  const m = state.model;
  $("status").textContent = !m.connected ? "Reasoning not connected"
    : m.model.startsWith("mock/") ? "Offline test mode"
    : `Private · US$${m.spent.toFixed(2)} of US$${m.cap.toFixed(2)} this month`;
  const badge = $("badge");
  badge.hidden = !state.approvals.length;
  badge.textContent = state.approvals.length;
  $("speak-in").hidden = !state.listen;
  renderBrief();
  renderChat();
  renderTasks();
  renderCoach();
  renderApprovals();
  renderMore();
}

function show(name) {
  view = VIEWS.includes(name) ? name : "brief";
  for (const v of VIEWS) $(`view-${v}`).hidden = v !== view;
  for (const tab of document.querySelectorAll(".tabs button")) {
    if (tab.dataset.view === view) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  }
  history.replaceState(null, "", `#${view}`);
  if (view === "chat") $("toast").hidden = true;
  window.scrollTo(0, view === "chat" ? document.body.scrollHeight : 0);
}

const input = $("chat-input");
input.addEventListener("input", () => {
  input.style.height = "auto";
  input.style.height = `${input.scrollHeight + 2}px`;
});

$("chat-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = input.value.trim();
  if (!text || sending || !state) return;
  sending = true;
  input.value = "";
  input.style.height = "auto";
  state.messages.push({ role: "user", text });
  renderChat();
  window.scrollTo(0, document.body.scrollHeight);
  try {
    const result = await (await api("/api/chat", { text })).json();
    state = result.state;
  } catch (err) {
    state.messages.pop();
    input.value = text;
    toast(err.message, true);
  } finally {
    sending = false;
    render();
    if (view === "chat") window.scrollTo(0, document.body.scrollHeight);
  }
});

for (const tab of document.querySelectorAll(".tabs button")) {
  tab.addEventListener("click", () => show(tab.dataset.view));
}
$("stop-voice").addEventListener("click", stopVoice);
$("voice-error").addEventListener("click", () => { $("voice-error").hidden = true; });
$("speak-in").addEventListener("click", toggleSpeak);
document.addEventListener("visibilitychange", () => {
  const editing = document.activeElement && /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName);
  if (document.visibilityState === "visible" && !sending && !editing) refresh();
});
if (navigator.serviceWorker) navigator.serviceWorker.register("/sw.js").catch(() => {});
setInterval(() => { if (document.visibilityState === "visible" && !sending) refresh(); }, 60000);

refresh().then(() => show(location.hash.slice(1)));
