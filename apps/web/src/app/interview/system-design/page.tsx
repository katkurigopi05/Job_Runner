import { SystemDesignWorkspace } from "@/components/interview-design/system-design-workspace";

export default function InterviewSystemDesignPage() {
  return (
    <div className="space-y-6">
      <header className="space-y-1">
        <p className="desk-eyebrow">System-design practice</p>
        <h1>System Design Whiteboard</h1>
        <p className="desk-subtitle">
          Sketch architectures locally, pair each diagram with structured notes, and export PNG
          snapshots in your browser without sending anything off this machine.
        </p>
      </header>
      <SystemDesignWorkspace />
    </div>
  );
}
