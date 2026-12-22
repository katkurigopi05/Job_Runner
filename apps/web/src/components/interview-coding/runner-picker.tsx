import { Button } from "@/components/ui/button";
import { RUNNER_LABELS, type RunnerName, type RunnerStatus } from "@/lib/interview-coding";

interface RunnerPickerProps {
  runners: RunnerStatus[];
  selected: RunnerName | undefined;
  checking: boolean;
  onSelect: (name: RunnerName) => void;
  onCheckAgain: () => void;
}

export function RunnerPicker({ runners, selected, checking, onSelect, onCheckAgain }: RunnerPickerProps) {
  return (
    <fieldset className="space-y-2">
      <legend className="text-xs text-ink-soft">Runner</legend>
      {runners.map((runner) => {
        const { label, detail } = RUNNER_LABELS[runner.name];
        return (
          <label key={runner.name} className="flex items-start gap-2 text-sm">
            <input
              type="radio"
              name="runner"
              value={runner.name}
              className="mt-1 accent-brand"
              checked={selected === runner.name}
              disabled={!runner.available}
              onChange={() => onSelect(runner.name)}
            />
            <span>
              {label}{runner.default ? " (default)" : ""}
              <span className="block text-xs text-ink-faint">{detail}</span>
              {runner.available ? null : (
                <span className="block text-xs text-stop">
                  Unavailable: {runner.reason || "no reason given"}
                </span>
              )}
            </span>
          </label>
        );
      })}
      {runners.some((runner) => !runner.available) ? (
        <Button size="sm" variant="outline" disabled={checking} onClick={onCheckAgain}>
          {checking ? "Checking…" : "Check again"}
        </Button>
      ) : null}
    </fieldset>
  );
}
