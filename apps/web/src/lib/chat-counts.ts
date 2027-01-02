/** Labels for exact totals computed by retrieval, never counted by the model. */
interface MatchCounts {
  matchedTotal?: number | null;
  matchedRole?: string | null;
  titleWords?: string[];
  relatedTotal?: number;
  matchedTerm?: string | null;
  matchedCompanies?: string[];
  companiesTotal?: number | null;
  /** The place the count was narrowed to: "Los Angeles", "Bay Area". */
  place?: string | null;
}

/** Where the counted postings are, so a city's count is not read as the whole area's. */
export function countedWhere(place?: string | null): string {
  if (!place) return "in your search area";
  return place === "Bay Area" ? "in the Bay Area" : `in ${place}`;
}

export function countedMatches(turn: MatchCounts): string | null {
  const total = turn.matchedTotal ?? null;
  if (total === null) return null;
  const plural = total === 1 ? "" : "s";
  const where = countedWhere(turn.place);
  if (turn.matchedRole) {
    return `${total.toLocaleString("en-US")} open ${turn.matchedRole} posting${plural} ${where}`;
  }
  if (turn.titleWords?.length) {
    const related = turn.relatedTotal ? `, then ${turn.relatedTotal.toLocaleString("en-US")} related without it` : "";
    return `${total.toLocaleString("en-US")} open posting${plural} with ${turn.titleWords.join(" and ")} in the title, ${where}${related}`;
  }
  if (turn.matchedTerm) {
    return `${total.toLocaleString("en-US")} open posting${plural} at ${(turn.companiesTotal ?? 0).toLocaleString("en-US")} companies mentioning ${turn.matchedTerm} ${where}; mentions do not necessarily mean required skills`;
  }
  if (turn.matchedCompanies?.length) {
    return `${total.toLocaleString("en-US")} open posting${plural} at ${turn.matchedCompanies.join(" or ")} ${where}`;
  }
  return null;
}

/** The feed has no place filter, so after a city's count it holds more than those. */
export function feedLinkLabel(beyondTheList: number, place?: string | null): string {
  if (place) return "see your whole search area on the feed";
  return beyondTheList > 0 ? `${beyondTheList.toLocaleString("en-US")} more on the feed` : "see them all on the feed";
}
