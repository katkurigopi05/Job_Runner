"""Human-graded interview evidence benchmark and shadow reranker comparison."""

from __future__ import annotations

import json
import math
import re
import time
from collections import defaultdict
from collections.abc import Collection, Sequence
from pathlib import Path
from typing import Any, cast

import numpy as np

from packages.interview.plan import (
    _NEGATION_TOKEN,
    _PREFIXED_NON_PROD,
    _PROTOTYPE_ONLY,
    PRODUCTION,
    coverage_for,
    evidence,
    requirements,
)
from packages.interview.schema import Evidence, Requirement, SourceKind
from packages.matching.rerank import load_reranker
from packages.matching.skill_vocab import find_skills

QUEUE_PATH = Path(__file__).resolve().parents[2] / "seeds" / "interview_evidence_queue.json"
DEFAULT_CROSS_ENCODER = "cross-encoder/ms-marco-MiniLM-L-12-v2"
DEFAULT_HELD_OUT_COMPANIES = frozenset(
    {
        "Aether Search",
        "Strata Models",
        "Orchid Orchestration",
        "Harbor Platform",
    }
)
_WORD = re.compile(r"[a-z0-9+#.]+")


# 20 requirements x 5 candidate excerpts = 100 pairs (25 per role family).
# Each requirement tuple is:
# (company, role_family, role_title, req_id, requirement_text, [
#     (ev_suffix, kind, reference, excerpt, near_miss, synthetic_grade, synthetic_support), ...
# ])
_BENCHMARK_SPECS: tuple[
    tuple[str, str, str, str, str, tuple[tuple[str, str, str, str, str, int, str], ...]], ...
] = (
    # --- AI Engineer (5 requirements x 5 excerpts = 25 pairs) ---
    (
        "Helios AI",
        "ai_engineer",
        "Applied AI Engineer",
        "req-ai-01",
        "Experience deploying Python LLM services in production.",
        (
            (
                "ev-1",
                "internship",
                "Helios Cloud Internship",
                (
                    "Deployed and operated a Python FastAPI LLM service in production handling "
                    "40k daily support queries."
                ),
                "direct_full_support",
                2,
                "full",
            ),
            (
                "ev-2",
                "project",
                "Project: Local Prompt Sandbox",
                "Used Python to build an LLM prompt prototype that never ran in production.",
                "negated_production_prototype",
                1,
                "partial",
            ),
            (
                "ev-3",
                "resume",
                "Submitted résumé v2",
                (
                    "Operated a production Go billing service and used Python for a local LLM "
                    "notebook prototype."
                ),
                "cross_clause_production_mismatch",
                1,
                "partial",
            ),
            (
                "ev-4",
                "project",
                "Project: Static Rule Bot",
                (
                    "Replaced the Python LLM service with a static TypeScript rule script that "
                    "does not use Python in production."
                ),
                "contradicts_requirement",
                1,
                "contradicts",
            ),
            (
                "ev-5",
                "coursework",
                "Coursework: Database Systems",
                (
                    "Designed normalized SQL tables and B-tree indexes for an undergraduate "
                    "relational database lab."
                ),
                "unrelated_skill",
                0,
                "none",
            ),
        ),
    ),
    (
        "Helios AI",
        "ai_engineer",
        "Applied AI Engineer",
        "req-ai-02",
        "Experience building retrieval-augmented generation pipelines with vector search.",
        (
            (
                "ev-1",
                "project",
                "Project: Hybrid RAG Assistant",
                (
                    "Built a retrieval-augmented generation pipeline in Python combining pgvector "
                    "semantic search with lexical BM25 fusion."
                ),
                "direct_full_support",
                2,
                "full",
            ),
            (
                "ev-2",
                "coursework",
                "Coursework: NLP Seminar",
                (
                    "Read research papers on retrieval-augmented generation and vector search for "
                    "a class literature review."
                ),
                "coursework_reading_vs_implementation",
                1,
                "partial",
            ),
            (
                "ev-3",
                "project",
                "Project: Keyword FAQ Search",
                (
                    "Implemented exact SQL LIKE keyword lookup for FAQs; vector search and RAG "
                    "were not implemented."
                ),
                "contradicts_vector_search",
                1,
                "contradicts",
            ),
            (
                "ev-4",
                "project",
                "Project: Prompt Wrapper",
                (
                    "Wrapped a single zero-shot chat completion endpoint without document "
                    "retrieval or vector search."
                ),
                "generation_without_retrieval",
                1,
                "partial",
            ),
            (
                "ev-5",
                "resume",
                "Submitted résumé v2",
                "Maintained CSS design tokens and responsive grid layouts for a marketing site.",
                "unrelated_skill",
                0,
                "none",
            ),
        ),
    ),
    (
        "Vesper Labs",
        "ai_engineer",
        "AI Engineer",
        "req-ai-03",
        "Experience evaluating LLM applications with human-graded benchmarks in production.",
        (
            (
                "ev-1",
                "resume",
                "Submitted résumé v2",
                (
                    "Built and ran a human-graded LLM evaluation benchmark in production gating "
                    "weekly model deployments across 500 graded queries."
                ),
                "direct_full_support",
                2,
                "full",
            ),
            (
                "ev-2",
                "project",
                "Project: Weekend Prompt Check",
                (
                    "Evaluated 10 LLM prompt outputs manually in a local notebook prototype that "
                    "never ran in production."
                ),
                "negated_production_eval",
                1,
                "partial",
            ),
            (
                "ev-3",
                "resume",
                "Submitted résumé v2",
                (
                    "Operated a production payment webhook in Java and graded 20 LLM responses "
                    "for a university seminar."
                ),
                "cross_clause_production_mismatch",
                1,
                "partial",
            ),
            (
                "ev-4",
                "project",
                "Project: Unchecked Chat Bot",
                (
                    "Shipped LLM prompt changes directly without human-graded benchmarks or "
                    "offline evaluation."
                ),
                "contradicts_evaluation",
                1,
                "contradicts",
            ),
            (
                "ev-5",
                "coursework",
                "Coursework: Compilers",
                "Implemented an LR(1) parser generator in OCaml for a compilers course.",
                "unrelated_skill",
                0,
                "none",
            ),
        ),
    ),
    (
        "Aether Search",
        "ai_engineer",
        "Senior AI Engineer",
        "req-ai-04",
        "Experience building FastAPI REST APIs in production.",
        (
            (
                "ev-1",
                "internship",
                "Aether Platform Internship",
                (
                    "Built and operated FastAPI REST APIs in production with Pydantic request "
                    "validation and rate limiting."
                ),
                "direct_full_support",
                2,
                "full",
            ),
            (
                "ev-2",
                "project",
                "Project: Hackathon API",
                "Created a FastAPI REST API for a local hackathon demo prior to production.",
                "non_production_prototype",
                1,
                "partial",
            ),
            (
                "ev-3",
                "resume",
                "Submitted résumé v2",
                (
                    "Maintained a production Node.js GraphQL gateway and tried FastAPI in a local "
                    "tutorial."
                ),
                "cross_clause_production_mismatch",
                1,
                "partial",
            ),
            (
                "ev-4",
                "project",
                "Project: Batch CLI",
                (
                    "Removed the FastAPI REST server and converted the tool into an offline "
                    "command-line script."
                ),
                "contradicts_rest_api",
                1,
                "contradicts",
            ),
            (
                "ev-5",
                "coursework",
                "Coursework: Linear Algebra",
                "Solved singular value decomposition exercises in MATLAB.",
                "unrelated_skill",
                0,
                "none",
            ),
        ),
    ),
    (
        "Aether Search",
        "ai_engineer",
        "Senior AI Engineer",
        "req-ai-05",
        "Experience using Python in production.",
        (
            (
                "ev-1",
                "project",
                "Project: Sandbox Prototype",
                "I used Python for a prototype that never ran in production.",
                "negated_production_prototype",
                1,
                "partial",
            ),
            (
                "ev-2",
                "resume",
                "Submitted résumé v2",
                "I operated a production Go service and used Python for a local prototype.",
                "cross_clause_production_mismatch",
                1,
                "partial",
            ),
            (
                "ev-3",
                "coursework",
                "Coursework: ML Capstone",
                "Used Python in a university coursework project prior to production deployment.",
                "coursework_non_production",
                1,
                "partial",
            ),
            (
                "ev-4",
                "project",
                "Project: Rust Rewrite",
                (
                    "We decommissioned the Python script before launch; Python was not used in "
                    "production."
                ),
                "contradicts_production_python",
                1,
                "contradicts",
            ),
            (
                "ev-5",
                "coursework",
                "Coursework: Data Analysis",
                "I used R for a local analysis.",
                "unrelated_language",
                0,
                "none",
            ),
        ),
    ),
    # --- ML Engineer (5 requirements x 5 excerpts = 25 pairs) ---
    (
        "Chronos ML",
        "ml_engineer",
        "Machine Learning Engineer",
        "req-ml-01",
        (
            "Experience implementing PyTorch training steps with loss backpropagation and "
            "optimizer updates."
        ),
        (
            (
                "ev-1",
                "project",
                "Project: Vision Trainer",
                (
                    "Implemented a PyTorch training step in Python that computes cross-entropy "
                    "loss, calls loss.backward(), and updates AdamW via optimizer.step()."
                ),
                "direct_full_support",
                2,
                "full",
            ),
            (
                "ev-2",
                "project",
                "Project: Batch Scorer",
                (
                    "Implemented PyTorch model inference in Python using model.eval() and "
                    "torch.no_grad() on frozen weights without a training step."
                ),
                "inference_vs_training",
                1,
                "partial",
            ),
            (
                "ev-3",
                "project",
                "Project: Starter Manifest",
                (
                    "Declared torch>=2.2.0 in requirements.txt for a repository stub without "
                    "implementing training or inference code."
                ),
                "declared_dependency_only",
                1,
                "partial",
            ),
            (
                "ev-4",
                "project",
                "Project: Broken Gradient Loop",
                (
                    "Computed a PyTorch forward pass without calling backward() or stepping an "
                    "optimizer."
                ),
                "incomplete_training_step",
                1,
                "contradicts",
            ),
            (
                "ev-5",
                "resume",
                "Submitted résumé v2",
                "Designed HTML email templates and newsletter layouts.",
                "unrelated_skill",
                0,
                "none",
            ),
        ),
    ),
    (
        "Chronos ML",
        "ml_engineer",
        "Machine Learning Engineer",
        "req-ml-02",
        "Experience deploying machine learning models in production with drift monitoring.",
        (
            (
                "ev-1",
                "resume",
                "Submitted résumé v2",
                (
                    "Deployed a credit-risk machine learning model in production with automated "
                    "daily PSI feature-drift alerts and latency monitoring."
                ),
                "direct_full_support",
                2,
                "full",
            ),
            (
                "ev-2",
                "coursework",
                "Coursework: Applied ML",
                (
                    "Trained a credit-risk machine learning model for a graduate coursework "
                    "assignment that never ran in production."
                ),
                "coursework_vs_production",
                1,
                "partial",
            ),
            (
                "ev-3",
                "resume",
                "Submitted résumé v2",
                (
                    "Monitored a production Postgres database and trained a machine learning "
                    "classifier in a local sandbox."
                ),
                "cross_clause_production_mismatch",
                1,
                "partial",
            ),
            (
                "ev-4",
                "project",
                "Project: One-Off Notebook",
                (
                    "Exported static CSV predictions from a notebook without production "
                    "deployment or drift monitoring."
                ),
                "contradicts_deployment",
                1,
                "contradicts",
            ),
            (
                "ev-5",
                "project",
                "Project: CSS Theme",
                "Created dark-mode color variables for a static portfolio website.",
                "unrelated_skill",
                0,
                "none",
            ),
        ),
    ),
    (
        "Kinetix Vision",
        "ml_engineer",
        "ML Engineer",
        "req-ml-03",
        (
            "Experience calibrating classification thresholds and analyzing precision-recall "
            "trade-offs."
        ),
        (
            (
                "ev-1",
                "project",
                "Project: Churn Predictor",
                (
                    "Lowered the churn classification threshold from 0.50 to 0.35 after "
                    "precision-recall curve analysis, increasing recall by 14% while holding "
                    "precision at 81%."
                ),
                "direct_full_support",
                2,
                "full",
            ),
            (
                "ev-2",
                "project",
                "Project: Baseline Classifier",
                (
                    "Evaluated classification accuracy at the default 0.50 threshold without "
                    "precision-recall analysis or threshold tuning."
                ),
                "default_threshold_near_miss",
                1,
                "partial",
            ),
            (
                "ev-3",
                "coursework",
                "Coursework: Intro Stats",
                (
                    "Plotted a theoretical ROC curve on synthetic coin-flip data for a homework "
                    "worksheet."
                ),
                "coursework_near_miss",
                1,
                "partial",
            ),
            (
                "ev-4",
                "project",
                "Project: Raw Regressor",
                (
                    "Output uncalibrated continuous regression values without classification "
                    "thresholds or precision metrics."
                ),
                "contradicts_threshold_tuning",
                1,
                "contradicts",
            ),
            (
                "ev-5",
                "resume",
                "Submitted résumé v2",
                "Configured corporate Wi-Fi access points for an office move.",
                "unrelated_skill",
                0,
                "none",
            ),
        ),
    ),
    (
        "Strata Models",
        "ml_engineer",
        "Applied ML Engineer",
        "req-ml-04",
        "Experience training PyTorch machine learning models in production.",
        (
            (
                "ev-1",
                "resume",
                "Submitted résumé v2",
                (
                    "Trained and deployed a PyTorch machine learning model in production with "
                    "custom margin loss, loss.backward(), and AdamW optimizer steps."
                ),
                "direct_full_support",
                2,
                "full",
            ),
            (
                "ev-2",
                "project",
                "Project: Batch Scorer",
                (
                    "Ran PyTorch machine learning model inference using model.eval() and "
                    "torch.no_grad() in a local prototype."
                ),
                "inference_vs_training",
                1,
                "partial",
            ),
            (
                "ev-3",
                "project",
                "Project: Lexical Search",
                (
                    "Replaced the PyTorch machine learning model with BM25 lexical sort; PyTorch "
                    "was not used in production."
                ),
                "contradicts_pytorch_prod",
                1,
                "contradicts",
            ),
            (
                "ev-4",
                "coursework",
                "Coursework: Information Retrieval",
                "Implemented TF-IDF term weighting for a class search engine project.",
                "lexical_only_coursework",
                1,
                "partial",
            ),
            (
                "ev-5",
                "resume",
                "Submitted résumé v2",
                "Edited SVG icons for a mobile weather application.",
                "unrelated_skill",
                0,
                "none",
            ),
        ),
    ),
    (
        "Strata Models",
        "ml_engineer",
        "Applied ML Engineer",
        "req-ml-05",
        "Experience training deep learning models with PyTorch in production.",
        (
            (
                "ev-1",
                "project",
                "Project: Local Inference Script",
                (
                    "Ran PyTorch model inference with model.eval() and torch.no_grad() in a local "
                    "prototype that never ran in production."
                ),
                "inference_and_negated_production",
                1,
                "partial",
            ),
            (
                "ev-2",
                "coursework",
                "Coursework: Deep Learning Lab",
                (
                    "Implemented a PyTorch training step with loss.backward() and "
                    "optimizer.step() for a university coursework lab, not in production."
                ),
                "coursework_training_vs_production",
                1,
                "partial",
            ),
            (
                "ev-3",
                "resume",
                "Submitted résumé v2",
                (
                    "Operated a production Kafka consumer in Java and used PyTorch for a local "
                    "notebook prototype."
                ),
                "cross_clause_production_mismatch",
                1,
                "partial",
            ),
            (
                "ev-4",
                "project",
                "Project: Starter Manifest",
                (
                    "Listed torch in pyproject.toml without implementing PyTorch training or "
                    "running in production."
                ),
                "declared_only_contradiction",
                1,
                "contradicts",
            ),
            (
                "ev-5",
                "coursework",
                "Coursework: Microeconomics",
                "Analyzed supply and demand curves in an introductory economics spreadsheet.",
                "unrelated_skill",
                0,
                "none",
            ),
        ),
    ),
    # --- Agentic AI Engineer (5 requirements x 5 excerpts = 25 pairs) ---
    (
        "Nexus Agents",
        "agentic_ai_engineer",
        "Agentic AI Engineer",
        "req-ag-01",
        "Experience building resumable agent workflows with durable PostgreSQL checkpointing.",
        (
            (
                "ev-1",
                "project",
                "Project: Resumable Studio Pilot",
                (
                    "Built a resumable LangGraph agent workflow with PostgreSQL checkpoints so "
                    "crashed processes resume after the last committed repository check."
                ),
                "direct_full_support",
                2,
                "full",
            ),
            (
                "ev-2",
                "project",
                "Project: Stateless Agent Loop",
                (
                    "Built a multi-step agent loop that keeps state in a Python dict in memory "
                    "and restarts from step one if the process exits."
                ),
                "in_memory_vs_durable_checkpoint",
                1,
                "partial",
            ),
            (
                "ev-3",
                "coursework",
                "Coursework: AI Agents Seminar",
                (
                    "Reviewed state machine diagrams for agent workflows in a class presentation "
                    "without implementing checkpoint persistence."
                ),
                "coursework_diagram_only",
                1,
                "partial",
            ),
            (
                "ev-4",
                "project",
                "Project: One-Shot Completion",
                (
                    "Used a single stateless prompt completion without an agent graph or "
                    "PostgreSQL database."
                ),
                "contradicts_resumable_graph",
                1,
                "contradicts",
            ),
            (
                "ev-5",
                "resume",
                "Submitted résumé v2",
                "Designed vector illustrations for a printed campus magazine.",
                "unrelated_skill",
                0,
                "none",
            ),
        ),
    ),
    (
        "Nexus Agents",
        "agentic_ai_engineer",
        "Agentic AI Engineer",
        "req-ag-02",
        "Experience implementing tool-calling agents with schema validation and retry controls.",
        (
            (
                "ev-1",
                "internship",
                "Nexus Runtime Internship",
                (
                    "Implemented a tool-calling agent in Python with Pydantic JSON schema "
                    "validation, per-tool timeouts, and bounded exponential backoff retries."
                ),
                "direct_full_support",
                2,
                "full",
            ),
            (
                "ev-2",
                "project",
                "Project: Regex Action Parser",
                (
                    "Parsed free-form LLM text output with regular expressions without structured "
                    "tool schemas or retry limits."
                ),
                "regex_vs_validated_tool_calls",
                1,
                "partial",
            ),
            (
                "ev-3",
                "project",
                "Project: Infinite Retry Script",
                (
                    "Called external tools from an agent loop without schema validation or a "
                    "maximum retry bound."
                ),
                "unbounded_unvalidated_calls",
                1,
                "partial",
            ),
            (
                "ev-4",
                "project",
                "Project: Chat-Only Assistant",
                "Disabled all tool definitions so the model could only emit plain text replies.",
                "contradicts_tool_calling",
                1,
                "contradicts",
            ),
            (
                "ev-5",
                "coursework",
                "Coursework: Organic Chemistry",
                "Titrated acid-base solutions and recorded pH curves in a wet lab.",
                "unrelated_skill",
                0,
                "none",
            ),
        ),
    ),
    (
        "Runway Autonomy",
        "agentic_ai_engineer",
        "Autonomous Agent Engineer",
        "req-ag-03",
        "Experience enforcing sandbox boundaries and prompt-injection defenses for AI agents.",
        (
            (
                "ev-1",
                "project",
                "Project: Guarded Research Agent",
                (
                    "Isolated agent file and network tools inside a read-only sandbox, stripped "
                    "untrusted HTML scripts, and blocked unapproved credential access."
                ),
                "direct_full_support",
                2,
                "full",
            ),
            (
                "ev-2",
                "project",
                "Project: System Prompt Reminder",
                (
                    "Added a line in the system prompt asking the LLM to ignore prompt "
                    "injections, without sandboxing tool execution."
                ),
                "prompt_only_vs_sandbox",
                1,
                "partial",
            ),
            (
                "ev-3",
                "coursework",
                "Coursework: Security Reading Group",
                (
                    "Summarized a blog post about prompt injection attacks for a student reading "
                    "group."
                ),
                "reading_vs_implementation",
                1,
                "partial",
            ),
            (
                "ev-4",
                "project",
                "Project: Unsafe Shell Runner",
                (
                    "Passed raw model-generated bash strings directly to subprocess.run(..., "
                    "shell=True) without sandboxing."
                ),
                "contradicts_sandbox_safety",
                1,
                "contradicts",
            ),
            (
                "ev-5",
                "resume",
                "Submitted résumé v2",
                "Scheduled Intramural basketball games for a university recreation league.",
                "unrelated_skill",
                0,
                "none",
            ),
        ),
    ),
    (
        "Orchid Orchestration",
        "agentic_ai_engineer",
        "Agentic Systems Engineer",
        "req-ag-04",
        "Experience operating Python agent services with PostgreSQL in production.",
        (
            (
                "ev-1",
                "resume",
                "Submitted résumé v2",
                (
                    "Deployed and operated a Python research agent service with PostgreSQL "
                    "checkpoints in production."
                ),
                "direct_full_support",
                2,
                "full",
            ),
            (
                "ev-2",
                "project",
                "Project: Local Agent Demo",
                (
                    "Built a Python agent script with PostgreSQL in a local prototype that never "
                    "ran in production."
                ),
                "negated_production_agent",
                1,
                "partial",
            ),
            (
                "ev-3",
                "resume",
                "Submitted résumé v2",
                (
                    "Operated a production Go proxy and tested a Python PostgreSQL agent loop in "
                    "a local sandbox."
                ),
                "cross_clause_production_mismatch",
                1,
                "partial",
            ),
            (
                "ev-4",
                "project",
                "Project: Uncapped Agent",
                "Ran local in-memory agent loops without PostgreSQL or production deployment.",
                "contradicts_postgres_and_prod",
                1,
                "contradicts",
            ),
            (
                "ev-5",
                "coursework",
                "Coursework: Art History",
                "Cataloged Renaissance paintings by century for a humanities elective.",
                "unrelated_skill",
                0,
                "none",
            ),
        ),
    ),
    (
        "Orchid Orchestration",
        "agentic_ai_engineer",
        "Agentic Systems Engineer",
        "req-ag-05",
        "Experience running Python tool-calling workflows in production.",
        (
            (
                "ev-1",
                "project",
                "Project: Sandbox Agent Fallback",
                (
                    "Built a Python tool-calling workflow with a deterministic local fallback for "
                    "a prototype that never ran in production."
                ),
                "negated_production_prototype",
                1,
                "partial",
            ),
            (
                "ev-2",
                "resume",
                "Submitted résumé v2",
                (
                    "Operated a production Go metrics collector and built a Python tool-calling "
                    "workflow for a local prototype."
                ),
                "cross_clause_production_mismatch",
                1,
                "partial",
            ),
            (
                "ev-3",
                "coursework",
                "Coursework: AI Systems",
                "Tested a Python tool-calling script in a coursework notebook prior to production.",
                "coursework_non_production",
                1,
                "partial",
            ),
            (
                "ev-4",
                "project",
                "Project: Hard-Fail Client",
                "Decommissioned the Python tool-calling workflow before production release.",
                "contradicts_production",
                1,
                "contradicts",
            ),
            (
                "ev-5",
                "coursework",
                "Coursework: Digital Logic",
                "Wired 7-segment LED displays on a breadboard for an introductory circuits lab.",
                "unrelated_skill",
                0,
                "none",
            ),
        ),
    ),
    # --- Software Engineer (5 requirements x 5 excerpts = 25 pairs) ---
    (
        "Bastion Systems",
        "software_engineer",
        "Backend Software Engineer",
        "req-se-01",
        "Experience operating Kubernetes workloads in production.",
        (
            (
                "ev-1",
                "internship",
                "Bastion Infrastructure Internship",
                (
                    "Operated Kubernetes workloads in production with readiness probes, "
                    "horizontal pod autoscaling, and zero-downtime rollouts."
                ),
                "direct_full_support",
                2,
                "full",
            ),
            (
                "ev-2",
                "project",
                "Project: Home Minikube Lab",
                "Operated Kubernetes in a personal lab that never ran in production.",
                "lab_vs_production",
                1,
                "partial",
            ),
            (
                "ev-3",
                "resume",
                "Submitted résumé v2",
                (
                    "Operated a production PostgreSQL replica and tested Kubernetes in a local "
                    "kind cluster."
                ),
                "cross_clause_production_mismatch",
                1,
                "partial",
            ),
            (
                "ev-4",
                "project",
                "Project: Bare Virtualenv App",
                (
                    "Deployed the application as a single systemd process without Kubernetes or "
                    "containers."
                ),
                "contradicts_kubernetes",
                1,
                "contradicts",
            ),
            (
                "ev-5",
                "coursework",
                "Coursework: Graphic Design",
                "Created typography specimens in Adobe Illustrator.",
                "unrelated_skill",
                0,
                "none",
            ),
        ),
    ),
    (
        "Bastion Systems",
        "software_engineer",
        "Backend Software Engineer",
        "req-se-02",
        "Experience designing PostgreSQL schemas and reversible database migrations.",
        (
            (
                "ev-1",
                "resume",
                "Submitted résumé v2",
                (
                    "Designed normalized PostgreSQL schemas with foreign-key cascades and wrote "
                    "reversible Alembic database migrations."
                ),
                "direct_full_support",
                2,
                "full",
            ),
            (
                "ev-2",
                "project",
                "Project: SQLite Prototype",
                (
                    "Queried a local SQLite database file in Python without PostgreSQL or schema "
                    "migration scripts."
                ),
                "sqlite_without_migrations",
                1,
                "partial",
            ),
            (
                "ev-3",
                "coursework",
                "Coursework: Intro SQL",
                (
                    "Wrote SELECT and JOIN queries against a read-only sample PostgreSQL table in "
                    "a class lab."
                ),
                "read_only_coursework",
                1,
                "partial",
            ),
            (
                "ev-4",
                "project",
                "Project: Flat File Store",
                (
                    "Persisted state in flat JSON files on disk without a relational database or "
                    "migrations."
                ),
                "contradicts_postgres_migrations",
                1,
                "contradicts",
            ),
            (
                "ev-5",
                "resume",
                "Submitted résumé v2",
                "Coordinated travel logistics for a university debate tournament.",
                "unrelated_skill",
                0,
                "none",
            ),
        ),
    ),
    (
        "Meridian Cloud",
        "software_engineer",
        "Software Engineer",
        "req-se-03",
        "Experience building CI/CD pipelines with GitHub Actions.",
        (
            (
                "ev-1",
                "project",
                "Project: Job Runner CI",
                (
                    "Configured GitHub Actions CI/CD workflows running ruff, mypy, pytest against "
                    "PostgreSQL, and Playwright browser tests on pull requests."
                ),
                "direct_full_support",
                2,
                "full",
            ),
            (
                "ev-2",
                "project",
                "Project: Manual Test Script",
                (
                    "Ran pytest manually in a local terminal before committing without automated "
                    "GitHub Actions CI/CD workflows."
                ),
                "manual_tests_vs_cicd",
                1,
                "partial",
            ),
            (
                "ev-3",
                "project",
                "Project: Planned Workflow",
                (
                    "README notes that GitHub Actions CI/CD is planned on the roadmap and not "
                    "implemented yet."
                ),
                "documented_caveat_contradiction",
                1,
                "contradicts",
            ),
            (
                "ev-4",
                "coursework",
                "Coursework: Software Engineering",
                (
                    "Pushed code to a GitHub repository for a group project without configuring "
                    "Actions workflows."
                ),
                "github_without_actions",
                1,
                "partial",
            ),
            (
                "ev-5",
                "coursework",
                "Coursework: Macroeconomics",
                "Wrote an essay on central bank interest rate policy.",
                "unrelated_skill",
                0,
                "none",
            ),
        ),
    ),
    (
        "Harbor Platform",
        "software_engineer",
        "Platform Software Engineer",
        "req-se-04",
        "Experience containerizing services with Docker in production.",
        (
            (
                "ev-1",
                "internship",
                "Harbor Cloud Internship",
                (
                    "Built and operated containerized services with Docker in production across "
                    "API and worker deployments."
                ),
                "direct_full_support",
                2,
                "full",
            ),
            (
                "ev-2",
                "project",
                "Project: Commented Dockerfile",
                (
                    "Checked in a commented-out Dockerfile template for a local prototype that "
                    "never ran in production."
                ),
                "stub_dockerfile_near_miss",
                1,
                "partial",
            ),
            (
                "ev-3",
                "project",
                "Project: Local Venv Only",
                (
                    "Documentation states the project does not use Docker in production and runs "
                    "only inside a local virtualenv."
                ),
                "contradicts_docker",
                1,
                "contradicts",
            ),
            (
                "ev-4",
                "coursework",
                "Coursework: Operating Systems",
                "Pulled a prebuilt Ubuntu Docker image once for a local coursework lab.",
                "consumer_only_near_miss",
                1,
                "partial",
            ),
            (
                "ev-5",
                "resume",
                "Submitted résumé v2",
                "Transcribed acoustic guitar arrangements into sheet music.",
                "unrelated_skill",
                0,
                "none",
            ),
        ),
    ),
    (
        "Harbor Platform",
        "software_engineer",
        "Platform Software Engineer",
        "req-se-05",
        "Experience operating asynchronous Python queue workers in production.",
        (
            (
                "ev-1",
                "project",
                "Project: Local Queue Demo",
                (
                    "Built an asynchronous Python queue worker for a local prototype that never "
                    "ran in production."
                ),
                "negated_production_prototype",
                1,
                "partial",
            ),
            (
                "ev-2",
                "resume",
                "Submitted résumé v2",
                (
                    "Operated a production Ruby Sidekiq worker and wrote an asynchronous Python "
                    "script for a local class demo."
                ),
                "cross_clause_production_mismatch",
                1,
                "partial",
            ),
            (
                "ev-3",
                "coursework",
                "Coursework: Distributed Systems",
                (
                    "Implemented an asynchronous Python queue worker in a university lab prior to "
                    "production."
                ),
                "coursework_non_production",
                1,
                "partial",
            ),
            (
                "ev-4",
                "project",
                "Project: Synchronous CLI",
                (
                    "Processed tasks sequentially in a blocking single-threaded CLI without a "
                    "queue worker or production deployment."
                ),
                "contradicts_async_worker",
                1,
                "contradicts",
            ),
            (
                "ev-5",
                "coursework",
                "Coursework: Classical Literature",
                "Translated Homer passages for an undergraduate classics seminar.",
                "unrelated_skill",
                0,
                "none",
            ),
        ),
    ),
)


def build_review_queue() -> list[dict[str, Any]]:
    """Build the 100-pair blind grading queue with model scores hidden."""
    queue: list[dict[str, Any]] = []
    for company, role_family, role_title, req_id, req_text, items in _BENCHMARK_SPECS:
        for ev_suffix, kind, reference, excerpt, near_miss, _, _ in items:
            pair_id = f"{req_id}:{ev_suffix}"
            queue.append(
                {
                    "pair_id": pair_id,
                    "company": company,
                    "role_family": role_family,
                    "role_title": role_title,
                    "requirement_id": req_id,
                    "requirement": req_text,
                    "evidence_id": f"{req_id}-{ev_suffix}",
                    "evidence_kind": kind,
                    "evidence_reference": reference,
                    "excerpt": excerpt,
                    "near_miss_category": near_miss,
                    "relevant": None,
                    "support": None,
                }
            )
    return queue


def synthetic_fixture_grades() -> dict[str, dict[str, Any]]:
    """Return synthetic fixture grades for testing the benchmark workflow."""
    grades: dict[str, dict[str, Any]] = {}
    for _, _, _, req_id, _, items in _BENCHMARK_SPECS:
        for ev_suffix, _, _, _, _, grade, support in items:
            pair_id = f"{req_id}:{ev_suffix}"
            grades[pair_id] = {
                "relevant": grade,
                "support": support,
                "label_source": "synthetic_fixture",
            }
    return grades


def write_review_queue(path: Path = QUEUE_PATH) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    queue = build_review_queue()
    path.write_text(json.dumps(queue, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def load_review_queue(path: Path = QUEUE_PATH) -> list[dict[str, Any]]:
    if not path.exists():
        return build_review_queue()
    loaded = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, list):
        raise ValueError("Review queue file must contain a JSON array.")
    return loaded


def apply_synthetic_grades(pairs: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    fixtures = synthetic_fixture_grades()
    graded: list[dict[str, Any]] = []
    for item in pairs:
        pair_id = str(item["pair_id"])
        fixture = fixtures[pair_id]
        graded.append(
            {
                **item,
                "relevant": fixture["relevant"],
                "support": fixture["support"],
                "label_source": "synthetic_fixture",
            }
        )
    return graded


def _norm_pair(item: dict[str, Any]) -> tuple[str, str]:
    req = re.sub(r"\s+", " ", str(item["requirement"]).strip().lower())
    exc = re.sub(r"\s+", " ", str(item["excerpt"]).strip().lower())
    return req, exc


def split_held_out_companies(
    pairs: Sequence[dict[str, Any]],
    held_out_companies: Collection[str] = DEFAULT_HELD_OUT_COMPANIES,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], set[str]]:
    """Hold out entire companies and keep duplicate (requirement, excerpt) pairs together."""
    companies = sorted({str(item["company"]) for item in pairs})
    parent = {company: company for company in companies}

    def find(company: str) -> str:
        while parent[company] != company:
            parent[company] = parent[parent[company]]
            company = parent[company]
        return company

    def union(left: str, right: str) -> None:
        root_l, root_r = find(left), find(right)
        if root_l != root_r:
            parent[root_r] = root_l

    by_signature: dict[tuple[str, str], list[str]] = defaultdict(list)
    for item in pairs:
        by_signature[_norm_pair(item)].append(str(item["company"]))
    for sharing in by_signature.values():
        first = sharing[0]
        for other in sharing[1:]:
            union(first, other)

    requested = set(held_out_companies)
    held_out_roots = {find(company) for company in companies if company in requested}
    effective_held_out = {company for company in companies if find(company) in held_out_roots}

    train = [dict(item) for item in pairs if str(item["company"]) not in effective_held_out]
    test = [dict(item) for item in pairs if str(item["company"]) in effective_held_out]

    train_companies = {str(item["company"]) for item in train}
    test_companies = {str(item["company"]) for item in test}
    if train_companies & test_companies:
        raise ValueError("Company split leaked a company across train and test.")
    if {_norm_pair(item) for item in train} & {_norm_pair(item) for item in test}:
        raise ValueError("Duplicate (requirement, excerpt) pair crossed between train and test.")

    return train, test, effective_held_out


def _tokens(text: str) -> set[str]:
    return {t for t in _WORD.findall(text.lower()) if len(t) > 1}


def _to_requirement(item: dict[str, Any]) -> Requirement:
    extracted = requirements(f"Requirements:\n- {item['requirement']}")
    if extracted:
        first = extracted[0]
        return Requirement(
            id=str(item["requirement_id"]),
            topic=first.topic,
            wording=str(item["requirement"]),
            skills=first.skills,
        )
    skills = [skill.key for skill in find_skills(str(item["requirement"]))]
    return Requirement(
        id=str(item["requirement_id"]),
        topic=skills[0] if skills else str(item["requirement"])[:48],
        wording=str(item["requirement"]),
        skills=skills,
    )


def _to_evidence(item: dict[str, Any]) -> Evidence:
    built = evidence(
        cast(SourceKind, str(item["evidence_kind"])),
        str(item["evidence_reference"]),
        str(item["excerpt"]),
    )
    return built.model_copy(update={"id": str(item["evidence_id"])})


def _pair_features(req: Requirement, source: Evidence) -> list[float]:
    req_tokens = _tokens(req.wording)
    src_tokens = _tokens(source.excerpt)
    overlap = len(req_tokens & src_tokens) / max(len(req_tokens), 1)
    source_skills = {skill.key for skill in find_skills(source.excerpt)}
    req_skills = set(req.skills)
    skill_ratio = len(req_skills & source_skills) / len(req_skills) if req_skills else overlap
    needs_prod = 1.0 if PRODUCTION.search(req.wording) else 0.0
    has_prod = 1.0 if PRODUCTION.search(source.excerpt) else 0.0
    neg_prod = (
        1.0
        if (_NEGATION_TOKEN.search(source.excerpt) or _PREFIXED_NON_PROD.search(source.excerpt))
        else 0.0
    )
    non_prod = 1.0 if _PROTOTYPE_ONLY.search(source.excerpt) else 0.0
    exp_kind = 1.0 if source.kind in {"resume", "internship"} else 0.0
    return [
        skill_ratio,
        overlap,
        needs_prod * has_prod,
        neg_prod,
        non_prod,
        exp_kind,
    ]


def _solve_ridge(
    features: Sequence[Sequence[float]],
    targets: Sequence[float],
    *,
    alpha: float = 1.0,
) -> tuple[list[float], float]:
    design = np.asarray([[*row, 1.0] for row in features], dtype=float)
    y = np.asarray(targets, dtype=float)
    reg = alpha * np.eye(design.shape[1], dtype=float)
    reg[-1, -1] = 0.0
    solved = np.linalg.solve(design.T @ design + reg, design.T @ y)
    return [float(v) for v in solved[:-1]], float(solved[-1])


def _support_target(item: dict[str, Any]) -> float:
    support = item.get("support")
    if support == "full":
        return 1.0
    if support == "partial":
        return 0.35
    if support == "contradicts":
        return -0.25
    return 0.0


def _p95(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, math.ceil(0.95 * len(ordered)) - 1))
    return round(ordered[index], 3)


def _group_by_requirement(
    pairs: Sequence[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in pairs:
        grouped[str(item["requirement_id"])].append(item)
    return dict(grouped)


def evaluate_methods(
    pairs: Sequence[dict[str, Any]],
    *,
    reranker: Any | None = None,
    model_name: str = DEFAULT_CROSS_ENCODER,
    held_out_companies: Collection[str] = DEFAULT_HELD_OUT_COMPANIES,
) -> dict[str, Any]:
    """Compare rules, ridge, and cross-encoder in shadow on the same held-out companies."""
    graded = [
        item
        for item in pairs
        if item.get("relevant") is not None and item.get("support") is not None
    ]
    train, test, held_out = split_held_out_companies(graded, held_out_companies)
    train_groups = _group_by_requirement(train)
    test_groups = _group_by_requirement(test)

    # 1. Fit ridge ranker on training companies when at least 10 graded training pairs exist.
    ridge_weights = [0.0] * 6
    ridge_bias = 0.0
    ridge_threshold = 0.65
    if len(train) >= 10:
        x_train = [_pair_features(_to_requirement(item), _to_evidence(item)) for item in train]
        y_train = [_support_target(item) for item in train]
        ridge_weights, ridge_bias = _solve_ridge(x_train, y_train, alpha=1.0)
        full_scores = [
            sum(w * f for w, f in zip(ridge_weights, x, strict=True)) + ridge_bias
            for x, item in zip(x_train, train, strict=True)
            if item.get("support") == "full"
        ]
        partial_scores = [
            sum(w * f for w, f in zip(ridge_weights, x, strict=True)) + ridge_bias
            for x, item in zip(x_train, train, strict=True)
            if item.get("support") != "full"
        ]
        if full_scores and partial_scores:
            ridge_threshold = (min(full_scores) + max(partial_scores)) / 2.0

    # 2. Load cross-encoder (shadow mode) and calibrate its demonstration threshold on train.
    cross_encoder = reranker if reranker is not None else load_reranker(model_name)
    ce_threshold = 0.0
    if cross_encoder is not None and train_groups:
        train_full_ce: list[float] = []
        train_other_ce: list[float] = []
        for group in train_groups.values():
            query = str(group[0]["requirement"])
            passages = [str(item["excerpt"]) for item in group]
            scores = cross_encoder.scores(query, passages)
            for score, item in zip(scores, group, strict=True):
                if item.get("support") == "full":
                    train_full_ce.append(float(score))
                else:
                    train_other_ce.append(float(score))
        if train_full_ce and train_other_ce:
            # 25th percentile of full-support train scores blended with 85th percentile of non-full
            ordered_full = sorted(train_full_ce)
            ordered_other = sorted(train_other_ce)
            low_full = ordered_full[max(0, int(0.25 * (len(ordered_full) - 1)))]
            high_other = ordered_other[
                min(len(ordered_other) - 1, int(0.85 * (len(ordered_other) - 1)))
            ]
            ce_threshold = (low_full + high_other) / 2.0

    methods: dict[str, dict[str, Any]] = {}
    per_req_decisions: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)

    for method_name in ("rules", "ridge", "cross_encoder"):
        top3_hits = 0
        supportable_total = 0
        req_total = 0
        demo_decisions = 0
        demo_correct = 0
        latencies_ms: list[float] = []

        for req_id, group in test_groups.items():
            req_total += 1
            has_full_in_pool = any(item.get("support") == "full" for item in group)
            if has_full_in_pool:
                supportable_total += 1
            req_obj = _to_requirement(group[0])
            ev_objs = [_to_evidence(item) for item in group]
            by_ev_id = {str(item["evidence_id"]): item for item in group}

            started = time.perf_counter()
            if method_name == "rules":
                cov = coverage_for(req_obj, ev_objs)
                ranked_ids = list(cov.evidence_ids)
                for item in group:
                    eid = str(item["evidence_id"])
                    if eid not in ranked_ids:
                        ranked_ids.append(eid)
                predicted_demo = cov.status == "demonstrated"
            elif method_name == "ridge":
                scored = []
                for item, ev_obj in zip(group, ev_objs, strict=True):
                    feats = _pair_features(req_obj, ev_obj)
                    score = (
                        sum(w * f for w, f in zip(ridge_weights, feats, strict=True)) + ridge_bias
                    )
                    scored.append((score, str(item["evidence_id"])))
                scored.sort(key=lambda pair: -pair[0])
                ranked_ids = [eid for _, eid in scored]
                predicted_demo = bool(scored and scored[0][0] >= ridge_threshold)
            else:
                if cross_encoder is None:
                    ranked_ids = [str(item["evidence_id"]) for item in group]
                    predicted_demo = False
                else:
                    scores = cross_encoder.scores(
                        req_obj.wording, [str(item["excerpt"]) for item in group]
                    )
                    scored = sorted(
                        zip(scores, (str(item["evidence_id"]) for item in group), strict=True),
                        key=lambda pair: -float(pair[0]),
                    )
                    ranked_ids = [eid for _, eid in scored]
                    predicted_demo = bool(scored and float(scored[0][0]) >= ce_threshold)
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            latencies_ms.append(elapsed_ms)

            top3_items = [by_ev_id[eid] for eid in ranked_ids[:3] if eid in by_ev_id]
            if any(item.get("support") == "full" for item in top3_items):
                top3_hits += 1

            top1_item = by_ev_id[ranked_ids[0]] if ranked_ids else group[0]
            top1_full = top1_item.get("support") == "full"
            if predicted_demo:
                demo_decisions += 1
                if top1_full:
                    demo_correct += 1

            per_req_decisions[req_id][method_name] = {
                "status": "demonstrated" if predicted_demo else "partial_or_missing",
                "top1_evidence_id": str(top1_item["evidence_id"]),
                "top1_excerpt": str(top1_item["excerpt"]),
                "top1_support": str(top1_item.get("support")),
                "top1_near_miss": str(top1_item.get("near_miss_category", "")),
            }

        methods[method_name] = {
            "mode": "shadow" if method_name == "cross_encoder" else "active_baseline",
            "top3_full_support_hits": top3_hits,
            "top3_full_support_total": supportable_total,
            "top3_full_support_rate": (
                round(top3_hits / supportable_total, 4) if supportable_total else 0.0
            ),
            "top3_full_support_all_requirements_total": req_total,
            "top3_full_support_rate_all_requirements": (
                round(top3_hits / req_total, 4) if req_total else 0.0
            ),
            "demonstrated_correct": demo_correct,
            "demonstrated_total": demo_decisions,
            "demonstrated_precision": (
                round(demo_correct / demo_decisions, 4) if demo_decisions else None
            ),
            "demonstrated_decisions": demo_decisions,
            "requirements_total": req_total,
            "demonstrated_decision_rate": (
                round(demo_decisions / req_total, 4) if req_total else 0.0
            ),
            "p95_latency_ms": _p95(latencies_ms),
        }

    disagreements: list[dict[str, Any]] = []
    for req_id, group in test_groups.items():
        outcomes = per_req_decisions[req_id]
        statuses = {outcomes[m]["status"] for m in ("rules", "ridge", "cross_encoder")}
        top1_ids = {outcomes[m]["top1_evidence_id"] for m in ("rules", "ridge", "cross_encoder")}
        if len(statuses) > 1 or len(top1_ids) > 1:
            disagreements.append(
                {
                    "requirement_id": req_id,
                    "company": group[0]["company"],
                    "role_title": group[0]["role_title"],
                    "requirement": group[0]["requirement"],
                    "rules": outcomes["rules"],
                    "ridge": outcomes["ridge"],
                    "cross_encoder": outcomes["cross_encoder"],
                }
            )

    return {
        "total_pairs": len(pairs),
        "graded_pairs": len(graded),
        "train_pairs": len(train),
        "held_out_pairs": len(test),
        "held_out_requirements": len(test_groups),
        "held_out_companies": sorted(held_out),
        "cross_encoder_model": model_name,
        "cross_encoder_loaded": cross_encoder is not None,
        "methods": methods,
        "disagreements": disagreements,
    }
