import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { traceTurns } from "../src/lib/anyjob-trace.ts";
import { confirmMs, initialTurn, stepTurn } from "../src/lib/anyjob-turn.ts";

const DONE = "I moved the service to Postgres.";
const speech = (at) => ({ type: "speech", at });
const silence = (at) => ({ type: "silence", at });
const partial = (at, text) => ({ type: "partial", at, text });
const words = (at, revision, text) => ({ type: "replyWords", at, revision, text });
const done = (at, revision) => ({ type: "replyDone", at, revision });
const spoken = (at) => ({ type: "spoken", at });
const stop = (at) => ({ type: "stop", at });

const prepare = (revision, text = DONE) => ({ type: "prepare", revision, text });
const abandon = (revision) => ({ type: "abandon", revision });
const commit = (revision) => ({ type: "commit", revision });
const speak = (revision, text) => ({ type: "speak", revision, text });
const stopSpeaking = (revision) => ({ type: "stopSpeaking", revision });

/** Replays events; returns the final state and every action, in order. */
function run(events, lists) {
  return events.reduce(
    ({ state, actions }, event) => {
      const step = stepTurn(Object.freeze(state), event, lists);
      return { state: step.state, actions: [...actions, ...step.actions] };
    },
    { state: initialTurn(), actions: [] },
  );
}
const act = (events, lists) => run(events, lists).actions;
/** The candidate stops at 1000. */
const answered = (text = DONE) => [speech(0), partial(900, text), silence(1000)];

describe("preparing", () => {
  test("prepares at 120 ms of silence and not before", () => {
    assert.deepEqual(act([...answered(), silence(1119)]), []);
    assert.deepEqual(act([...answered(), silence(1120), silence(1300)]), [prepare(1)]);
  });

  test("holds the reply until the commit", () => {
    const held = [...answered(), silence(1250), words(1300, 1, "What made you pick it? ")];
    assert.deepEqual(act(held), [prepare(1)]);
    assert.deepEqual(act([...held, silence(1450)]), [
      prepare(1), commit(1), speak(1, "What made you pick it?"),
    ]);
  });

  test("does nothing for silence before speech, or for sound with no words", () => {
    assert.deepEqual(act([silence(0), silence(5000)]), []);
    assert.deepEqual(act([speech(0), silence(100), silence(5000)]), []);
  });

  test("prepares when the transcript arrives after the silence", () => {
    assert.deepEqual(act([speech(0), silence(1000), silence(1300), partial(1350, DONE)]), [
      prepare(1),
    ]);
  });
});

describe("confirm time", () => {
  test("depends on how the text ends", () => {
    assert.equal(confirmMs(DONE), 450);
    assert.equal(confirmMs("I moved the service and"), 1000);
    assert.equal(confirmMs("I moved the service and..."), 1000);
    assert.equal(confirmMs("I moved the service,"), 1000);
    assert.equal(confirmMs("I moved the service, um"), 1000);
    assert.equal(confirmMs("I moved it, you know"), 1000);
    assert.equal(confirmMs("I moved the brand"), 450);
    assert.equal(confirmMs("Yes, I did"), 1600);
    assert.equal(confirmMs("I moved and"), 1600);
  });

  for (const [text, ms] of [[DONE, 450], ["I moved the service and", 1000], ["Yes.", 1600]]) {
    test(`commits "${text}" at ${ms} ms and not before`, () => {
      assert.deepEqual(act([...answered(text), silence(999 + ms)]), [prepare(1, text)]);
      assert.deepEqual(act([...answered(text), silence(1000 + ms)]), [
        prepare(1, text), commit(1),
      ]);
    });
  }

  test("takes another language's words, or none", () => {
    const text = "He trabajado con datos y";
    assert.equal(confirmMs(text), 450);
    assert.equal(confirmMs(text, { connecting: ["y"], fillers: [] }), 1000);
    assert.equal(confirmMs("I moved the service and", { connecting: [], fillers: [] }), 450);
    const lists = { connecting: ["y"], fillers: [] };
    assert.deepEqual(act([...answered(text), silence(1500)], lists), [prepare(1, text)]);
  });
});

describe("speech before the commit", () => {
  test("a thinking pause abandons once and answers the whole text", () => {
    const start = "I moved the service because";
    const whole = `${start} it was slow.`;
    assert.deepEqual(
      act([
        ...answered(start), silence(1900), speech(1950), speech(2000),
        partial(2900, whole), silence(3000), silence(3250), silence(3450),
      ]),
      [prepare(1, start), abandon(1), prepare(2, whole), commit(2)],
    );
  });

  test("a gap shorter than the prepare time abandons nothing", () => {
    const { state, actions } = run([...answered(), silence(1100), speech(1110)]);
    assert.deepEqual(actions, []);
    assert.equal(state.revision, 1);
  });

  test("drops the old reply and never speaks it", () => {
    const actions = act([
      ...answered(), silence(1250), words(1300, 1, "Old words that were held. "),
      speech(1449), words(1460, 1, "More of the old reply. "), done(1470, 1),
      silence(1500), silence(1750), words(1800, 1, "Still old. "),
      words(1810, 2, "Here is the new one. "), silence(1950),
    ]);
    assert.deepEqual(actions, [
      prepare(1), abandon(1), prepare(2), commit(2), speak(2, "Here is the new one."),
    ]);
  });

  test("a last-second correction in the transcript prepares again", () => {
    const fixed = "I moved the service to MySQL.";
    assert.deepEqual(
      act([
        ...answered(), silence(1250), words(1300, 1, "Why did you pick Postgres? "),
        partial(1440, fixed), silence(1450), words(1500, 2, "Why did you pick MySQL? "),
      ]),
      [prepare(1), abandon(1), prepare(2, fixed), commit(2), speak(2, "Why did you pick MySQL?")],
    );
  });

  test("new punctuation or capitals keep the prepared reply", () => {
    assert.deepEqual(
      act([...answered("i moved the service"), silence(1250), partial(1300, "I moved the service.")]),
      [prepare(1, "i moved the service")],
    );
  });
});

describe("speaking", () => {
  const committed = [...answered(), silence(1450)];
  const said = (events) =>
    act([...committed, ...events]).filter((a) => a.type === "speak").map((a) => a.text);

  test("speaks a first clause of at least 4 words, then sentences", () => {
    assert.deepEqual(
      said([
        words(1500, 1, "Right, so you moved it"), words(1510, 1, ", and it"),
        words(1520, 1, " held up, mostly."), words(1530, 1, " What broke first? And"),
        words(1540, 1, " why"), done(1550, 1),
      ]),
      ["Right, so you moved it,", "and it held up, mostly.", "What broke first?", "And why"],
    );
  });

  test("does not cut inside a name or a number", () => {
    assert.deepEqual(
      said([
        words(1500, 1, "You used it with Node."), words(1510, 1, "js 3."),
        words(1520, 1, "5, I think. "),
      ]),
      ["You used it with Node.js 3.5,", "I think."],
    );
  });

  test("commits once however long the silence lasts", () => {
    const actions = act([...committed, silence(2000), partial(2100, "late words"), silence(9000)]);
    assert.deepEqual(actions, [prepare(1), commit(1)]);
  });

  test("an interruption stops the voice at once, then listens", () => {
    const actions = act([
      ...committed, words(1500, 1, "Tell me more about that. "), speech(2000),
      words(2010, 1, "And another thing here. "), done(2020, 1), spoken(2030), speech(2050),
      partial(2900, "Sorry, I meant the other one."), silence(3000), silence(3450),
    ]);
    assert.deepEqual(actions, [
      prepare(1), commit(1), speak(1, "Tell me more about that."), stopSpeaking(1),
      prepare(2, "Sorry, I meant the other one."), commit(2),
    ]);
  });

  test("speech after the commit silences a reply that has not started", () => {
    assert.deepEqual(
      act([...committed, speech(1460), words(1500, 1, "Tell me more about that. ")]),
      [prepare(1), commit(1), stopSpeaking(1)],
    );
  });

  test("gives the floor back only when the reply is done and played", () => {
    const talking = [...committed, words(1500, 1, "Tell me more about that. "), spoken(2500)];
    assert.equal(run(talking).state.phase, "replying");
    assert.deepEqual(run([...talking, done(2600, 1)]).state, initialTurn(2));
    const early = [...committed, words(1500, 1, "Go on"), done(1510, 1)];
    assert.equal(run(early).state.phase, "replying");
    assert.deepEqual(run([...early, spoken(2000)]).state, initialTurn(2));
  });
});

describe("stop", () => {
  test("ends the turn from any phase and ignores what follows", () => {
    const later = [speech(5000), partial(5100, DONE), silence(5200), silence(9000), stop(9100)];
    assert.deepEqual(act([stop(0), ...later]), []);
    assert.deepEqual(act([...answered(), silence(1250), stop(1300), ...later]), [
      prepare(1), abandon(1),
    ]);
    assert.deepEqual(act([...answered(), silence(1450), stop(1500), ...later]), [
      prepare(1), commit(1), stopSpeaking(1),
    ]);
  });
});

describe("trace", () => {
  test("measures every step from the last sound", () => {
    assert.deepEqual(
      traceTurns([
        ...answered(), silence(1250), words(1400, 1, "What made"), silence(1450),
        words(1600, 1, " you pick it? "),
      ]),
      [{ revision: 1, prepareMs: 250, firstWordsMs: 400, commitMs: 450, firstSpeechMs: 600 }],
    );
  });

  test("leaves an abandoned revision uncommitted and times the next from its own silence", () => {
    assert.deepEqual(
      traceTurns([
        ...answered(), silence(1250), speech(1400), silence(2000), silence(2260),
        words(2300, 1, "Old. "), silence(2450), words(2500, 2, "Tell me a bit more. "),
      ]),
      [
        { revision: 1, prepareMs: 250, firstWordsMs: null, commitMs: null, firstSpeechMs: null },
        { revision: 2, prepareMs: 260, firstWordsMs: 500, commitMs: 450, firstSpeechMs: 500 },
      ],
    );
  });
});
