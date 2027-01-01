"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { Download, Lock, Sparkles } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import {
  ApiError,
  request,
  type Profile,
  type Project,
  type Resume,
} from "@/lib/api";
import {
  ROLE_TRACKS,
  studioApi,
  type Evidence,
  type LineEdit,
  type RoleTrack,
  type StudioPreview,
  type StudioCodeApproval,
  type StudioJob,
  type StudioRequest,
} from "@/lib/studio-api";
import {
  destinations,
  evidenceLine,
  isEmptyCheck,
  requestKey,
  saveDestinations,
  savedAge,
  savedRequest,
  verdictOn,
  wantsLive,
  type Destination,
} from "@/lib/studio-refresh";
import { editsToSave, lineRequest, shownEdits, type ModelChoice } from "@/lib/studio-line";
import { LAYOUTS, layoutName, type LayoutChoice } from "@/lib/studio-layout";
import { EDITORIAL_OFF, editorialEdits, editorialRequest } from "@/lib/studio-editorial";
import { LatexDownload } from "@/components/latex-download";
import { CodeEvidenceReview } from "./code-evidence";
import { BulletTrace, DraftView } from "./draft-view";
import { EditorialOptions } from "./editorial-options";
import { EvidenceEditor } from "./evidence-editor";
import { JobPicker } from "./job-picker";
import { PlanView } from "./plan-view";
import { Readout } from "./readout";
import { WritingModel } from "./writing-model";

const SELECT =
  "rounded-[var(--radius)] border border-rule bg-paper px-2.5 py-1.5 text-sm text-ink";

type StudioWorkspaceProps = {
  candidateId: string;
  profiles: Profile[];
  resumes: Resume[];
  projects: Project[];
  initialProfileId: string;
  initialBaseResumeId: string;
  initialEvidence: Evidence | null;
  initialJob: StudioJob | null;
};

/** `askedAt`: how many times the choices had changed when it was asked for. */
type Answer = { body: StudioRequest; askedAt: number; preview: StudioPreview };

type Progress =
  | { phase: "idle" | "changed" | "cancelled" }
  | { phase: "drafting" | "checking"; askedAt: number }
  | { phase: "failed"; message: string };

function messageOf(error: unknown): string {
  return error instanceof ApiError ? error.message : "Something went wrong.";
}

function printable(project: Project): boolean {
  return project.resume_listed !== false && project.include !== false;
}

/** What leaves this computer on the next click, said before it does. */
function SendNotice({ lead, goesTo }: { lead: string; goesTo: Destination[] }) {
  return (
    <div className="space-y-1 text-xs text-ink-soft">
      <p>{lead}</p>
      <ul className="list-disc space-y-1 pl-4">
        {goesTo.map(({ to, what }) => (
          <li key={to}>
            <span className="font-medium text-ink">{to}:</span> {what}
          </li>
        ))}
      </ul>
    </div>
  );
}

function ProgressNote({
  progress,
  hasDraft,
  onCancel,
}: {
  progress: Progress;
  hasDraft: boolean;
  onCancel: () => void;
}) {
  if (progress.phase === "idle") return null;
  if (progress.phase === "failed") {
    return (
      <p className="text-xs text-stop" role="alert">
        {progress.message}
        {hasDraft ? " The draft below was kept." : ""}
      </p>
    );
  }
  if (progress.phase === "drafting" || progress.phase === "checking") {
    return (
      <div className="flex flex-wrap items-center gap-3 text-xs text-ink-soft">
        <span role="status">
          {progress.phase === "drafting"
            ? "Drafting from saved evidence…"
            : "Checking… You can edit the draft below while this runs."}
        </span>
        <Button size="sm" onClick={onCancel}>
          {progress.phase === "drafting" ? "Cancel" : "Cancel check"}
        </Button>
      </div>
    );
  }
  return (
    <p className="text-xs text-ink-soft" role="status">
      {progress.phase === "cancelled"
        ? "Cancelled. Anything already sent may still finish, but its answer is ignored."
        : "You changed the job or your choices, so that answer was not used. Synthesize again for a new one."}
    </p>
  );
}

export function StudioWorkspace(props: StudioWorkspaceProps) {
  const { candidateId, profiles, resumes, projects } = props;
  const [profileId, setProfileId] = useState(props.initialProfileId);
  const [baseResumeId, setBaseResumeId] = useState(props.initialBaseResumeId);
  const [track, setTrack] = useState<RoleTrack>("swe");
  const [job, setJob] = useState(props.initialJob);
  const [posting, setPosting] = useState(props.initialJob?.description ?? "");
  const [includeInternships, setIncludeInternships] = useState(true);
  const [skippedCerts, setSkippedCerts] = useState<string[]>([]);
  const [pickedProjects, setPickedProjects] = useState<string[]>([]);
  const [useModel, setUseModel] = useState(false);
  const [editorial, setEditorial] = useState(EDITORIAL_OFF);
  const [liveCode, setLiveCode] = useState(false);
  const [codeApprovals, setCodeApprovals] = useState<StudioCodeApproval[]>([]);
  const [liveProjects, setLiveProjects] = useState(true);
  const [replaceProjects, setReplaceProjects] = useState(true);
  const [modelProvider, setModelProvider] = useState<ModelChoice>("kaggle");
  // Null follows the page's choice. Kept apart from it: choosing here must not
  // read as a changed request and drop a draft on its way.
  const [ownLineModel, setOwnLineModel] = useState<ModelChoice | null>(null);
  const lineModel = ownLineModel ?? modelProvider;
  const [asked, setAsked] = useState<StudioRequest | null>(null);
  // The job the draft on screen was written for, which picking another leaves.
  const [draftJobId, setDraftJobId] = useState<string | null>(null);
  const [preview, setPreview] = useState<StudioPreview | null>(null);
  const [sections, setSections] = useState<Record<string, string[]>>({});
  const [ownerEdits, setOwnerEdits] = useState<string[]>([]);
  const [lineEdits, setLineEdits] = useState<LineEdit[]>([]);
  const [draftNumber, setDraftNumber] = useState(0);
  const [adopt, setAdopt] = useState(false);
  const [layout, setLayout] = useState<LayoutChoice>("");
  const [age, setAge] = useState<string | null>(null);
  const [offer, setOffer] = useState<Answer | null>(null);
  const [progress, setProgress] = useState<Progress>({ phase: "idle" });
  const inFlight = useRef<AbortController | null>(null);
  // Every change the owner makes to a draft counts up. An answer may replace
  // the draft by itself only while nothing was changed since it was settled.
  const touches = useRef(0);
  // Null until there is a draft.
  const settledAt = useRef<number | null>(null);
  // Typing in an open line is the owner's work too, and no save includes it.
  const openEditors = useRef(0);
  const touch = () => {
    touches.current += 1;
  };
  const countEditor = useCallback((change: 1 | -1) => {
    openEditors.current += change;
  }, []);
  useEffect(() => () => inFlight.current?.abort(), []);

  const evidence = useQuery({
    queryKey: ["studio-evidence", profileId],
    queryFn: () => studioApi.evidence(profileId),
    enabled: Boolean(profileId),
    initialData:
      profileId === props.initialProfileId
        ? (props.initialEvidence ?? undefined)
        : undefined,
  });
  const confirmedCerts = (evidence.data?.certifications ?? []).filter(
    (c) => c.verified && c.id,
  );

  const apply = ({ body, preview: result }: Answer) => {
    settledAt.current = touches.current;
    setAsked(body);
    setDraftJobId(job?.posting_id ?? null);
    setPreview(result);
    setAge(savedAge(result.evidence_saved_at, Date.now()));
    setSections(result.sections);
    setOwnerEdits([]);
    setLineEdits(editorialEdits(result));
    setDraftNumber((count) => count + 1);
    setCodeApprovals([]);
    save.reset();
    setOffer(null);
  };

  const save = useMutation({
    onMutate: () => {
      touch();
      return touches.current;
    },
    mutationFn: (chosen: LayoutChoice) => {
      if (!preview || !asked) throw new Error("Synthesize a draft first.");
      const changed = editsToSave(lineEdits, sections);
      const editedBy = shownEdits(lineEdits, sections).at(-1)?.answered_by ?? null;
      return studioApi.save({
        candidate_id: candidateId,
        profile_id: profileId || null,
        posting_id: draftJobId,
        base_resume_id: preview.base_resume_id,
        role_track: asked.role_track,
        selected_project_ids: preview.projects
          .filter((p) => p.chosen)
          .map((p) => p.id),
        selected_certification_ids: asked.selected_certification_ids,
        live_projects: asked.live_projects,
        live_code: asked.live_code,
        code_approvals: codeApprovals,
        job_description:
          asked.live_code || changed.length > 0 ? asked.job_description : undefined,
        project_rewrites: preview.projects.filter((p) => p.chosen && !asked.live_code).map((p) => ({
          project_id: p.id,
          original: p.original_description,
          tailored: p.tailored_description,
        })),
        include_internships: asked.include_internships,
        contact: preview.contact,
        sections,
        rewrites: preview.bullets
          .filter((b) => b.status === "rewritten")
          .map((b) => ({ original: b.original, tailored: b.tailored })),
        line_edits: changed,
        owner_edits: ownerEdits,
        tailored_by: preview.tailored_by ?? editedBy,
        layout: chosen || null,
        adopt: adopt && Boolean(profileId),
      });
    },
  });
  const saved = save.data?.resume;

  const makeBase = useMutation({
    mutationFn: (resumeId: string) =>
      request<Resume>(
        `/resumes/${resumeId}/set-base?profile_id=${encodeURIComponent(profileId)}`,
        {
          method: "POST",
        },
      ),
  });

  // Of the version on screen: a newer save is not the base yet.
  const isBase = makeBase.isSuccess && makeBase.variables === saved?.id;

  const wanted: StudioRequest = {
    candidate_id: candidateId,
    profile_id: profileId || null,
    base_resume_id: baseResumeId || null,
    job_description: posting,
    job_title: job?.title ?? null,
    role_track: track,
    selected_project_ids: pickedProjects.length > 0 ? pickedProjects : null,
    selected_certification_ids: confirmedCerts
      .map((c) => c.id as string)
      .filter((id) => !skippedCerts.includes(id)),
    include_internships: includeInternships,
    use_model: useModel,
    live_projects: liveProjects && !liveCode,
    live_code: liveCode,
    model_provider: modelProvider,
    replace_source_projects: replaceProjects && !liveCode,
    ...editorialRequest(editorial),
  };
  const wantedKey = requestKey(wanted);
  // Counted, so that a choice changed away and back still reads as changed.
  const [choices, setChoices] = useState({ key: wantedKey, changes: 0 });
  if (choices.key !== wantedKey) {
    setChoices({ key: wantedKey, changes: choices.changes + 1 });
  }
  const choicesNow = useRef(choices.changes);
  useEffect(() => {
    choicesNow.current = choices.changes;
  }, [choices.changes]);

  /** Shows, offers or drops one answer. False when the owner has moved on. */
  const settle = (answer: Answer): boolean => {
    const verdict = verdictOn({
      askedAt: answer.askedAt,
      choicesNow: choicesNow.current,
      hasDraft: settledAt.current !== null,
      hasOwnerWork: openEditors.current > 0 || touches.current !== settledAt.current,
      isEmptyCheck: isEmptyCheck(answer.preview),
    });
    if (verdict === "apply") apply(answer);
    if (verdict === "offer") setOffer(answer);
    return verdict !== "drop";
  };

  const run = async () => {
    inFlight.current?.abort();
    const controller = new AbortController();
    inFlight.current = controller;
    const askedAt = choices.changes;
    // A saved version already keeps the owner's work: a new draft may follow.
    if (save.isSuccess && save.context === touches.current) settledAt.current = touches.current;
    setOffer(null);
    const steps = wantsLive(wanted) ? [savedRequest(wanted), wanted] : [wanted];
    try {
      for (const body of steps) {
        setProgress({ phase: wantsLive(body) ? "checking" : "drafting", askedAt });
        const result = await studioApi.synthesize(body, controller.signal);
        if (controller.signal.aborted) return;
        if (!settle({ body, askedAt, preview: result })) {
          setProgress({ phase: "changed" });
          return;
        }
      }
      setProgress({ phase: "idle" });
    } catch (error) {
      // Cancelled, or replaced by a newer run, which reports for itself.
      if (controller.signal.aborted) return;
      setProgress({ phase: "failed", message: messageOf(error) });
    }
  };

  const cancel = () => {
    inFlight.current?.abort();
    setProgress({ phase: "cancelled" });
  };

  const isBusy = progress.phase === "drafting" || progress.phase === "checking";
  const isRepeat = isBusy && "askedAt" in progress && progress.askedAt === choices.changes;
  const goesTo = destinations(wanted);
  const saveGoesTo = asked && preview
    ? saveDestinations(asked, {
        projects: preview.projects.filter((p) => p.chosen).length,
        approvals: codeApprovals.length,
      })
    : [];

  const toggle = (list: string[], id: string) =>
    list.includes(id) ? list.filter((x) => x !== id) : [...list, id];

  return (
    <div className="space-y-12">
      <section
        aria-labelledby="inputs-heading"
        className="grid gap-8 lg:grid-cols-[minmax(0,1fr)_18rem]"
      >
        <div className="space-y-4">
          <h2 id="inputs-heading" className="font-display text-xl">
            The posting
          </h2>
          <div
            className="flex flex-wrap gap-1.5"
            role="radiogroup"
            aria-label="Role preset"
          >
            {ROLE_TRACKS.map((role) => (
              <button
                key={role.value}
                type="button"
                role="radio"
                aria-checked={track === role.value}
                onClick={() => setTrack(role.value)}
                className={`rounded-full border px-3 py-1 font-mono text-[11px] transition ${
                  track === role.value
                    ? "border-ink bg-ink text-paper"
                    : "border-rule text-ink-soft hover:text-ink"
                }`}
              >
                {role.label}
              </button>
            ))}
          </div>
          <p className="text-xs text-ink-faint">
            The job’s direct requirements rank projects first. The preset helps
            with postings that do not state requirements clearly.
          </p>
          <JobPicker
            job={job}
            onPick={(picked) => {
              setJob(picked);
              setPosting(picked.description ?? "");
            }}
            onClear={() => {
              setJob(null);
              setPosting("");
            }}
          />
          <label className="grid gap-1 text-xs text-ink-soft">
            {job?.description ? "The job description" : "Paste the job description"}
            <textarea
              className="min-h-56 rounded-[var(--radius)] border border-rule bg-paper px-3 py-2 text-sm text-ink"
              value={posting}
              onChange={(event) => setPosting(event.target.value)}
            />
          </label>
        </div>

        <div className="space-y-4 text-sm">
          <label className="grid gap-1 text-xs text-ink-soft">
            Profile
            <select
              className={SELECT}
              value={profileId}
              onChange={(e) => setProfileId(e.target.value)}
            >
              {profiles.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.label}
                </option>
              ))}
            </select>
          </label>
          <label className="grid gap-1 text-xs text-ink-soft">
            Start from
            <select
              className={SELECT}
              value={baseResumeId}
              onChange={(e) => setBaseResumeId(e.target.value)}
            >
              {resumes.map((r) => (
                <option key={r.id} value={r.id}>
                  v{r.version}
                  {r.is_default ? " (default)" : ""}
                </option>
              ))}
            </select>
          </label>
          <label className="flex items-center gap-2 text-xs">
            <input
              type="checkbox"
              className="accent-go"
              checked={includeInternships}
              onChange={(e) => setIncludeInternships(e.target.checked)}
            />
            Confirmed internships
          </label>
          <fieldset className="space-y-1">
            <legend className="text-xs text-ink-soft">
              Confirmed certifications
            </legend>
            {confirmedCerts.length === 0 ? (
              <p className="text-xs text-ink-faint">None confirmed yet.</p>
            ) : null}
            {confirmedCerts.map((cert) => (
              <label key={cert.id} className="flex items-center gap-2 text-xs">
                <input
                  type="checkbox"
                  className="accent-go"
                  checked={!skippedCerts.includes(cert.id as string)}
                  onChange={() =>
                    setSkippedCerts((list) => toggle(list, cert.id as string))
                  }
                />
                {cert.name}
              </label>
            ))}
          </fieldset>
          <fieldset className="space-y-1">
            <legend className="text-xs text-ink-soft">
              Projects (forks excluded; none ticked: ranked for the posting)
            </legend>
            {projects.filter((project) => !project.is_fork).map((project) => (
              <label
                key={project.id}
                className={`flex items-center gap-2 text-xs ${printable(project) ? "" : "text-ink-faint"}`}
              >
                <input
                  type="checkbox"
                  className="accent-go"
                  disabled={!printable(project)}
                  checked={pickedProjects.includes(project.id)}
                  onChange={() =>
                    setPickedProjects((list) => toggle(list, project.id))
                  }
                />
                {project.is_private ? (
                  <Lock className="h-3 w-3" aria-label="private" />
                ) : null}
                {project.name}
                {printable(project) ? null : (
                  <span>(evidence only: include or pin it on Résumés)</span>
                )}
              </label>
            ))}
          </fieldset>
          <label className="flex items-start gap-2 text-xs">
            <input type="checkbox" className="mt-0.5 accent-go" checked={replaceProjects && !liveCode} disabled={liveCode}
              onChange={(e) => setReplaceProjects(e.target.checked)} />
            <span>Use ranked GitHub projects as this draft’s Projects section.
              This replaces the base résumé’s project entries with the selected descriptions.
              Review the print preview before saving.</span>
          </label>
          <label className="flex items-start gap-2 text-xs">
            <input type="checkbox" className="mt-0.5 accent-go" checked={liveProjects && !liveCode} disabled={liveCode}
              onChange={(e) => setLiveProjects(e.target.checked)} />
            <span>Check current public GitHub projects before ranking (up to 20).
              Failed checks are left out of this catalog check.</span>
          </label>
          <label className="flex items-start gap-2 text-xs">
            <input type="checkbox" className="mt-0.5 accent-go" checked={liveCode}
              onChange={(e) => {
                setLiveCode(e.target.checked);
                if (e.target.checked) setModelProvider("configured");
              }} />
            <span>Use live GitHub code evidence</span>
          </label>
          <label className="flex items-start gap-2 text-xs">
            <input
              type="checkbox"
              className="mt-0.5 accent-go"
              checked={useModel}
              onChange={(e) => setUseModel(e.target.checked)}
            />
            <span>
              {liveCode
                ? "Revise supported résumé bullets for this job."
                : "Rewrite selected project descriptions for this job and revise supported résumé bullets."}
              Each rewrite is checked against its own source; unsupported claims keep the original.
            </span>
          </label>
          <EditorialOptions choice={editorial} onChange={setEditorial} />
          {useModel || editorial.isOn ? (
            <WritingModel value={modelProvider} onChange={setModelProvider} />
          ) : null}
          <SendNotice
            lead={
              goesTo.length > 0
                ? "You get a draft from saved evidence first. Then this is sent:"
                : "Made from saved evidence. Nothing leaves this computer."
            }
            goesTo={goesTo}
          />
          <Button
            variant="accent"
            size="lg"
            disabled={!posting.trim() || isRepeat}
            onClick={() => void run()}
          >
            <Sparkles aria-hidden />{" "}
            {isRepeat ? "Working…" : "Synthesize draft"}
          </Button>
          <ProgressNote
            progress={progress}
            hasDraft={preview !== null}
            onCancel={cancel}
          />
        </div>
      </section>

      {preview ? (
        <>
          <div className="space-y-2 border-t border-rule pt-4 text-xs text-ink-soft">
            <p>{evidenceLine(preview, age)}</p>
            {offer && offer.askedAt === choices.changes ? (
              <div className="flex flex-wrap items-center gap-3" role="status">
                <span>
                  {isEmptyCheck(offer.preview)
                    ? "The live check found nothing to use, so this draft was kept."
                    : "A new draft is ready. This one was kept because you worked on it."}
                </span>
                <Button
                  size="sm"
                  disabled={save.isPending}
                  onClick={() => apply(offer)}
                >
                  Use the new draft (replaces this one)
                </Button>
              </div>
            ) : null}
          </div>
          {preview.code_review ? (
            <CodeEvidenceReview
              review={preview.code_review}
              approvals={codeApprovals}
              onChange={(next) => {
                touch();
                setCodeApprovals(next);
              }}
            />
          ) : null}
          {preview.plan ? <PlanView plan={preview.plan} /> : null}
          <div className="grid gap-10 lg:grid-cols-[minmax(0,1fr)_20rem]">
            <DraftView
              preview={preview}
              sections={sections}
              ownerEdits={ownerEdits}
              onEditorCount={countEditor}
              onChange={(next, edits) => {
                touch();
                setSections(next);
                setOwnerEdits(edits);
              }}
              lineEdits={lineEdits}
              onTake={(next, edits) => {
                touch();
                setSections(next);
                setLineEdits(edits);
              }}
              draftNumber={draftNumber}
              lineModel={lineModel}
              onLineModel={setOwnLineModel}
              askForLine={(line, wish, signal) => {
                if (!asked) throw new Error("Synthesize a draft first.");
                return studioApi.changeLine(
                  lineRequest(asked, preview.base_resume_id, lineModel, line, wish),
                  signal,
                );
              }}
            />
            <Readout preview={preview} />
          </div>
          <section aria-labelledby="trace-heading" className="space-y-3">
            <h2 id="trace-heading" className="font-display text-xl">
              Each bullet, and what backs it
            </h2>
            <p className="text-xs text-ink-soft">
              {preview.calls > 0
                ? `${preview.calls} model call(s), answered by ${preview.tailored_by ?? "an unrecorded model"}.`
                : "No model was asked."}
            </p>
            <BulletTrace bullets={preview.bullets} />
          </section>
          <details className="border-t border-rule pt-4">
            <summary className="cursor-pointer font-mono text-xs text-ink-soft">
              Print preview (as generated, before your edits)
            </summary>
            <iframe
              title="Print preview"
              sandbox=""
              srcDoc={`<body style="font-family:sans-serif;font-size:13px;max-width:46rem">${preview.html}</body>`}
              className="mt-3 h-[36rem] w-full rounded-[var(--radius)] border border-rule bg-white"
            />
          </details>
          <section
            aria-labelledby="save-heading"
            className="flex flex-wrap items-center gap-4 border-t border-rule pt-6"
          >
            <h2 id="save-heading" className="sr-only">
              Save
            </h2>
            <label className="flex items-center gap-2 text-xs">
              <input
                type="checkbox"
                className="accent-go"
                checked={adopt}
                disabled={!profileId}
                onChange={(e) => setAdopt(e.target.checked)}
              />
              Make it this profile&rsquo;s base résumé
            </label>
            <label className="text-xs">Layout
              <select
                className="ml-2 max-w-full rounded border border-rule bg-paper p-2"
                value={layout}
                disabled={save.isPending}
                onChange={(e) => setLayout(e.target.value as LayoutChoice)}
              >
                {LAYOUTS.map((option) => (
                  <option key={option.value} value={option.value}>{option.label}</option>
                ))}
              </select>
            </label>
            <Button
              variant="default"
              disabled={save.isPending || codeApprovals.length > 12}
              onClick={() => save.mutate(layout)}
            >
              {save.isPending ? "Saving…" : "Save as a new version"}
            </Button>
            {saveGoesTo.length > 0 ? (
              <SendNotice
                lead="Saving checks this draft’s evidence again. This is sent:"
                goesTo={saveGoesTo}
              />
            ) : null}
            {save.error ? (
              <p className="text-xs text-stop" role="alert">
                {messageOf(save.error)}
              </p>
            ) : null}
            {saved && save.variables !== layout ? (
              <p className="text-xs text-ink-soft" role="status">
                v{saved.version} was saved before you changed the layout. Save again to get this one.
              </p>
            ) : null}
            {saved && save.variables === layout ? (
              <div
                className="flex flex-wrap items-center gap-3 text-xs"
                role="status"
              >
                <span>Saved as v{saved.version}.</span>
                {save.data?.layout ? <span>{layoutName(save.data.layout)} layout.</span> : null}
                <a
                  className="inline-flex items-center gap-1 underline-offset-4 hover:underline"
                  href={`/api/resumes/${saved.id}/file`}
                >
                  <Download className="h-3 w-3" aria-hidden /> PDF
                </a>
                <a
                  className="inline-flex items-center gap-1 underline-offset-4 hover:underline"
                  href={`/api/resumes/${saved.id}/docx`}
                >
                  <Download className="h-3 w-3" aria-hidden /> DOCX
                </a>
                <a
                  className="inline-flex items-center gap-1 underline-offset-4 hover:underline"
                  href={`/api/resumes/${saved.id}/latex`}
                  aria-describedby="latex-note"
                >
                  <Download className="h-3 w-3" aria-hidden /> Download LaTeX
                </a>
                <span id="latex-note" className="text-ink-soft">
                  The source, not compiled here, for editing in Overleaf.
                </span>
                <LatexDownload
                  path={`/api/resumes/${saved.id}/latex-pdf`}
                  subject={`résumé v${saved.version}`}
                />
                {!adopt && profileId ? (
                  <Button
                    size="sm"
                    disabled={makeBase.isPending || isBase}
                    onClick={() => makeBase.mutate(saved.id)}
                  >
                    {isBase
                      ? "Now the profile's base"
                      : "Make it the profile's base"}
                  </Button>
                ) : null}
              </div>
            ) : null}
          </section>
        </>
      ) : null}

      {profileId && evidence.data ? (
        <EvidenceEditor
          key={profileId + evidence.dataUpdatedAt}
          profileId={profileId}
          evidence={evidence.data}
          onSaved={() => void evidence.refetch()}
        />
      ) : null}
    </div>
  );
}
