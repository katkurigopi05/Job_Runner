"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import {
  MAX_CRITERIA,
  MAX_SCORE,
  MIN_SCORE,
  matrixSum,
  type Criterion,
  type MatrixRow,
  type OfferOut,
} from "@/lib/offers";

const INPUT = "rounded-lg border border-rule bg-paper px-2 py-1.5 text-sm text-ink";
const SCORES = Array.from({ length: MAX_SCORE - MIN_SCORE + 1 }, (_, i) => MIN_SCORE + i);

export function CriteriaEditor({
  criteria,
  saving,
  onSave,
}: {
  criteria: Criterion[];
  saving: boolean;
  onSave: (criteria: Criterion[]) => void;
}) {
  const [draft, setDraft] = useState<Criterion[]>(criteria);
  const update = (index: number, change: Partial<Criterion>) =>
    setDraft((rows) => rows.map((row, i) => (i === index ? { ...row, ...change } : row)));

  return (
    <section aria-labelledby="criteria" className="desk-card space-y-3">
      <h2 id="criteria" className="text-base">Criteria and weights</h2>
      <p className="text-xs text-ink-faint">Weight 0–10. Each offer is scored 1–5 per criterion below.</p>
      <ul className="space-y-2">
        {draft.map((row, index) => (
          <li key={index} className="flex flex-wrap items-center gap-2">
            <input aria-label={`Criterion ${index + 1} name`} className={INPUT} value={row.name}
              onChange={(e) => update(index, { name: e.target.value })} />
            <input aria-label={`Criterion ${index + 1} weight`} className={`${INPUT} w-20`} type="number" min={0} max={10}
              value={row.weight} onChange={(e) => update(index, { weight: Number(e.target.value) })} />
            <Button type="button" variant="ghost" size="sm" onClick={() => setDraft((rows) => rows.filter((_, i) => i !== index))}>
              Remove
            </Button>
          </li>
        ))}
      </ul>
      <div className="flex gap-2">
        <Button type="button" variant="outline" size="sm" disabled={draft.length >= MAX_CRITERIA}
          onClick={() => setDraft((rows) => [...rows, { name: "", weight: 1 }])}>
          Add criterion
        </Button>
        <Button type="button" variant="default" size="sm" disabled={saving}
          onClick={() => onSave(draft.map((row) => ({ ...row, name: row.name.trim() })))}>
          Save criteria
        </Button>
      </div>
    </section>
  );
}

function ScoreRow({
  offer,
  criteria,
  row,
  onScore,
}: {
  offer: OfferOut;
  criteria: Criterion[];
  row: MatrixRow | undefined;
  onScore: (id: string, scores: Record<string, number>) => void;
}) {
  const scores = row?.scores ?? {};
  return (
    <tr className="border-t border-rule">
      <th scope="row" className="py-2 pr-3 text-left font-normal">{offer.company}</th>
      {criteria.map((c) => (
        <td key={c.name} className="py-2 pr-3">
          <select aria-label={`${offer.company} ${c.name} score`} className={INPUT} value={scores[c.name] ?? ""}
            onChange={(e) => {
              const others = Object.fromEntries(Object.entries(scores).filter(([name]) => name !== c.name));
              onScore(offer.id, e.target.value === "" ? others : { ...others, [c.name]: Number(e.target.value) });
            }}>
            <option value="">—</option>
            {SCORES.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        </td>
      ))}
      <td className="py-2 font-mono text-xs tabular-nums" data-testid={`matrix-${offer.company}`}>
        {matrixSum(criteria, scores)}
      </td>
    </tr>
  );
}

export function OfferMatrix({
  offers,
  criteria,
  rows,
  onScore,
}: {
  offers: OfferOut[];
  criteria: Criterion[];
  rows: MatrixRow[];
  onScore: (id: string, scores: Record<string, number>) => void;
}) {
  const byId = new Map(rows.map((row) => [row.offer_id, row]));
  return (
    <section aria-labelledby="matrix" className="space-y-3">
      <h2 id="matrix" className="text-xl">Decision matrix</h2>
      {offers.length === 0 || criteria.length === 0 ? (
        <p className="text-sm text-ink-faint">Add an offer and save criteria to score them.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-xs text-ink-soft">
                <th className="pb-2 pr-3 font-normal">Offer</th>
                {criteria.map((c) => <th key={c.name} className="pb-2 pr-3 font-normal">{c.name} (×{c.weight})</th>)}
                <th className="pb-2 font-normal">weight × score</th>
              </tr>
            </thead>
            <tbody>
              {offers.map((offer) => (
                <ScoreRow key={offer.id} offer={offer} criteria={criteria} row={byId.get(offer.id)} onScore={onScore} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
