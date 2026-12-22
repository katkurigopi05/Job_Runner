import { InsightsWorkspace } from "@/components/insights/insights-workspace";

export default function InsightsPage() {
  return (
    <div className="space-y-6">
      <header className="space-y-1">
        <p className="desk-eyebrow">Career analytics</p>
        <h1>Insights</h1>
        <p className="desk-subtitle">
          Application conversion by group, employers&apos; posted salary ranges, and weekly skill
          demand from your local data.
        </p>
      </header>
      <InsightsWorkspace />
    </div>
  );
}
