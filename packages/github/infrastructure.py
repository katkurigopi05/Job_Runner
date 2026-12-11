"""What a repository's own container and CI files declare, named the way a résumé names it.

Added 2026-11-14 for the Resume Studio, at the owner's asking: a Dockerfile,
a compose file and a GitHub Actions workflow are files the project runs, so
what they declare is a fact about the project with the same standing as a
package in its `requirements.txt` (`manifests.py`, CLAUDE.md §2.1).

The same two limits keep it evidence rather than a guess:

- **Only what the file declares.** A Dockerfile with a `FROM` line declares
  Docker. A compose file's `image:` and a workflow's `uses:` name the image
  and the action. Comments and `run:` scripts are not read: a shell line can
  mention a tool the project only checks for.
- **Only rows in the tables below.** An image or action missing from them is
  ignored, never turned into a name by rule. Adding a row is a decision about
  what may appear on a résumé; make it deliberately.

A README is not read, here or anywhere: it names tools the author compared
against, which is prose and not a declaration (`manifests.py`).

**Deployment and pipeline files** (owner's decision, 2026-12-10) are read the
same way, so that a project built to learn a tool counts for it: a Kubernetes
manifest (`apiVersion` and a `kind` from `KUBERNETES_KINDS`, in a folder such
files are kept in, or a Helm chart's `templates/`), a Helm `Chart.yaml`, a
`Jenkinsfile`, an Ansible play or `ansible.cfg`, a `dbt_project.yml`, and a
Databricks `databricks.yml` bundle. Each declares its tool only when its own
structure is there: a commented line, a variables file, a role's task list or
an unknown `kind` declares nothing. Other YAML is never read for these.
"""

from __future__ import annotations

import re

from packages.github.manifests import is_project_path

_DOCKERFILE_RE = re.compile(r"^(?:Dockerfile|Containerfile)(?:\.[\w.-]+)?$|^[\w.-]+\.Dockerfile$")
_COMPOSE_NAMES = frozenset(
    {"docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"}
)
_WORKFLOW_RE = re.compile(r"^\.github/workflows/[^/]+\.ya?ml$")

_FROM_RE = re.compile(r"^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)", re.IGNORECASE | re.MULTILINE)
_IMAGE_RE = re.compile(r"^\s*(?:-\s*)?image:\s*[\"']?([^\s\"'#]+)", re.MULTILINE)
_USES_RE = re.compile(r"^\s*(?:-\s*)?uses:\s*[\"']?([^\s\"'#@]+)", re.MULTILINE)
_SERVICES_RE = re.compile(r"^services:\s*$", re.MULTILINE)
_JOBS_RE = re.compile(r"^jobs:\s*$", re.MULTILINE)

_JENKINSFILE_RE = re.compile(r"^Jenkinsfile(?:\.[\w.-]+)?$|^[\w.-]+\.Jenkinsfile$")
_YAML_RE = re.compile(r"\.ya?ml$")
#: Folders Kubernetes manifests are kept in. YAML anywhere else is not read for one.
_KUBERNETES_DIRS = frozenset(
    {"k8s", "kubernetes", "manifests", "deploy", "deployment", "deployments"}
)
#: A Helm chart's `templates/` sits under one of these.
_CHART_DIRS = frozenset({"charts", "helm"})
_ANSIBLE_DIRS = frozenset({"ansible", "playbooks"})
_KUSTOMIZATION_NAMES = frozenset({"kustomization.yaml", "kustomization.yml"})

#: The `kind` of a Kubernetes object. A manifest declaring any other kind declares nothing.
KUBERNETES_KINDS = frozenset(
    {
        "ClusterRole",
        "ClusterRoleBinding",
        "ConfigMap",
        "CronJob",
        "DaemonSet",
        "Deployment",
        "HorizontalPodAutoscaler",
        "Ingress",
        "Job",
        "Kustomization",
        "Namespace",
        "NetworkPolicy",
        "PersistentVolumeClaim",
        "Pod",
        "Role",
        "RoleBinding",
        "Secret",
        "Service",
        "ServiceAccount",
        "StatefulSet",
    }
)

_DOCUMENTS_RE = re.compile(r"^---\s*$", re.MULTILINE)
_API_VERSION_RE = re.compile(r"^apiVersion:\s*\S", re.MULTILINE)
_KIND_RE = re.compile(r"^kind:\s*[\"']?([A-Za-z]+)[\"']?\s*$", re.MULTILINE)
_KUSTOMIZE_RE = re.compile(r"^(?:resources|bases|components):\s*$", re.MULTILINE)
_CHART_RE = re.compile(r"^apiVersion:\s*[\"']?v[12][\"']?\s*$", re.MULTILINE)
_NAME_RE = re.compile(r"^name:\s*\S", re.MULTILINE)
_PIPELINE_RE = re.compile(r"^\s*(?:pipeline|node)\s*[({]", re.MULTILINE)
_ANSIBLE_CONFIG_RE = re.compile(r"^\[defaults\]\s*$", re.MULTILINE)
_PLAY_HOSTS_RE = re.compile(r"^(?:-\s+|\s{2,4})hosts:\s*\S", re.MULTILINE)
_PLAY_BODY_RE = re.compile(
    r"^(?:-\s+|\s{2,4})(?:tasks|roles|pre_tasks|post_tasks|handlers):", re.MULTILINE
)
_IMPORT_PLAYBOOK_RE = re.compile(r"^-\s+(?:ansible\.builtin\.)?import_playbook:\s*\S", re.MULTILINE)
_DBT_PROJECT_RE = re.compile(r"^(?:profile|model-paths|models):", re.MULTILINE)
_BUNDLE_RE = re.compile(r"^bundle:\s*$", re.MULTILINE)

#: Kinds of file a project keeps many of. Read after every other kind (`evidence_order`).
_MANY_PER_PROJECT = frozenset({"kubernetes_manifest", "ansible_playbook"})

#: Registries an image may be prefixed with. Dropped before the lookup.
_REGISTRIES = ("docker.io/", "ghcr.io/", "quay.io/", "public.ecr.aws/", "library/")

#: Image repository to the name a résumé uses.
IMAGE_NAMES: dict[str, str] = {
    "postgres": "PostgreSQL",
    "bitnami/postgresql": "PostgreSQL",
    "pgvector/pgvector": "pgvector",
    "ankane/pgvector": "pgvector",
    "mysql": "MySQL",
    "mariadb": "MariaDB",
    "mongo": "MongoDB",
    "redis": "Redis",
    "redis/redis-stack": "Redis",
    "redis/redis-stack-server": "Redis",
    "rabbitmq": "RabbitMQ",
    "confluentinc/cp-kafka": "Apache Kafka",
    "bitnami/kafka": "Apache Kafka",
    "apache/kafka": "Apache Kafka",
    "elasticsearch": "Elasticsearch",
    "qdrant/qdrant": "Qdrant",
    "nginx": "Nginx",
    "traefik": "Traefik",
    "grafana/grafana": "Grafana",
    "prom/prometheus": "Prometheus",
    "minio/minio": "MinIO",
    "ollama/ollama": "Ollama",
    "nvidia/cuda": "CUDA",
    "apache/airflow": "Apache Airflow",
    "apache/spark": "Apache Spark",
    "jenkins/jenkins": "Jenkins",
}

#: Action, or the owner of a family of actions (ending in `/`), to a résumé name.
ACTION_NAMES: dict[str, str] = {
    "aws-actions/": "AWS",
    "google-github-actions/": "Google Cloud",
    "azure/login": "Azure",
    "azure/webapps-deploy": "Azure",
    "azure/setup-kubectl": "Kubernetes",
    "azure/k8s-deploy": "Kubernetes",
    "azure/setup-helm": "Helm",
    "docker/": "Docker",
    "hashicorp/setup-terraform": "Terraform",
    "pulumi/actions": "Pulumi",
    "astral-sh/setup-uv": "uv",
    "helm/kind-action": "Kubernetes",
    "helm/chart-testing-action": "Helm",
    "databricks/setup-cli": "Databricks",
}


def file_kind(path: str) -> str | None:
    """Which container, CI or deployment file `path` (repository-relative) is, or None."""
    if _WORKFLOW_RE.match(path):
        return "workflow"
    if not is_project_path(path):
        return None
    parts = path.split("/")
    name, folders = parts[-1], {part.lower() for part in parts[:-1]}
    by_name = {
        "ansible.cfg": "ansible_config",
        "Chart.yaml": "helm_chart",
        "dbt_project.yml": "dbt_project",
        "databricks.yml": "databricks_bundle",
        "databricks.yaml": "databricks_bundle",
    }
    if name in _COMPOSE_NAMES:
        return "compose"
    if _DOCKERFILE_RE.match(name):
        return "dockerfile"
    if _JENKINSFILE_RE.match(name):
        return "jenkinsfile"
    if name in by_name:
        return by_name[name]
    if not _YAML_RE.search(name):
        return None
    if folders & _ANSIBLE_DIRS:
        return "ansible_playbook"
    charted = bool(folders & _CHART_DIRS) and "templates" in folders
    if name in _KUSTOMIZATION_NAMES or folders & _KUBERNETES_DIRS or charted:
        return "kubernetes_manifest"
    return None


def is_infrastructure_path(path: str) -> bool:
    """Whether `path` (repository-relative) is a container, CI or deployment file of the project."""
    return file_kind(path) is not None


def evidence_order(path: str) -> tuple[int, int, str]:
    """Sort key for the files a sync reads: kinds a project keeps many of last, then shallowest.

    The read stops at a fixed number of files. A Helm chart's templates and a
    folder of manifests would otherwise crowd out a dependency file one folder
    deeper, and one manifest already declares what the rest would.
    """
    return (int(file_kind(path) in _MANY_PER_PROJECT), path.count("/"), path)


def _image_name(reference: str) -> str | None:
    """The résumé name for an image reference, or None when it is not in the table."""
    repository = reference.lower().split("@", 1)[0]
    for registry in _REGISTRIES:
        repository = repository.removeprefix(registry)
    # A tag follows the last colon; a registry port would sit before a slash.
    head, _, tail = repository.rpartition(":")
    if head and "/" not in tail:
        repository = head
    return IMAGE_NAMES.get(repository)


def _action_name(action: str) -> str | None:
    lowered = action.lower()
    for prefix, name in ACTION_NAMES.items():
        matches = lowered.startswith(prefix) if prefix.endswith("/") else lowered == prefix
        if matches:
            return name
    return None


def _images(text: str, pattern: re.Pattern[str]) -> set[str]:
    return {name for name in map(_image_name, pattern.findall(text)) if name}


def _kubernetes(path: str, text: str) -> bool:
    if path.rsplit("/", 1)[-1] in _KUSTOMIZATION_NAMES and _KUSTOMIZE_RE.search(text):
        return True
    return any(
        _API_VERSION_RE.search(document)
        and any(kind in KUBERNETES_KINDS for kind in _KIND_RE.findall(document))
        for document in _DOCUMENTS_RE.split(text)
    )


def _ansible_play(text: str) -> bool:
    play = bool(_PLAY_HOSTS_RE.search(text) and _PLAY_BODY_RE.search(text))
    return play or bool(_IMPORT_PLAYBOOK_RE.search(text))


#: What a deployment or pipeline file declares, given that its own structure is there.
_DEPLOYMENT_FILES = {
    "kubernetes_manifest": ("Kubernetes", _kubernetes),
    "helm_chart": (
        "Helm",
        lambda _path, text: bool(_CHART_RE.search(text) and _NAME_RE.search(text)),
    ),
    "jenkinsfile": ("Jenkins", lambda _path, text: bool(_PIPELINE_RE.search(text))),
    "ansible_config": ("Ansible", lambda _path, text: bool(_ANSIBLE_CONFIG_RE.search(text))),
    "ansible_playbook": ("Ansible", lambda _path, text: _ansible_play(text)),
    "dbt_project": (
        "dbt",
        lambda _path, text: bool(_NAME_RE.search(text) and _DBT_PROJECT_RE.search(text)),
    ),
    "databricks_bundle": ("Databricks", lambda _path, text: bool(_BUNDLE_RE.search(text))),
}


def declared_in(path: str, text: str) -> set[str]:
    """Résumé names for what one container, CI or deployment file declares; unknowns drop out."""
    kind = file_kind(path)
    if kind == "workflow":
        if not _JOBS_RE.search(text):
            return set()
        actions = {name for name in map(_action_name, _USES_RE.findall(text)) if name}
        return {"GitHub Actions"} | actions
    if kind == "compose":
        if not _SERVICES_RE.search(text):
            return set()
        return {"Docker", "Docker Compose"} | _images(text, _IMAGE_RE)
    if kind == "dockerfile":
        if not _FROM_RE.search(text):
            return set()
        return {"Docker"} | _images(text, _FROM_RE)
    if kind in _DEPLOYMENT_FILES:
        name, declares = _DEPLOYMENT_FILES[kind]
        return {name} if declares(path, text) else set()
    return set()
