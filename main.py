import os
import re
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlparse

import questionary
import requests
from dotenv import load_dotenv
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

from syllabus_pull.api import get_json

load_dotenv()

# Set by select_instance(), based on which Canvas instance the user picks
access_token = ""
url = ""

# name -> (env var holding the token, api url)
INSTANCES = {
    "Distance Education": ("DISTANCE_ED_TOKEN", "https://unity.instructure.com/api/v1"),
    "Career Edge": ("CAREER_EDGE_TOKEN", "https://careeredge.instructure.com/api/v1"),
}


def select_instance() -> bool:
    """Ask which Canvas instance to pull from and set access_token and url."""
    global access_token, url
    choice = questionary.select(
        "Are you pulling from Distance Education or Career Edge?", list(INSTANCES)
    ).ask()
    if choice is None:
        return False
    token_var, instance_url = INSTANCES[choice]
    token = os.environ.get(token_var)
    if not token:
        print(f"{token_var} not found. Add it to your .env file.")
        return False
    access_token = token
    url = instance_url
    return True


STATE_DIR = Path(".playwright-state")


def base_url() -> str:
    return url.removesuffix("/api/v1")


def syllabus_url(course_id) -> str:
    return f"{base_url()}/courses/{course_id}/assignments/syllabus"


def on_syllabus_page(page, course_id) -> bool:
    """Load the course's syllabus page and report whether we're actually logged in."""
    page.goto(syllabus_url(course_id), wait_until="load")
    return "/login" not in page.url


def get_authenticated_context(p, test_course_id, headers):
    """Return (browser, context) logged in to Canvas, trying the cheapest method first."""
    browser = p.chromium.launch()
    state_file = STATE_DIR / f"{urlparse(url).hostname}.json"

    # 1. Session-less launch: trade the API token for a one-time login URL
    context = browser.new_context()
    page = context.new_page()
    try:
        session = get_json(
            f"{url}/login/session_token",
            headers=headers,
            params={"return_to": syllabus_url(test_course_id)},
        )
        page.goto(session["session_url"], wait_until="load")
        if "/login" not in page.url:
            return browser, context
    except (requests.RequestException, KeyError):
        pass
    context.close()

    # 2. A browser session saved from a previous manual login
    if state_file.exists():
        context = browser.new_context(storage_state=state_file)
        if on_syllabus_page(context.new_page(), test_course_id):
            return browser, context
        context.close()

    # 3. Log in by hand once, then save the session for next time
    print("Opening a browser window. Log in to Canvas, then come back here.")
    headed = p.chromium.launch(headless=False)
    login_context = headed.new_context()
    login_context.new_page().goto(base_url())
    input("Press Enter once you're logged in... ")
    STATE_DIR.mkdir(exist_ok=True)
    login_context.storage_state(path=state_file)
    headed.close()

    context = browser.new_context(storage_state=state_file)
    if not on_syllabus_page(context.new_page(), test_course_id):
        browser.close()
        raise RuntimeError("Still not logged in to Canvas.")
    return browser, context


def print_syllabus_pdf(context, course_id, path: Path):
    page = context.new_page()
    try:
        target = syllabus_url(course_id)
        response = page.goto(target, wait_until="load")
        if response is not None and not response.ok:
            raise RuntimeError(f"Canvas returned HTTP {response.status}")
        try:
            page.wait_for_load_state("networkidle", timeout=10000)
        except PlaywrightTimeout:
            pass
        if urlparse(page.url).path.rstrip("/") != urlparse(target).path:
            raise RuntimeError("Canvas redirected away from the syllabus")
        page.pdf(path=path, print_background=True)
    finally:
        page.close()


def pull_syllabi(courses: list):
    headers = {"Authorization": f"Bearer {access_token}"}
    syllabi = []  # (course_id, name)
    failed = []

    for course_id in courses:
        try:
            course = get_json(
                f"{url}/courses/{course_id}",
                headers=headers,
                params={"include[]": "syllabus_body"},
            )
        except requests.HTTPError as e:
            failed.append((course_id, str(e)))
            continue
        if not course.get("syllabus_body"):
            failed.append((course_id, "no syllabus"))
            continue
        syllabi.append((course_id, course["name"]))

    if not syllabi:
        print("No syllabi to pull.")
        for course_id, reason in failed:
            print(f"  {course_id}: {reason}")
        return

    # Multiple syllabi go in their own timestamped folder, with a zip of all of them
    out_dir = Path("syllabi")
    if len(syllabi) > 1:
        out_dir = out_dir / datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    out_dir.mkdir(parents=True, exist_ok=True)

    saved = []
    with sync_playwright() as p:
        browser, context = get_authenticated_context(p, syllabi[0][0], headers)
        for course_id, name in syllabi:
            safe_name = re.sub(r"[^\w\- ]+", "", name).strip()
            path = out_dir / f"{safe_name} ({course_id}).pdf"
            try:
                # Never overwrite an earlier export with a partial print.
                with TemporaryDirectory(dir=out_dir) as staging:
                    pending = Path(staging) / "syllabus.pdf"
                    print_syllabus_pdf(context, course_id, pending)
                    pending.replace(path)
                saved.append(path)
            except Exception as e:
                failed.append((course_id, f"could not print to PDF: {e}"))
        browser.close()

    zip_path = None
    if len(saved) > 1:
        zip_path = out_dir / f"{out_dir.name}.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
            for path in saved:
                z.write(path, arcname=path.name)

    # Report success
    print(f"Saved {len(saved)} syllabus PDF(s) to {out_dir.resolve()}")
    for path in saved:
        print(f"  {path.name}")
    if zip_path:
        print(f"Zipped together as {zip_path.name}")
    if failed:
        print(f"Could not pull {len(failed)} course(s):")
        for course_id, reason in failed:
            print(f"  {course_id}: {reason}")


def get_student_enrollments(id):
    return get_json(
        f"{url}/users/{id}/enrollments",
        headers={"Authorization": f"Bearer {access_token}"},
        params={"per_page": 100},
    )


def run() -> None:
    if not select_instance():
        return

    choices = ["student", "course"]

    search_type = questionary.select(
        "Do you want to pull syllabi by student or course(s)?", choices
    ).ask()

    if search_type == "student":
        student_enrollments = []
        courses = []

        search_query = questionary.text(
            "Enter the student's name, id, or username: "
        ).ask()
        if not search_query:
            return
        headers = {"Authorization": f"Bearer {access_token}"}
        # Determine if search_query is the name, id or username
        if re.fullmatch(r"\d+", search_query) is not None:
            student_enrollments = get_student_enrollments(search_query)
        elif (
            re.fullmatch(r"(?:[A-Z]{2}[a-z]{2,}\d*|[a-z]{3,}\d*)", search_query)
            is not None
        ):
            # get user who matches the username
            id = get_json(f"{url}/users/sis_login_id:{search_query}", headers=headers)[
                "id"
            ]
            student_enrollments = get_student_enrollments(id)
        else:
            id = ""
            # get list of matching users by name
            matches = get_json(
                f"{url}/accounts/self/users",
                headers=headers,
                params={"search_term": search_query, "per_page": 100},
            )
            if not matches:
                print(f"No users found matching '{search_query}'.")
                return
            # if only one, set that account id to id
            if len(matches) == 1:
                id = matches[0]["id"]
            # if multiple, ask user to select from the list (name and id shown, user will need to go to canvas to confirm their ID)
            else:
                id = questionary.select(
                    "Multiple users match. Select one (confirm the ID in Canvas):",
                    [
                        questionary.Choice(
                            title=f"{u['name']} ({u['id']})", value=u["id"]
                        )
                        for u in matches
                    ],
                ).ask()
                if id is None:
                    return
            student_enrollments = get_student_enrollments(id)

        # Enrollments only hold a course_id, so look up each course to show its name; save the selected ids to courses
        course_ids = list(dict.fromkeys(e["course_id"] for e in student_enrollments))
        course_choices = []
        for course_id in course_ids:
            course = get_json(f"{url}/courses/{course_id}", headers=headers)
            course_choices.append(
                questionary.Choice(title=course["name"], value=course["id"])
            )
        courses = questionary.checkbox(
            "Which course syllabi do you want to pull?", course_choices
        ).ask()

        if courses:
            pull_syllabi(courses)
    elif search_type == "course":
        courses = []
        invalid = []

        search_query = questionary.text(
            "Enter course names or ids, separated by commas if multiple: "
        ).ask()
        if not search_query:
            return
        headers = {"Authorization": f"Bearer {access_token}"}
        # Comma separate input into list
        search_query_list = [item.strip() for item in search_query.split(",")]
        for item in search_query_list:
            # determine if it'd an id or a name
            if re.fullmatch(r"\d+", item) is not None:
                # search for course by ID, put into course or invalid
                try:
                    course = get_json(f"{url}/courses/{item}", headers=headers)
                    courses.append(course["id"])
                except requests.HTTPError:
                    invalid.append(item)
            else:
                # search for course by term, put it into course(by id) or invalid
                matches = get_json(
                    f"{url}/accounts/self/courses",
                    headers=headers,
                    params={"search_term": item, "per_page": 100},
                )
                if matches:
                    # prefer an exact name/code match, otherwise the newest course
                    exact = [
                        c
                        for c in matches
                        if item.lower()
                        in (
                            str(c.get("name")).lower(),
                            str(c.get("course_code")).lower(),
                        )
                    ]
                    best = exact[0] if exact else max(matches, key=lambda c: c["id"])
                    courses.append(best["id"])
                else:
                    invalid.append(item)

        # have user decide how to handle and invalid course
        if invalid:
            action = questionary.select(
                f"Couldn't find: {', '.join(invalid)}. What do you want to do?",
                ["Skip them and continue", "Cancel"],
            ).ask()
            if action != "Skip them and continue":
                return
        if courses:
            pull_syllabi(courses)


def main() -> int:
    # Catch any errors
    try:
        run()
    except requests.HTTPError as e:
        print(f"Canvas returned an error: {e}")
        return 1
    except requests.RequestException as e:
        print(f"Could not reach Canvas: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
