// Draws the page from data/status.json. All wording and decisions live in logic.js.
import {
  answer,
  archiveStory,
  axisTicks,
  buildStrip,
  captureNote,
  checksSummary,
  columnPositions,
  countUnit,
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
  monthTicks,
  oldNotice,
  parseStatus,
  plural,
  relativeTime,
  safeHttpsUrl,
  shareOfUsual,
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
 * touch and screen readers come for free; moving the pointer over the chart drives the same input.
 * `centres` holds the middle of each mark, in percent of the chart's width.
 */
function readingControl({ id, label, picture, centres, start, resting, describe }) {
  const line = el("span", { class: "cursor" });
  const readout = el("p", { class: "readout" });
  const input = el("input", {
    type: "range",
    id,
    min: 0,
    max: centres.length - 1,
    "aria-label": label,
  });
  // The handle has to sit exactly under a mark, so the input overhangs by half a handle each side.
  place(input, {
    left: `calc(${centres[0]}% - var(--handle) / 2)`,
    width: `calc(${centres.at(-1) - centres[0]}% + var(--handle))`,
  });

  const show = (index, text = describe(index)) => {
    input.value = index;
    input.setAttribute("aria-valuetext", describe(index));
    place(line, { left: `${centres[index]}%` });
    line.hidden = false;
    readout.textContent = text;
  };
  const rest = () => {
    show(start, resting);
    line.hidden = true;
  };
  const follow = (event) => {
    const box = picture.getBoundingClientRect();
    const at = ((event.clientX - box.left) / box.width) * 100;
    const distance = (index) => Math.abs(centres[index] - at);
    show(centres.reduce((best, _, index) => (distance(index) < distance(best) ? index : best), 0));
  };

  input.addEventListener("input", () => show(Number(input.value)));
  input.addEventListener("focus", () => show(Number(input.value)));
  input.addEventListener("blur", rest);
  picture.addEventListener("pointerdown", follow);
  picture.addEventListener("pointermove", follow);
  picture.addEventListener("pointerleave", (event) => {
    // Lifting a finger also counts as leaving; keep that reading on screen.
    if (event.pointerType === "mouse" && document.activeElement !== input) rest();
  });
  rest();
  return { line, input, readout };
}

/** The frame both charts share: a picture on recorder paper, dates under it, then a line of text. */
function onPaper({ rulings = [], picture, dates, control }) {
  const rail = el(
    "div",
    { class: "rail" },
    control.input,
    el("div", { class: "dates", "aria-hidden": "true" }, ...dates),
  );
  const field = el("div", { class: "field" }, ...rulings, picture, control.line, rail);
  return el("div", { class: "strip" }, el("div", { class: "paper" }, field), control.readout);
}

const scaleLine = (kind, height, text) =>
  place(el("span", { class: kind }, el("span", {}, text)), { bottom: `${height}%` });

/** A feed's recent hours: the pen line of counts, and a mark for each result. */
function stripChart(feed, endsAt) {
  const cells = buildStrip(feed.history, endsAt, STRIP_HOURS);
  const summary = stripSummary(cells);
  const usual = feed.baseline_count;
  const top = stripTop(cells, usual);
  // A big spike squeezes the usual line down to the bottom, where the two labels would collide.
  const zero = usual !== null && usual / top < 0.15 ? "" : "0";

  const line = svg("path", { d: tracePath(cells, top), "vector-effect": "non-scaling-stroke" });
  const size = { viewBox: `0 0 ${cells.length} 100`, preserveAspectRatio: "none" };
  const picture = el(
    "div",
    { class: "picture", role: "img", "aria-label": `${feed.name}. ${summary}` },
    el(
      "div",
      { class: "plot" },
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

  const rulings = [];
  const dates = [];
  cells.forEach(({ time }, index) => {
    const hour = new Date(time).getUTCHours();
    const at = { left: `${(index / cells.length) * 100}%` };
    if (hour % 6 === 0) {
      rulings.push(place(el("i", { class: hour === 0 ? "ruling ruling-day" : "ruling" }), at));
    }
    if (hour === 0) {
      // Near the right edge the date would run off the paper, so it goes before its line instead.
      const kind = index > cells.length * 0.85 ? "date date-before" : "date";
      dates.push(place(el("span", { class: kind }, formatDay(time)), at));
    }
  });

  const newest = cells.findLastIndex((cell) => cell.status !== null);
  const control =
    newest === -1
      ? { readout: el("p", { class: "readout" }, summary) } // Nothing to step through.
      : readingControl({
          id: `hours-${feed.id}`,
          label: `${feed.name}: step through the last ${cells.length} hours`,
          picture,
          centres: cells.map((_, index) => ((index + 0.5) / cells.length) * 100),
          start: newest,
          resting: summary,
          describe: (index) => describeHour(cells[index], feed.unit),
        });
  return onPaper({ rulings, picture, dates, control });
}

/** The year of weekly samples as columns, split into pushes and everything else. */
function samplesChart(samples) {
  const ticks = axisTicks(Math.max(...samples.map((sample) => sample.record_count)));
  const top = ticks.at(-1);
  const positions = columnPositions(samples);

  const segment = (kind, count) =>
    count > 0 && place(el("i", { class: kind }), { height: `${(count / top) * 100}%` });
  const columns = samples.map(({ record_count, push_count }, index) =>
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
      ...columns,
    ),
  );
  const dates = monthTicks(samples).map(({ index, month, year, major }) =>
    place(
      el("span", { class: major ? "date" : "date date-minor" }, month, year && el("span", {}, year)),
      { left: `${positions[index].left}%` },
    ),
  );
  const control = readingControl({
    id: "samples",
    label: "Step through the weekly samples",
    picture,
    centres: positions.map(({ left, width }) => left + width / 2),
    start: samples.length - 1,
    resting: `Latest sample, ${describeSample(samples.at(-1))}.`,
    describe: (index) => describeSample(samples[index]),
  });

  const key = (kind, words) =>
    el("span", { class: "key-item" }, el("i", { class: `swatch ${kind}` }), words);
  return [
    el("p", { class: "key" }, key("pushes", "Pushes"), key("others", "Everything else")),
    onPaper({ picture, dates, control }),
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

/** What was counted, what is usual, and the one as a share of the other. */
function countLines(feed) {
  const line = (number, words) => el("div", {}, el("dt", {}, words), el("dd", {}, number));
  // No count is not the same as a count of zero, so it never shows up as a number.
  return el(
    "dl",
    { class: "counts" },
    feed.record_count === null
      ? line("No count", feed.last_hour ? "for that hour" : "yet")
      : line(formatCount(feed.record_count), countUnit(feed.record_count, feed.unit)),
    feed.baseline_count !== null && line(formatCount(feed.baseline_count), "is usual"),
    feed.volume_ratio !== null && line(...shareOfUsual(feed.volume_ratio)),
  );
}

const RESULTS = {
  pass: ["healthy", "Passed"],
  warn: ["suspicious", "Warning"],
  fail: ["broken", "Failed"],
  not_measured: ["unknown", "Not measured"],
};

/** The seven checks with their results, folded away until someone opens them. */
function checksPanel(feed) {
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
  return el(
    "details",
    { id: `checks-${feed.id}` },
    el("summary", { id: `checks-${feed.id}-toggle` }, checksSummary(feed.checks)),
    rows.length > 0 && el("ul", { class: "checks", role: "list" }, ...rows),
    feed.last_checked_at && el("p", {}, `Checked on ${formatMoment(feed.last_checked_at)}.`),
    el("p", {}, `How the usual amount was set: ${feed.baseline_note.replace(/\.?$/, ".")}`),
  );
}

/** Everything about one feed: its status and counts, its strip and its checks. */
function feedCard(feed, endsAt, stale) {
  const homepage = safeHttpsUrl(feed.homepage);
  return el(
    "article",
    { class: "feed row", "aria-labelledby": `name-${feed.id}` },
    el(
      "div",
      { class: "words" },
      el(
        "div",
        { class: "feed-head" },
        el("h3", { id: `name-${feed.id}` }, feed.name),
        tag(stale ? "unknown" : feed.status, statusLabel(feed.status, stale)),
      ),
      stale && el("p", { class: "about" }, "At the last check:"),
      el("p", { class: "summary" }, feed.summary),
      feed.last_hour &&
        el("p", { class: "about" }, `Newest result, for ${formatMoment(feed.last_hour)}:`),
      countLines(feed),
      el(
        "p",
        { class: "about" },
        `${feed.description} `,
        homepage &&
          el(
            "a",
            { href: homepage, rel: "noreferrer", id: `visit-${feed.id}` },
            `Visit ${feed.name}`,
          ),
      ),
    ),
    el("div", { class: "evidence" }, stripChart(feed, endsAt), checksPanel(feed)),
  );
}

/** Draws every feed, the worst first. */
function showFeeds(status, feeds, stale) {
  // Every strip ends at the same hour, so trouble in two feeds at once lines up on the page.
  const endsAt = Date.parse(status.generated_at);
  byId("feed-list").replaceChildren(
    ...sortFeeds(feeds).map((feed) => feedCard(feed, endsAt, stale)),
  );
}

/** Draws the section about the year of GH Archive samples. */
function showStory(samples, capture) {
  const { title, notes } = archiveStory(samples);
  byId("story-title").textContent = title;
  if (samples.length === 0) {
    const empty = "No weekly samples are stored yet, so there is nothing to draw.";
    byId("story-notes").replaceChildren();
    byId("story-chart").replaceChildren(el("p", { class: "empty" }, empty));
    return;
  }
  const honest =
    "Each column is one sampled hour a week, not a continuous record. " +
    "What happened between samples is not shown.";
  const paragraphs = [captureNote(capture), honest, ...notes].filter(Boolean);
  byId("story-notes").replaceChildren(...paragraphs.map((text) => el("p", {}, text)));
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
  byId("proof-table").replaceChildren(
    el(
      "table",
      { class: "proof" },
      el("thead", {}, el("tr", {}, ...titles.map((text) => el("th", { scope: "col" }, text)))),
      el(
        "tbody",
        {},
        ...rows.map(({ label, cells, missed }) =>
          el(
            "tr",
            missed > 0.5 ? { class: "missed" } : {},
            el("th", { scope: "row" }, label),
            ...cells.map((text) => el("td", {}, text)),
          ),
        ),
      ),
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
    el("time", { datetime: generated_at }, formatMoment(generated_at)),
  );
}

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
  showStory(status.archive_history, status.archive_capture);
  showIncidents(status.incidents, feeds, stale);
  showProof(status.fault_test);
  showBadges(feeds);
  for (const id of ["feeds", "story", "incidents"]) byId(id).hidden = false;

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
