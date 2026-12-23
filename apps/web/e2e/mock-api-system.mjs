export function createSystemHandler(sampledAt) {
  const metrics = {
    sampled_at: sampledAt,
    load_1m: 1.25,
    load_5m: 1.1,
    load_15m: 0.95,
    cpu_count: 8,
    ram_used_mib: 8192,
    ram_total_mib: 16384,
    api_uptime_s: 7500,
    api_peak_rss_mib: 384,
  };
  const timings = [
    {
      at: sampledAt,
      provider: "kaggle",
      model: "fixture-kaggle",
      prompt_tokens: 42,
      answer_tokens: 18,
      first_token_ms: 250,
      answer_tokens_per_second: 12.5,
      total_ms: 1690,
      context_limit: 32768,
      context_full: false,
    },
    {
      at: sampledAt,
      provider: "ollama",
      model: null,
      prompt_tokens: 0,
      answer_tokens: null,
      first_token_ms: null,
      answer_tokens_per_second: null,
      total_ms: 100,
      context_limit: null,
      context_full: false,
    },
  ];

  return {
    handle(req, url, json) {
      if (req.method !== "GET") return false;
      if (url.pathname === "/system/metrics") {
        json(metrics);
        return true;
      }
      if (url.pathname === "/llm/timings") {
        json(timings.slice(0, Number(url.searchParams.get("limit") ?? 20)));
        return true;
      }
      return false;
    },
  };
}
