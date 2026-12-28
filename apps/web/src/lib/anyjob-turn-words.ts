/** Endings that say a speaker is not finished. Another language passes its own lists, or empty ones. */
export type TurnWords = {
  /** Words or phrases that promise more: "and", "because". Not "though", which often ends one. */
  connecting: readonly string[];
  /** Words or phrases said while thinking: "um", "you know". */
  fillers: readonly string[];
};

export const ENGLISH_TURN_WORDS: TurnWords = {
  connecting: [
    "and", "but", "or", "so", "because", "then", "if", "when", "while", "where",
    "which", "who", "although", "unless", "until", "since", "as", "than",
    "with", "without", "to", "of", "for", "from", "by", "in", "on", "at", "into",
    "about", "the", "a", "an", "my", "our", "their", "your", "is", "was", "were", "are",
  ],
  fillers: [
    "um", "umm", "uh", "uhh", "er", "erm", "hmm", "mm", "like", "well",
    "you know", "i mean", "let me think", "let me see",
  ],
};
