"use server";

import { revalidatePath } from "next/cache";
import { ApiError, api } from "@/lib/api";

export interface ReviewResult {
  ok: boolean;
  message: string;
  /** What the owner had typed when an approval was refused: React empties the form. */
  typed?: { answers: Record<string, string>; note: string };
}

/** Pause or continue sending. Returns what went wrong, or null. */
export async function setSendingPaused(paused: boolean): Promise<string | null> {
  try {
    await api.updateWorkerControls({ sending_paused: paused });
  } catch (error) {
    if (error instanceof ApiError) return error.message;
    throw error;
  }
  revalidatePath("/review");
  return null;
}

const APPROVED = "Approved and queued to be sent. If something has changed, it comes back here instead.";
const APPROVED_WHILE_PAUSED =
  "Approved. Sending is paused, so it will be sent when sending continues.";

/** What to say of a stored approval. It stands even if the controls cannot be read. */
async function approvedMessage(): Promise<string> {
  try {
    return (await api.workerControls()).sending_paused ? APPROVED_WHILE_PAUSED : APPROVED;
  } catch (error) {
    if (error instanceof ApiError) return APPROVED;
    throw error;
  }
}

/**
 * Approve an application, carrying whatever the owner typed for the questions
 * the agent could not answer.
 *
 * The answers are passed through exactly as entered. CLAUDE.md §2.2 — these go
 * onto a real application and some of them have legal weight, so nothing here
 * rewrites, expands, or "cleans up" what the owner wrote.
 *
 * `reviewFingerprint` names what this page showed. The API refuses an older one,
 * and the page is read again so the owner looks at what would be sent now.
 *
 * `asked` is each question as shown, by its key. A refusal hands the answers back
 * under those, so an answer never moves to a question that was worded differently.
 */
export async function approve(
  applicationId: string,
  reviewFingerprint: string | null,
  asked: Record<string, string>,
  _prev: ReviewResult | null,
  form: FormData,
): Promise<ReviewResult> {
  const answers: Record<string, string> = {};
  for (const [field, value] of form.entries()) {
    if (!field.startsWith("answer:")) continue;
    const text = String(value).trim();
    if (text) answers[field.slice("answer:".length)] = text;
  }

  const note = String(form.get("note") ?? "").trim();

  try {
    await api.review(applicationId, {
      approve: true,
      answers,
      note: note || undefined,
      review_fingerprint: reviewFingerprint,
    });
  } catch (error) {
    if (!(error instanceof ApiError)) throw error;
    revalidatePath("/review");
    const typed = Object.entries(answers).map(([key, text]) => [asked[key], text]);
    return { ok: false, message: error.message, typed: { answers: Object.fromEntries(typed), note } };
  }

  const message = await approvedMessage();
  revalidatePath("/review");
  revalidatePath("/applications");
  revalidatePath("/");
  return { ok: true, message };
}

export async function reject(
  applicationId: string,
  _prev: ReviewResult | null,
  form: FormData,
): Promise<ReviewResult> {
  const note = String(form.get("note") ?? "").trim();

  try {
    await api.review(applicationId, { approve: false, note: note || undefined });
  } catch (error) {
    if (!(error instanceof ApiError)) throw error;
    // Refused because this page is old: show what the application is now.
    revalidatePath("/review");
    return { ok: false, message: error.message };
  }

  revalidatePath("/review");
  revalidatePath("/applications");
  revalidatePath("/");
  return { ok: true, message: "Rejected. Nothing was sent." };
}

export async function submitOtp(
  applicationId: string,
  _prev: ReviewResult | null,
  form: FormData,
): Promise<ReviewResult> {
  const code = String(form.get("code") ?? "").trim();
  if (!code) return { ok: false, message: "Enter the code the site sent you." };

  try {
    await api.otp(applicationId, code);
  } catch (error) {
    if (error instanceof ApiError) return { ok: false, message: error.message };
    throw error;
  }

  revalidatePath("/review");
  revalidatePath("/applications");
  return { ok: true, message: "Code accepted. The run resumed." };
}

/**
 * Record that the owner has read one blocking finding, on the version shown.
 * The API refuses a version that is no longer current and a profile mismatch.
 */
export async function acknowledgeFinding(
  applicationId: string,
  versionId: string,
  findingId: string,
): Promise<ReviewResult> {
  try {
    await api.acknowledgeFinding(applicationId, versionId, findingId);
  } catch (error) {
    if (error instanceof ApiError) return { ok: false, message: error.message };
    throw error;
  }

  revalidatePath("/review");
  return { ok: true, message: "Acknowledged." };
}

/**
 * Tailor this posting a second time with the other provider, for a comparison.
 *
 * On demand rather than on every application, and that is a §2.8 decision: each
 * remote side is another upload of the owner's résumé to a third party. The
 * tailoring cache means asking twice for the same posting sends nothing.
 */
export async function compareTailoring(
  applicationId: string,
  _prev: ReviewResult | null,
  form: FormData,
): Promise<ReviewResult> {
  // Empty means "whatever real tailoring would use" — the shipped default, and
  // the one that costs the owner no decision. A named provider applies to this
  // comparison only; nothing about how applications route changes.
  const clouds = form
    .getAll("clouds")
    .map((value) => String(value).trim())
    .filter(Boolean);

  try {
    await api.compareTailoring(applicationId, clouds);
  } catch (error) {
    if (error instanceof ApiError) return { ok: false, message: error.message };
    throw error;
  }

  revalidatePath("/review");
  return {
    ok: true,
    message: clouds.length
      ? `Compared against ${clouds.join(", ")}. Every version is below — nothing else changed.`
      : "Compared. Both versions are below.",
  };
}

/**
 * Choose the version that gets uploaded.
 *
 * The id is validated server-side against the two that were actually compared —
 * this decides the file an employer receives.
 */
export async function selectTailoring(
  applicationId: string,
  _prev: ReviewResult | null,
  form: FormData,
): Promise<ReviewResult> {
  const resumeId = String(form.get("resume_id") ?? "").trim();
  if (!resumeId) return { ok: false, message: "No version was chosen." };

  try {
    await api.selectTailoring(applicationId, resumeId);
  } catch (error) {
    if (error instanceof ApiError) return { ok: false, message: error.message };
    throw error;
  }

  revalidatePath("/review");
  return { ok: true, message: "This version will be the one uploaded." };
}

/**
 * Save an edit to the résumé this application is about to send.
 *
 * Scoped to the application: it becomes this one's attached document and the
 * profile's base is untouched unless the owner ticks `adopt`. On the review
 * screen the subject is a single employer, and quietly making one posting's
 * phrasing the starting point for every future application is not what fixing
 * a line means.
 *
 * Shares its payload shape with `saveResumeEdit` because both drive the same
 * editor component — a section is newline-separated text, and blank lines are
 * dropped server-side so the screen and the server agree on what is empty.
 */
export async function saveApplicationResume(
  applicationId: string,
  _prev: ReviewResult | null,
  form: FormData,
): Promise<ReviewResult> {
  const sections: Record<string, string[]> = {};
  for (const [field, value] of form.entries()) {
    if (!field.startsWith("section:")) continue;
    sections[field.slice("section:".length)] = String(value).split("\n");
  }

  const contact = {
    name: String(form.get("contact:name") ?? "").trim(),
    email: String(form.get("contact:email") ?? "").trim(),
    phone: String(form.get("contact:phone") ?? "").trim(),
    location: String(form.get("contact:location") ?? "").trim(),
    links: String(form.get("contact:links") ?? "")
      .split("\n")
      .map((line) => line.trim())
      .filter(Boolean),
  };

  const adopt = form.get("adopt") === "on";

  try {
    await api.editApplicationResume(applicationId, { contact, sections, adopt });
  } catch (error) {
    if (error instanceof ApiError) return { ok: false, message: error.message };
    throw error;
  }

  revalidatePath("/review");
  revalidatePath("/applications");
  if (adopt) revalidatePath("/resumes");
  return {
    ok: true,
    message: adopt
      ? "Saved. This application will send the edit, and it is now your base résumé."
      : "Saved. This application will send the edit — your base résumé is unchanged.",
  };
}
