"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { CriteriaEditor, OfferMatrix } from "@/components/offers/offer-matrix";
import { OfferForm } from "@/components/offers/offer-form";
import {
  DEFAULT_CRITERIA,
  breakdown,
  firstYearSum,
  formatCents,
  offersApi,
  steadyStateSum,
  type MatrixRow,
  type OfferIn,
  type OfferOut,
} from "@/lib/offers";

const KEYS = { offers: ["offers"], criteria: ["offers", "criteria"], matrix: ["offers", "matrix"] } as const;

function message(error: unknown): string | null {
  return error instanceof Error ? error.message : null;
}

function ComparisonTable({
  offers,
  onEdit,
  onDelete,
}: {
  offers: OfferOut[];
  onEdit: (offer: OfferOut) => void;
  onDelete: (offer: OfferOut) => void;
}) {
  if (offers.length === 0) {
    return <p className="text-sm text-ink-faint">No offers yet. Add one above; it stays on this machine.</p>;
  }
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left text-xs text-ink-soft">
            <th className="pb-2 pr-3 font-normal">Offer</th>
            <th className="pb-2 pr-3 font-normal">First year</th>
            <th className="pb-2 pr-3 font-normal">Steady state</th>
            <th className="pb-2 pr-3 font-normal">Deadline (PT)</th>
            <th className="pb-2 pr-3 font-normal">Details</th>
            <th className="pb-2 font-normal"><span className="sr-only">Actions</span></th>
          </tr>
        </thead>
        <tbody>
          {offers.map((offer) => {
            const sums = breakdown(offer);
            return (
              <tr key={offer.id} className="border-t border-rule align-top">
                <th scope="row" className="py-3 pr-3 text-left font-normal">
                  <div className="font-medium">{offer.company}</div>
                  <div className="text-xs text-ink-soft">{offer.title}</div>
                </th>
                <td className="py-3 pr-3">
                  <div className="font-mono tabular-nums" data-testid={`first-year-${offer.company}`}>
                    {offer.currency} {formatCents(sums.firstYear)}
                  </div>
                  <div className="font-mono text-xs text-ink-faint">{firstYearSum(sums)}</div>
                </td>
                <td className="py-3 pr-3">
                  <div className="font-mono tabular-nums">{offer.currency} {formatCents(sums.steadyState)}</div>
                  <div className="font-mono text-xs text-ink-faint">{steadyStateSum(sums)}</div>
                </td>
                <td className="py-3 pr-3 font-mono text-xs">{offer.deadline ?? "—"}</td>
                <td className="py-3 pr-3 text-xs text-ink-soft">
                  {[offer.work_arrangement, offer.location, offer.pto_days != null ? `${offer.pto_days} PTO days` : null,
                    offer.start_date ? `starts ${offer.start_date}` : null].filter(Boolean).join(" · ") || "—"}
                </td>
                <td className="py-3">
                  <div className="flex gap-1">
                    <Button type="button" variant="ghost" size="sm" onClick={() => onEdit(offer)}>Edit</Button>
                    <Button type="button" variant="danger" size="sm" onClick={() => onDelete(offer)}>Delete</Button>
                  </div>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function OffersBoard() {
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState<OfferOut | null>(null);
  // A new key after each save clears the form for the next offer.
  const [formRound, setFormRound] = useState(0);
  const offers = useQuery({ queryKey: KEYS.offers, queryFn: offersApi.list });
  const criteria = useQuery({ queryKey: KEYS.criteria, queryFn: offersApi.criteria });
  const matrix = useQuery({ queryKey: KEYS.matrix, queryFn: offersApi.matrix });
  const refresh = () => queryClient.invalidateQueries({ queryKey: ["offers"] });

  const save = useMutation({
    mutationFn: (offer: OfferIn) => (editing ? offersApi.update(editing.id, offer) : offersApi.create(offer)),
    onSuccess: () => { setEditing(null); setFormRound((n) => n + 1); void refresh(); },
  });
  const remove = useMutation({ mutationFn: (offer: OfferOut) => offersApi.remove(offer.id), onSuccess: refresh });
  const saveCriteria = useMutation({ mutationFn: offersApi.saveCriteria, onSuccess: refresh });
  const score = useMutation({
    mutationFn: ({ id, scores }: { id: string; scores: Record<string, number> }) => offersApi.score(id, scores),
    // Shown at once, so a second pick builds on the first instead of on stale rows.
    onMutate: async ({ id, scores }) => {
      await queryClient.cancelQueries({ queryKey: KEYS.matrix });
      queryClient.setQueryData<MatrixRow[]>(KEYS.matrix, (rows) =>
        (rows ?? []).map((row) => (row.offer_id === id ? { ...row, scores } : row)));
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: KEYS.matrix }),
  });

  const loadError = message(offers.error) ?? message(criteria.error) ?? message(matrix.error);
  const actionError = message(remove.error) ?? message(saveCriteria.error) ?? message(score.error);
  const savedCriteria = criteria.data ?? [];

  return (
    <div className="space-y-10">
      <OfferForm key={editing?.id ?? `new-${formRound}`} editing={editing} saving={save.isPending} error={message(save.error)}
        onSave={(offer) => save.mutate(offer)} onCancel={() => setEditing(null)} />
      {loadError ? <p role="alert" className="text-sm text-stop">{loadError}</p> : null}
      {actionError ? <p role="alert" className="text-sm text-stop">{actionError}</p> : null}
      <section aria-labelledby="comparison" className="space-y-3">
        <h2 id="comparison" className="text-xl">Comparison</h2>
        <p className="text-xs text-ink-faint">
          First year = base + base × bonus% + equity per year + sign-on. Steady state is the same without sign-on.
        </p>
        <ComparisonTable offers={offers.data ?? []} onEdit={setEditing}
          onDelete={(offer) => { if (window.confirm(`Delete the ${offer.company} offer?`)) remove.mutate(offer); }} />
      </section>
      {criteria.isSuccess ? (
        <CriteriaEditor key={savedCriteria.map((c) => `${c.name}:${c.weight}`).join("|") || "defaults"}
          criteria={savedCriteria.length ? savedCriteria : DEFAULT_CRITERIA} saving={saveCriteria.isPending}
          onSave={(next) => saveCriteria.mutate(next)} />
      ) : null}
      <OfferMatrix offers={offers.data ?? []} criteria={savedCriteria} rows={matrix.data ?? []}
        onScore={(id, scores) => score.mutate({ id, scores })} />
    </div>
  );
}
