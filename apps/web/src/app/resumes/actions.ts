"use server";

import { revalidatePath } from "next/cache";
import { ApiError, api } from "@/lib/api";

const API = process.env.JOBRUNNER_API ?? "http://127.0.0.1:8000";

export interface UploadResult {
  ok: boolean;
  message: string;
}

/**
 * Upload a résumé and optionally make it a profile's base.
 *
 * The file is streamed through this server rather than posted from the
 * browser: the API refuses non-loopback callers and has no CORS layer, and a
 * résumé is PII that should not take a detour it does not need (§2.8).
 *
 * Parsing happens at upload, so a file the parser cannot read fails here —
 * while you are watching — rather than mid-application later.
 */
export async function uploadResume(
  _prev: UploadResult | null,
  form: FormData,
): Promise<UploadResult> {
  const file = form.get("file");
  const candidateId = String(form.get("candidate_id") ?? "");
  const profileId = String(form.get("profile_id") ?? "");

  if (!(file instanceof File) || file.size === 0) {
    return { ok: false, message: "Choose a file first." };
  }
  if (!candidateId) {
    return { ok: false, message: "No candidate to attach this to." };
  }

  const upload = new FormData();
  upload.set("candidate_id", candidateId);
  upload.set("file", file, file.name);
  upload.set("is_default", "true");

  const created = await fetch(`${API}/resumes`, { method: "POST", body: upload }).catch(() => null);
  if (created === null) {
    return { ok: false, message: `Cannot reach the API at ${API}. Is \`make api\` running?` };
  }
  if (!created.ok) {
    const body = await created.json().catch(() => null);
    return { ok: false, message: body?.error?.message ?? `Upload failed (${created.status}).` };
  }

  const resume = await created.json();

  // A résumé nothing points at is a résumé no application will send.
  if (profileId) {
    const linked = await fetch(
      `${API}/resumes/${resume.id}/set-base?profile_id=${encodeURIComponent(profileId)}`,
      { method: "POST" },
    ).catch(() => null);
    if (linked === null || !linked.ok) {
      return {
        ok: false,
        message: `Uploaded as v${resume.version}, but could not set it as the profile's base.`,
      };
    }
  }

  revalidatePath("/resumes");
  revalidatePath("/review");
  return {
    ok: true,
    message: `Uploaded as v${resume.version} and set as the base résumé. Check the parse below — what you see is what an ATS gets.`,
  };
}


/**
 * Save an edited résumé.
 *
 * The lines arrive as one textarea per section, split on newlines. Blank lines
 * are dropped server-side rather than here, so what the owner sees in the box
 * is what the server judges — a client that pre-trimmed would disagree with the
 * emptiness check and refuse an edit the screen showed as filled.
 */
export async function saveResumeEdit(
  resumeId: string,
  _prev: UploadResult | null,
  form: FormData,
): Promise<UploadResult> {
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

  try {
    const saved = await api.editResume(resumeId, { contact, sections });
    revalidatePath("/resumes");
    revalidatePath("/review");
    return {
      ok: true,
      message: `Saved as v${saved.version}. Profiles using the old one now use this.`,
    };
  } catch (error) {
    if (error instanceof ApiError) return { ok: false, message: error.message };
    throw error;
  }
}


export interface ProjectActionResult {
  ok: boolean;
  message: string;
}

/**
 * Link a GitHub repository to the résumé project it backs.
 *
 * A link lets tailoring name what that repository's own dependency files
 * declare, on that project's bullets and no other's (CLAUDE.md §2.1). It is
 * set here, by the owner, and by nothing an assistant can call.
 */
export async function linkProject(
  _prev: ProjectActionResult | null,
  form: FormData,
): Promise<ProjectActionResult> {
  const projectId = String(form.get("project_id") ?? "");
  const entry = String(form.get("resume_entry") ?? "").trim();
  if (!projectId) return { ok: false, message: "No repository to link." };
  try {
    await api.linkProject(projectId, entry || null);
  } catch (error) {
    return { ok: false, message: error instanceof ApiError ? error.message : "Link failed." };
  }
  revalidatePath("/resumes");
  return { ok: true, message: entry ? `linked to ${entry}` : "unlinked" };
}

export async function curateProject(
  projectId: string,
  patch: { include?: boolean | null; pinned?: boolean },
): Promise<ProjectActionResult> {
  try {
    await api.updateProject(projectId, patch);
  } catch (error) {
    return { ok: false, message: error instanceof ApiError ? error.message : "Update failed." };
  }
  revalidatePath("/resumes");
  revalidatePath("/resumes/studio");
  return { ok: true, message: "Updated repository curation." };
}

/** Re-read the owner's repositories, and the dependency files of any pushed to since. */
export async function syncProjects(
  _prev: ProjectActionResult | null,
  form: FormData,
): Promise<ProjectActionResult> {
  const candidateId = String(form.get("candidate_id") ?? "");
  const username = String(form.get("username") ?? "").trim();
  const includePrivate = form.get("include_private") === "on";
  const token = String(form.get("token") ?? "").trim() || null;
  if (!candidateId || !username) return { ok: false, message: "A GitHub username is needed." };
  try {
    const result = await api.syncProjects(candidateId, username, { includePrivate, token });
    revalidatePath("/resumes");
    revalidatePath("/resumes/studio");
    const skipped = result.dependencies_skipped
      ? `; ${result.dependencies_skipped} left for the next sync (GitHub rate limit)`
      : "";
    return {
      ok: true,
      message: `${result.total} repositories; dependency files read for ${result.dependencies_read}${skipped}`,
    };
  } catch (error) {
    return { ok: false, message: error instanceof ApiError ? error.message : "Sync failed." };
  }
}
