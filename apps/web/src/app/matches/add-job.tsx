"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { ApiError, request } from "@/lib/api";

type FieldName = "url" | "title" | "company" | "location" | "description";
type FieldErrors = Partial<Record<FieldName, string>>;
type AddedJob = { disposition: "created" | "filled" | "same_link" | "same_text"; message: string };

const FIELDS: { name: FieldName; label: string; maxLength: number; missing: string; placeholder?: string }[] = [
  { name: "url", label: "Link to the job", maxLength: 2048, missing: "Paste the link to the job.", placeholder: "https://" },
  { name: "title", label: "Job title", maxLength: 300, missing: "Enter the job title." },
  { name: "company", label: "Company", maxLength: 200, missing: "Enter the company name." },
  { name: "location", label: "Location", maxLength: 300, missing: "Enter the location, or Remote, US.", placeholder: "San Jose, CA" },
  { name: "description", label: "Job description", maxLength: 100_000, missing: "Paste the job description." },
];
const BAD_LINK = "Enter a full web address that starts with http:// or https://.";

const field = "mt-1 block w-full rounded-[var(--radius)] border border-rule bg-paper px-3 py-2 text-sm text-ink aria-invalid:border-stop";
const button = "rounded-[var(--radius)] border border-rule px-3 py-2 text-sm font-medium hover:bg-paper disabled:opacity-50";

function check(values: Record<FieldName, string>): FieldErrors {
  const missing = FIELDS.filter(({ name }) => !values[name]).map(({ name, missing }) => [name, missing]);
  const badLink = values.url && !/^https?:\/\/\S+$/i.test(values.url) ? { url: BAD_LINK } : {};
  return { ...Object.fromEntries(missing), ...badLink };
}

/** The API names each refused field as "field: reason", joined with "; ". */
function refusedFields(message: string): FieldErrors {
  const refused = FIELDS.filter(({ name }) => message.split("; ").some((part) => part.startsWith(`${name}: `)));
  return Object.fromEntries(refused.map(({ name, label }) => [name, name === "url" ? BAD_LINK : `Check the ${label.toLowerCase()}.`]));
}

export function AddJob() {
  const router = useRouter();
  const [saving, setSaving] = useState(false);
  const [errors, setErrors] = useState<FieldErrors>({});
  const [problem, setProblem] = useState<string | null>(null);
  const [added, setAdded] = useState<AddedJob | null>(null);

  function showErrors(form: HTMLFormElement, found: FieldErrors) {
    setErrors(found);
    const first = FIELDS.find(({ name }) => found[name]);
    if (first) form.querySelector<HTMLElement>(`[name="${first.name}"]`)?.focus();
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    const values = Object.fromEntries(
      FIELDS.map(({ name }) => [name, String(data.get(name) ?? "").trim()]),
    ) as Record<FieldName, string>;
    const found = check(values);
    setProblem(null);
    setAdded(null);
    showErrors(form, found);
    if (Object.keys(found).length > 0) return;

    setSaving(true);
    try {
      const result = await request<AddedJob>("/postings/manual", {
        method: "POST",
        body: JSON.stringify(values),
      });
      setAdded(result);
      if (result.disposition === "created" || result.disposition === "filled") form.reset();
      router.refresh();
    } catch (err) {
      const refused = err instanceof ApiError && err.code === "invalid_request" ? refusedFields(err.message) : {};
      showErrors(form, refused);
      if (Object.keys(refused).length === 0) {
        setProblem(err instanceof ApiError && err.code === "api_unreachable"
          ? err.message
          : "The job was not saved. Try again in a moment.");
      }
    } finally {
      setSaving(false);
    }
  }

  return (
    <details className="rounded-[var(--radius-lg)] border border-rule bg-paper-raised px-5 py-4">
      <summary className="cursor-pointer font-medium text-ink">Add a job</summary>
      <p className="mt-2 text-sm text-ink-soft">
        Paste a job you found yourself. The link is saved but not opened, so copy the description in too.
      </p>
      <form onSubmit={submit} noValidate className="mt-4 grid gap-3 text-sm sm:grid-cols-2">
        {FIELDS.map(({ name, label, maxLength, placeholder }) => {
          const error = errors[name];
          const errorId = `add-job-${name}-error`;
          const shared = {
            name,
            maxLength,
            placeholder,
            required: true,
            id: `add-job-${name}`,
            className: field,
            "aria-invalid": error ? true : undefined,
            "aria-describedby": error ? errorId : undefined,
          };
          return (
            <div key={name} className={name === "description" ? "sm:col-span-2" : undefined}>
              <label htmlFor={shared.id}>{label}</label>
              {name === "description" ? <textarea {...shared} rows={8} /> : <input {...shared} />}
              {error && <p id={errorId} className="mt-1 text-sm text-stop">{error}</p>}
            </div>
          );
        })}
        <button type="submit" className={`${button} justify-self-start`} disabled={saving}>
          {saving ? "Saving…" : "Save job"}
        </button>
      </form>
      {problem && <p className="mt-4 text-sm text-stop" role="alert">{problem}</p>}
      {added && <p className="mt-4 text-sm text-ink-soft" role="status">{added.message}</p>}
    </details>
  );
}
