import {
  LOCKABLE_SECTIONS,
  MAX_SAMPLE,
  type EditorialChoice,
} from "@/lib/studio-editorial";

/** The editorial checkbox, and what it needs once it is ticked. */
export function EditorialOptions({
  choice,
  onChange,
}: {
  choice: EditorialChoice;
  onChange: (choice: EditorialChoice) => void;
}) {
  const { isOn, sample, locked } = choice;
  return (
    <div className="space-y-2">
      <label className="flex items-start gap-2 text-xs">
        <input
          type="checkbox"
          className="mt-0.5 accent-go"
          checked={isOn}
          onChange={(e) => onChange({ ...choice, isOn: e.target.checked })}
        />
        <span>
          Improve wording even when no keyword is missing (up to 8 bullets).
          Employers, dates, tools, figures and scope stay as you wrote them.
        </span>
      </label>
      {isOn ? (
        <div className="space-y-2 pl-6">
          <label className="grid gap-1 text-xs text-ink-soft">
            A sample of your writing (optional)
            <textarea
              className="min-h-20 rounded-[var(--radius)] border border-rule bg-paper px-2 py-1 text-sm text-ink"
              maxLength={MAX_SAMPLE}
              value={sample}
              aria-describedby="sample-note"
              onChange={(e) => onChange({ ...choice, sample: e.target.value })}
            />
          </label>
          <p id="sample-note" className="text-xs text-ink-soft">
            The sample is sent to the writing model you choose, for style only.
            Nothing it says is used as a fact, and it is not saved.
          </p>
          <fieldset className="space-y-1">
            <legend className="text-xs text-ink-soft">
              Never send these to a model
            </legend>
            {LOCKABLE_SECTIONS.map(({ value, label }) => (
              <label key={value} className="flex items-center gap-2 text-xs">
                <input
                  type="checkbox"
                  className="accent-go"
                  checked={locked.includes(value)}
                  onChange={(e) =>
                    onChange({
                      ...choice,
                      locked: e.target.checked
                        ? [...locked, value]
                        : locked.filter((section) => section !== value),
                    })
                  }
                />
                {label}
              </label>
            ))}
          </fieldset>
        </div>
      ) : null}
    </div>
  );
}
