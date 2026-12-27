import { request } from "@/lib/api";
import { initialRead } from "@/lib/interview-page-data";
import { Interview, type Workspace } from "./interview";

export default async function InterviewPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const initial = await initialRead(
    request<Workspace>(`/applications/${encodeURIComponent(id)}/interview`),
    "Could not load interview prep.",
  );
  return <Interview key={id} applicationId={id} initial={initial} />;
}
