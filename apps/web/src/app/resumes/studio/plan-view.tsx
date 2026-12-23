import { Badge } from "@/components/ui/badge";
import type { StudioPlan } from "@/lib/studio-api";
import { needName, planConcerns, planNotes, whereItIs } from "@/lib/studio-plan";

export function PlanView({ plan }: { plan: StudioPlan }) {
  const notes = planNotes(plan);
  const concerns = planConcerns(plan);
  return (
    <section aria-labelledby="plan-heading" className="space-y-4">
      <h2 id="plan-heading" className="font-display text-xl">
        What this job most asks for
      </h2>
      {plan.role ? (
        <p className="text-sm text-ink-soft">Kind of role: {plan.role}</p>
      ) : null}
      {plan.top_needs.length > 0 ? (
        <ul className="space-y-3">
          {plan.top_needs.map((need) => (
            <li key={need.term} className="border-l-2 border-rule pl-3">
              <div className="flex flex-wrap items-center gap-2 text-sm">
                <span className="font-medium text-ink">{needName(need)}</span>
                <Badge variant={need.sources.length > 0 ? "go" : "stop"}>
                  {need.required ? "required" : "preferred"}
                </Badge>
                <span className="text-ink-soft">{whereItIs(need)}</span>
              </div>
              {need.sources.length > 0 ? (
                <p className="mt-0.5 text-xs text-ink-faint">
                  “{need.sources[0].excerpt}”
                </p>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
      {plan.lead_with.length > 0 ? (
        <div>
          <h3 className="text-xs text-ink-soft">
            Your own lines to put first, word for word
          </h3>
          <ol className="mt-1 list-decimal space-y-1 pl-5 text-sm text-ink">
            {plan.lead_with.map((line) => (
              <li key={line.line_id}>
                {line.text}{" "}
                <span className="font-mono text-[11px] text-ink-faint">
                  {line.serves.join(", ")}
                </span>
              </li>
            ))}
          </ol>
        </div>
      ) : null}
      {plan.projects.length > 0 ? (
        <div>
          <h3 className="text-xs text-ink-soft">Your projects that fit</h3>
          <ul className="mt-1 list-disc space-y-1 pl-5 text-sm text-ink">
            {plan.projects.map((project) => (
              <li key={project.name}>
                {project.name}{" "}
                <span className="font-mono text-[11px] text-ink-faint">
                  {project.serves.join(", ")}
                </span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {notes.length > 0 ? (
        <ul className="space-y-1 text-xs text-ink-soft">
          {notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      ) : null}
      {concerns.length > 0 ? (
        <div>
          <h3 className="text-xs text-ink-soft">
            What a recruiter may ask about
          </h3>
          <ul className="mt-1 list-disc space-y-1 pl-5 text-sm text-ink">
            {concerns.map((concern) => (
              <li key={concern}>{concern}</li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );
}
