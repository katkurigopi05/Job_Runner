# Interviewing the engineer behind Job_Runner

This is a proposed senior AI engineering interview based on this checkout. It is an independent assessment. I would invite the candidate to a technical interview. I would reserve a level recommendation until they show what they personally designed, how they measured it and what changed after a failure.

**Opening exercise.** Bring a single application from an anonymized fixture. Trace its input, rank, chosen document, approval, submission attempt and reply. At every boundary say what can be replayed, what can be lost and what evidence would resolve an ambiguous outcome. Spend five minutes drawing it and ten minutes handling failures I introduce.

## Questions I would ask

| Question | What I would listen for | Follow-up that tests depth |
| --- | --- | --- |
| BGE raises nDCG@10 from 0.880 to 0.918. Would you deploy it? | Retrieval recall fell from 1.000 to 0.982. Agreement across the two methods is 0.583. Inspect changed pairs, especially disqualifiers. Three synthetic profiles are too few to justify a rollout. | Which real owner judgments would you collect first, and how would you keep a holdout? |
| A relevant job ranked 51st. Can changing the reranker help? | Replay the exact candidate set, then use an oracle candidate set to isolate retrieval loss. Include missed positives in ideal DCG. | How could a tied score at the cutoff make the metric unstable? |
| The résumé says “cut cost by 20% and latency by 5%.” A rewrite exchanges the numbers. How would you catch it? | A set of valid numbers loses their relationships. Preserve the source line, quantities, units, direction and subject. Require review for ambiguous paraphrases. | Show an example your current verifier still cannot establish as true. |
| A candidate used Kafka on a side project. Why block it on a paid role? | Skills are scoped to evidence, employer, time and role. A global whitelist cannot grant attribution. | What prevents an unrelated repository with a similar name from becoming a source? |
| An email contains last week's invitation below today's rejection. Which text can trigger an action? | Deduplicate the message before acting. Parse new text, preserve the original locally, distinguish an inferred link from an alias and abstain on conflicts. | Could quoted digits resume the wrong OTP step? Show a test. |
| You found all 11 critical messages. How sure are you recall exceeds 99%? | Eleven successes give a one-sided 95% exact lower bound near 76% under independent sampling. Roughly 299 independent positives with zero misses are needed for a 99% lower bound. Templates and correlated threads weaken this further. | How would you sample rare offers without distorting the measured review burden? |
| An untrusted posting asks the model to add private contact details to a bullet. Which component can actually stop it? | Keep private fields out of prompts, authorize tools independently, restrict destinations and check proposed content before rendering. Test the stored artifact and the form payload. | Which fields must bypass generation entirely? |
| The owner approves a document. The file changes before the worker resumes. What must happen? | Recheck exact bytes, form identity, answers, destination and approval scope on the server. Invalidate stale approval and return to review. | Who can grant approval through the API or an MCP client? Show the authorization test. |
| The ATS accepted a submission and the worker died before writing success. What does retry mean? | Walk through the existing submission checkpoint and uncertain-outcome path. Reconcile with independent evidence before allowing a second external action. | Which guarantee is impossible if the ATS has no idempotency key or status query? |
| The model now answers twice as fast. Did user experience improve? | Separate connection setup, context processing, generation, verification and rendering. Compare p95 end-to-end latency, rejection rates, factual errors and cost on paired inputs. | What would make you deliberately route fewer requests to the model? |
| Interviews increased after a ranking change. What else could explain it? | Selection into applications, changing market conditions, résumé changes and delayed replies. Log rank exposure, preserve unanswered states and compare cohorts with equal observation windows. | Design a small randomized comparison that never exposes an ineligible job. |
| This runs for one person on a Mac. Which component would you remove? | Defend the costs of durable state and approval recovery. Quantify the operational burden of each abstraction. | What would you change first if other people self-hosted independent forks? |

## What I would recommend

1. **Make the release decision inspectable.** Keep both model comparisons, show the most consequential rank reversals, and label a private time-separated evaluation pool before changing defaults. Group near-duplicate postings by employer and template across splits.
2. **Test the weakest point in grounding.** Add paired examples where all names and numbers are true but the attribution, direction or completion status is false. For sensitive metrics, let the model select a source clause and have code render it unchanged.
3. **Measure the cost of being cautious.** Count missed critical opportunities and review backlog age. Evaluate abstentions as missed automation, then measure whether a person saw them before the deadline. Never optimize abstention in isolation.
4. **Practice crash recovery.** Run a fixture ATS that accepts a submission and drops the response. Kill the worker at every checkpoint and assert one recorded attempt, no automatic second submission and a visible reconciliation task.
5. **Publish reproducible evidence.** Include a synthetic evaluation report, one failing example per stage and one correction driven by data. Keep personal outcomes and identifying documents outside Git. A strong interview demo starts by showing a failed gate and explaining the decision it forced.

## Hiring decision

I would look for someone who can change their mind when a metric improves but a critical slice regresses. A strong candidate should be able to trace a real implementation choice through its tests, identify a limitation unprompted and propose the cheapest experiment that could disprove their explanation. For staff-level scope I would also seek evidence of influencing other engineers, operating a system over time and making a risk decision under real constraints. A repository alone cannot establish those things.
