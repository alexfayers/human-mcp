"""Regenerates the README screenshots in docs/images.

Run from the repo root:

    uv run --project packages/human-mcp --with playwright --with pillow \
        python scripts/screenshots.py

Needs a Playwright Chromium: `uv run --with playwright playwright install chromium`.
"""

import socket
import tempfile
import threading
import time
from pathlib import Path

import uvicorn
from PIL import Image
from playwright.sync_api import Page, sync_playwright

from human_mcp.inbox.app import create_app
from human_mcp.models import Choice, LongText, TaskRequest, YesNo
from human_mcp.store.store import Store

OUT = Path(__file__).resolve().parent.parent / "docs" / "images"
WIDTH = 680
SCALE = 2
HUMAN = "sam"
STEPS = (
    "1. Open the staging SQL console.\n2. Run this query:\n```\n"
    "SELECT status, COUNT(*) FROM orders\n"
    "WHERE created_at > now() - interval '1 day'\n"
    "GROUP BY status;\n```\n3. Paste the result rows."
)


class Seeder:
    def __init__(self, data: Path) -> None:
        self.now = time.time()
        self.minutes_ago = 0.0
        self.store = Store(data, HUMAN, clock=lambda: self.now - self.minutes_ago * 60)

    def task(self, title: str, capability: str, *, ago: float, **extra: object) -> str:
        self.minutes_ago = ago
        request = TaskRequest(
            capability=capability,
            title=title,
            steps=str(extra.pop("steps", "Open the page and read it")),
            needed=str(extra.pop("needed", "What you find")),
            why=extra.pop("why", None),  # type: ignore[arg-type]
            urgency="blocking",
            agent="mcp",
            cwd=str(extra.pop("cwd", "/home/demo/acme-api")),
            fields=extra.pop("fields", []),  # type: ignore[arg-type]
            session=None,
            session_label=None,
        )
        return self.store.request(request, 24)


def seed(data: Path) -> None:
    seeder = Seeder(data)
    store = seeder.store
    # Recent and saved kinds of task first, oldest first.
    for title, kind, how in [
        ("Review PR 214 in acme-api", "Review PRs in acme-api", "Approved"),
        ("Refresh the cloud login", "Refresh the cloud login", "Logged in"),
        ("Read the checkout error rate", "Read dashboards for acme-shop", "0.4%"),
        ("Deploy acme-api to production", "Deploy to production", "cannot"),
        ("Run the nightly report again", "Run reports", "not_now"),
        ("Rotate the staging API key", "Rotate keys", "agent_can"),
    ]:
        task_id = seeder.task(title, kind, ago=200 + len(title))
        if how not in ("cannot", "not_now", "agent_can"):
            store.complete(task_id, how)
            store.remember(task_id)
        else:
            store.decline(task_id, how, "")  # type: ignore[arg-type]
            if how == "cannot":
                store.remember(task_id)
            if how == "agent_can":
                store.confirm_agent_can(task_id)
    for kind, notes, required in [
        ("Review PRs in acme-api", "Only PRs under 400 lines", ["PR link", "Branch name"]),
        ("Refresh the cloud login", "", ["Account name"]),
        ("Read dashboards for acme-shop", "I can't paste screenshots", ["Dashboard URL"]),
    ]:
        store.update_capability(
            next(c.id for c in store.capabilities().can if c.summary == kind),
            notes=notes,
            required=required,
        )
    # Open tasks, newest last. The first one is the hero.
    query = seeder.task(
        "Run a query on acme-api staging",
        "Run queries on the acme-api staging database",
        ago=3,
        steps=STEPS,
        needed="",
        why="I need to know how many orders failed since the last deploy.",
    )
    seeder.task(
        "Review the retry change in acme-api",
        "Review PRs in acme-api",
        ago=2,
        steps="1. Open the PR.\n2. Check the retry backoff.",
        needed="Approve it, or say what to change.",
        fields=[
            YesNo(kind="yes_no", name="safe", label="Is the backoff safe for production?"),
            Choice(
                kind="choice",
                name="verdict",
                label="Verdict",
                options=["Approve", "Request changes", "Needs another look"],
            ),
            LongText(kind="long_text", name="comments", label="Comments", optional=True),
        ],
    )
    asked = seeder.task(
        "Read the checkout error rate",
        "Read dashboards for acme-shop",
        ago=1,
        steps="1. Open the checkout dashboard.\n2. Read the error rate for the last hour.",
        needed="The error rate as a percentage",
    )
    store.ask(asked, "Which region do you want, eu-west or us-east?")
    store.reply(asked, "Use eu-west.")
    store.mark_read(query)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def shoot(
    page: Page,
    selector: str,
    name: str,
    scheme: str,
    *,
    until: str | None = None,
    frame: str | None = None,
) -> None:
    """Saves the element with some margin.

    `until` ends the crop above another element. `frame` sets the left edge and width.
    """
    box = page.locator(selector).first.bounding_box()
    assert box
    framed = page.locator(frame).first.bounding_box() if frame else box
    assert framed
    top = page.evaluate("window.scrollY")
    bottom = box["y"] + box["height"]
    if until:
        end = page.locator(until).first.bounding_box()
        assert end
        bottom = end["y"] - 30
    elif selector.startswith("#"):
        # A panel fills the page. Crop to its last visible item.
        bottom = page.evaluate(
            f"document.querySelector('{selector}').lastElementChild.getBoundingClientRect().bottom"
        )
    pad = 24
    lead = 12  # Less than the gap above the page content, so no tab bar edge shows.
    path = OUT / f"{name}-{scheme}.png"
    page.screenshot(
        path=path,
        full_page=True,
        clip={
            "x": max(framed["x"] - pad, 0),
            "y": max(box["y"] + top - lead, 0),
            "width": min(framed["width"] + 2 * pad, WIDTH),
            "height": bottom - box["y"] + lead + pad,
        },
    )
    image = Image.open(path).convert("RGB")
    image.quantize(colors=128, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE).save(
        path, optimize=True
    )


def show(page: Page, index: int) -> None:
    task_id = page.locator("article.task").nth(index).get_attribute("id")
    page.evaluate(f"location.hash = '{task_id}'")
    # The pager is not the subject. The CSS rules block inline styles, but not the style object.
    page.evaluate(
        "document.querySelectorAll('article.task > nav').forEach(n => n.style.display = 'none')"
    )


def views(page: Page, scheme: str) -> None:
    show(page, 0)
    shoot(page, "article.task:visible", "inbox", scheme)
    # Can't do this asks twice.
    page.get_by_role("button", name="Can't do this").click()
    shoot(
        page,
        "article.task:visible .row",
        "cannot",
        scheme,
        until="article.task:visible .options",
        frame="article.task:visible",
    )
    page.reload()
    show(page, 1)
    shoot(page, "article.task:visible", "task-form", scheme)
    page.get_by_role("button", name="Ask for more info").click()
    shoot(page, "article.task:visible", "ask", scheme)
    page.evaluate("location.hash = '#recent'")
    shoot(page, "#recent", "recent", scheme)
    page.evaluate("location.hash = '#capabilities'")
    # Hide the "Do it yourself" list so the crop ends with the "Add one" form.
    page.evaluate(
        "let el = document.querySelectorAll('#capabilities h3')[2];"
        "while (el && !el.matches('form')) "
        "{ el.style.display = 'none'; el = el.nextElementSibling; }"
    )
    shoot(page, "#capabilities", "capabilities", scheme)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        data = Path(tmp)
        seed(data)
        port = free_port()
        app = create_app(Store(data, HUMAN))
        server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="warning"))
        threading.Thread(target=server.run, daemon=True).start()
        while not server.started:
            time.sleep(0.05)
        with sync_playwright() as play:
            browser = play.chromium.launch()
            for scheme in ("light", "dark"):
                context = browser.new_context(
                    viewport={"width": WIDTH, "height": 900},
                    device_scale_factor=SCALE,
                    color_scheme=scheme,  # type: ignore[arg-type]
                )
                page = context.new_page()
                page.goto(f"http://127.0.0.1:{port}/")
                page.wait_for_selector("article.task")
                views(page, scheme)
                context.close()
            browser.close()
        server.should_exit = True


if __name__ == "__main__":
    main()
