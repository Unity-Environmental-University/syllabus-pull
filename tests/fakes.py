"""Minimal stand-ins for the Playwright objects main.py uses."""


class FakePage:
    def __init__(self, context):
        self.context = context
        self.url = ""
        self.closed = False
        self.idle_timeout = False
        self.pdf_calls = []

    def goto(self, url, **kwargs):
        self.context.visited.append(url)
        self.url = self.context.redirect(url)

    def wait_for_load_state(self, state, timeout=None):
        if self.idle_timeout:
            from playwright.sync_api import TimeoutError

            raise TimeoutError("never idle")

    def pdf(self, path, **kwargs):
        self.pdf_calls.append((path, kwargs))
        if self.context.pdf_error:
            raise RuntimeError(self.context.pdf_error)
        with open(path, "wb") as f:
            f.write(b"%PDF fake " + str(path).encode())

    def close(self):
        self.closed = True


class FakeContext:
    def __init__(self, logged_in=True, storage_state=None):
        self.logged_in = logged_in
        self.storage_state_arg = storage_state
        self.visited = []
        self.pages = []
        self.closed = False
        self.pdf_error = None
        self.saved_state = None

    def redirect(self, url):
        return url if self.logged_in else "https://canvas.test/login/canvas"

    def new_page(self):
        page = FakePage(self)
        self.pages.append(page)
        return page

    def close(self):
        self.closed = True

    def storage_state(self, path):
        self.saved_state = path
        with open(path, "w") as f:
            f.write("{}")


class FakeBrowser:
    def __init__(self, launcher, headless):
        self.launcher, self.headless = launcher, headless
        self.closed = False
        self.contexts = []

    def new_context(self, storage_state=None):
        # The launcher decides how each new context behaves.
        ctx = self.launcher.make_context(self, storage_state)
        self.contexts.append(ctx)
        return ctx

    def close(self):
        self.closed = True


class FakeChromium:
    """make_context(browser, storage_state) -> FakeContext; override via context_factory."""

    def __init__(self, context_factory=None):
        self.context_factory = context_factory or (
            lambda browser, state: FakeContext(storage_state=state)
        )
        self.browsers = []

    def make_context(self, browser, storage_state):
        return self.context_factory(browser, storage_state)

    def launch(self, headless=True):
        browser = FakeBrowser(self, headless)
        self.browsers.append(browser)
        return browser


class FakePlaywright:
    def __init__(self, chromium=None):
        self.chromium = chromium or FakeChromium()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False
