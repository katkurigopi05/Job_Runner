import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { traceTurns } from "../src/lib/anyjob-trace.ts";
import {
  CONFIRM_FINISHED_MS,
  CONFIRM_SHORT_MS,
  CONFIRM_UNFINISHED_MS,
  PREPARE_MS,
  confirmMs,
  initialTurn,
  stepTurn,
} from "../src/lib/anyjob-turn.ts";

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
const ready = (revision, text) => ({ type: "ready", revision, text });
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
const PAUSE_AT = 1000;
const FINISH_AT = PAUSE_AT + CONFIRM_FINISHED_MS;
const answered = (text = DONE) => [speech(0), partial(900, text), silence(PAUSE_AT)];

describe("preparing", () => {
  test("prepares at the prepare threshold and not before", () => {
    assert.deepEqual(act([...answered(), silence(PAUSE_AT + PREPARE_MS - 1)]), []);
    assert.deepEqual(act([...answered(), silence(PAUSE_AT + PREPARE_MS), silence(1300)]), [prepare(1)]);
  });

  test("holds the reply until the commit", () => {
    const held = [...answered(), silence(1250), words(1300, 1, "What made you pick it? ")];
    assert.deepEqual(act(held), [prepare(1), ready(1, "What made you pick it?")]);
    assert.deepEqual(act([...held, silence(FINISH_AT)]), [
      prepare(1), ready(1, "What made you pick it?"), commit(1), speak(1, "What made you pick it?"),
    ]);
  });

  test("readies only the first clause and only before the commit", () => {
    const first = "What made you pick it?";
    const second = "How did it go?";
    assert.deepEqual(act([
      ...answered(), silence(PAUSE_AT + PREPARE_MS),
      words(1300, 1, first), words(1310, 1, ` ${second} `), done(1320, 1),
      silence(FINISH_AT - 1), silence(FINISH_AT),
    ]), [prepare(1), ready(1, first), commit(1), speak(1, first), speak(1, second)]);

    assert.deepEqual(act([
      ...answered(), silence(FINISH_AT), words(FINISH_AT + 10, 1, `${first} `), done(FINISH_AT + 20, 1),
    ]), [prepare(1), commit(1), speak(1, first)]);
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
    assert.equal(confirmMs(DONE), CONFIRM_FINISHED_MS);
    assert.equal(confirmMs("I moved the service and"), CONFIRM_UNFINISHED_MS);
    assert.equal(confirmMs("I moved the service and..."), CONFIRM_UNFINISHED_MS);
    assert.equal(confirmMs("I moved the service,"), CONFIRM_UNFINISHED_MS);
    assert.equal(confirmMs("I moved the service, um"), CONFIRM_UNFINISHED_MS);
    assert.equal(confirmMs("I moved it, you know"), CONFIRM_UNFINISHED_MS);
    assert.equal(confirmMs("I had skipped one check, though."), CONFIRM_FINISHED_MS);
    assert.equal(confirmMs("I moved the brand"), CONFIRM_FINISHED_MS);
    assert.equal(confirmMs("Yes, I did"), CONFIRM_SHORT_MS);
    assert.equal(confirmMs("I moved and"), CONFIRM_SHORT_MS);
  });

  for (const [text, ms] of [
    [DONE, CONFIRM_FINISHED_MS],
    ["I moved the service and", CONFIRM_UNFINISHED_MS],
    ["Yes.", CONFIRM_SHORT_MS],
  ]) {
    test(`commits "${text}" at ${ms} ms and not before`, () => {
      assert.deepEqual(act([...answered(text), silence(PAUSE_AT + ms - 1)]), [prepare(1, text)]);
      assert.deepEqual(act([...answered(text), silence(PAUSE_AT + ms)]), [
        prepare(1, text), commit(1),
      ]);
    });
  }

  test("takes another language's words, or none", () => {
    const text = "He trabajado con datos y";
    assert.equal(confirmMs(text), CONFIRM_FINISHED_MS);
    assert.equal(confirmMs(text, { connecting: ["y"], fillers: [] }), CONFIRM_UNFINISHED_MS);
    assert.equal(confirmMs("I moved the service and", { connecting: [], fillers: [] }), CONFIRM_FINISHED_MS);
    const lists = { connecting: ["y"], fillers: [] };
    assert.deepEqual(act([...answered(text), silence(FINISH_AT)], lists), [prepare(1, text)]);
  });
});

describe("speech before the commit", () => {
  test("a thinking pause abandons once and answers the whole text", () => {
    const start = "I moved the service because";
    const whole = `${start} it was slow.`;
    const resumedAt = PAUSE_AT + CONFIRM_UNFINISHED_MS - 50;
    const nextPauseAt = resumedAt + 1050;
    assert.deepEqual(
      act([
        ...answered(start), silence(resumedAt - 50), speech(resumedAt), speech(resumedAt + 50),
        partial(nextPauseAt - 100, whole), silence(nextPauseAt),
        silence(nextPauseAt + PREPARE_MS), silence(nextPauseAt + CONFIRM_FINISHED_MS),
      ]),
      [prepare(1, start), abandon(1), prepare(2, whole), commit(2)],
    );
  });

  test("a gap shorter than the prepare time abandons nothing", () => {
    const { state, actions } = run([...answered(), silence(PAUSE_AT + PREPARE_MS - 20), speech(PAUSE_AT + PREPARE_MS - 10)]);
    assert.deepEqual(actions, []);
    assert.equal(state.revision, 1);
  });

  test("drops a readied clause when the candidate resumes and never speaks it", () => {
    const oldClause = "Old words that were held.";
    const newClause = "Here is the new one.";
    const nextPauseAt = FINISH_AT + 50;
    const actions = act([
      ...answered(), silence(PAUSE_AT + PREPARE_MS), words(1300, 1, `${oldClause} `),
      speech(FINISH_AT - 1), words(FINISH_AT + 10, 1, "More of the old reply. "), done(FINISH_AT + 20, 1),
      silence(nextPauseAt), silence(nextPauseAt + PREPARE_MS),
      words(nextPauseAt + PREPARE_MS + 10, 1, "Still old. "),
      words(nextPauseAt + PREPARE_MS + 20, 2, `${newClause} `),
      silence(nextPauseAt + CONFIRM_FINISHED_MS),
    ]);
    assert.deepEqual(actions, [
      prepare(1), ready(1, oldClause), abandon(1),
      prepare(2), ready(2, newClause), commit(2), speak(2, newClause),
    ]);
  });

  test("a last-second correction in the transcript prepares again", () => {
    const fixed = "I moved the service to MySQL.";
    const oldClause = "Why did you pick Postgres?";
    const newClause = "Why did you pick MySQL?";
    assert.deepEqual(
      act([
        ...answered(), silence(PAUSE_AT + PREPARE_MS), words(1300, 1, `${oldClause} `),
        partial(FINISH_AT - 10, fixed), silence(FINISH_AT), words(FINISH_AT + 50, 2, `${newClause} `),
      ]),
      [prepare(1), ready(1, oldClause), abandon(1), prepare(2, fixed), commit(2), speak(2, newClause)],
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
  const committed = [...answered(), silence(FINISH_AT)];
  const said = (events) =>
    act([...committed, ...events]).filter((a) => a.type === "speak").map((a) => a.text);

  test("speaks a first clause of at least 4 words, then sentences", () => {
    assert.deepEqual(
      said([
        words(FINISH_AT + 50, 1, "Right, so you moved it"), words(FINISH_AT + 60, 1, ", and it"),
        words(FINISH_AT + 70, 1, " held up, mostly."), words(FINISH_AT + 80, 1, " What broke first? And"),
        words(FINISH_AT + 90, 1, " why"), done(FINISH_AT + 100, 1),
      ]),
      ["Right, so you moved it,", "and it held up, mostly.", "What broke first?", "And why"],
    );
  });

  test("does not cut inside a name or a number", () => {
    assert.deepEqual(
      said([
        words(FINISH_AT + 50, 1, "You used it with Node."), words(FINISH_AT + 60, 1, "js 3."),
        words(FINISH_AT + 70, 1, "5, I think. "),
      ]),
      ["You used it with Node.js 3.5,", "I think."],
    );
  });

  test("commits once however long the silence lasts", () => {
    const actions = act([...committed, silence(FINISH_AT + 550), partial(FINISH_AT + 650, "late words"), silence(FINISH_AT + 7500)]);
    assert.deepEqual(actions, [prepare(1), commit(1)]);
  });

  test("an interruption stops the voice at once, then listens", () => {
    const nextPauseAt = FINISH_AT + 1550;
    const actions = act([
      ...committed, words(FINISH_AT + 50, 1, "Tell me more about that. "), speech(FINISH_AT + 550),
      words(FINISH_AT + 560, 1, "And another thing here. "), done(FINISH_AT + 570, 1), spoken(FINISH_AT + 580), speech(FINISH_AT + 600),
      partial(FINISH_AT + 1450, "Sorry, I meant the other one."), silence(nextPauseAt), silence(nextPauseAt + CONFIRM_FINISHED_MS),
    ]);
    assert.deepEqual(actions, [
      prepare(1), commit(1), speak(1, "Tell me more about that."), stopSpeaking(1),
      prepare(2, "Sorry, I meant the other one."), commit(2),
    ]);
  });

  test("speech after the commit silences a reply that has not started", () => {
    assert.deepEqual(
      act([...committed, speech(FINISH_AT + 10), words(FINISH_AT + 50, 1, "Tell me more about that. ")]),
      [prepare(1), commit(1), stopSpeaking(1)],
    );
  });

  test("gives the floor back only when the reply is done and played", () => {
    const talking = [...committed, words(FINISH_AT + 50, 1, "Tell me more about that. "), spoken(FINISH_AT + 1050)];
    assert.equal(run(talking).state.phase, "replying");
    assert.deepEqual(run([...talking, done(FINISH_AT + 1150, 1)]).state, initialTurn(2));
    const early = [...committed, words(FINISH_AT + 50, 1, "Go on"), done(FINISH_AT + 60, 1)];
    assert.equal(run(early).state.phase, "replying");
    assert.deepEqual(run([...early, spoken(FINISH_AT + 550)]).state, initialTurn(2));
  });
});

describe("stop", () => {
  test("ends the turn from any phase and ignores what follows", () => {
    const later = [speech(5000), partial(5100, DONE), silence(5200), silence(9000), stop(9100)];
    assert.deepEqual(act([stop(0), ...later]), []);
    assert.deepEqual(act([...answered(), silence(1250), stop(1300), ...later]), [
      prepare(1), abandon(1),
    ]);
    assert.deepEqual(act([...answered(), silence(FINISH_AT), stop(FINISH_AT + 50), ...later]), [
      prepare(1), commit(1), stopSpeaking(1),
    ]);
  });
});

describe("trace", () => {
  test("measures every step from the last sound", () => {
    assert.deepEqual(
      traceTurns([
        ...answered(), silence(PAUSE_AT + 250), words(PAUSE_AT + 400, 1, "What made"), silence(FINISH_AT),
        words(FINISH_AT + 150, 1, " you pick it? "),
      ]),
      [{ revision: 1, prepareMs: 250, firstWordsMs: 400, commitMs: CONFIRM_FINISHED_MS, firstSpeechMs: CONFIRM_FINISHED_MS + 150 }],
    );
  });

  test("leaves an abandoned revision uncommitted and times the next from its own silence", () => {
    const nextPauseAt = 2000;
    const nextCommitAt = nextPauseAt + CONFIRM_FINISHED_MS;
    assert.deepEqual(
      traceTurns([
        ...answered(), silence(PAUSE_AT + 250), speech(1400), silence(nextPauseAt), silence(nextPauseAt + 260),
        words(nextPauseAt + 300, 1, "Old. "), silence(nextCommitAt),
        words(nextCommitAt + 50, 2, "Tell me a bit more. "),
      ]),
      [
        { revision: 1, prepareMs: 250, firstWordsMs: null, commitMs: null, firstSpeechMs: null },
        { revision: 2, prepareMs: 260, firstWordsMs: CONFIRM_FINISHED_MS + 50, commitMs: CONFIRM_FINISHED_MS, firstSpeechMs: CONFIRM_FINISHED_MS + 50 },
      ],
    );
  });
});
