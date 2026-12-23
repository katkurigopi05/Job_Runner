"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import {
  GROUP_BY_LABELS,
  GROUP_BY_OPTIONS,
  SMALL_SAMPLE,
  fetchConversion,
  formatConversionCell,
  formatMedianDays,
  isSmallSample,
  type GroupBy,
} from "@/lib/career-insights";

export function ConversionSection() {
  const [by, setBy] = useState<GroupBy>("source");
  const conversion = useQuery({
    queryKey: ["career-insights", "conversion", by],
    queryFn: ({ signal }) => fetchConversion(by, signal),
    retry: false,
  });

  const rows = conversion.data?.rows ?? [];
  const hasSmallSample = rows.some((row) => isSmallSample(row));
  const groupLabel = GROUP_BY_LABELS[conversion.data?.by ?? by];

  return (
    <section aria-labelledby="insights-conversion-heading" className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="space-y-1">
          <h2 id="insights-conversion-heading" className="text-lg font-medium text-ink">
            Conversion by group
          </h2>
          <p className="text-sm text-ink-soft">
            Application funnel stages and median days to first reply.
          </p>
        </div>
        <div
          role="group"
          aria-label="Group conversion by"
          className="inline-flex flex-wrap rounded-lg border border-rule bg-paper p-0.5"
        >
          {GROUP_BY_OPTIONS.map((option) => {
            const active = by === option;
            return (
              <button
                key={option}
                type="button"
                aria-pressed={active}
                onClick={() => setBy(option)}
                className={`rounded-md px-3 py-1.5 text-xs font-medium transition-colors ${
                  active
                    ? "bg-paper-high text-ink"
                    : "text-ink-soft hover:text-ink"
                }`}
              >
                {GROUP_BY_LABELS[option]}
              </button>
            );
          })}
        </div>
      </div>

      {conversion.isError ? (
        <div role="alert" className="aside aside-stop space-y-2 text-sm">
          <p>Could not load conversion data: {conversion.error.message}</p>
          <Button size="sm" onClick={() => void conversion.refetch()}>
            Try again
          </Button>
        </div>
      ) : conversion.isPending ? (
        <p className="desk-card text-sm text-ink-faint">Loading conversion rates…</p>
      ) : rows.length === 0 ? (
        <p className="desk-card text-sm text-ink-soft">
          No applications yet to measure conversion by {GROUP_BY_LABELS[by].toLowerCase()}.
        </p>
      ) : (
        <div className="space-y-3">
          {hasSmallSample ? (
            <p
              role="note"
              className="rounded-lg border border-attn/30 bg-attn-soft px-3 py-2 text-xs text-attn-text"
            >
              Small sample: groups with fewer than {SMALL_SAMPLE} submitted applications show
              counts instead of percentages.
            </p>
          ) : null}

          <div className="overflow-x-auto rounded-lg border border-rule bg-paper-raised">
            <table className="w-full border-collapse text-left text-sm">
              <thead>
                <tr className="border-b border-rule text-xs text-ink-faint">
                  <th scope="col" className="px-4 py-3 font-medium">{groupLabel}</th>
                  <th scope="col" className="px-4 py-3 text-right font-medium">Submitted</th>
                  <th scope="col" className="px-4 py-3 text-right font-medium">Replied</th>
                  <th scope="col" className="px-4 py-3 text-right font-medium">Interviewing</th>
                  <th scope="col" className="px-4 py-3 text-right font-medium">Offered</th>
                  <th scope="col" className="px-4 py-3 text-right font-medium">Rejected</th>
                  <th scope="col" className="px-4 py-3 text-right font-medium">Median reply</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-rule">
                {rows.map((row) => {
                  const small = isSmallSample(row);
                  return (
                    <tr key={row.key} data-small-sample={small ? "true" : "false"}>
                      <th scope="row" className="px-4 py-3 font-medium text-ink">
                        <span className="inline-flex flex-wrap items-center gap-2">
                          <span>{row.key}</span>
                          {small ? (
                            <span className="rounded bg-attn-soft px-1.5 py-0.5 text-xs font-normal text-attn-text">
                              Small sample
                            </span>
                          ) : null}
                        </span>
                      </th>
                      <td className="px-4 py-3 text-right font-mono tabular-nums text-ink">
                        {row.submitted.toLocaleString("en-US")}
                      </td>
                      <td className="px-4 py-3 text-right font-mono tabular-nums text-ink-soft">
                        {formatConversionCell(row.replied, row)}
                      </td>
                      <td className="px-4 py-3 text-right font-mono tabular-nums text-ink-soft">
                        {formatConversionCell(row.interviewing, row)}
                      </td>
                      <td className="px-4 py-3 text-right font-mono tabular-nums text-ink-soft">
                        {formatConversionCell(row.offered, row)}
                      </td>
                      <td className="px-4 py-3 text-right font-mono tabular-nums text-ink-soft">
                        {formatConversionCell(row.rejected, row)}
                      </td>
                      <td className="px-4 py-3 text-right font-mono tabular-nums text-ink-soft">
                        {formatMedianDays(row.median_days_to_reply)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </section>
  );
}
