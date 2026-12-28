import type { Exchange } from "@/lib/anyjob-talk";

function timing({ responseMs, isTyped, isAudible }: Exchange): string | null {
  if (responseMs === null) return null;
  const from = isTyped ? "from Send" : "from your last sound";
  const to = isAudible ? "to the first speech" : "to the first words, shown and not spoken";
  return `${responseMs.toLocaleString("en-US")} ms ${from} ${to}`;
}

export function Transcript({ exchanges, speaker, candidate = "You" }: {
  exchanges: readonly Exchange[];
  speaker: string;
  candidate?: string;
}) {
  return (
    <ol className="space-y-5" aria-label="Transcript">
      {exchanges.map((exchange) => {
        const took = timing(exchange);
        return (
          <li key={exchange.revision} className="space-y-3">
            {exchange.answer ? (
              <p className="max-w-prose whitespace-pre-wrap text-ink">
                <span className="block text-xs text-ink-soft">{candidate}</span>{exchange.answer}
              </p>
            ) : null}
            {exchange.reply ? (
              <div className="max-w-prose space-y-1">
                <p className="whitespace-pre-wrap text-ink">
                  <span className="block text-xs text-ink-soft">{speaker}</span>{exchange.reply}
                </p>
                {exchange.because ? <p className="text-sm text-ink-soft">Because {candidate === "You" ? "you" : "the candidate"} said: “{exchange.because}”</p> : null}
                {exchange.isCut ? <p className="text-xs text-ink-soft">Cut short</p> : null}
                {took ? <p className="text-xs tabular-nums text-ink-soft">{took}</p> : null}
              </div>
            ) : null}
          </li>
        );
      })}
    </ol>
  );
}
