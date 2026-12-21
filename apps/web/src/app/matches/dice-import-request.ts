export type DiceQuery = {
  keyword: string;
  location?: string;
  workplace?: string;
  employment?: string;
  posted_date?: string;
  willing_to_sponsor?: true;
};

export function diceImportRequest(
  mode: "selection" | "search",
  query: DiceQuery,
  results: { result_set_id: string; page: number },
  selected: string[],
) {
  if (mode === "selection") {
    return { mode, result_set_id: results.result_set_id, dice_ids: selected };
  }
  return { mode, search: { ...query, page: results.page } };
}
