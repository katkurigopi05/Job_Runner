"""Which titles are IT roles: the owner reads only IT postings (2026-11-09)."""

from __future__ import annotations

import pytest

from packages.matching.it_titles import ADJACENT_GROUPS, IT_GROUPS, is_it_role, it_group

#: Illustrative examples from the BLS 2018 SOC computer occupations (15-1211 to
#: 15-1299), 11-3021 and 15-2051, as an employer would post them.
SOC_EXAMPLES = (
    "Information Systems Analyst",
    "Systems Architect",
    "Network Security Analyst",
    "IT Risk Specialist",
    "Network Support Technician",
    "Help Desk Technician",
    "IT Support Specialist",
    "Computer Network Engineer",
    "Database Administrator",
    "Data Architect",
    "Database Developer",
    "Network Analyst",
    "Systems Programmer",
    "Mobile Applications Developer",
    "Software Quality Engineer",
    "Web Applications Developer",
    "Data Center Operator",
    "Business Intelligence Developer",
    "Chief Technology Officer",
)

TODAYS_IT_TITLES = (
    "Software Engineer",
    "Sr. SW Engineer",
    "Senior Manager, Full-stack Engineer",
    "Staff Machine Learning Engineer",
    "Lead Data Engineer",
    "Data Scientist, Professional Senior",
    "Site Reliability Engineer, AI Inference",
    "DevOps Engineer (m/f/d)",
    "Senior Information Security Analyst",
    "ServiceNow Developer",
    "SAP ABAP Developer",
    "Desktop Support Technician",
    "Program Manager (IT)",
    "Director, Software Engineering",
    "Firmware Engineer",
    # Research and analyst roles, owner's note of 2026-11-09.
    "Senior Applied Researcher",
    "Operations Research Engineer",
    "Quantum Topological Qubits Research Scientist",
    "Robotics Researcher",
    "Senior Business System Analyst (Order Management)",
    "Business Analyst - Metrics & Reporting",
    "MDM analyst",
    "Sr. Threat Hunting Intelligence Analyst II",
)

#: Titles the rule missed on 2026-12-03, read from the open postings: newer
#: AI-era names, security and architecture titles, word orders it never saw,
#: and the analyst roles the owner asked after ("why there are no analyst or
#: data scientist or research analyst").
MISSED_IT_TITLES = (
    "Forward Deployed Engineer",
    "Forward Deployed Engineer (FDE)",
    "Forward Deployment Engineer",
    "Deployment Strategist",
    "Agent Engineer",
    "Prompt Engineer",
    "Inference Engineer",
    "GPU Kernel Engineer",
    "Model Behavior Engineer",
    "Large Language Model Architect",
    "Data Labeling Specialist",
    "GRC Engineer",
    "Detection Engineer",
    "Privacy Engineer",
    "Trust and Safety Engineer",
    "Insider Threat Program Hunt Analyst",
    "Manager, Enterprise Security Architecture",
    "Platform Architect",
    "Technology Architect",
    "Head of Enterprise Architecture",
    "Observability Engineer",
    "Network Production Engineer",
    "Support Engineer",
    "Customer Success Engineer",
    "Implementation Engineer - Remote",
    "Manager, Support Engineering",
    "Manager, Data Operations",
    "Director, Data Management",
    "Data Migration Analyst",
    "Engineer, Cloud",
    "Engineer, Applications Development",
    "Engineer, Embedded FW Development",
    "Founding Engineer",
    "Growth Engineer",
    "Technical Writer",
    "Research Analyst",
    "Product Analyst",
    "Quantitative Analyst",
    "Client Quantitative Analyst",
    "Quant Researcher",
    "Reporting Analyst",
    "Insights Analyst",
    "Decision Scientist",
    "Business Technology Analyst",
    "Applications Development Technology Analyst",
    "Analyst, Application Development and Maintenance",
    # Found on 2026-12-24 by checking a list of IT jobs against the open postings.
    "Director, Identity & Access Management",
    "COBOL/Legacy Analysts - Senior",
    "Lead Systems Administration",
)

#: Software at one company and something else at another. The owner's call,
#: 2026-12-03: "any thing realted to software" is read.
AMBIGUOUS_ENGINEERING = (
    "Engineering Manager",
    "Engineering Manager, Infrastructure",
    "Product Engineer",
    "Design Engineer",
    "Production Engineer",
    "Reliability Engineer",
    "Performance Engineer",
    "Test Engineer",
    "System Test Engineer",
    "Quality Engineer",
    "Staff Engineer",
    "Engineer II",
    "Research Scientist",
    "Researcher, Rolling Research (Slack)",
    "Legal Engineer",
    "Architect",
)

NOT_IT = (
    "(USA) Front End Coach",
    "Security Officer",
    "Loss Prevention Associate",
    "Spark Driver",
    "Sr. Mobile Expert",
    "Mobile Associate, Store-in-Store - Retail Sales",
    "Data Entry Clerk",
    "Provider Network Analyst",
    "API 510 Pressure Vessel Inspector",
    "Cashier",
    "Pharmacy Technician",
    "Mechanical Design Engineer",
    "Sr. Electrical Engineer",
    "Teller",
    "SMB Account Executive – Data Foundation (MuleSoft + Informatica)",
    "Inside Sales Representative, Cloud",
    # "not like sale executive, sale manager", owner, 2026-11-09.
    "Sales Manager - Cloud Platform",
    "Director of Sales, AI Solutions",
    "Business Development Manager, Data Center",
    "Research Associate II - Bioassay",
    "Sr Scientist, Inflammation Biomarkers and Translational Research",
    "Senior Financial Analyst",
    "Senior Analyst, Supply Chain Planning",
    "Credit Analyst",
    "Billing Analyst",
    "Customer Service Analyst",
    # An engineer or scientist in a field that is not IT, 2026-12-03.
    "Manufacturing Engineer",
    "Process Engineer",
    "Supplier Quality Engineer",
    "Test Engineering Technician",
    "Building Engineer",
    "Facilities Engineer",
    "Project Engineer",
    "Distribution Engineer",
    "Field Service Engineer",
    "Controls Engineer",
    "Commissioning Engineer",
    "Scientist, Assay Development",
    "Clinical Research Scientist",
    "Clinical Lab Scientist",
    # What the first draft of the 2026-12-03 rule wrongly added, read from the open postings.
    "Trust Reporting Analyst, Collateralized Loan Obligation",
    "Assistant Production Supervisor - Test Engineering",
    "Shift Charge Engineer",
    "System Safety Engineer",
    "Continuous Improvement Engineer",
    "Manager, Technical Recruiting - Engineering",
    "Product Installation Engineer",
    "GIS Field Engineer Supervisor",
    "ME Engineer",
    "",
    None,
)


#: A store's or a plant's "front end" is its checkout lanes or the start of a
#: production line. Every one of these was an open posting on 2026-12-03 read as
#: software (Albertsons alone had 125 "Front End Entry Level" postings).
FRONT_END_STORE_AND_PLANT = (
    "Front End Entry Level",
    "Front End Mechanic",
    "Cans Front End Mechanic",
    "Front End Operator",
    "Frontend Operator",
    "Front End Operator-3",
    "Frontend Overhaul Mechanic",
    "OPERATIONS MECHANIC - FRONT END | 4 ON 4 OFF | 6P - 6A | STARTING WAGE",
    "OPERATIONS MECHANIC \u2013 FRONT END | 4 ON 4 OFF | 6A \u2013 6P | STARTING WAGE",
    "Front End Team Leader",
    "Front end",
    "PT Front End Retail Coordinator",
    "Front End Coordinator",
    "Retail Front End Coordinator",
    "FT Retail Front End Coordinator",
    "PART TIME FRONT END MANAGER",
    "Front End Customer Experience Coordinator/Supervisor, Experience and Operations",
)

#: The same words as a software job, which must still read as one.
FRONT_END_SOFTWARE = (
    "Front End Engineer",
    "Frontend Developer",
    "Senior Front-End Software Engineer",
    "Front End Engineering Manager",
    "Frontend Lead Engineer",
    "Staff Engineer, Frontend",
    "Front-End Web Developer",
)


@pytest.mark.parametrize(
    "title", SOC_EXAMPLES + TODAYS_IT_TITLES + MISSED_IT_TITLES + FRONT_END_SOFTWARE
)
def test_an_it_title_is_an_it_role(title):
    assert it_group(title) in IT_GROUPS
    assert is_it_role(title)


@pytest.mark.parametrize("title", AMBIGUOUS_ENGINEERING)
def test_an_engineer_in_no_named_field_is_read_as_software(title):
    assert it_group(title) == "engineering"
    assert is_it_role(title)


@pytest.mark.parametrize("title", NOT_IT + FRONT_END_STORE_AND_PLANT)
def test_a_title_outside_it_is_not_an_it_role(title):
    assert it_group(title) is None
    assert not is_it_role(title)


@pytest.mark.parametrize(
    ("title", "group"),
    [
        ("Lead Product Manager - Technical", "product_program"),
        ("Senior Director, Technical Program Management", "product_program"),
        ("Lead UX Designer", "ux_design"),
        ("Solutions Consultant 2", "tech_sales_consulting"),
        ("Pre-Sales Solutions Engineer", "tech_sales_consulting"),
        ("Presales Solutions Engineer - Data Management", "tech_sales_consulting"),
        ("Solution Engineer, Commercial Sales", "tech_sales_consulting"),
        ("Solutions Engineer (Optical)", "tech_sales_consulting"),
        ("Sales Engineer, Zero Trust", "tech_sales_consulting"),
        ("Technical Program Manager, Hardware Engineering", "product_program"),
        ("Technical Program Manager, AI for Chip Design", "product_program"),
        ("Technical Program Manager, Data Center Construction", "product_program"),
        ("Staff Technical Program Manager, Battery & HV Systems", "product_program"),
        # The owner's yes named the fields. A title that names none is not in.
        ("Technical Program Manager", "product_program"),
        ("Director, Technical Program Management - Global Payment Network", "product_program"),
        ("Product Manager, AI Infrastructure", "product_program"),
        ("Technical Account Manager", "tech_sales_consulting"),
        ("ASIC DFT Engineer", "hardware"),
        ("IC Verification Engineer", "hardware"),
        ("Technical Project Manager", "product_program"),
        # Hardware keeps its label rather than reading as general engineering.
        ("Signal and Power Integrity Engineer", "hardware"),
        ("Digital Design Engineer", "hardware"),
        ("Circuit Design Engineer", "hardware"),
        ("CPU Performance Architect", "hardware"),
    ],
)
def test_an_it_adjacent_title_is_labelled_but_not_it_unless_named(title, group):
    assert it_group(title) == group
    assert group in ADJACENT_GROUPS
    assert not is_it_role(title)
    assert is_it_role(title, include={group})


def test_an_unknown_adjacent_group_is_refused():
    with pytest.raises(ValueError, match="unknown IT-adjacent groups: pilots"):
        is_it_role("Software Engineer", include={"pilots"})


def test_it_is_a_word_only_in_capitals():
    assert it_group("Make It Happen Associate") is None
    assert it_group("IT Business Lead Analyst, Vice President") in IT_GROUPS


@pytest.mark.parametrize(
    "title",
    [
        "Solutions Engineer",
        "Senior Solutions Engineer, Consumer",
        "AI Solutions Engineer (5899)",
    ],
)
def test_a_solutions_engineer_is_it_and_keeps_its_group(title):
    """Owner, 2026-12-24. The group still chooses the base résumé (`nearest_role`)."""
    assert is_it_role(title)
    assert it_group(title) == "tech_sales_consulting"


@pytest.mark.parametrize(
    "title",
    [
        "Technical Program Manager, Data Platform",
        "Staff Technical Program Manager - Security",
        "Senior Technical Program Manager - LLM Safety",
        "Staff Technical Program Manager, IT & Employee Experience",
        "Senior Director, Technical Program Management, Cloud",
        "Senior Technical Project Manager, Software",
        "Technical Program Manager, Network Engineering",
        "SAP Technical Project Manager",
    ],
)
def test_a_technical_program_manager_in_an_it_field_is_it(title):
    """Owner, 2026-12-24: in software, data, cloud, security or AI."""
    assert is_it_role(title)
    assert it_group(title) == "product_program"


@pytest.mark.parametrize(
    ("title", "group"),
    [
        ("Information System Security Officer (ISSO)", "security"),
        ("Senior Information Systems Security Officer", "security"),
        ("Business Information Security Officer", "security"),
        ("Chief Information Security Officer", "it_leadership"),
        ("Geospatial ISSO", "security"),
    ],
)
def test_an_information_security_officer_is_not_a_guard(title, group):
    assert it_group(title) == group
    assert is_it_role(title)


@pytest.mark.parametrize(
    "title",
    ["Retail Security Officer", "Building Security Officer", "Contractor Special Security Officer"],
)
def test_a_guard_is_still_not_it(title):
    assert not is_it_role(title)
