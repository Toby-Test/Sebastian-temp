"use strict";

const VIEWS = ["brief", "chat", "tasks", "approvals", "more"];
let state = null;
let view = "brief";
let audio = null;
let toastTimer = null;
let sending = false;
const drafts = {};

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

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Sebastian": "1" },
    body: JSON.stringify(body),
  };
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error("I can't reach Sebastian. Please check that Tailscale is connected.");
  }
  if (!response.ok) {
    let message = "Something went wrong.";
    try { message = (await response.json()).error || message; } catch { /* keep default */ }
    throw new Error(message);
  }
  return response;
}

async function refresh() {
  try {
    state = await (await api("/api/state")).json();
    render();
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

function stopVoice() {
  if (audio) {
    audio.pause();
    URL.revokeObjectURL(audio.src);
    audio = null;
  }
  $("stop-voice").hidden = true;
}

async function speak(text) {
  stopVoice();
  toast("Preparing my voice…");
  try {
    const blob = await (await api("/api/speak", { text })).blob();
    audio = new Audio(URL.createObjectURL(blob));
    audio.addEventListener("ended", stopVoice);
    $("stop-voice").hidden = false;
    $("toast").hidden = true;
    await audio.play();
  } catch (err) {
    stopVoice();
    toast(err.message, true);
  }
}

function speakButton(text, cls = "small") {
  return state.voice ? button("Read aloud", () => speak(text), cls) : null;
}

// Views

function renderBrief() {
  const root = $("view-brief");
  const brief = state.brief;
  const parts = [];
  if (!state.model.connected) parts.push(el("div", { class: "card alert" }, state.model.reason));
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
  renderBrief();
  renderChat();
  renderTasks();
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
document.addEventListener("visibilitychange", () => {
  const editing = document.activeElement && /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName);
  if (document.visibilityState === "visible" && !sending && !editing) refresh();
});

refresh().then(() => show(location.hash.slice(1)));
