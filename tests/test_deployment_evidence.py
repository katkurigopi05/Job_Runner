"""Deployment and pipeline files as project evidence (owner's decision, 2026-12-10).

The owner is building projects for the skills their postings ask for most
(Kubernetes, Terraform, Kafka, Airflow, dbt, Databricks, Ansible, Jenkins),
and a project counts for a skill only through files a sync reads. These are
the files those tools run from. Each is read only where its tool reads it,
and only for what it declares: a comment, a variables file or an unknown
`kind` declares nothing.
"""

from __future__ import annotations

import pytest

from packages.github.code_search import _path_priority
from packages.github.code_signals import Classification, inspect_file
from packages.github.infrastructure import declared_in, is_infrastructure_path
from packages.github.manifests import technologies

DEPLOYMENT = "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: api\n"
PLAY = (
    "- name: Set up the workstation\n"
    "  hosts: localhost\n"
    "  tasks:\n"
    "    - name: Say hello\n"
    "      ansible.builtin.debug:\n"
    "        msg: hello\n"
)


@pytest.mark.parametrize(
    ("path", "text", "expected"),
    [
        ("k8s/deployment.yaml", DEPLOYMENT, {"Kubernetes"}),
        (
            "deploy/all.yaml",
            "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: platform\n---\n" + DEPLOYMENT,
            {"Kubernetes"},
        ),
        (
            "charts/api/templates/service.yaml",
            "apiVersion: v1\nkind: Service\nmetadata:\n  name: {{ .Release.Name }}\n",
            {"Kubernetes"},
        ),
        ("k8s/kustomization.yaml", "resources:\n  - deployment.yaml\n", {"Kubernetes"}),
        ("charts/api/Chart.yaml", "apiVersion: v2\nname: api\nversion: 0.1.0\n", {"Helm"}),
        ("Jenkinsfile", "pipeline {\n  agent any\n  stages {}\n}\n", {"Jenkins"}),
        ("ci/build.Jenkinsfile", "node {\n  stage('Test') {}\n}\n", {"Jenkins"}),
        ("ansible/site.yml", PLAY, {"Ansible"}),
        ("playbooks/setup.yaml", PLAY, {"Ansible"}),
        ("ansible.cfg", "[defaults]\ninventory = inventory.ini\n", {"Ansible"}),
        (
            "dbt/dbt_project.yml",
            "name: postings\nprofile: postings\nmodel-paths: [models]\n",
            {"dbt"},
        ),
        ("databricks/databricks.yml", "bundle:\n  name: skill-trends\n", {"Databricks"}),
        (
            ".github/workflows/kind.yml",
            "jobs:\n  e2e:\n    steps:\n      - uses: helm/kind-action@v1\n",
            {"GitHub Actions", "Kubernetes"},
        ),
        (
            "jenkins/docker-compose.yml",
            "services:\n  jenkins:\n    image: jenkins/jenkins:lts-jdk17\n",
            {"Docker", "Docker Compose", "Jenkins"},
        ),
    ],
)
def test_deployment_and_pipeline_files_declare_their_tool(
    path: str, text: str, expected: set[str]
) -> None:
    assert is_infrastructure_path(path)
    assert declared_in(path, text) == expected


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("k8s/notes.yaml", "# kind: Deployment\n# apiVersion: apps/v1\nitems: []\n"),
        ("k8s/values.yaml", "apiVersion: v1\nkind: Banana\n"),
        ("k8s/deployment.yaml", "kind: Deployment\n"),
        ("charts/api/Chart.yaml", "description: no chart here\n"),
        ("Jenkinsfile", "// pipeline {\n"),
        ("ansible/group_vars/all.yml", "db_port: 5432\n"),
        ("ansible/roles/web/tasks/main.yml", "- name: Install\n  ansible.builtin.package:\n"),
        ("ansible.cfg", "# [defaults]\n"),
        ("dbt/dbt_project.yml", "name: postings\n"),
        ("databricks.yml", "# bundle:\nname: x\n"),
    ],
)
def test_a_comment_a_variables_file_or_an_unknown_kind_declares_nothing(
    path: str, text: str
) -> None:
    assert declared_in(path, text) == set()


@pytest.mark.parametrize(
    "path",
    [
        "config/app.yaml",
        ".github/ISSUE_TEMPLATE/bug.yml",
        "docs/templates/page.yaml",
        "node_modules/pkg/k8s/deployment.yaml",
        "vendor/charts/x/Chart.yaml",
        "README.md",
    ],
)
def test_other_yaml_is_not_read_as_a_deployment_file(path: str) -> None:
    assert not is_infrastructure_path(path)
    assert declared_in(path, DEPLOYMENT) == set()


def test_data_platform_and_operations_packages_name_their_tool() -> None:
    packages = {
        "apache-airflow",
        "confluent-kafka",
        "kafka-python",
        "aiokafka",
        "kafkajs",
        "dbt-core",
        "dbt-postgres",
        "databricks-sdk",
        "databricks-connect",
        "pyspark",
        "prometheus-client",
        "prom-client",
        "ansible-core",
    }
    assert technologies(packages) == [
        "Ansible",
        "Apache Airflow",
        "Apache Kafka",
        "Apache Spark",
        "Databricks",
        "dbt",
        "Prometheus",
    ]


def test_code_search_reads_a_deployment_file_first_when_the_posting_asks_for_its_tool() -> None:
    first = _path_priority("Jenkinsfile", {"jenkins"}, set())
    later = _path_priority("Jenkinsfile", {"docker"}, set())
    assert first is not None and later is not None
    assert first[0] == 0 and later[0] == 5
    assert _path_priority("k8s/deployment.yaml", {"kubernetes"}, set())[0] == 0  # type: ignore[index]
    assert _path_priority("Dockerfile", {"docker"}, set())[0] == 0  # type: ignore[index]


def test_a_jenkinsfile_is_declared_evidence_and_never_read_as_a_dockerfile() -> None:
    signals = list(inspect_file("Jenkinsfile", "pipeline {\n  agent any\n}\n"))
    assert [(s.skills, s.classification) for s in signals] == [
        (("jenkins",), Classification.DECLARED)
    ]


def test_a_folder_of_manifests_is_read_after_the_dependency_files() -> None:
    """The read stops at `MAX_MANIFESTS` files; twenty templates must not take the budget."""
    from packages.github.client import MAX_MANIFESTS
    from packages.github.infrastructure import evidence_order

    templates = [f"charts/api/templates/t{n:02}.yaml" for n in range(MAX_MANIFESTS)]
    paths = [*templates, "services/api/requirements.txt", "Dockerfile", "ansible/site.yml"]
    read = sorted(paths, key=evidence_order)[:MAX_MANIFESTS]
    assert read[:2] == ["Dockerfile", "services/api/requirements.txt"]
    assert len(read) == MAX_MANIFESTS
