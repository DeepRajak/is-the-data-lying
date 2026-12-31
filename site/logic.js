// Everything the page works out from status.json: order, wording, rounding, what counts as old.
// No page elements, no network and no hidden clock in here, so `node --test` can check it all.

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

// Worst first. "unknown" ranks below "suspicious": a known problem matters more than a missing check.
const SEVERITY = ["broken", "suspicious", "unknown", "healthy"];

// ---------- Reading status.json ----------
// The file is checked before anything is drawn. Half of a damaged file would still look
// trustworthy, so one bad value rejects the whole file.

const TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/;
const isText = (value) => typeof value === "string";
const isTrueOrFalse = (value) => typeof value === "boolean";
// Every number in the file is an amount of something, so a negative one can only be a mistake.
const isAmount = (value) => Number.isFinite(value) && value >= 0;
const isCount = (value) => Number.isSafeInteger(value) && value >= 0;
const isTime = (value) => isText(value) && TIME.test(value) && Number.isFinite(Date.parse(value));
const isOneOf = (...options) => (value) => options.includes(value);
const orNull = (check) => (value) => value === null || check(value);
const isStatus = isOneOf(...SEVERITY);

const VERDICTS = { tried: isCount, broken: isCount, suspicious: isCount, healthy: isCount };
/** A part of the file that may be null, but has to be whole if it is there. */
const orNullObject = (shape) => (value) => value === null || findProblem(value, shape) === null;

// Mirrors schemas/status.schema.json. An array with one item means "a list of these".
const SHAPE = {
  schema_version: isOneOf(1),
  generated_at: isTime,
  stale_after: isTime,
  history_days: isCount,
  totals: { healthy: isCount, suspicious: isCount, broken: isCount, unknown: isCount },
  feeds: [
    {
      id: isText,
      name: isText,
      description: isText,
      homepage: isText,
      unit: isText,
      status: isStatus,
      summary: isText,
      last_hour: orNull(isTime),
      last_checked_at: orNull(isTime),
      valid_until: orNull(isTime),
      record_count: orNull(isCount),
      baseline_count: orNull(isAmount),
      baseline_note: isText,
      volume_ratio: orNull(isAmount),
      checks: [
        {
          name: isText,
          label: isText,
          result: isOneOf("pass", "warn", "fail", "not_measured"),
          detail: isText,
        },
      ],
      history: [{ hour: isTime, status: isStatus, record_count: orNull(isCount) }],
    },
  ],
  incidents: [
    {
      feed_id: isText,
      feed_name: isText,
      started_at: isTime,
      ended_at: orNull(isTime),
      end_is_known: isTrueOrFalse,
      started_before_history: isTrueOrFalse,
      hours_broken: isCount,
      failed_checks: [isText],
    },
  ],
  archive_history: [{ hour: isTime, record_count: isCount, push_count: isCount }],
  archive_capture: orNullObject({ watched_from: isTime, published: isCount, archived: isCount }),
  fault_test: orNullObject({ healthy: VERDICTS, faults: [{ label: isText, ...VERDICTS }] }),
};

/** Returns the path of the first value that does not fit, such as "feeds[0].status", or null. */
function findProblem(value, shape, path = "") {
  if (typeof shape === "function") return shape(value) ? null : path;
  if (Array.isArray(shape)) {
    if (!Array.isArray(value)) return path;
    for (const [index, item] of value.entries()) {
      const problem = findProblem(item, shape[0], `${path}[${index}]`);
      if (problem) return problem;
    }
    return null;
  }
  if (typeof value !== "object" || value === null) return path || "the whole file";
  for (const [key, inner] of Object.entries(shape)) {
    const problem = findProblem(value[key], inner, path ? `${path}.${key}` : key);
    if (problem) return problem;
  }
  return null;
}

/** Reads status.json. Throws, naming the first bad field, rather than show half a truth. */
export function parseStatus(text) {
  let data;
  try {
    data = JSON.parse(text);
  } catch {
    throw new Error("it is not valid JSON");
  }
  const problem = findProblem(data, SHAPE);
  if (problem) throw new Error(`"${problem}" is missing or has an unexpected value`);
  if (data.feeds.length === 0) throw new Error("it lists no feeds");
  return data;
}

/** Returns a safe address, or null. Anything but a plain https link is dropped, never shown. */
export function safeHttpsUrl(text) {
  try {
    const url = new URL(text);
    return url.protocol === "https:" && !url.username && !url.password ? url.href : null;
  } catch {
    return null;
  }
}

// ---------- Numbers ----------

const wholeNumber = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
const shortNumber = new Intl.NumberFormat("en-US", { notation: "compact" });

export const formatCount = (value) => wholeNumber.format(value);
export const formatAxis = (value) => shortNumber.format(value);

export const plural = (count, noun) => `${formatCount(count)} ${noun}${count === 1 ? "" : "s"}`;

/** Units arrive from the contract as plurals ("events per hour"). One of them is "event per hour". */
export const countUnit = (count, unit) => (count === 1 ? unit.replace(/^(\w+)s\b/, "$1") : unit);

// Rounding must never turn "almost" into "none" or "all", because those words are findings.
function percent(share) {
  if (share > 0 && share < 0.01) return "under 1%";
  if (share > 0.99 && share < 1) return "over 99%";
  return `${Math.round(share * 100)}%`;
}

/** How a count compares with the usual one, as a number to print large and the words after it. */
export function shareOfUsual(ratio) {
  if (ratio >= 2) return [`${Number(ratio.toFixed(1))} times`, "the usual amount"];
  // Around 1 the difference between 99.6% and 100% means nothing, so plain rounding is right here.
  const text = ratio > 0 && ratio < 0.01 ? "under 1%" : `${Math.round(ratio * 100)}%`;
  return [text, "of the usual amount"];
}

/** Axis values from 0 to at least `max`, in round steps: 1, 2, 2.5 or 5 times a power of ten. */
export function axisTicks(max) {
  const rough = Math.max(max / 4, 1);
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].map((size) => size * power).find((size) => size >= rough);
  const ticks = [0];
  while (ticks.at(-1) < max || ticks.length === 1) ticks.push(ticks.at(-1) + step);
  return ticks;
}

// ---------- Time ----------
// Written by hand rather than with Intl, whose month names differ between browsers ("Sep", "Sept").

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const twoDigits = (value) => String(value).padStart(2, "0");

const monthName = (time) => MONTHS[new Date(time).getUTCMonth()];
export const formatDay = (time) => `${new Date(time).getUTCDate()} ${monthName(time)}`;
export const formatDate = (time) => `${formatDay(time)} ${new Date(time).getUTCFullYear()}`;
/** "09:05", in UTC. */
export function formatClock(time) {
  const date = new Date(time);
  return `${twoDigits(date.getUTCHours())}:${twoDigits(date.getUTCMinutes())}`;
}
export const formatMoment = (time) => `${formatDate(time)}, ${formatClock(time)} UTC`;

/** "12 minutes ago". Empty if the time is in the future: then the visitor's clock is wrong. */
export function relativeTime(iso, now) {
  const minutes = Math.floor((now - Date.parse(iso)) / MINUTE);
  if (minutes < -5) return "";
  if (minutes < 1) return "just now";
  if (minutes < 120) return `${plural(minutes, "minute")} ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 48) return `${plural(hours, "hour")} ago`;
  return `${plural(Math.round(hours / 24), "day")} ago`;
}

export const isStale = (status, now) => now > Date.parse(status.stale_after);

/**
 * The feeds as they can be judged at this moment. A result has its own end date: the monitor may
 * have run a minute ago and still know nothing new about one feed.
 */
export function currentFeeds(feeds, now) {
  return feeds.map((feed) => {
    const expired = feed.valid_until !== null && now > Date.parse(feed.valid_until);
    if (!expired || feed.status === "unknown") return feed;
    const summary = `The newest result is about ${formatMoment(feed.last_hour)}. That is too old to say how this feed is now`;
    return { ...feed, status: "unknown", summary };
  });
}

/** Why the results on screen are old. The monitor is only blamed if this page was able to look. */
export function oldNotice(staleAfter, loadProblem) {
  if (loadProblem) {
    return ["These results are old.", `Newer ones could not be loaded: ${loadProblem}.`];
  }
  return ["This monitor is late.", `It should have reported again by ${formatMoment(staleAfter)}.`];
}

// ---------- The answer at the top ----------

// [one feed now, several now, one before, several before]
const VERBS = {
  broken: ["is broken", "are broken", "was broken", "were broken"],
  suspicious: ["looks suspicious", "look suspicious", "looked suspicious", "looked suspicious"],
  unknown: [
    "has no recent check",
    "have no recent check",
    "had no recent check",
    "had no recent check",
  ],
  healthy: ["looks healthy", "look healthy", "looked healthy", "looked healthy"],
};
const verb = (status, count, past) => VERBS[status][(count === 1 ? 0 : 1) + (past ? 2 : 0)];

const joinWords = (items) =>
  items.length < 2 ? items.join("") : `${items.slice(0, -1).join(", ")} and ${items.at(-1)}`;

const NAMES_SHOWN = 3;

/** The feeds by name, as long as that stays readable. "All 3 feeds" when nothing sets them apart. */
function whichFeeds(feeds, total) {
  if (feeds.length === total && total > 1) return total === 2 ? "both feeds" : `all ${total} feeds`;
  if (feeds.length <= NAMES_SHOWN) return joinWords(feeds.map(({ name }) => name));
  return `${feeds.length} of ${total} feeds`;
}

const DO_NOT_KNOW = "Right now, we don’t know.";

/** The direct answer: a headline about the worst status, then a sentence about the other feeds. */
export function answer(feeds, stale) {
  const groups = SEVERITY.map((status) => [status, feeds.filter((f) => f.status === status)]);
  const [[worst, affected], ...others] = groups.filter(([, found]) => found.length > 0);
  const say = ([status, found]) =>
    `${whichFeeds(found, feeds.length)} ${verb(status, found.length, stale)}`;

  const rest = others.map((group) => `${say(group)}.`).join(" ");
  const claim = `${say([worst, affected])}.`;
  // Old results cannot answer a question about now, so they move into the past tense below it.
  if (stale) {
    const past = `When the monitor last ran, ${claim} ${rest}`.trim();
    return { worst: "unknown", headline: DO_NOT_KNOW, rest: past };
  }
  if (worst === "unknown" && others.length === 0) {
    return { worst, headline: DO_NOT_KNOW, rest: "No feed has a recent check." };
  }
  return { worst, headline: `Right now, ${claim}`, rest };
}

// ---------- Feeds ----------

export const sortFeeds = (feeds) =>
  [...feeds].sort((a, b) => SEVERITY.indexOf(a.status) - SEVERITY.indexOf(b.status));

/** The word on a feed's label. Once the page is stale it must not read as current. */
export function statusLabel(status, stale) {
  if (stale && status !== "unknown") return `Was ${status}`;
  return status[0].toUpperCase() + status.slice(1);
}

/** One cell per clock hour, so an hour nobody checked stays visible as a gap. */
export function buildStrip(history, endsAt, hours) {
  const byHour = new Map(history.map((entry) => [Date.parse(entry.hour), entry]));
  const lastHour = Math.floor(endsAt / HOUR) * HOUR;
  return Array.from({ length: hours }, (_, index) => {
    const time = lastHour - (hours - 1 - index) * HOUR;
    const entry = byHour.get(time);
    return { time, status: entry?.status ?? null, count: entry?.record_count ?? null };
  });
}

// Hours at the end of a strip that may still come. GH Archive's newest file is always an hour old.
const STILL_TO_COME = 2;

/** How many hours ended in each result, for the line below a strip. */
export function stripSummary(cells) {
  const hours = cells.length;
  const first = cells.findIndex((cell) => cell.status !== null);
  if (first === -1) return `No results in the last ${hours} hours.`;
  const waiting = cells.length - 1 - cells.findLastIndex((cell) => cell.status !== null);
  const toCome = waiting <= STILL_TO_COME ? waiting : 0;
  // Only hours that should have a result count as missing one.
  const due = cells.slice(first, cells.length - toCome);

  const parts = [...SEVERITY, null]
    .map((status) => [status, due.filter((cell) => cell.status === status).length])
    .filter(([, count]) => count > 0)
    .map(([status, count]) => `${count} ${status ?? "with no result"}`);
  if (first > 0) parts.push(`${first} from before our first check`);
  if (toCome > 0) parts.push(`${toCome} not out yet`);
  return `Last ${hours} hours: ${parts.join(", ")}.`;
}

/** One hour of a strip in words, for the step-through control. */
export function describeHour(cell, unit) {
  const hour = `${formatDay(cell.time)}, ${formatClock(cell.time)} UTC`;
  if (cell.status === null) return `${hour}: no result`;
  if (cell.count === null) return `${hour}: ${cell.status}, nothing counted`;
  return `${hour}: ${formatCount(cell.count)} ${countUnit(cell.count, unit)}, ${cell.status}`;
}

/** Top of the strip's scale: room above the usual line, more if the counts went higher. */
export function stripTop(cells, usual) {
  return Math.max((usual ?? 0) * 1.35, ...cells.map((cell) => (cell.count ?? 0) * 1.1), 1);
}

/** The pen line as an SVG path. One unit across is an hour; 0 to 100 down is the scale. */
export function tracePath(cells, top) {
  let path = "";
  let penDown = false;
  cells.forEach((cell, index) => {
    if (cell.count === null) {
      penDown = false; // Lift the pen. A line drawn across a gap would be invented data.
      return;
    }
    const point = `${index + 0.5} ${Number((100 - (cell.count / top) * 100).toFixed(2))}`;
    // "h0" is a line of no length, which draws as a dot. Without it a lone hour is invisible.
    path += penDown ? `L${point}` : `M${point}h0`;
    penDown = true;
  });
  return path;
}

/** Where records are missing: from each count up to the usual line, for hours judged unhealthy. */
export function missingAreas(cells, usual, top) {
  if (usual === null) return [];
  return cells.flatMap(({ status, count }, index) => {
    const bad = status === "broken" || status === "suspicious";
    if (!bad || count === null || count >= usual) return [];
    const height = Number((((usual - count) / top) * 100).toFixed(2));
    return [{ index, status, y: Number((100 - (usual / top) * 100).toFixed(2)), height }];
  });
}

/** The large number beside a feed and the words under it, for the newest result or a chosen hour. */
export function reading({ count, usual, unit }) {
  if (count === null) return ["–", "nothing counted"];
  const counted = `${formatCount(count)} ${countUnit(count, unit)}`;
  if (usual === null || usual === 0) return [formatCount(count), countUnit(count, unit)];
  const [share, words] = shareOfUsual(count / usual);
  return [share, `${words}: ${counted}`];
}

const RESULT_WORDS = {
  fail: "failed",
  warn: "gave a warning",
  not_measured: "not measured",
  pass: "passed",
};

/** "7 checks: 2 failed, 5 passed", with the worst results first. */
export function checksSummary(checks) {
  if (checks.length === 0) return "No checks have run yet";
  const parts = Object.entries(RESULT_WORDS)
    .map(([result, words]) => [checks.filter((check) => check.result === result).length, words])
    .filter(([count]) => count > 0)
    .map(([count, words]) => `${count === checks.length ? "all" : count} ${words}`);
  return `${plural(checks.length, "check")}: ${parts.join(", ")}`;
}

// ---------- Incidents ----------

export const sortIncidents = (incidents) =>
  [...incidents].sort(
    (a, b) =>
      Number(b.ended_at === null) - Number(a.ended_at === null) ||
      Date.parse(b.started_at) - Date.parse(a.started_at),
  );

/** When an incident began and ended, without repeating a date that both share. */
export function incidentPeriod({ started_at, ended_at, end_is_known, started_before_history }) {
  // Broken in the very first hour we have: it may have started then, or before we looked.
  const start = `${formatMoment(started_at)}${started_before_history ? " or earlier" : ""}`;
  if (ended_at === null) return `Since ${start}`;
  if (!end_is_known) return `${start} to at least ${formatMoment(ended_at)}, when we lost track of it`;
  if (started_before_history) return `From ${start} to ${formatMoment(ended_at)}`;
  if (formatDate(started_at) !== formatDate(ended_at)) return `${start} to ${formatMoment(ended_at)}`;
  return `${formatDate(started_at)}, ${formatClock(started_at)} to ${formatClock(ended_at)} UTC`;
}

// ---------- The year of GH Archive samples ----------

const SAMPLES_COMPARED = 4;

const sum = (items, key) => items.reduce((total, item) => total + item[key], 0);

/** The time between two samples, in weeks or, from two months on, in months. */
function gapInWords(from, to) {
  const days = (Date.parse(to) - Date.parse(from)) / DAY;
  return days >= 60 ? plural(Math.round(days / 30.44), "month") : plural(Math.round(days / 7), "week");
}

/** Words for how the later total compares with the earlier one. */
function compareTotals(before, after) {
  if (after === 0) return "no events, unlike";
  const ratio = after / before;
  if (Math.abs(ratio - 1) < 0.05) return "about as many events as";
  if (ratio >= 2) return `${Number(ratio.toFixed(1))} times as many events as`;
  if (ratio > 1) return `${percent(ratio - 1)} more events than`;
  return `${percent(1 - ratio)} fewer events than`;
}

/**
 * Title and explanation for the samples chart, worked out here so they stay true for any data.
 * It compares a few samples at each end, because one odd hour should not write the headline.
 */
export function archiveStory(samples) {
  const first = samples.slice(0, SAMPLES_COMPARED);
  const last = samples.slice(-SAMPLES_COMPARED);
  const [before, after] = [sum(first, "record_count"), sum(last, "record_count")];
  if (samples.length < 2 * SAMPLES_COMPARED || before === 0) {
    return { title: "GH Archive, one sampled hour a week", notes: [] };
  }

  const pushShare = (items, total) => {
    const pushes = sum(items, "push_count");
    return pushes === 0 ? "none" : percent(pushes / total);
  };
  const earlier = `those from ${gapInWords(first[0].hour, last[0].hour)} earlier`;
  const [start, end] = [`the first ${SAMPLES_COMPARED} samples`, `the last ${SAMPLES_COMPARED}`];
  const [startShare, endShare] = [pushShare(first, before), pushShare(last, after)];
  return {
    title: `By ${formatDate(last.at(-1).hour)}, GH Archive’s weekly samples held ${compareTotals(before, after)} ${earlier}`,
    notes: [
      `Pushes made up ${startShare} of events in ${start} and ${endShare} in ${end}.`,
      `The title compares the total of ${start} with the total of ${end}.`,
      "These samples were measured once. The hourly checks do not update them.",
    ],
  };
}

/** Left edge and width of each column, in percent. Placed by date: a missing week leaves a gap. */
export function columnPositions(samples) {
  const times = samples.map((sample) => Date.parse(sample.hour));
  const gaps = times.slice(1).map((time, index) => time - times[index]).filter((gap) => gap > 0);
  const slot = Math.min(7 * DAY, ...gaps);
  const span = times.at(-1) - times[0] + slot;
  return times.map((time) => ({
    left: ((time - times[0]) / span) * 100,
    width: (slot / span) * 100,
  }));
}

/** Labels for the date axis: one per month, with the year where a reader needs it. */
export function monthTicks(samples) {
  const isNewMonth = ({ hour }, index) =>
    index === 0 || monthName(hour) !== monthName(samples[index - 1].hour);
  const starts = samples
    .map((sample, index) => ({ index, date: new Date(sample.hour) }))
    .filter(({ index }) => isNewMonth(samples[index], index));
  // A first month with only a sample or two would sit on top of the next label, so it is dropped.
  if (starts.length > 1 && starts[1].index - starts[0].index < 3) starts.shift();
  return starts.map(({ index, date }, position) => ({
    index,
    month: monthName(date),
    year: position === 0 || date.getUTCMonth() === 0 ? String(date.getUTCFullYear()) : "",
    major: date.getUTCMonth() % 3 === 0, // The only labels kept on a narrow screen.
  }));
}

/** One weekly sample in words, for the step-through control. */
export function describeSample({ hour, record_count, push_count }) {
  const pushes = push_count === 1 ? "1 of them a push" : `${formatCount(push_count)} of them pushes`;
  return `${formatMoment(hour)}: ${plural(record_count, "event")}, ${pushes}`;
}

/** Was it the archive, or was GitHub just quieter? Both sides counted, event by event. */
export function captureNote(capture) {
  if (capture === null) return "";
  const { watched_from, published, archived } = capture;
  const share = archived === 0 ? "none" : percent(archived / published);
  return (
    `Did GitHub simply get quieter? On ${formatDate(watched_from)} we read GitHub’s own public ` +
    `event feed and noted ${plural(published, "recent event")}. The archive’s files for those hours have ` +
    `${share} of them (${formatCount(archived)}).`
  );
}

// ---------- The test of the monitor itself ----------

/** One sentence about the false alarms, and a row for each way of breaking the data. */
export function faultTest({ healthy, faults }) {
  const alarms = healthy.broken + healthy.suspicious;
  const tested = plural(healthy.tried, "healthy sample");
  return {
    summary:
      alarms === 0
        ? `It raised no false alarm in ${tested}.`
        : `It raised ${plural(alarms, "false alarm")} in ${tested}.`,
    rows: faults.map(({ label, tried, broken, suspicious, healthy: missed }) => ({
      label,
      cells: [broken, suspicious, missed].map((count) => (count === 0 ? "–" : percent(count / tried))),
      shares: { broken: broken / tried, suspicious: suspicious / tried, missed: missed / tried },
    })),
  };
}
