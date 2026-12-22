"use client";

import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { EMPTY_OFFER, offerBlocker, type OfferIn, type OfferOut, type WorkArrangement } from "@/lib/offers";

const INPUT = "w-full rounded-lg border border-rule bg-paper px-3 py-2 text-sm text-ink";

function fromOffer(offer: OfferOut | null): OfferIn {
  if (!offer) return EMPTY_OFFER;
  // Only the fields the form sends: the API refuses unknown ones.
  return Object.fromEntries(
    (Object.keys(EMPTY_OFFER) as (keyof OfferIn)[]).map((key) => [key, offer[key]]),
  ) as unknown as OfferIn;
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="space-y-1 text-xs text-ink-soft">
      <span>{label}</span>
      {children}
    </label>
  );
}

export function OfferForm({
  editing,
  saving,
  error,
  onSave,
  onCancel,
}: {
  editing: OfferOut | null;
  saving: boolean;
  error: string | null;
  onSave: (offer: OfferIn) => void;
  onCancel: () => void;
}) {
  const [draft, setDraft] = useState<OfferIn>(() => fromOffer(editing));
  const [touched, setTouched] = useState(false);
  const blocker = offerBlocker(draft);

  const set = <K extends keyof OfferIn>(key: K, value: OfferIn[K]) => setDraft((d) => ({ ...d, [key]: value }));
  const text = (key: keyof OfferIn) => (value: string) => set(key, (value.trim() ? value : null) as never);

  function submit(event: FormEvent) {
    event.preventDefault();
    setTouched(true);
    if (!blocker) onSave(draft);
  }

  return (
    <form onSubmit={submit} aria-label={editing ? "Edit offer" : "Add an offer"} className="desk-card space-y-4">
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Field label="Company"><input className={INPUT} value={draft.company} onChange={(e) => set("company", e.target.value)} /></Field>
        <Field label="Title"><input className={INPUT} value={draft.title} onChange={(e) => set("title", e.target.value)} /></Field>
        <Field label="Base salary / yr"><input className={INPUT} inputMode="decimal" value={draft.base} onChange={(e) => set("base", e.target.value)} /></Field>
        <Field label="Bonus target %"><input className={INPUT} inputMode="decimal" value={draft.bonus_target_pct} onChange={(e) => set("bonus_target_pct", e.target.value)} /></Field>
        <Field label="Equity / yr"><input className={INPUT} inputMode="decimal" value={draft.equity_per_year} onChange={(e) => set("equity_per_year", e.target.value)} /></Field>
        <Field label="Sign-on"><input className={INPUT} inputMode="decimal" value={draft.sign_on} onChange={(e) => set("sign_on", e.target.value)} /></Field>
        <Field label="Currency"><input className={INPUT} maxLength={3} value={draft.currency} onChange={(e) => set("currency", e.target.value.toUpperCase())} /></Field>
        <Field label="Location"><input className={INPUT} value={draft.location ?? ""} onChange={(e) => text("location")(e.target.value)} /></Field>
        <Field label="Work arrangement">
          <select className={INPUT} value={draft.work_arrangement ?? ""}
            onChange={(e) => set("work_arrangement", (e.target.value || null) as WorkArrangement | null)}>
            <option value="">—</option>
            <option value="onsite">onsite</option>
            <option value="hybrid">hybrid</option>
            <option value="remote">remote</option>
          </select>
        </Field>
        <Field label="PTO days">
          <input className={INPUT} type="number" min={0} max={365} value={draft.pto_days ?? ""}
            onChange={(e) => set("pto_days", e.target.value === "" ? null : Number(e.target.value))} />
        </Field>
        <Field label="Start date"><input className={INPUT} type="date" value={draft.start_date ?? ""} onChange={(e) => text("start_date")(e.target.value)} /></Field>
        <Field label="Decision deadline (PT)"><input className={INPUT} type="date" value={draft.deadline ?? ""} onChange={(e) => text("deadline")(e.target.value)} /></Field>
      </div>
      <Field label="Linked application ID (optional)">
        <input className={INPUT} value={draft.application_id ?? ""} onChange={(e) => text("application_id")(e.target.value)} />
      </Field>
      <Field label="Notes">
        <textarea className={INPUT} rows={2} maxLength={4000} value={draft.notes} onChange={(e) => set("notes", e.target.value)} />
      </Field>
      {(touched && blocker) || error ? (
        <p role="alert" className="text-sm text-stop">{touched && blocker ? blocker : error}</p>
      ) : null}
      <div className="flex gap-2">
        <Button type="submit" variant="default" disabled={saving}>{editing ? "Save offer" : "Add offer"}</Button>
        {editing ? <Button type="button" variant="ghost" onClick={onCancel}>Cancel</Button> : null}
      </div>
    </form>
  );
}
