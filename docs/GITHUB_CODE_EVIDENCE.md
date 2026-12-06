# Live GitHub code evidence

Moved from the README on 2026-12-06, unchanged apart from links.

Sync projects through the existing GitHub connection. Open **Resume Studio**
at `/resumes/studio`, paste the job description, select **Use live GitHub code
evidence**, and synthesize a draft. Turn on model rewriting if you also want
guarded revisions to bullets from your résumé and confirmed records.

Studio prioritizes required skills, shows preferred skills and alternatives, and
compares them with the résumé and confirmed internship and certification records.
The GitHub check ranks relevant imported repositories, reads their current
default-branch commit and tree, and verifies only selected file blobs. GitHub's
indexed code-search results suggest paths. If the index is unavailable the
pinned tree can still provide verifiable matches. Each finding is labeled
**Declared**, **Implemented**, **Documented**, or **Insufficient**.

Choose wording and confirm your contribution for each Projects claim you want to
keep. Leave a claim unchecked to skip it. Saving rechecks approved claims at the
current commit and reads back the rendered PDF before creating a new version.
Approved claims become Projects bullets in that version.
For example, a Python handler with an AWS Lambda response in
`src/lambda.py` supports the suggestion “Implemented a Python handler for AWS
Lambda.” The file and line range appear in Studio. Only the approved wording
appears in the résumé.

The check reads up to four repositories and ten files per repository, with a
64 KiB limit per source file. Forks and excluded repositories are skipped.
Private repositories need a token with read access and remain subject to the
existing Projects inclusion rules. Repository code stays out of model prompts,
and private permalinks stay out of résumé output. A small in-memory cache holds
derived signals for public files and uses the current commit in its key.

Implementation detection covers selected Python, FastAPI, AWS, Docker,
Kubernetes, and GitHub Actions patterns. Static checks cannot establish runtime
behavior, production deployment, or authorship. Source the rules cannot validate
may still appear as a declaration or documentation. The optional worker setting
adds a coverage report to application review. New code-backed claims are approved
in Studio through the existing résumé version workflow.
