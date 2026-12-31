// Tests for site/logic.js. Run from the project root (Node 22 or newer, nothing to install):
//   node --test tests/site/logic.test.mjs
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { describe, test } from "node:test";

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
  shareOfUsual,
  sortFeeds,
  sortIncidents,
  statusLabel,
  stripSummary,
  stripTop,
  tracePath,
} from "../../site/logic.js";

const read = async (path) => readFile(new URL(`../../${path}`, import.meta.url), "utf8");
const sampleText = await read("tests/fixtures/status.sample.json");
const schema = JSON.parse(await read("schemas/status.schema.json"));

const HOUR = 3_600_000;
const NOON = Date.parse("2026-12-31T12:00:00Z");
const hoursBefore = (hours) => new Date(NOON - hours * HOUR).toISOString().replace(".000", "");
const feedsWith = (...statuses) =>
  statuses.map((status, index) => ({ id: `f${index}`, name: "ABCDEF"[index], status }));

/** The sample with one value changed, as text, the way it would arrive from the server. */
function changed(change) {
  const status = JSON.parse(sampleText);
  change(status);
  return JSON.stringify(status);
}

/** Path to every field the schema requires, such as ["feeds", 0, "checks", 0, "label"]. */
function requiredPaths(rules, value, path = []) {
  if (rules.items) return requiredPaths(rules.items, value[0], [...path, 0]);
  return (rules.required ?? []).flatMap((key) => [
    [...path, key],
    ...requiredPaths(rules.properties[key], value[key], [...path, key]),
  ]);
}

describe("reading status.json", () => {
  test("accepts the sample file", () => {
    assert.equal(parseStatus(sampleText).feeds.length, 3);
  });

  test("refuses the file if any field the schema requires is missing", () => {
    const paths = requiredPaths(schema, JSON.parse(sampleText));
    assert.ok(paths.length > 40, `only ${paths.length} required fields were found`);
    for (const path of paths) {
      const text = changed((status) => {
        const parent = path.slice(0, -1).reduce((value, key) => value[key], status);
        delete parent[path.at(-1)];
      });
      assert.throws(() => parseStatus(text), /missing/, `accepted a file without ${path.join(".")}`);
    }
  });

  test("names the value that is wrong", () => {
    const text = changed((status) => (status.feeds[1].checks[2].result = "maybe"));
    assert.throws(() => parseStatus(text), /"feeds\[1\]\.checks\[2\]\.result"/);
  });

  test("refuses text that is not the expected kind of file", () => {
    for (const text of ["", "<html>Not found</html>", '{"schema_version": 1', "null", "[]", "42"]) {
      assert.throws(() => parseStatus(text), `accepted ${JSON.stringify(text)}`);
    }
  });

  test("refuses values that would draw or read wrongly", () => {
    const cases = {
      "a newer file format": (s) => (s.schema_version = 2),
      "no feeds": (s) => (s.feeds = []),
      "a time that is not UTC": (s) => (s.generated_at = "2026-12-31T15:20:00+05:30"),
      "an impossible time": (s) => (s.stale_after = "2026-13-45T99:00:00Z"),
      "a number sent as text": (s) => (s.feeds[0].record_count = "2904"),
      "a negative count": (s) => (s.archive_history[0].push_count = -1),
      "a negative usual amount": (s) => (s.feeds[0].baseline_count = -5),
      "an unknown status": (s) => (s.feeds[0].history[0].status = "fine"),
    };
    for (const [name, change] of Object.entries(cases)) {
      assert.throws(() => parseStatus(changed(change)), `accepted ${name}`);
    }
  });

  test("accepts a feed that was never checked", () => {
    const text = changed(({ feeds }) => {
      const empty = { last_hour: null, last_checked_at: null, record_count: null };
      Object.assign(feeds[0], empty, { baseline_count: null, volume_ratio: null });
      Object.assign(feeds[0], { checks: [], history: [] });
    });
    assert.equal(parseStatus(text).feeds[0].record_count, null);
  });
});

test("only plain https links survive", () => {
  assert.equal(safeHttpsUrl("https://www.gharchive.org/"), "https://www.gharchive.org/");
  for (const text of [
    "http://example.com/",
    "javascript:alert(1)",
    "data:text/html,hello",
    "https://user:secret@example.com/",
    "//example.com/",
    "example.com",
    "",
  ]) {
    assert.equal(safeHttpsUrl(text), null, text);
  }
});

describe("the answer", () => {
  // The feeds are called A, B, C and so on.
  const cases = [
    [["healthy", "broken", "healthy"], "Right now, B is broken.", "A and C look healthy."],
    [["broken", "healthy", "broken"], "Right now, A and C are broken.", "B looks healthy."],
    [["broken", "broken", "broken"], "Right now, all 3 feeds are broken.", ""],
    [
      ["healthy", "suspicious", "unknown", "broken"],
      "Right now, D is broken.",
      "B looks suspicious. C has no recent check. A looks healthy.",
    ],
    [
      ["healthy", "unknown", "unknown"],
      "Right now, B and C have no recent check.",
      "A looks healthy.",
    ],
    [
      ["broken", "broken", "broken", "broken", "healthy"],
      "Right now, 4 of 5 feeds are broken.",
      "E looks healthy.",
    ],
    [["healthy", "healthy", "healthy"], "Right now, all 3 feeds look healthy.", ""],
    [["healthy", "healthy"], "Right now, both feeds look healthy.", ""],
    [["broken"], "Right now, A is broken.", ""],
    [["unknown", "unknown"], "Right now, we don’t know.", "No feed has a recent check."],
  ];
  for (const [statuses, headline, rest] of cases) {
    test(statuses.join(", "), () => {
      const result = answer(feedsWith(...statuses), false);
      assert.deepEqual([result.headline, result.rest], [headline, rest]);
    });
  }

  test("old results never claim to describe now", () => {
    const { worst, headline, rest } = answer(feedsWith("broken", "healthy", "healthy"), true);
    assert.equal(worst, "unknown");
    assert.equal(headline, "Right now, we don’t know.");
    assert.equal(rest, "When the monitor last ran, A was broken. B and C looked healthy.");
  });

  test("a result that has become too old no longer counts, even if the monitor just ran", () => {
    const feeds = [
      { id: "old", status: "healthy", last_hour: hoursBefore(6), valid_until: hoursBefore(1) },
      { id: "new", status: "broken", last_hour: hoursBefore(1), valid_until: hoursBefore(0) },
      { id: "never", status: "unknown", last_hour: null, valid_until: null, summary: "Never" },
    ];
    const now = currentFeeds(feeds, NOON);
    assert.deepEqual(now.map(({ status }) => status), ["unknown", "broken", "unknown"]);
    assert.match(now[0].summary, /^The newest result is about 31 Dec 2026, 06:00 UTC/);
    assert.equal(now[2], feeds[2]);
    assert.equal(currentFeeds(feeds, NOON + 1000)[1].status, "unknown");
  });
});

describe("time", () => {
  test("relative time uses the right unit and plural", () => {
    const cases = [
      [0, "just now"],
      [59, "just now"],
      [60, "1 minute ago"],
      [12 * 60 + 59, "12 minutes ago"],
      [119 * 60, "119 minutes ago"],
      [120 * 60, "2 hours ago"],
      [150 * 60, "3 hours ago"],
      [47 * 3600, "47 hours ago"],
      [48 * 3600, "2 days ago"],
      [10 * 86400, "10 days ago"],
    ];
    for (const [seconds, expected] of cases) {
      assert.equal(relativeTime("2026-12-31T12:00:00Z", NOON + seconds * 1000), expected);
    }
  });

  test("a slow visitor clock is forgiven, a wrong one makes no claim", () => {
    assert.equal(relativeTime("2026-12-31T12:00:00Z", NOON - 60_000), "just now");
    assert.equal(relativeTime("2026-12-31T12:00:00Z", NOON - HOUR), "");
  });

  test("the page is old only after stale_after, not at it", () => {
    const status = { stale_after: "2026-12-31T12:00:00Z" };
    assert.equal(isStale(status, NOON), false);
    assert.equal(isStale(status, NOON + 1), true);
  });

  test("the monitor is only called late if this page was able to look", () => {
    const late = oldNotice("2026-12-31T12:00:00Z", "");
    assert.deepEqual(late, [
      "This monitor is late.",
      "It should have reported again by 31 Dec 2026, 12:00 UTC.",
    ]);
    const offline = oldNotice("2026-12-31T12:00:00Z", "the server could not be reached");
    assert.deepEqual(offline, [
      "These results are old.",
      "Newer ones could not be loaded: the server could not be reached.",
    ]);
  });

  test("times are always written in UTC", () => {
    assert.equal(formatMoment("2026-01-05T04:07:59Z"), "5 Jan 2026, 04:07 UTC");
  });
});

describe("numbers", () => {
  test("share of the usual amount", () => {
    const cases = [
      [0, "0%"],
      [0.004, "under 1%"],
      [0.0195, "2%"],
      [0.996, "100%"],
      [1.996, "200%"],
      [2, "2 times"],
      [4.21, "4.2 times"],
    ];
    for (const [ratio, expected] of cases) assert.equal(shareOfUsual(ratio)[0], expected);
  });

  test("one is singular, everything else is plural", () => {
    assert.equal(plural(1, "minute"), "1 minute");
    assert.equal(plural(0, "minute"), "0 minutes");
    assert.equal(plural(1234, "event"), "1,234 events");
    assert.equal(countUnit(1, "events per hour"), "event per hour");
    assert.equal(countUnit(1, "earthquakes in 24 hours"), "earthquake in 24 hours");
    assert.equal(countUnit(0, "events per hour"), "events per hour");
  });

  test("the axis starts at zero and always covers the largest value", () => {
    assert.deepEqual(axisTicks(165_161), [0, 50_000, 100_000, 150_000, 200_000]);
    assert.deepEqual(axisTicks(200_000), [0, 50_000, 100_000, 150_000, 200_000]);
    assert.deepEqual(axisTicks(0), [0, 1]);
    for (const max of [1, 3, 9, 10, 99, 1_001, 2_637, 7_777_777]) {
      const ticks = axisTicks(max);
      assert.ok(ticks[0] === 0 && ticks.at(-1) >= max && ticks.length <= 6, `${max}: ${ticks}`);
    }
  });
});

describe("feeds", () => {
  test("worst first, and equal feeds keep the order of the file", () => {
    const feeds = feedsWith("healthy", "unknown", "suspicious", "broken", "healthy");
    assert.deepEqual(sortFeeds(feeds).map((feed) => feed.id), ["f3", "f2", "f1", "f0", "f4"]);
    assert.equal(feeds[0].id, "f0", "the original list was changed");
  });

  test("labels stop sounding current once the page is old", () => {
    assert.equal(statusLabel("broken", false), "Broken");
    assert.equal(statusLabel("broken", true), "Was broken");
    assert.equal(statusLabel("unknown", true), "Unknown");
  });

  test("checks are counted in full", () => {
    const checks = (...results) => results.map((result) => ({ result }));
    assert.equal(checksSummary(checks("pass", "fail", "warn")), "3 checks: 1 failed, 1 gave a warning, 1 passed");
    assert.equal(checksSummary(checks("fail", "not_measured", "not_measured")), "3 checks: 1 failed, 2 not measured");
    assert.equal(checksSummary(checks("pass", "pass")), "2 checks: all passed");
    assert.equal(checksSummary([]), "No checks have run yet");
  });
});

describe("the hourly strip", () => {
  const entry = (hours, status, record_count) => ({ hour: hoursBefore(hours), status, record_count });
  const history = [
    entry(9, "healthy", 100), // Older than the strip, so it must not appear.
    entry(4, "healthy", 100),
    entry(3, "broken", null),
    entry(1, "broken", 1),
  ];
  const cells = buildStrip(history, NOON + 20 * 60_000, 5);

  test("hours nobody checked stay visible as gaps", () => {
    assert.deepEqual(cells.map((cell) => cell.status), ["healthy", "broken", null, "broken", null]);
    assert.equal(cells.at(-1).time, NOON);
    assert.equal(stripSummary(cells), "Last 5 hours: 2 broken, 1 healthy, 1 with no result, 1 not out yet.");
  });

  test("hours before the first check are not blamed on anyone, but a long silence is", () => {
    const quiet = buildStrip([entry(6, "healthy", 1), entry(4, "healthy", 1)], NOON, 10);
    assert.equal(
      stripSummary(quiet),
      "Last 10 hours: 2 healthy, 5 with no result, 3 from before our first check.",
    );
  });

  test("a strip without results says so", () => {
    const empty = buildStrip([], NOON, 48);
    assert.equal(stripSummary(empty), "No results in the last 48 hours.");
    assert.equal(tracePath(empty, stripTop(empty, null)), "");
  });

  test("an hour reads as a sentence", () => {
    const read = (index) => describeHour(cells[index], "events per hour");
    assert.equal(read(0), "31 Dec, 08:00 UTC: 100 events per hour, healthy");
    assert.equal(read(1), "31 Dec, 09:00 UTC: broken, nothing counted");
    assert.equal(read(2), "31 Dec, 10:00 UTC: no result");
    assert.equal(read(3), "31 Dec, 11:00 UTC: 1 event per hour, broken");
  });

  test("the pen lifts over missing counts instead of joining across them", () => {
    const counts = [50, 100, null, 0, null].map((count) => ({ count }));
    assert.equal(tracePath(counts, 100), "M0.5 50h0L1.5 0M3.5 100h0");
  });

  test("the scale leaves room above both the usual line and the highest count", () => {
    assert.equal(stripTop([{ count: 10 }], 100), 135);
    assert.ok(stripTop([{ count: 400 }], 100) > 400);
    assert.equal(stripTop([{ count: 0 }, { count: null }], null), 1);
  });
});

describe("incidents", () => {
  const incident = (started_at, ended_at, started_before_history = false, end_is_known = true) => ({
    started_at,
    ended_at,
    end_is_known,
    started_before_history,
  });

  test("open ones come first, then the newest", () => {
    const list = [
      incident("2026-12-30T00:00:00Z", "2026-12-30T04:00:00Z"),
      incident("2026-12-20T00:00:00Z", null),
      incident("2026-12-31T00:00:00Z", "2026-12-31T02:00:00Z"),
    ];
    assert.deepEqual(sortIncidents(list), [list[1], list[2], list[0]]);
  });

  test("periods", () => {
    const start = "2026-12-28T03:00:00Z";
    const cases = [
      [incident(start, null), "Since 28 Dec 2026, 03:00 UTC"],
      [incident(start, null, true), "Since 28 Dec 2026, 03:00 UTC or earlier"],
      [incident(start, "2026-12-28T07:00:00Z"), "28 Dec 2026, 03:00 to 07:00 UTC"],
      [
        incident(start, "2026-12-29T07:00:00Z"),
        "28 Dec 2026, 03:00 UTC to 29 Dec 2026, 07:00 UTC",
      ],
      [
        incident(start, "2026-12-28T07:00:00Z", false, false),
        "28 Dec 2026, 03:00 UTC to at least 28 Dec 2026, 07:00 UTC, when we lost track of it",
      ],
      [
        incident(start, "2026-12-28T07:00:00Z", true),
        "From 28 Dec 2026, 03:00 UTC or earlier to 28 Dec 2026, 07:00 UTC",
      ],
    ];
    for (const [item, expected] of cases) assert.equal(incidentPeriod(item), expected);
  });
});

describe("the weekly samples", () => {
  const WEEK = 7 * 24 * HOUR;
  const start = Date.parse("2025-12-31T15:00:00Z");
  const sample = (week, record_count, push_count = 0) => ({
    hour: new Date(start + week * WEEK).toISOString().replace(".000", ""),
    record_count,
    push_count,
  });
  /** A year of weekly samples with one level at the start and another at the end. */
  const year = (before, after, pushesBefore = 0, pushesAfter = 0) =>
    Array.from({ length: 53 }, (_, week) =>
      week < 26 ? sample(week, before, pushesBefore) : sample(week, after, pushesAfter),
    );
  const title = (samples) => archiveStory(samples).title;

  test("the title follows the data, whichever way it goes", () => {
    const cases = [
      [100_000, 3_000, "97% fewer events than"],
      [100_000, 100, "over 99% fewer events than"],
      [100_000, 98_000, "about as many events as"],
      [100_000, 130_000, "30% more events than"],
      [100_000, 240_000, "2.4 times as many events as"],
      [100_000, 0, "no events, unlike"],
    ];
    for (const [before, after, words] of cases) {
      assert.equal(
        title(year(before, after)),
        `By 30 Dec 2026, GH Archive’s weekly samples held ${words} those from 11 months earlier`,
      );
    }
  });

  test("one odd hour at the end does not write the headline", () => {
    const samples = year(100_000, 100_000);
    samples[52] = sample(52, 1_000);
    assert.match(title(samples), /25% fewer/);
  });

  test("it makes no comparison without enough samples or a starting level", () => {
    const plain = { title: "GH Archive, one sampled hour a week", notes: [] };
    assert.deepEqual(archiveStory([]), plain);
    assert.deepEqual(archiveStory([sample(0, 100_000)]), plain);
    assert.deepEqual(archiveStory(year(100_000, 5_000).slice(0, 7)), plain);
    assert.deepEqual(archiveStory(year(0, 5_000)), plain);
  });

  test("push shares never round a few pushes down to none", () => {
    const [few] = archiveStory(year(100_000, 1_000, 62_000, 1)).notes;
    const [none] = archiveStory(year(100_000, 1_000, 62_000, 0)).notes;
    assert.equal(few, "Pushes made up 62% of events in the first 4 samples and under 1% in the last 4.");
    assert.match(none, /and none in the last 4\.$/);
  });

  test("columns sit by date, so a missing week leaves a gap", () => {
    const [first, second, afterGap] = columnPositions([sample(0, 1), sample(1, 1), sample(3, 1)]);
    assert.deepEqual([first.left, second.left, afterGap.left], [0, 25, 75]);
    assert.equal(afterGap.left + afterGap.width, 100);
    assert.deepEqual(columnPositions([sample(0, 1)]), [{ left: 0, width: 100 }]);
  });

  test("month labels skip a first month too short to hold one", () => {
    const ticks = monthTicks(year(1, 1));
    assert.deepEqual(ticks[0], { index: 1, month: "Jan", year: "2026", major: true });
    assert.deepEqual(ticks.map((tick) => tick.year).filter(Boolean), ["2026"]);
    assert.equal(ticks.length, 12);
  });

  test("a sample reads as a sentence", () => {
    assert.equal(
      describeSample(sample(52, 2_637, 1)),
      "30 Dec 2026, 15:00 UTC: 2,637 events, 1 of them a push",
    );
    assert.match(describeSample(sample(52, 1, 0)), /: 1 event, 0 of them pushes$/);
  });
});

describe("the evidence", () => {
  test("the comparison with GitHub's own events is in whole words and exact counts", () => {
    const capture = { watched_from: "2026-12-31T13:50:00Z", published: 1600, archived: 40 };
    assert.match(captureNote(capture), /noted 1,600 recent events\. .* have 3% of them \(40\)\.$/);
    assert.match(captureNote({ ...capture, archived: 0 }), /have none of them \(0\)\.$/);
    assert.equal(captureNote(null), "");
  });

  test("the fault test shows its misses and its false alarms", () => {
    const healthy = { tried: 200, broken: 0, suspicious: 0, healthy: 200 };
    const fault = { label: "Half is lost", tried: 36, broken: 0, suspicious: 28, healthy: 8 };
    const { summary, rows } = faultTest({ healthy, faults: [fault] });
    assert.equal(summary, "It raised no false alarm in 200 healthy samples.");
    assert.deepEqual(rows[0].cells, ["–", "78%", "22%"]);
    const { broken, suspicious, missed } = rows[0].shares;
    assert.equal(broken, 0);
    assert.equal(broken + suspicious + missed, 1);
    const nervous = { ...healthy, suspicious: 1, healthy: 199 };
    assert.match(faultTest({ healthy: nervous, faults: [] }).summary, /raised 1 false alarm in/);
  });
});

describe("the recorder", () => {
  const cell = (status, count) => ({ time: NOON, status, count });

  test("what is missing reaches from the count up to the usual line", () => {
    const [area] = missingAreas([cell("broken", 25)], 100, 200);
    assert.deepEqual(area, { index: 0, status: "broken", y: 50, height: 37.5 });
  });

  test("nothing is shaded where nothing is known to be missing", () => {
    const hours = [cell("healthy", 90), cell(null, null), cell("broken", null), cell("broken", 120)];
    assert.deepEqual(missingAreas(hours, 100, 200), []);
    assert.deepEqual(missingAreas([cell("broken", 25)], null, 200), []);
  });

  test("a reading compares the count with the usual one, if there is one", () => {
    const unit = "events per hour";
    const read = (count, usual) => reading({ count, usual, unit });
    assert.deepEqual(read(25, 100), ["25%", "of the usual amount: 25 events per hour"]);
    assert.deepEqual(read(0, 100), ["0%", "of the usual amount: 0 events per hour"]);
    assert.deepEqual(read(1, null), ["1", "event per hour"]);
    assert.deepEqual(read(null, 100), ["–", "nothing counted"]);
  });
});
