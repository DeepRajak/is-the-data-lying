// Draws the page from data/status.json. All wording and decisions live in logic.js.
import {
  answer,
  archiveStory,
  axisTicks,
  buildStrip,
  captureNote,
  checksSummary,
  columnPositions,
  currentFeeds,
  describeHour,
  describeSample,
  faultTest,
  formatAxis,
  formatClock,
  formatCount,
  formatDate,
  formatDay,
  formatMoment,
  incidentPeriod,
  isStale,
  missingAreas,
  monthTicks,
  oldNotice,
  parseStatus,
  plural,
  reading,
  relativeTime,
  safeHttpsUrl,
  sortFeeds,
  sortIncidents,
  statusLabel,
  stripSummary,
  stripTop,
  tracePath,
} from "./logic.js";

const STRIP_HOURS = 48;
const INCIDENTS_SHOWN = 6;
const CLOCK_EVERY = 30_000;
const REFRESH_EVERY = 5 * 60_000;
const GIVE_UP_AFTER = 20_000;

const byId = (id) => document.getElementById(id);

// ---------- Building elements ----------
// Text always goes in through append(), which makes text nodes. Nothing from status.json is
// ever read as HTML, so a hostile feed name shows up as odd text instead of running.

/** Gives an element its attributes and children. Children that are false or null are left out. */
function fill(element, attributes, children) {
  for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
  element.append(...children.filter(Boolean));
  return element;
}
const el = (tag, attributes = {}, ...children) =>
  fill(document.createElement(tag), attributes, children);
const svg = (tag, attributes = {}, ...children) =>
  fill(document.createElementNS("http://www.w3.org/2000/svg", tag), attributes, children);

/** Sets positions from script, which the security policy allows; style="" in HTML it does not. */
function place(element, styles) {
  Object.assign(element.style, styles);
  return element;
}

// One outline per state, so nothing depends on seeing colour.
const CIRCLE = "M10 1a9 9 0 1 0 0 18a9 9 0 1 0 0-18z";
const ICONS = {
  healthy: [CIRCLE, "M5.8 10.4l2.9 2.9 5.5-6.2"],
  suspicious: ["M10 1.4L19.4 18.2H.6z", "M10 7.4v4.8M10 15.3h0"],
  broken: ["M6.3 1h7.4L19 6.3v7.4L13.7 19H6.3L1 13.7V6.3z", "M6.8 6.8l6.4 6.4M13.2 6.8l-6.4 6.4"],
  unknown: [CIRCLE, "M7.5 7.8a2.5 2.5 0 1 1 3.7 2.2c-.8.4-1.2.9-1.2 1.8M10 14.7h0"],
};
/** The outline for a state. Hidden from screen readers, because words always stand next to it. */
function icon(state) {
  const [outline, mark] = ICONS[state];
  return svg(
    "svg",
    { class: `icon icon-${state}`, viewBox: "0 0 20 20", "aria-hidden": "true" },
    svg("path", { class: "icon-outline", d: outline }),
    svg("path", { class: "icon-mark", d: mark }),
  );
}

// ---------- Charts ----------

/**
 * Lets people read exact values off a chart. A real range input does the work, so arrow keys,
 * touch and screen readers come for free; moving the pointer over a chart drives the same input.
 * `centres` holds the middle of each mark, in percent of the chart's width. Charts that share a
 * clock share one control, so all `pictures` follow the same hour.
 */
function readingControl({ id, label, pictures, centres, start, describe, onRead }) {
  const lines = pictures.map(() => el("span", { class: "cursor" }));
  const last = centres.length - 1;
  const input = el("input", { type: "range", id, min: 0, max: last, "aria-label": label });
  // The handle has to sit exactly under a mark, so the input overhangs by half a handle each side.
  place(input, {
    left: `calc(${centres[0]}% - var(--handle) / 2)`,
    width: `calc(${centres.at(-1) - centres[0]}% + var(--handle))`,
  });

  const move = (index, reading) => {
    input.value = index;
    input.setAttribute("aria-valuetext", describe(index));
    for (const line of lines) {
      place(line, { left: `${centres[index]}%` });
      line.hidden = !reading;
    }
    onRead(reading ? index : null);
  };
  const rest = () => move(start, false);
  const follow = (picture) => (event) => {
    const box = picture.getBoundingClientRect();
    const at = ((event.clientX - box.left) / box.width) * 100;
    const distance = (index) => Math.abs(centres[index] - at);
    move(centres.reduce((best, _, i) => (distance(i) < distance(best) ? i : best), 0), true);
  };

  input.addEventListener("input", () => move(Number(input.value), true));
  input.addEventListener("focus", () => move(Number(input.value), true));
  input.addEventListener("blur", rest);
  for (const picture of pictures) {
    picture.addEventListener("pointerdown", follow(picture));
    picture.addEventListener("pointermove", follow(picture));
    picture.addEventListener("pointerleave", (event) => {
      // Lifting a finger also counts as leaving; keep that reading on screen.
      if (event.pointerType === "mouse" && document.activeElement !== input) rest();
    });
  }
  rest();
  return { lines, input };
}

const rail = (input, dates) =>
  el(
    "div",
    { class: "rail" },
    input,
    el("div", { class: "dates", "aria-hidden": "true" }, ...dates),
  );

const scaleLine = (kind, height, text) =>
  place(el("span", { class: kind }, el("span", {}, text)), { bottom: `${height}%` });

/** A line for every six hours, and a stronger one with its date for every midnight. */
function clockLines(cells) {
  const rulings = [];
  const dates = [];
  cells.forEach(({ time }, index) => {
    const hour = new Date(time).getUTCHours();
    const at = { left: `${(index / cells.length) * 100}%` };
    if (hour % 6 === 0) {
      rulings.push([hour === 0 ? "ruling ruling-day" : "ruling", at]);
    }
    if (hour === 0) {
      // Near the right edge the date would run off the paper, so it goes before its line instead.
      const kind = index > cells.length * 0.85 ? "date date-before" : "date";
      dates.push(place(el("span", { class: kind }, formatDay(time)), at));
    }
  });
  return { rulings, dates };
}

/** A feed's recent hours: the pen line of counts, what is missing, and a mark for each result. */
function stripPicture(feed, cells) {
  const usual = feed.baseline_count;
  const top = stripTop(cells, usual);
  // A big spike squeezes the usual line down to the bottom, where the two labels would collide.
  const zero = usual !== null && usual / top < 0.15 ? "" : "0";
  const missing = missingAreas(cells, usual, top).map(({ index, status, y, height }) =>
    svg("rect", { class: `missing-${status}`, x: index, y, width: 1, height }),
  );
  const line = svg("path", { d: tracePath(cells, top), "vector-effect": "non-scaling-stroke" });
  const size = { viewBox: `0 0 ${cells.length} 100`, preserveAspectRatio: "none" };
  return el(
    "div",
    { class: "picture", role: "img", "aria-label": `${feed.name}. ${stripSummary(cells)}` },
    el(
      "div",
      { class: "plot" },
      svg("svg", { class: "shade", ...size }, ...missing),
      scaleLine("gridline", 0, zero),
      usual !== null && scaleLine("usual", (usual / top) * 100, "usual"),
      svg("svg", { class: "trace", ...size }, line),
    ),
    el(
      "div",
      { class: "marks" },
      ...cells.map(({ status }) => el("i", { class: `mark mark-${status ?? "none"}` })),
    ),
  );
}

/** One column for each sample, split into pushes and everything else. */
function sampleColumns(samples, top) {
  const positions = columnPositions(samples);
  const segment = (kind, count) =>
    count > 0 && place(el("i", { class: kind }), { height: `${(count / top) * 100}%` });
  return samples.map(({ record_count, push_count }, index) =>
    place(
      el(
        "div",
        { class: "column" },
        segment("others", record_count - push_count),
        segment("pushes", push_count),
      ),
      { left: `${positions[index].left}%`, width: `${positions[index].width}%` },
    ),
  );
}

const samplesTop = (samples) =>
  axisTicks(Math.max(...samples.map((sample) => sample.record_count)));

/** The year of weekly samples, with a scale, dates and a way to read each column. */
function samplesChart(samples) {
  const ticks = samplesTop(samples);
  const top = ticks.at(-1);
  const positions = columnPositions(samples);
  const summary =
    `${plural(samples.length, "sampled hour")}, each split into pushes and everything else. ` +
    "The table below has the same numbers.";
  const picture = el(
    "div",
    { class: "picture", role: "img", "aria-label": summary },
    el(
      "div",
      { class: "plot plot-tall" },
      ...ticks.map((value) => scaleLine("gridline", (value / top) * 100, formatAxis(value))),
      ...sampleColumns(samples, top),
    ),
  );
  const dates = monthTicks(samples).map(({ index, month, year, major }) =>
    place(
      el("span", { class: major ? "date" : "date date-minor" }, month, year && el("span", {}, year)),
      { left: `${positions[index].left}%` },
    ),
  );
  const readout = el("p", { class: "readout" });
  const { lines, input } = readingControl({
    id: "samples",
    label: "Step through the weekly samples",
    pictures: [picture],
    centres: positions.map(({ left, width }) => left + width / 2),
    start: samples.length - 1,
    describe: (index) => describeSample(samples[index]),
    onRead: (index) => {
      readout.textContent =
        index === null
          ? `Latest sample, ${describeSample(samples.at(-1))}.`
          : describeSample(samples[index]);
    },
  });

  const key = (kind, words) =>
    el("span", { class: "key-item" }, el("i", { class: `swatch ${kind}` }), words);
  return [
    el("p", { class: "key" }, key("pushes", "Pushes"), key("others", "Everything else")),
    el(
      "div",
      { class: "paper" },
      el("div", { class: "field" }, picture, ...lines, rail(input, dates)),
    ),
    readout,
  ];
}

/** The same numbers as the columns, for anyone who would rather read them. */
function samplesTable(samples) {
  const titles = ["Sampled hour (UTC)", "Pushes", "Everything else", "Total"];
  const row = ({ hour, record_count, push_count }) => {
    const counts = [push_count, record_count - push_count, record_count];
    return el(
      "tr",
      {},
      el("th", { scope: "row" }, `${formatDate(hour)}, ${formatClock(hour)}`),
      ...counts.map((count) => el("td", {}, formatCount(count))),
    );
  };
  return el(
    "details",
    { id: "samples-table" },
    el("summary", { id: "samples-table-toggle" }, "Show the numbers as a table"),
    el(
      "table",
      {},
      el("thead", {}, el("tr", {}, ...titles.map((text) => el("th", { scope: "col" }, text)))),
      el("tbody", {}, ...samples.map(row)),
    ),
  );
}

// ---------- Sections ----------

const tag = (state, words) => el("p", { class: `tag tag-${state}` }, icon(state), words);

const RESULTS = {
  pass: ["healthy", "Passed"],
  warn: ["suspicious", "Warning"],
  fail: ["broken", "Failed"],
  not_measured: ["unknown", "Not measured"],
};

/** A feed's seven checks, and where its numbers come from. Folded away until someone opens it. */
function checksPanel(feed) {
  const homepage = safeHttpsUrl(feed.homepage);
  const rows = feed.checks.map((check) => {
    const [state, word] = RESULTS[check.result];
    return el(
      "li",
      {},
      icon(state),
      el("span", { class: "check-name" }, check.label),
      el("span", { class: "check-result" }, word),
      el("p", {}, check.detail),
    );
  });
  const visit = { href: homepage, rel: "noreferrer", id: `visit-${feed.id}` };
  return el(
    "details",
    { id: `checks-${feed.id}`, class: "checks-panel" },
    el("summary", { id: `checks-${feed.id}-toggle` }, checksSummary(feed.checks)),
    rows.length > 0 && el("ul", { class: "checks", role: "list" }, ...rows),
    el(
      "div",
      { class: "words about" },
      el("p", {}, `${feed.description} `, homepage && el("a", visit, `Visit ${feed.name}`)),
      feed.last_checked_at && el("p", {}, `Checked on ${formatMoment(feed.last_checked_at)}.`),
      el("p", {}, `How the usual amount was set: ${feed.baseline_note.replace(/\.?$/, ".")}`),
    ),
  );
}

/** One channel of the recorder: what it is, its line, and a number that follows the pointer. */
function channel(feed, cells, rulings, stale) {
  const picture = stripPicture(feed, cells);
  const field = el(
    "div",
    { class: "field" },
    ...rulings.map(([kind, at]) => place(el("i", { class: kind }), at)),
    picture,
  );
  const number = el("p", { class: "number" });
  const words = el("p", { class: "about" });
  const article = el(
    "article",
    { class: "channel", "aria-labelledby": `name-${feed.id}` },
    el(
      "div",
      { class: "channel-name" },
      el("h3", { id: `name-${feed.id}` }, feed.name),
      tag(stale ? "unknown" : feed.status, statusLabel(feed.status, stale)),
      stale && el("p", { class: "about" }, "At the last check:"),
      el("p", { class: "summary" }, `${feed.summary}.`),
    ),
    field,
    el("div", { class: "reading" }, number, words),
    checksPanel(feed),
  );
  const show = (index) => {
    const usual = feed.baseline_count;
    const count = index === null ? feed.record_count : cells[index].count;
    const [large, small] = reading({ count, usual, unit: feed.unit });
    number.textContent = large;
    words.textContent = index !== null && cells[index].status === null ? "no result" : small;
  };
  return { article, field, picture, show };
}

/** Draws every feed on one recorder, the worst first, all on the same clock. */
function showFeeds(status, feeds, stale) {
  const endsAt = Date.parse(status.generated_at);
  const sorted = sortFeeds(feeds);
  const strips = sorted.map((feed) => buildStrip(feed.history, endsAt, STRIP_HOURS));
  const { rulings, dates } = clockLines(strips[0]);
  const channels = sorted.map((feed, i) => channel(feed, strips[i], rulings, stale));

  const newest = Math.max(
    ...strips.map((cells) => cells.findLastIndex((cell) => cell.status !== null)),
  );
  const when = el("p", { class: "when" });
  const resting = `Last ${STRIP_HOURS} hours`;
  const { lines, input } = readingControl({
    id: "hours",
    label: `Step through the last ${STRIP_HOURS} hours`,
    pictures: channels.map(({ picture }) => picture),
    centres: strips[0].map((_, index) => ((index + 0.5) / STRIP_HOURS) * 100),
    start: Math.max(newest, 0),
    describe: (index) =>
      sorted.map((feed, i) => `${feed.name}, ${describeHour(strips[i][index], feed.unit)}`).join(". "),
    onRead: (index) => {
      for (const { show } of channels) show(index);
      const time = index === null ? null : strips[0][index].time;
      when.textContent = time === null ? resting : `${formatDay(time)}, ${formatClock(time)} UTC`;
    },
  });
  channels.forEach(({ field }, i) => field.append(lines[i]));
  byId("feed-list").replaceChildren(
    ...channels.map(({ article }) => article),
    el("div", { class: "clock" }, when, el("div", { class: "field" }, rail(input, dates))),
  );
}

/** Two bars: what GitHub showed, and how much of it the archive has. */
function captureBars({ published, archived }) {
  const bar = (count, words, kind) =>
    el(
      "div",
      { class: "bar-row" },
      el("p", {}, el("strong", {}, formatCount(count)), ` ${words}`),
      place(el("i", { class: `bar-fill ${kind}` }), { width: `${(count / published) * 100}%` }),
    );
  return el(
    "div",
    { class: "bars" },
    bar(published, "recent events on GitHub itself", "others"),
    bar(archived, "of them are in the archive", "pushes"),
  );
}

/** A small picture of the year on the first screen, leading to the large one. */
function showTeaser(samples) {
  byId("teaser").hidden = samples.length === 0;
  if (samples.length === 0) return;
  const top = samplesTop(samples).at(-1);
  byId("teaser").replaceChildren(
    el("h2", {}, archiveStory(samples).title),
    el(
      "div",
      { class: "paper", "aria-hidden": "true" },
      el("div", { class: "plot" }, ...sampleColumns(samples, top)),
    ),
    el("p", {}, el("a", { href: "#archive", id: "teaser-link" }, "See the whole year")),
  );
}

/** Draws the section about the year of GH Archive samples. */
function showStory(samples, capture) {
  const { title, notes } = archiveStory(samples);
  byId("story-title").textContent = title;
  if (samples.length === 0) {
    const empty = "No weekly samples are stored yet, so there is nothing to draw.";
    byId("story-notes").replaceChildren();
    byId("story-capture").replaceChildren();
    byId("story-chart").replaceChildren(el("p", { class: "empty" }, empty));
    return;
  }
  const honest =
    "Each column is one sampled hour a week, not a continuous record. " +
    "What happened between samples is not shown.";
  byId("story-notes").replaceChildren(...[honest, ...notes].map((text) => el("p", {}, text)));
  byId("story-capture").replaceChildren(
    ...(capture ? [el("p", {}, captureNote(capture)), captureBars(capture)] : []),
  );
  byId("story-chart").replaceChildren(...samplesChart(samples), samplesTable(samples));
}

/** One incident. "Uncertain" means that we cannot say whether an open one is still going on. */
function incidentItem(incident, labels, uncertain) {
  const failed = incident.failed_checks.map((name) => labels.get(name) ?? name);
  let state = el("p", { class: "tag tag-ended" }, "Ended");
  if (incident.ended_at === null) {
    state = uncertain ? tag("unknown", "Open at the last check") : tag("broken", "Still open");
  }
  return el(
    "li",
    {},
    el("div", { class: "feed-head" }, el("h3", {}, incident.feed_name), state),
    el("p", {}, incidentPeriod(incident)),
    el(
      "p",
      { class: "about" },
      `Broken in ${plural(incident.hours_broken, "checked hour")}.`,
      failed.length > 0 && ` Failed ${failed.length === 1 ? "check" : "checks"}: ${failed.join(", ")}.`,
    ),
  );
}

/** Lists the incidents, with the older ones folded away. */
function showIncidents(incidents, feeds, stale) {
  if (incidents.length === 0) {
    byId("incident-list").replaceChildren(el("p", { class: "empty" }, "No incidents so far."));
    return;
  }
  // Incidents name their failed checks by id. Borrow the readable labels the feeds already carry.
  const labels = new Map(
    feeds.flatMap((feed) => feed.checks.map((check) => [check.name, check.label])),
  );
  // "Still open" would be a guess when the page is old, or when that feed has no recent check.
  const unknown = new Set(feeds.filter(({ status }) => status === "unknown").map(({ id }) => id));
  const items = sortIncidents(incidents).map((incident) =>
    incidentItem(incident, labels, stale || unknown.has(incident.feed_id)),
  );
  const older = items.splice(INCIDENTS_SHOWN);
  const list = (rows) => el("ul", { class: "incidents", role: "list" }, ...rows);
  byId("incident-list").replaceChildren(list(items));
  if (older.length > 0) {
    const words = `Show ${plural(older.length, "older incident")}`;
    const summary = el("summary", { id: "older-incidents-toggle" }, words);
    byId("incident-list").append(el("details", { id: "older-incidents" }, summary, list(older)));
  }
}

/** What the monitor noticed when healthy data was broken on purpose. */
function showProof(test) {
  byId("proof").hidden = test === null;
  if (test === null) return;
  const { summary, rows } = faultTest(test);
  byId("proof-summary").textContent = summary;
  const titles = ["What we broke", "Called broken", "Called suspicious", "Missed"];
  const heads = titles.map((text) => el("th", { scope: "col" }, text));
  // The bar repeats the three numbers beside it, so screen readers can skip it.
  heads.splice(1, 0, el("td", { class: "outcome-cell", "aria-hidden": "true" }));
  const bar = (shares) =>
    el(
      "td",
      { class: "outcome-cell", "aria-hidden": "true" },
      el(
        "div",
        { class: "outcome" },
        ...Object.entries(shares).map(
          ([result, share]) =>
            share > 0 &&
            place(el("i", { class: `result-${result}` }), { flexGrow: share }),
        ),
      ),
    );
  const row = ({ label, cells, shares }) =>
    el(
      "tr",
      shares.missed > 0.5 ? { class: "mostly-missed" } : {},
      el("th", { scope: "row" }, label),
      bar(shares),
      ...cells.map((text) => el("td", {}, text)),
    );
  byId("proof-table").replaceChildren(
    el(
      "table",
      { class: "proof" },
      el("thead", {}, el("tr", {}, ...heads)),
      el("tbody", {}, ...rows.map(row)),
    ),
  );
}

/** One badge for each feed, as others would see it in a README. */
function showBadges(feeds) {
  const badge = ({ id, name }) => el("img", { src: `badges/${id}.svg`, alt: `Badge of ${name}`, height: 20 });
  byId("badges").replaceChildren(...feeds.map(badge));
}

/** Shows or hides the warning that the results are old. */
function showOldNotice({ stale_after }, stale, problem) {
  const notice = byId("late");
  notice.hidden = !stale;
  if (!stale) return;
  const [claim, reason] = oldNotice(stale_after, problem);
  const words = ` ${reason} Everything below describes the last check, not now.`;
  notice.replaceChildren(icon("suspicious"), el("p", {}, el("strong", {}, claim), words));
}

/** Puts the answer to the question in the title at the top of the page. */
function showAnswer(state, headline, ...more) {
  const next = el("div", {}, el("p", { class: "verdict" }, icon(state), headline), ...more);
  // Screen readers read this out whenever it changes, so leave it alone if it says the same.
  if (byId("answer").textContent !== next.textContent) byId("answer").replaceChildren(...next.children);
}

/** Says how long ago the feeds were checked. */
function showClock({ generated_at }) {
  byId("checked").replaceChildren(
    el("strong", {}, `Last checked ${relativeTime(generated_at, Date.now())}`),
    ", ",
    el("time", { datetime: generated_at }, formatMoment(generated_at)),
  );
}

// ---------- Screens ----------
// All screens are in the one file and the address says which is open, so links and the back
// button work. Without JavaScript none is hidden, and they simply follow each other.

const views = [...document.querySelectorAll(".view")];

/** Opens the screen that holds the part named in the address, or else the first one. */
function openView(moved) {
  const part = byId(decodeURIComponent(location.hash.slice(1)));
  const open = part?.closest(".view") ?? views[0];
  for (const view of views) view.hidden = view !== open;
  byId("opening").hidden = open !== views[0];
  for (const link of document.querySelectorAll(".bar nav a")) {
    if (link.hash === `#${open.id}`) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  const { title } = open.dataset;
  document.title = title ? `${title} | Is the Data Lying?` : "Is the Data Lying?";
  if (!moved) return;
  // Someone using a keyboard or a screen reader should land on the new screen, not in the menu.
  open.querySelector(".title")?.focus({ preventScroll: true });
  if (part && part !== open && part.id !== "main") part.scrollIntoView();
  else scrollTo(0, 0);
}
addEventListener("hashchange", () => {
  if (location.hash !== "#main") openView(true); // "#main" is the skip link, on any screen.
});
openView(false);

// ---------- Loading and refreshing ----------

let shown = null; // What is on screen: { status, stale, problem, expired }

/** How many feeds have a result that has become too old since the file was made. */
const expiredCount = ({ feeds }) =>
  currentFeeds(feeds, Date.now()).filter((feed, index) => feed !== feeds[index]).length;

/** Draws the whole page, unless nothing on it would change. */
function render(status, loadProblem) {
  const stale = isStale(status, Date.now());
  const problem = stale ? loadProblem : ""; // One missed refresh is no news while results are fresh.
  const feeds = currentFeeds(status.feeds, Date.now());
  const expired = expiredCount(status);
  const sameFile = shown?.status.generated_at === status.generated_at;
  const sameState = shown?.stale === stale && shown.problem === problem && shown.expired === expired;
  if (sameFile && sameState) return;

  // Redrawing must not close what someone has opened or lose their place.
  const opened = [...document.querySelectorAll("details[open]")].map((details) => details.id);
  const focused = document.activeElement?.id;

  const { worst, headline, rest } = answer(feeds, stale);
  showOldNotice(status, stale, problem);
  showAnswer(worst, headline, el("p", { class: "rest" }, rest));
  showClock(status);
  showFeeds(status, feeds, stale);
  showTeaser(status.archive_history);
  showStory(status.archive_history, status.archive_capture);
  showIncidents(status.incidents, feeds, stale);
  showProof(status.fault_test);
  showBadges(feeds);
  for (const id of ["feeds", "story", "incidents-section"]) byId(id).hidden = false;

  for (const id of opened) byId(id)?.setAttribute("open", "");
  if (focused) byId(focused)?.focus({ preventScroll: true });
  shown = { status, stale, problem, expired };
}

/** Says that the results could not be loaded, when there are none to show at all. */
function showProblem(message) {
  const retry = el("button", { type: "button", id: "retry" }, "Try again");
  retry.addEventListener("click", () => {
    retry.textContent = "Trying again";
    refresh();
  });
  const words =
    `The results could not be loaded: ${message}. ` +
    "That says nothing about the feeds themselves.";
  const hadFocus = document.activeElement?.id === "retry";
  showAnswer("unknown", "Right now, we don’t know.", el("p", { class: "rest" }, words), retry);
  if (hadFocus) retry.focus();
}

/** Loads and checks status.json. Every way this can fail becomes an error in plain words. */
async function fetchStatus() {
  let response;
  let text;
  try {
    response = await fetch("data/status.json", {
      cache: "no-cache", // Ask the server whether the copy in the browser is still the newest one.
      signal: AbortSignal.timeout(GIVE_UP_AFTER),
    });
    text = await response.text();
  } catch (error) {
    const slow = error.name === "TimeoutError";
    throw new Error(slow ? "the server took too long" : "the server could not be reached");
  }
  if (!response.ok) throw new Error(`the server answered with error ${response.status}`);
  try {
    return parseStatus(text);
  } catch (error) {
    throw new Error(`the file is damaged (${error.message}), so none of it is shown`);
  }
}

/** Loads the newest results. If that fails, it keeps the ones already on screen. */
async function refresh() {
  let status = shown?.status; // Older results are still worth showing, marked as old once they are.
  let problem = "";
  try {
    status = await fetchStatus();
  } catch (error) {
    problem = error.message;
  }
  if (status) render(status, problem);
  else showProblem(problem);
}

// A tab left open re-reads the file. Otherwise it would end up blaming the monitor for being
// late when the tab itself had simply not looked again.
setInterval(refresh, REFRESH_EVERY);
setInterval(() => {
  if (!shown) return;
  showClock(shown.status);
  const turnedStale = isStale(shown.status, Date.now()) !== shown.stale;
  // A laptop that wakes up has no network yet, so after a failed look the next one comes soon.
  const expired = expiredCount(shown.status) !== shown.expired;
  if (turnedStale || expired || shown.problem) refresh();
}, CLOCK_EVERY);

const source = safeHttpsUrl(document.querySelector('meta[name="source-url"]').content);
if (source) {
  byId("source-link").href = source;
  byId("source").hidden = false;
}

refresh();
