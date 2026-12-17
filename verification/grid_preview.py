"""Offline screenshots of the real terminal using synthetic, non-personal data."""

import asyncio
import os
import sys
import xml.etree.ElementTree as ET
from functools import partialmethod
from pathlib import Path
from unittest.mock import patch

# A second checkout can be previewed without using its caller's Python packages.
sys.path.insert(
    0,
    str(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]),
)
sys.path.insert(0, str(Path(sys.path[0]) / "vendor"))
from rich.console import CONSOLE_SVG_FORMAT, Console

from launch import Deck

# The default Rich screenshot template loads a font from a CDN. Use local fonts.
template = (
    CONSOLE_SVG_FORMAT.split("@font-face")[0]
    + ".{unique_id}-matrix"
    + CONSOLE_SVG_FORMAT.split(".{unique_id}-matrix", 1)[1]
)
template = template.replace("Fira Code, monospace", "Consolas, 'Cascadia Mono', monospace")
examples = [
    (
        "Lead",
        "Review the new checkout flow. Check the happy path and edge cases.",
        "I’ll combine the findings as each check finishes.",
        18652,
        624,
        "Working",
    ),
    (
        "Layout",
        "Check the layout on smaller screens.",
        "The order summary fits at 360 px. I’m checking the landscape view.",
        9830,
        318,
        "Working",
    ),
    (
        "Keyboard",
        "Test keyboard navigation.",
        "Tab reaches every field in order. Escape closes the dialog and returns focus.",
        12556,
        521,
        "Done",
    ),
    (
        "Cart",
        "Check changes to cart quantities.",
        "The subtotal updates when an item is removed. I’m checking the last item.",
        8160,
        224,
        "Working",
    ),
    (
        "Forms",
        "Test missing and invalid fields.",
        "Empty fields show an inline message. A valid address clears it.",
        7500,
        179,
        "Done",
    ),
    (
        "Receipts",
        "Check totals on the confirmation page.",
        "I’m comparing the confirmation total with the amount shown in the cart.",
        6480,
        262,
        "Working",
    ),
    (
        "Retries",
        "Test a failed payment.",
        "The cart stays intact after a timeout. I’m checking the retry button.",
        4420,
        134,
        "Working",
    ),
    (
        "Currency",
        "Check price formatting.",
        "All prices use two decimal places in the requested currency.",
        9080,
        289,
        "Done",
    ),
    (
        "Speed",
        "Measure the checkout page.",
        "I’m checking which requests delay the first render.",
        5980,
        187,
        "Working",
    ),
]


async def main():
    folder = Path(__file__).resolve().parents[1] / "outputs"
    folder.mkdir(exist_ok=True)
    # Render the default theme even in a headless runner that requests grayscale.
    with patch.dict(os.environ, {"TERM": "xterm-256color", "COLORTERM": "truecolor"}):
        os.environ.pop("NO_COLOR", None)
        app = Deck("checkout", layout="grid", commands="compact", offline=True)
    e = app.engine
    app.show_details = True
    e.status = "Sample team"
    e.online = True
    lead = e.board.panes[0]
    lead.thread = "sample"
    async with app.run_test(size=(166, 44)) as pilot:
        for slot, (name, task, reply, inputs, outputs, status) in enumerate(examples):
            pane = (
                lead
                if slot == 0
                else e.board.attach_agent(
                    {"id": f"sample-{slot}", "parentThreadId": "sample", "agentNickname": name}
                )
            )
            pane.name = name
            status = {1: "Thinking", 3: "Typing", 5: "Following"}.get(slot, status)
            pane.set_status(status, completed_at=1000 + slot)
            pane.log(task, "You" if not slot else "Assignment")
            if slot == 1:
                pane.add(
                    {
                        "id": "progress",
                        "type": "reasoning",
                        "summary": ["Checking whether long addresses fit on narrow screens."],
                    }
                )
            else:
                pane.add({"id": "result", "type": "agentMessage", "text": reply})
            e.note_usage(
                pane.thread,
                {
                    "total": {
                        "totalTokens": inputs + outputs,
                        "inputTokens": inputs,
                        "outputTokens": outputs,
                        "cachedInputTokens": inputs // 2,
                        "reasoningOutputTokens": outputs // 3,
                    },
                    "last": {"totalTokens": inputs // 3 + outputs},
                    "modelContextWindow": 273000,
                },
            )
            if slot + 1 not in (4, 6, 9):
                continue
            app.paint()
            await pilot.pause(0.35)
            await pilot.press("alt+2")
            await pilot.pause(0.2)
            cols = len({p.region.x for p in app.panels})
            rows = len({p.region.y for p in app.panels})
            size = f"{cols}x{rows}"
            assert cols * rows == slot + 1
            assert tuple(w.slot for w in app.grid.children) == app.order
            assert app.order[0] == 0 and app.order[-1] == 2
            total = sum(p.usage.total for p in e.board.panes)
            assert f"{total:,}" in str(app.details.summary.content)
            assert app.selected == 1 and app.focused is app.panels[1].editor
            with patch.object(
                Console, "export_svg", partialmethod(Console.export_svg, code_format=template)
            ):
                svg = app.export_screenshot(
                    title="Codex Deck   /   " + size + "   /   Sample data", simplify=True
                )
            svg = "\n".join(line.rstrip(" \t") for line in svg.splitlines()) + "\n"
            text = " ".join(ET.fromstring(svg).itertext())
            assert f"{total:,}" in text and "Details" in text and "https://cdnjs" not in svg
            assert "Thinking" in text and "Typing" in text and "Summary" in text
            assert all(
                color in svg.lower()
                for color in ("#32ffcb", "#46e6ff", "#ff72e4", "#b8ff52", "#060713")
            )
            (folder / f"Codex-Deck-{size}.svg").write_text(svg, encoding="utf-8", newline="\n")
            print("Verified sample", size, "panes", slot + 1, "combined", total)
            if slot == 3:
                lead.add({
                    "id": "sample-question", "type": "agentMessage", "text": "",
                    "questions": [{
                        "title": "Which checkout flow should we test next?",
                        "options": ["Guest checkout", "Signed-in checkout", "Both flows"],
                    }],
                })
                app.split = 66
                await pilot.click("#heading-0")
                await pilot.pause(0.3)
                with patch.object(
                    Console, "export_svg", partialmethod(Console.export_svg, code_format=template)
                ):
                    expanded = app.export_screenshot(
                        title="Codex Deck   /   Expanded chat   /   Sample data", simplify=True
                    )
                assert "Needs" in expanded and "Restore" in expanded and "Ctrl+R" in expanded
                assert "https://cdnjs" not in expanded
                (folder / "Codex-Deck-expanded.svg").write_text(expanded, encoding="utf-8")
                print("Verified expanded chat with follow-up question")
                await pilot.click("#expand-0")
                lead.items.pop("sample-question")
                lead.questions.clear()
                lead.change()


asyncio.run(main())
