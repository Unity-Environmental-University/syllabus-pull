import zipfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

import main
from tests.fakes import FakeBrowser, FakeChromium, FakeContext, FakePlaywright

SYLLABUS = {"name": "Biology 101", "syllabus_body": "<p>hi</p>"}


# ---------- select_instance ----------


def test_select_instance_distance_ed(monkeypatch, prompts):
    monkeypatch.setenv("DISTANCE_ED_TOKEN", "de-token")
    prompts.select.append("Distance Education")
    assert main.select_instance() is True
    assert main.access_token == "de-token"
    assert main.url == "https://unity.instructure.com/api/v1"


def test_select_instance_career_edge(monkeypatch, prompts):
    monkeypatch.setenv("CAREER_EDGE_TOKEN", "ce-token")
    prompts.select.append("Career Edge")
    assert main.select_instance() is True
    assert main.access_token == "ce-token"
    assert main.url == "https://careeredge.instructure.com/api/v1"


def test_select_instance_offers_both_instances(monkeypatch, prompts):
    monkeypatch.setenv("DISTANCE_ED_TOKEN", "x")
    prompts.select.append("Distance Education")
    main.select_instance()
    _, _, args, _ = prompts.asked[0]
    assert args[0] == ["Distance Education", "Career Edge"]


def test_select_instance_missing_token(monkeypatch, prompts, capsys):
    monkeypatch.delenv("CAREER_EDGE_TOKEN", raising=False)
    prompts.select.append("Career Edge")
    assert main.select_instance() is False
    assert "CAREER_EDGE_TOKEN not found" in capsys.readouterr().out
    assert main.url == "https://canvas.test/api/v1"  # unchanged


def test_select_instance_cancelled(prompts):
    prompts.select.append(None)
    assert main.select_instance() is False


# ---------- url helpers / page checks ----------


def test_base_url_strips_api_suffix():
    assert main.base_url() == "https://canvas.test"


def test_syllabus_url():
    assert main.syllabus_url(12) == "https://canvas.test/courses/12/assignments/syllabus"


def test_on_syllabus_page_true_when_logged_in():
    page = FakeContext(logged_in=True).new_page()
    assert main.on_syllabus_page(page, 5) is True
    assert page.url == "https://canvas.test/courses/5/assignments/syllabus"


def test_on_syllabus_page_false_when_redirected_to_login():
    page = FakeContext(logged_in=False).new_page()
    assert main.on_syllabus_page(page, 5) is False


# ---------- get_authenticated_context ----------

HEADERS = {"Authorization": "Bearer tok"}


def test_login_via_session_token(api):
    api.routes["/login/session_token"] = {"session_url": "https://canvas.test/s/abc"}
    chromium = FakeChromium()
    browser, context = main.get_authenticated_context(FakePlaywright(chromium), 7, HEADERS)

    url, kwargs = api.calls[0]
    assert url == "https://canvas.test/api/v1/login/session_token"
    assert kwargs["headers"] == HEADERS
    assert kwargs["params"] == {"return_to": "https://canvas.test/courses/7/assignments/syllabus"}
    assert context.visited == ["https://canvas.test/s/abc"]
    assert browser.headless is True
    assert len(chromium.browsers) == 1  # never needed a visible browser


@pytest.mark.parametrize(
    "route",
    [
        requests.HTTPError("403"),
        {},  # no session_url in response
        {"session_url": "https://canvas.test/login/expired"},  # lands on a login page
    ],
    ids=["http-error", "no-session-url", "redirected-to-login"],
)
def test_falls_back_to_saved_session(api, route):
    api.routes["/login/session_token"] = route
    main.STATE_DIR.mkdir()
    state = main.STATE_DIR / "canvas.test.json"
    state.write_text("{}")

    def factory(browser, storage_state):
        return FakeContext(logged_in=storage_state is not None, storage_state=storage_state)

    chromium = FakeChromium(factory)
    browser, context = main.get_authenticated_context(FakePlaywright(chromium), 7, HEADERS)
    assert context.storage_state_arg == state
    assert browser.contexts[0].closed is True  # the failed session-token context
    assert len(chromium.browsers) == 1


def test_falls_back_to_manual_login(api, monkeypatch, capsys):
    api.routes["/login/session_token"] = requests.HTTPError("403")
    monkeypatch.setattr("builtins.input", lambda prompt="": "")

    def factory(browser, storage_state):
        # A headed (manual) browser is always logged in; headless ones only with saved state.
        return FakeContext(
            logged_in=storage_state is not None or not browser.headless,
            storage_state=storage_state,
        )

    chromium = FakeChromium(factory)
    browser, context = main.get_authenticated_context(FakePlaywright(chromium), 7, HEADERS)

    headed = [b for b in chromium.browsers if not b.headless][0]
    assert headed.closed is True
    assert headed.contexts[0].visited == ["https://canvas.test"]
    assert (main.STATE_DIR / "canvas.test.json").exists()
    assert context.storage_state_arg == main.STATE_DIR / "canvas.test.json"
    assert "Log in to Canvas" in capsys.readouterr().out


def test_manual_login_failure_raises(api, monkeypatch):
    api.routes["/login/session_token"] = requests.HTTPError("403")
    monkeypatch.setattr("builtins.input", lambda prompt="": "")

    def factory(browser, storage_state):
        return FakeContext(logged_in=not browser.headless and storage_state is None)

    chromium = FakeChromium(factory)
    with pytest.raises(RuntimeError, match="Still not logged in"):
        main.get_authenticated_context(FakePlaywright(chromium), 7, HEADERS)
    assert chromium.browsers[0].closed is True


# ---------- print_syllabus_pdf ----------


def test_print_syllabus_pdf_writes_pdf_and_closes_page(tmp_path):
    context = FakeContext()
    out = tmp_path / "a.pdf"
    main.print_syllabus_pdf(context, 3, out)
    page = context.pages[0]
    assert context.visited == ["https://canvas.test/courses/3/assignments/syllabus"]
    assert page.pdf_calls == [(out, {"print_background": True})]
    assert page.closed is True
    assert out.exists()


def test_print_syllabus_pdf_ignores_networkidle_timeout(tmp_path, monkeypatch):
    context = FakeContext()
    original = context.new_page

    def new_page():
        page = original()
        page.idle_timeout = True
        return page

    context.new_page = new_page
    out = tmp_path / "a.pdf"
    main.print_syllabus_pdf(context, 3, out)
    assert out.exists()


# ---------- pull_syllabi ----------


@pytest.fixture
def browser_ctx(monkeypatch):
    """Replace Playwright with fakes; returns the shared FakeContext."""
    context = FakeContext()
    browser = FakeBrowser(None, True)
    seen = {}

    def fake_auth(p, test_course_id, headers):
        seen.update(test_course_id=test_course_id, headers=headers)
        return browser, context

    monkeypatch.setattr(main, "sync_playwright", lambda: FakePlaywright())
    monkeypatch.setattr(main, "get_authenticated_context", fake_auth)
    context.auth_args, context.browser = seen, browser
    return context


@pytest.fixture
def frozen_now(monkeypatch):
    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 1, 2, 3, 4, 5)

    monkeypatch.setattr(main, "datetime", FrozenDatetime)


def test_single_syllabus_saved_directly_without_zip(api, browser_ctx, capsys):
    api.routes["/courses/5"] = {"name": "Intro: Bio/101 (Fall)!", "syllabus_body": "x"}
    main.pull_syllabi([5])

    assert sorted(p.name for p in Path("syllabi").iterdir()) == ["Intro Bio101 Fall (5).pdf"]
    out = capsys.readouterr().out
    assert "Saved 1 syllabus PDF(s)" in out
    assert "Zipped" not in out
    assert browser_ctx.browser.closed is True


def test_course_lookup_requests_syllabus_body(api, browser_ctx):
    api.routes["/courses/5"] = SYLLABUS
    main.pull_syllabi([5])
    url, kwargs = api.calls[0]
    assert url == "https://canvas.test/api/v1/courses/5"
    assert kwargs["headers"] == {"Authorization": "Bearer tok"}
    assert kwargs["params"] == {"include[]": "syllabus_body"}
    assert browser_ctx.auth_args["test_course_id"] == 5


def test_multiple_syllabi_get_timestamped_folder_and_zip(api, browser_ctx, frozen_now, capsys):
    api.routes["/courses/1"] = {"name": "Alpha", "syllabus_body": "x"}
    api.routes["/courses/2"] = {"name": "Beta", "syllabus_body": "x"}
    main.pull_syllabi([1, 2])

    folder = Path("syllabi") / "2026-01-02_03-04-05"
    assert sorted(p.name for p in folder.iterdir()) == [
        "2026-01-02_03-04-05.zip",
        "Alpha (1).pdf",
        "Beta (2).pdf",
    ]
    with zipfile.ZipFile(folder / "2026-01-02_03-04-05.zip") as z:
        assert sorted(z.namelist()) == ["Alpha (1).pdf", "Beta (2).pdf"]  # flat, no folders
    out = capsys.readouterr().out
    assert "Saved 2 syllabus PDF(s)" in out
    assert "Zipped together as 2026-01-02_03-04-05.zip" in out


def test_courses_without_syllabus_or_with_errors_are_reported(api, browser_ctx, frozen_now, capsys):
    api.routes["/courses/1"] = SYLLABUS
    api.routes["/courses/2"] = {"name": "Empty", "syllabus_body": ""}
    api.routes["/courses/3"] = requests.HTTPError("404 not found")
    main.pull_syllabi([1, 2, 3])

    # only one syllabus succeeded, so no timestamped folder or zip
    assert [p.name for p in Path("syllabi").iterdir()] == ["Biology 101 (1).pdf"]
    out = capsys.readouterr().out
    assert "Could not pull 2 course(s):" in out
    assert "2: no syllabus" in out
    assert "3: 404 not found" in out


def test_nothing_to_pull_skips_browser(api, monkeypatch, capsys):
    api.routes["/courses/2"] = {"name": "Empty"}
    monkeypatch.setattr(
        main, "sync_playwright", lambda: pytest.fail("browser should not start")
    )
    main.pull_syllabi([2])
    out = capsys.readouterr().out
    assert "No syllabi to pull." in out
    assert "2: no syllabus" in out
    assert not Path("syllabi").exists()


def test_pdf_failure_is_reported_and_partial_file_removed(api, browser_ctx, frozen_now, capsys):
    api.routes["/courses/1"] = {"name": "Alpha", "syllabus_body": "x"}
    api.routes["/courses/2"] = {"name": "Beta", "syllabus_body": "x"}
    browser_ctx.pdf_error = "boom"
    main.pull_syllabi([1, 2])

    folder = Path("syllabi") / "2026-01-02_03-04-05"
    assert list(folder.iterdir()) == []
    out = capsys.readouterr().out
    assert "Saved 0 syllabus PDF(s)" in out
    assert "1: could not print to PDF: boom" in out
    assert "2: could not print to PDF: boom" in out


def test_failed_reprint_preserves_existing_pdf(api, browser_ctx, monkeypatch, capsys):
    api.routes["/courses/5"] = SYLLABUS
    previous = Path("syllabi/Biology 101 (5).pdf")
    previous.parent.mkdir()
    previous.write_bytes(b"%PDF previous")

    def interrupted(context, course_id, path):
        path.write_bytes(b"partial")
        raise RuntimeError("interrupted")

    monkeypatch.setattr(main, "print_syllabus_pdf", interrupted)
    main.pull_syllabi([5])

    assert previous.read_bytes() == b"%PDF previous"
    assert list(previous.parent.iterdir()) == [previous]
    assert "Saved 0 syllabus PDF(s)" in capsys.readouterr().out


def test_login_redirect_is_not_saved_as_syllabus(api, browser_ctx, capsys):
    api.routes["/courses/5"] = SYLLABUS
    browser_ctx.logged_in = False
    main.pull_syllabi([5])

    assert browser_ctx.pages[0].closed
    assert not browser_ctx.pages[0].pdf_calls
    assert not list(Path("syllabi").iterdir())
    assert "5: could not print to PDF" in capsys.readouterr().out


def test_error_page_is_not_saved_as_syllabus(tmp_path, monkeypatch):
    context = FakeContext()
    page = context.new_page()
    monkeypatch.setattr(context, "new_page", lambda: page)
    response = SimpleNamespace(ok=False, status=403)
    monkeypatch.setattr(page, "goto", lambda *a, **kw: response)
    with pytest.raises(RuntimeError, match="Canvas returned HTTP 403"):
        main.print_syllabus_pdf(context, 5, tmp_path / "out.pdf")
    assert page.closed
    assert not page.pdf_calls


def test_successful_reprint_replaces_existing_pdf(api, browser_ctx):
    api.routes["/courses/5"] = SYLLABUS
    previous = Path("syllabi/Biology 101 (5).pdf")
    previous.parent.mkdir()
    previous.write_bytes(b"%PDF previous")

    main.pull_syllabi([5])

    assert previous.read_bytes().startswith(b"%PDF fake")
    assert list(previous.parent.iterdir()) == [previous]


def test_no_zip_when_only_one_of_several_prints(api, browser_ctx, frozen_now):
    api.routes["/courses/1"] = {"name": "Alpha", "syllabus_body": "x"}
    api.routes["/courses/2"] = {"name": "Beta", "syllabus_body": "x"}
    original = main.print_syllabus_pdf

    def flaky(context, course_id, path):
        if course_id == 2:
            raise RuntimeError("nope")
        original(context, course_id, path)

    main.print_syllabus_pdf = flaky
    try:
        main.pull_syllabi([1, 2])
    finally:
        main.print_syllabus_pdf = original
    folder = Path("syllabi") / "2026-01-02_03-04-05"
    assert [p.name for p in folder.iterdir()] == ["Alpha (1).pdf"]


# ---------- get_student_enrollments ----------


def test_get_student_enrollments_request(api):
    api.routes["/users/9/enrollments"] = [{"course_id": 1}]
    assert main.get_student_enrollments(9) == [{"course_id": 1}]
    url, kwargs = api.calls[0]
    assert url == "https://canvas.test/api/v1/users/9/enrollments"
    assert kwargs == {"headers": {"Authorization": "Bearer tok"}, "params": {"per_page": 100}}


# ---------- run(): student flow ----------


@pytest.fixture
def pulled(monkeypatch):
    """Skip instance selection and record what gets handed to pull_syllabi."""
    calls = []
    monkeypatch.setattr(main, "select_instance", lambda: True)
    monkeypatch.setattr(main, "pull_syllabi", lambda courses: calls.append(courses))
    return calls


def test_run_stops_if_no_instance_selected(monkeypatch, prompts):
    monkeypatch.setattr(main, "select_instance", lambda: False)
    main.run()
    assert prompts.asked == []


def test_run_cancelled_search_type_does_nothing(pulled, prompts):
    prompts.select.append(None)
    main.run()
    assert pulled == []


def test_student_by_id(api, pulled, prompts):
    api.routes["/users/42/enrollments"] = [
        {"course_id": 7},
        {"course_id": 7},  # duplicate enrollments collapse to one choice
        {"course_id": 8},
    ]
    api.routes["/courses/7"] = {"id": 7, "name": "Course A"}
    api.routes["/courses/8"] = {"id": 8, "name": "Course B"}
    prompts.select.append("student")
    prompts.text.append("42")
    prompts.checkbox.append([7, 8])

    main.run()

    _, message, args, _ = [a for a in prompts.asked if a[0] == "checkbox"][0]
    assert message == "Which course syllabi do you want to pull?"
    assert [(c.title, c.value) for c in args[0]] == [("Course A", 7), ("Course B", 8)]
    assert pulled == [[7, 8]]


def test_student_by_username_looks_up_sis_login(api, pulled, prompts):
    api.routes["/users/sis_login_id:jsmith"] = {"id": 99}
    api.routes["/users/99/enrollments"] = [{"course_id": 1}]
    api.routes["/courses/1"] = {"id": 1, "name": "Only"}
    prompts.select.append("student")
    prompts.text.append("jsmith")
    prompts.checkbox.append([1])
    main.run()
    assert pulled == [[1]]


def test_student_by_name_no_matches(api, pulled, prompts, capsys):
    api.routes["/accounts/self/users"] = []
    prompts.select.append("student")
    prompts.text.append("Nobody Here")
    main.run()
    assert "No users found matching 'Nobody Here'." in capsys.readouterr().out
    assert pulled == []
    _, kwargs = api.calls[0]
    assert kwargs["params"] == {"search_term": "Nobody Here", "per_page": 100}


def test_student_by_name_single_match_skips_picker(api, pulled, prompts):
    api.routes["/accounts/self/users"] = [{"id": 5, "name": "Jane Doe"}]
    api.routes["/users/5/enrollments"] = [{"course_id": 1}]
    api.routes["/courses/1"] = {"id": 1, "name": "C"}
    prompts.select.append("student")
    prompts.text.append("Jane Doe")
    prompts.checkbox.append([1])
    main.run()
    assert [a for a in prompts.asked if a[0] == "select"][1:] == []  # only the search-type prompt
    assert pulled == [[1]]


def test_student_by_name_multiple_matches_prompts_for_one(api, pulled, prompts):
    api.routes["/accounts/self/users"] = [
        {"id": 5, "name": "Jane Doe"},
        {"id": 6, "name": "Jane Doe"},
    ]
    api.routes["/users/6/enrollments"] = [{"course_id": 1}]
    api.routes["/courses/1"] = {"id": 1, "name": "C"}
    prompts.select.extend(["student", 6])
    prompts.text.append("Jane Doe")
    prompts.checkbox.append([1])
    main.run()

    _, message, args, _ = [a for a in prompts.asked if a[0] == "select"][1]
    assert "Multiple users match" in message
    assert [c.title for c in args[0]] == ["Jane Doe (5)", "Jane Doe (6)"]
    assert pulled == [[1]]


def test_student_multiple_matches_cancelled(api, pulled, prompts):
    api.routes["/accounts/self/users"] = [
        {"id": 5, "name": "A"},
        {"id": 6, "name": "B"},
    ]
    prompts.select.extend(["student", None])
    prompts.text.append("Some Name")
    main.run()
    assert pulled == []


def test_student_empty_search_does_nothing(pulled, prompts):
    prompts.select.append("student")
    prompts.text.append("")
    main.run()
    assert pulled == []


def test_student_selecting_no_courses_pulls_nothing(api, pulled, prompts):
    api.routes["/users/42/enrollments"] = [{"course_id": 7}]
    api.routes["/courses/7"] = {"id": 7, "name": "A"}
    prompts.select.append("student")
    prompts.text.append("42")
    prompts.checkbox.append([])
    main.run()
    assert pulled == []


# ---------- run(): course flow ----------


def test_course_by_id(api, pulled, prompts):
    api.routes["/courses/12"] = {"id": 12}
    prompts.select.append("course")
    prompts.text.append("12")
    main.run()
    assert pulled == [[12]]


def test_course_by_name_prefers_exact_match(api, pulled, prompts):
    api.routes["/accounts/self/courses"] = [
        {"id": 50, "name": "Biology 101 Honors", "course_code": "BIO101H"},
        {"id": 10, "name": "Biology 101", "course_code": "BIO101"},
    ]
    prompts.select.append("course")
    prompts.text.append("biology 101")
    main.run()
    assert pulled == [[10]]


def test_course_by_name_matches_course_code(api, pulled, prompts):
    api.routes["/accounts/self/courses"] = [
        {"id": 50, "name": "Other", "course_code": "BIO101H"},
        {"id": 10, "name": "Biology", "course_code": "BIO101"},
    ]
    prompts.select.append("course")
    prompts.text.append("bio101")
    main.run()
    assert pulled == [[10]]


def test_course_by_name_without_exact_match_takes_newest(api, pulled, prompts):
    api.routes["/accounts/self/courses"] = [
        {"id": 10, "name": "Biology 101 A", "course_code": "A"},
        {"id": 50, "name": "Biology 101 B", "course_code": "B"},
        {"id": 30, "name": "Biology 101 C", "course_code": "C"},
    ]
    prompts.select.append("course")
    prompts.text.append("Biology")
    main.run()
    assert pulled == [[50]]


def test_course_multiple_comma_separated_items(api, pulled, prompts):
    api.routes["/courses/1"] = {"id": 1}
    api.routes["/courses/2"] = {"id": 2}
    prompts.select.append("course")
    prompts.text.append(" 1 , 2 ")
    main.run()
    assert pulled == [[1, 2]]


def test_invalid_courses_can_be_skipped(api, pulled, prompts):
    api.routes["/courses/1"] = {"id": 1}
    api.routes["/courses/2"] = requests.HTTPError("404")
    api.routes["/accounts/self/courses"] = []
    prompts.select.extend(["course", "Skip them and continue"])
    prompts.text.append("1, 2, Nonexistent")
    main.run()

    _, message, args, _ = [a for a in prompts.asked if a[0] == "select"][1]
    assert "Couldn't find: 2, Nonexistent" in message
    assert args[0] == ["Skip them and continue", "Cancel"]
    assert pulled == [[1]]


def test_invalid_courses_can_cancel(api, pulled, prompts):
    api.routes["/courses/1"] = {"id": 1}
    api.routes["/courses/2"] = requests.HTTPError("404")
    prompts.select.extend(["course", "Cancel"])
    prompts.text.append("1, 2")
    main.run()
    assert pulled == []


def test_all_courses_invalid_and_skipped_pulls_nothing(api, pulled, prompts):
    api.routes["/courses/2"] = requests.HTTPError("404")
    prompts.select.extend(["course", "Skip them and continue"])
    prompts.text.append("2")
    main.run()
    assert pulled == []


def test_course_empty_search_does_nothing(pulled, prompts):
    prompts.select.append("course")
    prompts.text.append(None)
    main.run()
    assert pulled == []


# ---------- main() ----------


def test_main_returns_zero_on_success(monkeypatch):
    monkeypatch.setattr(main, "run", lambda: None)
    assert main.main() == 0


@pytest.mark.parametrize(
    "error, message",
    [
        (requests.HTTPError("401 Unauthorized"), "Canvas returned an error: 401 Unauthorized"),
        (requests.ConnectionError("dns"), "Could not reach Canvas: dns"),
    ],
)
def test_main_reports_request_errors(monkeypatch, capsys, error, message):
    def boom():
        raise error

    monkeypatch.setattr(main, "run", boom)
    assert main.main() == 1
    assert message in capsys.readouterr().out
