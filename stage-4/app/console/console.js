/* Dispatch operations console.
 *
 * Reads the day from the service's own API with the token typed in the page:
 * GET /summary, GET /couriers and GET /orders (Authorization: Bearer <token>).
 * Nothing is loaded from any other host. Every reading is drawn only from what the API
 * returns; the readable forms (clock time, shekels, words) sit beside the exact values.
 */
"use strict";

const SOON = 600;            // "due soon": promised within the next 10 minutes
const SHIFT_ENDING = 1800;   // "ends in N min": a shift ending within the next 30 minutes
const SHIFT_STARTING = 3600; // "starts in N min": a shift starting within the next hour
const PAGE = 200;            // the API's largest page
const MAX_PAGES = 50;        // a bound on reading the undelivered orders for attention
const ALERTS_SHOWN = 8;      // attention items shown before "show all"

const ORDER_WORDS = {
  placed: "Waiting for a courier",
  dispatched: "Courier heading to the restaurant",
  picked_up: "On the way to the customer",
  delivered: "Delivered",
  cancelled: "Cancelled by the customer",
};
// A step of a courier's route, in words (stage 4 adds a second restaurant's pickup).
const STOP_WORDS = { pickup: "pick up", second_pickup: "second pickup", dropoff: "drop off" };
const COURIER_WORDS = {
  idle: "Idle",
  to_pickup: "Heading to a pickup",
  to_dropoff: "Heading to a drop-off",
};
// Stage 4: an offline courier holding nothing is idle to the API, but takes no order.
const OFFLINE_IDLE = "Offline for the day";

const $ = (id) => document.getElementById(id);
let view = { day: null, alertKind: "all", courierShow: "all", alertsAll: false };

/* ---------- formatting ---------- */

function clock(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  return [h, m, r].map((n) => String(n).padStart(2, "0")).join(":");
}

// A time of day as HH:MM, or HH:MM:SS when it does not fall on a whole minute.
function hm(seconds) {
  const full = clock(seconds);
  return seconds % 60 === 0 ? full.slice(0, 5) : full;
}

function duration(seconds) {
  const s = Math.abs(Math.round(seconds));
  if (s < 60) return `${s} s`;
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60), rest = m % 60;
  return rest ? `${h} h ${rest} min` : `${h} h`;
}

const shekelFormat = new Intl.NumberFormat("en-IL", {
  style: "currency", currency: "ILS", minimumFractionDigits: 2, maximumFractionDigits: 2,
});
const countFormat = new Intl.NumberFormat("en-US");

function shekels(agorot) {
  return shekelFormat.format(agorot / 100);
}

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children) {
    if (child !== null && child !== undefined) {
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
  }
  return node;
}

/* ---------- reading the API ---------- */

class Refused extends Error {}

const RETRY_AFTER = 400;     // ms before the one retry of a read the network dropped

async function fetchOnce(path, token) {
  try {
    return await fetch(path, {
      headers: { Authorization: `Bearer ${token}`, Accept: "application/json" },
      cache: "no-store",
    });
  } catch (error) {
    return null;             // the service could not be reached
  }
}

// A GET of the API. 401 and 403 are a refused token; a dropped connection or a 5xx is
// tried once more before it counts as a failure (reads change nothing, so this is safe).
async function call(path, token) {
  let answer = await fetchOnce(path, token);
  if (answer === null || answer.status >= 500) {
    await new Promise((done) => setTimeout(done, RETRY_AFTER));
    answer = await fetchOnce(path, token);
  }
  if (answer === null) throw new Error("the service could not be reached");
  if (answer.status === 401 || answer.status === 403) throw new Refused();
  if (!answer.ok) throw new Error(`the service answered ${answer.status}`);
  return answer.json();
}

function ordersPath(status, after) {
  const query = new URLSearchParams({ limit: String(PAGE) });
  if (status) query.set("status", status);
  if (after) query.set("after", after);
  return `/orders?${query}`;
}

async function undelivered(token) {
  // Every order not yet delivered, for the attention list.
  const found = [];
  for (const status of ["placed", "dispatched", "picked_up"]) {
    let after = null;
    for (let page = 0; page < MAX_PAGES; page += 1) {
      const body = await call(ordersPath(status, after), token);
      found.push(...body.orders);
      if (!body.has_more || body.orders.length === 0) break;
      after = body.orders[body.orders.length - 1].order_id;
    }
  }
  return found;
}

async function readOrders(token, status) {
  const query = new URLSearchParams({ limit: "50" });
  if (status) query.set("status", status);
  return call(`/orders?${query}`, token);
}

async function readDay(token, status) {
  const [summary, couriers, orders, open] = await Promise.all([
    call("/summary", token),
    call("/couriers", token),
    readOrders(token, status),
    undelivered(token),
  ]);
  return { summary, couriers: couriers.couriers, orders, open, status };
}

/* ---------- page states ---------- */

// Two kinds of read can be in flight: the whole day (Open, Refresh) and the order rows
// alone (a new status filter). Each kind has a counter, so only its newest read changes
// the page, and a filter chosen while a refresh is under way keeps its own rows.
const reads = { day: 0, orders: 0, dayPending: false, ordersPending: false };

function setNotice(text, kind) {
  const notice = $("notice");
  notice.hidden = !text;
  notice.textContent = text || "";
  notice.className = `notice ${kind || ""}`;
}

function showBusy() {
  const busy = reads.dayPending || reads.ordersPending;
  if (busy) document.body.setAttribute("aria-busy", "true");
  else document.body.removeAttribute("aria-busy");
}

function showRefused(message) {
  reads.day += 1;            // nothing still in flight may put the day back
  reads.orders += 1;
  reads.dayPending = reads.ordersPending = false;
  showBusy();
  const day = $("day");
  if (day) day.remove();
  view.day = null;
  $("intro").hidden = false;
  const error = $("error");
  error.textContent = message || ("This token is not the ops token, so the day is not shown. "
    + "Check the token and press Open again.");
  error.hidden = false;
  setNotice("");
  $("read-at").textContent = "Operations view of the day's orders and couriers";
}

function ensureDay() {
  let day = $("day");
  if (!day) {
    day = $("day-template").content.firstElementChild.cloneNode(true);
    $("main").append(day);
    wireDay();
  }
  return day;
}

async function open(keepView) {
  const token = $("token").value.trim();
  if (!token) {
    showRefused("Enter the ops token, then press Open.");
    return;
  }
  const mine = ++reads.day;
  const ordersMine = ++reads.orders;
  $("error").hidden = true;    // an earlier refusal says nothing about this token
  const status = $("orders-status") ? $("orders-status").value : "";
  reads.dayPending = true;
  showBusy();
  setNotice(view.day ? "Reading the day again…" : "Reading the day…", "loading");
  try {
    const day = await readDay(token, status);
    if (mine !== reads.day) return;
    $("error").hidden = true;
    $("error").textContent = "";
    $("intro").hidden = true;
    ensureDay();
    if (!keepView) view = { ...view, alertKind: "all", alertsAll: false };
    if (ordersMine !== reads.orders && view.day) {
      day.orders = view.day.orders;   // a filter chosen meanwhile keeps its own rows
      day.status = view.day.status;
    }
    view.day = day;
    render(day, ordersMine === reads.orders || !reads.ordersPending);
    setNotice("");
  } catch (error) {
    if (mine !== reads.day) return;
    if (error instanceof Refused) {
      showRefused();
    } else if (view.day) {
      setNotice(`Could not read the day again: ${error.message}. The figures below are from `
        + `the last successful read. Press Refresh to try again.`, "problem");
    } else {
      setNotice(`Could not read the day: ${error.message}. Press Open to try again.`, "problem");
    }
  } finally {
    if (mine === reads.day) {
      reads.dayPending = false;
      showBusy();
    }
  }
}

async function changeFilter() {
  if (!view.day) return;
  const token = $("token").value.trim();
  const status = $("orders-status").value;
  const mine = ++reads.orders;
  reads.ordersPending = true;
  showBusy();
  // Rows of another status never stay under the new choice while it is read.
  $("orders").replaceChildren();
  $("orders-empty").hidden = true;
  $("orders-note").textContent = "Reading the orders…";
  try {
    const orders = await readOrders(token, status);
    if (mine !== reads.orders) return;
    view.day = { ...view.day, orders, status };
    renderOrders(view.day);
  } catch (error) {
    if (mine !== reads.orders) return;
    if (error instanceof Refused) {
      showRefused();
    } else {
      $("orders-note").textContent = "";
      const empty = $("orders-empty");
      empty.textContent = `Could not read the orders: ${error.message}. `
        + "Press Refresh to try again.";
      empty.hidden = false;
    }
  } finally {
    if (mine === reads.orders) {
      reads.ordersPending = false;
      showBusy();
    }
  }
}

/* ---------- rendering ---------- */

function render(day, withOrders = true) {
  const s = day.summary;
  $("summary-at").textContent = String(s.at);
  $("summary-accepted").textContent = String(s.accepted);
  $("summary-delivered").textContent = String(s.delivered);
  $("summary-value").textContent = String(s.value);
  $("at-clock").textContent = clock(s.at);
  $("accepted-main").textContent = countFormat.format(s.accepted);
  const share = s.accepted ? Math.round((100 * s.delivered) / s.accepted) : 0;
  $("delivered-main").textContent = countFormat.format(s.delivered);
  $("accepted-noun").textContent = s.accepted === 1 ? "order" : "orders";
  $("delivered-noun").textContent = s.delivered === 1 ? "order" : "orders";
  $("delivered-share").textContent = s.accepted ? ` · ${share}% of accepted` : "";
  $("summary-cancelled").textContent = String(s.cancelled);
  $("cancelled-main").textContent = countFormat.format(s.cancelled);
  $("cancelled-noun").textContent = s.cancelled === 1 ? "order" : "orders";
  $("cancelled-share").textContent = s.accepted && s.cancelled
    ? ` · ${Math.round((100 * s.cancelled) / s.accepted)}% of accepted` : "";
  $("value-main").textContent = shekels(s.value);
  $("value-main").classList.toggle("negative", s.value < 0);
  $("split").textContent = `Money from delivered orders: restaurants ${shekels(s.restaurant_total)}, `
    + `couriers ${shekels(s.courier_total)}, platform ${shekels(s.platform_total)}.`;
  $("read-at").textContent = `Day clock ${clock(s.at)} · read at `
    + `${new Date().toLocaleTimeString("en-GB")} on this computer`;
  renderAlerts(day);
  if (withOrders) renderOrders(day);
  renderCouriers(day);
}

function urgency(order, at) {
  return order.promised_by - at;    // negative: late by that many seconds
}

// How late the delivery estimate says the order will be, in seconds; 0 or less: on time.
function predictedLate(order) {
  return order.eta === null || order.eta === undefined ? 0 : order.eta - order.promised_by;
}

// Which attention kind an undelivered order is, or null when it needs none:
// "late" (its promised time has passed), "risk" (its estimate is past its promised time)
// or "soon" (promised within the next 10 minutes).
function attentionKind(order, at) {
  if (urgency(order, at) < 0) return "late";
  if (predictedLate(order) > 0) return "risk";
  if (urgency(order, at) <= SOON) return "soon";
  return null;
}

const KIND_RANK = { late: 0, risk: 1, soon: 2 };

function renderAlerts(day) {
  const at = day.summary.at;
  // Most urgent first: late (longest overdue first), then will be late (earliest promise
  // first), then due soon (earliest promise first).
  const items = day.open
    .filter((o) => attentionKind(o, at) !== null)
    .sort((a, b) => KIND_RANK[attentionKind(a, at)] - KIND_RANK[attentionKind(b, at)]
      || urgency(a, at) - urgency(b, at) || (a.order_id < b.order_id ? -1 : 1));
  const late = items.filter((o) => attentionKind(o, at) === "late");
  const risk = items.filter((o) => attentionKind(o, at) === "risk");
  const soon = items.filter((o) => attentionKind(o, at) === "soon");
  $("n-all").textContent = String(items.length);
  $("n-late").textContent = String(late.length);
  $("n-risk").textContent = String(risk.length);
  $("n-soon").textContent = String(soon.length);
  const panel = document.querySelector(".attention");
  panel.classList.toggle("late", late.length > 0);
  panel.classList.toggle("risk", late.length === 0 && risk.length > 0);
  panel.classList.toggle("soon", late.length === 0 && risk.length === 0 && soon.length > 0);
  for (const chip of document.querySelectorAll(".attention .chip")) {
    chip.setAttribute("aria-pressed", String(chip.dataset.kind === view.alertKind));
  }
  const chosen = { late, risk, soon }[view.alertKind] || items;
  const shown = view.alertsAll ? chosen : chosen.slice(0, ALERTS_SHOWN);
  const list = $("alerts");
  list.replaceChildren(...shown.map((o) => alertItem(o, at)));
  const empty = $("alerts-empty");
  empty.hidden = chosen.length > 0;
  if (day.open.length === 0) empty.textContent = "Nothing needs attention: no order is waiting or on its way.";
  else if (items.length === 0) empty.textContent = "Nothing needs attention: every undelivered order is more than 10 minutes from its promised time, and none is estimated to arrive late.";
  else empty.textContent = "None of this kind right now.";
  const more = $("alerts-more");
  more.hidden = chosen.length <= ALERTS_SHOWN;
  more.textContent = view.alertsAll ? "Show fewer" : `Show all ${chosen.length}`;
}

const BADGES = { late: "Late", risk: "Will be late", soon: "Due soon" };

function alertItem(order, at) {
  const left = urgency(order, at);
  const kind = attentionKind(order, at);
  let when;
  if (kind === "late") when = `late by ${duration(left)}`;
  else if (kind === "risk") when = `estimated ${duration(predictedLate(order))} late`;
  else when = left === 0 ? "due now" : `due in ${duration(left)}`;
  const who = order.courier_id
    ? el("span", { class: "alert-courier", text: `courier ${order.courier_id}` })
    : "no courier yet";
  const arrives = hasEta(order) ? ` · estimated delivery ${clock(order.eta)}` : "";
  const facts = el("dl", { class: "facts" },
    el("dt", { text: "Status" }), el("dd", { text: `${orderWords(order)} (${order.status})` }),
    el("dt", { text: "Courier" }), el("dd", { text: order.courier_id || "none yet" }),
    el("dt", { text: hasSecond(order) ? "Restaurants" : "Restaurant" }),
    el("dd", { text: hasSecond(order) ? `${order.restaurant_id} and ${order.second_restaurant_id}` : order.restaurant_id }),
    el("dt", { text: "Placed" }), el("dd", { text: clock(order.placed_at) }),
    isScheduled(order) ? el("dt", { text: "Booked for" }) : null,
    isScheduled(order) ? el("dd", { text: `${clock(order.scheduled_for)} (${order.scheduled_for} s)` }) : null,
    el("dt", { text: "Ready" }),
    el("dd", { text: hasSecond(order) ? `${clock(order.ready_at)} at ${order.restaurant_id}, `
      + `${clock(order.second_ready_at)} at ${order.second_restaurant_id}` : clock(order.ready_at) }),
    el("dt", { text: "Promised by" }), el("dd", { text: `${clock(order.promised_by)} (${order.promised_by} s)` }),
    hasEta(order) ? el("dt", { text: "Estimated delivery" }) : null,
    hasEta(order) ? el("dd", { text: `${clock(order.eta)} (${order.eta} s)` }) : null,
    el("dt", { text: "Price" }), el("dd", { text: shekels(order.price) }));
  return el("li", { class: `alert ${kind}` },
    el("details", {},
      el("summary", {},
        el("span", { class: "badge", text: BADGES[kind] }),
        el("span", { class: "alert-id", text: order.order_id }),
        el("span", { class: "alert-when", text: when }),
        el("span", { class: "alert-what" }, `${orderWords(order)} · `, who, arrives)),
      facts));
}

function statusCell(raw, word, testid, kind) {
  return el("td", { class: "status" },
    el("span", { class: `pill ${kind}-${raw}`, text: word || raw }),
    el("span", { class: "raw", "data-testid": testid, text: raw }));
}

function isScheduled(order) {
  return order.scheduled_for !== null && order.scheduled_for !== undefined;
}

function isSet(value) {
  return value !== null && value !== undefined;
}

// Stage 4: an order from two restaurants needs a pickup at each before its drop-off.
function hasSecond(order) {
  return isSet(order.second_restaurant_id);
}

// An order's status in words. A two-restaurant order stays `dispatched` until both pickups
// are made, so its words say how many are.
function orderWords(order) {
  if (order.status === "dispatched" && hasSecond(order)) {
    const made = [order.picked_up_at, order.second_picked_up_at].filter(isSet).length;
    return made ? "1 of 2 pickups made" : "Heading to 2 restaurants";
  }
  return ORDER_WORDS[order.status] || order.status;
}

function hasEta(order) {
  return order.eta !== null && order.eta !== undefined;
}

// The estimate line under an order's promise: when it should arrive, and whether that is late.
function etaLine(order) {
  if (!hasEta(order)) return null;
  const late = predictedLate(order);
  return el("span", { class: late > 0 ? "eta behind" : "eta" },
    `Estimated ${clock(order.eta)} · `,
    el("span", { class: "eta-verdict", text: late > 0 ? `${duration(late)} late` : "on time" }));
}

function renderOrders(day) {
  const at = day.summary.at;
  const rows = day.orders.orders.map((o) => {
    const left = urgency(o, at);
    let promise = clock(o.promised_by);
    let note = "";
    if (o.status === "delivered") {
      const lateBy = o.delivered_at - o.promised_by;
      note = lateBy > 0 ? `delivered ${duration(lateBy)} late` : "delivered on time";
    } else if (o.status === "cancelled") {
      note = `cancelled at ${clock(o.cancelled_at)}`;
    } else {
      note = left < 0 ? `late by ${duration(left)}` : `in ${duration(left)}`;
    }
    const done = o.status === "delivered" || o.status === "cancelled";
    const kind = done ? (o.status === "cancelled" ? "cancelled" : null) : attentionKind(o, at);
    return el("tr", { "data-testid": `order-${o.order_id}`, class: kind },
      el("th", { scope: "row", class: "id" }, o.order_id,
        isScheduled(o) ? el("span", { class: "booked", text: `Booked for ${hm(o.scheduled_for)}` }) : null,
        hasSecond(o) ? el("span", { class: "two",
          text: `From ${o.restaurant_id} and ${o.second_restaurant_id}` }) : null),
      statusCell(o.status, orderWords(o), `order-${o.order_id}-status`, "order"),
      el("td", { class: "who" },
        el("span", { class: "label", text: "Courier " }),
        el("span", { "data-testid": `order-${o.order_id}-courier`, text: o.courier_id || "" }),
        o.courier_id ? null : el("span", { class: "none", text: o.status === "cancelled" ? "none" : "none yet" })),
      el("td", { class: "when" }, el("span", { text: promise }), " ", el("small", { text: note }),
        o.status === "cancelled" ? null : etaLine(o)),
      el("td", { class: "money", text: shekels(o.price) }));
  });
  $("orders").replaceChildren(...rows);
  const status = day.status;
  const label = status ? `“${ORDER_WORDS[status]}”` : "any status";
  $("orders-note").textContent = rows.length === 0 ? ""
    : `${day.orders.has_more ? "The first 50 orders" : rows.length === 1 ? "The only order"
      : `All ${rows.length} orders`} with ${label}, in order of placing.`;
  const empty = $("orders-empty");
  empty.hidden = rows.length > 0;
  empty.textContent = status ? `No order has the status ${label} right now.`
    : "No orders yet today.";
  if ($("orders-status").value !== status) $("orders-status").value = status;
}

// The route as the spec writes it ("pickup o3 > second_pickup o4 > dropoff o3"). Each stop is
// its own span so that a narrow screen breaks the line between stops, never inside one.
function routeNodes(route) {
  return route.flatMap((stop, i) => [i ? " > " : null,
    el("span", { class: "stop", text: `${stop.action} ${stop.order_id}` })]);
}

// A courier's shift as a person reads it at the day clock `at`: the hours, and a word for
// where the courier is in its shift. A courier without a shift works all day.
function shiftWords(shift, held, at) {
  if (!shift) return { hours: "All day", word: "On shift", kind: "on", on: true };
  const hours = `${hm(shift.start)}–${hm(shift.end)}`;
  if (at < shift.start) {
    const wait = shift.start - at;
    return { hours, kind: "later", on: false,
      word: wait <= SHIFT_STARTING ? `Starts in ${duration(wait)}` : `Starts at ${hm(shift.start)}` };
  }
  if (at < shift.end) {
    const left = shift.end - at;
    return left <= SHIFT_ENDING
      ? { hours, word: `Ends in ${duration(left)}`, kind: "ending", on: true }
      : { hours, word: "On shift", kind: "on", on: true };
  }
  const word = held ? `Off shift · finishing ${held} ${held === 1 ? "order" : "orders"}` : "Off shift";
  return { hours, word, kind: held ? "finishing" : "off", on: false };
}

// Stage 4: a courier who went offline takes no new order for the rest of the day, but
// finishes the orders it still holds.
function offlineWords(held) {
  return held ? { word: `Offline · finishing ${held} ${held === 1 ? "order" : "orders"}`, kind: "finishing" }
    : { word: "Offline", kind: "offline" };
}

function shiftCell(c, at) {
  const held = c.order_ids.length;
  const s = { ...shiftWords(c.shift, held, at), ...(c.offline ? offlineWords(held) : {}) };
  return el("td", { class: "shift" },
    el("span", { class: `pill shift-${s.kind}`, text: s.word }),
    el("span", { class: "hours", text: s.hours }),
    el("span", { class: "raw", "data-testid": `courier-${c.courier_id}-shift`,
      text: c.shift ? `${c.shift.start}-${c.shift.end}` : "" }));
}

// A courier's next stop in words, with the restaurant of a pickup when the order is known.
function nextStop(stop, known) {
  const order = known.get(stop.order_id);
  let where = "";
  if (order && stop.action === "pickup") where = ` at ${order.restaurant_id}`;
  if (order && stop.action === "second_pickup") where = ` at ${order.second_restaurant_id}`;
  return `Next: ${STOP_WORDS[stop.action] || stop.action} ${stop.order_id}${where}`;
}

function renderCouriers(day) {
  const at = day.summary.at;
  const known = new Map([...day.orders.orders, ...day.open].map((o) => [o.order_id, o]));
  let idle = 0, busy = 0, full = 0, off = 0, offline = 0;
  const rows = day.couriers.map((c) => {
    const held = c.order_ids.length;
    const isFull = held >= c.capacity;
    const onShift = shiftWords(c.shift, held, at).on;
    const gone = c.offline === true;
    const isIdle = held === 0 && !gone;    // "Idle" is a courier who could take an order
    if (isIdle) idle += 1;
    if (held > 0) busy += 1;
    if (isFull) full += 1;
    if (!onShift) off += 1;
    if (gone) offline += 1;
    const meter = el("span", { class: "meter", "aria-hidden": "true" });
    for (let i = 0; i < c.capacity; i += 1) meter.append(el("i", { class: i < held ? "on" : null }));
    const next = c.route.length ? nextStop(c.route[0], known) : "No stops";
    return el("tr", {
      "data-testid": `courier-${c.courier_id}`,
      "data-idle": String(isIdle), "data-busy": String(held > 0), "data-full": String(isFull),
      "data-off": String(!onShift), "data-offline": String(gone),
      class: onShift && !gone ? null : "off",
    },
      el("th", { scope: "row", class: "id", text: c.courier_id }),
      statusCell(c.status, gone && c.status === "idle" ? OFFLINE_IDLE : COURIER_WORDS[c.status],
        `courier-${c.courier_id}-status`, "courier"),
      shiftCell(c, at),
      el("td", { class: "load" }, meter,
        el("span", { "data-testid": `courier-${c.courier_id}-load`, text: `${held}/${c.capacity}` })),
      el("td", { class: "route" },
        el("span", { class: "next", text: next }),
        el("span", { class: "stops", "data-testid": `courier-${c.courier_id}-route` }, ...routeNodes(c.route))));
  });
  $("couriers").replaceChildren(...rows);
  $("c-all").textContent = String(rows.length);
  $("c-idle").textContent = String(idle);
  $("c-busy").textContent = String(busy);
  $("c-full").textContent = String(full);
  $("c-off").textContent = String(off);
  $("c-offline").textContent = String(offline);
  $("couriers-empty").hidden = rows.length > 0;
  applyCourierShow();
}

function applyCourierShow() {
  for (const chip of document.querySelectorAll("[data-show]")) {
    chip.setAttribute("aria-pressed", String(chip.dataset.show === view.courierShow));
  }
  for (const row of $("couriers").children) {
    const show = { all: "true", idle: row.dataset.idle, busy: row.dataset.busy,
      full: row.dataset.full, off: row.dataset.off, offline: row.dataset.offline };
    row.hidden = show[view.courierShow] !== "true";
  }
}

/* ---------- wiring ---------- */

function wireDay() {
  $("orders-status").addEventListener("change", changeFilter);
  for (const chip of document.querySelectorAll(".attention .chip")) {
    chip.addEventListener("click", () => {
      view.alertKind = chip.dataset.kind;
      view.alertsAll = false;
      if (view.day) renderAlerts(view.day);
    });
  }
  $("alerts-more").addEventListener("click", () => {
    view.alertsAll = !view.alertsAll;
    if (view.day) renderAlerts(view.day);
  });
  for (const chip of document.querySelectorAll("[data-show]")) {
    chip.addEventListener("click", () => {
      view.courierShow = chip.dataset.show;
      applyCourierShow();
    });
  }
}

document.addEventListener("DOMContentLoaded", () => {
  $("signin").addEventListener("submit", (event) => {
    event.preventDefault();
    open(false);
  });
  $("refresh").addEventListener("click", () => open(true));
});
