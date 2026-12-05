import { Assistant } from "@/components/assistant";
import { assistantDefault } from "@/lib/api";

export const metadata = { title: "Assistant · Jobrunner" };

export default async function ChatPage() {
  const provider = await assistantDefault();
  return (
    <div className="space-y-8">
      <header>
        <h1 className="text-display leading-[1.05] tracking-tight">Assistant</h1>
        <p className="mt-3 max-w-prose text-ink-soft">
          Answers grounded in your own data. The assistant does not
          draft work-authorization, sponsorship, employment-history, or salary answers — those are
          copied from your profile word for word, because a wrong one has consequences.
        </p>
      </header>

      {/* Clamped rather than fixed: 34rem was chosen when this panel had one
          header row, and every row added since — the provider picker, the mail
          gate — ate into it until the content no longer fit. A viewport-relative
          height with a floor and a ceiling grows with the panel instead of
          silently overflowing the next time a control is added. */}
      <div className="h-[clamp(28rem,70vh,44rem)]">
        <Assistant defaultProvider={provider} />
      </div>

      <p className="max-w-prose text-xs leading-relaxed text-ink-faint">
        {provider === "kaggle" ? (
          "For model-backed questions, Kaggle runs inference in your connected notebook. Recruiter mail sharing is controlled per question."
        ) : (
          <>For local answers, start Ollama with <code>ollama serve</code>.</>
        )}
      </p>
    </div>
  );
}
