"use client";

import Link from "next/link";
import { PROVIDERS } from "./assistant-providers";
import { countedMatches } from "@/lib/chat-counts";
import { useEffect, useRef, useState } from "react";
import { ThinkingOrb } from "thinking-orbs";

import { AssistantChart, type Chart } from "@/components/assistant-chart";
import { EditQuestion, TurnActions } from "@/components/assistant-turn-actions";
import { KaggleConnection } from "@/components/kaggle-connection";
import { AssistantPrompts } from "@/components/assistant-prompts";
import { AssistantRecents, useRecents } from "@/components/assistant-recents";
import { ReplyText } from "@/components/reply-text";
import { CITATION_LINK, POSTING_LINK } from "@/lib/external";
import { historyFrom } from "@/lib/chat-history";
import { newChatId } from "@/lib/chat-recents";
import { readFrames } from "@/lib/chat-stream";
import { AssistantEvidence } from "@/components/assistant-evidence";
import { gapsOf, type GapEvidence } from "@/lib/gap-evidence";
import { PostingLink } from "@/components/assistant-posting-link";

/**
 * A posting retrieved for a question. `cited` is read out of the reply. The
 * label is what the model was told to cite ("P1"); it is empty for a match
 * that was listed for the owner without being shown to the model.
 */
interface Source {
  label: string;
  posting_id: string;
  title: string;
  company: string | null;
  location?: string | null;
  cited: boolean;
  /** The kind of role the title names ("AI engineer"), when a role was asked for. */
  kind?: string | null;
  listing_count?: number;
  locations?: string[];
}

/** One kind of title within the role asked for, and how many postings carry it. */
interface Kind {
  label: string;
  count: number;
}

/** A neighbouring role, with the feed's filter value for it. */
interface RelatedRole {
  label: string;
  filter: string;
}

interface PostingShare {
  matching: number;
  open_total: number;
  percentage: number | null;
  scope: string;
}

const MORE_PAGE = 10;

/** The two buttons under the list: the next page, and everything at once. */
const MORE_BUTTON =
  "rounded-lg border border-rule px-3 py-1 text-xs text-ink-soft transition-colors hover:border-ink-soft hover:text-ink focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ink-soft";

/** How many kinds the summary names before it says "and N more". */
const KINDS_NAMED = 8;

interface WebSource {
  title: string;
  url: string;
}

interface Turn {
  role: "you" | "assistant";
  text: string;
  provider?: string;
  model?: string;
  /** False when the context for this turn left the machine. */
  local?: boolean;
  /** Whether recruiter mail was actually in that turn's context. */
  sharedMail?: boolean;
  /** Whether any was read into it. Sent back with the exchange as history. */
  mailInContext?: boolean;
  webSources?: WebSource[];
  webNotice?: string | null;
  sources?: Source[];
  /** Matches after `sources`, in order: found, listed, never shown to the model. */
  more?: Source[];
  /** The kind of job the question named, and how many open postings are one. */
  matchedRole?: string | null;
  matchedTotal?: number | null;
  postingsShare?: PostingShare | null;
  matchedTerm?: string | null;
  matchedCompanies?: string[];
  companiesTotal?: number | null;
  /** The feed's role filter value for that kind, when there is exactly one. */
  matchedRoleFilter?: string | null;
  /** That role's kinds of title with their counts, the one that was typed first. */
  kinds?: Kind[];
  /** Neighbouring roles to look at next. Their postings are not in this answer. */
  relatedRoles?: RelatedRole[];
  /** Words looked for in titles, as typed ("AI"), when titles were what was searched. */
  titleWords?: string[];
  /** Titles of a role named with those words that lack them: listed after, not in `matchedTotal`. */
  relatedTotal?: number;
  /** Open postings the search covered, and the ones it could not reach. */
  searched?: number;
  unsearchable?: number;
  postingsScope?: "open_postings" | "top_matches";
  retrievalMethod?: "standard" | "graph";
  retrievalDetails?: string | null;
  /** The jobs and projects behind each recurring gap. Absent from older saved answers. */
  gapEvidence?: GapEvidence[];
  /** Labels the answer cites that were never among its sources: "P7" over five. */
  unsupportedCitations?: string[];
  /** A chart the API drew from the database for a chart request. No model wrote it. */
  chart?: Chart | null;
}

const LINK =
  "text-ink-soft underline-offset-2 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ink-soft";

/** Consecutive matches of one kind, in the order they arrived. */
function groupByKind(items: Source[]): Array<{ kind: string; items: Source[] }> {
  const groups: Array<{ kind: string; items: Source[] }> = [];
  for (const item of items) {
    const kind = item.kind ?? "other titles";
    const last = groups[groups.length - 1];
    if (last && last.kind === kind) last.items.push(item);
    else groups.push({ kind, items: [item] });
  }
  return groups;
}

/**
 * The matches that did not fit in the answer, ten at a time or all at once.
 *
 * Every one the search found is here (2026-11-02): the owner asked for every
 * posting, and 892 software titles had stopped at the first 105.
 *
 * Five postings fit in a prompt. Asked for "jobs with job types AI engineer",
 * the assistant showed three and there were sixty-one, with nothing on screen
 * saying so. These are the rest, in the search's order, revealed a page at a
 * time so a long list does not bury the conversation. They were never shown to
 * the model, which is why they carry no citation label.
 *
 * When the question named a role they are laid out like a dictionary: each
 * kind of title is a heading with its postings under it, the kind that was
 * typed first. One role is several kinds to the person reading. "AI engineer"
 * and "machine learning engineer" share a row in the role table, and their
 * postings ask for different things (LLMs and TypeScript against PyTorch and
 * TensorFlow), so a single run-together list would hide the difference the
 * question was asking about.
 */
function MoreMatches({ turn }: { turn: Turn }) {
  const more = turn.more ?? [];
  const kinds = turn.kinds ?? [];
  const related = turn.relatedRoles ?? [];
  const [visible, setVisible] = useState(MORE_PAGE);
  if (more.length === 0 && kinds.length === 0 && !turn.matchedTerm && !turn.matchedCompanies?.length) return null;

  const total = turn.matchedTotal ?? null;
  const counted = countedMatches(turn);
  const remaining = more.length - Math.min(visible, more.length);
  // The reply carries a bounded list. Past it, the feed has the whole one.
  const represented = [...(turn.sources ?? []), ...more].reduce((sum, source) => sum + (source.listing_count ?? 1), 0);
  const beyondTheList = total !== null ? Math.max(0, total + (turn.relatedTotal ?? 0) - represented) : 0;
  const shown = more.slice(0, visible);
  const countOf = new Map(kinds.map((kind) => [kind.label, kind.count]));
  const aboveOf = new Map<string, number>();
  for (const source of turn.sources ?? []) {
    if (source.kind) aboveOf.set(source.kind, (aboveOf.get(source.kind) ?? 0) + 1);
  }

  return (
    <div className="space-y-2">
      {counted ? (
        <p className="text-ink-soft">
          {counted}
          {kinds.length > 1 ? (
            <>
              :{" "}
              {kinds.slice(0, KINDS_NAMED).map((kind, index) => (
                <span key={kind.label}>
                  {index > 0 ? " · " : ""}
                  {kind.label} <span className="font-mono tabular-nums">{kind.count.toLocaleString("en-US")}</span>
                </span>
              ))}
              {kinds.length > KINDS_NAMED ? ` · and ${kinds.length - KINDS_NAMED} more kinds` : ""}
            </>
          ) : (
            "."
          )}
        </p>
      ) : more.length > 0 ? (
        <p className="text-ink-soft">More that the search found:</p>
      ) : null}

      {kinds.length > 0 ? (
        <dl className="space-y-2">
          {groupByKind(shown).map((group) => {
            const above = aboveOf.get(group.kind) ?? 0;
            return (
              <div key={group.kind}>
                <dt className="text-ink">
                  {group.kind}
                  <span className="text-ink-faint">
                    {countOf.has(group.kind) ? ` · ${countOf.get(group.kind)?.toLocaleString("en-US")}` : ""}
                    {above > 0 ? ` · ${above.toLocaleString("en-US")} in the answer above` : ""}
                  </span>
                </dt>
                <dd>
                  <ol className="space-y-0.5 border-l border-rule-soft pl-2.5">
                    {group.items.map((source) => (
                      <PostingLink key={source.posting_id} source={source} muted />
                    ))}
                  </ol>
                </dd>
              </div>
            );
          })}
        </dl>
      ) : (
        <ol className="space-y-0.5">
          {shown.map((source) => (
            <PostingLink key={source.posting_id} source={source} muted />
          ))}
        </ol>
      )}

      <div className="flex flex-wrap items-center gap-3">
        {remaining > 0 ? (
          <button
            type="button"
            onClick={() => setVisible((count) => count + MORE_PAGE)}
            className={MORE_BUTTON}
          >
            Show next {Math.min(MORE_PAGE, remaining).toLocaleString("en-US")} · {remaining.toLocaleString("en-US")} More
          </button>
        ) : null}
        {remaining > MORE_PAGE ? (
          <button type="button" onClick={() => setVisible(more.length)} className={MORE_BUTTON}>
            Show all {remaining.toLocaleString("en-US")}
          </button>
        ) : null}
        {turn.matchedRoleFilter && (remaining === 0 || beyondTheList > 0) ? (
          <Link href={`/matches?role=${turn.matchedRoleFilter}`} className={LINK}>
            {beyondTheList > 0 ? `${beyondTheList.toLocaleString("en-US")} more on the feed` : "see them all on the feed"}
          </Link>
        ) : null}
      </div>

      {related.length > 0 ? (
        <p className="text-ink-faint">
          Related roles, on the feed:{" "}
          {related.map((role, index) => (
            <span key={role.filter}>
              {index > 0 ? " · " : ""}
              <Link href={`/matches?role=${role.filter}`} className={LINK}>
                {role.label}
              </Link>
            </span>
          ))}
        </p>
      ) : null}
    </div>
  );
}

/**
 * The postings behind an answer, under it.
 *
 * Cited ones first and on their own, since those are what the answer rests on.
 * The rest of what the search found follows under a label saying the answer did
 * not use them. They used to be hidden, on the reasoning that listing them would
 * present context as evidence — and then a local model that ignores what it was
 * handed made the dock as wrong as itself: asked about Zig, llama3.1 answered
 * "no" over the one posting that says Zig, and nothing on screen contradicted
 * it. The label is what keeps them from reading as evidence. The coverage line
 * goes with them because "none of these" over a sixth of the corpus is a
 * different claim from the same words over all of it.
 */
function RetrievedPostings({ turn }: { turn: Turn }) {
  const sources = turn.sources ?? [];
  if (sources.length === 0 && !turn.postingsShare) return null;
  const cited = sources.filter((source) => source.cited);
  const uncited = sources.filter((source) => !source.cited);

  return (
    <div className="mt-1.5 max-w-[90%] space-y-2 text-left text-xs">
      {turn.postingsShare ? (
        <p className="text-ink-soft">
          {turn.postingsShare.matching.toLocaleString("en-US")} of {turn.postingsShare.open_total.toLocaleString("en-US")} open postings in{" "}
          {turn.postingsShare.scope}
          {turn.postingsShare.percentage == null
            ? " · percentage undefined (no open postings)"
            : ` · ${turn.postingsShare.percentage.toFixed(2)}%`}
        </p>
      ) : null}
      {cited.length > 0 ? (
        <ul className="space-y-0.5">
          {cited.map((source) => (
            <PostingLink key={source.label} source={source} />
          ))}
        </ul>
      ) : null}
      {uncited.length > 0 ? (
        <div className="space-y-0.5">
          <p className="text-ink-faint">
            {cited.length > 0 ? "Also found" : "Found"} by the search, not cited in the answer:
          </p>
          <ul className="space-y-0.5">
            {uncited.map((source) => (
              <PostingLink key={source.label} source={source} muted />
            ))}
          </ul>
        </div>
      ) : null}
      <MoreMatches turn={turn} />
      <AssistantEvidence searched={turn.searched} unsearchable={turn.unsearchable}
        scope={turn.postingsScope} details={turn.retrievalDetails} method={turn.retrievalMethod}
        gaps={gapsOf(turn.gapEvidence)} />
    </div>
  );
}

/**
 * A citation of a posting the model was never shown.
 *
 * "[P7]" over five postings is a source the model made up, and the answer
 * reads exactly like one that rests on something. This is the one check made
 * on an answer, and it needs no reading to make: the label is in what was
 * supplied or it is not. It says nothing for the labels that do exist.
 */
function InventedCitations({ turn }: { turn: Turn }) {
  const invented = turn.unsupportedCitations ?? [];
  if (invented.length === 0) return null;
  return (
    <p className="mt-1.5 max-w-[90%] text-left text-xs text-attn">
      The answer cites {invented.join(", ")}, which {invented.length === 1 ? "is" : "are"} not
      among the postings it was given. Treat what it says there as unsupported.
    </p>
  );
}


/** The reply `/chat` returns, and the closing frame of `/chat/stream`. */
interface Reply {
  reply: string;
  provider: string;
  model?: string;
  local?: boolean;
  shared_mail?: boolean;
  mail_in_context?: boolean;
  /** Earlier exchanges the model was given with this question, and ones it was not. */
  history_used?: number;
  history_withheld?: number;
  sources?: Source[];
  web_sources?: WebSource[];
  web_notice?: string | null;
  more_sources?: Source[];
  matched_role?: string | null;
  postings_matched_total?: number | null;
  postings_share?: PostingShare | null;
  matched_term?: string | null;
  matched_companies?: string[];
  companies_matched_total?: number | null;
  matched_role_filter?: string | null;
  matched_kinds?: Kind[];
  related_roles?: RelatedRole[];
  matched_title_words?: string[];
  postings_related_total?: number;
  postings_searched?: number;
  postings_unsearchable?: number;
  postings_scope?: "open_postings" | "top_matches";
  retrieval_method?: "standard" | "graph";
  retrieval_details?: string | null;
  graph_gaps?: GapEvidence[];
  unsupported_citations?: string[];
  chart?: Chart | null;
}

function turnFrom(body: Reply): Turn {
  return {
    role: "assistant",
    text: body.reply,
    provider: body.provider,
    model: body.model,
    local: body.local,
    sharedMail: body.shared_mail,
    mailInContext: body.mail_in_context,
    sources: body.sources,
    webSources: body.web_sources,
    webNotice: body.web_notice,
    more: body.more_sources,
    matchedRole: body.matched_role,
    matchedTotal: body.postings_matched_total,
    postingsShare: body.postings_share,
    matchedTerm: body.matched_term,
    matchedCompanies: body.matched_companies,
    companiesTotal: body.companies_matched_total,
    matchedRoleFilter: body.matched_role_filter,
    kinds: body.matched_kinds,
    relatedRoles: body.related_roles,
    titleWords: body.matched_title_words,
    relatedTotal: body.postings_related_total,
    searched: body.postings_searched,
    unsearchable: body.postings_unsearchable,
    postingsScope: body.postings_scope,
    retrievalMethod: body.retrieval_method,
    retrievalDetails: body.retrieval_details,
    gapEvidence: gapsOf(body.graph_gaps),
    unsupportedCitations: body.unsupported_citations,
    chart: body.chart,
  };
}

/** What of the conversation went with the question, in the status line's words. */
function remembered(body: Reply): string {
  const used = body.history_used ?? 0;
  const withheld = body.history_withheld ?? 0;
  if (!used && !withheld) return "";
  // Withheld is said: an earlier exchange that did not go is why "those" may
  // have meant nothing to the model.
  return (
    ` · with ${used} earlier ${used === 1 ? "exchange" : "exchanges"}` +
    (withheld ? `, ${withheld} held back` : "")
  );
}

/** What the status line says once an answer is complete. */
function answeredBy(body: Reply): string {
  if (body.provider === "refused") return "refused · this one comes from your profile";
  if (body.provider === "crawler") return "crawler · started from your command, no model asked";
  if (body.provider === "brave") return "searched employer job boards with Brave";
  if (body.provider === "chart") return "chart · drawn from your applications, no model asked";
  // `body.local` is computed server-side from the model, not inferred from the
  // provider name: an Ollama-served `:cloud` model is not local, and the
  // status line must not say otherwise.
  const where = body.local ? "on this machine" : "this left your machine";
  return `answered by ${body.model ?? body.provider} · ${where}${remembered(body)}`;
}

export function Assistant({
  applicationId,
  defaultProvider = "ollama",
}: {
  applicationId?: string;
  defaultProvider?: "ollama" | "kaggle";
}) {
  const [turns, setTurns] = useState<Turn[]>([]);
  // The conversation on screen, by the id it is kept under in Recents.
  const [chatId, setChatId] = useState(newChatId);
  const recents = useRecents<Turn>(applicationId);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [provider, setProvider] = useState<string>(defaultProvider);
  const [webSearch, setWebSearch] = useState(true);
  // Whether recruiter mail may go to a remote model. Off by default and never
  // remembered — a decision about other people's correspondence should be made
  // again each time, not inherited from an earlier session.
  const [shareMail, setShareMail] = useState(false);
  const [status, setStatus] = useState(
    defaultProvider === "kaggle" ? "Kaggle GPU · remote inference" : "local model · nothing sent anywhere",
  );

  const chosen = PROVIDERS.find((entry) => entry.value === provider) ?? PROVIDERS[0];
  const endRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  // The question open for editing, by its place in `turns`.
  const [editing, setEditing] = useState<number | null>(null);
  // The question that is out, so it can be withdrawn. Leaving the page while
  // an answer is being written must also stop the model writing it.
  const asked = useRef<AbortController | null>(null);

  useEffect(() => () => asked.current?.abort(), []);

  // Each settled conversation is kept, so a new chat or a reload loses nothing.
  const { keep } = recents;
  useEffect(() => {
    if (busy || turns.length === 0 || keep(chatId, turns)) return;
    setStatus("this chat could not be kept · the browser's storage is full or blocked");
  }, [busy, turns, chatId, keep]);

  /** Put a conversation on screen: a kept one, or none of it for a new chat. */
  function show(id: string, kept: Turn[], said: string) {
    setChatId(id);
    setTurns(kept);
    setEditing(null);
    setStatus(said);
  }

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [turns, busy]);

  async function send(text: string, earlier: Turn[] = turns) {
    const question = text.trim();
    if (!question || busy) return;

    // `earlier` is the conversation this question continues. An edited
    // question is asked again with only what came before it, so the answer it
    // replaces is neither left on screen nor sent back as context.
    setTurns([...earlier, { role: "you", text: question }]);
    setEditing(null);
    setDraft("");
    setBusy(true);
    setStatus(chosen.local ? "thinking on this machine…" : `sending to ${chosen.label}…`);

    const controller = new AbortController();
    asked.current = controller;

    try {
      const response = await fetch("/api/chat/stream", {
        method: "POST",
        signal: controller.signal,
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          message: question,
          application_id: applicationId ?? null,
          provider,
          share_mail: shareMail,
          web_search: provider === "kaggle" && webSearch,
          // The conversation up to this question, without the question.
          history: historyFrom(earlier),
        }),
      });

      if (!response.ok || !response.body) {
        // The most common failure is Ollama not running, and the API's message
        // names the command that fixes it. Surfacing it beats "request failed".
        // It still arrives as a status code: the stream starts only once the
        // model has written its first piece.
        const body = await response.json().catch(() => null);
        setTurns((held) => [
          ...held,
          { role: "assistant", text: body?.error?.message ?? "The assistant is unavailable." },
        ]);
        setStatus(chosen.local ? "local model unreachable" : `${chosen.label} did not answer`);
        return;
      }

      // The answer is shown as it is written. The first piece opens a turn and
      // the rest are added to it; nobody else can add one meanwhile, because
      // sending is off while `busy`.
      let writing = false;
      let finished = false;
      try {
        for await (const frame of readFrames<Reply>(response.body)) {
          if (frame.type === "delta") {
            const piece = frame.text;
            if (!writing) {
              writing = true;
              setTurns((held) => [...held, { role: "assistant", text: piece }]);
              setStatus(chosen.local ? "writing on this machine…" : `${chosen.label} is writing…`);
            } else {
              setTurns((held) => [
                ...held.slice(0, -1),
                { ...held[held.length - 1], text: held[held.length - 1].text + piece },
              ]);
            }
          } else if (frame.type === "done") {
            // The whole reply replaces what was shown while it was written:
            // the same text, now with who answered and what it cited.
            const turn = turnFrom(frame.reply);
            setTurns((held) => (writing ? [...held.slice(0, -1), turn] : [...held, turn]));
            setStatus(answeredBy(frame.reply));
            finished = true;
          } else {
            setTurns((held) => [...held, { role: "assistant", text: frame.message }]);
            setStatus(chosen.local ? "local model stopped part way" : `${chosen.label} stopped part way`);
            finished = true;
          }
        }
      } catch {
        // The response broke off, or a line of it could not be read.
      }
      // Withdrawn by leaving the page: there is nobody to tell.
      if (controller.signal.aborted) return;
      if (!finished) {
        setTurns((held) => [
          ...held,
          {
            role: "assistant",
            text: writing
              ? "The answer was cut off before it finished. What arrived is above; ask again for the rest."
              : "The answer never arrived. Ask again.",
          },
        ]);
        setStatus("answer cut off");
      }
    } catch {
      if (controller.signal.aborted) return;
      setTurns((held) => [
        ...held,
        { role: "assistant", text: "Could not reach the API. Is `make api` running?" },
      ]);
      setStatus("api unreachable");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden rounded-[var(--radius-panel)] border border-rule bg-paper-raised">
      {/* Keep long provider controls from collapsing the answer viewport. */}
      <div className="max-h-[55%] shrink-0 overflow-y-auto">
        <AssistantRecents
          recents={recents}
          openId={chatId}
          busy={busy}
          fresh={turns.length === 0}
          onNew={() => show(newChatId(), [], "new chat · nothing carried over")}
          onOpen={(kept) => show(kept.id, kept.turns, "reopened · remembered from here on")}
          onDelete={(id) => {
            recents.forget(id);
            if (id === null || id === chatId) show(newChatId(), [], "deleted · new chat");
            else setStatus("deleted one kept chat");
          }}
        />

        {/* Who answers. Above the prompts because it changes what they cost. */}
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-rule px-3 py-2">
          <label htmlFor="assistant-provider" className="text-xs text-ink-faint">
            Model
          </label>
          <select
            id="assistant-provider"
            value={provider}
            disabled={busy}
            onChange={(event) => setProvider(event.target.value)}
            className="rounded-lg border border-rule bg-paper px-2 py-1 text-xs text-ink disabled:opacity-40 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ink-soft"
          >
            {PROVIDERS.map((entry) => (
              <option key={entry.value} value={entry.value}>
                {entry.label}
              </option>
            ))}
          </select>
          <p
            className={`min-w-0 flex-1 text-xs ${chosen.local ? "text-ink-faint" : "text-attn"}`}
          >
            {chosen.hint}{!chosen.local && " Known profile names and email/phone patterns are masked before cloud calls. Other identifying context may remain."}
          </p>
        </div>

        {provider === "kaggle" ? (
          <>
            <div className="flex items-center gap-3 border-b border-rule px-3 py-2">
              <button
                type="button"
                role="switch"
                aria-label="Web search"
                aria-checked={webSearch}
                disabled={busy}
                onClick={() => setWebSearch((enabled) => !enabled)}
                className="flex min-h-8 items-center gap-2 rounded text-sm text-ink focus-visible:outline-2 disabled:opacity-40"
              >
                <span>Web search</span>
                <span aria-hidden="true" className={`flex h-5 w-9 items-center rounded-full border p-0.5 ${webSearch ? "justify-end border-ink bg-ink" : "justify-start border-ink-soft bg-paper"}`}>
                  <span className={`size-3.5 rounded-full ${webSearch ? "bg-paper" : "bg-ink-soft"}`} />
                </span>
                <span className="min-w-5 text-xs">{webSearch ? "On" : "Off"}</span>
              </button>
              <span className="text-xs text-ink-faint">Brave Search · ask “find 10 data scientist postings from the web”</span>
            </div>
            <KaggleConnection />
          </>
        ) : null}

        {/* The mail gate. Shown only for a remote model, because for the local
            one there is no boundary to gate: it always sees the mail and saying
            "always on" beside a control that does nothing would be worse than
            not showing a control. */}
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-rule px-3 py-2">
          {chosen.local ? (
            <p className="text-xs text-ink-faint">
              Recruiter mail: included. It never leaves this machine.
            </p>
          ) : (
            <>
              <label className="flex items-center gap-2 text-xs text-ink">
                <input
                  type="checkbox"
                  checked={shareMail}
                  disabled={busy}
                  onChange={(event) => setShareMail(event.target.checked)}
                  className="accent-ink disabled:opacity-40 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ink-soft"
                />
                Send recruiter mail to {chosen.label}
              </label>
              <p className="min-w-0 flex-1 text-xs text-ink-faint">
                {shareMail
                  ? "Their emails about you go with the question."
                  : "Withheld. Replies stay on this machine; the rest of the context still goes."}
              </p>
            </>
          )}
        </div>

        <AssistantPrompts busy={busy} onPrompt={(text) => void send(text)} />
      </div>

      {/* The grey canvas. */}
      <div
        // `min-h-0` and nothing else: a flex child defaults to min-height:auto,
        // which refuses to shrink below its content and pushes the column past
        // its container. This carried `min-h-96` alongside, and the two are the
        // same CSS property — the floor won, the panel outgrew the page's fixed
        // height, and the overflow painted over the note beneath it. The
        // container governs the height; this scrolls inside whatever it gets.
        className="min-h-0 flex-1 space-y-4 overflow-y-auto bg-paper p-4"
      >
        {turns.length === 0 ? (
          <p className="px-1 py-8 text-center text-xs text-ink-faint">
            {chosen.local
              ? "Ask about your applications or open postings. Answers stay on this machine."
              : `Answers come from ${chosen.label}. Your job search goes with the question.`}
          </p>
        ) : (
          turns.map((turn, index) => (
            <div key={index} className={turn.role === "you" ? "text-right" : ""}>
              {/* Per turn, not just in the status line: a conversation can mix
                  local and remote answers, and afterwards only the label says
                  which of them cost anything. */}
              <p className="text-xs text-ink-faint">
                {turn.role}
                {turn.provider === "refused" ? " · refused" : ""}
                {turn.provider === "crawler" ? " · crawler" : ""}
                {turn.provider === "chart" ? " · chart" : ""}
                {turn.role === "assistant" && turn.provider !== "refused" && turn.local === false ? (
                  <span className="text-attn">
                    {" · "}
                    {turn.model ?? turn.provider} · left this machine
                    {turn.sharedMail ? " · with recruiter mail" : " · mail withheld"}
                  </span>
                ) : null}
                <TurnActions
                  role={turn.role}
                  text={turn.text}
                  canEdit={!busy}
                  isEditing={editing === index}
                  onEdit={() => setEditing(index)}
                  onCopied={(succeeded) =>
                    setStatus(
                      succeeded
                        ? `copied the ${turn.role === "you" ? "question" : "answer"}`
                        : "could not copy · the browser allows it only on localhost or https",
                    )
                  }
                />
              </p>
              {editing === index ? (
                <EditQuestion
                  initial={turn.text}
                  following={turns.length - index - 1}
                  onSend={(text) => void send(text, turns.slice(0, index))}
                  onCancel={() => {
                    setEditing(null);
                    inputRef.current?.focus();
                  }}
                />
              ) : (
                <div
                  className={`mt-1 inline-block max-w-[90%] rounded px-3 py-2 text-left text-sm leading-relaxed whitespace-pre-wrap break-words ${
                    turn.role === "you"
                      ? "bg-ink text-paper"
                      : turn.provider === "refused"
                        ? "border border-attn/40 bg-attn-soft text-ink"
                        : "border border-rule bg-paper"
                  }`}
                >
                  {turn.role === "assistant" ? <ReplyText text={turn.text} /> : turn.text}
                </div>
              )}
              {turn.webNotice && <p className="mt-1 text-xs text-attn">{turn.webNotice}</p>}
              {!!turn.webSources?.length && (
                <ul aria-label="Web sources" className="mt-1 space-y-1 text-xs">
                  {turn.webSources.map((source, i) => (
                    <li key={source.url}>
                      <a href={source.url} {...(turn.provider === "brave" ? POSTING_LINK : CITATION_LINK)} className="underline">
                        [W{i + 1}] {source.title}
                      </a>
                    </li>
                  ))}
                </ul>
              )}
              {turn.role === "assistant" && turn.chart ? <AssistantChart chart={turn.chart} /> : null}
              {turn.role === "assistant" ? <InventedCitations turn={turn} /> : null}
              {turn.role === "assistant" ? <RetrievedPostings turn={turn} /> : null}
            </div>
          ))
        )}
        {busy ? (
          // Hidden from assistive tech: the status line below already says
          // what is happening, and says where the question went.
          <p className="flex items-center gap-2 px-1 text-xs text-ink-faint">
            <ThinkingOrb state="working" size={20} aria-hidden="true" />
            <span >assistant</span>
          </p>
        ) : null}
        <div ref={endRef} />
      </div>

      <form
        onSubmit={(event) => {
          event.preventDefault();
          void send(draft);
        }}
        className="flex gap-2 border-t border-rule px-3 py-2"
      >
        <label htmlFor="assistant-input" className="sr-only">
          Ask the assistant
        </label>
        <input
          id="assistant-input"
          ref={inputRef}
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          placeholder="Ask about your applications or open postings…"
          disabled={busy}
          className="min-w-0 flex-1 rounded-lg border border-rule bg-paper px-3 py-1.5 text-sm focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-ink-soft"
        />
        <button
          type="submit"
          disabled={busy || !draft.trim()}
          className="rounded-lg bg-ink px-4 py-1.5 text-label text-paper transition-opacity hover:opacity-85 disabled:opacity-40 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ink-soft"
        >
          Send
        </button>
      </form>

      {/* Status line, bottom-left — the photo-editor's. "New chat" and the
          kept conversations are the first row (`assistant-recents.tsx`). */}
      <div className="flex items-center gap-3 border-t border-rule px-3 py-1.5">
        <p role="status" className="min-w-0 flex-1 text-left text-xs text-ink-faint">
          {status}
        </p>
      </div>
    </div>
  );
}
