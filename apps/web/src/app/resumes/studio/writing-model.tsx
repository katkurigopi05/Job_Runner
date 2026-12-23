import { WRITING_MODELS, type ModelChoice } from "@/lib/studio-line";

/** Which model does the writing. The page and each line panel show the same menu. */
export function WritingModel({
  value,
  isLocked = false,
  onChange,
}: {
  value: ModelChoice;
  isLocked?: boolean;
  onChange: (choice: ModelChoice) => void;
}) {
  return (
    <label className="block text-xs">Writing model
      <select className="ml-2 max-w-full rounded border border-rule bg-paper p-2"
        value={value}
        disabled={isLocked}
        onChange={(e) => onChange(e.target.value as ModelChoice)}>
        {WRITING_MODELS.map((model) => (
          <option key={model.value} value={model.value}>{model.label}</option>
        ))}
      </select>
    </label>
  );
}
