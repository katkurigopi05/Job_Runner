"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent } from "react";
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
  togglePracticeKey,
  type BankQuestion,
} from "@/lib/interview-live-insights";
import { deskDateTime } from "@/lib/text";

const PAGE_SIZE = 20;
const DIFFICULTIES: readonly ActiveDifficulty[] = ["easy", "medium", "hard"];

export function QuestionBankView() {
  const router = useRouter();
  const [items, setItems] = useState<BankQuestion[]>([]);
  const [total, setTotal] = useState<number>(0);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState<boolean>(false);

  const [typeFilter, setTypeFilter] = useState<InterviewType | "">("");
  const [difficultyFilter, setDifficultyFilter] = useState<ActiveDifficulty | "">("");
  const [topicInput, setTopicInput] = useState<string>("");
  const [topicFilter, setTopicFilter] = useState<string>("");
  const [searchInput, setSearchInput] = useState<string>("");
  const [searchFilter, setSearchFilter] = useState<string>("");
  const [offset, setOffset] = useState<number>(0);

  const [selectedKeys, setSelectedKeys] = useState<string[]>([]);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const page = await fetchBankQuestions({
        type: typeFilter,
        topic: topicFilter,
        difficulty: difficultyFilter,
        q: searchFilter,
        limit: PAGE_SIZE,
        offset,
      });
      setItems(page.items);
      setTotal(page.total);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load question bank.");
    } finally {
      setLoading(false);
    }
  }, [typeFilter, topicFilter, difficultyFilter, searchFilter, offset]);

  useEffect(() => {
    void load();
  }, [load]);

  function handleApplySearch(event: FormEvent) {
    event.preventDefault();
    setTopicFilter(topicInput.trim());
    setSearchFilter(searchInput.trim());
    setOffset(0);
  }

  function handleClearFilters() {
    setTypeFilter("");
    setDifficultyFilter("");
    setTopicInput("");
    setTopicFilter("");
    setSearchInput("");
    setSearchFilter("");
    setOffset(0);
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
      setSubmitError(err instanceof Error ? err.message : "Could not start practice session.");
      setSubmitting(false);
    }
  }

  const hasFilters = Boolean(typeFilter || difficultyFilter || topicFilter || searchFilter);
  const atCap = selectedKeys.length >= MAX_PRACTICE_QUESTIONS;
  const startIndex = total === 0 ? 0 : offset + 1;
  const endIndex = Math.min(total, offset + items.length);
  const hasPrev = offset > 0;
  const hasNext = offset + PAGE_SIZE < total;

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
            value={typeFilter}
            onChange={(e) => {
              setTypeFilter(e.target.value as InterviewType | "");
              setOffset(0);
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
            value={difficultyFilter}
            onChange={(e) => {
              setDifficultyFilter(e.target.value as ActiveDifficulty | "");
              setOffset(0);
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
          <Button variant="secondary" size="sm" onClick={() => void load()}>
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
              onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
            >
              Previous
            </Button>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              disabled={!hasNext || loading}
              onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
            >
              Next
            </Button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
