// Mock AI review routes for the coding page and the whiteboard (Playwright only).
//   GET  /interview/{coding,design}/review/disclosure
//   POST /interview/{coding,design}/review
const disclosure = (sends, never) => ({
  kaggle: { provider: "kaggle", sends: [...sends, "The text goes to your Kaggle notebook, off this machine."], never_sends: never },
  local: { provider: "local", sends: [...sends, "The text goes to the Ollama model on this machine and stays here."], never_sends: never },
});

const KINDS = {
  coding: {
    disclosure: disclosure(
      ["the problem's title, statement and function signature", "your code, exactly as it is in the editor"],
      ["the problem's tests and reference solution", "images or screenshots"],
    ),
    feedback: {
      correctness: ["Handles the sample input."],
      complexity: ["O(n) time, O(n) space."],
      readability: ["Name the accumulator."],
      edge_cases_missed: ["An empty list."],
    },
  },
  design: {
    disclosure: disclosure(
      ["the prompt's title and text", "the board as text: shape labels, loose text and which shapes connect", "your notes"],
      ["the board as a picture, its colours or positions", "images or screenshots"],
    ),
    feedback: {
      requirements: ["State the read/write ratio."],
      components: ["Add a cache in front of the store."],
      data_flow: [],
      scaling: ["Shard by short code."],
      trade_offs: ["Consistency against latency."],
    },
  },
};

export function createAiReviewHandler() {
  return {
    handle(req, url, body, json) {
      const match = /^\/interview\/(coding|design)\/review(\/disclosure)?$/.exec(url.pathname);
      if (!match) return false;
      const kind = KINDS[match[1]];
      if (req.method === "GET" && match[2]) json(kind.disclosure);
      else if (req.method === "POST" && !match[2]) json({ provider: body.provider, feedback: kind.feedback });
      else return false;
      return true;
    },
  };
}
