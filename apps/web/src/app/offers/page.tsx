import { OffersBoard } from "@/components/offers/offers-board";

export default function OffersPage() {
  return (
    <div className="space-y-6">
      <header className="space-y-1">
        <p className="desk-eyebrow">Offers</p>
        <h1>Offers</h1>
        <p className="desk-subtitle">
          Enter each offer yourself and compare them by plain arithmetic. Offers stay on this
          machine: no model, assistant or MCP tool reads them.
        </p>
      </header>
      <OffersBoard />
    </div>
  );
}
