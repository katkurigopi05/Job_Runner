import type { StudioPlan, StudioPlanNeed, StudioSource } from "./studio-api";

export function place(source: StudioSource): string {
  if (source.kind === "project_metadata" || source.kind === "repo_evidence") {
    return `the GitHub project ${source.ref}`;
  }
  const section = source.ref.split(":")[0];
  if (section === "preamble") return "the top of your résumé";
  const words = section.replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export const MAX_CONCERNS = 3;

/** "Python", or "Python or Go" when the posting takes any one of them. */
export function needName(need: StudioPlanNeed): string {
  const choices = [need.term, ...need.or_any];
  if (choices.length === 1) return need.term;
  return `${choices.slice(0, -1).join(", ")} or ${choices[choices.length - 1]}`;
}

/** "you have this in Experience and Skills", or "not in your résumé" for a gap. */
export function whereItIs(need: StudioPlanNeed): string {
  const places = [...new Set(need.sources.map(place))];
  if (places.length === 0) return "not in your résumé";
  const last = places[places.length - 1];
  const joined =
    places.length === 1 ? last : `${places.slice(0, -1).join(", ")} and ${last}`;
  return `you have ${need.or_any.length > 0 ? need.term : "this"} in ${joined}`;
}

/** What is missing or unsaid beyond the needs, which already say so themselves. */
export function planNotes(plan: StudioPlan): string[] {
  const shown = plan.top_needs.filter((need) => need.sources.length === 0).length;
  // Gaps follow the needs' order, so the needs' own come first.
  return [...plan.gaps.slice(shown), ...plan.unknowns];
}

/** The first few things a recruiter may question. */
export function planConcerns(plan: StudioPlan): string[] {
  return plan.concerns.slice(0, MAX_CONCERNS);
}
