"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DIFFICULTY_LABELS,
  INTERVIEW_TYPES,
  INTERVIEW_TYPE_LABELS,
  type ActiveDifficulty,
  type InterviewType,
} from "@/lib/interview-live";
import {
  MAX_PRACTICE_QUESTIONS,
  createPracticeSession,
  fetchBankQuestions,
  practiceErrorMessage,
  togglePracticeKey,
  type BankPage,
} from "@/lib/interview-live-insights";
import type { InitialRead } from "@/lib/interview-page-data";
import { deskDateTime } from "@/lib/text";

const PAGE_SIZE = 20;
const DIFFICULTIES: readonly ActiveDifficulty[] = ["easy", "medium", "hard"];
interface BankQuery {
  type: InterviewType | "";
  topic: string;
  difficulty: ActiveDifficulty | "";
  q: string;
  offset: number;
}

const FIRST_PAGE: BankQuery = { type: "", topic: "", difficulty: "", q: "", offset: 0 };

type BankResult = { query: BankQuery } & (
  | { page: BankPage; error?: never }
  | { page?: never; error: string }
);

function lastPageOffset(total: number) {
  return Math.max(0, Math.ceil(total / PAGE_SIZE) - 1) * PAGE_SIZE;
}

export function QuestionBankView({ initial }: { initial: InitialRead<BankPage> }) {
  const router = useRouter();
  const [query, setQuery] = useState<BankQuery>(FIRST_PAGE);
  const [result, setResult] = useState<BankResult>(() => initial.data
    ? { query: FIRST_PAGE, page: initial.data }
    : { query: FIRST_PAGE, error: initial.error });
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState<boolean>(false);
  const [topicInput, setTopicInput] = useState<string>("");
  const [searchInput, setSearchInput] = useState<string>("");
  const [selectedKeys, setSelectedKeys] = useState<string[]>([]);

  useEffect(() => {
    if (query === FIRST_PAGE) return;
    const controller = new AbortController();

    async function load() {
      try {
        const page = await fetchBankQuestions({ ...query, limit: PAGE_SIZE }, controller.signal);
        if (controller.signal.aborted) return;
        const lastOffset = lastPageOffset(page.total);
        if (query.offset > lastOffset) {
          setQuery((current) => (current === query ? { ...current, offset: lastOffset } : current));
          return;
        }
        setResult({ query, page });
      } catch (err) {
        if (!controller.signal.aborted) {
          setResult({ query, error: err instanceof Error ? err.message : "Could not load question bank." });
        }
      }
    }

    void load();
    return () => controller.abort();
  }, [query]);

  function handleApplySearch(event: FormEvent) {
    event.preventDefault();
    setQuery((current) => ({ ...current, topic: topicInput.trim(), q: searchInput.trim(), offset: 0 }));
  }

  function handleClearFilters() {
    setTopicInput("");
    setSearchInput("");
    setQuery({ ...FIRST_PAGE });
  }

  function handleToggleKey(key: string) {
    setSubmitError(null);
    setSelectedKeys((prev) => togglePracticeKey(prev, key, MAX_PRACTICE_QUESTIONS));
  }

  async function handleStartPractice() {
    if (selectedKeys.length === 0 || submitting) return;
    setSubmitting(true);
    setSubmitError(null);
    try {
      const session = await createPracticeSession({
        question_keys: selectedKeys,
        difficulty: "adaptive",
        duration_minutes: 15,
      });
      router.push(`/interview/live?session=${encodeURIComponent(session.id)}`);
    } catch (err) {
      setSubmitError(practiceErrorMessage(err));
      setSubmitting(false);
    }
  }

  const currentResult = result?.query === query ? result : null;
  const loading = currentResult === null;
  const error = currentResult?.error;
  const items = currentResult?.page?.items ?? [];
  const total = currentResult?.page?.total ?? 0;
  const { offset } = query;
  const lastOffset = lastPageOffset(total);
  const hasFilters = Boolean(query.type || query.difficulty || query.topic || query.q);
  const atCap = selectedKeys.length >= MAX_PRACTICE_QUESTIONS;
  const startIndex = total === 0 ? 0 : offset + 1;
  const endIndex = Math.min(total, offset + items.length);
  const hasPrev = offset > 0;
  const hasNext = offset < lastOffset;

  return (
    <div className="space-y-5">
      <form
        onSubmit={handleApplySearch}
        className="desk-card grid gap-3 sm:grid-cols-2 lg:grid-cols-5"
        aria-label="Filter questions"
      >
        <label className="flex flex-col gap-1 text-xs text-ink-soft">
          Search
          <input
            type="search"
            value={searchInput}
            onChange={(e) => setSearchInput(e.target.value)}
            placeholder="Keyword or phrase…"
            className="rounded-lg border border-rule bg-paper px-3 py-1.5 text-sm text-ink placeholder:text-ink-faint focus:border-brand focus:outline-none"
          />
        </label>

        <label className="flex flex-col gap-1 text-xs text-ink-soft">
          Type
          <select
            value={query.type}
            onChange={(e) => {
              const type = e.target.value as InterviewType | "";
              setQuery((current) => ({ ...current, type, offset: 0 }));
            }}
            className="rounded-lg border border-rule bg-paper px-2.5 py-1.5 text-sm text-ink focus:border-brand focus:outline-none"
          >
            <option value="">All types</option>
            {INTERVIEW_TYPES.map((t) => (
              <option key={t} value={t}>
                {INTERVIEW_TYPE_LABELS[t]}
              </option>
            ))}
          </select>
        </label>

        <label className="flex flex-col gap-1 text-xs text-ink-soft">
          Topic
          <input
            type="text"
            value={topicInput}
            onChange={(e) => setTopicInput(e.target.value)}
            placeholder="e.g. debugging"
            className="rounded-lg border border-rule bg-paper px-3 py-1.5 text-sm text-ink placeholder:text-ink-faint focus:border-brand focus:outline-none"
          />
        </label>

        <label className="flex flex-col gap-1 text-xs text-ink-soft">
          Difficulty
          <select
            value={query.difficulty}
            onChange={(e) => {
              const difficulty = e.target.value as ActiveDifficulty | "";
              setQuery((current) => ({ ...current, difficulty, offset: 0 }));
            }}
            className="rounded-lg border border-rule bg-paper px-2.5 py-1.5 text-sm text-ink focus:border-brand focus:outline-none"
          >
            <option value="">All difficulties</option>
            {DIFFICULTIES.map((d) => (
              <option key={d} value={d}>
                {DIFFICULTY_LABELS[d]}
              </option>
            ))}
          </select>
        </label>

        <div className="flex items-end gap-2">
          <Button type="submit" variant="secondary" size="sm" className="w-full sm:w-auto">
            Apply
          </Button>
          {hasFilters ? (
            <Button type="button" variant="ghost" size="sm" onClick={handleClearFilters}>
              Clear
            </Button>
          ) : null}
        </div>
      </form>

      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rule bg-paper-high px-4 py-3">
        <div className="flex flex-wrap items-center gap-3 text-xs text-ink-soft tabular-nums">
          <span className="font-mono text-ink" data-testid="practice-selection-count">
            {selectedKeys.length} / {MAX_PRACTICE_QUESTIONS} selected
          </span>
          {atCap ? (
            <span className="text-ink-soft" data-testid="practice-selection-cap">
              Up to {MAX_PRACTICE_QUESTIONS} questions per practice session.
            </span>
          ) : null}
        </div>
        <div className="flex items-center gap-2">
          {selectedKeys.length > 0 ? (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              disabled={submitting}
              onClick={() => setSelectedKeys([])}
            >
              Clear selection
            </Button>
          ) : null}
          <Button
            type="button"
            variant="default"
            size="sm"
            disabled={selectedKeys.length === 0 || submitting}
            onClick={() => void handleStartPractice()}
          >
            {submitting ? "Starting…" : "Practise these"}
          </Button>
        </div>
      </div>

      {submitError ? (
        <p role="alert" className="aside aside-stop py-1 text-sm text-stop">
          {submitError}
        </p>
      ) : null}

      {error ? (
        <section className="desk-card space-y-3">
          <p role="alert" className="aside aside-stop py-1 text-sm text-stop">
            {error}
          </p>
          <Button variant="secondary" size="sm" onClick={() => setQuery((current) => ({ ...current }))}>
            Retry
          </Button>
        </section>
      ) : (
        <section className="desk-card overflow-x-auto p-0">
          {loading ? (
            <p role="status" className="p-4 text-sm text-ink-soft">
              Loading question bank…
            </p>
          ) : items.length === 0 ? (
            <div className="space-y-3 p-6" data-testid="questions-empty">
              <p className="text-sm text-ink-soft">
                {hasFilters
                  ? "No questions match those filters."
                  : "No questions are available in the bank yet."}
              </p>
              {hasFilters ? (
                <Button type="button" variant="secondary" size="sm" onClick={handleClearFilters}>
                  Clear filters
                </Button>
              ) : null}
            </div>
          ) : (
            <table className="w-full text-left text-sm" data-testid="questions-table">
              <thead className="border-b border-rule bg-paper-high text-xs text-ink-faint">
                <tr>
                  <th scope="col" className="w-10 px-4 py-2.5 font-medium">
                    <span className="sr-only">Select</span>
                  </th>
                  <th scope="col" className="px-4 py-2.5 font-medium">
                    Question
                  </th>
                  <th scope="col" className="px-4 py-2.5 font-medium">
                    Type &amp; topic
                  </th>
                  <th scope="col" className="px-4 py-2.5 font-medium">
                    Difficulty
                  </th>
                  <th scope="col" className="px-4 py-2.5 text-right font-medium">
                    Answered
                  </th>
                  <th scope="col" className="px-4 py-2.5 font-medium">
                    Last answered
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-rule">
                {items.map((question) => {
                  const checked = selectedKeys.includes(question.key);
                  const disabled = (!checked && atCap) || submitting;
                  return (
                    <tr key={question.key} className="align-top">
                      <td className="px-4 py-3">
                        <input
                          type="checkbox"
                          checked={checked}
                          disabled={disabled}
                          aria-label={`Select question: ${question.text}`}
                          onChange={() => handleToggleKey(question.key)}
                          className="mt-0.5 h-4 w-4 rounded border-rule accent-brand disabled:opacity-45"
                        />
                      </td>
                      <td className="px-4 py-3 text-ink">{question.text}</td>
                      <td className="px-4 py-3 text-xs text-ink-soft">
                        <div>{INTERVIEW_TYPE_LABELS[question.interview_type]}</div>
                        <div className="font-mono text-ink-faint">{question.topic}</div>
                      </td>
                      <td className="px-4 py-3">
                        <Badge variant="default">{DIFFICULTY_LABELS[question.difficulty]}</Badge>
                      </td>
                      <td className="px-4 py-3 text-right font-mono text-xs text-ink-soft tabular-nums">
                        {question.times_answered}
                      </td>
                      <td className="px-4 py-3 text-xs text-ink-faint whitespace-nowrap">
                        {question.last_answered_at
                          ? deskDateTime(question.last_answered_at)
                          : "Never answered"}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </section>
      )}

      {total > 0 ? (
        <div className="flex flex-wrap items-center justify-between gap-3 text-xs text-ink-soft tabular-nums">
          <span data-testid="questions-pagination-summary">
            Showing {startIndex}–{endIndex} of {total}
          </span>
          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="secondary"
              size="sm"
              disabled={!hasPrev || loading}
              onClick={() => setQuery((current) => ({ ...current, offset: Math.max(0, current.offset - PAGE_SIZE) }))}
            >
              Previous
            </Button>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              disabled={!hasNext || loading}
              onClick={() => setQuery((current) => ({ ...current, offset: Math.min(lastOffset, current.offset + PAGE_SIZE) }))}
            >
              Next
            </Button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
