// Stateful loopback mock of `/interview/companion/*`. It keeps the contract's
// states and question numbers, and answers two fixed subjects.
const SOURCE = {
  id: "src-kafka",
  reference: "Résumé v3, submitted: Experience",
  quote: "Moved the ingestion jobs from cron to Kafka consumers",
  url: "/applications/a1",
};
/** What the fake decoder hears, one utterance after another. */
const HEARD = ["How have you used Kafka?", "What is your biggest weakness?"];
const EMPTY = {
  outline: [], star: [], protected: [], sources: [], beside: [], fill: [], unknown: [], followups: [], ask_back: null,
};

function suggestion(text) {
  if (/authorized/i.test(text)) {
    return {
      ...EMPTY, kind: "protected",
      protected: [{ label: "Work authorization", value: "F-1 OPT, valid to June 2028", url: "/profile" }],
      unknown: ["Only what is saved is shown. For anything else about your work authorization, answer yourself."],
    };
  }
  if (/kafka/i.test(text)) {
    return {
      ...EMPTY, kind: "evidence",
      outline: [{ lead: "Acme Labs, Software Intern", source_id: SOURCE.id }],
      sources: [SOURCE],
      followups: ["Why did you choose Kafka?"],
    };
  }
  if (/weakness/i.test(text)) {
    return {
      ...EMPTY, kind: "unknown",
      fill: ["Where it stands now."],
      unknown: ["No record says what your weaknesses are, so nothing here suggests one."],
    };
  }
  return {
    ...EMPTY, kind: "unknown",
    unknown: ["Nothing in your records matches this question. Say only what you know is true."],
    ask_back: "Could you say which part you would like me to cover?",
  };
}

const context = (applicationId) => ({
  application_id: applicationId,
  company: "Acme",
  role: "Platform Engineer",
  resume: "Résumé v3, submitted",
  items: [
    { key: "resume", label: "Submitted résumé", ready: true, detail: "Résumé v3, submitted." },
    { key: "prep_plan", label: "Prep plan", ready: false, detail: "None for this application." },
  ],
});

export function createCompanionHandler(now) {
  let sessions = new Map();
  let created = 0;
  let utterances = [];

  const summary = (held) => ({
    id: held.id, state: held.state, company: held.context.company, role: held.context.role,
    questions: held.questions.length, created_at: held.created_at,
  });

  async function handle(req, url, body, json) {
    if (!url.pathname.startsWith("/interview/companion")) return false;
    const refuse = (code, message, status) => json({ error: { code, message } }, status);
    const path = url.pathname.slice("/interview/companion".length);
    const [, , id, part, seqText] = path.split("/");

    if (path === "/readiness") {
      json({ ...context(url.searchParams.get("application_id")), resumes: [], plans: [] });
    } else if (path === "/sessions" && req.method === "GET") {
      const all = [...sessions.values()].reverse();
      json({
        unsaved: all.filter((held) => !held.saved).map(summary),
        saved: all.filter((held) => held.saved).map(summary),
      });
    } else if (path === "/sessions" && req.method === "POST") {
      if (body?.consent !== true) return refuse("invalid_request", "consent: required", 400), true;
      created += 1;
      const held = {
        id: `companion-${created}`, state: "active", saved: false, context: context(body.application_id),
        notes: body.notes, questions: [], created_at: now, stopped_at: null,
      };
      sessions.set(held.id, held);
      json(held, 201);
    } else if (part === "audio") {
      if (sessions.get(id)?.state !== "active") refuse("invalid_state", "The session is not active.", 409);
      else if (req.method === "GET") json({ model: "base", installed: true });
      else if (req.method === "PUT") {
        if (!utterances.includes(seqText)) utterances = [...utterances, seqText];
        const text = HEARD[utterances.indexOf(seqText) % HEARD.length];
        json({ seq: Number(url.searchParams.get("seq")), text });
      } else json(null, 204);
    } else if (req.method === "DELETE") {
      sessions.delete(id);
      json(null, 204);
    } else if (!sessions.has(id)) {
      refuse("not_found", "No such session.", 404);
    } else if (req.method === "GET") {
      json(sessions.get(id));
    } else if (part === "questions") {
      const seq = Number(seqText);
      // A slow answer, so a test can ask something newer before it arrives.
      if (/slow/i.test(body.text)) await new Promise((done) => setTimeout(done, 1500));
      const held = sessions.get(id);
      const newest = held?.questions.at(-1)?.seq ?? 0;
      if (held?.state !== "active" || seq < newest) {
        return refuse("invalid_state", "A newer question has replaced this one.", 409), true;
      }
      const question = { seq, text: body.text, origin: body.origin, suggestion: suggestion(body.text) };
      sessions.set(id, { ...held, questions: [...held.questions.filter((asked) => asked.seq < seq), question] });
      json(question);
    } else {
      const held = sessions.get(id);
      const change = {
        pause: { state: "paused" }, resume: { state: "active" },
        stop: { state: "stopped", stopped_at: now }, save: { saved: true },
      }[part];
      sessions.set(id, { ...held, ...change });
      json(sessions.get(id));
    }
    return true;
  }

  return { handle, reset: () => { sessions = new Map(); created = 0; utterances = []; } };
}
