import type { OutlinePoint, RecordSource, StarPartName, Suggestion } from "@/lib/companion";
import { CITATION_LINK } from "@/lib/external";

const PART_LABELS: Record<StarPartName, string> = {
  situation: "Situation",
  task: "Task",
  action: "Action",
  result: "Result",
};

const TITLES: Record<Suggestion["kind"], string> = {
  evidence: "From your records",
  star: "STAR outline",
  fit: "What they ask for, and your record of it",
  ask: "Questions to ask them",
  protected: "Saved in your profile, word for word",
  unknown: "Not in your records",
};

function SourceLink({ source }: { source: { reference: string; url: string | null } }) {
  if (!source.url) return <span>{source.reference}</span>;
  return (
    <a href={source.url} {...CITATION_LINK} className="underline underline-offset-2 hover:text-ink">
      {source.reference}<span className="sr-only"> (opens in a new tab)</span>
    </a>
  );
}

function Quoted({ source }: { source: RecordSource }) {
  return (
    <>
      <blockquote className="text-base text-ink">{source.quote}</blockquote>
      <p className="text-xs text-ink-faint"><SourceLink source={source} /></p>
    </>
  );
}

const TO_FILL = "Yours to fill in";

/** `toFill` marks a part no record states, so a prompt is not read out as an answer. */
function Point({ point, sources, toFill = false }: { point: OutlinePoint; sources: RecordSource[]; toFill?: boolean }) {
  const source = sources.find((item) => item.id === point.source_id);
  return (
    <div className="space-y-1">
      {toFill && !source ? <p className="text-xs text-ink-faint">{TO_FILL}</p> : null}
      <p className={source ? "text-sm text-ink-soft" : "text-base text-ink"}>{point.lead}</p>
      {source ? <Quoted source={source} /> : null}
    </div>
  );
}

function TextList({ title, items }: { title: string; items: string[] }) {
  if (items.length === 0) return null;
  return (
    <section className="space-y-1">
      <h4 className="text-sm font-medium text-ink">{title}</h4>
      <ul className="list-disc space-y-1 pl-5 text-sm text-ink-soft">
        {items.map((item) => <li key={item}>{item}</li>)}
      </ul>
    </section>
  );
}

export function SuggestionView({ suggestion }: { suggestion: Suggestion }) {
  const { kind, outline, star, sources, beside, fill, unknown, followups, ask_back: askBack } = suggestion;
  return (
    <div className="space-y-5">
      <h3 className="text-sm font-medium text-ink">{TITLES[kind]}</h3>

      {suggestion.protected.length > 0 ? (
        <dl className="space-y-3">
          {suggestion.protected.map((fact) => (
            <div key={`${fact.label}-${fact.value}`}>
              <dt className="text-sm text-ink-soft"><SourceLink source={{ reference: fact.label, url: fact.url }} /></dt>
              <dd className="text-base text-ink">{fact.value}</dd>
            </div>
          ))}
        </dl>
      ) : null}

      {star.length > 0 ? (
        <ol className="space-y-4">
          {star.map((point, index) => (
            <li key={`${point.part}-${index}`} className="grid gap-1 sm:grid-cols-[6rem_1fr]">
              <p className="text-sm font-medium text-ink">{PART_LABELS[point.part]}</p>
              <Point point={point} sources={sources} toFill />
            </li>
          ))}
        </ol>
      ) : null}

      {outline.length > 0 ? (
        <ol className="space-y-4">
          {outline.map((point, index) => (
            <li key={point.source_id ?? index}><Point point={point} sources={sources} /></li>
          ))}
        </ol>
      ) : null}

      <TextList title={`${TO_FILL}: your records do not say this`} items={fill} />
      <TextList title={kind === "protected" ? "Beyond that" : "What is unknown"} items={unknown} />
      {askBack ? <TextList title="You could ask" items={[askBack]} /> : null}
      <TextList title="They may ask next" items={followups} />

      {beside.length > 0 ? (
        <section className="space-y-2">
          <h4 className="text-sm font-medium text-ink">Related text, not about your experience</h4>
          <ul className="space-y-2">
            {beside.map((line) => (
              <li key={`${line.kind}-${line.quote}`} className="text-sm text-ink-soft">
                <blockquote>{line.quote}</blockquote>
                <p className="text-xs text-ink-faint"><SourceLink source={line} /></p>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </div>
  );
}
