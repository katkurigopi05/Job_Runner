"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { PDF_STYLES } from "@/lib/pdf-style";

const STYLE_KEY = ["pdf-style"];

/** The owner's pick of how the PDF an employer gets looks. Every worker reads it per résumé. */
export function PdfStyleChoice() {
  const cache = useQueryClient();
  const saved = useQuery({ queryKey: STYLE_KEY, queryFn: api.pdfStyle });
  const pick = useMutation({
    mutationFn: api.pickPdfStyle,
    onSuccess: (state) => cache.setQueryData(STYLE_KEY, state),
  });
  const state = saved.data;
  const problem = pick.error ?? saved.error;
  const shown = pick.isPending ? pick.variables : state?.style;

  return (
    <section aria-labelledby="pdf-style" className="space-y-3">
      <header className="border-b border-rule pb-3">
        <h2 id="pdf-style" className="text-xl">PDF style</h2>
        <p className="mt-1 max-w-prose text-sm text-ink-soft">
          How the résumé and cover letter an employer gets look. The words are the same in each.
        </p>
      </header>

      {state ? (
        <fieldset disabled={state.fixed || pick.isPending} aria-labelledby="pdf-style" className="grid gap-x-8 sm:grid-cols-2">
          {PDF_STYLES.map((option) => (
            <label key={option.value} className="flex items-baseline gap-3 py-2 text-sm has-[:disabled]:text-ink-faint">
              <input
                type="radio"
                name="pdf-style"
                value={option.value}
                checked={shown === option.value}
                disabled={option.value !== "standard" && !state.latex_ready}
                onChange={() => pick.mutate(option.value)}
                className="accent-ink"
              />
              <span>
                <span className="block text-ink">{option.label}</span>
                <span className="text-ink-soft">{option.detail}</span>
              </span>
            </label>
          ))}
        </fieldset>
      ) : null}

      {state ? (
        <p className="max-w-prose text-sm text-ink-soft">
          {state.fixed
            ? "The API was started with RESUME_PDF_STYLE set, so it cannot be changed here."
            : "A change applies from the next résumé or letter made. Saved ones stay as they are; each can be downloaded in any style below."}
          {state.latex_ready ? "" : " The other styles need LaTeX: run make latex once."}
        </p>
      ) : null}
      {problem ? <p role="alert" className="text-sm text-stop">{problem.message}</p> : null}
    </section>
  );
}
