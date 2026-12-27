import { request } from "@/lib/api";
import { fetchApplicationOptions } from "@/lib/companion";
import { fetchReadiness } from "@/lib/interview-live";

export type InitialRead<T> = { data: T; error?: never } | { data?: never; error: string };

export async function initialRead<T>(read: Promise<T>, fallback: string): Promise<InitialRead<T>> {
  try {
    return { data: await read };
  } catch (error) {
    return { error: error instanceof Error ? error.message : fallback };
  }
}

async function resumeOptions() {
  const [candidate] = await request<{ id: string }[]>("/candidates");
  if (!candidate) return [];
  const resumes = await request<{ id: string; version: number; is_default: boolean }[]>(
    `/resumes?candidate_id=${encodeURIComponent(candidate.id)}`,
  );
  return resumes.map((resume) => ({
    id: resume.id,
    label: `v${resume.version}${resume.is_default ? " · default" : ""}`,
    isDefault: resume.is_default,
  }));
}

export async function livePageData(hasSession: boolean) {
  const [readiness, applications, resumes] = await Promise.all([
    initialRead(fetchReadiness(), "Could not load interview readiness."),
    hasSession ? [] : fetchApplicationOptions().catch(() => []),
    hasSession ? [] : resumeOptions().catch(() => []),
  ]);
  return { readiness, applications, resumes };
}

export type LivePageData = Awaited<ReturnType<typeof livePageData>>;
