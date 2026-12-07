"""Workable adapter — CLAUDE.md §8, fourth in the build order.

Built from the live DOM of Open's Product Engineer posting and application:
``apply.workable.com/open-252/j/6D0FEF463C``. Workable differs from the other
adapters again:

- stable ``data-ui`` attributes identify posting content;
- the application has one real, unnamed ``form``;
- labels wrap controls three ancestors above them;
- file inputs have no name and a generated id;
- employer questions use opaque names such as ``QA_10337894``.

Only parsing and enumeration were verified without changing a real form.
Filling and submission remain explicit gaps rather than unchecked write paths.
"""

from __future__ import annotations

import re
from typing import Any

from packages.ats.base import (
    FillReport,
    ManualCompletionRequired,
    Option,
    ParsedPosting,
    Question,
    QuestionKind,
    Receipt,
)
from packages.ats.form import ancestor_text, field_selector, fill_form, submit_form
from packages.ats.greenhouse import _clean_label, _kind_for
from packages.ats.navigate import (
    FORM_READY_TIMEOUT_MS,
    POSTING_READY_TIMEOUT_MS,
    application_route,
    locate_form,
)
from packages.ats.navigate import wait_for_form as _wait_for_form
from packages.ats.navigate import wait_for_posting as _wait_for_posting

#: https://apply.workable.com/<company>/j/<id>[/apply]
_URL_RE = re.compile(
    r"^https?://apply\.workable\.com/(?P<company>[\w.-]+)/j/(?P<job_id>[A-Z0-9]+)"
    r"(?:/apply)?/?(?:[?#].*)?$",
    re.I,
)

SELECTORS: dict[str, str] = {
    # The live form carries no `action`. The fixture that passed for months
    # did, because it was written beside this selector. `locate_form` picks the
    # candidate with the most fields, so admitting a bare `form` here does not
    # hand back the site search box.
    "form": "form[action*='/apply'], form",
    "posting_title": "[data-ui='job-title']",
    "posting_location": "[data-ui='job-workplace']",
    "posting_body": (
        "[data-ui='job-description'], [data-ui='job-requirements'], [data-ui='job-benefits']"
    ),
    "fields": (
        "input:not([type='hidden']):not([type='submit']):not([type='button'])"
        ":not([id^='iti-']), textarea, select"
    ),
    # Walked up to with `closest()`, not XPath: see `form.ancestor_text`.
    "label_ancestor": "label",
    "file_container": "div",
    "option": "option",
    "submit_button": "button[type='submit'], input[type='submit']",
    "confirmation": "[data-ui*='confirmation'], [class*='confirmation'], [class*='thank']",
    "captcha": (
        "iframe[src*='recaptcha'], iframe[src*='hcaptcha'], "
        ".g-recaptcha, .h-captcha, iframe[title*='challenge']"
    ),
    "closed_marker": (
        "text=/no longer accepting applications/i, "
        "text=/this job is closed/i, text=/position has been filled/i"
    ),
}

#: Workable puts the form on `/apply`.
APPLICATION_SEGMENT: str | None = "apply"

_FILE_PROMPT = "Choose file or drag and drop here"
_EMPLOYER_PREFIX = "QA_"

_CORE_KEYS = {
    "firstname": "first_name",
    "lastname": "last_name",
    "email": "email",
    "phone": "phone",
    "address": "location",
    "city": "location",
    "postcode": "location",
    "country": "location",
    "resume": "resume",
    "cover_letter": "cover_letter",
}


def profile_key_for(field_name: str) -> str | None:
    """Return deterministic core mapping; opaque QA fields never guess."""
    return _CORE_KEYS.get(field_name)


def is_employer_question(field_name: str) -> bool:
    """Check if a field is an employer-specific question."""
    return field_name.startswith(_EMPLOYER_PREFIX)


class WorkableAdapter:
    """Read a Workable posting and its application questions."""

    name = "workable"

    @staticmethod
    def matches(url: str) -> bool:
        """Check if URL is a Workable posting."""
        return bool(_URL_RE.match(url))

    @staticmethod
    def company_slug(url: str) -> str | None:
        """Extract company slug from Workable URL."""
        match = _URL_RE.match(url)
        return match.group("company") if match else None

    @staticmethod
    def external_id(url: str) -> str | None:
        """Extract job ID from Workable URL."""
        match = _URL_RE.match(url)
        return match.group("job_id") if match else None

    @staticmethod
    def profile_key_for(field_name: str) -> str | None:
        """The profile key this field takes its answer from, or None.

        The module-level function is the implementation; this is how
        `build_answers` reaches it without importing one adapter by name.
        """
        return profile_key_for(field_name)

    @staticmethod
    def application_url(url: str) -> str:
        return application_route(url, _URL_RE, APPLICATION_SEGMENT)

    async def wait_for_posting(self, page: Any, timeout_ms: int = POSTING_READY_TIMEOUT_MS) -> None:
        """Give the posting a chance to render before reading it."""
        await _wait_for_posting(
            page, title_selector=SELECTORS["posting_title"], timeout_ms=timeout_ms
        )

    async def wait_for_form(self, page: Any, timeout_ms: int = FORM_READY_TIMEOUT_MS) -> None:
        """Block until the employer's questions are actually on the page."""
        await _wait_for_form(
            page,
            form_selector=SELECTORS["form"],
            field_selector=SELECTORS["fields"],
            captcha_selector=SELECTORS["captcha"],
            timeout_ms=timeout_ms,
        )

    async def _guard_automation_blocks(self, page: Any) -> None:
        """Stop on CAPTCHA; never attempt to bypass it. CLAUDE.md §2.5."""
        if await page.locator(SELECTORS["captcha"]).count():
            raise ManualCompletionRequired("captcha present; finish this application by hand")

    async def parse_posting(self, page: Any) -> ParsedPosting:
        """Parse posting details from a Workable page."""
        url = page.url
        closed = bool(await page.locator(SELECTORS["closed_marker"]).count())

        async def _first_text(selector: str) -> str | None:
            locator = page.locator(selector).first
            if not await locator.count():
                return None
            return _clean_label(await locator.inner_text()) or None

        body_nodes = page.locator(SELECTORS["posting_body"])
        body_parts = [
            _clean_label(await body_nodes.nth(index).inner_text())
            for index in range(await body_nodes.count())
        ]
        body = "\n\n".join(part for part in body_parts if part) or None

        return ParsedPosting(
            url=url,
            external_id=self.external_id(url),
            title=await _first_text(SELECTORS["posting_title"]),
            location=await _first_text(SELECTORS["posting_location"]),
            description_raw=body,
            closed=closed,
        )

    async def enumerate_fields(self, page: Any) -> list[Question]:
        """Walk the live form without changing any value."""
        await self._guard_automation_blocks(page)

        form = await locate_form(
            page,
            form_selector=SELECTORS["form"],
            field_selector=SELECTORS["fields"],
        )

        controls = form.locator(SELECTORS["fields"])
        questions: list[Question] = []
        seen_groups: set[str] = set()

        for index in range(await controls.count()):
            control = controls.nth(index)
            tag = (await control.evaluate("el => el.tagName")).lower()
            input_type = (await control.get_attribute("type") or "").lower()
            raw_key = await control.get_attribute("name") or await control.get_attribute("id")
            label = await self._label_for(control, raw_key or "")

            key = raw_key
            if input_type == "file":
                lowered = label.lower()
                if lowered.startswith("resume"):
                    key = "resume"
                elif lowered.startswith("photo"):
                    key = "photo"
            if not key:
                continue

            multiple = await control.get_attribute("multiple") is not None
            role = (await control.get_attribute("role") or "").lower()
            css = await control.get_attribute("class") or ""
            kind = _kind_for(tag, input_type, key, multiple, role, css)

            if kind in (QuestionKind.RADIO, QuestionKind.CHECKBOX):
                if key in seen_groups:
                    continue
                seen_groups.add(key)

            options: list[Option] = []
            if kind in (QuestionKind.SINGLE_SELECT, QuestionKind.MULTI_SELECT) and tag == "select":
                nodes = control.locator(SELECTORS["option"])
                for option_index in range(await nodes.count()):
                    node = nodes.nth(option_index)
                    value = await node.get_attribute("value") or ""
                    if value:
                        options.append(
                            Option(label=_clean_label(await node.inner_text()), value=value)
                        )

            required = (
                await control.get_attribute("required") is not None
                or (await control.get_attribute("aria-required")) == "true"
            )
            questions.append(
                Question(
                    key=key,
                    label=label,
                    kind=kind,
                    required=required,
                    options=options,
                    selector=field_selector(
                        await control.get_attribute("id"), await control.get_attribute("name")
                    ),
                )
            )

        return questions

    async def _label_for(self, control: Any, key: str) -> str:
        """Return employer-visible wording, never meaning inferred from QA id."""
        label = await ancestor_text(control, SELECTORS["label_ancestor"])
        if label is not None:
            text = _clean_label(label)
            if text:
                return text

        if (await control.get_attribute("type") or "").lower() == "file":
            # The upload's wording sits two divs up, beside its drop zone.
            container = await ancestor_text(control, SELECTORS["file_container"], nth=2)
            if container is not None:
                text = _clean_label(container.replace(_FILE_PROMPT, ""))
                if text:
                    return text

        if is_employer_question(key):
            return "(this question's wording could not be read from the page)"
        return key.replace("_", " ")

    async def fill(self, page: Any, answers: dict[str, Any]) -> FillReport:
        """Fill what we have answers for. Never invent one."""
        return await fill_form(self, page, answers, selectors=SELECTORS)

    async def submit(self, page: Any) -> Receipt:
        """Click submit and capture what the site says back."""
        return await submit_form(self, page, selectors=SELECTORS)
