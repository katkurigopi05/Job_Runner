"""Review rules for the owner's December 24, 2026 IT jobs list."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Literal

from packages.matching.it_titles import is_it_role
from packages.matching.skill_vocab import GENERAL, find_skills

Group = Literal["booming", "watch", "established", "older"]

# Each title and pattern comes from title_counts.py, ordered by the published groups.
_PATTERNS: tuple[tuple[str, Group, str], ...] = (
    (
        "AI Engineer",
        "booming",
        r"\b(ai|a\.i\.|gen ?ai|generative ai|artificial intelligence)"
        r"( software| platform| applications?| solutions)? engineer",
    ),
    ("Forward Deployed Engineer", "booming", r"forward[- ]deploy"),
    ("Machine Learning Engineer", "booming", r"machine learning engineer|\bml engineer"),
    (
        "AI / ML Researcher",
        "booming",
        r"(ai|ml|machine learning|applied|research) (research )?(scientist|researcher)"
        r"|research engineer",
    ),
    (
        "AI Consultant / Strategist",
        "booming",
        r"\bai\b.*(consultant|strategist|transformation)|(consultant|strategist).*\bai\b",
    ),
    ("Data Annotator / AI Trainer", "booming", r"annotat|\bai (trainer|tutor)|data label"),
    ("Data Center Technician", "booming", r"data ?cent(er|re) (technician|operations|engineer)"),
    ("Agentic AI / AI Agent Engineer", "watch", r"agentic|\bagents? (engineer|developer|platform)"),
    ("AI Architect", "watch", r"\b(ai|ml)(/ml)?( solutions?)? architect"),
    ("GPU / AI Infrastructure Engineer", "watch", r"\bgpu\b|\b(ai|ml) infra"),
    ("AI Security Engineer", "watch", r"\bai\b.*security|security.*\bai\b"),
    (
        "AI Governance / Responsible AI",
        "watch",
        r"(ai|model) (governance|risk|policy|ethics)|responsible ai",
    ),
    ("MLOps / LLMOps Engineer", "watch", r"\b(ml|llm|ai) ?ops\b"),
    ("AI Evaluation Engineer", "watch", r"\bevals?\b|evaluation engineer|model evaluation"),
    ("LLM Engineer", "watch", r"\bllm\b.*engineer|large language model"),
    ("Prompt / Context Engineer", "watch", r"(prompt|context) engineer"),
    (
        "Robotics / Autonomy Software Engineer",
        "watch",
        r"(robot|autonom)\w*.*(engineer|developer|scientist)",
    ),
    ("Quantum Software / Researcher", "watch", r"quantum"),
    (
        "Software Engineer / Developer",
        "established",
        r"software (engineer|developer|development engineer)|\bsde\b|\bswe\b",
    ),
    ("Full-Stack Developer", "established", r"full[- ]?stack"),
    ("Back-End Developer", "established", r"back[- ]?end"),
    ("Front-End Developer", "established", r"front[- ]?end"),
    (
        "Mobile Developer (iOS / Android)",
        "established",
        r"\bios\b|android|mobile (engineer|developer|software)",
    ),
    ("Embedded / Firmware Engineer", "established", r"embedded|firmware"),
    ("Data Scientist", "established", r"data scien"),
    ("Data Engineer", "established", r"data engineer"),
    ("Analytics Engineer", "established", r"analytics engineer"),
    ("Data Architect", "established", r"data architect"),
    ("Security Engineer", "established", r"security engineer"),
    ("Security Analyst / SOC Analyst", "established", r"(security|soc|cyber\w*) analyst"),
    ("Security Architect", "established", r"security architect"),
    ("Cloud Security Engineer", "established", r"cloud security"),
    (
        "Identity (IAM) Engineer",
        "established",
        r"\biam\b|identity (and|&) access|identity engineer",
    ),
    (
        "Penetration Tester / Red Team",
        "established",
        r"penetration|pen ?test|red team|offensive security",
    ),
    ("GRC / IT Risk", "established", r"\bgrc\b|(it|technology|cyber\w*) (risk|audit|compliance)"),
    ("Cloud Engineer", "established", r"cloud (engineer|infrastructure engineer|developer)"),
    ("Cloud / Solutions Architect", "established", r"(cloud|solutions?|aws|azure) architect"),
    ("DevOps Engineer", "established", r"devops|devsecops"),
    ("Site Reliability Engineer", "established", r"site reliability|\bsre\b"),
    ("Platform Engineer", "established", r"platform engineer"),
    ("Solutions Engineer", "established", r"solutions? engineer"),
    ("Technical Program Manager", "established", r"technical (program|project) manage"),
    (
        "Quantitative Developer / Researcher",
        "established",
        r"quant(itative)? (dev|res|analy|trad|eng|strat)",
    ),
    (
        "IT Manager / Director",
        "established",
        r"\bit (manager|director)|(director|manager|head),? (of )?(it|information technology)\b"
        r"|information technology (manager|director)",
    ),
    ("CIO / CTO / CISO", "established", r"\bcio\b|\bcto\b|\bciso\b|chief (information|technology)"),
    ("Systems Engineer", "older", r"systems? engineer"),
    ("Systems Analyst", "older", r"systems? analyst"),
    ("Business Analyst (IT)", "older", r"business (systems? )?analyst"),
    ("Data Analyst", "older", r"data analyst"),
    ("BI Developer / BI Analyst", "older", r"business intelligence|\bbi\b|power bi|tableau"),
    ("ETL / Data Warehouse Developer", "older", r"\betl\b|data warehouse"),
    (
        "QA / Test Engineer",
        "older",
        r"\bqa\b|quality assurance|\bsdet\b|test (automation|engineer)|software test",
    ),
    ("Java Developer", "older", r"\bjava\b"),
    (".NET / C# Developer", "older", r"\.net\b|c#"),
    ("Web Developer", "older", r"web (dev|eng|app)"),
    ("Game Developer", "older", r"game(play)? (dev|eng|prog)|\bunity\b|\bunreal\b"),
    ("Network Administrator / Engineer", "older", r"network (admin|engineer|technician|analyst)"),
    ("Network Architect", "older", r"network architect"),
    ("ERP / SAP / Oracle Consultant", "older", r"\bsap\b|\berp\b|netsuite|oracle"),
    ("Salesforce Developer / Admin", "older", r"salesforce (dev|admin|eng|arch|consult)"),
    ("ServiceNow Developer / Admin", "older", r"servicenow"),
    (
        "Integration / Middleware Developer",
        "older",
        r"integration (eng|dev|arch|spec)|middleware|mulesoft",
    ),
    ("Release / Build Engineer", "older", r"(release|build) engineer"),
    (
        "Information System Security Officer",
        "older",
        r"information systems? security (officer|manager)|\bisso\b",
    ),
    ("IT Auditor", "older", r"\bit audit|information systems audit|technology audit"),
    ("IT Project Manager", "older", r"\bit project manager|project manager,? it\b|scrum master"),
    ("Technical Writer", "older", r"technical writer|documentation engineer"),
    ("UX / UI Designer", "older", r"\bux\b|\bui\b|product designer|user experience"),
    ("Computer Programmer", "older", r"programmer(?!.*(cnc|plc))"),
    (
        "Systems Administrator",
        "older",
        r"systems? admin|sysadmin|(linux|windows|unix) (admin|engineer)",
    ),
    ("Help Desk / Desktop Support", "older", r"help ?desk|service desk|desktop support|deskside"),
    (
        "IT Support Specialist",
        "older",
        r"it support|technical support|support (engineer|specialist).*\bIT\b|computer support",
    ),
    ("Database Administrator", "older", r"database admin|\bdba\b"),
    ("Mainframe / COBOL Developer", "older", r"mainframe|cobol|as/?400"),
)
LISTED = {name: (group, re.compile(pattern, re.I)) for name, group, pattern in _PATTERNS}

_REVIEW_WORDS = re.compile(r"\b(?:sales|marketing|counsel|recruit\w*)\b", re.I)
#: Never for the owner (2026-12-24), whatever else the title says, so never read.
_PRODUCT_MANAGER = re.compile(r"\bproduct[\s-]+manag(?:er\w*|ement)\b", re.I)


def reason_to_read(title: str | None, description: str | None) -> str | None:
    named = title or ""
    if _PRODUCT_MANAGER.search(named):
        return None
    for group, pattern in LISTED.values():
        if pattern.search(named):
            if group in ("established", "older"):
                return None
            reason = "new kind of title"
            break
    else:
        if not is_it_role(title):
            return None
        reason = "not on the list"

    if is_it_role(title) and not _REVIEW_WORDS.search(named):
        technical = {skill.key for skill in find_skills(description or "")} - GENERAL - {"excel"}
        if len(technical) >= 3:
            return None
    return reason


def key(title: str | None, description: str | None) -> str:
    content = json.dumps((title, description), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(content.encode("utf-8")).hexdigest()
