"""Transferable skills shown at résumé review, as (posting term, backed skill, reason).

Shown to the owner only: never written into a résumé and never passed to a prompt.
"""

TRANSFERABLE_SKILLS = (
    # weak: owner to approve
    (
        "Terraform",
        "Docker",
        "Containers and IaC solve the same deploy-and-replicate infrastructure problem.",
    ),
    (
        "Kafka",
        "Apache Spark",
        "Spark processes continuous event streams the way Kafka feeds them.",
    ),
    (
        "Databricks",
        "Apache Spark",
        "Databricks is a managed Spark platform; the core engine is the same.",
    ),
    ("Prometheus", "Grafana", "Grafana dashboards are built directly on Prometheus metrics."),
    (
        "dbt",
        "ETL/ELT Pipelines",
        "dbt is a pipeline tool for transforming data, a core backed skill.",
    ),
    # weak: owner to approve
    ("Ruby", "Python", "Both are general-purpose, dynamically typed scripting languages."),
    (
        "Airflow",
        "ETL/ELT Pipelines",
        "Airflow schedules data workflows, which is pipeline orchestration.",
    ),
    ("Datadog", "Grafana", "Both are monitoring and observability dashboards for services."),
    ("Looker", "Tableau", "Both are BI tools for visualizing and exploring business data."),
    ("Jenkins", "GitHub Actions", "Both automate build and test pipelines in CI/CD."),
    # weak: owner to approve
    ("MongoDB", "Elasticsearch", "Both are NoSQL document stores for flexible-schema data."),
    (
        "Cassandra",
        "Apache HBase",
        "Both are wide-column NoSQL databases modeled on Hadoop patterns.",
    ),
    ("DynamoDB", "Redis", "Both are key-value stores tuned for fast lookups."),
    # weak: owner to approve
    ("Swift", "Rust", "Rust is a compiled, memory-safe systems language like Swift."),
    ("C#", "C++", "Both are statically typed compiled languages with similar syntax."),
    ("Power BI", "Tableau", "Both are BI dashboards for presenting business metrics."),
    ("Vue", "React", "Both are component-based frontend frameworks for the same job."),
    ("Angular", "React", "Both are component-based frontend frameworks for the same job."),
    ("Flask", "FastAPI", "Both build REST APIs in Python with a similar minimal style."),
    ("Django", "FastAPI", "Both build Python web backends and REST services."),
)
